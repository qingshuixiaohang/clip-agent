import subprocess
import time
from pathlib import Path

from .errors import ClipkitError
from .jobio import (
    fingerprint,
    load_job,
    load_state,
    now,
    read_json,
    save_state,
    write_json,
)
from .media import ffmpeg_path

FRAMES_DIR = "artifacts/frames"
SCHEMA_VERSION = 1


def extract_frames(
    job_dir: Path,
    *,
    start: float,
    end: float,
    count: int = 8,
    width: int = 640,
) -> dict:
    if count < 1 or count > 24:
        raise ClipkitError("帧数必须在 1 到 24 之间")
    if width < 0:
        raise ClipkitError("宽度不能为负数")
    if start < 0:
        raise ClipkitError("开始时间不能为负数")
    if end <= start:
        raise ClipkitError("结束时间必须大于开始时间")

    job = load_job(job_dir)
    state = load_state(job_dir)
    video = Path(job["input"]["path"])
    if not video.is_file():
        raise ClipkitError(f"找不到视频文件：{video}")

    probe = state.get("steps", {}).get("probe", {}).get("summary") or {}
    duration = float(probe.get("duration_seconds") or 0.0)
    if duration <= 0:
        raise ClipkitError("还没有视频信息，请先运行 clipkit run")
    if start >= duration:
        raise ClipkitError("开始时间超过视频长度")
    start = round(start, 3)
    end = round(min(end, duration), 3)

    key = (
        f"f{int(round(start * 1000)):09d}-"
        f"{int(round(end * 1000)):09d}-c{count}-w{width}"
    )
    request_dir = job_dir / FRAMES_DIR / key
    manifest_path = request_dir / "manifest.json"
    relative_manifest = manifest_path.relative_to(job_dir).as_posix()
    step_fingerprint = fingerprint(
        {
            "video": job["input_fingerprint"],
            "start": round(start, 3),
            "end": round(end, 3),
            "count": int(count),
            "width": int(width),
        }
    )

    if manifest_path.is_file():
        try:
            manifest = read_json(manifest_path)
        except (OSError, ValueError):
            manifest = None
        if manifest is not None and _manifest_matches(
            manifest, job["input_fingerprint"], start, end, count, width
        ) and all(
            (job_dir / frame["path"]).is_file()
            for frame in manifest.get("frames", [])
        ):
            _record_step(
                state, step_fingerprint, relative_manifest, manifest, 0.0
            )
            save_state(job_dir, state)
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
    state.setdefault("steps", {})["frames"] = step
    save_state(job_dir, state)

    started = time.perf_counter()
    try:
        request_dir.mkdir(parents=True, exist_ok=True)
        for old in request_dir.glob("frame_*.jpg"):
            old.unlink()

        span = end - start
        times = [
            start + (index + 0.5) * span / count for index in range(count)
        ]
        frames = []
        ffmpeg = ffmpeg_path()
        for index, frame_time in enumerate(times):
            relative = (
                Path(FRAMES_DIR) / key / f"frame_{index:03d}.jpg"
            ).as_posix()
            frame_path = job_dir / relative
            command = [
                ffmpeg,
                "-y",
                "-v",
                "error",
                "-ss",
                f"{frame_time:.3f}",
                "-i",
                str(video),
                "-frames:v",
                "1",
                "-q:v",
                "2",
            ]
            if width > 0:
                command += ["-vf", f"scale={width}:-2"]
            command.append(str(frame_path))
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            if result.returncode != 0 or not frame_path.is_file():
                message = (
                    result.stderr.strip() or f"ffmpeg 退出码 {result.returncode}"
                )
                raise ClipkitError(f"抽第 {index} 帧失败：{message}")
            frames.append(
                {
                    "index": index,
                    "time": round(frame_time, 3),
                    "path": relative,
                }
            )

        manifest = {
            "schema_version": SCHEMA_VERSION,
            "video_fingerprint": job["input_fingerprint"],
            "start": round(start, 3),
            "end": round(end, 3),
            "count": int(count),
            "width": int(width),
            "frames": frames,
        }
        write_json(manifest_path, manifest)
        _record_step(
            state,
            step_fingerprint,
            relative_manifest,
            manifest,
            round(time.perf_counter() - started, 3),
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
        raise ClipkitError(f"抽帧失败：{exc}") from exc

    save_state(job_dir, state)
    return _result(job_dir, job, manifest, reused=False)


def _manifest_matches(
    manifest: dict,
    video_fingerprint: str,
    start: float,
    end: float,
    count: int,
    width: int,
) -> bool:
    return (
        manifest.get("video_fingerprint") == video_fingerprint
        and abs(float(manifest.get("start", -1)) - start) < 1e-6
        and abs(float(manifest.get("end", -1)) - end) < 1e-6
        and int(manifest.get("count", -1)) == int(count)
        and int(manifest.get("width", -1)) == int(width)
    )


def _record_step(
    state: dict,
    step_fingerprint: str,
    relative_manifest: str,
    manifest: dict,
    duration_seconds: float,
) -> None:
    step = state.setdefault("steps", {}).setdefault("frames", {})
    step.update(
        status="done",
        input_fingerprint=step_fingerprint,
        artifact=relative_manifest,
        started_at=step.get("started_at") or now(),
        finished_at=now(),
        duration_seconds=duration_seconds,
        cost_usd=0.0,
        error=None,
        summary={
            "start": manifest.get("start"),
            "end": manifest.get("end"),
            "count": manifest.get("count"),
            "width": manifest.get("width"),
            "frame_count": len(manifest.get("frames", [])),
        },
    )


def _result(job_dir: Path, job: dict, manifest: dict, reused: bool) -> dict:
    return {
        "ok": True,
        "job_id": job.get("job_id", job_dir.name),
        "job_dir": str(job_dir),
        "reused": reused,
        "manifest": (
            Path(FRAMES_DIR)
            / f"f{int(round(manifest['start'] * 1000)):09d}-"
            f"{int(round(manifest['end'] * 1000)):09d}-"
            f"c{manifest['count']}-w{manifest['width']}"
            / "manifest.json"
        ).as_posix(),
        "start": manifest.get("start"),
        "end": manifest.get("end"),
        "count": manifest.get("count"),
        "width": manifest.get("width"),
        "frame_count": len(manifest.get("frames", [])),
        "frames": manifest.get("frames", []),
    }
