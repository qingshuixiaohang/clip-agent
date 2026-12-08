"""One active workbench run, independent of any HTTP request or tab."""

import logging
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Protocol, runtime_checkable
from uuid import uuid4

from .asr import DEFAULT_ASR_WORKERS, TRANSCRIPT_PATH, AsrProvider, transcribe_job
from .audio import prepare_audio
from .coarse import CANDIDATES_PATH, coarse_job
from .errors import BudgetExceeded, ClipkitError, ProviderError, WorkStopped
from .jobio import (
    budget_approved, fingerprint, load_job, load_state, read_json, save_state, workbench_agent_allowance, write_json,
)
from .jobs import run_job
from .llm import JsonChatProvider
from .media import managed_media_file as _managed_file
from .paid_requests import PaidRequests
from .workbench_batch import SELECTIONS_DIR, BatchIncomplete, produce_batch
from .workbench_history import ACTIVE, RunHistory, clip_urls, source_url
from .workbench_resume import (
    BUDGET_POLICY, PREP_ARTIFACTS, TEMPORARY_FAILURE, UnsafeResume, artifact_stamps, file_stamp, load_checkpoint,
)
from .workbench_trim import UnknownTrim, WorkbenchTrim

STAGES = (
    "source", "probe", "audio", "transcribe", "coarse", "select",
    "translate", "subtitles", "render", "check",
)
LOGGER = logging.getLogger(__name__)
_MANUAL_STOP = "手动停止。已发出的请求仍可能计费；已计花费只包含已返回的用量。已交付的成片已保留。"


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


@dataclass
class _Run:
    id: str
    source: SourceRef
    count: int
    over_80_approved: bool
    source_id: str = field(default_factory=lambda: uuid4().hex)
    status: str = "queued"
    started: list[str] = field(default_factory=list)
    clips: list[dict] = field(default_factory=list)
    message: str | None = None
    reason_code: str | None = None
    spent_usd: float = 0.0
    usage_incomplete: bool = False
    source_ready: bool = False
    failed_stage: str | None = None
    paid: PaidRequests | None = None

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

        return {
            "id": self.id,
            "source_id": self.source_id,
            "source_preview_url": source_url(self.id, self.source_id) if self.source_ready else None,
            "link": self.source.link,
            "status": self.status,
            "count": self.count,
            "delivered": len(self.clips),
            "stages": [{"id": stage, "status": stage_status(stage)} for stage in STAGES],
            "clips": self.clips.copy(),
            "message": self.message,
            "reason_code": self.reason_code,
            "spent_usd": self.spent_usd,
            "usage_incomplete": self.usage_incomplete,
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
        agent_max_budget_usd: float | None = None,
    ):
        self.runs_dir = runs_dir.resolve()
        self._agent_max_budget_usd = agent_max_budget_usd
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
            return self._visible_run(self._history.latest())

    def overview(self) -> dict:
        with self._lock:
            return {
                "run": self._visible_run(self._history.latest()),
                "fixture_link": self.fixture_link,
                "recent_runs": self._history.recent(),
            }

    def get_run(self, run_id: str) -> dict | None:
        with self._lock:
            return self._visible_run(self._history.get(run_id))

    def _visible_run(self, run: dict | None) -> dict | None:
        if run is None:
            return None
        can_resume = False
        if run["status"] == "incomplete" and run.get("reason_code") == TEMPORARY_FAILURE:
            try:
                checkpoint = load_checkpoint(self.runs_dir / run["id"], run)
                run["spent_usd"] = checkpoint.spent_usd
                checkpoint.ensure_budget()
            except UnsafeResume as exc:
                run.update(message=str(exc), reason_code="resume_unavailable")
            except BudgetExceeded as exc:
                run.update(message=_budget_message(exc, run["spent_usd"]), reason_code=exc.reason_code)
            else:
                can_resume = True
        return {**run, "can_resume": can_resume}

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
            run = _Run(uuid4().hex, source, count, budget_approved({}))
            return self._submit(run)

    def resume(self, run_id: str) -> dict:
        with self._lock:
            saved = self._history.get(run_id)
            if saved is None:
                raise MissingRun("找不到此任务。")
            self._ensure_idle()
            if saved["status"] != "incomplete" or saved.get("reason_code") != TEMPORARY_FAILURE:
                raise BusyRun("此任务不能补齐。")
            try:
                checkpoint = load_checkpoint(self.runs_dir / run_id, saved)
                checkpoint.ensure_budget()
            except BudgetExceeded as exc:
                raise BusyRun(_budget_message(exc, checkpoint.spent_usd)) from exc
            except UnsafeResume as exc:
                raise BusyRun(str(exc)) from exc
            source = checkpoint.manifest["source"]
            run = _Run(
                run_id, SourceRef(source["link"], source["bvid"], source["page"]), saved["count"],
                checkpoint.manifest["preparation"]["budget"]["over_80_approved"],
                source_id=saved["source_id"], source_ready=True,
                started=["source", *checkpoint.prepared_stages], clips=saved["clips"], spent_usd=checkpoint.spent_usd,
                usage_incomplete=saved.get("usage_incomplete", False),
            )
            return self._submit(run, resume=True)

    def _submit(self, run: _Run, *, resume: bool = False) -> dict:
        # The caller holds the same lock used by Stop and paid-request admission.
        try:
            self._history.record(run.snapshot(), activate=resume)
        except OSError as exc:
            LOGGER.exception("无法保存剪辑台任务记录")
            raise RunStorageError("无法保存任务记录；一键剪未启动。") from exc
        self._current = run
        self._worker.submit(self._process, run, resume=resume)
        return {**run.snapshot(), "can_resume": False}

    def stop(self, run_id: str) -> dict:
        with self._lock:
            run = self._current
            if run is None or run.id != run_id or run.status not in ACTIVE:
                if self._history.get(run_id) is None:
                    raise MissingRun("找不到此任务。")
                raise BusyRun("此任务已不在处理，未停止其他任务。")
            if run.reason_code != "manual_stop":
                run.reason_code = "manual_stop"
                run.message = "正在停止；已发出的请求仍可能计费，只计入返回的用量。"
                if run.paid is not None:
                    run.paid.cancel_selector()
                try:
                    self._history.record(run.snapshot())
                except OSError as exc:
                    LOGGER.exception("无法保存剪辑台停止状态")
                    raise RunStorageError("已收到停止请求，但无法保存停止状态。") from exc
            return {**run.snapshot(), "can_resume": False}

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

    def _process(self, run: _Run, *, resume: bool) -> None:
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

        def publish_spend(spent_usd: float, usage_incomplete: bool = False) -> None:
            # PaidRequests calls this under the same lock as stop and snapshots.
            if run.spent_usd != spent_usd or (usage_incomplete and not run.usage_incomplete):
                run.spent_usd = spent_usd
                run.usage_incomplete |= usage_incomplete
                self._history.record(run.snapshot())

        paid = PaidRequests(self._lock, admit_work=run.admit_work, on_spend=publish_spend)
        with self._lock:
            run.paid = paid
        run_dir = self.runs_dir / run.id
        journal = run_dir / "run.json"
        previous_deliveries = ()
        job_dir = None
        try:
            if resume:
                # The shared worker may have finished a hand edit since POST.
                # Check the ledger and files again before any work is admitted.
                with self._lock:
                    run.admit_work()
                    checkpoint = load_checkpoint(run_dir, run.snapshot())
                    publish_spend(checkpoint.spent_usd)
                    checkpoint.ensure_budget()
                manifest, job_dir = checkpoint.manifest, checkpoint.job_dir
                previous_deliveries = checkpoint.delivered
            else:
                manifest, job_dir = self._download_and_probe(run, run_dir, enter_stage, admit_work)
            self._prepare(journal, manifest, job_dir, enter_stage, paid)

            def selection_dir(selection_id: str) -> Path:
                return job_dir / SELECTIONS_DIR / selection_id

            def record_selection(selected: dict) -> str:
                selection_id = uuid4().hex
                record = selection_dir(selection_id) / "selection.json"
                with self._lock:
                    run.admit_work()
                    record.parent.mkdir(parents=True)  # Never overwrite a prior selection or clip.
                    write_json(record, selected)
                    entry = {"id": selection_id, "source_id": run.source_id,
                             "record": record.relative_to(run_dir).as_posix(), "fingerprint": fingerprint(selected)}
                    manifest["selections"].append(entry)
                    manifest.setdefault("selection", entry)  # First record for single-clip readers.
                    write_json(journal, manifest)
                return selection_id

            def record_delivery(selection_id: str, result: dict) -> None:
                selected = result["selection"]
                path = _managed_file(Path(result["output_path"]), job_dir)
                clip_id = uuid4().hex
                clip = {
                    "id": clip_id, "source_id": run.source_id, "selection_id": selection_id,
                    "title": selected["title"], "duration_seconds": result["duration_seconds"],
                    "source_range": {key: selected[key] for key in ("start", "end")},
                    **clip_urls(run.id, clip_id),
                }
                with self._lock:
                    run.admit_work()
                    # The pipeline's latest selection and check files are mutable;
                    # the records referenced by delivered clips must not be.
                    check_path = selection_dir(selection_id) / "check.json"
                    checked = read_json(_managed_file(job_dir / result["check"]["report"], job_dir))
                    write_json(check_path, checked)
                    entry = {
                        "id": clip_id, "selection_id": selection_id,
                        "media": path.relative_to(run_dir).as_posix(), "media_stamp": file_stamp(path, job_dir),
                        "check": check_path.relative_to(run_dir).as_posix(), "check_fingerprint": fingerprint(checked),
                    }
                    manifest["clips"].append(entry)
                    manifest.setdefault("clip", entry)
                    write_json(journal, manifest)
                    clips = [*run.clips, clip]
                    status = "completed" if len(clips) == run.count else "running"
                    published = replace(run, clips=clips, status=status)
                    self._history.record(published.snapshot(), delivery=(clip_id, path))
                    run.clips = clips
                    run.status = status

            produce_batch(
                job_dir, run.count, select=self._select, llm=self._llm,
                price_per_1m_input_usd=self._llm_price_in,
                price_per_1m_output_usd=self._llm_price_out,
                on_stage=enter_stage, on_selection=record_selection, on_delivery=record_delivery,
                paid=paid, previous_deliveries=previous_deliveries,
            )
        except BatchIncomplete as exc:
            self._fail(run, str(exc), reason_code=exc.reason_code, stage_failed=exc.stage_failed)
        except BudgetExceeded as exc:
            self._fail(run, _budget_message(exc, run.spent_usd), reason_code=exc.reason_code)
        except WorkStopped:
            self._fail(run, _MANUAL_STOP)
        except RecordingError as exc:
            self._fail(run, str(exc))
        except UnsafeResume as exc:
            self._fail(run, str(exc), reason_code="resume_unavailable", stage_failed=False)
        except Exception as exc:
            LOGGER.exception("剪辑台任务 %s 在 %s 阶段失败", run.id, run.started[-1] if run.started else "queued")
            if isinstance(exc, ProviderError) and exc.temporary and job_dir is not None:
                # A concurrent request can exhaust the budget while a different
                # provider request is failing temporarily. The closed gate wins.
                try:
                    state = load_state(job_dir)
                    with paid.admission(state, "补齐"):
                        workbench_agent_allowance(state)
                except BudgetExceeded as budget_error:
                    self._fail(run, _budget_message(budget_error, run.spent_usd), reason_code=budget_error.reason_code)
                except WorkStopped:
                    self._fail(run, _MANUAL_STOP)
                except (ClipkitError, KeyError, OSError, TypeError, ValueError):
                    self._fail(run, "任务的付费记录已不可用，不能安全补齐。", reason_code="resume_unavailable")
                else:
                    self._fail(run, "上游服务暂时不可用或请求超时，尚未交齐。可手动补齐剩余成片。",
                               reason_code=TEMPORARY_FAILURE)
            else:
                self._fail(run, "此阶段处理失败，未交齐指定成片数。可在启动剪辑台的终端查看详细信息。")

    def _download_and_probe(
        self, run: _Run, run_dir: Path, enter_stage: Callable[[str], None], admit_work: Callable[[], None],
    ) -> tuple[dict, Path]:
        enter_stage("source")
        source_path = run_dir / "source.mp4"
        if isinstance(self._source, GuardedRecordingSource):
            self._source.acquire_with_admission(run.source, source_path, admit_work)
        else:
            self._source.acquire(run.source, source_path)
        _managed_file(source_path, run_dir)
        journal = run_dir / "run.json"
        manifest = {
            "schema_version": 1, "run_id": run.id, "count": run.count, "selections": [], "clips": [],
            "source": {
                "id": run.source_id, "platform": "bilibili", "link": run.source.link,
                "bvid": run.source.bvid, "page": run.source.page, "media": source_path.name,
            },
        }
        write_json(journal, manifest)
        with self._lock:
            run.source_ready = True
            run.admit_work()

        enter_stage("probe")
        probed = run_job(source_path, run_dir / "jobs")
        job_dir = Path(probed["job_dir"])
        relative_job = job_dir.relative_to(run_dir).as_posix()
        state = load_state(job_dir)
        budget = state["budget"]
        budget.update(over_80_approved=run.over_80_approved, agent_limit_usd=self._agent_max_budget_usd)
        save_state(job_dir, state)
        manifest["preparation"] = {
            "job_id": probed["job_id"], "directory": relative_job,
            "source_fingerprint": load_job(job_dir)["input_fingerprint"],
            "transcript": f"{relative_job}/{TRANSCRIPT_PATH}", "candidates": f"{relative_job}/{CANDIDATES_PATH}",
            "budget": {key: budget[key] for key in BUDGET_POLICY},
            "artifact_stamps": artifact_stamps(job_dir, "probe"),
        }
        write_json(journal, manifest)
        self.trim.attach_source(run_dir, run.source_id, run.source.link, probed)
        return manifest, job_dir

    def _prepare(self, journal: Path, manifest: dict, job_dir: Path,
                 enter_stage: Callable[[str], None], paid: PaidRequests) -> None:
        stamps = manifest["preparation"]["artifact_stamps"]

        def needed(stage: str) -> bool:
            if PREP_ARTIFACTS[stage] in stamps:
                return False  # A resumed run has already validated this stage's artifacts.
            enter_stage(stage)
            return True

        def checkpoint(stage: str) -> None:
            stamps.update(artifact_stamps(job_dir, stage))
            write_json(journal, manifest)

        if needed("audio"):
            prepare_audio(job_dir)
            checkpoint("audio")
        if needed("transcribe"):
            transcribe_job(job_dir, self._asr, language=self._language, price_per_hour_usd=self._asr_price,
                           workers=self._asr_workers, paid=paid)
            checkpoint("transcribe")
        if needed("coarse"):
            coarse_job(job_dir, self._llm, top=None, price_per_1m_input_usd=self._llm_price_in,
                       price_per_1m_output_usd=self._llm_price_out, paid=paid)
            checkpoint("coarse")

    def _fail(
        self, run: _Run, message: str, *, reason_code: str = "processing_error", stage_failed: bool = True,
    ) -> None:
        with self._lock:
            if stage_failed and run.status == "running" and run.started:
                run.failed_stage = run.started[-1]
            run.status = "incomplete"
            if run.reason_code == "manual_stop":
                run.message = _MANUAL_STOP
            else:
                run.reason_code = reason_code
                run.message = message
            self._history.record(run.snapshot())


def _budget_message(error: BudgetExceeded, spent_usd: float) -> str:
    reason = {
        "budget_limit": "已达到预算上限",
        "budget_approval": "已达到预算的 80%，未获继续授权",
        "budget_estimate": "预计继续转写会触发预算保护",
        "agent_budget": "剩余预算不足以再启动选片",
    }.get(error.reason_code, "已触发预算保护")
    return f"{reason}，已停止提交新付费请求（已计花费 ${spent_usd:.2f}）。"
