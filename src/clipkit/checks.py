import hashlib
import json
import re
import subprocess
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
from .probe import probe_video

CHECK_PATH = "artifacts/check.json"
SCHEMA_VERSION = 1
DURATION_TOLERANCE = 1.5


def check_job(
    job_dir: Path,
    *,
    silent_db: float = -45.0,
    black_ratio_limit: float = 0.7,
) -> dict:
    if not -100 <= silent_db <= 0:
        raise ClipkitError("静音阈值必须在 -100 到 0 dB 之间")
    if not 0 < black_ratio_limit <= 1:
        raise ClipkitError("黑屏比例上限必须在 0 到 1 之间")

    job = load_job(job_dir)
    state = load_state(job_dir)
    render_step = state.get("steps", {}).get("render", {})
    subtitles_step = state.get("steps", {}).get("subtitles", {})

    render_report = _load_optional(job_dir, render_step.get("artifact"))
    subtitle_manifest = _load_optional(
        job_dir, subtitles_step.get("artifact")
    )

    if render_report is None or subtitles_step.get("status") != "done":
        missing = []
        if render_report is None:
            missing.append("render")
        if subtitle_manifest is None:
            missing.append("subtitles")
        report = _report(
            ok=False,
            checks=[
                {
                    "name": "pipeline",
                    "ok": False,
                    "detail": "缺少步骤：" + ("、".join(missing) or "render"),
                }
            ],
            warnings=[],
            metrics={},
        )
        _record_failure(job_dir, state, report)
        return _result(job_dir, report, reused=False)

    output_value = render_report.get("output")
    output = Path(output_value)
    if not output.is_absolute():
        output = job_dir / output
    output = output.resolve()
    files = subtitle_manifest.get("files") or {}
    subtitle_files = {
        name: (job_dir / path).resolve()
        for name, path in files.items()
    }

    signature = fingerprint(
        {
            "job": job["input_fingerprint"],
            "render": _file_sha(job_dir / render_step["artifact"]),
            "subtitles": _file_sha(job_dir / subtitles_step["artifact"]),
            "output": _file_sha(output),
            "subtitle_files": {
                name: _file_sha(path)
                for name, path in subtitle_files.items()
            },
            "silent_db": float(silent_db),
            "black_ratio_limit": float(black_ratio_limit),
        }
    )
    if (
        state.get("steps", {}).get("check", {}).get("status") == "done"
        and state["steps"]["check"].get("input_fingerprint") == signature
        and (job_dir / CHECK_PATH).is_file()
    ):
        return _result(job_dir, read_json(job_dir / CHECK_PATH), reused=True)

    checks: list[dict] = []
    warnings: list[str] = []
    metrics: dict = {}
    start = float(subtitle_manifest.get("start") or 0.0)
    end = float(subtitle_manifest.get("end") or 0.0)
    expected_duration = end - start

    checks.append(
        _check(
            "output_exists",
            output.is_file() and output.stat().st_size > 0,
            f"{output}（{_size(output)} 字节）"
            if output.is_file()
            else f"找不到成片：{output}",
        )
    )
    if not output.is_file():
        report = _report(False, checks, warnings, metrics)
        _record_failure(job_dir, state, report)
        return _result(job_dir, report, reused=False)

    try:
        raw, video = probe_video(output)
    except ClipkitError as exc:
        checks.append(_check("video_readable", False, str(exc)))
        report = _report(False, checks, warnings, metrics)
        _record_failure(job_dir, state, report)
        return _result(job_dir, report, reused=False)

    actual_duration = float(video.get("duration_seconds") or 0.0)
    metrics.update(
        {
            "width": video.get("width"),
            "height": video.get("height"),
            "fps": video.get("fps"),
            "duration_seconds": actual_duration,
            "expected_duration_seconds": round(expected_duration, 3),
            "size_bytes": output.stat().st_size,
        }
    )
    checks.append(
        _check(
            "video_stream",
            bool(video.get("width") and video.get("height")),
            f"{video.get('width')}x{video.get('height')}，"
            f"{video.get('fps')} fps，{video.get('video_codec')}",
        )
    )
    checks.append(
        _check(
            "audio_stream",
            bool(video.get("audio_codecs")),
            "音频：" + (", ".join(video.get("audio_codecs") or []) or "无"),
        )
    )
    duration_ok = abs(actual_duration - expected_duration) <= DURATION_TOLERANCE
    checks.append(
        _check(
            "duration",
            duration_ok,
            f"期望 {expected_duration:.2f} 秒，实际 {actual_duration:.2f} 秒",
        )
    )

    source = state.get("steps", {}).get("probe", {}).get("summary") or {}
    same_size = (
        not source.get("width")
        or (
            source.get("width") == video.get("width")
            and source.get("height") == video.get("height")
        )
    )
    source_fps = source.get("fps")
    same_fps = (
        source_fps is None
        or video.get("fps") is None
        or abs(float(source_fps) - float(video.get("fps"))) <= 0.1
    )
    checks.append(
        _check(
            "source_format",
            bool(same_size and same_fps),
            f"原片 {source.get('width')}x{source.get('height')}@"
            f"{source.get('fps')}，成片 {video.get('width')}x"
            f"{video.get('height')}@{video.get('fps')}",
        )
    )

    streams = raw.get("streams") or []
    video_stream = next(
        (item for item in streams if item.get("codec_type") == "video"),
        None,
    )
    audio_stream = next(
        (item for item in streams if item.get("codec_type") == "audio"),
        None,
    )
    video_duration = _stream_duration(video_stream, actual_duration)
    audio_duration = _stream_duration(audio_stream, actual_duration)
    if video_duration and audio_duration:
        av_diff = abs(video_duration - audio_duration)
        av_ok = av_diff <= 0.5
        av_detail = (
            f"视频 {video_duration:.2f} 秒，音频 {audio_duration:.2f} 秒，"
            f"相差 {av_diff:.2f} 秒"
        )
        metrics["av_duration_diff_seconds"] = round(av_diff, 3)
    else:
        av_ok = True
        av_detail = "无法同时读取音视频时长，跳过同步检查"
    checks.append(_check("av_sync", av_ok, av_detail))

    mean_db, max_db = _audio_levels(output)
    metrics["mean_volume_db"] = mean_db
    metrics["max_volume_db"] = max_db
    audible = max_db is not None and max_db > silent_db
    checks.append(
        _check(
            "audio_level",
            audible,
            (
                f"平均 {mean_db} dB，最大 {max_db} dB，"
                f"静音阈值 {silent_db} dB"
            )
            if max_db is not None
            else "无法读取成片音量",
        )
    )

    black_seconds = _black_seconds(output)
    if black_seconds is None:
        checks.append(
            _check("black_frames", False, "检测黑屏失败")
        )
    else:
        black_ratio = (
            black_seconds / actual_duration if actual_duration > 0 else 1.0
        )
        metrics["black_seconds"] = round(black_seconds, 3)
        metrics["black_ratio"] = round(black_ratio, 3)
        black_ok = (
            actual_duration > 0 and black_ratio <= black_ratio_limit
        )
        checks.append(
            _check(
                "black_frames",
                black_ok,
                f"黑屏 {black_seconds:.2f} 秒，占 {black_ratio:.0%}"
                f"（上限 {black_ratio_limit:.0%}）",
            )
        )
        if black_ratio > 0.3:
            warnings.append("成片里有较多黑屏，请确认选段是否合适")

    missing_subtitles = [
        name for name, path in subtitle_files.items() if not path.is_file()
    ]
    checks.append(
        _check(
            "subtitle_files",
            not missing_subtitles,
            "三个字幕文件齐全"
            if not missing_subtitles
            else "缺少：" + "、".join(missing_subtitles),
        )
    )

    subtitle_checks, subtitle_metrics, subtitle_warnings = _check_subtitles(
        subtitle_files, subtitle_manifest, actual_duration
    )
    checks.extend(subtitle_checks)
    metrics.update(subtitle_metrics)
    warnings.extend(subtitle_warnings)

    report = _report(
        all(item["ok"] for item in checks), checks, warnings, metrics
    )
    report["video_fingerprint"] = job["input_fingerprint"]
    report["output"] = render_report.get("output")
    report["start"] = start
    report["end"] = end
    report["checked_at"] = now()

    write_json(job_dir / CHECK_PATH, report)
    state.setdefault("steps", {})["check"] = {
        "status": "done" if report["ok"] else "failed",
        "input_fingerprint": signature,
        "artifact": CHECK_PATH,
        "started_at": now(),
        "finished_at": now(),
        "duration_seconds": 0.0,
        "cost_usd": 0.0,
        "error": None
        if report["ok"]
        else "未通过：" + "、".join(_failed_names(report)),
        "summary": {
            "ok": report["ok"],
            "failed_checks": _failed_names(report),
        },
    }
    save_state(job_dir, state)
    return _result(job_dir, report, reused=False)


def _check_subtitles(
    subtitle_files: dict[str, Path],
    manifest: dict,
    clip_duration: float,
) -> tuple[list[dict], dict, list[str]]:
    checks = []
    metrics = {}
    warnings = []

    missing = [
        name for name, path in subtitle_files.items() if not path.is_file()
    ]
    if missing:
        checks.append(
            _check(
                "subtitle_limits",
                False,
                "字幕文件缺失，无法检查：" + "、".join(missing),
            )
        )
        return checks, metrics, warnings

    limits = manifest.get("limits") or {}
    max_chars = int(limits.get("max_chars_per_line") or 16)
    max_lines = int(limits.get("max_lines") or 2)
    max_cps = float(limits.get("max_cps") or 12.0)

    problems: list[str] = []
    max_observed = 0.0
    for name in ("ja_srt", "zh_srt"):
        try:
            events = _parse_srt(subtitle_files[name])
        except ValueError as exc:
            problems.append(f"{name} 解析失败：{exc}")
            continue
        if not events:
            problems.append(f"{name} 没有字幕")
            continue
        for index, event in enumerate(events):
            if len(event["lines"]) > max_lines:
                problems.append(
                    f"{name} 第 {index + 1} 条有 {len(event['lines'])} 行"
                )
            for line in event["lines"]:
                if len(line) > max_chars:
                    problems.append(
                        f"{name} 第 {index + 1} 条单行 {len(line)} 字"
                    )
            chars = sum(len(line) for line in event["lines"])
            duration = event["end"] - event["start"]
            if duration <= 0.001:
                problems.append(f"{name} 第 {index + 1} 条时长太短")
                continue
            cps = chars / duration
            max_observed = max(max_observed, cps)
            if cps > max_cps + 0.01:
                problems.append(
                    f"{name} 第 {index + 1} 条语速 {cps:.1f} 字/秒"
                )
            if event["start"] < -0.01 or event["end"] > clip_duration + 0.2:
                problems.append(
                    f"{name} 第 {index + 1} 条超出成片时间"
                )

    violations = manifest.get("cps_violations") or []
    if violations:
        problems.append(f"清单记录 {len(violations)} 条语速超标")

    ass_path = subtitle_files.get("bilingual_ass")
    ass_text = ""
    if ass_path and ass_path.is_file():
        ass_text = ass_path.read_text(encoding="utf-8", errors="replace")
    if "[V4+ Styles]" not in ass_text or "Style: ZH" not in ass_text:
        problems.append("双语 ASS 缺少样式")

    metrics["max_cps_observed"] = round(max_observed, 2)
    checks.append(
        _check(
            "subtitle_limits",
            not problems,
            "字幕排版合格"
            if not problems
            else "；".join(problems[:8]),
        )
    )
    if problems:
        warnings.append("字幕排版有问题，最好重新生成翻译或字幕")
    return checks, metrics, warnings


def _parse_srt(path: Path) -> list[dict]:
    text = path.read_text(encoding="utf-8")
    events = []
    for block in re.split(r"\r?\n\r?\n", text.strip()):
        lines = block.splitlines()
        if not lines:
            continue
        if len(lines) < 2:
            raise ValueError("字幕块不完整")
        match = re.match(
            r"(\d+):(\d+):(\d+),(\d+)\s*-->\s*"
            r"(\d+):(\d+):(\d+),(\d+)",
            lines[1],
        )
        if not match:
            raise ValueError(f"时间行不合法：{lines[1]}")
        start = _srt_seconds(match, 1)
        end = _srt_seconds(match, 5)
        content = [line for line in lines[2:] if line.strip()]
        events.append({"start": start, "end": end, "lines": content})
    return events


def _srt_seconds(match: re.Match, offset: int) -> float:
    return (
        int(match.group(offset)) * 3600
        + int(match.group(offset + 1)) * 60
        + int(match.group(offset + 2))
        + int(match.group(offset + 3)) / 1000
    )


def _stream_duration(stream: dict | None, fallback: float) -> float | None:
    if not stream:
        return None
    try:
        return float(stream.get("duration"))
    except (TypeError, ValueError):
        return fallback or None


def _audio_levels(path: Path) -> tuple[float | None, float | None]:
    result = subprocess.run(
        [
            ffmpeg_path(),
            "-hide_banner",
            "-nostats",
            "-i",
            str(path),
            "-vn",
            "-af",
            "volumedetect",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    mean = _parse_db(result.stderr, "mean_volume")
    peak = _parse_db(result.stderr, "max_volume")
    return mean, peak


def _parse_db(output: str, label: str) -> float | None:
    match = re.search(rf"{label}:\s*(-?\d+(?:\.\d+)?)\s*dB", output)
    return float(match.group(1)) if match else None


def _black_seconds(path: Path) -> float | None:
    result = subprocess.run(
        [
            ffmpeg_path(),
            "-hide_banner",
            "-nostats",
            "-i",
            str(path),
            "-vf",
            "blackdetect=d=0.1:pix_th=0.10",
            "-an",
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
        return None
    return round(
        sum(
            float(value)
            for value in re.findall(
                r"black_duration:\s*(\d+(?:\.\d+)?)", result.stderr
            )
        ),
        3,
    )


def _report(
    ok: bool,
    checks: list[dict],
    warnings: list[str],
    metrics: dict,
) -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "ok": ok,
        "checks": checks,
        "warnings": warnings,
        "metrics": metrics,
        "checked_at": now(),
    }


def _record_failure(job_dir: Path, state: dict, report: dict) -> None:
    write_json(job_dir / CHECK_PATH, report)
    state.setdefault("steps", {})["check"] = {
        "status": "failed",
        "input_fingerprint": None,
        "artifact": CHECK_PATH,
        "started_at": now(),
        "finished_at": now(),
        "duration_seconds": 0.0,
        "cost_usd": 0.0,
        "error": "未通过：" + "、".join(_failed_names(report)),
        "summary": {
            "ok": False,
            "failed_checks": _failed_names(report),
        },
    }
    save_state(job_dir, state)


def _load_optional(job_dir: Path, value: str | None) -> dict | None:
    if not value:
        return None
    path = Path(value)
    if not path.is_absolute():
        path = job_dir / path
    if not path.is_file():
        return None
    try:
        return read_json(path)
    except (OSError, ValueError):
        return None


def _file_sha(path: Path) -> str | None:
    if not path.is_file():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _failed_names(report: dict) -> list[str]:
    return [item["name"] for item in report.get("checks", []) if not item["ok"]]


def _check(name: str, ok: bool, detail: str) -> dict:
    return {"name": name, "ok": bool(ok), "detail": detail}


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _result(job_dir: Path, report: dict, reused: bool) -> dict:
    return {
        "ok": bool(report.get("ok")),
        "job_dir": str(job_dir),
        "reused": reused,
        "report": CHECK_PATH,
        "checks": report.get("checks", []),
        "failed_checks": _failed_names(report),
        "warnings": report.get("warnings", []),
        "metrics": report.get("metrics", {}),
    }
