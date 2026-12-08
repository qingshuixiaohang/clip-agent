import shutil

from .errors import ClipkitError


def ffmpeg_path() -> str:
    path = shutil.which("ffmpeg")
    if path is None:
        raise ClipkitError("找不到 ffmpeg，请先安装 FFmpeg")
    return path


def ffprobe_path() -> str:
    path = shutil.which("ffprobe")
    if path is None:
        raise ClipkitError("找不到 ffprobe，请先安装 FFmpeg")
    return path
