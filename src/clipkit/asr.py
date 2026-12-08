import hashlib
import json
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from .errors import ClipkitError
from .net import opener_for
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

ASR_DIR = "artifacts/asr"
TRANSCRIPT_PATH = "artifacts/transcript.json"
AUDIO_MANIFEST_PATH = "artifacts/audio/chunks.json"

SCHEMA_VERSION = 1


class AsrError(ClipkitError):
    pass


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

    def transcribe(self, audio_path: Path, *, language: str = "ja") -> dict:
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

        try:
            with opener_for(url).open(request, timeout=self.timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace").strip()
            raise AsrError(
                f"ASR 接口返回 {exc.code}：{detail or exc.reason}"
            ) from exc
        except urllib.error.URLError as exc:
            raise AsrError(f"连接 ASR 接口失败：{exc.reason}") from exc

        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise AsrError(f"ASR 接口返回的不是合法 JSON：{exc}") from exc

        _validate_payload(payload)
        return payload


def transcribe_job(
    job_dir: Path,
    provider: HttpAsrProvider,
    *,
    language: str = "ja",
    price_per_hour_usd: float = 0.0,
) -> dict:
    job = load_job(job_dir)
    state = load_state(job_dir)
    manifest_path = job_dir / AUDIO_MANIFEST_PATH
    if not manifest_path.is_file():
        raise ClipkitError("还没有音频切片，请先运行 clipkit audio")

    manifest_bytes = manifest_path.read_bytes()
    step_fingerprint = fingerprint(
        {
            "audio": hashlib.sha256(manifest_bytes).hexdigest(),
            "provider": provider.name,
            "model": provider.model,
            "language": language,
            "price_per_hour_usd": price_per_hour_usd,
        }
    )
    transcript_path = job_dir / TRANSCRIPT_PATH
    step = state.get("steps", {}).get("transcribe", {})
    if (
        step.get("status") == "done"
        and step.get("input_fingerprint") == step_fingerprint
        and transcript_path.is_file()
    ):
        return _result(job_dir, job, read_json(transcript_path), reused=True)

    manifest = json.loads(manifest_bytes)
    ensure_budget(state, "语音识别")
    step = {
        "status": "running",
        "input_fingerprint": step_fingerprint,
        "artifact": None,
        "started_at": now(),
        "finished_at": None,
        "duration_seconds": None,
        "cost_usd": 0.0,
        "error": None,
    }
    state.setdefault("steps", {})["transcribe"] = step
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
        )
        step.update(
            status="done",
            artifact=TRANSCRIPT_PATH,
            finished_at=now(),
            duration_seconds=round(time.perf_counter() - started, 3),
            cost_usd=transcript["cost_usd"],
            summary={
                "transcript": TRANSCRIPT_PATH,
                "segment_count": len(transcript["segments"]),
                "chunk_count": len(transcript["chunks"]),
                "cost_usd": transcript["cost_usd"],
            },
        )
    except Exception as exc:
        step.update(
            status="failed",
            finished_at=now(),
            duration_seconds=round(time.perf_counter() - started, 3),
            cost_usd=_cached_cost(
                job_dir, manifest, provider, language, price_per_hour_usd
            ),
            error=str(exc),
        )
        recompute_budget(state)
        save_state(job_dir, state)
        if isinstance(exc, ClipkitError):
            raise
        raise ClipkitError(f"语音识别失败：{exc}") from exc

    recompute_budget(state)
    save_state(job_dir, state)
    return _result(job_dir, job, transcript, reused=False)


def _run_transcription(
    job_dir: Path,
    manifest: dict,
    provider: HttpAsrProvider,
    language: str,
    price_per_hour_usd: float,
    state: dict,
) -> dict:
    asr_dir = job_dir / ASR_DIR
    asr_dir.mkdir(parents=True, exist_ok=True)

    segments = []
    chunk_records = []
    total_cost = 0.0
    new_cost = 0.0
    budget = state.get("budget") or {}
    spent_before = float(budget.get("spent_usd") or 0.0)

    for chunk in manifest["chunks"]:
        index = chunk["index"]
        audio_path = job_dir / chunk["path"]
        if not audio_path.is_file():
            raise ClipkitError(f"找不到音频切片：{audio_path}")

        chunk_sha = _sha256_file(audio_path)
        raw_path = asr_dir / f"chunk_{index:03d}.json"
        meta_path = asr_dir / f"chunk_{index:03d}.meta.json"
        raw = None
        meta = None
        if raw_path.is_file() and meta_path.is_file():
            try:
                cached_raw = read_json(raw_path)
                cached_meta = read_json(meta_path)
            except (OSError, ValueError):
                cached_raw = None
                cached_meta = None
            if (
                cached_meta.get("provider") == provider.name
                and cached_meta.get("model") == provider.model
                and cached_meta.get("language") == language
                and cached_meta.get("chunk_sha256") == chunk_sha
            ):
                raw = cached_raw
                meta = cached_meta

        from_cache = raw is not None
        if raw is None:
            raw = provider.transcribe(audio_path, language=language)
            meta = {
                "provider": provider.name,
                "model": provider.model,
                "language": language,
                "chunk_index": index,
                "chunk_sha256": chunk_sha,
                "duration_seconds": float(chunk["duration_seconds"]),
                "requested_at": now(),
            }
            write_json(raw_path, raw)
            write_json(meta_path, meta)

        duration = float(meta.get("duration_seconds") or chunk["duration_seconds"])
        cost = round(duration / 3600 * price_per_hour_usd, 6)
        total_cost += cost
        if not from_cache:
            new_cost += cost
            budget_gate(
                state, spent_before + new_cost, "继续调用语音识别"
            )

        chunk_segments = []
        for source in raw.get("segments", []):
            text = str(source.get("text", "")).strip()
            if not text:
                continue
            start = float(source["start"]) + float(chunk["start"])
            end = float(source["end"]) + float(chunk["start"])
            if end <= start:
                end = start + 0.01
            item = {
                "index": len(segments),
                "start": round(start, 3),
                "end": round(end, 3),
                "text": text,
                "chunk_index": index,
            }
            segments.append(item)
            chunk_segments.append(item)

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
    write_json(job_dir / TRANSCRIPT_PATH, transcript)
    return transcript


def _cached_cost(
    job_dir: Path,
    manifest: dict,
    provider: HttpAsrProvider,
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
            meta.get("provider") != provider.name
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


def _result(job_dir: Path, job: dict, transcript: dict, reused: bool) -> dict:
    return {
        "ok": True,
        "job_id": job.get("job_id", job_dir.name),
        "job_dir": str(job_dir),
        "reused": reused,
        "transcript": TRANSCRIPT_PATH,
        "language": transcript.get("language"),
        "provider": transcript.get("provider"),
        "model": transcript.get("model"),
        "segment_count": len(transcript.get("segments", [])),
        "chunk_count": len(transcript.get("chunks", [])),
        "cost_usd": transcript.get("cost_usd", 0.0),
    }
