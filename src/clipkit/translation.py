import json
import time
from collections.abc import Callable
from pathlib import Path

from .errors import ClipkitError
from .jobio import (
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
TRANSLATE_DIR = "artifacts/translate"
GLOSSARY_PATH = "artifacts/glossary.json"
PROMPT_VERSION = "translate-v1"
SCHEMA_VERSION = 1
MAX_LINES = 600
ChatRequest = Callable[[str, str], tuple[dict, dict]]

GLOSSARY_SYSTEM = """你是日语 VTuber 游戏直播的术语表整理器。从给出的日文字幕里找出翻译成简体中文时需要统一译法的专有名词：角色名、地名、组织名、游戏系统名、技能名、主播昵称等。只收真正需要统一的词，不要收普通词汇。给出日文原词、推荐简体中文译名和类型；没有把握的译名可以音译或保留日文。只返回 JSON，格式：{"terms":[{"source":"...","target":"...","type":"..."}]}。"""

TRANSLATE_SYSTEM = """你是日语到简体中文的字幕翻译。把每一行日文翻成自然、口语化的简体中文，保留主播的语气和情绪；不要合并或拆分行，不要添加解释，不要输出原文以外的内容。专有名词按术语表统一。只返回 JSON，格式：{"lines":[{"index":0,"target":"..."}]}，index 必须与输入一致。"""


def translate_range(
    job_dir: Path,
    provider: JsonChatProvider,
    *,
    start: float,
    end: float,
    context_seconds: float = 60.0,
    price_per_1m_input_usd: float = 0.0,
    price_per_1m_output_usd: float = 0.0,
    known_source_cues: dict[tuple[float, float, str], str] | None = None,
    transcript: dict | None = None,
    paid: PaidRequests | None = None,
) -> dict:
    if start < 0:
        raise ClipkitError("开始时间不能为负数")
    if end <= start:
        raise ClipkitError("结束时间必须大于开始时间")
    if context_seconds < 0:
        raise ClipkitError("上下文时长不能为负数")

    job = load_job(job_dir)
    state = load_state(job_dir)
    if transcript is None:
        transcript_path = job_dir / TRANSCRIPT_PATH
        if not transcript_path.is_file():
            raise ClipkitError("还没有转写结果，请先运行 clipkit transcribe")
        transcript = read_json(transcript_path)
    segments = transcript.get("segments") or []

    duration = float(transcript.get("duration_seconds") or 0.0)
    if duration <= 0:
        raise ClipkitError("转写里没有视频时长")
    if start >= duration:
        raise ClipkitError("开始时间超过视频长度")
    start = round(start, 3)
    end = round(min(end, duration), 3)

    lines = _segments_between(segments, start, end)
    if not lines:
        raise ClipkitError("这段时间没有字幕，换个范围试试")
    if len(lines) > MAX_LINES:
        raise ClipkitError(
            f"选中的字幕有 {len(lines)} 行，超过一次翻译上限 {MAX_LINES} 行；请缩短片段"
        )

    glossary_segments = _segments_between(
        segments, max(0.0, start - context_seconds), end + context_seconds
    )
    glossary_text = _join_segments(glossary_segments)
    context_before = _join_segments(
        _segments_between(
            segments, max(0.0, start - context_seconds), start - 1e-6
        )
    )
    context_after = _join_segments(
        _segments_between(segments, end + 1e-6, end + context_seconds)
    )

    key = (
        f"f{int(round(start * 1000)):09d}-"
        f"{int(round(end * 1000)):09d}-"
        f"x{int(round(context_seconds * 1000)):09d}"
    )
    folder = job_dir / TRANSLATE_DIR / key
    translation_path = folder / "translation.json"
    relative_artifact = translation_path.relative_to(job_dir).as_posix()

    base_fingerprint = {
        "provider": provider.name,
        "model": provider.model,
        "prompt_version": PROMPT_VERSION,
        "start": start,
        "end": end,
        "lines": lines,
        "context_before": context_before,
        "context_after": context_after,
        "glossary_text": glossary_text,
    }
    known = known_source_cues or {}
    cached_targets = [known.get((line["start"], line["end"], line["text"])) for line in lines]
    if any(cached_targets):
        base_fingerprint["cached_targets"] = cached_targets

    def _fingerprints(terms: list[dict] | None) -> tuple[str, str]:
        content = fingerprint(
            {**base_fingerprint, "glossary_terms": terms}
        )
        step_value = fingerprint(
            {
                "content": content,
                "price_per_1m_input_usd": float(price_per_1m_input_usd),
                "price_per_1m_output_usd": float(price_per_1m_output_usd),
            }
        )
        return content, step_value

    canonical_terms = _load_canonical_glossary(job_dir)
    if canonical_terms is not None:
        content_fingerprint, step_fingerprint = _fingerprints(
            canonical_terms
        )
        step = state.get("steps", {}).get("translate", {})
        if (
            step.get("status") == "done"
            and step.get("input_fingerprint") == step_fingerprint
            and translation_path.is_file()
        ):
            return _result(
                job_dir, job, read_json(translation_path), reused=True
            )
    else:
        content_fingerprint = None
        _, step_fingerprint = _fingerprints(None)

    if not paid:
        ensure_budget(state, "翻译")
    steps = state.setdefault("steps", {})
    step = {
        "status": "running",
        "input_fingerprint": step_fingerprint,
        "artifact": None,
        "started_at": now(),
        "finished_at": None,
        "duration_seconds": None,
        "cost_usd": float(steps.get("translate", {}).get("cost_usd") or 0.0),
        "error": None,
    }
    steps["translate"] = step
    save_state(job_dir, state)

    workbench_request = billed_chat(
        provider, paid, job_dir, state, "translate", "继续翻译",
        price_per_1m_input_usd, price_per_1m_output_usd,
    ) if paid else None

    def request(system: str, user: str) -> tuple[dict, dict]:
        # Bill each provider response once, even when a later range replaces the
        # active translate step or a failed parse is retried from cache.
        if workbench_request:
            return workbench_request(system, user)
        ensure_budget(state, "继续翻译")
        raw, usage = provider.complete_json(system, user)
        cost = cost_from_usage(usage, price_per_1m_input_usd, price_per_1m_output_usd)
        if cost:
            step["cost_usd"] = round(step["cost_usd"] + cost, 6)
            recompute_budget(state)
            save_state(job_dir, state)
        return raw, usage

    started = time.perf_counter()
    try:
        glossary_usage = {}
        if canonical_terms is None:
            canonical_terms, glossary_usage = _glossary(
                job_dir, folder, provider, glossary_text, request
            )
            content_fingerprint, step_fingerprint = _fingerprints(canonical_terms)
            step["input_fingerprint"] = step_fingerprint
            save_state(job_dir, state)

        artifact = _run_translation(
            folder,
            provider,
            request,
            start=start,
            end=end,
            context_seconds=context_seconds,
            lines=lines,
            glossary=canonical_terms,
            glossary_usage=glossary_usage,
            context_before=context_before,
            context_after=context_after,
            content_fingerprint=content_fingerprint,
            cached_targets=cached_targets,
            price_in=price_per_1m_input_usd,
            price_out=price_per_1m_output_usd,
        )
        write_json(translation_path, artifact)
        step.update(
            status="done",
            artifact=relative_artifact,
            finished_at=now(),
            duration_seconds=round(time.perf_counter() - started, 3),
            summary={
                "line_count": len(artifact["lines"]),
                "glossary_count": len(artifact["glossary"]),
                "cost_usd": artifact["cost_usd"],
            },
        )
    except Exception as exc:
        step.update(
            status="failed",
            finished_at=now(),
            duration_seconds=round(time.perf_counter() - started, 3),
            error=str(exc),
        )
        recompute_budget(state)
        save_state(job_dir, state)
        if isinstance(exc, ClipkitError):
            raise
        raise ClipkitError(f"翻译失败：{exc}") from exc

    recompute_budget(state)
    save_state(job_dir, state)
    return _result(job_dir, job, artifact, reused=False)


def _run_translation(
    folder: Path,
    provider: JsonChatProvider,
    request: ChatRequest,
    *,
    start: float,
    end: float,
    context_seconds: float,
    lines: list[dict],
    glossary: list[dict],
    glossary_usage: dict,
    context_before: str,
    context_after: str,
    content_fingerprint: str,
    cached_targets: list[str | None],
    price_in: float,
    price_out: float,
) -> dict:
    folder.mkdir(parents=True, exist_ok=True)

    response_path = folder / "response.json"
    meta_path = folder / "response.meta.json"
    pending = [line for line, target in zip(lines, cached_targets) if not target]
    usage = {}
    translated = iter(())
    if pending:
        cached = _load_cached(response_path, meta_path, content_fingerprint)
        if cached is None:
            user_payload = {
                "task": "translate",
                "glossary": glossary,
                "context_before": context_before,
                "context_after": context_after,
                "lines": [
                    {"index": index, "text": line["text"]}
                    for index, line in enumerate(pending)
                ],
            }
            raw, usage = request(
                TRANSLATE_SYSTEM, json.dumps(user_payload, ensure_ascii=False)
            )
            meta = {
                "provider": provider.name,
                "model": provider.model,
                "prompt_version": PROMPT_VERSION,
                "content_fingerprint": content_fingerprint,
                "usage": usage,
                "requested_at": now(),
            }
            write_json(response_path, raw)
            write_json(meta_path, meta)
        else:
            raw, meta = cached
        translated = iter(_parse_translations(raw, len(pending)))
        usage = meta.get("usage") or {}

    translations = [target or next(translated) for target in cached_targets]
    usage_total = {
        "prompt_tokens": int(glossary_usage.get("prompt_tokens") or 0)
        + int(usage.get("prompt_tokens") or 0),
        "completion_tokens": int(glossary_usage.get("completion_tokens") or 0)
        + int(usage.get("completion_tokens") or 0),
    }
    cost = cost_from_usage(glossary_usage, price_in, price_out) + cost_from_usage(
        usage, price_in, price_out
    )

    rows = []
    for index, (line, target) in enumerate(zip(lines, translations)):
        rows.append(
            {
                "index": index,
                "start": round(float(line["start"]), 3),
                "end": round(float(line["end"]), 3),
                "ja": line["text"],
                "zh": target,
            }
        )

    return {
        "schema_version": SCHEMA_VERSION,
        "provider": provider.name,
        "model": provider.model,
        "prompt_version": PROMPT_VERSION,
        "source_language": "ja",
        "target_language": "zh",
        "start": start,
        "end": end,
        "context_seconds": float(context_seconds),
        "glossary": glossary,
        "glossary_path": GLOSSARY_PATH,
        "lines": rows,
        "usage": usage_total,
        "cost_usd": round(cost, 6),
    }


def _glossary(
    job_dir: Path,
    folder: Path,
    provider: JsonChatProvider,
    glossary_text: str,
    request: ChatRequest,
) -> tuple[list[dict], dict]:
    if not glossary_text:
        return [], {}

    glossary_fingerprint = fingerprint(
        {
            "provider": provider.name,
            "model": provider.model,
            "prompt_version": PROMPT_VERSION,
            "text": glossary_text,
        }
    )
    path = folder / "glossary.json"
    meta_path = folder / "glossary.meta.json"
    cached = _load_cached(path, meta_path, glossary_fingerprint, key="fingerprint")
    if cached is not None:
        raw, meta = cached
        terms = _parse_glossary(raw)
        _write_canonical_glossary(job_dir, terms)
        return terms, meta.get("usage") or {}

    raw, usage = request(
        GLOSSARY_SYSTEM,
        json.dumps(
            {"task": "glossary", "context": glossary_text}, ensure_ascii=False
        ),
    )
    terms = _parse_glossary(raw)
    write_json(path, {"terms": terms})
    write_json(
        meta_path,
        {
            "provider": provider.name,
            "model": provider.model,
            "prompt_version": PROMPT_VERSION,
            "fingerprint": glossary_fingerprint,
            "usage": usage,
            "requested_at": now(),
        },
    )
    _write_canonical_glossary(job_dir, terms)
    return terms, usage


def _load_canonical_glossary(job_dir: Path) -> list[dict] | None:
    path = job_dir / GLOSSARY_PATH
    if not path.is_file():
        return None
    try:
        raw = read_json(path)
    except (OSError, ValueError) as exc:
        raise ClipkitError(f"术语表不是合法 JSON：{path}") from exc
    if isinstance(raw, list):
        raw = {"terms": raw}
    if not isinstance(raw, dict):
        raise ClipkitError(f"术语表格式不对：{path}")
    return _parse_glossary(raw)


def _write_canonical_glossary(job_dir: Path, terms: list[dict]) -> None:
    path = job_dir / GLOSSARY_PATH
    if path.is_file():
        return
    write_json(
        path,
        {
            "schema_version": SCHEMA_VERSION,
            "terms": terms,
            "created_at": now(),
            "note": "可以直接改 target；改完重跑 translate/produce 会用新译名重译。",
        },
    )


def _load_cached(
    data_path: Path,
    meta_path: Path,
    expected: str,
    *,
    key: str = "content_fingerprint",
) -> tuple[dict, dict] | None:
    if not data_path.is_file() or not meta_path.is_file():
        return None
    try:
        data = read_json(data_path)
        meta = read_json(meta_path)
    except (OSError, ValueError):
        return None
    if meta.get(key) != expected:
        return None
    return data, meta


def _parse_glossary(raw: dict) -> list[dict]:
    terms = raw.get("terms")
    if not isinstance(terms, list):
        raise LlmError("术语表结果缺少 terms 列表")
    result = []
    for term in terms:
        if not isinstance(term, dict):
            continue
        source = str(term.get("source") or "").strip()
        target = str(term.get("target") or "").strip()
        if not source or not target:
            continue
        result.append(
            {
                "source": source,
                "target": target,
                "type": str(term.get("type") or "").strip(),
            }
        )
    return result


def _parse_translations(raw: dict, expected: int) -> list[str]:
    entries = raw.get("lines")
    if not isinstance(entries, list):
        raise LlmError("翻译结果缺少 lines 列表")

    by_index: dict[int, str] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        try:
            index = int(entry.get("index"))
        except (TypeError, ValueError):
            continue
        target = str(entry.get("target") or "").strip()
        by_index[index] = target

    missing = [index for index in range(expected) if not by_index.get(index)]
    if missing:
        raise LlmError(
            "翻译结果缺少这些行："
            + ", ".join(str(index) for index in missing[:10])
        )
    return [by_index[index] for index in range(expected)]


def _segments_between(segments: list[dict], start: float, end: float) -> list[dict]:
    return [
        {
            "start": float(segment["start"]),
            "end": float(segment["end"]),
            "text": str(segment.get("text") or "").strip(),
        }
        for segment in segments
        if float(segment["end"]) > start
        and float(segment["start"]) < end
        and str(segment.get("text") or "").strip()
    ]


def _join_segments(segments: list[dict], limit: int = 6000) -> str:
    text = "\n".join(segment["text"] for segment in segments)
    return text[:limit]


def _result(job_dir: Path, job: dict, artifact: dict, reused: bool) -> dict:
    return {
        "ok": True,
        "job_id": job.get("job_id", job_dir.name),
        "job_dir": str(job_dir),
        "reused": reused,
        "artifact": _artifact_path(artifact),
        "start": artifact.get("start"),
        "end": artifact.get("end"),
        "line_count": len(artifact.get("lines", [])),
        "glossary_count": len(artifact.get("glossary", [])),
        "glossary": artifact.get("glossary", []),
        "glossary_path": GLOSSARY_PATH,
        "cost_usd": artifact.get("cost_usd", 0.0),
    }


def _artifact_path(artifact: dict) -> str:
    start = float(artifact.get("start") or 0.0)
    end = float(artifact.get("end") or 0.0)
    context = float(artifact.get("context_seconds") or 0.0)
    key = (
        f"f{int(round(start * 1000)):09d}-"
        f"{int(round(end * 1000)):09d}-"
        f"x{int(round(context * 1000)):09d}"
    )
    return (Path(TRANSLATE_DIR) / key / "translation.json").as_posix()
