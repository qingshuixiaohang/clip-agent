import json
from pathlib import Path


def test_state_command_prints_progress(run_cli, tiny_video, tmp_path):
    jobs_dir = tmp_path / "jobs"
    run = run_cli("run", tiny_video, "--jobs-dir", jobs_dir, "--json")
    assert run.returncode == 0, run.stderr
    payload = json.loads(run.stdout)
    job_dir = Path(payload["job_dir"])

    by_dir = run_cli("state", job_dir)
    assert by_dir.returncode == 0, by_dir.stderr
    state = json.loads(by_dir.stdout)
    assert state["job_id"] == job_dir.name
    assert state["steps"]["probe"]["status"] == "done"
    assert state["budget"]["limit_usd"] == 3.0

    by_id = run_cli("state", job_dir.name, "--jobs-dir", jobs_dir)
    assert by_id.returncode == 0, by_id.stderr
    assert json.loads(by_id.stdout) == state
