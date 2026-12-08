"""Anonymous acquisition of one Bilibili recording through the public video API."""

import json
import math
import re
import subprocess
import time
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from http.client import HTTPException, HTTPResponse, HTTPSConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Callable
from urllib.parse import SplitResult, parse_qs, urlencode, urlsplit, urlunsplit

from .errors import ClipkitError, WorkStopped
from .media import ffmpeg_path
from .probe import probe_video
from .workbench import PageChoiceRequired, RecordingError, SourcePage, SourceRef

_VIDEO_HOSTS = {"www.bilibili.com", "bilibili.com", "m.bilibili.com"}
_API = "https://api.bilibili.com"
_BVID = r"BV[A-Za-z0-9]{10}"
_CDN_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*bilivideo\.(?:com|cn)")
_MAX_METADATA = 2 * 1024**2
_MAX_MEDIA = 16 * 1024**3
_ANONYMOUS_QUALITY = 32  # 480p, or the lower quality actually returned by playurl.
_MIN_CLIP_SECONDS = 10
_BAD_LINK = "仅支持 B 站公开录播的 /video/ 链接，不支持直播或其他来源。"
_BAD_PAGE = "链接指定的分 P 无效，或该分 P 不存在。"
_BAD_SHORT = "B 站短链接没有指向可支持的录播，请粘贴录播页链接。"
_UNAVAILABLE = "此录播无法匿名获取，可能已下架、需要登录或受到地区限制。"
_RESTRICTED = "此录播禁止下载、需要付费或受到其他访问限制。"
_UNSUPPORTED = "此录播未提供受支持的公开 AVC/AAC 音视频。"
_LOOKUP_FAILED = "无法读取 B 站录播信息，请稍后重试。"
_DOWNLOAD_FAILED = "B 站录播下载失败或媒体不完整，请稍后重试。"


@dataclass(frozen=True)
class _BilibiliRef(SourceRef):
    cid: int
    duration: int | None


class BilibiliSource:
    def __init__(self, *, open_url: Callable[[str], AbstractContextManager[HTTPResponse]] | None = None):
        self._open = open_url or _anonymous_get

    def resolve(self, link: str) -> SourceRef:
        target = _split(link)
        requested = _page_parameter(target)
        if target.netloc.lower() == "b23.tv":
            target = self._expand_short_link(target)
            redirected_page = _page_parameter(target)
            if requested is not None and redirected_page not in {None, requested}:
                raise RecordingError(_BAD_PAGE)
            if requested is None:
                requested = redirected_page
        video = _video_id(target)
        data = self._api("/x/web-interface/view", {"bvid": video}, failure=_LOOKUP_FAILED)
        if data.get("bvid") != video:
            raise RecordingError(_LOOKUP_FAILED)
        _check_access(data)
        pages = data.get("pages")
        if not isinstance(pages, list) or not pages:
            raise RecordingError(_LOOKUP_FAILED)
        by_number = {}
        for item in pages:
            if not isinstance(item, dict):
                raise RecordingError(_LOOKUP_FAILED)
            number, cid = item.get("page"), item.get("cid")
            if not _positive_int(number) or not _positive_int(cid) or number in by_number:
                raise RecordingError(_LOOKUP_FAILED)
            by_number[number] = item
        if requested is None:
            if len(by_number) != 1:
                raise PageChoiceRequired(tuple(
                    SourcePage(number, _page_title(item), _page_link(video, number))
                    for number, item in sorted(by_number.items())
                ))
            requested = next(iter(by_number))
        if requested not in by_number:
            raise RecordingError(_BAD_PAGE)
        page = by_number[requested]
        duration = page.get("duration")
        return _BilibiliRef(_page_link(video, requested), video, requested, page["cid"],
                            duration if _positive_int(duration) else None)

    def acquire(self, source: SourceRef, destination: Path) -> None:
        self.acquire_with_admission(source, destination, lambda: None)

    def acquire_with_admission(self, source: SourceRef, destination: Path, admit_work: Callable[[], None]) -> None:
        if not isinstance(source, _BilibiliRef):
            raise RecordingError(_BAD_LINK)
        admit_work()
        data = self._api("/x/player/playurl", {
            "bvid": source.bvid, "cid": source.cid, "qn": _ANONYMOUS_QUALITY,
            "fnval": 16, "fnver": 0, "fourk": 0,
        }, failure=_DOWNLOAD_FAILED)
        if data.get("is_preview"):
            raise RecordingError(_RESTRICTED)
        dash, quality = data.get("dash"), data.get("quality")
        if not isinstance(dash, dict) or not _positive_int(quality):
            raise RecordingError(_UNSUPPORTED)
        video_url = _track_url(dash.get("video"), "avc1.", max_id=min(quality, _ANONYMOUS_QUALITY))
        audio_url = _track_url(dash.get("audio"), "mp4a.")
        try:
            deadline = time.monotonic() + 7200
            with TemporaryDirectory(prefix="bilibili-", dir=destination.parent) as folder:
                stage = Path(folder)
                video, audio, joined = stage / "video.m4s", stage / "audio.m4s", stage / "original.mp4"
                admit_work()
                used = self._download(video_url, video, _MAX_MEDIA, deadline)
                admit_work()
                self._download(audio_url, audio, _MAX_MEDIA - used, deadline)
                admit_work()
                _mux(video, audio, joined)
                admit_work()
                _validate_recording(joined, source.duration, data.get("timelength"))
                joined.replace(destination)
        except (RecordingError, WorkStopped):
            raise
        except (OSError, EOFError, HTTPException, ValueError, subprocess.SubprocessError, ClipkitError):
            raise RecordingError(_DOWNLOAD_FAILED) from None

    def _expand_short_link(self, target: SplitResult) -> SplitResult:
        match = re.fullmatch(r"/([A-Za-z0-9]{1,32})/?", target.path)
        if not match:
            raise RecordingError(_BAD_SHORT)
        try:
            with self._open(f"https://b23.tv/{match[1]}") as response:
                locations = response.headers.get_all("Location") or []
                if response.status not in {301, 302, 303, 307, 308} or len(locations) != 1:
                    raise RecordingError(_BAD_SHORT)
                location = locations[0]
            resolved = _split(f"https:{location}" if location.startswith("//") else location)
            _video_id(resolved)
        except (OSError, HTTPException, RecordingError):
            raise RecordingError(_BAD_SHORT) from None
        # Never request the redirect URL; only use its validated ID and P.
        return resolved

    def _api(self, path: str, params: dict, *, failure: str) -> dict:
        try:
            with self._open(f"{_API}{path}?{urlencode(params)}") as response:
                if response.status in (401, 403, 404, 412, 451):
                    raise RecordingError(_UNAVAILABLE)
                if response.status != 200:
                    raise RecordingError(failure)
                payload = json.loads(b"".join(_blocks(response, _MAX_METADATA, time.monotonic() + 20)))
        except (OSError, EOFError, HTTPException, ValueError, RecursionError):
            raise RecordingError(failure) from None
        if not isinstance(payload, dict):
            raise RecordingError(failure)
        if payload.get("code") in (-101, -10403, -403, -404, 62002, 62004):
            raise RecordingError(_UNAVAILABLE)
        if type(payload.get("code")) is not int or payload["code"] != 0 or not isinstance(payload.get("data"), dict):
            raise RecordingError(failure)
        return payload["data"]

    def _download(self, url: str, destination: Path, limit: int, deadline: float) -> int:
        with self._open(url) as response:
            if response.status != 200:
                raise RecordingError(_DOWNLOAD_FAILED)
            with destination.open("xb") as stream:
                size = sum(stream.write(block) for block in _blocks(response, limit, deadline))
        if not size:
            raise RecordingError(_DOWNLOAD_FAILED)
        return size


def _split(url: str) -> SplitResult:
    if (not isinstance(url, str) or len(url) > 4096 or "\\" in url
            or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in url)):
        raise RecordingError(_BAD_LINK)
    try:
        target = urlsplit(url)
    except ValueError:
        raise RecordingError(_BAD_LINK) from None
    if target.scheme not in {"http", "https"} or not target.netloc:
        raise RecordingError(_BAD_LINK)
    return target


def _video_id(target: SplitResult) -> str:
    match = re.fullmatch(rf"/video/({_BVID})/?", target.path)
    if target.netloc.lower() not in _VIDEO_HOSTS or not match:
        raise RecordingError(_BAD_LINK)
    return match[1]


def _page_parameter(target: SplitResult) -> int | None:
    try:
        values = parse_qs(target.query, keep_blank_values=True, max_num_fields=32).get("p")
    except ValueError:
        raise RecordingError(_BAD_PAGE) from None
    if values is None:
        return None
    if len(values) != 1 or not re.fullmatch(r"[1-9][0-9]{0,8}", values[0]):
        raise RecordingError(_BAD_PAGE)
    return int(values[0])


def _page_link(video: str, page: int) -> str:
    return f"https://www.bilibili.com/video/{video}/?p={page}"


def _page_title(item: dict) -> str:
    part = item.get("part")
    if isinstance(part, str):
        # Treat metadata only as UI text. Drop control characters and bound labels.
        cleaned = "".join(ch for ch in part[:300] if ch.isprintable()).strip()[:120]
        if cleaned:
            return cleaned
    return "未命名"


def _positive_int(value: object) -> bool:
    return type(value) is int and 0 < value < 2**63


def _check_access(data: dict) -> None:
    rights = data.get("rights")
    if data.get("state") != 0 or data.get("redirect_url"):
        raise RecordingError(_UNAVAILABLE)
    if not isinstance(rights, dict) or rights.get("download") != 1:
        raise RecordingError(_RESTRICTED)
    flags = ("pay", "ugc_pay", "ugc_pay_preview", "arc_pay", "movie", "is_stein_gate", "is_upower_exclusive", "is_upower_preview")
    if any(rights.get(flag) or data.get(flag) for flag in flags):
        raise RecordingError(_RESTRICTED)


def _track_url(tracks: object, codec: str, *, max_id: int | None = None) -> str:
    if not isinstance(tracks, list):
        raise RecordingError(_UNSUPPORTED)
    matching = [track for track in tracks if isinstance(track, dict)
                and _positive_int(track.get("id")) and (max_id is None or track["id"] <= max_id)
                and isinstance(track.get("codecs"), str) and track["codecs"].startswith(codec)]
    if not matching:
        raise RecordingError(_UNSUPPORTED)
    track = max(matching, key=lambda item: item["id"])
    url = track.get("baseUrl") or track.get("base_url")
    try:
        target = _split(url)
    except RecordingError:
        raise RecordingError(_UNSUPPORTED) from None
    if (not url.isascii() or target.scheme != "https" or not _CDN_HOST.fullmatch(target.netloc.lower())
            or not target.path.startswith("/") or target.path.startswith("//") or target.fragment):
        raise RecordingError(_UNSUPPORTED)
    return url


@contextmanager
def _anonymous_get(url: str):
    # Targets have already been chosen/validated by operation. The low-level
    # client doesn't follow redirects, use env proxies, or send login cookies.
    target = urlsplit(url)
    connection = HTTPSConnection(target.hostname, timeout=20)
    try:
        connection.request("GET", urlunsplit(("", "", target.path, target.query, "")), headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
            "Referer": "https://www.bilibili.com/",
        })
        with connection.getresponse() as response:
            yield response
    finally:
        connection.close()


def _blocks(response: HTTPResponse, limit: int, deadline: float):
    lengths = response.headers.get_all("Content-Length") or []
    if lengths and (len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,20}", lengths[0])):
        raise EOFError
    expected = int(lengths[0]) if lengths else None
    if expected is not None and expected > limit:
        raise EOFError
    size = 0
    while time.monotonic() < deadline:
        block = response.read1(256 * 1024)
        if not block:
            if expected is not None and size != expected:
                raise EOFError
            return
        size += len(block)
        if size > limit:
            raise EOFError
        yield block
    raise TimeoutError


def _validate_recording(path: Path, page_duration: int | None, play_duration_ms: object) -> None:
    raw, probe = probe_video(path)
    if probe["video_codec"] != "h264" or probe["audio_codecs"] != ["aac"]:
        raise RecordingError(_UNSUPPORTED)
    durations = [float(stream.get("duration") or "nan") for stream in raw["streams"]]
    if not all(math.isfinite(seconds) and seconds > 0 for seconds in durations):
        raise RecordingError(_DOWNLOAD_FAILED)
    # Both tracks must reach the end of the selected P. Allow two seconds
    # for Bilibili's rounded duration and minor normal track offsets.
    shortest = min(durations)
    advertised = play_duration_ms / 1000 if _positive_int(play_duration_ms) else 0
    if max(max(durations), page_duration or 0, advertised) - shortest > 2:
        raise RecordingError(_DOWNLOAD_FAILED)
    length = probe["duration_seconds"]
    if length is None or not math.isfinite(length):
        raise RecordingError(_DOWNLOAD_FAILED)
    if length < _MIN_CLIP_SECONDS:
        raise RecordingError(f"录播不足 {_MIN_CLIP_SECONDS} 秒，无法一键剪。")


def _mux(video: Path, audio: Path, output: Path) -> None:
    # Force the MP4 demuxer and disable data references on untrusted inputs;
    # a CDN response is not permission to open a playlist, file or URL in it.
    mp4_input = ["-protocol_whitelist", "file", "-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0"]
    subprocess.run([
        ffmpeg_path(), "-nostdin", "-v", "error", "-xerror", "-n",
        *mp4_input, "-i", str(video), *mp4_input, "-i", str(audio),
        "-map", "0:v:0", "-map", "1:a:0", "-map_metadata", "-1", "-map_metadata:s", "-1",
        "-map_chapters", "-1", "-c", "copy", "-movflags", "+faststart", str(output),
    ], check=True, capture_output=True, timeout=1800)
