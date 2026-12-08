import json
import threading
import time
from pathlib import Path

import pytest

from clipkit.asr import transcribe_job


def _prepare_audio_job(run_cli, video, tmp_path):
    jobs_dir = tmp_path / "jobs"
    run = run_cli("run", video, "--jobs-dir", jobs_dir, "--json")
    assert run.returncode == 0, run.stderr
    job_dir = Path(json.loads(run.stdout)["job_dir"])
    audio = run_cli(
        "audio",
        job_dir,
        "--max-chunk-seconds",
        "4",
        "--min-chunk-seconds",
        "1.5",
        "--search-window-seconds",
        "2",
        "--json",
    )
    assert audio.returncode == 0, audio.stderr
    return job_dir


def _transcribe(run_cli, job_dir, fake_asr):
    return run_cli(
        "transcribe",
        job_dir,
        "--asr-base-url",
        f"http://127.0.0.1:{fake_asr.server_address[1]}/v1",
        "--asr-model",
        "fake-asr",
        "--asr-price-per-hour-usd",
        "0.6",
        "--asr-workers",
        "1",
        "--json",
    )


def _transcribe_bailian(run_cli, job_dir, fake_asr):
    return run_cli(
        "transcribe",
        job_dir,
        "--asr-provider",
        "bailian",
        "--asr-base-url",
        f"http://127.0.0.1:{fake_asr.server_address[1]}",
        "--asr-model",
        "fake-bailian",
        "--asr-price-per-hour-usd",
        "0.6",
        "--asr-workers",
        "1",
        "--json",
    )


def test_transcribe_bailian_native_api_with_timestamps(
    run_cli, silent_video, tmp_path, fake_asr
):
    job_dir = _prepare_audio_job(run_cli, silent_video, tmp_path)

    result = _transcribe_bailian(run_cli, job_dir, fake_asr)

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["chunk_count"] == 3
    assert payload["segment_count"] == 3

    manifest = json.loads(
        (job_dir / "artifacts/audio/chunks.json").read_text(encoding="utf-8")
    )
    transcript = json.loads(
        (job_dir / "artifacts/transcript.json").read_text(encoding="utf-8")
    )
    assert transcript["provider"] == "bailian"
    assert transcript["model"] == "fake-bailian"
    assert [segment["text"] for segment in transcript["segments"]] == [
        "bailian-0",
        "bailian-1",
        "bailian-2",
    ]
    for chunk, segment in zip(manifest["chunks"], transcript["segments"]):
        assert segment["start"] == pytest.approx(chunk["start"] + 0.5, abs=1e-6)
        assert segment["end"] == pytest.approx(chunk["start"] + 1.5, abs=1e-6)

    first = fake_asr.calls[0]
    assert (
        first["path"]
        == "/api/v1/services/aigc/multimodal-generation/generation"
    )
    parameters = first["body"]["parameters"]
    assert parameters["format"] == "wav"
    assert parameters["sample_rate"] == "16000"
    assert parameters["language_hints"] == ["ja"]
    content = first["body"]["input"]["messages"][0]["content"][0]
    assert content["type"] == "input_audio"


def test_transcribe_bailian_parses_sse_stream(
    run_cli, silent_video, tmp_path, fake_asr
):
    job_dir = _prepare_audio_job(run_cli, silent_video, tmp_path)
    fake_asr.sse = True

    result = _transcribe_bailian(run_cli, job_dir, fake_asr)

    assert result.returncode == 0, result.stderr
    transcript = json.loads(
        (job_dir / "artifacts/transcript.json").read_text(encoding="utf-8")
    )
    assert [segment["text"] for segment in transcript["segments"]] == [
        "bailian-0",
        "bailian-1",
        "bailian-2",
    ]


def test_transcribe_bailian_splits_on_word_punctuation(
    run_cli, silent_video, tmp_path, fake_asr
):
    job_dir = _prepare_audio_job(run_cli, silent_video, tmp_path)
    fake_asr.punctuated = True

    result = _transcribe_bailian(run_cli, job_dir, fake_asr)

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["segment_count"] == 6

    manifest = json.loads(
        (job_dir / "artifacts/audio/chunks.json").read_text(encoding="utf-8")
    )
    transcript = json.loads(
        (job_dir / "artifacts/transcript.json").read_text(encoding="utf-8")
    )
    expected = []
    for chunk in manifest["chunks"]:
        expected.append(
            (
                chunk["start"] + 0.5,
                chunk["start"] + 0.9,
                f"bailian-{chunk['index']}-a。",
            )
        )
        expected.append(
            (
                chunk["start"] + 1.0,
                chunk["start"] + 1.4,
                f"bailian-{chunk['index']}-b？",
            )
        )
    actual = [
        (segment["start"], segment["end"], segment["text"])
        for segment in transcript["segments"]
    ]
    assert len(actual) == len(expected)
    for (a_start, a_end, a_text), (e_start, e_end, e_text) in zip(actual, expected):
        assert a_start == pytest.approx(e_start, abs=1e-6)
        assert a_end == pytest.approx(e_end, abs=1e-6)
        assert a_text == e_text


def test_transcribe_bailian_treats_no_words_chunk_as_empty(
    run_cli, silent_video, tmp_path, fake_asr
):
    job_dir = _prepare_audio_job(run_cli, silent_video, tmp_path)
    fake_asr.no_words_at = 2

    result = _transcribe_bailian(run_cli, job_dir, fake_asr)

    assert result.returncode == 0, result.stderr
    transcript = json.loads(
        (job_dir / "artifacts/transcript.json").read_text(encoding="utf-8")
    )
    assert [segment["text"] for segment in transcript["segments"]] == [
        "bailian-0",
        "bailian-2",
    ]
    assert transcript["chunks"][1]["segment_count"] == 0


def test_transcribe_stitches_timestamps_and_records_cost(
    run_cli, silent_video, tmp_path, fake_asr
):
    job_dir = _prepare_audio_job(run_cli, silent_video, tmp_path)

    result = _transcribe(run_cli, job_dir, fake_asr)

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["reused"] is False
    assert payload["chunk_count"] == 3
    assert payload["segment_count"] == 3

    manifest = json.loads(
        (job_dir / "artifacts/audio/chunks.json").read_text(encoding="utf-8")
    )
    transcript = json.loads(
        (job_dir / "artifacts/transcript.json").read_text(encoding="utf-8")
    )
    assert transcript["provider"] == "http"
    assert transcript["model"] == "fake-asr"
    assert transcript["language"] == "ja"

    assert len(transcript["segments"]) == 3
    for chunk, segment in zip(manifest["chunks"], transcript["segments"]):
        assert segment["start"] == pytest.approx(chunk["start"] + 0.5, abs=1e-6)
        assert segment["end"] == pytest.approx(chunk["start"] + 1.5, abs=1e-6)
        assert segment["text"] == f"chunk-{chunk['index']}"

    expected_cost = round(manifest["duration_seconds"] / 3600 * 0.6, 6)
    assert payload["cost_usd"] == pytest.approx(expected_cost, abs=1e-6)

    state = json.loads((job_dir / "state.json").read_text(encoding="utf-8"))
    assert state["steps"]["transcribe"]["status"] == "done"
    assert state["budget"]["spent_usd"] == pytest.approx(expected_cost, abs=1e-6)

    assert [call["index"] for call in fake_asr.calls] == [0, 1, 2]
    first = fake_asr.calls[0]
    assert first["fields"]["model"] == "fake-asr"
    assert first["fields"]["language"] == "ja"
    assert first["fields"]["response_format"] == "verbose_json"
    assert first["bytes"] > 0
    assert first["filename"] == "chunk_000.wav"


def test_transcribe_rerun_uses_cache(run_cli, silent_video, tmp_path, fake_asr):
    job_dir = _prepare_audio_job(run_cli, silent_video, tmp_path)

    first = _transcribe(run_cli, job_dir, fake_asr)
    assert first.returncode == 0, first.stderr

    transcript_path = job_dir / "artifacts/transcript.json"
    transcript_mtime = transcript_path.stat().st_mtime_ns
    calls_before = len(fake_asr.calls)

    time.sleep(1.1)
    second = _transcribe(run_cli, job_dir, fake_asr)

    assert second.returncode == 0, second.stderr
    assert json.loads(second.stdout)["reused"] is True
    assert len(fake_asr.calls) == calls_before
    assert transcript_path.stat().st_mtime_ns == transcript_mtime


def test_transcribe_failure_resumes_without_recalling_cached_chunks(
    run_cli, silent_video, tmp_path, fake_asr
):
    job_dir = _prepare_audio_job(run_cli, silent_video, tmp_path)
    fake_asr.fail_at = 2

    first = _transcribe(run_cli, job_dir, fake_asr)

    assert first.returncode == 1
    assert "500" in first.stderr
    assert [call["index"] for call in fake_asr.calls] == [0, 1]

    asr_dir = job_dir / "artifacts/asr"
    assert (asr_dir / "chunk_000.json").is_file()
    assert not (asr_dir / "chunk_001.json").exists()
    state = json.loads((job_dir / "state.json").read_text(encoding="utf-8"))
    assert state["steps"]["transcribe"]["status"] == "failed"

    fake_asr.fail_at = None
    second = _transcribe(run_cli, job_dir, fake_asr)

    assert second.returncode == 0, second.stderr
    assert [call["index"] for call in fake_asr.calls] == [0, 1, 1, 2]

    transcript = json.loads(
        (job_dir / "artifacts/transcript.json").read_text(encoding="utf-8")
    )
    assert [segment["text"] for segment in transcript["segments"]] == [
        "chunk-0",
        "chunk-1",
        "chunk-2",
    ]
    state = json.loads((job_dir / "state.json").read_text(encoding="utf-8"))
    assert state["steps"]["transcribe"]["status"] == "done"


def test_transcribe_runs_chunks_in_parallel(run_cli, silent_video, tmp_path):
    job_dir = _prepare_audio_job(run_cli, silent_video, tmp_path)

    class SlowProvider:
        name = "slow"
        model = "slow"

        def __init__(self):
            self.lock = threading.Lock()
            self.active = 0
            self.max_active = 0

        def transcribe(self, audio_path, *, language="ja"):
            with self.lock:
                self.active += 1
                self.max_active = max(self.max_active, self.active)
            try:
                time.sleep(0.2)
                return {
                    "segments": [
                        {
                            "start": 0.5,
                            "end": 1.5,
                            "text": audio_path.stem,
                        }
                    ]
                }
            finally:
                with self.lock:
                    self.active -= 1

    provider = SlowProvider()
    transcribe_job(job_dir, provider, workers=3)

    assert provider.max_active >= 2
    transcript = json.loads(
        (job_dir / "artifacts/transcript.json").read_text(encoding="utf-8")
    )
    assert [segment["text"] for segment in transcript["segments"]] == [
        "chunk_000",
        "chunk_001",
        "chunk_002",
    ]
