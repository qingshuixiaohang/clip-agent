from collections.abc import Callable
from pathlib import Path

from .asr import DEFAULT_ASR_WORKERS, AsrProvider, transcribe_job
from .audio import prepare_audio
from .coarse import DEFAULT_COARSE_WORKERS, coarse_job
from .errors import ClipkitError
from .jobs import run_job
from .llm import JsonChatProvider
from .paid_requests import PaidRequests


def prepare_job(
    video: Path,
    jobs_dir: Path,
    *,
    asr_provider: AsrProvider,
    asr_price_per_hour_usd: float = 0.0,
    language: str = "ja",
    llm_provider: JsonChatProvider | None = None,
    llm_price_per_1m_input_usd: float = 0.0,
    llm_price_per_1m_output_usd: float = 0.0,
    asr_workers: int = DEFAULT_ASR_WORKERS,
    coarse_workers: int = DEFAULT_COARSE_WORKERS,
    coarse: bool = True,
    coarse_top: int | None = 15,
    on_stage: Callable[[str], None] | None = None,
    on_probe: Callable[[dict], None] | None = None,
    paid: PaidRequests | None = None,
) -> dict:
    """建任务、抽音频、转写、粗筛，给选片 Agent 准备好材料。"""
    if on_stage:
        on_stage("probe")
    run = run_job(video, jobs_dir)
    job_dir = Path(run["job_dir"])
    if run.get("error"):
        raise ClipkitError(run["error"])
    if on_probe:
        on_probe(run)

    if on_stage:
        on_stage("audio")
    audio = prepare_audio(job_dir)
    if on_stage:
        on_stage("transcribe")
    transcript = transcribe_job(
        job_dir,
        asr_provider,
        language=language,
        price_per_hour_usd=asr_price_per_hour_usd,
        workers=asr_workers,
        paid=paid,
    )
    coarse_result = None
    if coarse and llm_provider is not None:
        if on_stage:
            on_stage("coarse")
        coarse_result = coarse_job(
            job_dir,
            llm_provider,
            top=coarse_top,
            price_per_1m_input_usd=llm_price_per_1m_input_usd,
            price_per_1m_output_usd=llm_price_per_1m_output_usd,
            workers=coarse_workers,
            paid=paid,
        )
    return {
        "ok": True,
        "job_id": run.get("job_id"),
        "job_dir": str(job_dir),
        "probe": run.get("video"),
        "audio": {
            "chunk_count": audio.get("chunk_count"),
            "duration_seconds": audio.get("duration_seconds"),
            "reused": audio.get("reused"),
        },
        "transcript": {
            "segment_count": transcript.get("segment_count"),
            "cost_usd": transcript.get("cost_usd"),
            "reused": transcript.get("reused"),
        },
        "coarse": None
        if coarse_result is None
        else {
            "candidate_count": coarse_result.get("candidate_count"),
            "cost_usd": coarse_result.get("cost_usd"),
            "reused": coarse_result.get("reused"),
        },
    }
