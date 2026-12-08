"""Select and verify each delivery against one prepared recording."""

from collections.abc import Callable
from pathlib import Path

from .errors import ClipkitError
from .jobio import load_job, load_state, read_json, save_state, write_json
from .llm import JsonChatProvider
from .paid_requests import PaidRequests
from .produce import produce_job
from .selection import CANDIDATES_PATH, SELECTION_PATH

SELECTION_REQUEST_PATH = "artifacts/workbench-selection-request.json"
SELECTIONS_DIR = "artifacts/workbench-selections"
_CHECK_LABELS = {
    "output_exists": "成片文件缺失",
    "video_readable": "无法读取成片",
    "video_stream": "缺少画面",
    "audio_stream": "缺少音轨",
    "duration": "时长不符",
    "source_format": "分辨率或帧率不符",
    "av_sync": "音画时长不一致",
    "audio_level": "无法读取音量或音量过低",
    "black_frames": "黑屏检查未通过",
    "subtitle_files": "字幕文件不全",
    "subtitle_limits": "字幕排版未达标",
}


class BatchIncomplete(ClipkitError):
    """An expected batch failure whose message is safe to show in the Workbench."""

    def __init__(self, message: str, *, reason_code: str = "selection_error", stage_failed: bool = True):
        super().__init__(message)
        self.reason_code = reason_code
        self.stage_failed = stage_failed


def produce_batch(
    job_dir: Path,
    count: int,
    *,
    select: Callable[[Path, PaidRequests], None],
    llm: JsonChatProvider,
    price_per_1m_input_usd: float,
    price_per_1m_output_usd: float,
    on_stage: Callable[[str], None],
    on_selection: Callable[[dict], str],
    on_delivery: Callable[[str, dict], None],
    paid: PaidRequests,
    previous_deliveries: tuple[dict, ...] = (),
) -> None:
    source_fingerprint = load_job(job_dir)["input_fingerprint"]
    candidates = {row["id"]: row for row in read_json(job_dir / CANDIDATES_PATH)["candidates"]}
    delivered = list(previous_deliveries)
    while len(delivered) < count:
        on_stage("select")
        selected = _select_next(job_dir, count, delivered, source_fingerprint, candidates, select, paid)
        selection_id = on_selection(selected)
        if selected.get("none"):
            raise BatchIncomplete("没有更多内容完整、且不重复的时刻。",
                                  reason_code="no_more_moments", stage_failed=False)

        result = produce_job(
            job_dir, llm, on_stage=on_stage,
            price_per_1m_input_usd=price_per_1m_input_usd,
            price_per_1m_output_usd=price_per_1m_output_usd,
            paid=paid,
            output_path=job_dir / SELECTIONS_DIR / selection_id / "clip.mp4",
        )
        if not result["check"]["ok"]:
            reasons = "、".join(
                _CHECK_LABELS.get(code, "成片质量不符合要求")
                for code in result["check"]["failed_checks"]
            )
            raise BatchIncomplete(f"成片未通过自检：{reasons or '成片质量不符合要求'}。",
                                  reason_code="self_check_failed")
        on_delivery(selection_id, result)
        delivered.append(selected)


def _select_next(
    job_dir: Path, count: int, delivered: list[dict], source_fingerprint: str,
    candidates: dict[str, dict], select: Callable[[Path, PaidRequests], None], paid: PaidRequests,
) -> dict:
    retry_reason = None
    # Allow one correction for a repeated moment; never loop indefinitely to fill the count.
    for _ in range(2):
        state = load_state(job_dir)
        paid.admit(state, "启动选片 Agent")
        write_json(job_dir / SELECTION_REQUEST_PATH, {
            "count": count,
            "delivered": [
                {key: item[key] for key in ("start", "end", "title", "core_seconds")}
                for item in delivered
            ],
            "retry_reason": retry_reason,
            "guidance": (
                "从 candidates.json 选新的候选时刻，用 index 和 frames 核实上下文及画面。"
                "旧时刻换边界不算；高光用完可细看次优候选。优先 30–90 秒，不为凑时长切断台词。"
                "用 clipkit select --candidate 候选编号 --core 核心时刻秒数记录。"
                "没有更多能独立看懂的时刻才用 clipkit select --none，并留下理由和证据。"
            ),
        })
        # A no-op selector must not inherit the previous slot's valid record.
        if state["steps"].pop("select", None) is not None:
            save_state(job_dir, state)
        paid.admit(state, "启动选片 Agent")
        try:
            select(job_dir, paid)
        finally:
            paid.observe_spend(load_state(job_dir))
        selected = _read_selection(job_dir, source_fingerprint, candidates)
        if selected.get("none") or not any(_same_moment(selected, item) for item in delivered):
            return selected
        retry_reason = "上次选择与已交付时刻重复；请选另一处，不要微调旧边界。"
    raise BatchIncomplete("选片与已交付的时刻重复，未找到不同的成片。")


def _read_selection(job_dir: Path, source_fingerprint: str, candidates: dict[str, dict]) -> dict:
    steps = load_state(job_dir)["steps"]
    step = steps.get("select", {})
    path = job_dir / SELECTION_PATH
    if (
        step.get("status") != "done" or step.get("artifact") != SELECTION_PATH
        or not path.is_file() or path.resolve() != path
    ):
        raise BatchIncomplete("缺少有效的选片记录。")
    try:
        selected = read_json(path)
    except (OSError, ValueError) as exc:
        raise BatchIncomplete("选片记录无法读取。") from exc
    return validate_selection(selected, source_fingerprint, candidates, steps["probe"]["summary"]["duration_seconds"])


def validate_selection(selected: dict, source_fingerprint: str, candidates: dict[str, dict], duration: float) -> dict:
    if not isinstance(selected, dict) or selected.get("video_fingerprint") != source_fingerprint:
        raise BatchIncomplete("选片记录不属于当前录播。")
    evidence = selected.get("evidence")
    if not _nonblank(selected.get("reason")) or not (
        isinstance(evidence, list) and evidence and all(map(_nonblank, evidence))
    ):
        raise BatchIncomplete("选片记录缺少理由或证据。")
    if selected.get("none") is True:
        return selected

    start, end = selected.get("start"), selected.get("end")
    if (
        not _nonblank(selected.get("title")) or type(start) not in (int, float)
        or type(end) not in (int, float) or not 0 <= start < end <= duration
    ):
        raise BatchIncomplete("选片记录的标题或原片区间无效。")
    core = selected.get("core_seconds", (start + end) / 2)
    if type(core) not in (int, float) or not start <= core < end:
        raise BatchIncomplete("核心时刻不在成片范围内。")
    candidate_id = selected.get("candidate_id")
    if candidate_id is not None:
        candidate = candidates.get(candidate_id) if isinstance(candidate_id, str) else None
        if candidate is None or not candidate["start"] <= core < candidate["end"]:
            raise BatchIncomplete("核心时刻不在记录的候选窗口内。")
    return {**selected, "core_seconds": core}


def _nonblank(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _same_moment(left: dict, right: dict) -> bool:
    start, end = max(left["start"], right["start"]), min(left["end"], right["end"])
    shared = end - start
    shorter = min(left["end"] - left["start"], right["end"] - right["start"])
    # Two cores in the shared footage can still be different edits of one moment.
    left_in_shared = start <= left["core_seconds"] < end
    right_in_shared = start <= right["core_seconds"] < end
    if left_in_shared and right_in_shared:
        return True
    # Allow substantial shared context only when each clip has its own core
    # outside that context. Nearly identical cuts cannot pass by retagging an edge.
    return shared >= shorter * 0.75 or (shared >= shorter / 2 and (left_in_shared or right_in_shared))
