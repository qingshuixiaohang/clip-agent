from pathlib import Path

from .errors import ClipkitError
from .jobio import load_job, read_json

TRANSCRIPT_PATH = "artifacts/transcript.json"
DEFAULT_LIMIT = 200


def query_transcript(
    job_dir: Path,
    *,
    keyword: str | None = None,
    start: float | None = None,
    end: float | None = None,
    context: float = 0.0,
    limit: int = DEFAULT_LIMIT,
) -> dict:
    """按关键词和时间段查询整场转写。"""
    job = load_job(job_dir)
    transcript_path = job_dir / TRANSCRIPT_PATH
    if not transcript_path.is_file():
        raise ClipkitError("还没有转写结果，请先运行 clipkit transcribe")
    if keyword is None and start is None and end is None:
        raise ClipkitError("至少给一个查询条件：--keyword 或 --start/--end")
    if context < 0:
        raise ClipkitError("--context 不能为负数")
    if limit < 0:
        raise ClipkitError("--limit 不能为负数")
    if start is not None and start < 0:
        raise ClipkitError("--start 不能为负数")
    if end is not None and end < 0:
        raise ClipkitError("--end 不能为负数")
    if start is not None and end is not None and start > end:
        raise ClipkitError("--start 不能大于 --end")

    transcript = read_json(transcript_path)
    segments = transcript.get("segments", [])
    duration = float(transcript.get("duration_seconds") or 0.0)

    effective_start = start
    effective_end = end
    if start is not None and end is None:
        effective_end = duration
    if end is not None and start is None:
        effective_start = 0.0

    def in_time(segment: dict) -> bool:
        if effective_start is None and effective_end is None:
            return True
        segment_start = float(segment["start"])
        segment_end = float(segment["end"])
        return segment_end > effective_start and segment_start < effective_end

    def has_keyword(segment: dict) -> bool:
        if keyword is None:
            return True
        return keyword.casefold() in str(segment.get("text", "")).casefold()

    matched = [
        segment
        for segment in segments
        if in_time(segment) and has_keyword(segment)
    ]

    if context > 0 and matched:
        windows = sorted(
            (float(segment["start"]) - context, float(segment["end"]) + context)
            for segment in matched
        )
        merged: list[list[float]] = []
        for window_start, window_end in windows:
            if merged and window_start <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], window_end)
            else:
                merged.append([window_start, window_end])

        selected = [
            segment
            for segment in segments
            if any(
                float(segment["end"]) > window_start
                and float(segment["start"]) < window_end
                for window_start, window_end in merged
            )
        ]
    else:
        selected = matched

    selected.sort(
        key=lambda segment: (
            float(segment["start"]),
            int(segment.get("index", 0)),
        )
    )
    total = len(selected)
    if limit and total > limit:
        selected = selected[:limit]

    return {
        "ok": True,
        "job_id": job.get("job_id", job_dir.name),
        "query": {
            "keyword": keyword,
            "start": effective_start,
            "end": effective_end,
            "context": context,
            "limit": limit,
        },
        "total": total,
        "count": len(selected),
        "truncated": total > len(selected),
        "segments": selected,
    }
