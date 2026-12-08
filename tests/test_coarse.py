import json
import threading
import time

from clipkit.coarse import coarse_job


def _coarse(run_cli, job_dir, fake_llm, *extra):
    return run_cli(
        "coarse",
        job_dir,
        "--llm-base-url",
        f"http://127.0.0.1:{fake_llm.server_address[1]}/v1",
        "--llm-model",
        "fake-llm",
        "--window-seconds",
        "4",
        "--overlap-seconds",
        "1.5",
        "--top",
        "3",
        "--batch-size",
        "2",
        "--llm-price-per-1m-input-usd",
        "1",
        "--llm-price-per-1m-output-usd",
        "1",
        "--coarse-workers",
        "1",
        "--json",
        *extra,
    )


def test_coarse_produces_ranked_candidates(run_cli, transcribed_job, fake_llm):
    result = _coarse(run_cli, transcribed_job, fake_llm)

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["reused"] is False
    assert payload["window_count"] == 4
    assert payload["candidate_count"] == 3
    assert payload["cost_usd"] > 0

    candidates = payload["candidates"]
    scores = [candidate["score"] for candidate in candidates]
    assert scores == sorted(scores, reverse=True)
    for candidate in candidates:
        assert candidate["start"] < candidate["end"]
        assert candidate["reason"]
        assert candidate["excerpt"]
        assert candidate["window_id"].startswith("w")

    artifact = json.loads(
        (transcribed_job / "artifacts/candidates.json").read_text(encoding="utf-8")
    )
    assert artifact["window_seconds"] == 4
    assert artifact["overlap_seconds"] == 1.5
    assert artifact["top"] == 3
    assert len(artifact["windows"]) == 4
    assert len(artifact["candidates"]) == 3
    assert artifact["cost_usd"] == payload["cost_usd"]

    assert len(fake_llm.calls) == 2
    assert all(call["task"] == "coarse" for call in fake_llm.calls)
    state = json.loads(
        (transcribed_job / "state.json").read_text(encoding="utf-8")
    )
    assert state["steps"]["coarse"]["status"] == "done"
    assert state["budget"]["spent_usd"] >= payload["cost_usd"]


def test_coarse_rerun_uses_cache(run_cli, transcribed_job, fake_llm):
    first = _coarse(run_cli, transcribed_job, fake_llm)
    assert first.returncode == 0, first.stderr

    artifact_path = transcribed_job / "artifacts/candidates.json"
    artifact_mtime = artifact_path.stat().st_mtime_ns
    calls_before = len(fake_llm.calls)

    time.sleep(1.1)
    second = _coarse(run_cli, transcribed_job, fake_llm)

    assert second.returncode == 0, second.stderr
    assert json.loads(second.stdout)["reused"] is True
    assert len(fake_llm.calls) == calls_before
    assert artifact_path.stat().st_mtime_ns == artifact_mtime


def test_coarse_failure_resumes_without_recalling_cached_batch(
    run_cli, transcribed_job, fake_llm
):
    fake_llm.fail_at = 2

    first = _coarse(run_cli, transcribed_job, fake_llm)

    assert first.returncode == 1
    assert "500" in first.stderr
    assert [call["task"] for call in fake_llm.calls] == ["coarse", "coarse"]
    assert (transcribed_job / "artifacts/coarse/batch_000.json").is_file()
    assert not (transcribed_job / "artifacts/coarse/batch_001.json").exists()
    state = json.loads(
        (transcribed_job / "state.json").read_text(encoding="utf-8")
    )
    assert state["steps"]["coarse"]["status"] == "failed"

    fake_llm.fail_at = None
    second = _coarse(run_cli, transcribed_job, fake_llm)

    assert second.returncode == 0, second.stderr
    assert [call["task"] for call in fake_llm.calls] == ["coarse", "coarse", "coarse"]
    retried = fake_llm.calls[2]["payload"]["windows"]
    assert [window["id"] for window in retried] == ["w0002", "w0003"]
    payload = json.loads(second.stdout)
    assert payload["candidate_count"] == 3
    state = json.loads(
        (transcribed_job / "state.json").read_text(encoding="utf-8")
    )
    assert state["steps"]["coarse"]["status"] == "done"


def test_coarse_runs_batches_in_parallel(run_cli, transcribed_job):
    class SlowProvider:
        name = "slow"
        model = "slow"

        def __init__(self):
            self.lock = threading.Lock()
            self.active = 0
            self.max_active = 0

        def complete_json(self, system, user):
            payload = json.loads(user)
            with self.lock:
                self.active += 1
                self.max_active = max(self.max_active, self.active)
            try:
                time.sleep(0.2)
                scores = [
                    {
                        "id": window["id"],
                        "score": 50,
                        "reason": f"模拟理由 {window['id']}",
                    }
                    for window in payload["windows"]
                ]
                return {"scores": scores}, {
                    "prompt_tokens": 10,
                    "completion_tokens": 5,
                }
            finally:
                with self.lock:
                    self.active -= 1

    provider = SlowProvider()
    result = coarse_job(
        transcribed_job,
        provider,
        window_seconds=4,
        overlap_seconds=1.5,
        top=3,
        batch_size=1,
        workers=3,
    )

    assert provider.max_active >= 2
    assert result["window_count"] == 4
    assert result["candidate_count"] == 3
