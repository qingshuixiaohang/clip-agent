import hashlib
import json
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from .errors import ClipkitError
from .jobio import (
    budget_gate,
    ensure_budget,
    fingerprint,
    load_job,
    load_state,
    now,
    read_json,
    recompute_budget,
    save_state,
    write_json,
)
from .llm import JsonChatProvider, LlmError, billed_chat, cost_from_usage
from .paid_requests import PaidRequests

TRANSCRIPT_PATH = "artifacts/transcript.json"
CANDIDATES_PATH = "artifacts/candidates.json"
COARSE_DIR = "artifacts/coarse"
PROMPT_VERSION = "coarse-v2"

SCHEMA_VERSION = 1
DEFAULT_COARSE_WORKERS = 4

COARSE_SYSTEM = """你是日语 VTuber 直播的粗筛器。只根据给出的字幕文字给每个时间窗口打分（0-100），判断这一段是否可能包含值得剪成独立片段的时刻：
- 剧情关键揭示或重要转折
- 主播有价值的反应、解读或判断
- 吐槽、笑点、意外
- 情绪高潮

不要因为音量变大、喊叫或单个关键词就给高分；要看上下文是否自洽、前因后果是否完整。每个窗口只给一个整数分数和一句不超过 20 个汉字的理由，说明为什么值得或不值得细看；不要解释、不要展开。
只返回 JSON，格式：{"scores":[{"id":"w0001","score":0,"reason":"..."}]}。"""


def build_windows(
    transcript: dict, window_seconds: float, overlap_seconds: float
) -> list[dict]:
    if window_seconds <= 0:
        raise ClipkitError("窗口长度必须大于 0")
    if overlap_seconds < 0 or overlap_seconds >= window_seconds:
        raise ClipkitError("重叠时长必须大于等于 0 且小于窗口长度")

    duration = float(transcript.get("duration_seconds") or 0.0)
    segments = transcript.get("segments", [])
    step = window_seconds - overlap_seconds

    windows = []
    start = 0.0
    index = 0
    while start < duration - 1e-6:
        end = min(start + window_seconds, duration)
        window_segments = [
            segment
            for segment in segments
            if float(segment["end"]) > start and float(segment["start"]) < end
        ]
        if window_segments:
            text = "\n".join(
                f"[{float(segment['start']):.1f}-{float(segment['end']):.1f}] "
                f"{segment.get('text', '')}"
                for segment in window_segments
            )
            windows.append(
                {
                    "id": f"w{index:04d}",
                    "start": round(start, 3),
                    "end": round(end, 3),
                    "text": text[:6000],
                }
            )
            index += 1
        if end >= duration - 1e-6:
            break
        start = min(start + step, duration)

    return windows


def coarse_job(
    job_dir: Path,
    provider: JsonChatProvider,
    *,
    window_seconds: float = 180.0,
    overlap_seconds: float = 60.0,
    top: int | None = 15,
    batch_size: int = 10,
    price_per_1m_input_usd: float = 0.0,
    price_per_1m_output_usd: float = 0.0,
    workers: int = DEFAULT_COARSE_WORKERS,
    paid: PaidRequests | None = None,
) -> dict:
    if top is not None and top <= 0:
        raise ClipkitError("候选数量必须大于 0")
    if batch_size <= 0:
        raise ClipkitError("每批窗口数必须大于 0")
    if workers < 1 or workers > 16:
        raise ClipkitError("并行粗筛数必须在 1 到 16 之间")

    job = load_job(job_dir)
    state = load_state(job_dir)
    transcript_path = job_dir / TRANSCRIPT_PATH
    if not transcript_path.is_file():
        raise ClipkitError("还没有转写结果，请先运行 clipkit transcribe")

    transcript_bytes = transcript_path.read_bytes()
    transcript = json.loads(transcript_bytes)
    windows = build_windows(transcript, window_seconds, overlap_seconds)
    if not windows:
        raise ClipkitError("转写里没有可粗筛的字幕")

    cache_fingerprint = fingerprint(
        {
            "transcript": hashlib.sha256(transcript_bytes).hexdigest(),
            "provider": provider.name,
            "model": provider.model,
            "prompt_version": PROMPT_VERSION,
            "window_seconds": float(window_seconds),
            "overlap_seconds": float(overlap_seconds),
        }
    )
    step_fingerprint = fingerprint(
        {
            "cache": cache_fingerprint,
            "top": top,
            "batch_size": int(batch_size),
            "price_per_1m_input_usd": float(price_per_1m_input_usd),
            "price_per_1m_output_usd": float(price_per_1m_output_usd),
        }
    )

    candidates_path = job_dir / CANDIDATES_PATH
    step = state.get("steps", {}).get("coarse", {})
    if (
        step.get("status") == "done"
        and step.get("input_fingerprint") == step_fingerprint
        and candidates_path.is_file()
    ):
        return _result(
            job_dir, job, read_json(candidates_path), reused=True
        )

    if not paid:
        ensure_budget(state, "粗筛")
    step = {
        "status": "running",
        "input_fingerprint": step_fingerprint,
        "artifact": None,
        "started_at": now(),
        "finished_at": None,
        "duration_seconds": None,
        "cost_usd": step.get("cost_usd", 0.0) if paid else 0.0,
        "error": None,
    }
    state.setdefault("steps", {})["coarse"] = step
    save_state(job_dir, state)

    started = time.perf_counter()
    try:
        artifact = _run_coarse(
            job_dir,
            windows,
            window_seconds,
            overlap_seconds,
            provider,
            cache_fingerprint,
            top,
            batch_size,
            price_per_1m_input_usd,
            price_per_1m_output_usd,
            state,
            workers=workers,
            paid=paid,
        )
        step.update(
            status="done",
            artifact=CANDIDATES_PATH,
            finished_at=now(),
            duration_seconds=round(time.perf_counter() - started, 3),
            summary={
                "candidate_count": len(artifact["candidates"]),
                "window_count": artifact["window_count"],
                "cost_usd": artifact["cost_usd"],
            },
        )
        if not paid:
            step["cost_usd"] = artifact["cost_usd"]
    except Exception as exc:
        step.update(
            status="failed",
            finished_at=now(),
            duration_seconds=round(time.perf_counter() - started, 3),
            error=str(exc),
        )
        if not paid:
            step["cost_usd"] = _cached_cost(
                job_dir, cache_fingerprint, price_per_1m_input_usd, price_per_1m_output_usd,
            )
        recompute_budget(state)
        save_state(job_dir, state)
        if isinstance(exc, ClipkitError):
            raise
        raise ClipkitError(f"粗筛失败：{exc}") from exc

    recompute_budget(state)
    save_state(job_dir, state)
    return _result(job_dir, job, artifact, reused=False)


def _run_coarse(
    job_dir: Path,
    windows: list[dict],
    window_seconds: float,
    overlap_seconds: float,
    provider: JsonChatProvider,
    cache_fingerprint: str,
    top: int | None,
    batch_size: int,
    price_in: float,
    price_out: float,
    state: dict,
    *,
    workers: int = DEFAULT_COARSE_WORKERS,
    paid: PaidRequests | None = None,
) -> dict:
    coarse_dir = job_dir / COARSE_DIR
    coarse_dir.mkdir(parents=True, exist_ok=True)

    batches = []
    for batch_index, batch_start in enumerate(
        range(0, len(windows), batch_size)
    ):
        batch = windows[batch_start : batch_start + batch_size]
        window_ids = [window["id"] for window in batch]
        raw_path = coarse_dir / f"batch_{batch_index:03d}.json"
        meta_path = coarse_dir / f"batch_{batch_index:03d}.meta.json"
        batches.append(
            {
                "batch": batch,
                "window_ids": window_ids,
                "raw_path": raw_path,
                "meta_path": meta_path,
                "cached": _load_cached_batch(
                    raw_path, meta_path, cache_fingerprint, window_ids
                ),
            }
        )

    score_map: dict[str, dict] = {}
    usage_total = {"prompt_tokens": 0, "completion_tokens": 0}
    total_cost = 0.0
    new_cost = 0.0
    budget = state.get("budget") or {}
    spent_before = float(budget.get("spent_usd") or 0.0)
    request = (billed_chat(provider, paid, job_dir, state, "coarse", "继续粗筛", price_in, price_out)
               if paid else provider.complete_json)

    def record(raw: dict, meta: dict, batch: list[dict], cached: bool) -> None:
        nonlocal total_cost, new_cost
        usage = meta.get("usage") or {}
        usage_total["prompt_tokens"] += int(
            usage.get("prompt_tokens") or 0
        )
        usage_total["completion_tokens"] += int(
            usage.get("completion_tokens") or 0
        )
        batch_cost = cost_from_usage(usage, price_in, price_out)
        total_cost += batch_cost
        if not cached and not paid:
            new_cost += batch_cost
            budget_gate(state, spent_before + new_cost, "继续粗筛")
        score_map.update(_parse_scores(raw, batch))

    pending = []
    for item in batches:
        if item["cached"] is None:
            pending.append(item)
        else:
            raw, meta = item["cached"]
            record(raw, meta, item["batch"], True)

    if pending:
        if workers == 1 or len(pending) == 1:
            for item in pending:
                raw, meta = _coarse_batch(
                    item, provider, cache_fingerprint, request
                )
                record(raw, meta, item["batch"], False)
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {
                    pool.submit(
                        _coarse_batch,
                        item,
                        provider,
                        cache_fingerprint,
                        request,
                    ): item
                    for item in pending
                }
                try:
                    for future in as_completed(futures):
                        item = futures[future]
                        raw, meta = future.result()
                        record(raw, meta, item["batch"], False)
                except Exception:
                    for future in futures:
                        future.cancel()
                    raise

    windows_out = []
    for window in windows:
        score_info = score_map[window["id"]]
        windows_out.append(
            {
                "id": window["id"],
                "start": window["start"],
                "end": window["end"],
                "score": score_info["score"],
                "reason": score_info["reason"],
                "excerpt": window["text"][:300],
            }
        )

    ranked = sorted(
        windows_out,
        key=lambda window: (-window["score"], window["start"]),
    )[:top]
    candidates = []
    for rank, window in enumerate(ranked, start=1):
        candidates.append(
            {
                "id": f"c{rank:03d}",
                "window_id": window["id"],
                "start": window["start"],
                "end": window["end"],
                "score": window["score"],
                "reason": window["reason"],
                "excerpt": window["excerpt"],
            }
        )

    artifact = {
        "schema_version": SCHEMA_VERSION,
        "provider": provider.name,
        "model": provider.model,
        "prompt_version": PROMPT_VERSION,
        "window_seconds": float(window_seconds),
        "overlap_seconds": float(overlap_seconds),
        "top": top,
        "window_count": len(windows),
        "windows": windows_out,
        "candidates": candidates,
        "cost_usd": round(total_cost, 6),
        "usage": usage_total,
    }
    write_json(job_dir / CANDIDATES_PATH, artifact)
    return artifact


def _coarse_batch(
    item: dict,
    provider: JsonChatProvider,
    cache_fingerprint: str,
    request: Callable[[str, str], tuple[dict, dict]],
) -> tuple[dict, dict]:
    batch = item["batch"]
    user_payload = {
        "task": "coarse",
        "windows": [
            {
                "id": window["id"],
                "start": window["start"],
                "end": window["end"],
                "text": window["text"],
            }
            for window in batch
        ],
    }
    raw, usage = request(COARSE_SYSTEM, json.dumps(user_payload, ensure_ascii=False))
    meta = {
        "provider": provider.name,
        "model": provider.model,
        "prompt_version": PROMPT_VERSION,
        "cache_fingerprint": cache_fingerprint,
        "window_ids": item["window_ids"],
        "usage": usage,
        "requested_at": now(),
    }
    write_json(item["raw_path"], raw)
    write_json(item["meta_path"], meta)
    return raw, meta


def _load_cached_batch(
    raw_path: Path,
    meta_path: Path,
    cache_fingerprint: str,
    window_ids: list[str],
) -> tuple[dict, dict] | None:
    if not raw_path.is_file() or not meta_path.is_file():
        return None
    try:
        raw = read_json(raw_path)
        meta = read_json(meta_path)
    except (OSError, ValueError):
        return None
    if meta.get("cache_fingerprint") != cache_fingerprint:
        return None
    if meta.get("window_ids") != window_ids:
        return None
    return raw, meta


def _parse_scores(raw: dict, batch: list[dict]) -> dict[str, dict]:
    scores = raw.get("scores")
    if not isinstance(scores, list):
        raise LlmError("粗筛结果缺少 scores 列表")

    result = {}
    for item in scores:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        try:
            score = float(item.get("score"))
        except (TypeError, ValueError):
            continue
        result[item["id"]] = {
            "score": round(max(0.0, min(100.0, score)), 2),
            "reason": str(item.get("reason") or "").strip()
            or "（模型未给理由）",
        }

    missing = [window["id"] for window in batch if window["id"] not in result]
    if missing:
        raise LlmError(f"粗筛结果缺少窗口：{', '.join(missing)}")
    return result


def _cached_cost(
    job_dir: Path,
    cache_fingerprint: str,
    price_in: float,
    price_out: float,
) -> float:
    total = 0.0
    coarse_dir = job_dir / COARSE_DIR
    if not coarse_dir.is_dir():
        return 0.0
    for meta_path in sorted(coarse_dir.glob("batch_*.meta.json")):
        try:
            meta = read_json(meta_path)
        except (OSError, ValueError):
            continue
        if meta.get("cache_fingerprint") != cache_fingerprint:
            continue
        total += cost_from_usage(meta.get("usage") or {}, price_in, price_out)
    return round(total, 6)


def _result(job_dir: Path, job: dict, artifact: dict, reused: bool) -> dict:
    return {
        "ok": True,
        "job_id": job.get("job_id", job_dir.name),
        "job_dir": str(job_dir),
        "reused": reused,
        "artifact": CANDIDATES_PATH,
        "window_count": artifact.get("window_count", 0),
        "candidate_count": len(artifact.get("candidates", [])),
        "cost_usd": artifact.get("cost_usd", 0.0),
        "candidates": artifact.get("candidates", []),
    }
