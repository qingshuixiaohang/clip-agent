"""Run checkpoints and their delivered media; called under the Workbench lock."""

import logging
import re
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from itertools import islice
from pathlib import Path

from .jobio import read_json, write_json

ACTIVE = {"queued", "running"}
_RECENT_LIMIT = 20
_SCHEMA_VERSION = 1
_SUMMARY_KEYS = ("id", "link", "status", "count", "delivered")
_ID = re.compile(r"[0-9a-f]{32}")
_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Entry:
    created_at: str
    activated_at: str
    run: dict
    media: dict[str, Path]  # Registered paths relative to this run only.


def clip_urls(run_id: str, clip_id: str) -> dict[str, str]:
    url = f"/media/{run_id}/{clip_id}.mp4"
    return {"preview_url": url, "download_url": f"{url}/download"}


def source_url(run_id: str, source_id: str) -> str:
    return f"/media/{run_id}/source/{source_id}.mp4"


class RunHistory:
    def __init__(self, runs_dir: Path):
        self._runs_dir = runs_dir
        entries = []
        for journal in runs_dir.glob("*/history.json"):
            if not _ID.fullmatch(journal.parent.name):
                continue
            try:
                entries.append(_load(journal))
            except (KeyError, OSError, RuntimeError, TypeError, ValueError):
                _LOGGER.warning("忽略无效的剪辑台历史记录 %s", journal.parent.name, exc_info=True)
        self._entries = {
            entry.run["id"]: entry
            for entry in sorted(entries, key=lambda entry: (entry.activated_at, entry.run["id"]))
        }

    def record(self, run: dict, *, delivery: tuple[str, Path] | None = None, activate: bool = False) -> None:
        run_id = run["id"]
        directory = self._runs_dir / run_id
        previous = self._entries.get(run_id)
        if previous is None:
            # Exclusive creation: an existing run directory is never reused.
            directory.mkdir(parents=True)
        timestamp = datetime.now(timezone.utc).isoformat()
        created_at = previous.created_at if previous else timestamp
        activated_at = timestamp if activate or previous is None else previous.activated_at
        media = previous.media.copy() if previous else {}
        if delivery:
            clip_id, path = delivery
            media[clip_id] = path.relative_to(directory)
        try:
            write_json(directory / "history.json", {
                "schema_version": _SCHEMA_VERSION,
                "created_at": created_at,
                "activated_at": activated_at,
                "run": run,
                "media": {clip_id: path.as_posix() for clip_id, path in media.items()},
            })
        except OSError:
            if run["status"] != "incomplete":
                raise
            # When storage fails mid-run, still show the failure to the live page.
            _LOGGER.exception("未能保存未完成任务 %s 的记录", run_id)
        if activate:
            self._entries.pop(run_id, None)
        self._entries[run_id] = _Entry(created_at, activated_at, run, media)

    def get(self, run_id: str) -> dict | None:
        entry = self._entries.get(run_id)
        return deepcopy(entry.run) if entry else None

    def find_source(self, source_id: str) -> dict | None:
        return next((
            deepcopy(entry.run) for entry in self._entries.values()
            if entry.run["source_id"] == source_id
        ), None)

    def latest(self) -> dict | None:
        run_id = next(reversed(self._entries), None)
        return self.get(run_id) if run_id else None

    def recent(self) -> list[dict]:
        return [
            {"created_at": entry.created_at, **{key: entry.run[key] for key in _SUMMARY_KEYS}}
            for entry in islice(reversed(self._entries.values()), _RECENT_LIMIT)
        ]

    def media_path(self, run_id: str, clip_id: str) -> Path | None:
        entry = self._entries.get(run_id)
        relative = entry.media.get(clip_id) if entry else None
        return self._runs_dir / run_id / relative if relative is not None else None


def _load(journal: Path) -> _Entry:
    run_id = journal.parent.name
    if journal.resolve(strict=True) != journal or not journal.is_file():
        raise ValueError("历史记录不在任务管理的目录中")
    data = read_json(journal)
    run = data["run"]
    if data["schema_version"] != _SCHEMA_VERSION or run["id"] != run_id:
        raise ValueError("不支持的任务记录")
    if any(key not in run for key in (*_SUMMARY_KEYS, "source_id", "stages", "message")):
        raise ValueError("任务记录不完整")
    created_at = data["created_at"]
    activated_at = data.get("activated_at", created_at)
    datetime.fromisoformat(created_at)
    datetime.fromisoformat(activated_at)
    if run.get("source_preview_url") is not None:
        source_id = run["source_id"]
        if not _ID.fullmatch(source_id) or run["source_preview_url"] != source_url(run_id, source_id):
            raise ValueError("无效的录播登记")
    media = {}
    for clip in run["clips"]:
        clip_id = clip["id"]
        path = Path(data["media"][clip_id])
        if (not _ID.fullmatch(clip_id) or path.anchor or ".." in path.parts
                or path.suffix != ".mp4" or path == Path("source.mp4")):
            raise ValueError("无效的成片登记")
        media[clip_id] = path
        clip.update(clip_urls(run_id, clip_id))
    if run["status"] in ACTIVE:
        run["status"] = "incomplete"
        interrupted = "上次任务已中断，本次启动未自动继续处理。"
        if run.get("reason_code") == "manual_stop":
            run["message"] = "已请求手动停止；进程退出前可能未收到全部用量。" + interrupted
        else:
            run["reason_code"] = "app_interrupted"
            run["message"] = interrupted
        for stage in run["stages"]:
            if stage["status"] == "running":
                stage["status"] = "interrupted"
    return _Entry(created_at, activated_at, run, media)
