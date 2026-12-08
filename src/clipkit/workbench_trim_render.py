"""Run the guarded subtitle pipeline and render one edit from the original."""

from pathlib import Path

from .asr import TRANSCRIPT_PATH, AsrProvider, transcribe_job
from .audio import prepare_audio
from .errors import ClipkitError
from .jobio import load_job, load_state, read_json, recompute_budget, save_state, write_json
from .llm import JsonChatProvider, cost_from_usage
from .render import render_clip
from .subtitles import build_subtitles
from .translation import GLOSSARY_PATH, PROMPT_VERSION, TRANSLATE_DIR, translate_range


class MissingSubtitles(ClipkitError):
    pass


class _MeteredTranslation:
    def __init__(self, provider: JsonChatProvider, prices: tuple[float, float]):
        self._provider = provider
        self._prices = prices
        self.name = provider.name
        self.model = provider.model
        self.new_cost = 0.0

    def complete_json(self, system: str, user: str) -> tuple[dict, dict]:
        result, usage = self._provider.complete_json(system, user)
        self.new_cost += cost_from_usage(usage, *self._prices)
        return result, usage


def render_trim(
    job_dir: Path, edit_dir: Path, *, start: float, end: float,
    asr: AsrProvider, llm: JsonChatProvider,
    asr_price: float, llm_prices: tuple[float, float],
) -> dict:
    prepare_audio(job_dir)
    transcribe_job(job_dir, asr, price_per_hour_usd=asr_price)
    translation = _subtitle_data(job_dir, llm, llm_prices, start, end)

    # Rendering and subtitle state are private to the export. Neither the AI
    # selection/production record nor any earlier result is an output target.
    edit_dir.mkdir(parents=True)
    write_json(edit_dir / "job.json", {**load_job(job_dir), "job_id": edit_dir.name})
    probe = load_state(job_dir)["steps"]["probe"]
    write_json(edit_dir / "state.json", {"job_id": edit_dir.name, "steps": {"probe": probe}})
    write_json(edit_dir / "translation.json", translation)
    subtitles = build_subtitles(edit_dir, translation_path="translation.json")
    # The user, not the AI selector, owns these exact boundaries. Allow a
    # clipped cue at either end rather than snapping the exported interval.
    return render_clip(edit_dir, subtitles_path=subtitles["manifest"], output_path=edit_dir / "clip.mp4")


def _subtitle_data(
    job_dir: Path, llm: JsonChatProvider, prices: tuple[float, float], start: float, end: float,
) -> dict:
    transcript = read_json(job_dir / TRANSCRIPT_PATH)
    cues = [
        (row["start"], row["end"], row["text"].strip()) for row in transcript["segments"]
        if row["end"] > start and row["start"] < end and row["text"].strip()
    ]
    if not cues:
        raise MissingSubtitles("所选区间没有日语台词，无法生成双语成片。")
    known = _cached_cues(job_dir, llm, set(cues))
    if all(cue in known for cue in cues):
        return {"start": start, "end": end, "lines": [
            {"index": i, "start": cue[0], "end": cue[1], "ja": cue[2], "zh": known[cue]}
            for i, cue in enumerate(cues)
        ]}
    metered = _MeteredTranslation(llm, prices)
    previous = float(load_state(job_dir)["steps"].get("translate", {}).get("cost_usd") or 0)
    try:
        translated = translate_range(
            job_dir, metered, start=start, end=end, known_source_cues=known,
            price_per_1m_input_usd=prices[0], price_per_1m_output_usd=prices[1],
        )
    finally:
        # The CLI step describes its latest range. Keep cumulative spend for
        # the shared recording and charge only requests actually submitted.
        state = load_state(job_dir)
        if (step := state["steps"].get("translate")) is not None:
            total = round(previous + metered.new_cost, 6)
            if step["cost_usd"] != total:
                step["cost_usd"] = total
                recompute_budget(state)
                save_state(job_dir, state)
    translation = read_json(job_dir / translated["artifact"])
    translated_cues = [(row["start"], row["end"], row["ja"]) for row in translation["lines"]]
    if translated_cues != cues:
        raise MissingSubtitles("所选区间的双语字幕不完整，无法导出。")
    # Transcript duration comes from the audio track, which can end early.
    # Its cues have source times; only the original's range controls the cut.
    return {**translation, "start": start, "end": end}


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
