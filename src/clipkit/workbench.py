"""One active workbench run, independent of any HTTP request or tab."""

import logging
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Protocol, runtime_checkable
from uuid import uuid4

from .asr import DEFAULT_ASR_WORKERS, TRANSCRIPT_PATH, AsrProvider
from .coarse import CANDIDATES_PATH
from .errors import BudgetExceeded, ClipkitError, WorkStopped
from .jobio import load_job, read_json, write_json
from .llm import JsonChatProvider
from .media import managed_media_file as _managed_file
from .paid_requests import PaidRequests
from .prepare import prepare_job
from .workbench_batch import BatchIncomplete, produce_batch
from .workbench_history import ACTIVE, RunHistory, clip_urls, source_url
from .workbench_trim import UnknownTrim, WorkbenchTrim

STAGES = (
    "source", "probe", "audio", "transcribe", "coarse", "select",
    "translate", "subtitles", "render", "check",
)
LOGGER = logging.getLogger(__name__)
_MANUAL_STOP = "手动停止。已发出的请求和已启动的选片 Agent 仍可能计费；已交付的成片已保留。"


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


@runtime_checkable
class GuardedRecordingSource(RecordingSource, Protocol):
    def acquire_with_admission(
        self, source: SourceRef, destination: Path, admit_work: Callable[[], None],
    ) -> None:
        """Check admission separately before starting each request or process."""
        ...


class InvalidRun(ValueError):
    pass


class BusyRun(ValueError):
    pass


class MissingRun(ValueError):
    pass


class RunStorageError(RuntimeError):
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

    def payload(self, run_id: str, source_id: str) -> dict:
        return {
            "id": self.id,
            "source_id": source_id,
            "selection_id": self.selection.id,
            "title": self.selection.title,
            "duration_seconds": self.duration,
            "source_range": {"start": self.selection.start, "end": self.selection.end},
            **clip_urls(run_id, self.id),
        }


@dataclass
class _Run:
    id: str
    source: SourceRef
    count: int
    source_id: str = field(default_factory=lambda: uuid4().hex)
    status: str = "queued"
    started: list[str] = field(default_factory=list)
    clips: list[_Clip] = field(default_factory=list)
    message: str | None = None
    reason_code: str | None = None
    spent_usd: float = 0.0
    source_ready: bool = False
    failed_stage: str | None = None

    def admit_work(self) -> None:
        if self.reason_code == "manual_stop":
            raise WorkStopped(_MANUAL_STOP)

    def snapshot(self) -> dict:
        def stage_status(stage: str) -> str:
            if stage not in self.started:
                return "pending"
            if stage == self.failed_stage:
                return "interrupted" if self.reason_code == "manual_stop" else "failed"
            if stage == self.started[-1] and self.status == "running":
                return "running"
            return "done"

        clips = [clip.payload(self.id, self.source_id) for clip in self.clips]
        return {
            "id": self.id,
            "source_id": self.source_id,
            "source_preview_url": source_url(self.id, self.source_id) if self.source_ready else None,
            "link": self.source.link,
            "status": self.status,
            "count": self.count,
            "delivered": len(clips),
            "stages": [{"id": stage, "status": stage_status(stage)} for stage in STAGES],
            "clips": clips,
            "message": self.message,
            "reason_code": self.reason_code,
            "spent_usd": self.spent_usd,
        }


class Workbench:
    def __init__(
        self,
        runs_dir: Path,
        *,
        source: RecordingSource,
        asr: AsrProvider,
        llm: JsonChatProvider,
        select: Callable[[Path], None] | None = None,
        select_paid: Callable[[Path, PaidRequests], None] | None = None,
        fixture_link: str | None = None,
        asr_price_per_hour_usd: float = 0.0,
        llm_price_per_1m_input_usd: float = 0.0,
        llm_price_per_1m_output_usd: float = 0.0,
        asr_workers: int = DEFAULT_ASR_WORKERS,
        language: str = "ja",
    ):
        self.runs_dir = runs_dir.resolve()
        self._asr_workers = asr_workers
        self._language = language
        self.fixture_link = fixture_link
        self._source = source
        self._asr = asr
        self._llm = llm
        if select is not None and select_paid is None:
            self._select = lambda job_dir, _paid: select(job_dir)
        elif select is None and select_paid is not None:
            self._select = select_paid
        else:
            raise ValueError("Provide exactly one Workbench selector")
        self._asr_price = asr_price_per_hour_usd
        self._llm_price_in = llm_price_per_1m_input_usd
        self._llm_price_out = llm_price_per_1m_output_usd
        self._lock = threading.Lock()
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="clipkit-workbench")
        self._current: _Run | None = None
        self._history = RunHistory(self.runs_dir)
        self.trim = WorkbenchTrim(
            self.runs_dir, source, self._worker, asr=asr, llm=llm,
            asr_price=self._asr_price, llm_prices=(self._llm_price_in, self._llm_price_out),
        )

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self._worker.shutdown()

    def current(self) -> dict | None:
        with self._lock:
            return self._history.latest()

    def overview(self) -> dict:
        with self._lock:
            return {
                "run": self._history.latest(),
                "fixture_link": self.fixture_link,
                "recent_runs": self._history.recent(),
            }

    def get_run(self, run_id: str) -> dict | None:
        with self._lock:
            return self._history.get(run_id)

    def trim_source(self, source_id: str) -> dict:
        with self._lock:
            try:
                return self.trim.source(source_id)
            except UnknownTrim:
                run = self._history.find_source(source_id)
                if run is None:
                    raise
                self.trim.restore_source(self.runs_dir / run["id"], source_id, run["link"])
                return self.trim.source(source_id)

    def _resolve_recording(self, link: object) -> SourceRef:
        # Both ways of opening an original must resolve an explicit page before
        # creating a job or acquiring any media.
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
            raise InvalidRun("此录播链接不可用于剪辑台。")
        return source

    def prepare_source(self, link: object) -> dict:
        return self.trim.prepare_source(self._resolve_recording(link))

    def start(self, link: object, count: object) -> dict:
        if type(count) is not int or not 1 <= count <= 10:
            raise InvalidRun("指定成片数须为 1–10 的整数。")
        with self._lock:
            self._ensure_idle()
        source = self._resolve_recording(link)
        with self._lock:
            self._ensure_idle()
            run = _Run(uuid4().hex, source, count)
            try:
                self._history.record(run.snapshot())
            except OSError as exc:
                LOGGER.exception("无法创建剪辑台任务记录")
                raise RunStorageError("无法保存任务记录；一键剪未启动。") from exc
            self._current = run
            self._worker.submit(self._process, run)
            return run.snapshot()

    def stop(self, run_id: str) -> dict:
        with self._lock:
            run = self._current
            if run is None or run.id != run_id or run.status not in ACTIVE:
                if self._history.get(run_id) is None:
                    raise MissingRun("找不到此任务。")
                raise BusyRun("此任务已不在处理，未停止其他任务。")
            if run.reason_code != "manual_stop":
                run.reason_code = "manual_stop"
                run.message = "正在停止；已发出的请求和已启动的选片 Agent 仍可能计费，返回用量后会更新已计花费。"
                try:
                    self._history.record(run.snapshot())
                except OSError as exc:
                    LOGGER.exception("无法保存剪辑台停止状态")
                    raise RunStorageError("已收到停止请求，但无法保存停止状态。") from exc
            return run.snapshot()

    def _ensure_idle(self) -> None:
        if self._current and self._current.status in ACTIVE:
            raise BusyRun("已有一键剪正在处理，请等待本次任务结束。")

    def media_path(self, run_id: str, clip_id: str) -> Path | None:
        with self._lock:
            path = self._history.media_path(run_id, clip_id)
        if path is None:
            path = self.trim.media_file(run_id, clip_id)
        return self._available_media(path, run_id)

    def source_path(self, run_id: str, source_id: str) -> Path | None:
        try:
            return self.trim.source_file(run_id, source_id)
        except UnknownTrim:
            # One-click can expose the downloaded original before probe, and
            # old history retains its registered preview before trim attaches it.
            with self._lock:
                run = self._history.get(run_id)
            if run and run["source_id"] == source_id and run.get("source_preview_url") == source_url(run_id, source_id):
                return self._available_media(self.runs_dir / run_id / "source.mp4", run_id)
            return None

    def _available_media(self, path: Path | None, run_id: str) -> Path | None:
        if path is None:
            return None
        try:
            return _managed_file(path, self.runs_dir / run_id)
        except (ClipkitError, OSError, RuntimeError):
            return None

    def _process(self, run: _Run) -> None:
        def admit_work() -> None:
            with self._lock:
                run.admit_work()

        def enter_stage(stage: str) -> None:
            with self._lock:
                run.admit_work()
                run.status = "running"
                if stage == "select" and stage in run.started:
                    del run.started[run.started.index(stage):]
                run.started.append(stage)
                self._history.record(run.snapshot())

        def publish_spend(spent_usd: float) -> None:
            # PaidRequests calls this under the same lock as stop and snapshots.
            if run.spent_usd != spent_usd:
                run.spent_usd = spent_usd
                self._history.record(run.snapshot())

        paid = PaidRequests(self._lock, admit_work=run.admit_work, on_spend=publish_spend)
        try:
            enter_stage("source")
            run_dir = self.runs_dir / run.id
            source_path = run_dir / "source.mp4"
            if isinstance(self._source, GuardedRecordingSource):
                self._source.acquire_with_admission(run.source, source_path, admit_work)
            else:
                self._source.acquire(run.source, source_path)
            _managed_file(source_path, run_dir)
            journal = run_dir / "run.json"
            manifest = {
                "schema_version": 1,
                "run_id": run.id,
                "count": run.count,
                "selections": [],
                "clips": [],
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
                run.source_ready = True
                run.admit_work()

            prepared = prepare_job(
                source_path, run_dir / "jobs", asr_provider=self._asr,
                llm_provider=self._llm, on_stage=enter_stage, coarse_top=None,
                on_probe=lambda probe: self.trim.attach_source(run_dir, run.source_id, run.source.link, probe),
                asr_price_per_hour_usd=self._asr_price,
                asr_workers=self._asr_workers, language=self._language,
                llm_price_per_1m_input_usd=self._llm_price_in,
                llm_price_per_1m_output_usd=self._llm_price_out,
                paid=paid,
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

            def selection_dir(selection_id: str) -> Path:
                return job_dir / "artifacts" / "workbench-selections" / selection_id

            def record_selection(selected: dict) -> str:
                selection_id = uuid4().hex
                record = selection_dir(selection_id) / "selection.json"
                with self._lock:
                    run.admit_work()
                    write_json(record, selected)
                    entry = {"id": selection_id, "source_id": run.source_id,
                             "record": record.relative_to(run_dir).as_posix()}
                    manifest["selections"].append(entry)
                    manifest.setdefault("selection", entry)  # First record for single-clip readers.
                    write_json(journal, manifest)
                return selection_id

            def record_delivery(selection_id: str, result: dict) -> None:
                selected = result["selection"]
                selection = _Selection(selection_id, selected["title"], selected["start"], selected["end"])
                path = _managed_file(Path(result["output_path"]), job_dir)
                clip = _Clip(uuid4().hex, selection, result["duration_seconds"])
                with self._lock:
                    run.admit_work()
                    # The pipeline's latest selection and check files are mutable;
                    # the records referenced by delivered clips must not be.
                    check_path = selection_dir(selection_id) / "check.json"
                    write_json(check_path, read_json(_managed_file(job_dir / result["check"]["report"], job_dir)))
                    entry = {"id": clip.id, "selection_id": selection.id,
                             "media": path.relative_to(run_dir).as_posix(),
                             "check": check_path.relative_to(run_dir).as_posix()}
                    manifest["clips"].append(entry)
                    manifest.setdefault("clip", entry)
                    write_json(journal, manifest)
                    clips = [*run.clips, clip]
                    status = "completed" if len(clips) == run.count else "running"
                    published = replace(run, clips=clips, status=status)
                    self._history.record(published.snapshot(), delivery=(clip.id, path))
                    run.clips = clips
                    run.status = status

            produce_batch(
                job_dir, run.count, select=self._select, llm=self._llm,
                price_per_1m_input_usd=self._llm_price_in,
                price_per_1m_output_usd=self._llm_price_out,
                on_stage=enter_stage, on_selection=record_selection, on_delivery=record_delivery,
                paid=paid,
            )
        except BatchIncomplete as exc:
            self._fail(run, str(exc), reason_code=exc.reason_code, stage_failed=exc.stage_failed)
        except BudgetExceeded as exc:
            reason = {
                "budget_limit": "已达到预算上限",
                "budget_approval": "已达到预算的 80%，未获继续授权",
                "budget_estimate": "预计继续转写会触发预算保护",
                "agent_budget": "剩余预算不足以再启动选片",
            }.get(exc.reason_code, "已触发预算保护")
            self._fail(run, f"{reason}，已停止提交新付费请求（已计花费 ${run.spent_usd:.2f}）。",
                       reason_code=exc.reason_code)
        except WorkStopped:
            self._fail(run, _MANUAL_STOP)
        except RecordingError as exc:
            self._fail(run, str(exc))
        except Exception:
            LOGGER.exception("剪辑台任务 %s 在 %s 阶段失败", run.id, run.started[-1] if run.started else "queued")
            self._fail(run, "此阶段处理失败，未交齐指定成片数。可在启动剪辑台的终端查看详细信息。")

    def _fail(
        self, run: _Run, message: str, *, reason_code: str = "processing_error", stage_failed: bool = True,
    ) -> None:
        with self._lock:
            run.status = "incomplete"
            if run.reason_code == "manual_stop":
                run.message = _MANUAL_STOP
            else:
                run.reason_code = reason_code
                run.message = message
            if stage_failed and run.started:
                run.failed_stage = run.started[-1]
            self._history.record(run.snapshot())
