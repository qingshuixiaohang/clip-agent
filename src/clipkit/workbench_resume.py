"""Validate the local records needed to continue the same one-click task."""

import math
import re
from dataclasses import dataclass
from pathlib import Path

from .asr import TRANSCRIPT_PATH
from .audio import AUDIO_DIR, AUDIO_PATH, MANIFEST_PATH as AUDIO_MANIFEST_PATH
from .coarse import CANDIDATES_PATH
from .errors import BudgetExceeded, ClipkitError
from .jobio import budget_gate, fingerprint, read_json, recompute_budget
from .media import managed_media_file
from .workbench_batch import SELECTIONS_DIR, validate_selection
from .workbench_history import source_url

TEMPORARY_FAILURE = "temporary_provider_failure"
BUDGET_POLICY = ("limit_usd", "over_80_approved", "agent_limit_usd")
PREP_ARTIFACTS = {
    "probe": "artifacts/probe.json", "audio": AUDIO_MANIFEST_PATH,
    "transcribe": TRANSCRIPT_PATH, "coarse": CANDIDATES_PATH,
}
_ID = re.compile(r"[0-9a-f]{32}")
_JOB_ID = re.compile(r"source-[0-9a-f]{8}(?:-[0-9]+)?")


class UnsafeResume(ClipkitError):
    """The managed checkpoint cannot be safely reused."""


@dataclass(frozen=True)
class ResumeCheckpoint:
    manifest: dict
    job_dir: Path
    state: dict
    prepared_stages: tuple[str, ...]
    delivered: tuple[dict, ...]

    @property
    def spent_usd(self) -> float:
        return self.state["budget"]["spent_usd"]

    def ensure_budget(self) -> None:
        budget_gate(self.state, self.spent_usd, "补齐")
        agent_limit = self.state["budget"]["agent_limit_usd"]
        agent_spent = self.state["steps"].get("agent", {}).get("cost_usd", 0.0)
        if agent_limit is not None and agent_limit - agent_spent < 0.0101:
            raise BudgetExceeded("剩余预算不足以再启动选片", reason_code="agent_budget")


def file_stamp(path: Path, owner: Path) -> list[int]:
    stat = managed_media_file(path, owner).stat()
    _require(stat.st_size > 0)
    return [stat.st_size, stat.st_mtime_ns]


def artifact_stamps(job_dir: Path, stage: str) -> dict[str, list[int]]:
    artifact = PREP_ARTIFACTS[stage]
    paths = [artifact]
    if stage == "audio":
        chunks = read_json(managed_media_file(job_dir / artifact, job_dir))["chunks"]
        paths.append(AUDIO_PATH)
        for chunk in chunks:
            path = chunk["path"]
            _require(re.fullmatch(rf"{AUDIO_DIR}/chunk_[0-9]+\.wav", path))
            paths.append(path)
    return {path: file_stamp(job_dir / path, job_dir) for path in paths}


def load_checkpoint(run_dir: Path, run: dict) -> ResumeCheckpoint:
    """No supplier calls, reconstruction of state, or writes during validation."""
    try:
        return _load_checkpoint(run_dir, run)
    except (ClipkitError, AttributeError, KeyError, OSError, OverflowError, RuntimeError, TypeError, ValueError) as exc:
        raise UnsafeResume("原录播、备料或交付记录已不可用，不能安全补齐。") from exc


def _load_checkpoint(run_dir: Path, run: dict) -> ResumeCheckpoint:
    def record(path: Path) -> dict:
        return read_json(managed_media_file(path, run_dir))

    history = record(run_dir / "history.json")
    manifest = record(run_dir / "run.json")
    source = manifest["source"]
    count = run["count"]
    _require(history["run"] == run and manifest["schema_version"] == 1
             and manifest["run_id"] == run["id"] == run_dir.name
             and type(count) is int and 1 <= count <= 10 and manifest["count"] == count
             and source["platform"] == "bilibili" and source["media"] == "source.mp4"
             and source["id"] == run["source_id"] and _ID.fullmatch(source["id"])
             and source["link"] == run["link"] and isinstance(source["bvid"], str)
             and type(source["page"]) is int and source["page"] > 0
             and run["source_preview_url"] == source_url(run["id"], source["id"]))
    media = run_dir / "source.mp4"
    size, mtime = file_stamp(media, run_dir)
    source_info = {"path": str(media), "size_bytes": size, "mtime_ns": mtime}
    source_fingerprint = fingerprint(source_info)

    prep = manifest["preparation"]
    job_id = prep["job_id"]
    _require(_JOB_ID.fullmatch(job_id) and prep["directory"] == f"jobs/{job_id}"
             and prep["source_fingerprint"] == source_fingerprint)
    job_dir = run_dir / "jobs" / job_id
    job = record(job_dir / "job.json")
    state = record(job_dir / "state.json")
    _require(job["job_id"] == state["job_id"] == job_id and job["input"] == source_info
             and job["input_fingerprint"] == source_fingerprint)

    budget = state["budget"]
    expected = prep["budget"]
    agent_limit = budget["agent_limit_usd"]
    _require(_amount(budget["limit_usd"]) and budget["limit_usd"] > 0
             and type(budget["over_80_approved"]) is bool
             and (agent_limit is None or (_amount(agent_limit) and agent_limit > 0.01))
             and all(budget[key] == expected[key] for key in BUDGET_POLICY))
    spent = budget["spent_usd"]
    steps = state["steps"]
    _require(_amount(spent) and spent >= run["spent_usd"]
             and all(_amount(step.get("cost_usd", 0.0)) for step in steps.values()))
    recompute_budget(state)
    _require(spent == budget["spent_usd"])

    stamps = prep["artifact_stamps"]
    prepared = []
    for index, (stage, artifact) in enumerate(PREP_ARTIFACTS.items()):
        step = steps.get(stage, {})
        _require((step.get("status") == "done") == (artifact in stamps))
        if artifact in stamps:
            # WAV chunks are inputs only if the full transcript is still pending.
            current = (
                artifact_stamps(job_dir, stage) if stage == "audio" and TRANSCRIPT_PATH not in stamps
                else {artifact: file_stamp(job_dir / artifact, job_dir)}
            )
            _require(step["artifact"] == artifact and len(prepared) == index
                     and all(stamps[path] == stamp for path, stamp in current.items()))
            prepared.append(stage)
    duration = steps["probe"]["summary"]["duration_seconds"]
    _require(prepared[:2] == ["probe", "audio"] and _amount(duration) and duration > 0
             and steps["probe"]["input_fingerprint"] == source_fingerprint)

    clips = run["clips"]
    candidates = {}
    if clips:
        _require("coarse" in prepared)
        candidates = {row["id"]: row for row in record(job_dir / CANDIDATES_PATH)["candidates"]}
    delivered = manifest["clips"]
    selections = {item["id"]: item for item in manifest["selections"]}
    _require(len(clips) == len(delivered) == run["delivered"] < count
             and len(history["media"]) == len(clips)
             and len(selections) == len(manifest["selections"]))
    moments = []
    for clip, entry in zip(clips, delivered):
        clip_id, selection_id = clip["id"], clip["selection_id"]
        selection = selections[selection_id]
        _require(_ID.fullmatch(clip_id) and _ID.fullmatch(selection_id)
                 and clip_id == entry["id"] and selection_id == entry["selection_id"]
                 and clip["source_id"] == selection["source_id"] == source["id"])
        folder = job_dir / SELECTIONS_DIR / selection_id
        selection_path, check_path, output = (folder / name for name in ("selection.json", "check.json", "clip.mp4"))
        _require(selection["record"] == selection_path.relative_to(run_dir).as_posix()
                 and entry["check"] == check_path.relative_to(run_dir).as_posix()
                 and entry["media"] == history["media"][clip_id] == output.relative_to(run_dir).as_posix()
                 and entry["media_stamp"] == file_stamp(output, run_dir))
        checked = record(check_path)
        selected = validate_selection(record(selection_path), source_fingerprint, candidates, duration)
        _require(entry["check_fingerprint"] == fingerprint(checked) and checked["ok"] is True
                 and selection["fingerprint"] == fingerprint(selected) and not selected.get("none")
                 and clip["title"] == selected["title"]
                 and clip["source_range"] == {key: selected[key] for key in ("start", "end")})
        moments.append(selected)
    return ResumeCheckpoint(manifest, job_dir, state, tuple(prepared), tuple(moments))


def _amount(value: object) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _require(condition) -> None:
    if not condition:
        raise UnsafeResume("任务记录不一致")
