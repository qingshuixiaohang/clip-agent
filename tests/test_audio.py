import json
import time
from pathlib import Path


def _prepare_job(run_cli, video, tmp_path):
    jobs_dir = tmp_path / "jobs"
    result = run_cli("run", video, "--jobs-dir", jobs_dir, "--json")
    assert result.returncode == 0, result.stderr
    return Path(json.loads(result.stdout)["job_dir"])


def test_audio_extracts_and_chunks_at_silence(run_cli, silent_video, tmp_path):
    job_dir = _prepare_job(run_cli, silent_video, tmp_path)

    result = run_cli(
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

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["reused"] is False
    assert payload["chunk_count"] == 3

    manifest = json.loads(
        (job_dir / "artifacts/audio/chunks.json").read_text(encoding="utf-8")
    )
    chunks = manifest["chunks"]
    assert [chunk["index"] for chunk in chunks] == [0, 1, 2]
    assert chunks[0]["start"] == 0.0
    assert 3.0 <= chunks[0]["end"] <= 5.0
    assert chunks[1]["start"] == chunks[0]["end"]
    assert 8.0 <= chunks[1]["end"] <= 10.0
    assert chunks[2]["start"] == chunks[1]["end"]
    assert abs(chunks[2]["end"] - 10.0) < 0.2

    for chunk in chunks:
        assert (job_dir / chunk["path"]).is_file()

    state = json.loads((job_dir / "state.json").read_text(encoding="utf-8"))
    assert state["steps"]["audio"]["status"] == "done"
    assert state["steps"]["audio"]["summary"]["chunk_count"] == 3


def test_audio_rerun_reuses_chunks(run_cli, silent_video, tmp_path):
    job_dir = _prepare_job(run_cli, silent_video, tmp_path)
    args = (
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

    first = run_cli(*args)
    assert first.returncode == 0, first.stderr

    manifest_path = job_dir / "artifacts/audio/chunks.json"
    manifest_mtime = manifest_path.stat().st_mtime_ns
    state_path = job_dir / "state.json"
    state_before = state_path.read_text(encoding="utf-8")

    time.sleep(1.1)
    second = run_cli(*args)

    assert second.returncode == 0, second.stderr
    assert json.loads(second.stdout)["reused"] is True
    assert manifest_path.stat().st_mtime_ns == manifest_mtime
    assert state_path.read_text(encoding="utf-8") == state_before
