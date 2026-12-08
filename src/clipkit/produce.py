from collections.abc import Callable
from pathlib import Path

from .checks import check_job
from .errors import ClipkitError
from .jobio import (
    load_job,
    load_state,
    now,
    read_json,
    recompute_budget,
    save_state,
    write_json,
)
from .llm import JsonChatProvider
from .paid_requests import PaidRequests
from .render import render_clip
from .selection import load_selection
from .subtitles import (
    DEFAULT_FONT,
    DEFAULT_MAX_CHARS,
    DEFAULT_MAX_CPS,
    DEFAULT_MAX_LINES,
    build_subtitles,
)
from .translation import translate_range

REPORT_JSON = "artifacts/report.json"
REPORT_MD = "artifacts/report.md"
SCHEMA_VERSION = 1


def produce_job(
    job_dir: Path,
    provider: JsonChatProvider,
    *,
    price_per_1m_input_usd: float = 0.0,
    price_per_1m_output_usd: float = 0.0,
    font_name: str = DEFAULT_FONT,
    max_chars: int = DEFAULT_MAX_CHARS,
    max_lines: int = DEFAULT_MAX_LINES,
    max_cps: float = DEFAULT_MAX_CPS,
    subtitle_position: str = "bottom",
    crf: int = 20,
    preset: str = "veryfast",
    silent_db: float = -45.0,
    black_ratio_limit: float = 0.7,
    on_stage: Callable[[str], None] | None = None,
    paid: PaidRequests | None = None,
    output_path: Path | None = None,
) -> dict:
    if on_stage:
        on_stage("translate")
    job = load_job(job_dir)
    state = load_state(job_dir)
    selection = load_selection(job_dir, state)
    start = float(selection["start"])
    end = float(selection["end"])
    state.setdefault("steps", {})["produce"] = {
        "status": "running",
        "input_fingerprint": None,
        "artifact": None,
        "started_at": now(),
        "finished_at": None,
        "duration_seconds": None,
        "cost_usd": 0.0,
        "error": None,
    }
    save_state(job_dir, state)

    try:
        translation = translate_range(
            job_dir,
            provider,
            start=start,
            end=end,
            price_per_1m_input_usd=price_per_1m_input_usd,
            price_per_1m_output_usd=price_per_1m_output_usd,
            paid=paid,
        )
        if on_stage:
            on_stage("subtitles")
        subtitles = build_subtitles(
            job_dir,
            translation_path=translation["artifact"],
            max_chars=max_chars,
            max_lines=max_lines,
            max_cps=max_cps,
            font_name=font_name,
            position=subtitle_position,
        )
        if subtitles.get("cps_violation_count"):
            raise ClipkitError(
                f"字幕有 {subtitles['cps_violation_count']} 条超过语速上限"
                f"（{max_cps:g} 字/秒），已停止渲染；"
                "请把片段边界对齐到句子，或提高 --max-cps"
            )
        if on_stage:
            on_stage("render")
        rendered = render_clip(
            job_dir,
            subtitles_path=subtitles["manifest"],
            output_path=output_path,
            crf=crf,
            preset=preset,
        )
        if on_stage:
            on_stage("check")
        checked = check_job(
            job_dir,
            silent_db=silent_db,
            black_ratio_limit=black_ratio_limit,
        )
    except Exception as exc:
        state = load_state(job_dir)
        state["steps"]["produce"].update(
            status="failed",
            finished_at=now(),
            error=f"生产流程中断：{exc}",
        )
        save_state(job_dir, state)
        raise

    translation_data = read_json(job_dir / translation["artifact"])
    transcript_data = read_json(job_dir / "artifacts" / "transcript.json")
    candidates_data = None
    candidates_path = job_dir / "artifacts" / "candidates.json"
    if candidates_path.is_file():
        candidates_data = read_json(candidates_path)
    state = load_state(job_dir)
    recompute_budget(state)
    cost = float(state.get("budget", {}).get("spent_usd") or 0.0)
    report = {
        "schema_version": SCHEMA_VERSION,
        "ok": bool(checked["ok"]),
        "video": job["input"]["path"],
        "selection": selection,
        "output": rendered["output"],
        "output_path": rendered["output_path"],
        "duration_seconds": rendered["duration_seconds"],
        "size_bytes": rendered["size_bytes"],
        "provider": provider.name,
        "model": provider.model,
        "asr": {
            "provider": transcript_data.get("provider"),
            "model": transcript_data.get("model"),
            "segment_count": len(transcript_data.get("segments", [])),
        },
        "coarse": None
        if candidates_data is None
        else {
            "provider": candidates_data.get("provider"),
            "model": candidates_data.get("model"),
            "prompt_version": candidates_data.get("prompt_version"),
            "window_seconds": candidates_data.get("window_seconds"),
            "overlap_seconds": candidates_data.get("overlap_seconds"),
            "window_count": candidates_data.get("window_count"),
        },
        "top_candidates": (
            candidates_data.get("candidates", [])[:5]
            if candidates_data
            else []
        ),
        "translation": {
            "artifact": translation["artifact"],
            "line_count": translation["line_count"],
            "glossary": translation["glossary"],
            "provider": translation_data.get("provider"),
            "model": translation_data.get("model"),
            "prompt_version": translation_data.get("prompt_version"),
        },
        "cost_breakdown": {
            name: float(step.get("cost_usd") or 0.0)
            for name, step in state.get("steps", {}).items()
        },
        "subtitles": {
            "manifest": subtitles["manifest"],
            "files": subtitles["files"],
            "event_count": subtitles["event_count"],
            "max_cps_observed": subtitles["max_cps_observed"],
        },
        "render": rendered,
        "check": checked,
        "lines": translation_data.get("lines", []),
        "cost_usd": cost,
        "budget": state.get("budget", {}),
        "created_at": now(),
    }
    write_json(job_dir / REPORT_JSON, report)
    (job_dir / REPORT_MD).write_text(
        _render_markdown(report), encoding="utf-8"
    )

    state["steps"]["produce"] = {
        "status": "done" if checked["ok"] else "failed",
        "input_fingerprint": None,
        "artifact": REPORT_JSON,
        "started_at": state["steps"]["produce"].get("started_at") or now(),
        "finished_at": now(),
        "duration_seconds": 0.0,
        "cost_usd": 0.0,
        "error": None
        if checked["ok"]
        else "自检未通过：" + "、".join(checked["failed_checks"]),
        "summary": {
            "ok": bool(checked["ok"]),
            "output": rendered["output"],
            "cost_usd": cost,
        },
    }
    save_state(job_dir, state)

    reused_all = all(
        item.get("reused")
        for item in (translation, subtitles, rendered, checked)
    )
    return {
        "ok": bool(checked["ok"]),
        "job_dir": str(job_dir),
        "reused": reused_all,
        "selection": selection,
        "output": rendered["output"],
        "output_path": rendered["output_path"],
        "duration_seconds": rendered["duration_seconds"],
        "report_json": REPORT_JSON,
        "report_md": REPORT_MD,
        "check": checked,
        "cost_usd": cost,
    }


def _render_markdown(report: dict) -> str:
    selection = report["selection"]
    check = report["check"]
    lines = [
        f"# {selection.get('title') or '未命名片段'}",
        "",
        f"- 原视频：`{report['video']}`",
        f"- 片段：{_format_time(selection['start'])} – "
        f"{_format_time(selection['end'])}"
        f"（{report['duration_seconds']} 秒）",
        f"- 成片：`{report['output']}`",
        f"- 自检：{'合格' if report['ok'] else '不合格'}",
        f"- 总花费：${report['cost_usd']}",
        f"- 置信度：{selection.get('confidence')}",
    ]
    if selection.get("boundaries_adjusted"):
        lines.append(
            f"- 边界微调：请求 {_format_time(selection.get('requested_start'))} – "
            f"{_format_time(selection.get('requested_end'))}，"
            "为避免切断台词向外让出余量"
        )
    if selection.get("long_reason"):
        lines.append(f"- 长片段说明：{selection['long_reason']}")
    lines.extend(
        [
            "",
            "## 选片理由",
            "",
            selection.get("reason") or "",
            "",
            "## 证据",
            "",
        ]
    )
    for item in selection.get("evidence", []):
        lines.append(f"- {item}")
    top_candidates = report.get("top_candidates") or []
    lines.extend(["", "## 候选对比", ""])
    if top_candidates:
        lines.extend(
            [
                "| 编号 | 时间 | 分数 | 粗筛理由 |",
                "| --- | --- | --- | --- |",
            ]
        )
        for item in top_candidates:
            reason = str(item.get("reason") or "").replace("|", "／")
            lines.append(
                f"| {item.get('id')} | {_format_time(item.get('start'))} – "
                f"{_format_time(item.get('end'))} | {item.get('score')} | "
                f"{reason} |"
            )
    else:
        lines.append("本任务没有粗筛候选（可能跳过了粗筛）。")
    candidate = selection.get("candidate")
    if candidate:
        lines.extend(
            [
                "",
                "## 候选窗口",
                "",
                f"- 编号：{candidate.get('id')}",
                f"- 时间：{_format_time(candidate.get('start'))} – "
                f"{_format_time(candidate.get('end'))}",
                f"- 粗筛分数：{candidate.get('score')}",
                f"- 粗筛理由：{candidate.get('reason')}",
            ]
        )
    lines.extend(
        [
            "",
            "## 双语字幕",
            "",
            "| 时间 | 日语 | 中文 |",
            "| --- | --- | --- |",
        ]
    )
    for line in report.get("lines", []):
        ja = str(line.get("ja") or "").replace("|", "／")
        zh = str(line.get("zh") or "").replace("|", "／")
        lines.append(
            f"| {_format_time(line.get('start'))} | {ja} | {zh} |"
        )
    lines.extend(["", "## 自检明细", ""])
    for item in check.get("checks", []):
        mark = "通过" if item["ok"] else "失败"
        lines.append(f"- [{mark}] {item['name']}：{item['detail']}")
    for warning in check.get("warnings", []):
        lines.append(f"- 注意：{warning}")
    lines.extend(["", "## 运行信息", ""])
    asr = report.get("asr") or {}
    coarse = report.get("coarse") or {}
    translation_info = report.get("translation") or {}
    coarse_line = (
        f"- 粗筛：{coarse.get('provider')}/{coarse.get('model')}，"
        f"提示词 {coarse.get('prompt_version')}，"
        f"{coarse.get('window_count')} 个窗口"
        if coarse
        else "- 粗筛：未运行"
    )
    lines.extend(
        [
            f"- 语音识别：{asr.get('provider')}/{asr.get('model')}，"
            f"{asr.get('segment_count')} 条字幕",
            coarse_line,
            f"- 翻译：{translation_info.get('provider')}/"
            f"{translation_info.get('model')}，"
            f"提示词 {translation_info.get('prompt_version')}",
            f"- 字幕：实测峰值 "
            f"{report['subtitles'].get('max_cps_observed')} 字/秒",
        ]
    )
    breakdown = report.get("cost_breakdown") or {}
    if breakdown:
        lines.append(
            "- 花费明细："
            + "，".join(
                f"{name} ${value}" for name, value in breakdown.items()
            )
        )
    lines.extend(
        [
            "",
            "## 中间产物",
            "",
            "- 转写：`artifacts/transcript.json`",
            "- 候选：`artifacts/candidates.json`",
            "- 术语表：`artifacts/glossary.json`",
            f"- 翻译：`{report['translation']['artifact']}`",
            f"- 字幕：`{report['subtitles']['files'].get('bilingual_ass')}`",
            f"- 自检：`{check['report']}`",
            "",
            "## 审核",
            "",
            "- [ ] 通过",
            "- [ ] 不通过",
            "",
            "意见：",
            "",
            "---",
            "",
        ]
    )
    return "\n".join(lines)


def _format_time(seconds) -> str:
    try:
        value = max(0.0, float(seconds))
    except (TypeError, ValueError):
        value = 0.0
    hours = int(value // 3600)
    minutes = int((value % 3600) // 60)
    remainder = value % 60
    return f"{hours:02d}:{minutes:02d}:{remainder:06.3f}"
