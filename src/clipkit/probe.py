import json
import shutil
import subprocess
from pathlib import Path

from .errors import ClipkitError


def probe_video(video: Path) -> tuple[dict, dict]:
    """用 ffprobe 读取视频，返回原始 JSON 和可读摘要。"""
    ffprobe = shutil.which("ffprobe")
    if ffprobe is None:
        raise ClipkitError("找不到 ffprobe，请先安装 FFmpeg")

    result = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(video),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        message = result.stderr.strip() or f"ffprobe 退出码 {result.returncode}"
        raise ClipkitError(f"读取视频信息失败：{message}")

    try:
        raw = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise ClipkitError(f"ffprobe 返回的不是合法 JSON：{exc}") from exc

    return raw, summarize(raw)


def summarize(raw: dict) -> dict:
    streams = raw.get("streams") or []
    video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video_stream is None:
        raise ClipkitError("文件里没有视频流")

    audio_streams = [s for s in streams if s.get("codec_type") == "audio"]
    duration = _first_float(
        (raw.get("format") or {}).get("duration"),
        video_stream.get("duration"),
    )
    fps = _parse_rate(video_stream.get("avg_frame_rate")) or _parse_rate(
        video_stream.get("r_frame_rate")
    )

    return {
        "duration_seconds": round(duration, 3) if duration is not None else None,
        "width": video_stream.get("width"),
        "height": video_stream.get("height"),
        "fps": round(fps, 3) if fps is not None else None,
        "video_codec": video_stream.get("codec_name"),
        "audio_codecs": sorted(
            {s.get("codec_name") for s in audio_streams if s.get("codec_name")}
        ),
    }


def _first_float(*values):
    for value in values:
        try:
            return float(value)
        except (TypeError, ValueError):
            continue
    return None


def _parse_rate(value):
    if not value or value == "0/0":
        return None
    if "/" in value:
        num, den = value.split("/", 1)
        try:
            return float(num) / float(den)
        except (ValueError, ZeroDivisionError):
            return None
    try:
        return float(value)
    except ValueError:
        return None
