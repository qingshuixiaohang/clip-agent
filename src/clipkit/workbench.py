"""One active workbench run, independent of any HTTP request or tab."""

import logging
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from .asr import DEFAULT_ASR_WORKERS, TRANSCRIPT_PATH, AsrProvider
from .coarse import CANDIDATES_PATH
from .errors import ClipkitError
from .jobio import load_job, load_state, read_json, write_json
from .llm import JsonChatProvider
from .prepare import prepare_job
from .produce import produce_job
from .selection import SELECTION_PATH

STAGES = (
    "source", "probe", "audio", "transcribe", "coarse", "select",
    "translate", "subtitles", "render", "check",
)
ACTIVE = {"queued", "running"}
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
LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class SourceRef:
    link: str
    bvid: str
    page: int


class RecordingError(ClipkitError):
    """A source adapter's display-safe error, not an upstream message."""


@dataclass(frozen=True)
class SourcePage:
    page: int
    title: str
    link: str


class PageChoiceRequired(RecordingError):
    def __init__(self, pages: tuple[SourcePage, ...]):
        super().__init__("此录播有多个分 P，请选择一 P。")
        self.pages = pages


class RecordingSource(Protocol):
    def resolve(self, link: str) -> SourceRef | None:
        """Resolve one recording using only validation and bounded metadata I/O."""
        ...

    def acquire(self, source: SourceRef, destination: Path) -> None:
        """Materialize the recording at the destination owned by the run."""
        ...


class InvalidRun(ValueError):
    pass


class BusyRun(ValueError):
    pass


@dataclass(frozen=True)
class _Selection:
    id: str
    title: str
    start: float
    end: float


@dataclass(frozen=True)
class _Clip:
    id: str
    selection: _Selection
    duration: float

    def payload(self, run_id: str) -> dict:
        url = f"/media/{run_id}/{self.id}.mp4"
        return {
            "id": self.id,
            "selection_id": self.selection.id,
            "title": self.selection.title,
            "duration_seconds": self.duration,
            "source_range": {"start": self.selection.start, "end": self.selection.end},
            "preview_url": url,
            "download_url": f"{url}/download",
        }


@dataclass
class _Run:
    id: str
    source: SourceRef
    source_id: str = field(default_factory=lambda: uuid4().hex)
    status: str = "queued"
    started: list[str] = field(default_factory=list)
    clip: _Clip | None = None
    message: str | None = None
    source_ready: bool = False

    def snapshot(self) -> dict:
        def stage_status(stage: str) -> str:
            if stage not in self.started:
                return "pending"
            if stage == self.started[-1]:
                if self.status == "running":
                    return "running"
                if self.status == "incomplete":
                    return "failed"
            return "done"

        clips = [self.clip.payload(self.id)] if self.clip else []
        return {
            "id": self.id,
            "source_id": self.source_id,
            "source_preview_url": (
                f"/media/{self.id}/source/{self.source_id}.mp4" if self.source_ready else None
            ),
            "link": self.source.link,
            "status": self.status,
            "count": 1,
            "delivered": len(clips),
            "stages": [{"id": stage, "status": stage_status(stage)} for stage in STAGES],
            "clips": clips,
            "message": self.message,
        }


@dataclass(frozen=True)
class ModelPrices:
    asr_per_hour: float = 0.0
    chat_input_per_1m: float = 0.0
    chat_output_per_1m: float = 0.0


class Workbench:
    def __init__(
        self,
        runs_dir: Path,
        *,
        source: RecordingSource,
        asr: AsrProvider,
        llm: JsonChatProvider,
        select: Callable[[Path], None],
        fixture_link: str | None = None,
        prices: ModelPrices = ModelPrices(),
        asr_workers: int = DEFAULT_ASR_WORKERS,
        language: str = "ja",
    ):
        self.runs_dir = runs_dir.resolve()
        self._prices = prices
        self._asr_workers = asr_workers
        self._language = language
        self.fixture_link = fixture_link
        self._source = source
        self._asr = asr
        self._llm = llm
        self._select = select
        self._lock = threading.Lock()
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="clipkit-workbench")
        self._current: _Run | None = None
        self._media: dict[tuple[str, str], Path] = {}
        self._originals: dict[tuple[str, str], Path] = {}

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self._worker.shutdown()

    def current(self) -> dict | None:
        with self._lock:
            return self._current.snapshot() if self._current else None

    def start(self, link: object, count: object) -> dict:
        if type(count) is not int or count != 1:
            raise InvalidRun("当前只支持指定成片数为 1。")
        with self._lock:
            self._ensure_idle()
        try:
            source = self._source.resolve(link.strip()) if isinstance(link, str) else None
        except PageChoiceRequired:
            raise
        except RecordingError as exc:
            raise InvalidRun(str(exc)) from exc
        except Exception:
            LOGGER.exception("无法解析录播来源")
            raise InvalidRun("无法读取录播信息，请稍后重试。") from None
        if source is None:
            raise InvalidRun("当前只支持页面提供的 B 站测试录播链接。")
        with self._lock:
            self._ensure_idle()
            run = _Run(uuid4().hex, source)
            self._worker.submit(self._process, run)
            self._current = run
            return run.snapshot()

    def _ensure_idle(self) -> None:
        if self._current and self._current.status in ACTIVE:
            raise BusyRun("已有一键剪正在处理，请等待本次任务结束。")

    def media_path(self, run_id: str, clip_id: str) -> Path | None:
        return self._registered_path(self._media, run_id, clip_id)

    def source_path(self, run_id: str, source_id: str) -> Path | None:
        return self._registered_path(self._originals, run_id, source_id)

    def _registered_path(self, registry: dict, run_id: str, media_id: str) -> Path | None:
        with self._lock:
            path = registry.get((run_id, media_id))
        if path is None:
            return None
        try:
            return _managed_file(path, self.runs_dir / run_id)
        except (ClipkitError, OSError, RuntimeError):
            return None

    def _process(self, run: _Run) -> None:
        def enter_stage(stage: str) -> None:
            with self._lock:
                run.status = "running"
                run.started.append(stage)

        try:
            enter_stage("source")
            run_dir = self.runs_dir / run.id
            run_dir.mkdir(parents=True)
            source_path = run_dir / "source.mp4"
            self._source.acquire(run.source, source_path)
            _managed_file(source_path, run_dir)
            journal = run_dir / "run.json"
            manifest = {
                "schema_version": 1,
                "run_id": run.id,
                "source": {
                    "id": run.source_id,
                    "platform": "bilibili",
                    "link": run.source.link,
                    "bvid": run.source.bvid,
                    "page": run.source.page,
                    "media": source_path.name,
                },
            }
            write_json(journal, manifest)
            with self._lock:
                self._originals[run.id, run.source_id] = source_path
                run.source_ready = True

            prepared = prepare_job(
                source_path, run_dir / "jobs", asr_provider=self._asr,
                asr_price_per_hour_usd=self._prices.asr_per_hour,
                asr_workers=self._asr_workers, language=self._language,
                llm_provider=self._llm, on_stage=enter_stage,
                llm_price_per_1m_input_usd=self._prices.chat_input_per_1m,
                llm_price_per_1m_output_usd=self._prices.chat_output_per_1m,
                # Check each paid batch before dispatching the next one.
                coarse_workers=1,
            )
            job_dir = Path(prepared["job_dir"])
            relative_job = job_dir.relative_to(run_dir).as_posix()
            source_fingerprint = load_job(job_dir)["input_fingerprint"]
            manifest["preparation"] = {
                "job_id": prepared["job_id"],
                "directory": relative_job,
                "source_fingerprint": source_fingerprint,
                "transcript": f"{relative_job}/{TRANSCRIPT_PATH}",
                "candidates": f"{relative_job}/{CANDIDATES_PATH}",
            }
            write_json(journal, manifest)

            enter_stage("select")
            self._select(job_dir)
            select_step = load_state(job_dir)["steps"].get("select", {})
            if select_step.get("status") != "done" or select_step.get("artifact") != SELECTION_PATH:
                raise ClipkitError("缺少有效的选片记录")
            selected = read_json(_managed_file(job_dir / SELECTION_PATH, run_dir))
            if selected["video_fingerprint"] != source_fingerprint:
                raise ClipkitError("选片记录不属于当前录播")
            selection_id = uuid4().hex
            manifest["selection"] = {
                "id": selection_id,
                "source_id": run.source_id,
                "record": f"{relative_job}/{SELECTION_PATH}",
            }
            write_json(journal, manifest)
            if selected.get("none"):
                with self._lock:
                    run.status = "no_clip"
                    run.message = "Agent 记录了「整场不剪」，未进入生产。"
                return
            selection = _Selection(selection_id, selected["title"], selected["start"], selected["end"])

            result = produce_job(
                job_dir, self._llm, on_stage=enter_stage,
                price_per_1m_input_usd=self._prices.chat_input_per_1m,
                price_per_1m_output_usd=self._prices.chat_output_per_1m,
            )
            check = result["check"]
            if not check["ok"]:
                reasons = "、".join(
                    _CHECK_LABELS.get(code, "成片质量不符合要求")
                    for code in check["failed_checks"]
                )
                self._fail(run, f"成片未通过自检：{reasons or '成片质量不符合要求'}。")
                return
            path = _managed_file(Path(result["output_path"]), job_dir)
            clip = _Clip(uuid4().hex, selection, result["duration_seconds"])
            manifest["clip"] = {
                "id": clip.id,
                "selection_id": selection.id,
                "media": path.relative_to(run_dir).as_posix(),
                "check": f"{relative_job}/{result['check']['report']}",
            }
            write_json(journal, manifest)
            with self._lock:
                self._media[run.id, clip.id] = path
                run.clip = clip
                run.status = "completed"
        except RecordingError as exc:
            self._fail(run, str(exc))
        except Exception:
            LOGGER.exception("剪辑台任务 %s 在 %s 阶段失败", run.id, run.started[-1])
            self._fail(run, "此阶段处理失败，没有交付。可在启动剪辑台的终端查看详细信息。")

    def _fail(self, run: _Run, message: str) -> None:
        with self._lock:
            run.status = "incomplete"
            run.message = message


def _managed_file(path: Path, directory: Path) -> Path:
    # Run roots are local configuration; URLs select only registered media IDs.
    if not path.is_relative_to(directory) or path.resolve(strict=True) != path or not path.is_file():
        raise ClipkitError("媒体文件不在任务管理的目录中")
    return path
