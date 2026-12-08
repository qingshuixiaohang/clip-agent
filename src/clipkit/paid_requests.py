"""Workbench admission and receipts; CLI stages can still run without a live run."""

import math
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path

from .errors import BudgetExceeded, ClipkitError
from .jobio import budget_gate, recompute_budget, save_state


class PaidRequests:
    def __init__(
        self,
        lock: AbstractContextManager,
        *,
        admit_work: Callable[[], None],
        on_spend: Callable[[float, bool], None],
    ):
        self._lock = lock
        self._admit_work = admit_work
        self._on_spend = on_spend
        self._blocked: tuple[str, str] | None = None
        self._cancel_selector: Callable[[], None] | None = None

    def track_selector(self, cancel: Callable[[], None]) -> None:
        # Called inside admission(), before Stop can acquire the same lock.
        self._cancel_selector = cancel

    def clear_selector(self) -> None:
        with self._lock:
            self._cancel_selector = None

    def cancel_selector(self) -> None:
        # Stop holds the admission lock. The callback only signals, never waits.
        if self._cancel_selector is not None:
            self._cancel_selector()

    def admit(self, state: dict, note: str, *, estimated_usd: float = 0.0) -> None:
        with self.admission(state, note, estimated_usd=estimated_usd):
            pass

    @contextmanager
    def admission(self, state: dict, note: str, *, estimated_usd: float = 0.0) -> Iterator[None]:
        # Serialize admission with Stop and settlement. A caller can keep this
        # lock through a process launch, but must release it before waiting.
        with self._lock:
            self._admit_work()
            if self._blocked is not None:
                message, code = self._blocked
                raise BudgetExceeded(message, reason_code=code)
            spent = float(state["budget"]["spent_usd"])
            try:
                budget_gate(state, spent, note)
                if estimated_usd:
                    try:
                        budget_gate(state, round(spent + estimated_usd, 6), note)
                    except BudgetExceeded as exc:
                        raise BudgetExceeded("预计转写费用会触发预算保护", reason_code="budget_estimate") from exc
            except BudgetExceeded as exc:
                self._blocked = str(exc), exc.reason_code
                raise
            yield

    def observe_spend(self, state: dict) -> None:
        # Selection runs out of process and records its usage in the prepared job.
        with self._lock:
            incomplete = state["steps"].get("agent", {}).get("usage_incomplete", False)
            self._on_spend(state["budget"]["spent_usd"], incomplete)

    def bill(self, job_dir: Path, state: dict, step_id: str, cost: float) -> None:
        # Success, failure, and a concurrent stop do not undo an admitted charge.
        if not math.isfinite(cost) or cost < 0:
            raise ClipkitError("付费服务返回了无效的用量")
        if not cost:
            return
        with self._lock:
            step = state["steps"][step_id]
            step["cost_usd"] = round(float(step.get("cost_usd") or 0) + cost, 6)
            recompute_budget(state)
            try:
                save_state(job_dir, state)
            finally:
                self._on_spend(state["budget"]["spent_usd"], False)
