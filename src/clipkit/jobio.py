import hashlib
import json
import os
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN
from pathlib import Path

from .errors import BudgetExceeded, ClipkitError


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, data: dict) -> None:
    """原子写入，避免进程中途被杀时留下半个 JSON。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def fingerprint(data: dict) -> str:
    payload = json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def load_job(job_dir: Path) -> dict:
    path = job_dir / "job.json"
    if not path.is_file():
        raise ClipkitError(f"找不到任务信息：{path}")
    return read_json(path)


def load_state(job_dir: Path) -> dict:
    path = job_dir / "state.json"
    if not path.is_file():
        raise ClipkitError(f"找不到任务进度：{path}")
    return read_json(path)


def save_state(job_dir: Path, state: dict) -> None:
    state["updated_at"] = now()
    write_json(job_dir / "state.json", state)


def recompute_budget(state: dict) -> None:
    spent = sum(
        float(step.get("cost_usd") or 0.0)
        for step in state.get("steps", {}).values()
    )
    state.setdefault("budget", {})["spent_usd"] = round(spent, 6)


def budget_remaining(state: dict) -> float | None:
    budget = state.get("budget") or {}
    limit = budget.get("limit_usd")
    if limit is None:
        return None
    return float(limit) - float(budget.get("spent_usd") or 0.0)


def budget_approved(budget: dict) -> bool:
    # Workbench records the effective authorization at task creation. A later
    # process's environment must not grant (or revoke) that task's authorization.
    return bool(budget.get("over_80_approved", os.environ.get("CLIPKIT_ALLOW_OVER_80") == "1"))


def budget_gate(state: dict, spent_usd: float, note: str = "下一步") -> None:
    budget = state.get("budget") or {}
    limit = float(budget.get("limit_usd") or 0.0)
    if limit <= 0:
        return
    approved = budget_approved(budget)
    if spent_usd >= limit:
        raise BudgetExceeded(
            f"预算 ${limit:.2f} 已用完（已花 ${spent_usd:.2f}），停止{note}"
        )
    if spent_usd >= round(limit * 0.8, 6) and not approved:
        raise BudgetExceeded(
            f"花费 ${spent_usd:.2f} 已达到预算的 80%（上限 ${limit:.2f}），"
            f"已暂停{note}。确认后运行 "
            "`clipkit budget <任务> --approve-over-80`，"
            "或设置环境变量 CLIPKIT_ALLOW_OVER_80=1",
            reason_code="budget_approval",
        )


def ensure_budget(state: dict, note: str = "下一步") -> None:
    budget = state.get("budget") or {}
    spent = float(budget.get("spent_usd") or 0.0)
    budget_gate(state, spent, note)


def agent_launch_budget(state: dict, maximum: float | None) -> float | None:
    """The existing launch cap, including the legacy CLI's minimum job remainder."""
    ensure_budget(state, "启动选片 Agent")
    remaining = budget_remaining(state)
    if remaining is not None and remaining <= 0.05:
        raise BudgetExceeded("任务预算已用完，无法再启动选片 Agent", reason_code="agent_budget")
    if maximum is None:
        return None if remaining is None else round(max(0.05, remaining * 0.8), 4)
    if maximum <= 0:
        raise ClipkitError("Agent 预算必须大于 0")
    return maximum if remaining is None else round(min(maximum, remaining), 4)


def workbench_agent_allowance(state: dict, *, default_limit: float | None = None) -> float | None:
    """Use the same recorded policy to authorize a launch or offer 补齐."""
    budget = state["budget"]
    maximum = budget.get("agent_limit_usd", default_limit)
    launch_cap = agent_launch_budget(state, maximum)
    caps = [Decimal(str(launch_cap))] if launch_cap is not None else []
    if budget.get("limit_usd") and not budget_approved(budget):
        caps.append(Decimal(str(round(budget["limit_usd"] * 0.8, 6))) - Decimal(str(budget["spent_usd"])))
    if maximum is not None:
        # This cap is cumulative over all Workbench selections and corrections.
        agent_spent = state["steps"].get("agent", {}).get("cost_usd", 0.0)
        caps.append(Decimal(str(maximum)) - Decimal(str(agent_spent)))
    if not caps:
        return None
    allowance = min(caps).quantize(Decimal("0.0001"), rounding=ROUND_DOWN)
    if allowance <= Decimal("0.01"):
        raise BudgetExceeded("剩余预算不足以再启动选片", reason_code="agent_budget")
    return float(allowance)
