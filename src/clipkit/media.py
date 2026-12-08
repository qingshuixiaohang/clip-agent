import shutil
from pathlib import Path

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


def managed_media_file(path: Path, directory: Path) -> Path:
    # Run roots are local configuration; URLs select only registered media IDs.
    if not path.is_relative_to(directory) or path.resolve(strict=True) != path or not path.is_file():
        raise ClipkitError("媒体文件不在任务管理的目录中")
    return path
