import base64
import hashlib
import json
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Protocol

from .errors import ClipkitError, ProviderError
from .media import ffmpeg_path
from .net import opener_for, temporary_service_failure
from .jobio import (
    budget_gate,
    ensure_budget,
    fingerprint,
    load_job,
    load_state,
    now,
    read_json,
    recompute_budget,
    save_state,
    write_json,
)
from .paid_requests import PaidRequests

ASR_DIR = "artifacts/asr"
TRANSCRIPT_PATH = "artifacts/transcript.json"
AUDIO_MANIFEST_PATH = "artifacts/audio/chunks.json"

SCHEMA_VERSION = 1
CACHE_VERSION = 2
DEFAULT_ASR_WORKERS = 4


class AsrError(ProviderError):
    def __init__(self, message: str, *, duration: float | None = None, temporary: bool = False):
        super().__init__(message, temporary=temporary)
        self.duration = duration


class AsrProvider(Protocol):
    name: str
    model: str

    def transcribe(self, audio_path: Path, *, language: str = "ja") -> dict: ...


class HttpAsrProvider:
    """通用的同步语音识别适配器，接口形状参考 OpenAI verbose_json。"""

    name = "http"

    def __init__(
        self,
        base_url: str,
        model: str,
        *,
        api_key: str | None = None,
        timeout: float = 300.0,
    ):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.timeout = timeout

    def transcribe(
        self, audio_path: Path, *, language: str = "ja", before_submit: Callable[[], None] | None = None,
    ) -> dict:
        url = self.base_url + "/audio/transcriptions"
        body, content_type = _multipart_body(
            audio_path,
            fields={
                "model": self.model,
                "language": language,
                "response_format": "verbose_json",
            },
        )
        request = urllib.request.Request(url, data=body, method="POST")
        request.add_header("Content-Type", content_type)
        if self.api_key:
            request.add_header("Authorization", f"Bearer {self.api_key}")

        opener = opener_for(url)
        try:
            if before_submit:
                before_submit()
            with opener.open(request, timeout=self.timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace").strip()
            raise AsrError(
                f"ASR 接口返回 {exc.code}：{detail or exc.reason}", duration=_error_duration(detail),
                temporary=temporary_service_failure(exc),
            ) from exc
        except (TimeoutError, urllib.error.URLError) as exc:
            raise AsrError(f"连接 ASR 接口失败：{exc}", temporary=temporary_service_failure(exc)) from exc

        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise AsrError(f"ASR 接口返回的不是合法 JSON：{exc}") from exc

        try:
            _validate_payload(payload)
        except AsrError as exc:
            raise AsrError(str(exc), duration=_reported_duration(payload)) from exc
        return payload


class BailianAsrProvider:
    """阿里云百炼 Qwen-Audio-ASR 原生接口适配器，返回带时间戳的分段。"""

    name = "bailian"
    ENDPOINT_PATH = "/api/v1/services/aigc/multimodal-generation/generation"
    MAX_ENCODED_BYTES = 9_500_000

    def __init__(
        self,
        base_url: str,
        model: str,
        *,
        api_key: str | None = None,
        timeout: float = 600.0,
        sample_rate: int = 16000,
    ):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.timeout = timeout
        self.sample_rate = sample_rate

    def transcribe(
        self, audio_path: Path, *, language: str = "ja", before_submit: Callable[[], None] | None = None,
    ) -> dict:
        url = self._endpoint()
        data_uri, audio_format = _encode_audio(audio_path, self.MAX_ENCODED_BYTES)
        body = {
            "model": self.model,
            "input": {
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "input_audio",
                                "input_audio": {"data": data_uri},
                            }
                        ],
                    }
                ]
            },
            "parameters": {
                "format": audio_format,
                "sample_rate": str(self.sample_rate),
                "language_hints": [language],
            },
        }
        request = urllib.request.Request(
            url,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            method="POST",
        )
        request.add_header("Content-Type", "application/json")
        request.add_header("X-DashScope-SSE", "disable")
        if self.api_key:
            request.add_header("Authorization", f"Bearer {self.api_key}")

        opener = opener_for(url)
        try:
            if before_submit:
                before_submit()
            with opener.open(request, timeout=self.timeout) as response:
                content_type = response.headers.get_content_type()
                raw = response.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace").strip()
            if _is_no_words_error(detail):
                return {
                    "language": language,
                    "text": "",
                    "segments": [],
                    "duration": None,
                }
            raise AsrError(
                f"ASR 接口返回 {exc.code}：{detail or exc.reason}", duration=_error_duration(detail),
                temporary=temporary_service_failure(exc),
            ) from exc
        except (TimeoutError, urllib.error.URLError) as exc:
            raise AsrError(f"连接 ASR 接口失败：{exc}", temporary=temporary_service_failure(exc)) from exc

        if content_type == "text/event-stream":
            output, usage = _parse_bailian_sse(raw)
        else:
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise AsrError(
                    "ASR 接口返回的不是合法 JSON：" + raw[:200].decode("utf-8", "replace")
                ) from exc
            if not payload.get("output") and payload.get("message"):
                raise AsrError(
                    f"ASR 接口返回错误：{payload.get('message')}"
                )
            output = _unwrap_output(payload.get("output") or {})
            usage = payload.get("usage") or output.get("usage") or {}

        return _bailian_payload(output, language=language, usage=usage)

    def _endpoint(self) -> str:
        if self.base_url.endswith(self.ENDPOINT_PATH):
            return self.base_url
        return self.base_url + self.ENDPOINT_PATH


def _is_no_words_error(detail: str) -> bool:
    """百炼对纯音乐/静场切片返回 400 ASR_RESPONSE_HAVE_NO_WORDS，应当视为空结果。"""
    return "ASR_RESPONSE_HAVE_NO_WORDS" in detail


def _encode_audio(audio_path: Path, max_encoded: int) -> tuple[str, str]:
    data = audio_path.read_bytes()
    audio_format = _audio_format(audio_path.suffix)
    if _base64_size(len(data)) > max_encoded:
        data, audio_format = _compress_audio(audio_path)
    encoded = base64.b64encode(data).decode("ascii")
    return f"data:{_mime_type(audio_format)};base64,{encoded}", audio_format


def _base64_size(size: int) -> int:
    return (size + 2) // 3 * 4


def _audio_format(suffix: str) -> str:
    value = suffix.lower().lstrip(".")
    if value == "mp3":
        return "mp3"
    if value in ("opus", "ogg"):
        return "opus"
    return "wav"


def _mime_type(audio_format: str) -> str:
    if audio_format == "mp3":
        return "audio/mpeg"
    if audio_format == "opus":
        return "audio/ogg"
    return "audio/wav"


def _compress_audio(audio_path: Path) -> tuple[bytes, str]:
    """超过接口大小上限时转成 48kbps 单声道 MP3，避免本地分片被拒。"""
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "asr.mp3"
        try:
            subprocess.run(
                [
                    ffmpeg_path(),
                    "-y",
                    "-v",
                    "error",
                    "-i",
                    str(audio_path),
                    "-vn",
                    "-ac",
                    "1",
                    "-ar",
                    "16000",
                    "-b:a",
                    "48k",
                    str(out),
                ],
                check=True,
                capture_output=True,
                text=True,
            )
        except subprocess.CalledProcessError as exc:
            raise AsrError(f"压缩音频失败：{(exc.stderr or '').strip()[:300]}") from exc
        return out.read_bytes(), "mp3"


def _parse_bailian_sse(raw: bytes) -> tuple[dict, dict]:
    sentences: dict[int, dict] = {}
    text = ""
    usage: dict = {}
    for line in raw.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        data = line[len("data:") :].strip()
        if not data or data == "[DONE]":
            continue
        try:
            event = json.loads(data)
        except json.JSONDecodeError:
            continue
        if isinstance(event.get("usage"), dict):
            usage = event["usage"]
        output = _unwrap_output(event.get("output") or {})
        if isinstance(output.get("usage"), dict):
            usage = output["usage"]
        if isinstance(output.get("text"), str):
            text = output["text"]
        _merge_sentence(sentences, output.get("sentence"))
        for sentence in output.get("sentences") or []:
            _merge_sentence(sentences, sentence)
    merged = [sentences[key] for key in sorted(sentences)]
    return {"sentences": merged, "text": text}, usage


def _unwrap_output(output: dict) -> dict:
    """百炼真实响应会把结果再包一层 output.output，这里统一摊平。"""
    nested = output.get("output")
    if isinstance(nested, dict) and (
        "sentence" in nested or "sentences" in nested
    ):
        merged = dict(nested)
        for key, value in output.items():
            if key != "output":
                merged.setdefault(key, value)
        return merged
    return output


def _merge_sentence(store: dict[int, dict], sentence) -> None:
    if not isinstance(sentence, dict):
        return
    sentence_id = sentence.get("sentence_id")
    if not isinstance(sentence_id, int):
        return
    current = dict(store.get(sentence_id) or {})
    current.update({key: value for key, value in sentence.items() if value is not None})
    store[sentence_id] = current


def _bailian_payload(output: dict, *, language: str, usage: dict) -> dict:
    sentences = output.get("sentences")
    if not isinstance(sentences, list) or not sentences:
        single = output.get("sentence")
        sentences = [single] if isinstance(single, dict) else []

    segments = []
    for sentence in sentences:
        if isinstance(sentence, dict):
            segments.extend(_sentence_segments(sentence))

    text = str(output.get("text") or "").strip()
    if not text:
        text = "".join(segment["text"] for segment in segments)
    duration = None
    if isinstance(usage, dict) and isinstance(usage.get("duration"), (int, float)):
        duration = float(usage["duration"])
    return {
        "language": language,
        "text": text,
        "segments": segments,
        "duration": duration,
    }


def _sentence_segments(sentence: dict) -> list[dict]:
    """把百炼返回的一整句按词级标点切成字幕级分段。

    百炼对长音频往往只返回一个 ``sentence``，整段文本挂在里面；但 ``words``
    带有每个词的毫秒时间戳和标点。按标点切词可以得到句子级时间轴。
    """
    words = [word for word in sentence.get("words") or [] if isinstance(word, dict)]
    runs: list[list[dict]] = []
    current: list[dict] = []
    for word in words:
        current.append(word)
        if str(word.get("punctuation") or "").strip():
            runs.append(current)
            current = []
    if current:
        runs.append(current)

    segments = []
    for run in runs:
        text = "".join(
            str(word.get("text") or "") + str(word.get("punctuation") or "")
            for word in run
        ).strip()
        if not text:
            continue
        start_ms = _first_time(run, "begin_time")
        end_ms = _last_time(run, "end_time")
        if start_ms is None or end_ms is None:
            continue
        segments.append(_segment(start_ms, end_ms, text))

    if segments:
        return segments

    text = str(sentence.get("text") or "").strip()
    start_ms = sentence.get("begin_time")
    end_ms = sentence.get("end_time")
    if end_ms is None:
        word_ends = [
            word.get("end_time")
            for word in words
            if isinstance(word.get("end_time"), (int, float))
        ]
        end_ms = max(word_ends) if word_ends else None
    if text and isinstance(start_ms, (int, float)) and isinstance(end_ms, (int, float)):
        return [_segment(start_ms, end_ms, text)]
    return []


def _first_time(words: list[dict], key: str) -> float | None:
    for word in words:
        value = word.get(key)
        if isinstance(value, (int, float)):
            return float(value)
    return None


def _last_time(words: list[dict], key: str) -> float | None:
    for word in reversed(words):
        value = word.get(key)
        if isinstance(value, (int, float)):
            return float(value)
    return None


def _segment(start_ms: float, end_ms: float, text: str) -> dict:
    start = max(0.0, float(start_ms) / 1000.0)
    end = float(end_ms) / 1000.0
    if end <= start:
        end = start + 0.01
    return {"start": round(start, 3), "end": round(end, 3), "text": text}


def transcribe_job(
    job_dir: Path,
    provider: AsrProvider,
    *,
    language: str = "ja",
    price_per_hour_usd: float = 0.0,
    workers: int = DEFAULT_ASR_WORKERS,
    artifact_dir: Path | None = None,
    cache_only: bool = False,
    paid: PaidRequests | None = None,
) -> dict | None:
    """Transcribe prepared audio, optionally scoped to a cut on the same job budget."""
    if workers < 1 or workers > 16:
        raise ClipkitError("并行转写数必须在 1 到 16 之间")
    job = load_job(job_dir)
    state = load_state(job_dir)
    data_dir = artifact_dir or job_dir
    artifact = (data_dir / TRANSCRIPT_PATH).relative_to(job_dir).as_posix()
    step_name = "transcribe" if artifact_dir is None else f"transcribe:{data_dir.relative_to(job_dir).as_posix()}"
    manifest_path = data_dir / AUDIO_MANIFEST_PATH
    if not manifest_path.is_file():
        if cache_only:
            return None
        raise ClipkitError("还没有音频切片，请先运行 clipkit audio")

    manifest_bytes = manifest_path.read_bytes()
    step_fingerprint = fingerprint(
        {
            "cache_version": CACHE_VERSION,
            "audio": hashlib.sha256(manifest_bytes).hexdigest(),
            "provider": provider.name,
            "model": provider.model,
            "language": language,
            "price_per_hour_usd": price_per_hour_usd,
        }
    )
    transcript_path = job_dir / artifact
    step = state.get("steps", {}).get(step_name, {})
    if (
        step.get("status") == "done"
        and step.get("input_fingerprint") == step_fingerprint
        and transcript_path.is_file()
    ):
        return _result(job_dir, job, read_json(transcript_path), reused=True, artifact=artifact)
    if cache_only:
        return None

    manifest = json.loads(manifest_bytes)
    if not paid:
        ensure_budget(state, "语音识别")
    step = {
        "status": "running",
        "input_fingerprint": step_fingerprint,
        "artifact": None,
        "started_at": now(),
        "finished_at": None,
        "duration_seconds": None,
        "cost_usd": step.get("cost_usd", 0.0) if paid else 0.0,
        "error": None,
    }
    state.setdefault("steps", {})[step_name] = step
    save_state(job_dir, state)

    started = time.perf_counter()
    try:
        transcript = _run_transcription(
            job_dir,
            manifest,
            provider,
            language,
            price_per_hour_usd,
            state,
            data_dir=data_dir,
            step_name=step_name,
            workers=workers,
            paid=paid,
        )
        step.update(
            status="done",
            artifact=artifact,
            finished_at=now(),
            duration_seconds=round(time.perf_counter() - started, 3),
            summary={
                "transcript": artifact,
                "segment_count": len(transcript["segments"]),
                "chunk_count": len(transcript["chunks"]),
                "cost_usd": transcript["cost_usd"],
            },
        )
        if not paid:
            step["cost_usd"] = transcript["cost_usd"]
    except Exception as exc:
        step.update(
            status="failed",
            finished_at=now(),
            duration_seconds=round(time.perf_counter() - started, 3),
            error=str(exc),
        )
        if not paid:
            step["cost_usd"] = _cached_cost(data_dir, manifest, provider, language, price_per_hour_usd)
        recompute_budget(state)
        save_state(job_dir, state)
        if isinstance(exc, ClipkitError):
            raise
        raise ClipkitError(f"语音识别失败：{exc}") from exc

    recompute_budget(state)
    save_state(job_dir, state)
    return _result(job_dir, job, transcript, reused=False, artifact=artifact)


def _run_transcription(
    job_dir: Path,
    manifest: dict,
    provider: AsrProvider,
    language: str,
    price_per_hour_usd: float,
    state: dict,
    *,
    data_dir: Path,
    step_name: str,
    workers: int = DEFAULT_ASR_WORKERS,
    paid: PaidRequests | None = None,
) -> dict:
    asr_dir = data_dir / ASR_DIR
    asr_dir.mkdir(parents=True, exist_ok=True)

    items = []
    for chunk in manifest["chunks"]:
        index = chunk["index"]
        audio_path = data_dir / chunk["path"]
        if not audio_path.is_file():
            raise ClipkitError(f"找不到音频切片：{audio_path}")

        chunk_sha = _sha256_file(audio_path)
        raw_path = asr_dir / f"chunk_{index:03d}.json"
        meta_path = asr_dir / f"chunk_{index:03d}.meta.json"
        raw, meta = _load_cached_chunk(
            raw_path, meta_path, provider, language, chunk_sha
        )
        items.append(
            {
                "chunk": chunk,
                "index": index,
                "chunk_sha": chunk_sha,
                "audio_path": audio_path,
                "raw_path": raw_path,
                "meta_path": meta_path,
                "raw": raw,
                "meta": meta,
                "from_cache": raw is not None,
            }
        )

    pending = [item for item in items if not item["from_cache"]]
    if pending:
        note = "继续调用语音识别"
        estimated_new_cost = sum(
            float(item["chunk"]["duration_seconds"]) / 3600 * price_per_hour_usd for item in pending
        )
        if paid:
            paid.admit(state, note, estimated_usd=estimated_new_cost)
        else:
            budget_gate(state, float(state["budget"]["spent_usd"]) + estimated_new_cost, note)

        def transcribe(item: dict) -> dict:
            if not paid:
                return provider.transcribe(item["audio_path"], language=language)
            estimated_duration = float(item["chunk"]["duration_seconds"])

            def admit() -> None:
                paid.admit(state, note, estimated_usd=estimated_duration / 3600 * price_per_hour_usd)

            def bill(duration: float) -> None:
                paid.bill(job_dir, state, step_name, duration / 3600 * price_per_hour_usd)

            admit()
            try:
                if isinstance(provider, (HttpAsrProvider, BailianAsrProvider)):
                    raw = provider.transcribe(item["audio_path"], language=language, before_submit=admit)
                else:
                    raw = provider.transcribe(item["audio_path"], language=language)
            except AsrError as exc:
                if exc.duration is not None:
                    bill(exc.duration)
                raise
            except TimeoutError as exc:
                raise AsrError("ASR 接口超时", temporary=True) from exc
            duration = _reported_duration(raw)
            bill(estimated_duration if duration is None else duration)
            return raw

        def run_chunk(item: dict) -> None:
            _transcribe_chunk(item, provider, language, transcribe, use_reported_duration=paid is not None)

        if workers == 1 or len(pending) == 1:
            for item in pending:
                run_chunk(item)
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [pool.submit(run_chunk, item) for item in pending]
                try:
                    for future in as_completed(futures):
                        future.result()
                except Exception:
                    for future in futures:
                        future.cancel()
                    raise

    segments = []
    chunk_records = []
    total_cost = 0.0
    for item in items:
        chunk = item["chunk"]
        index = item["index"]
        raw = item["raw"]
        meta = item["meta"]
        from_cache = item["from_cache"]

        duration = float(
            meta.get("duration_seconds", chunk["duration_seconds"])
        )
        cost = round(duration / 3600 * price_per_hour_usd, 6)
        total_cost += cost

        chunk_segments = []
        for source in raw.get("segments", []):
            text = str(source.get("text", "")).strip()
            if not text:
                continue
            start = float(source["start"]) + float(chunk["start"])
            end = float(source["end"]) + float(chunk["start"])
            if end <= start:
                end = start + 0.01
            segment = {
                "index": len(segments),
                "start": round(start, 3),
                "end": round(end, 3),
                "text": text,
                "chunk_index": index,
            }
            segments.append(segment)
            chunk_segments.append(segment)

        chunk_records.append(
            {
                "index": index,
                "start": chunk["start"],
                "end": chunk["end"],
                "duration_seconds": chunk["duration_seconds"],
                "segment_count": len(chunk_segments),
                "cost_usd": cost,
                "cached": from_cache,
            }
        )

    transcript = {
        "schema_version": SCHEMA_VERSION,
        "language": language,
        "provider": provider.name,
        "model": provider.model,
        "duration_seconds": manifest["duration_seconds"],
        "segments": segments,
        "chunks": chunk_records,
        "cost_usd": round(total_cost, 6),
    }
    write_json(data_dir / TRANSCRIPT_PATH, transcript)
    return transcript


def _load_cached_chunk(
    raw_path: Path,
    meta_path: Path,
    provider: AsrProvider,
    language: str,
    chunk_sha: str,
) -> tuple[dict | None, dict | None]:
    if not raw_path.is_file() or not meta_path.is_file():
        return None, None
    try:
        raw = read_json(raw_path)
        meta = read_json(meta_path)
    except (OSError, ValueError):
        return None, None
    if (
        meta.get("cache_version") == CACHE_VERSION
        and meta.get("provider") == provider.name
        and meta.get("model") == provider.model
        and meta.get("language") == language
        and meta.get("chunk_sha256") == chunk_sha
    ):
        return raw, meta
    return None, None


def _error_duration(body: str) -> float | None:
    try:
        return _reported_duration(json.loads(body))
    except ValueError:
        return None


def _reported_duration(raw: object) -> float | None:
    if not isinstance(raw, dict):
        return None
    usage = raw.get("usage")
    for value in (usage.get("duration") if isinstance(usage, dict) else None, raw.get("duration")):
        if type(value) in (int, float) and 0 <= value < float("inf"):
            return float(value)
    return None


def _transcribe_chunk(
    item: dict, provider: AsrProvider, language: str, request: Callable[[dict], dict],
    *, use_reported_duration: bool,
) -> None:
    chunk = item["chunk"]
    raw = request(item)
    duration = _reported_duration(raw) if use_reported_duration else None
    meta = {
        "cache_version": CACHE_VERSION,
        "provider": provider.name,
        "model": provider.model,
        "language": language,
        "chunk_index": item["index"],
        "chunk_sha256": item["chunk_sha"],
        "duration_seconds": float(chunk["duration_seconds"]) if duration is None else duration,
        "requested_at": now(),
    }
    write_json(item["raw_path"], raw)
    write_json(item["meta_path"], meta)
    item["raw"] = raw
    item["meta"] = meta


def _cached_cost(
    job_dir: Path,
    manifest: dict,
    provider: AsrProvider,
    language: str,
    price_per_hour_usd: float,
) -> float:
    total = 0.0
    asr_dir = job_dir / ASR_DIR
    for chunk in manifest["chunks"]:
        meta_path = asr_dir / f"chunk_{chunk['index']:03d}.meta.json"
        if not meta_path.is_file():
            continue
        try:
            meta = read_json(meta_path)
        except (OSError, ValueError):
            continue
        if (
            meta.get("cache_version") != CACHE_VERSION
            or meta.get("provider") != provider.name
            or meta.get("model") != provider.model
            or meta.get("language") != language
        ):
            continue
        audio_path = job_dir / chunk["path"]
        if not audio_path.is_file():
            continue
        if meta.get("chunk_sha256") != _sha256_file(audio_path):
            continue
        duration = float(meta.get("duration_seconds") or chunk["duration_seconds"])
        total += duration / 3600 * price_per_hour_usd
    return round(total, 6)


def _validate_payload(payload: dict) -> None:
    if not isinstance(payload, dict):
        raise AsrError("ASR 接口返回的不是 JSON 对象")
    segments = payload.get("segments")
    if not isinstance(segments, list):
        raise AsrError("ASR 接口响应缺少 segments 列表")
    for segment in segments:
        if not isinstance(segment, dict) or "start" not in segment or "end" not in segment:
            raise AsrError("ASR 接口返回的分段缺少 start/end")


def _multipart_body(audio_path: Path, fields: dict) -> tuple[bytes, str]:
    boundary = "----clipkit" + uuid.uuid4().hex
    parts = []
    for name, value in fields.items():
        parts.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                f"{value}\r\n"
            ).encode("utf-8")
        )
    parts.append(
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; '
            f'filename="{audio_path.name}"\r\n'
            "Content-Type: audio/wav\r\n\r\n"
        ).encode("utf-8")
    )
    parts.append(audio_path.read_bytes())
    parts.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _result(job_dir: Path, job: dict, transcript: dict, reused: bool, *, artifact: str) -> dict:
    return {
        "ok": True,
        "job_id": job.get("job_id", job_dir.name),
        "job_dir": str(job_dir),
        "reused": reused,
        "transcript": artifact,
        "language": transcript.get("language"),
        "provider": transcript.get("provider"),
        "model": transcript.get("model"),
        "segment_count": len(transcript.get("segments", [])),
        "chunk_count": len(transcript.get("chunks", [])),
        "cost_usd": transcript.get("cost_usd", 0.0),
    }
