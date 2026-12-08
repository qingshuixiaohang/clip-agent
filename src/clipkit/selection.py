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

SELECTION_PATH = "artifacts/selection.json"
TRANSCRIPT_PATH = "artifacts/transcript.json"
CANDIDATES_PATH = "artifacts/candidates.json"
SCHEMA_VERSION = 1


def select_moment(
    job_dir: Path,
    *,
    start: float,
    end: float,
    title: str,
    reason: str,
    evidence: list[str],
    candidate_id: str | None = None,
    core_seconds: float | None = None,
    confidence: float = 0.7,
    min_seconds: float = 10.0,
    max_seconds: float = 0.0,
    long_reason: str = "",
) -> dict:
    if start < 0:
        raise ClipkitError("开始时间不能为负数")
    if end <= start:
        raise ClipkitError("结束时间必须大于开始时间")
    if min_seconds <= 0 or (
        max_seconds > 0 and max_seconds < min_seconds
    ):
        raise ClipkitError("片段长度上下限不合法")
    if not 0 <= confidence <= 1:
        raise ClipkitError("置信度必须在 0 到 1 之间")
    if not title.strip():
        raise ClipkitError("标题不能为空")
    if not reason.strip():
        raise ClipkitError("选择理由不能为空")
    clean_evidence = [item.strip() for item in evidence if item.strip()]
    if not clean_evidence:
        raise ClipkitError("至少要给一条证据（转写原句或画面说明）")

    job = load_job(job_dir)
    state = load_state(job_dir)
    transcript_path = job_dir / TRANSCRIPT_PATH
    if not transcript_path.is_file():
        raise ClipkitError("还没有转写结果，请先运行 clipkit prepare")
    transcript = read_json(transcript_path)
    segments = transcript.get("segments") or []

    duration = float(transcript.get("duration_seconds") or 0.0)
    probe = state.get("steps", {}).get("probe", {}).get("summary") or {}
    duration = float(probe.get("duration_seconds") or duration)
    if duration <= 0:
        raise ClipkitError("读不到视频时长")
    if start >= duration:
        raise ClipkitError("开始时间超过视频长度")
    requested_start = start
    requested_end = min(end, duration)
    end = requested_end

    lines = [
        segment
        for segment in segments
        if float(segment["end"]) > start and float(segment["start"]) < end
    ]
    if not lines:
        raise ClipkitError("这个时间段里没有任何字幕，换一个位置")

    start, end, adjusted = _snap_boundaries(lines, start, end, duration)
    if core_seconds is not None and not start <= core_seconds < end:
        raise ClipkitError("核心时刻必须位于成片范围内")
    core = {} if core_seconds is None else {"core_seconds": float(core_seconds)}
    length = end - start
    if length < min_seconds:
        raise ClipkitError(
            f"片段只有 {length:.1f} 秒，短于下限 {min_seconds:.0f} 秒"
        )
    if length > 900 and not long_reason.strip():
        raise ClipkitError(
            "片段超过 15 分钟，请用 --long-reason 说明为什么不能剪短"
        )
    if max_seconds > 0 and length > max_seconds:
        raise ClipkitError(
            f"片段有 {length:.1f} 秒，超过上限 {max_seconds:.0f} 秒"
        )

    candidate = None
    if candidate_id:
        candidates_path = job_dir / CANDIDATES_PATH
        if not candidates_path.is_file():
            raise ClipkitError("还没有候选列表，不能按候选编号选择")
        candidates = read_json(candidates_path).get("candidates") or []
        candidate = next(
            (
                item
                for item in candidates
                if item.get("id") == candidate_id
            ),
            None,
        )
        if candidate is None:
            raise ClipkitError(f"候选列表里没有 {candidate_id}")

    step_fingerprint = fingerprint(
        {
            "video": job["input_fingerprint"],
            "start": round(start, 3),
            "end": round(end, 3),
            "title": title.strip(),
            "reason": reason.strip(),
            "evidence": clean_evidence,
            "candidate_id": candidate_id,
            "confidence": float(confidence),
            "min_seconds": float(min_seconds),
            "max_seconds": float(max_seconds),
            "long_reason": long_reason.strip(),
            **core,
        }
    )
    selection_path = job_dir / SELECTION_PATH
    step = state.get("steps", {}).get("select", {})
    if (
        step.get("status") == "done"
        and step.get("input_fingerprint") == step_fingerprint
        and selection_path.is_file()
    ):
        return _result(job_dir, job, read_json(selection_path), reused=True)

    selection = {
        "schema_version": SCHEMA_VERSION,
        "video_fingerprint": job["input_fingerprint"],
        "start": round(start, 3),
        "end": round(end, 3),
        "requested_start": round(requested_start, 3),
        "requested_end": round(requested_end, 3),
        "boundaries_adjusted": adjusted,
        "duration_seconds": round(length, 3),
        "title": title.strip(),
        "reason": reason.strip(),
        "long_reason": long_reason.strip(),
        "confidence": float(confidence),
        "evidence": clean_evidence,
        "candidate_id": candidate_id,
        "candidate": candidate,
        "line_count": len(lines),
        "created_at": now(),
        **core,
    }
    write_json(selection_path, selection)
    state.setdefault("steps", {})["select"] = {
        "status": "done",
        "input_fingerprint": step_fingerprint,
        "artifact": SELECTION_PATH,
        "started_at": now(),
        "finished_at": now(),
        "duration_seconds": 0.0,
        "cost_usd": 0.0,
        "error": None,
        "summary": {
            "start": selection["start"],
            "end": selection["end"],
            "title": selection["title"],
        },
    }
    save_state(job_dir, state)
    return _result(job_dir, job, selection, reused=False)


def reject_moment(
    job_dir: Path,
    *,
    reason: str,
    evidence: list[str],
) -> dict:
    """记录「整场没有值得剪的片段」；仍然要求给出真实依据。"""
    if not reason.strip():
        raise ClipkitError("放弃选片也要写理由")
    clean_evidence = [item.strip() for item in evidence if item.strip()]
    if not clean_evidence:
        raise ClipkitError("放弃选片也要至少给一条证据（转写原句或画面说明）")

    job = load_job(job_dir)
    state = load_state(job_dir)
    transcript_path = job_dir / TRANSCRIPT_PATH
    if not transcript_path.is_file():
        raise ClipkitError("还没有转写结果，请先运行 clipkit prepare")

    step_fingerprint = fingerprint(
        {
            "video": job["input_fingerprint"],
            "none": True,
            "reason": reason.strip(),
            "evidence": clean_evidence,
        }
    )
    selection_path = job_dir / SELECTION_PATH
    step = state.get("steps", {}).get("select", {})
    if (
        step.get("status") == "done"
        and step.get("input_fingerprint") == step_fingerprint
        and selection_path.is_file()
    ):
        return _result(job_dir, job, read_json(selection_path), reused=True)

    selection = {
        "schema_version": SCHEMA_VERSION,
        "video_fingerprint": job["input_fingerprint"],
        "none": True,
        "reason": reason.strip(),
        "evidence": clean_evidence,
        "created_at": now(),
    }
    write_json(selection_path, selection)
    state.setdefault("steps", {})["select"] = {
        "status": "done",
        "input_fingerprint": step_fingerprint,
        "artifact": SELECTION_PATH,
        "started_at": now(),
        "finished_at": now(),
        "duration_seconds": 0.0,
        "cost_usd": 0.0,
        "error": None,
        "summary": {"none": True, "reason": selection["reason"]},
    }
    save_state(job_dir, state)
    return _result(job_dir, job, selection, reused=False)


def _snap_boundaries(
    lines: list[dict], start: float, end: float, duration: float
) -> tuple[float, float, bool]:
    """如果切点落在句子中间，向外让出一点，避免切断词。"""
    adjusted_start = start
    adjusted_end = end
    first = min(lines, key=lambda segment: float(segment["start"]))
    last = max(lines, key=lambda segment: float(segment["end"]))
    first_start = float(first["start"])
    first_end = float(first["end"])
    last_start = float(last["start"])
    last_end = float(last["end"])
    if first_start + 0.05 < start < first_end - 0.05:
        adjusted_start = max(0.0, first_start - 0.2)
    if last_start + 0.05 < end < last_end - 0.05:
        adjusted_end = min(duration, last_end + 0.2)
    return (
        round(adjusted_start, 3),
        round(adjusted_end, 3),
        adjusted_start != start or adjusted_end != end,
    )


def load_selection(job_dir: Path, state: dict | None = None) -> dict:
    state = state or load_state(job_dir)
    value = state.get("steps", {}).get("select", {}).get("artifact")
    if not value:
        raise ClipkitError("还没有选片结果，请先运行 clipkit select")
    path = Path(value)
    if not path.is_absolute():
        path = job_dir / path
    if not path.is_file():
        raise ClipkitError(f"找不到选片结果：{path}")
    try:
        data = read_json(path)
    except (OSError, ValueError) as exc:
        raise ClipkitError(f"选片结果不是合法 JSON：{path}") from exc
    if data.get("none"):
        raise ClipkitError(
            "选片结果是「整场不剪」：" + str(data.get("reason") or "")
        )
    return data


def _result(job_dir: Path, job: dict, selection: dict, reused: bool) -> dict:
    if selection.get("none"):
        return {
            "ok": True,
            "job_id": job.get("job_id", job_dir.name),
            "job_dir": str(job_dir),
            "reused": reused,
            "selection": SELECTION_PATH,
            "none": True,
            "reason": selection.get("reason"),
            "evidence": selection.get("evidence", []),
        }
    return {
        "none": False,
        "ok": True,
        "job_id": job.get("job_id", job_dir.name),
        "job_dir": str(job_dir),
        "reused": reused,
        "selection": SELECTION_PATH,
        "start": selection.get("start"),
        "end": selection.get("end"),
        "duration_seconds": selection.get("duration_seconds"),
        "requested_start": selection.get("requested_start"),
        "requested_end": selection.get("requested_end"),
        "boundaries_adjusted": selection.get("boundaries_adjusted", False),
        "title": selection.get("title"),
        "reason": selection.get("reason"),
        "confidence": selection.get("confidence"),
        **({"core_seconds": selection["core_seconds"]} if "core_seconds" in selection else {}),
        "evidence": selection.get("evidence", []),
        "candidate_id": selection.get("candidate_id"),
    }
