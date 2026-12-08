"""Launch a configured Workbench against scripted transports for browser acceptance (#12)."""

import argparse
import base64
import io
import json
import os
import subprocess
import sys
import time
import wave
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import groupby
from pathlib import Path
from struct import iter_unpack
from threading import Thread
from urllib.parse import parse_qs, urlsplit

from clipkit import bilibili
from clipkit.cli import main as clipkit_main
from test_workbench_bilibili import Response

# The first ten characters after BV are synthetic even though the URL shape is real.
CASES = {f"BV1{code}C4P1K7iT": case for code, case in zip("ARSBN", (
    "single", "resume", "stop", "budget", "shortage",
))}
# Every 16s: red A [0,6), green B [6,10), blue C [10,16).
PHASES = [(0, 6, "0xb42836"), (6, 10, "0x137848"), (10, 16, "0x254ba9")]
TONES = {1: (330, 550, 770), 2: (440, 660, 880)}
LINES = {"あさ": "清晨", "ひる": "中午", "よる": "夜晚"}
CDN = "https://acceptance.bilivideo.com"


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def record(folder, event, **fields):
    with (folder / "calls.jsonl").open("a", encoding="utf-8") as out:
        out.write(json.dumps({"event": event, **fields}, ensure_ascii=False) + "\n")


def hold(folder, name, run):
    path = folder / f"release-{name}"
    record(folder, "waiting", gate=path.name, run=run)
    deadline = time.monotonic() + 240
    while not path.exists():
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Did not release {path}")
        time.sleep(0.05)


def synthesize(folder, page):
    duration = 16 if page == 1 else 80
    video, audio = folder / f"p{page}.mp4", folder / f"p{page}.m4a"
    filters = []
    for i, (start, end, color) in enumerate(PHASES):
        enable = f"enable='gte(mod(t,16),{start})*lt(mod(t,16),{end})'"
        filters.append(f"drawbox=c={color}:t=fill:{enable}")
        for badge in range(i + 1):
            filters.append(f"drawbox=x={24 + 40 * badge}:y=30:w=26:h=26:c=white:t=fill:{enable}")
    for scene in range(duration // 16):
        filters.append(f"drawbox=x={224 + 65 * scene}:y=30:w=38:h=12:c=white:t=fill:"
                       f"enable='gte(t,{scene * 16})*lt(t,{(scene + 1) * 16})'")
    if page == 2:
        filters.append("drawbox=x=24:y=68:w=32:h=8:c=white:t=fill")
    low, mid, high = TONES[page]
    freq = f"if(lt(mod(t,16),6),{low},if(lt(mod(t,16),10),{mid},{high}))"
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", f"color=black:s=640x360:r=24:d={duration}",
        "-f", "lavfi", "-i", f"aevalsrc='0.15*sin(2*PI*{freq}*t)':s=48000:d={duration}",
        "-map", "0:v", "-vf", ",".join(filters), "-c:v", "libx264", "-preset", "ultrafast",
        "-pix_fmt", "yuv420p", str(video), "-map", "1:a", "-c:a", "aac", str(audio),
    ], check=True, timeout=60)
    return duration, video.read_bytes(), audio.read_bytes()


def bilibili_transport(folder):
    tracks = {p: synthesize(folder, p) for p in TONES}

    def open_url(url):
        target = urlsplit(url)
        if target.netloc == "api.bilibili.com":
            query = parse_qs(target.query)
            bvid, = query["bvid"]
            case = CASES[bvid]
            if target.path == "/x/web-interface/view":
                pages = [1] if case == "single" else [1, 2]
                record(folder, "metadata", case=case, pages=pages)
                data = {"bvid": bvid, "state": 0, "rights": {"download": 1}, "pages": [
                    {"page": p, "cid": p, "part": f"合成原片 P{p}", "duration": tracks[p][0]} for p in pages
                ]}
            else:
                assert target.path == "/x/player/playurl" and query["qn"] == ["32"], url
                page = int(query["cid"][0])
                record(folder, "playurl", case=case, page=page)
                data = {"timelength": tracks[page][0] * 1000, "quality": 32, "dash": {
                    "video": [{"id": 32, "codecs": "avc1.64001F", "baseUrl": f"{CDN}/{case}/{page}/video"}],
                    "audio": [{"id": 30280, "codecs": "mp4a.40.2", "baseUrl": f"{CDN}/{case}/{page}/audio"}],
                }}
            return Response(json.dumps({"code": 0, "data": data}).encode())
        assert target.netloc == "acceptance.bilivideo.com", url
        _, case, page, stream = target.path.split("/")
        assert case in CASES.values() and stream in {"video", "audio"}, url
        record(folder, "download", case=case, page=int(page), stream=stream)
        return Response(tracks[int(page)][1 if stream == "video" else 2])

    return open_url


def transcribe(wav):
    # The substitute reads the submitted WAV, so edited intervals get cues for
    # their actual A/B/C audio, not cues copied from an unrelated full recording.
    with wave.open(io.BytesIO(wav), "rb") as audio:
        hz, frames = audio.getframerate(), audio.getnframes()
        assert hz == 16000 and audio.getsampwidth() == 2 and audio.getnchannels() == 1
        pcm = audio.readframes(frames)
    duration = frames / hz
    marks = {tone: ja for tones in TONES.values() for tone, ja in zip(tones, LINES)}
    blocks = []
    for first in range(0, frames, hz // 4):
        window = pcm[2 * first + 1024:2 * first + 2624]
        samples = [x for x, in iter_unpack("<h", window)]
        pitch = 20 * sum(a <= 0 < b for a, b in zip(samples, samples[1:]))
        blocks.append(min(marks, key=lambda tone: abs(pitch - tone)))
    sentences = []
    start = 0.0
    for tone, group in groupby(blocks):
        end = min(duration, start + sum(1 for _ in group) / 4)
        if end - start >= 1:
            sentences.append({"text": marks[tone], "begin_time": round((start + 0.5) * 1000),
                              "end_time": round(min(end - 0.15, start + 3.1) * 1000)})
        start = end
    return duration, sentences


class Providers(ThreadingHTTPServer):
    def __init__(self, folder):
        self.folder = folder
        self.counts = defaultdict(int)
        super().__init__(("127.0.0.1", 0), ProviderHandler)


class ProviderHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        folder = self.server.folder
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/api/v1/services/aigc/multimodal-generation/generation":
            assert body["model"] == "acceptance-asr" and self.headers["Authorization"] == "Bearer acceptance-asr"
            assert body["parameters"]["language_hints"] == ["ja"]
            audio = body["input"]["messages"][0]["content"][0]["input_audio"]["data"]
            duration, sentences = transcribe(base64.b64decode(audio.split(",", 1)[1]))
            record(folder, "asr", seconds=round(duration, 3), lines=[row["text"] for row in sentences])
            self.reply({"output": {"sentences": sentences}, "usage": {"duration": duration}})
            return
        assert self.path == "/v1/chat/completions"
        assert body["model"] == "acceptance-chat" and self.headers["Authorization"] == "Bearer acceptance-chat"
        payload = json.loads(body["messages"][-1]["content"])
        task = payload["task"]
        self.server.counts[task] += 1
        record(folder, task, request=self.server.counts[task], lines=[row["text"] for row in payload.get("lines", [])])
        if task == "coarse":
            value = {"scores": [{"id": row["id"], "score": max(1, 95 - i * 15), "reason": "合成候选"}
                                for i, row in enumerate(payload["windows"])]}
        elif task == "glossary":
            value = {"terms": []}
        else:
            assert task == "translate"
            value = {"lines": [{"index": row["index"], "target": LINES[row["text"]]} for row in payload["lines"]]}
        self.reply({"choices": [{"message": {"content": json.dumps(value)}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 10}})

    def reply(self, value, status=200):
        data = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def select():
    job = Path(os.environ["CLIPKIT_JOB_DIR"])
    run = job.parents[1]
    folder = run.parents[1]
    case = CASES[read_json(run / "run.json")["source"]["bvid"]]
    assert Path.cwd() == job and "--restricted" in sys.argv and "--candidate" in sys.argv[sys.argv.index("-p") + 1]
    assert sys.argv[sys.argv.index("--output-format") + 1] == "stream-json" and "--verbose" in sys.argv
    assert sys.argv[sys.argv.index("--model") + 1] == "acceptance-agent"
    assert all(key not in os.environ for key in ("CLIPKIT_ASR_API_KEY", "CLIPKIT_LLM_API_KEY"))
    request = read_json(job / "artifacts/workbench-selection-request.json")
    slot, retry = len(request["delivered"]), bool(request["retry_reason"])
    allowance = float(sys.argv[sys.argv.index("--max-budget-usd") + 1])
    record(folder, "agent", case=case, run=run.name, slot=slot + 1, retry=retry, allowance=allowance)
    usage = {"input_tokens": 20, "output_tokens": 5}
    if case == "resume" and slot == 1 and not retry:
        hold(folder, "early", run.name)
    if case == "resume" and slot == 3:
        marker = run / "scripted-agent-504"
        if not marker.is_file():
            marker.touch()
            record(folder, "agent_timeout", run=run.name, status=504, usage=usage)
            print(json.dumps({"type": "result", "subtype": "error_during_execution", "is_error": True,
                              "errors": ["API Error: 504 synthetic diagnostic"], "usage": usage,
                              "total_cost_usd": 9.99}), flush=True)
            return 1
    if case == "stop" and slot == 3:
        print(json.dumps({"type": "assistant", "message": {"id": "scripted-turn-1", "usage": usage}}), flush=True)
        record(folder, "agent_turn_settled", run=run.name, slot=slot + 1, usage=usage)
        hold(folder, case, run.name)
        record(folder, "agent_later_turn", run=run.name, slot=slot + 1)
    if case == "budget" and slot == 3:
        hold(folder, case, run.name)

    args = ["--evidence", "合成标记与时间轴", "--reason", "离线验收用独立时刻"]
    if case == "shortage" and slot == 1:
        args += ["--none"]
    else:
        # Deliberately propose a duplicate after clip 1; only the correction counts.
        scene = 0 if case == "resume" and slot == 1 and not retry else slot
        start, end, core = 16 * scene + 1, 16 * scene + 15, 16 * scene + 4
        choices = read_json(job / "artifacts/candidates.json")["candidates"]
        candidate = next(row["id"] for row in choices if row["start"] <= core < row["end"])
        args += ["--start", str(start), "--end", str(end), "--core", str(core), "--candidate", candidate,
                 "--title", f"合成时刻 {scene + 1}"]
    subprocess.run([sys.executable, "-m", "clipkit", "select", str(job), *args, "--json"],
                   check=True, stdout=subprocess.DEVNULL, timeout=15)
    if case == "budget" and slot == 3:
        usage = {"output_tokens": round(allowance * 1000) + 1}
    record(folder, "agent_settled", case=case, run=run.name, slot=slot + 1, usage=usage)
    print(json.dumps({"type": "result", "subtype": "success", "result": "synthetic selection",
                      "usage": usage, "total_cost_usd": 9.99}), flush=True)
    return 0


def main():
    if sys.argv[1:2] == ["--agent"]:
        return select()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scratch", type=Path, required=True, help="A new directory outside the checkout")
    parser.add_argument("--port", type=int, default=18765)
    args = parser.parse_args()
    folder = args.scratch.resolve()
    if folder.is_relative_to(Path(__file__).resolve().parents[1]):
        parser.error("Keep generated runs outside the checkout")
    folder.mkdir()  # Never mix these cases with an existing workspace or user run.
    bilibili._anonymous_get = bilibili_transport(folder)
    for key in tuple(os.environ):
        if key.startswith(("CLIPKIT_", "ANTHROPIC_")):
            del os.environ[key]
    with Providers(folder) as providers:
        thread = Thread(target=providers.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{providers.server_port}"
        os.environ.update(CLIPKIT_ASR_API_KEY="acceptance-asr", CLIPKIT_LLM_API_KEY="acceptance-chat")
        try:
            # Same parser, production wiring and HTTP server as `clipkit workbench`.
            # The only Bilibili substitute is at the anonymous byte transport.
            return clipkit_main([
                "workbench", "--port", str(args.port), "--runs-dir", str(folder / "runs"),
                "--asr-provider", "bailian", "--asr-base-url", url, "--asr-model", "acceptance-asr",
                "--asr-price-per-hour-usd", "3.6", "--llm-base-url", f"{url}/v1", "--llm-model", "acceptance-chat",
                "--llm-price-per-1m-input-usd", "1000", "--llm-price-per-1m-output-usd", "1000",
                "--claude-command", f'"{sys.executable}" "{Path(__file__).resolve()}" --agent',
                "--model", "acceptance-agent", "--timeout", "260",
            ])
        finally:
            providers.shutdown()
            thread.join(timeout=5)


if __name__ == "__main__":
    sys.exit(main())
