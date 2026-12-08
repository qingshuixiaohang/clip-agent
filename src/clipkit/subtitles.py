import hashlib
import math
import time
from pathlib import Path

import pysubs2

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

SUBTITLES_DIR = "artifacts/subtitles"
SCHEMA_VERSION = 1
CACHE_VERSION = 5
# 字幕时间轴一律相对成片起点；短句允许最多 0.1 秒显示余量（轻微压到下一句开头）。
OVERLAP_GRACE_SECONDS = 0.1
DEFAULT_MAX_CHARS = 16
DEFAULT_MAX_LINES = 2
# VTuber 实况里短促的兴奋台词常到 10–12 字/秒；长句仍由排版切分控制。
DEFAULT_MAX_CPS = 12.0
DEFAULT_FONT = "Microsoft YaHei"


def build_subtitles(
    job_dir: Path,
    *,
    translation_path: str | Path | None = None,
    max_chars: int = DEFAULT_MAX_CHARS,
    max_lines: int = DEFAULT_MAX_LINES,
    max_cps: float = DEFAULT_MAX_CPS,
    font_name: str = DEFAULT_FONT,
    position: str = "bottom",
    extend_for_readability: bool = True,
) -> dict:
    if max_chars < 1:
        raise ClipkitError("每行字数必须大于 0")
    if max_lines < 1:
        raise ClipkitError("每屏行数必须大于 0")
    if max_cps <= 0:
        raise ClipkitError("每秒字数上限必须大于 0")
    if position not in ("bottom", "top"):
        raise ClipkitError("字幕位置只能是 bottom 或 top")

    job = load_job(job_dir)
    state = load_state(job_dir)
    translation_file = _resolve_translation(
        job_dir, state, translation_path
    )
    translation_bytes = translation_file.read_bytes()
    try:
        translation = read_json(translation_file)
    except (OSError, ValueError) as exc:
        raise ClipkitError(f"翻译文件不是合法 JSON：{translation_file}") from exc
    try:
        relative_translation = translation_file.relative_to(
            job_dir.resolve()
        ).as_posix()
    except ValueError as exc:
        raise ClipkitError("翻译文件必须放在任务目录内") from exc

    lines = translation.get("lines") or []
    if not lines:
        raise ClipkitError("翻译结果里没有字幕行")
    start = float(translation.get("start") or 0.0)
    end = float(translation.get("end") or 0.0)
    if end <= start:
        raise ClipkitError("翻译结果的起止时间不合法")

    probe = state.get("steps", {}).get("probe", {}).get("summary") or {}
    width = int(probe.get("width") or 1280)
    height = int(probe.get("height") or 720)

    limits = {
        "max_chars_per_line": int(max_chars),
        "max_lines": int(max_lines),
        "max_cps": float(max_cps),
    }
    key = (
        f"f{int(round(start * 1000)):09d}-"
        f"{int(round(end * 1000)):09d}-"
        f"l{max_chars}x{max_lines}c{int(round(max_cps * 10)):03d}"
    )
    if position != "bottom":
        key += f"-{position}"
    folder = job_dir / SUBTITLES_DIR / key
    relative_folder = folder.relative_to(job_dir).as_posix()
    manifest_path = folder / "manifest.json"
    files = {
        "ja_srt": f"{relative_folder}/ja.srt",
        "zh_srt": f"{relative_folder}/zh.srt",
        "bilingual_ass": f"{relative_folder}/bilingual.ass",
    }
    step_fingerprint = fingerprint(
        {
            "cache_version": CACHE_VERSION,
            "translation": hashlib.sha256(translation_bytes).hexdigest(),
            "start": start,
            "end": end,
            "limits": limits,
            "font_name": font_name,
            **({"extend_for_readability": False} if not extend_for_readability else {}),
            "position": position,
            "width": width,
            "height": height,
        }
    )

    step = state.get("steps", {}).get("subtitles", {})
    if (
        step.get("status") == "done"
        and step.get("input_fingerprint") == step_fingerprint
        and manifest_path.is_file()
        and all((job_dir / path).is_file() for path in files.values())
    ):
        return _result(
            job_dir, job, read_json(manifest_path), reused=True
        )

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
    state.setdefault("steps", {})["subtitles"] = step
    save_state(job_dir, state)

    started = time.perf_counter()
    try:
        violations: list[dict] = []
        ja_events = _build_events(
            lines, "ja", start, end, limits, violations, extend_for_readability=extend_for_readability,
        )
        zh_events = _build_events(
            lines, "zh", start, end, limits, violations, extend_for_readability=extend_for_readability,
        )
        if not ja_events or not zh_events:
            raise ClipkitError("字幕都是空的，检查翻译结果")

        folder.mkdir(parents=True, exist_ok=True)
        _write_srt(job_dir / files["ja_srt"], ja_events)
        _write_srt(job_dir / files["zh_srt"], zh_events)
        font_sizes = _write_ass(
            job_dir / files["bilingual_ass"],
            ja_events,
            zh_events,
            width=width,
            height=height,
            font_name=font_name,
            position=position,
        )

        max_observed = max(
            [event["cps"] for event in ja_events + zh_events] or [0.0]
        )
        manifest = {
            "schema_version": SCHEMA_VERSION,
            "video_fingerprint": job["input_fingerprint"],
            "translation": relative_translation,
            "start": start,
            "end": end,
            "duration_seconds": round(end - start, 3),
            "limits": limits,
            "position": position,
            "font": {"name": font_name, **font_sizes},
            "files": files,
            "event_count": {
                "ja": len(ja_events),
                "zh": len(zh_events),
            },
            "max_cps_observed": round(max_observed, 2),
            "cps_violations": violations,
        }
        write_json(manifest_path, manifest)
        step.update(
            status="done",
            artifact=manifest_path.relative_to(job_dir).as_posix(),
            finished_at=now(),
            duration_seconds=round(time.perf_counter() - started, 3),
            summary={
                "event_count": len(zh_events),
                "max_cps_observed": manifest["max_cps_observed"],
                "cps_violation_count": len(violations),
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
        raise ClipkitError(f"生成字幕失败：{exc}") from exc

    save_state(job_dir, state)
    return _result(job_dir, job, manifest, reused=False)


def _build_events(
    lines: list[dict],
    language: str,
    clip_start: float,
    clip_end: float,
    limits: dict,
    violations: list[dict],
    *,
    extend_for_readability: bool,
) -> list[dict]:
    events = []
    clip_duration = clip_end - clip_start
    for line in lines:
        start = max(clip_start, float(line["start"])) - clip_start
        end = min(clip_end, float(line["end"])) - clip_start
        if end <= start:
            continue
        chunks = _split_display(
            str(line.get(language) or ""),
            limits["max_chars_per_line"],
            limits["max_lines"],
        )
        if not chunks:
            continue
        weights = [
            sum(len(part) for part in chunk) for chunk in chunks
        ]
        total_weight = sum(weights) or 1
        cursor = start
        for index, (chunk, weight) in enumerate(zip(chunks, weights)):
            if index == len(chunks) - 1:
                event_end = end
            else:
                event_end = cursor + (end - start) * weight / total_weight
            if event_end <= cursor:
                event_end = cursor + 0.001
            events.append(
                {
                    "start": round(cursor, 3),
                    "end": round(event_end, 3),
                    "lines": chunk,
                    "chars": weight,
                    "source_index": line.get("index"),
                    "language": language,
                }
            )
            cursor = event_end

    for index, event in enumerate(events):
        max_end = (
            events[index + 1]["start"] + OVERLAP_GRACE_SECONDS
            if index + 1 < len(events)
            else clip_duration
        )
        if extend_for_readability:
            needed_end = event["start"] + event["chars"] / limits["max_cps"]
            target_end = max(event["end"], min(needed_end, max_end))
            # 向上取整到毫秒，避免四舍五入吃掉最低显示时长后又超出语速上限。
            event["end"] = math.ceil(round(target_end * 1000, 6)) / 1000
        event_duration = max(0.001, event["end"] - event["start"])
        event["cps"] = round(event["chars"] / event_duration, 2)
        if event["cps"] > limits["max_cps"] + 0.01:
            violations.append(
                {
                    "language": language,
                    "source_index": event["source_index"],
                    "start": event["start"],
                    "chars": event["chars"],
                    "cps": event["cps"],
                }
            )
    return events


def _split_display(text: str, max_chars: int, max_lines: int) -> list[list[str]]:
    text = " ".join(text.split())
    if not text:
        return []
    capacity = max_chars * max_lines
    chunks = [
        text[offset : offset + capacity]
        for offset in range(0, len(text), capacity)
    ]
    return [
        [
            chunk[offset : offset + max_chars]
            for offset in range(0, len(chunk), max_chars)
        ]
        for chunk in chunks
    ]


def _write_srt(path: Path, events: list[dict]) -> None:
    subs = pysubs2.SSAFile()
    for event in events:
        subs.append(
            pysubs2.SSAEvent(
                start=_to_ms(event["start"]),
                end=_to_ms(event["end"]),
                text="\n".join(event["lines"]),
            )
        )
    subs.save(str(path), encoding="utf-8")


def _write_ass(
    path: Path,
    ja_events: list[dict],
    zh_events: list[dict],
    *,
    width: int,
    height: int,
    font_name: str,
    position: str = "bottom",
) -> dict:
    subs = pysubs2.SSAFile()
    subs.info["PlayResX"] = str(width)
    subs.info["PlayResY"] = str(height)
    subs.info["ScaledBorderAndShadow"] = "yes"
    subs.info["WrapStyle"] = "0"

    base_size = max(16, round(height * 0.038))
    ja_size = max(12, round(base_size * 0.78))
    edge_margin = max(8, round(height * 0.012))
    gap = max(6, round(base_size * 0.15))
    # 默认压在画面最底部，避开游戏内嵌字幕；剧情旁白常常占满底部，
    # 这时可以用 top 把双语字幕移到画面上方。
    if position == "top":
        ja_margin = edge_margin
        zh_margin = edge_margin + ja_size + gap
        alignment = pysubs2.Alignment.TOP_CENTER
    else:
        zh_margin = edge_margin
        ja_margin = edge_margin + base_size + gap
        alignment = pysubs2.Alignment.BOTTOM_CENTER
    side_margin = max(10, round(width * 0.04))
    outline = max(1.0, round(base_size * 0.055, 1))

    def _style(fontsize: float, marginv: int) -> pysubs2.SSAStyle:
        return pysubs2.SSAStyle(
            fontname=font_name,
            fontsize=float(fontsize),
            primarycolor=pysubs2.Color(255, 255, 255, 0),
            secondarycolor=pysubs2.Color(255, 255, 255, 0),
            outlinecolor=pysubs2.Color(0, 0, 0, 0),
            backcolor=pysubs2.Color(0, 0, 0, 0),
            borderstyle=1,
            outline=outline,
            shadow=0.0,
            alignment=alignment,
            marginl=side_margin,
            marginr=side_margin,
            marginv=marginv,
        )

    subs.styles["ZH"] = _style(base_size, zh_margin)
    subs.styles["JA"] = _style(ja_size, ja_margin)

    for event in sorted(
        [("ZH", event) for event in zh_events]
        + [("JA", event) for event in ja_events],
        key=lambda item: (item[1]["start"], item[0]),
    ):
        style, data = event
        subs.append(
            pysubs2.SSAEvent(
                start=_to_ms(data["start"]),
                end=_to_ms(data["end"]),
                text="\\N".join(data["lines"]),
                style=style,
            )
        )

    subs.save(str(path), encoding="utf-8")
    return {
        "zh_size": base_size,
        "ja_size": ja_size,
        "zh_margin_v": zh_margin,
        "ja_margin_v": ja_margin,
    }


def _to_ms(seconds: float) -> int:
    return max(0, int(round(float(seconds) * 1000)))


def _resolve_translation(
    job_dir: Path,
    state: dict,
    translation_path: str | Path | None,
) -> Path:
    value = translation_path
    if value is None:
        value = state.get("steps", {}).get("translate", {}).get("artifact")
    if not value:
        raise ClipkitError("还没有翻译结果，请先运行 clipkit translate")
    path = Path(value)
    if not path.is_absolute():
        path = job_dir / path
    path = path.resolve()
    if not path.is_file():
        raise ClipkitError(f"找不到翻译文件：{path}")
    return path


def _result(job_dir: Path, job: dict, manifest: dict, reused: bool) -> dict:
    return {
        "ok": True,
        "job_id": job.get("job_id", job_dir.name),
        "job_dir": str(job_dir),
        "reused": reused,
        "manifest": f"{SUBTITLES_DIR}/"
        + Path(manifest["files"]["bilingual_ass"]).parent.name
        + "/manifest.json",
        "start": manifest.get("start"),
        "end": manifest.get("end"),
        "files": manifest.get("files", {}),
        "event_count": manifest.get("event_count", {}),
        "max_cps_observed": manifest.get("max_cps_observed"),
        "cps_violation_count": len(manifest.get("cps_violations", [])),
        "cost_usd": 0.0,
    }
