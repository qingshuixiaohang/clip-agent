import json

import pytest


def _transcript(job_dir):
    return json.loads(
        (job_dir / "artifacts/transcript.json").read_text(encoding="utf-8")
    )


def test_keyword_search_returns_matching_segments(run_cli, transcribed_job):
    result = run_cli(
        "index", transcribed_job, "--keyword", "chunk-1", "--json"
    )

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["count"] == 1
    assert payload["total"] == 1
    assert payload["segments"][0]["text"] == "chunk-1"

    expected = next(
        segment
        for segment in _transcript(transcribed_job)["segments"]
        if segment["text"] == "chunk-1"
    )
    assert payload["segments"][0]["start"] == pytest.approx(expected["start"])


def test_keyword_search_is_case_insensitive(run_cli, transcribed_job):
    result = run_cli(
        "index", transcribed_job, "--keyword", "CHUNK-2", "--json"
    )

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["count"] == 1
    assert payload["segments"][0]["text"] == "chunk-2"


def test_time_range_returns_overlapping_segments(run_cli, transcribed_job):
    result = run_cli(
        "index", transcribed_job, "--start", "4", "--end", "8", "--json"
    )

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["count"] == 1
    assert payload["segments"][0]["text"] == "chunk-1"


def test_context_expands_around_hits(run_cli, transcribed_job):
    result = run_cli(
        "index",
        transcribed_job,
        "--start",
        "4",
        "--end",
        "8",
        "--context",
        "4",
        "--json",
    )

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert [segment["text"] for segment in payload["segments"]] == [
        "chunk-0",
        "chunk-1",
        "chunk-2",
    ]


def test_limit_reports_truncation(run_cli, transcribed_job):
    result = run_cli(
        "index", transcribed_job, "--keyword", "chunk", "--limit", "2", "--json"
    )

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["count"] == 2
    assert payload["total"] == 3
    assert payload["truncated"] is True


def test_missing_transcript_fails_clearly(run_cli, silent_video, tmp_path):
    jobs_dir = tmp_path / "jobs"
    run = run_cli("run", silent_video, "--jobs-dir", jobs_dir, "--json")
    assert run.returncode == 0, run.stderr
    job_dir = json.loads(run.stdout)["job_dir"]

    result = run_cli("index", job_dir, "--keyword", "chunk", "--json")

    assert result.returncode == 1
    assert "先运行 clipkit transcribe" in result.stderr


def test_index_requires_a_query(run_cli, transcribed_job):
    result = run_cli("index", transcribed_job, "--json")

    assert result.returncode == 1
    assert "至少给一个查询条件" in result.stderr
