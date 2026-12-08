import hashlib
import re
import time
from pathlib import Path

from . import __version__
from .errors import ClipkitError
from .jobio import fingerprint, now, read_json, write_json
from .probe import probe_video

SCHEMA_VERSION = 1
BUDGET_LIMIT_USD = 3.0


def run_job(video: Path, jobs_dir: Path) -> dict:
    """为一个视频建立或复用任务文件夹，并确保视频信息已读取。"""
    video = video.expanduser()
    if not video.is_file():
        raise ClipkitError(f"找不到视频文件：{video}")
    video = video.resolve()

    stat = video.stat()
    input_info = {
        "path": str(video),
        "size_bytes": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
    }
    input_fingerprint = fingerprint(input_info)

    job_dir = _find_job_by_fingerprint(jobs_dir, input_fingerprint)
    if job_dir is not None:
        job_dir = job_dir.resolve()
        job = read_json(job_dir / "job.json")
        state = _load_or_create_state(job_dir, job["job_id"])
        probe_step = state.get("steps", {}).get("probe", {})
        artifact = probe_step.get("artifact")
        if (
            probe_step.get("status") == "done"
            and probe_step.get("input_fingerprint") == input_fingerprint
            and artifact
            and (job_dir / artifact).is_file()
        ):
            return _result(job_dir, job, state, reused=True)
    else:
        job_id = _job_id(video)
        job_dir = _allocate_job_dir(jobs_dir, job_id).resolve()
        (job_dir / "artifacts").mkdir(parents=True, exist_ok=True)
        (job_dir / "logs").mkdir(exist_ok=True)
        job = {
            "schema_version": SCHEMA_VERSION,
            "job_id": job_dir.name,
            "created_at": now(),
            "clipkit_version": __version__,
            "input": input_info,
            "input_fingerprint": input_fingerprint,
        }
        write_json(job_dir / "job.json", job)
        state = _new_state(job_dir.name)

    _run_probe(job_dir, job, state, input_fingerprint)
    return _result(job_dir, job, state, reused=False)


def load_state(job: Path, jobs_dir: Path) -> tuple[Path, dict]:
    job_dir = job if job.is_dir() else jobs_dir / job
    job_dir = job_dir.resolve()
    state_path = job_dir / "state.json"
    if not state_path.is_file():
        raise ClipkitError(f"找不到任务进度：{state_path}")
    return job_dir, read_json(state_path)


def _run_probe(job_dir: Path, job: dict, state: dict, input_fingerprint: str) -> None:
    step = {
        "status": "running",
        "input_fingerprint": input_fingerprint,
        "artifact": None,
        "started_at": now(),
        "finished_at": None,
        "duration_seconds": None,
        "cost_usd": 0.0,
        "error": None,
    }
    state.setdefault("steps", {})["probe"] = step
    write_json(job_dir / "state.json", state)

    started = time.perf_counter()
    try:
        raw, summary = probe_video(Path(job["input"]["path"]))
        write_json(job_dir / "artifacts" / "probe.json", raw)
        step.update(
            status="done",
            artifact="artifacts/probe.json",
            finished_at=now(),
            duration_seconds=round(time.perf_counter() - started, 3),
            summary=summary,
        )
    except Exception as exc:
        step.update(
            status="failed",
            finished_at=now(),
            duration_seconds=round(time.perf_counter() - started, 3),
            error=str(exc),
        )
        state["updated_at"] = now()
        write_json(job_dir / "state.json", state)
        if isinstance(exc, ClipkitError):
            raise
        raise ClipkitError(f"读取视频信息失败：{exc}") from exc

    state["updated_at"] = now()
    write_json(job_dir / "state.json", state)


def _new_state(job_id: str) -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "job_id": job_id,
        "updated_at": now(),
        "budget": {"limit_usd": BUDGET_LIMIT_USD, "spent_usd": 0.0},
        "steps": {},
    }


def _load_or_create_state(job_dir: Path, job_id: str) -> dict:
    state_path = job_dir / "state.json"
    if state_path.is_file():
        return read_json(state_path)
    state = _new_state(job_id)
    write_json(state_path, state)
    return state


def _job_id(video: Path) -> str:
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", video.stem).strip(".-_") or "video"
    stem = stem[:40]
    digest = hashlib.sha256(str(video).encode("utf-8")).hexdigest()[:8]
    return f"{stem}-{digest}"


def _allocate_job_dir(jobs_dir: Path, job_id: str) -> Path:
    jobs_dir.mkdir(parents=True, exist_ok=True)
    candidate = jobs_dir / job_id
    suffix = 2
    while candidate.exists():
        candidate = jobs_dir / f"{job_id}-{suffix}"
        suffix += 1
    return candidate


def _find_job_by_fingerprint(jobs_dir: Path, input_fingerprint: str) -> Path | None:
    if not jobs_dir.is_dir():
        return None
    for job_json in sorted(jobs_dir.glob("*/job.json")):
        try:
            job = read_json(job_json)
        except (OSError, ValueError):
            continue
        if job.get("input_fingerprint") == input_fingerprint:
            return job_json.parent
    return None


def _result(job_dir: Path, job: dict, state: dict, reused: bool) -> dict:
    probe = state.get("steps", {}).get("probe", {})
    return {
        "ok": True,
        "job_id": job.get("job_id", job_dir.name),
        "job_dir": str(job_dir),
        "reused": reused,
        "video": probe.get("summary"),
        "steps": {
            name: step.get("status") for name, step in state.get("steps", {}).items()
        },
    }
