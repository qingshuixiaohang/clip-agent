import hashlib
import json
import os
from datetime import datetime, timezone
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
