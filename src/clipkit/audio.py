import re
import subprocess
import time
import wave
from pathlib import Path

from .errors import ClipkitError
from .jobio import (
    fingerprint,
    load_job,
    load_state,
    now,
    read_json,
    recompute_budget,
    save_state,
    write_json,
)
from .media import ffmpeg_path

AUDIO_DIR = "artifacts/audio"
AUDIO_PATH = f"{AUDIO_DIR}/audio.wav"
MANIFEST_PATH = f"{AUDIO_DIR}/chunks.json"

SCHEMA_VERSION = 1


def prepare_audio(
    job_dir: Path,
    *,
    max_chunk_seconds: float = 270.0,
    min_chunk_seconds: float = 30.0,
    search_window_seconds: float = 30.0,
    silence_noise_db: float = -35.0,
    silence_min_seconds: float = 0.5,
    source_range: tuple[float, float] | None = None,
) -> dict:
    """抽取音频，按静音处切片，并记录进度。"""
    job = load_job(job_dir)
    state = load_state(job_dir)
    config = {
        "max_chunk_seconds": float(max_chunk_seconds),
        "min_chunk_seconds": float(min_chunk_seconds),
        "search_window_seconds": float(search_window_seconds),
        "silence_noise_db": float(silence_noise_db),
        "silence_min_seconds": float(silence_min_seconds),
    }
    inputs = {"video": job["input_fingerprint"], "config": config}
    if source_range is not None:
        inputs["source_range"] = source_range
    step_fingerprint = fingerprint(inputs)
    manifest_path = job_dir / MANIFEST_PATH
    step = state.get("steps", {}).get("audio", {})
    if (
        step.get("status") == "done"
        and step.get("input_fingerprint") == step_fingerprint
        and manifest_path.is_file()
    ):
        manifest = read_json(manifest_path)
        if all(
            (job_dir / chunk["path"]).is_file()
            for chunk in manifest.get("chunks", [])
        ):
            return _result(job_dir, job, manifest, reused=True)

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
    state.setdefault("steps", {})["audio"] = step
    save_state(job_dir, state)

    started = time.perf_counter()
    try:
        manifest = _build_audio(job_dir, Path(job["input"]["path"]), config, source_range)
        step.update(
            status="done",
            artifact=MANIFEST_PATH,
            finished_at=now(),
            duration_seconds=round(time.perf_counter() - started, 3),
            summary={
                "audio": AUDIO_PATH,
                "duration_seconds": manifest["duration_seconds"],
                "chunk_count": len(manifest["chunks"]),
            },
        )
    except Exception as exc:
        step.update(
            status="failed",
            finished_at=now(),
            duration_seconds=round(time.perf_counter() - started, 3),
            error=str(exc),
        )
        save_state(job_dir, state)
        if isinstance(exc, ClipkitError):
            raise
        raise ClipkitError(f"抽音频失败：{exc}") from exc

    recompute_budget(state)
    save_state(job_dir, state)
    return _result(job_dir, job, manifest, reused=False)


def _build_audio(job_dir: Path, video: Path, config: dict, source_range: tuple[float, float] | None) -> dict:
    audio_dir = job_dir / AUDIO_DIR
    audio_dir.mkdir(parents=True, exist_ok=True)
    audio_path = job_dir / AUDIO_PATH

    _extract_audio(video, audio_path, source_range)
    duration = _wav_duration(audio_path)
    silences = _detect_silences(
        audio_path,
        duration,
        config["silence_noise_db"],
        config["silence_min_seconds"],
    )
    spans = _plan_chunks(
        duration,
        silences,
        config["max_chunk_seconds"],
        config["min_chunk_seconds"],
        config["search_window_seconds"],
    )

    for old in audio_dir.glob("chunk_*.wav"):
        old.unlink()

    chunks = []
    for index, (start, end) in enumerate(spans):
        relative = f"{AUDIO_DIR}/chunk_{index:03d}.wav"
        _write_chunk(audio_path, job_dir / relative, start, end - start)
        chunks.append(
            {
                "index": index,
                "start": round(start, 3),
                "end": round(end, 3),
                "duration_seconds": round(end - start, 3),
                "path": relative,
            }
        )

    manifest = {
        "schema_version": SCHEMA_VERSION,
        "audio": AUDIO_PATH,
        "sample_rate": 16000,
        "channels": 1,
        "duration_seconds": round(duration, 3),
        "silences": [
            {"start": round(start, 3), "end": round(end, 3)}
            for start, end in silences
        ],
        "chunking": config,
        "chunks": chunks,
    }
    if source_range is not None:
        manifest["source_range"] = source_range
    write_json(job_dir / MANIFEST_PATH, manifest)
    return manifest


def _extract_audio(video: Path, audio_path: Path, source_range: tuple[float, float] | None) -> None:
    ffmpeg = ffmpeg_path()
    seek, limit = [], []
    if source_range is not None:
        start, end = source_range
        seek, limit = ["-ss", f"{start:.3f}"], ["-t", f"{end - start:.3f}", "-map", "0:a:0"]
    result = subprocess.run(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            *seek,
            "-i",
            str(video),
            *limit,
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            str(audio_path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0 or not audio_path.is_file():
        message = result.stderr.strip() or f"ffmpeg 退出码 {result.returncode}"
        raise ClipkitError(f"抽音频失败：{message}")


def _detect_silences(
    audio_path: Path,
    duration: float,
    noise_db: float,
    min_seconds: float,
) -> list[tuple[float, float]]:
    ffmpeg = ffmpeg_path()
    result = subprocess.run(
        [
            ffmpeg,
            "-hide_banner",
            "-nostats",
            "-i",
            str(audio_path),
            "-af",
            f"silencedetect=noise={noise_db}dB:d={min_seconds}",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        message = result.stderr.strip() or f"ffmpeg 退出码 {result.returncode}"
        raise ClipkitError(f"检测静音失败：{message}")

    starts = [
        float(value)
        for value in re.findall(
            r"silence_start:\s*(-?\d+(?:\.\d+)?)", result.stderr
        )
    ]
    ends = [
        float(value)
        for value in re.findall(
            r"silence_end:\s*(-?\d+(?:\.\d+)?)", result.stderr
        )
    ]
    if len(ends) < len(starts):
        ends.append(duration)

    return [
        (start, min(end, duration))
        for start, end in zip(starts, ends)
        if end > start
    ]


def _plan_chunks(
    duration: float,
    silences: list[tuple[float, float]],
    max_chunk_seconds: float,
    min_chunk_seconds: float,
    search_window_seconds: float,
) -> list[tuple[float, float]]:
    if max_chunk_seconds <= 0:
        raise ClipkitError("每段最长时长必须大于 0")
    if min_chunk_seconds >= max_chunk_seconds:
        raise ClipkitError("每段最短时长必须小于最长时长")

    spans: list[tuple[float, float]] = []
    start = 0.0
    while start < duration - 1e-6:
        remaining = duration - start
        if remaining <= max_chunk_seconds + 1e-9:
            spans.append((start, duration))
            break

        target = start + max_chunk_seconds
        cut = target
        silence = _best_silence(
            silences, target, search_window_seconds, start + min_chunk_seconds
        )
        if silence is not None:
            silence_start, silence_end = silence
            midpoint = (silence_start + min(silence_end, duration)) / 2
            cut = min(midpoint, duration)
            if duration - cut < min_chunk_seconds:
                if silence_start > start + min_chunk_seconds:
                    cut = silence_start

        cut = min(cut, duration)
        if cut <= start + 1e-6:
            cut = min(target, duration)
        spans.append((start, cut))
        start = cut

    return spans


def _best_silence(
    silences: list[tuple[float, float]],
    target: float,
    search_window_seconds: float,
    min_start: float,
) -> tuple[float, float] | None:
    best = None
    best_distance = None
    for start, end in silences:
        if start <= min_start:
            continue
        midpoint = (start + end) / 2
        distance = abs(midpoint - target)
        if distance <= search_window_seconds and (
            best_distance is None or distance < best_distance
        ):
            best = (start, end)
            best_distance = distance
    return best


def _write_chunk(
    audio_path: Path, chunk_path: Path, start: float, duration: float
) -> None:
    ffmpeg = ffmpeg_path()
    result = subprocess.run(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-ss",
            f"{start:.3f}",
            "-i",
            str(audio_path),
            "-t",
            f"{duration:.3f}",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            str(chunk_path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0 or not chunk_path.is_file():
        message = result.stderr.strip() or f"ffmpeg 退出码 {result.returncode}"
        raise ClipkitError(f"切音频第 {chunk_path.name} 段失败：{message}")


def _wav_duration(path: Path) -> float:
    with wave.open(str(path), "rb") as wav:
        return wav.getnframes() / wav.getframerate()


def _result(job_dir: Path, job: dict, manifest: dict, reused: bool) -> dict:
    return {
        "ok": True,
        "job_id": job.get("job_id", job_dir.name),
        "job_dir": str(job_dir),
        "reused": reused,
        "audio": manifest.get("audio"),
        "duration_seconds": manifest.get("duration_seconds"),
        "chunk_count": len(manifest.get("chunks", [])),
        "chunks": manifest.get("chunks", []),
    }
