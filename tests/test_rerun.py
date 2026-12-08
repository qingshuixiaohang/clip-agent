import json
import time
from pathlib import Path


def test_rerun_reuses_job_without_reprobing(run_cli, tiny_video, tmp_path):
    jobs_dir = tmp_path / "jobs"

    first = run_cli("run", tiny_video, "--jobs-dir", jobs_dir, "--json")
    assert first.returncode == 0, first.stderr
    first_payload = json.loads(first.stdout)
    job_dir = Path(first_payload["job_dir"])

    state_before = json.loads((job_dir / "state.json").read_text(encoding="utf-8"))
    artifact = job_dir / state_before["steps"]["probe"]["artifact"]
    mtime_before = artifact.stat().st_mtime_ns

    time.sleep(1.1)
    second = run_cli("run", tiny_video, "--jobs-dir", jobs_dir, "--json")

    assert second.returncode == 0, second.stderr
    second_payload = json.loads(second.stdout)
    assert second_payload["reused"] is True
    assert second_payload["job_dir"] == first_payload["job_dir"]

    state_after = json.loads((job_dir / "state.json").read_text(encoding="utf-8"))
    assert state_after == state_before
    assert artifact.stat().st_mtime_ns == mtime_before
