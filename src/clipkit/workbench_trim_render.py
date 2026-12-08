"""Run the guarded subtitle pipeline and render one edit from the original."""

from pathlib import Path

from .asr import AsrProvider, transcribe_job
from .audio import prepare_audio
from .errors import ClipkitError
from .jobio import load_job, load_state, read_json, write_json
from .llm import JsonChatProvider
from .paid_requests import PaidRequests
from .render import render_clip
from .subtitles import build_subtitles
from .translation import GLOSSARY_PATH, PROMPT_VERSION, TRANSLATE_DIR, translate_range


class MissingSubtitles(ClipkitError):
    pass


def render_trim(
    job_dir: Path, edit_dir: Path, *, source_ranges: tuple[tuple[float, float], ...],
    asr: AsrProvider, llm: JsonChatProvider,
    asr_price: float, llm_prices: tuple[float, float], paid: PaidRequests,
) -> dict:
    # A split with both sides retained does not introduce a media splice.
    ranges: list[tuple[float, float]] = []
    for start, end in source_ranges:
        if ranges and ranges[-1][1] == start:
            ranges[-1] = (ranges[-1][0], end)
        else:
            ranges.append((start, end))

    transcripts = _trim_transcripts(job_dir, asr, asr_price, ranges, paid=paid)
    translation = _subtitle_data(job_dir, llm, llm_prices, ranges, transcripts, paid=paid)

    # Rendering and subtitle state are private to the export. Neither the AI
    # selection/production record nor any earlier result is an output target.
    edit_dir.mkdir(parents=True)
    write_json(edit_dir / "job.json", {**load_job(job_dir), "job_id": edit_dir.name})
    probe = load_state(job_dir)["steps"]["probe"]
    write_json(edit_dir / "state.json", {"job_id": edit_dir.name, "steps": {"probe": probe}})
    write_json(edit_dir / "translation.json", translation)
    subtitles = build_subtitles(edit_dir, translation_path="translation.json", extend_for_readability=False)
    return render_clip(edit_dir, subtitles_path=subtitles["manifest"],
                       output_path=edit_dir / "clip.mp4", source_ranges=tuple(ranges))


def _trim_transcripts(
    job_dir: Path, asr: AsrProvider, price: float, ranges: list[tuple[float, float]], *, paid: PaidRequests,
) -> list[dict]:
    full = transcribe_job(job_dir, asr, price_per_hour_usd=price, cache_only=True)
    if full is not None:
        return [read_json(job_dir / full["transcript"])] * len(ranges)

    # A cold manual edit submits only the retained audio. Keep the original
    # job's billing/guards; cache the results separately from a full transcript.
    root = job_dir / "artifacts" / "trim-asr"
    previous = []
    for path in root.glob("*-*"):
        first, _, last = path.name.partition("-")
        if first.isascii() and first.isdecimal() and last.isascii() and last.isdecimal():
            previous.append((int(first), int(last), path))
    previous.sort(key=lambda row: row[1] - row[0])
    transcripts = []
    for start, end in ranges:
        first, last = round(start * 1000), round(end * 1000)
        offset, scope_end = start, end
        for old_first, old_last, scope in previous:
            if old_first <= first and last <= old_last:
                result = transcribe_job(job_dir, asr, price_per_hour_usd=price,
                                        artifact_dir=scope, cache_only=True)
                if result is not None:
                    offset, scope_end = old_first / 1000, old_last / 1000
                    break
        else:
            scope = root / f"{first}-{last}"
            if not (scope / "job.json").is_file():
                write_json(scope / "job.json", load_job(job_dir))
                write_json(scope / "state.json", {"steps": {}})
            audio = prepare_audio(scope, source_range=(start, end))
            if not audio["chunk_count"]:
                transcripts.append({"duration_seconds": end, "segments": []})
                continue
            result = transcribe_job(job_dir, asr, price_per_hour_usd=price, artifact_dir=scope, paid=paid)

        # Keep each interval's model output separate: two overlapping cached
        # transcriptions can disagree on where the same utterance began.
        segments = []
        for row in read_json(job_dir / result["transcript"])["segments"]:
            source_start = max(offset, round(offset + row["start"], 3))
            source_end = min(scope_end, round(offset + row["end"], 3))
            if source_start < source_end:
                segments.append({"start": source_start, "end": source_end, "text": row["text"]})
        transcripts.append({"duration_seconds": scope_end, "segments": segments})
    return transcripts


def _subtitle_data(
    job_dir: Path, llm: JsonChatProvider, prices: tuple[float, float],
    ranges: list[tuple[float, float]], transcripts: list[dict], *, paid: PaidRequests,
) -> dict:
    by_range = [
        [(row["start"], row["end"], row["text"].strip()) for row in transcript["segments"]
         if row["end"] > start and row["start"] < end and row["text"].strip()]
        for (start, end), transcript in zip(ranges, transcripts)
    ]
    kept = {cue for group in by_range for cue in group}
    if not kept:
        raise MissingSubtitles("所选区间没有日语台词，无法生成双语成片。")
    known = _cached_cues(job_dir, llm, kept)
    lines = []
    offset = 0.0
    for (start, end), group, transcript in zip(ranges, by_range, transcripts):
        if any(cue not in known for cue in group):
            # The removed gap is not translation input or paid context.
            translated = translate_range(
                job_dir, llm, start=start, end=end, known_source_cues=known,
                context_seconds=0, transcript=transcript,
                price_per_1m_input_usd=prices[0], price_per_1m_output_usd=prices[1], paid=paid,
            )
            data = read_json(job_dir / translated["artifact"])
            for row in data["lines"]:
                known[row["start"], row["end"], row["ja"]] = row["zh"]
            if any(not known.get(cue) for cue in group):
                raise MissingSubtitles("所选区间的双语字幕不完整，无法导出。")
        for cue in group:
            cue_start, cue_end, ja = cue
            lines.append({
                "start": round(offset + max(start, cue_start) - start, 3),
                "end": round(offset + min(end, cue_end) - start, 3),
                "ja": ja, "zh": known[cue],
            })
        offset = round(offset + end - start, 3)
    lines.sort(key=lambda row: (row["start"], row["end"]))
    return {"start": 0, "end": offset, "lines": [dict(row, index=i) for i, row in enumerate(lines)]}


def _cached_cues(job_dir: Path, llm: JsonChatProvider, cues: set[tuple]) -> dict[tuple, str]:
    glossary_path = job_dir / GLOSSARY_PATH
    if not glossary_path.is_file():
        return {}
    glossary = read_json(glossary_path)["terms"]
    found = {}
    for path in (job_dir / TRANSLATE_DIR).glob("*/translation.json"):
        try:
            data = read_json(path)
            if (
                (data["provider"], data["model"], data["prompt_version"], data["glossary"])
                != (llm.name, llm.model, PROMPT_VERSION, glossary)
            ):
                continue
            for row in data["lines"]:
                key, target = (row["start"], row["end"], row["ja"]), row["zh"]
                if key in cues and isinstance(target, str) and target.strip():
                    found[key] = target
        except (OSError, ValueError, KeyError, TypeError):
            continue  # Invalid cached artifacts cannot satisfy a cue.
        if len(found) == len(cues):
            break
    return found
