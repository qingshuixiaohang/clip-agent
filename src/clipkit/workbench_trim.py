"""Managed original recordings and manual edits, independent of AI delivery."""

import logging
import math
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

from .asr import AsrProvider
from .errors import BudgetExceeded, ClipkitError
from .jobio import load_job, read_json, write_json
from .jobs import run_job
from .llm import JsonChatProvider
from .media import managed_media_file
from .paid_requests import PaidRequests
from .workbench_history import source_url
from .workbench_trim_render import MissingSubtitles, render_trim

if TYPE_CHECKING:
    from .workbench import RecordingSource, SourceRef

LOGGER = logging.getLogger(__name__)


class InvalidTrim(ValueError):
    pass


class BusyTrim(ValueError):
    pass


class UnknownTrim(ValueError):
    pass


@dataclass
class _Original:
    directory: Path
    id: str
    link: str
    status: str = "queued"
    job_dir: Path | None = None
    duration: float | None = None
    message: str | None = None
    file_stamp: tuple[int, int] | None = None

    @property
    def path(self) -> Path:
        return self.directory / "source.mp4"

    def snapshot(self) -> dict:
        ready = self.status == "ready"
        return {
            "id": self.id,
            "link": self.link,
            "status": self.status,
            "duration_seconds": self.duration if ready else None,
            "preview_url": source_url(self.directory.name, self.id) if ready else None,
            "message": self.message,
        }


@dataclass(frozen=True)
class SourceRange:
    start: float
    end: float

    @classmethod
    def parse(cls, value: object, duration: float) -> "SourceRange":
        if isinstance(value, dict) and set(value) == {"start", "end"}:
            start, end = value["start"], value["end"]
            if (
                type(start) in (int, float) and type(end) in (int, float)
                and 0 <= start < end <= duration
                and round(start, 3) == start and round(end, 3) == end
            ):
                return cls(float(start), float(end))
        raise InvalidTrim("起止时间须在原片范围内，起点小于终点，最多精确到毫秒。")

    def snapshot(self) -> dict:
        return {"start": self.start, "end": self.end}


def _parse_ranges(value: object, duration: float) -> tuple[SourceRange, ...]:
    if not isinstance(value, list) or not value:
        raise InvalidTrim("至少保留一个原片区间才能导出。")
    ranges = tuple(SourceRange.parse(item, duration) for item in value)
    if any(left.end > right.start for left, right in zip(ranges, ranges[1:])):
        raise InvalidTrim("保留区间须按原片时间排列，且不能重叠。")
    return ranges


@dataclass
class _Edit:
    id: str
    original: _Original
    source_ranges: tuple[SourceRange, ...]
    status: str = "queued"
    duration: float | None = None
    message: str | None = None

    def snapshot(self) -> dict:
        url = f"/media/{self.original.directory.name}/{self.id}.mp4"
        return {
            "id": self.id,
            "source_id": self.original.id,
            "source_ranges": [span.snapshot() for span in self.source_ranges],
            "status": self.status,
            "duration_seconds": self.duration,
            "message": self.message,
            "preview_url": url if self.status == "completed" else None,
            "download_url": f"{url}/download" if self.status == "completed" else None,
        }


class WorkbenchTrim:
    def __init__(
        self, runs_dir: Path, source: "RecordingSource", worker: ThreadPoolExecutor,
        *, asr: AsrProvider, llm: JsonChatProvider,
        asr_price: float, llm_prices: tuple[float, float],
    ):
        self._runs_dir = runs_dir
        self._source = source
        self._asr = asr
        self._llm = llm
        self._asr_price = asr_price
        self._llm_prices = llm_prices
        # Use the same worker as one-click so steps sharing a source job never race.
        self._worker = worker
        self._lock = threading.Lock()
        self._originals: dict[str, _Original] = {}
        self._edits: dict[str, _Edit] = {}
        self._media: dict[tuple[str, str], Path] = {}
        self._active: _Original | _Edit | None = None

    def _ensure_idle(self) -> None:
        if self._active and self._active.status in {"queued", "preparing", "running"}:
            raise BusyTrim("已有手动剪辑操作正在处理。")

    def prepare_source(self, ref: "SourceRef") -> dict:
        with self._lock:
            self._ensure_idle()
            original = _Original(self._runs_dir / uuid4().hex, uuid4().hex, ref.link)
            self._originals[original.id] = original
            self._active = original
            self._worker.submit(self._acquire, original, ref)
            return original.snapshot()

    def attach_source(self, directory: Path, source_id: str, link: str, probed: dict) -> None:
        """Register the exact original already acquired by one-click."""
        original = _Original(directory, source_id, link)
        try:
            self._ready(original, probed)
        except ClipkitError:
            original.status = "failed"
            original.message = "此原录播缺少有效的时长或音轨，不能手动剪辑。"
        with self._lock:
            self._originals[source_id] = original

    def restore_source(self, directory: Path, source_id: str, link: str) -> None:
        """Reopen a verified original without downloading it or calling a model."""
        original = _Original(directory, source_id, link)
        try:
            record = read_json(managed_media_file(directory / "run.json", directory))
            if record["run_id"] != directory.name or record["source"]["id"] != source_id:
                raise ClipkitError("原录播记录不匹配")
            prep = record["preparation"]
            relative_job = Path(prep["directory"])
            if relative_job.anchor or ".." in relative_job.parts:
                raise ClipkitError("备料不在任务目录内")
            job_dir = directory / relative_job
            job = read_json(managed_media_file(job_dir / "job.json", directory))
            state = read_json(managed_media_file(job_dir / "state.json", directory))
            probe = state["steps"]["probe"]
            if job["input_fingerprint"] != prep["source_fingerprint"] or probe["status"] != "done":
                raise ClipkitError("备料与原录播记录不匹配")
            self._ready(original, {"job_dir": str(job_dir), "video": probe["summary"]})
        except (ClipkitError, KeyError, OSError, RuntimeError, TypeError, ValueError) as exc:
            raise UnknownTrim("此任务的原录播或备料已不可用，不能从此区间开剪。") from exc
        with self._lock:
            self._originals[source_id] = original

    def source(self, source_id: str) -> dict:
        with self._lock:
            original = self._originals.get(source_id)
            if original is None:
                raise UnknownTrim("找不到原录播。")
            if original.status == "ready" and not self._available(original):
                raise UnknownTrim("原录播已不可用，请重新准备原片。")
            return original.snapshot()

    def export(self, source_id: object, source_ranges: object) -> dict:
        with self._lock:
            original = self._originals.get(source_id) if isinstance(source_id, str) else None
            if original is None or original.status != "ready" or not self._available(original):
                raise UnknownTrim("原录播不可用，请重新准备原片。")
            ranges = _parse_ranges(source_ranges, original.duration)
            self._ensure_idle()
            edit = _Edit(uuid4().hex, original, ranges)
            self._edits[edit.id] = edit
            self._active = edit
            self._worker.submit(self._render, edit)
            return edit.snapshot()

    def edit(self, edit_id: str) -> dict:
        with self._lock:
            edit = self._edits.get(edit_id)
            if edit is None:
                raise UnknownTrim("找不到手动成片。")
            return edit.snapshot()

    def source_file(self, directory_id: str, source_id: str) -> Path | None:
        with self._lock:
            original = self._originals.get(source_id)
            if original is None:
                raise UnknownTrim("找不到原录播。")
            if original.directory.name != directory_id or original.status != "ready":
                return None
            return original.path if self._available(original) else None

    def media_file(self, directory_id: str, media_id: str) -> Path | None:
        with self._lock:
            return self._media.get((directory_id, media_id))

    def _acquire(self, original: _Original, ref: "SourceRef") -> None:
        with self._lock:
            original.status = "preparing"
        try:
            original.directory.mkdir(parents=True)
            self._source.acquire(ref, original.path)
            managed_media_file(original.path, original.directory)
            probed = run_job(original.path, original.directory / "jobs")
            self._ready(original, probed)
        except Exception:
            LOGGER.exception("手动剪辑无法准备原录播 %s", original.id)
            with self._lock:
                original.status = "failed"
                original.message = "无法准备可播放的原录播。可在启动剪辑台的终端查看详细信息。"

    def _ready(self, original: _Original, probed: dict) -> None:
        media = probed.get("video") or {}
        duration = media.get("duration_seconds")
        if not duration or not math.isfinite(duration) or duration <= 0 or not media.get("audio_codecs"):
            raise ClipkitError("原录播没有有效的时长或音轨")
        job_dir = Path(probed["job_dir"])
        source = load_job(job_dir)["input"]
        original.file_stamp = (source["size_bytes"], source["mtime_ns"])
        if Path(source["path"]) != original.path or not self._available(original):
            raise ClipkitError("原录播与备料时的文件不匹配")
        with self._lock:
            original.job_dir = job_dir
            original.duration = duration
            original.status = "ready"

    @staticmethod
    def _available(original: _Original) -> bool:
        try:
            file = managed_media_file(original.path, original.directory).stat()
            return (file.st_size, file.st_mtime_ns) == original.file_stamp
        except (ClipkitError, OSError, RuntimeError):
            return False

    def _render(self, edit: _Edit) -> None:
        original = edit.original
        with self._lock:
            edit.status = "running"
        try:
            job_dir = original.job_dir
            if job_dir is None or not self._available(original):
                raise UnknownTrim("原录播已不可用，请重新准备原片。")
            edit_dir = original.directory / "edits" / edit.id
            result = render_trim(
                job_dir, edit_dir,
                source_ranges=tuple((span.start, span.end) for span in edit.source_ranges),
                asr=self._asr, llm=self._llm,
                asr_price=self._asr_price, llm_prices=self._llm_prices,
                # Share the source job's ledger, not the AI run's Stop state.
                paid=PaidRequests(self._lock, admit_work=lambda: None, on_spend=lambda *_: None),
            )
            path = managed_media_file(Path(result["output_path"]), edit_dir)
            write_json(edit_dir / "edit.json", {
                "schema_version": 2,
                "id": edit.id,
                "source_id": original.id,
                "source_ranges": [span.snapshot() for span in edit.source_ranges],
                "media": path.relative_to(edit_dir).as_posix(),
            })
            with self._lock:
                self._media[original.directory.name, edit.id] = path
                edit.duration = result["duration_seconds"]
                edit.status = "completed"
        except (UnknownTrim, MissingSubtitles) as exc:
            self._fail_edit(edit, str(exc))
        except BudgetExceeded:
            self._fail_edit(edit, "字幕处理已达到任务预算或 80% 确认线，未继续发起付费请求。")
        except Exception:
            LOGGER.exception("手动剪辑无法导出 %s", edit.id)
            self._fail_edit(edit, "无法生成双语成片。可在启动剪辑台的终端查看详细信息。")

    def _fail_edit(self, edit: _Edit, message: str) -> None:
        with self._lock:
            edit.status = "failed"
            edit.message = message
