import base64
import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from email.parser import BytesParser
from email.policy import default as email_policy
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def tiny_video(tmp_path):
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        pytest.skip("ffmpeg/ffprobe 未安装")

    video = tmp_path / "tiny.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=320x240:rate=30:duration=2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=2",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(video),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return video


@pytest.fixture
def silent_video(tmp_path):
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        pytest.skip("ffmpeg/ffprobe 未安装")

    video = tmp_path / "silent.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=320x240:rate=30:duration=10",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=10",
            "-af",
            "volume=enable='between(t,3,5)+between(t,8,10)':volume=0",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(video),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return video


@pytest.fixture
def partly_silent_video(tmp_path):
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        pytest.skip("ffmpeg/ffprobe 未安装")

    video = tmp_path / "partly_silent.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=320x240:rate=30:duration=20",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=20",
            "-af",
            "volume=enable='between(t,9,20)':volume=0",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(video),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return video


class _FakeAsrServer(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.calls = []
        self.fail_at = None
        self.segments_every = None
        self.sse = False
        self.no_words_at = None
        self.punctuated = False


def _wav_seconds(data: bytes) -> float:
    import io
    import wave

    try:
        with wave.open(io.BytesIO(data), "rb") as wav:
            return wav.getnframes() / wav.getframerate()
    except (EOFError, wave.Error):
        return 1.0


def _parse_multipart(body: bytes, content_type: str) -> dict:
    message = BytesParser(policy=email_policy).parsebytes(
        b"Content-Type: "
        + content_type.encode("latin-1")
        + b"\r\nMIME-Version: 1.0\r\n\r\n"
        + body
    )
    result = {}
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        payload = part.get_payload(decode=True) or b""
        if name == "file":
            result["file"] = payload
            result["filename"] = part.get_filename() or ""
        elif name:
            result[name] = payload.decode("utf-8", "replace")
    return result


class _FakeAsrHandler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        if self.path.endswith(
            "/api/v1/services/aigc/multimodal-generation/generation"
        ):
            self._handle_bailian(body)
            return
        parsed = _parse_multipart(body, self.headers.get("Content-Type", ""))
        filename = parsed.get("filename", "")
        match = re.search(r"chunk_(\d+)", filename)
        index = int(match.group(1)) if match else len(self.server.calls)

        self.server.calls.append(
            {
                "index": index,
                "filename": filename,
                "fields": {
                    key: value
                    for key, value in parsed.items()
                    if key not in ("file", "filename")
                },
                "bytes": len(parsed.get("file", b"")),
                "path": self.path,
            }
        )

        if self.server.fail_at is not None and len(self.server.calls) == self.server.fail_at:
            data = b'{"error":"injected failure"}'
            self.send_response(500)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        duration = _wav_seconds(parsed.get("file", b""))
        if self.server.segments_every:
            step = float(self.server.segments_every)
            segments = []
            cursor = 0.5
            while cursor < duration:
                segments.append(
                    {
                        "id": len(segments),
                        "start": round(cursor, 3),
                        "end": round(min(cursor + 1.0, duration), 3),
                        "text": f"chunk-{index}-{len(segments)}",
                        "no_speech_prob": 0.0,
                    }
                )
                cursor += step
        else:
            segments = [
                {
                    "id": 0,
                    "start": 0.5,
                    "end": 1.5,
                    "text": f"chunk-{index}",
                    "no_speech_prob": 0.0,
                }
            ]
        payload = {
            "task": "transcribe",
            "language": "japanese",
            "duration": duration,
            "text": " ".join(segment["text"] for segment in segments),
            "segments": segments,
        }
        data = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _handle_bailian(self, body: bytes) -> None:
        try:
            request = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            request = {}
        index = len(self.server.calls)
        audio_bytes = b""
        try:
            data_uri = request["input"]["messages"][0]["content"][0][
                "input_audio"
            ]["data"]
            audio_bytes = base64.b64decode(data_uri.split(",", 1)[1])
        except (KeyError, IndexError, TypeError, ValueError):
            pass
        self.server.calls.append(
            {
                "index": index,
                "filename": "",
                "fields": {},
                "body": request,
                "bytes": len(audio_bytes),
                "path": self.path,
            }
        )
        if (
            self.server.fail_at is not None
            and len(self.server.calls) == self.server.fail_at
        ):
            self._send_json({"error": "injected failure"}, status=500)
            return
        if (
            self.server.no_words_at is not None
            and len(self.server.calls) == self.server.no_words_at
        ):
            self._send_json(
                {
                    "code": "CLIENT_ERROR",
                    "message": "ASR_RESPONSE_HAVE_NO_WORDS",
                },
                status=400,
            )
            return

        duration = _wav_seconds(audio_bytes)
        if self.server.punctuated:
            words = [
                {
                    "begin_time": 500,
                    "end_time": 900,
                    "text": f"bailian-{index}-a",
                    "punctuation": "。",
                },
                {
                    "begin_time": 1000,
                    "end_time": 1400,
                    "text": f"bailian-{index}-b",
                    "punctuation": "？",
                },
            ]
            sentence_text = "".join(
                word["text"] + word["punctuation"] for word in words
            )
            begin_ms, end_ms = 500, 1400
        else:
            words = [
                {
                    "begin_time": 500,
                    "end_time": 1500,
                    "text": f"bailian-{index}",
                    "punctuation": "",
                }
            ]
            sentence_text = f"bailian-{index}"
            begin_ms, end_ms = 500, 1500
        sentence = {
            "sentence_id": 1,
            "begin_time": begin_ms,
            "end_time": end_ms,
            "text": sentence_text,
            "sentence_end": True,
            "words": words,
        }
        if self.server.sse:
            events = [
                {
                    "output": {
                        "sentence": {
                            **sentence,
                            "end_time": None,
                            "sentence_end": False,
                        },
                        "text": "",
                    },
                    "usage": {"duration": duration},
                },
                {
                    "output": {"sentence": sentence, "text": sentence["text"]},
                    "usage": {"duration": duration},
                },
            ]
            data = "".join(
                "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"
                for event in events
            ) + "data: [DONE]\n\n"
            self._send_bytes(data.encode("utf-8"), "text/event-stream")
            return
        self._send_json(
            {
                "request_id": "fake",
                "output": {"sentence": sentence, "text": sentence["text"]},
                "usage": {"duration": duration},
            }
        )

    def _send_json(self, payload: dict, *, status: int = 200) -> None:
        self._send_bytes(
            json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            "application/json",
            status=status,
        )

    def _send_bytes(
        self, data: bytes, content_type: str, *, status: int = 200
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format, *args):
        pass


@pytest.fixture
def fake_asr():
    server = _FakeAsrServer(("127.0.0.1", 0), _FakeAsrHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


class _FakeLlmServer(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.calls = []
        self.fail_at = None
        self.failure_status = 500
        self.failure_usage = None
        self.usage_by_task = {}


class _FakeLlmHandler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        try:
            request = json.loads(body)
        except json.JSONDecodeError:
            request = {}

        messages = request.get("messages") or []
        user_content = ""
        for message in reversed(messages):
            if message.get("role") == "user":
                user_content = message.get("content") or ""
                break
        try:
            payload = json.loads(user_content)
        except json.JSONDecodeError:
            payload = {}
        task = payload.get("task", "unknown")
        self.server.calls.append(
            {
                "task": task,
                "payload": payload,
                "model": request.get("model"),
                "messages": messages,
            }
        )

        if self.server.fail_at is not None and len(self.server.calls) == self.server.fail_at:
            error = {"error": "injected llm failure"}
            if self.server.failure_usage is not None:
                error["usage"] = self.server.failure_usage
            data = json.dumps(error).encode("utf-8")
            self.send_response(self.server.failure_status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        if task == "coarse":
            scores = []
            for index, window in enumerate(payload.get("windows", [])):
                match = re.search(r"(\d+)$", str(window.get("id", "")))
                number = int(match.group(1)) if match else index
                score = 40 + (number * 13) % 60
                scores.append(
                    {
                        "id": window.get("id"),
                        "score": score,
                        "reason": f"模拟理由 {window.get('id')}",
                    }
                )
            content_payload = {"scores": scores}
        elif task == "glossary":
            content_payload = {
                "terms": [
                    {"source": "鸣潮", "target": "鸣潮", "type": "专有名词"},
                    {"source": "漂泊者", "target": "漂泊者", "type": "角色名"},
                ]
            }
        elif task == "translate":
            content_payload = {
                "lines": [
                    {
                        "index": line.get("index"),
                        "target": "译:" + str(line.get("text", "")),
                    }
                    for line in payload.get("lines", [])
                ]
            }
        else:
            data = b'{"error":"unknown task"}'
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        content = json.dumps(content_payload, ensure_ascii=False)
        prompt_tokens = max(1, len(user_content) // 4)
        completion_tokens = max(1, len(content) // 4)
        response = {
            "id": "chatcmpl-fake",
            "object": "chat.completion",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": "stop",
                }
            ],
            "usage": self.server.usage_by_task.get(task, {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            }),
        }
        data = json.dumps(response, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format, *args):
        pass


@pytest.fixture
def fake_llm():
    server = _FakeLlmServer(("127.0.0.1", 0), _FakeLlmHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


@pytest.fixture
def transcribed_job(run_cli, silent_video, tmp_path, fake_asr):
    jobs_dir = tmp_path / "jobs"
    run = run_cli("run", silent_video, "--jobs-dir", jobs_dir, "--json")
    assert run.returncode == 0, run.stderr
    job_dir = Path(json.loads(run.stdout)["job_dir"])

    audio = run_cli(
        "audio",
        job_dir,
        "--max-chunk-seconds",
        "4",
        "--min-chunk-seconds",
        "1.5",
        "--search-window-seconds",
        "2",
        "--json",
    )
    assert audio.returncode == 0, audio.stderr

    transcribe = run_cli(
        "transcribe",
        job_dir,
        "--asr-base-url",
        f"http://127.0.0.1:{fake_asr.server_address[1]}/v1",
        "--asr-model",
        "fake-asr",
        "--json",
    )
    assert transcribe.returncode == 0, transcribe.stderr
    return job_dir


@pytest.fixture
def translated_job(run_cli, transcribed_job, fake_llm):
    translate = run_cli(
        "translate",
        transcribed_job,
        "--start",
        "0",
        "--end",
        "10",
        "--context-seconds",
        "1",
        "--llm-base-url",
        f"http://127.0.0.1:{fake_llm.server_address[1]}/v1",
        "--llm-model",
        "fake-llm",
        "--json",
    )
    assert translate.returncode == 0, translate.stderr
    return transcribed_job


@pytest.fixture
def subtitled_job(run_cli, translated_job):
    subtitles = run_cli("subtitles", translated_job, "--json")
    assert subtitles.returncode == 0, subtitles.stderr
    return translated_job


@pytest.fixture
def rendered_job(run_cli, subtitled_job):
    render = run_cli("render", subtitled_job, "--json")
    assert render.returncode == 0, render.stderr
    return subtitled_job


@pytest.fixture
def run_cli():
    def _run(*args, cwd=None, env_extra=None):
        env = os.environ.copy()
        src = str(REPO_ROOT / "src")
        env["PYTHONPATH"] = src + os.pathsep + env.get("PYTHONPATH", "")
        if env_extra:
            env.update(env_extra)
        return subprocess.run(
            [sys.executable, "-m", "clipkit", *map(str, args)],
            cwd=cwd or REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

    return _run
