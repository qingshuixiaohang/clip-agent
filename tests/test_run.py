import json
from pathlib import Path


def test_run_creates_job_folder_and_probes_video(run_cli, tiny_video, tmp_path):
    jobs_dir = tmp_path / "jobs"

    result = run_cli("run", tiny_video, "--jobs-dir", jobs_dir, "--json")

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["reused"] is False

    job_dir = Path(payload["job_dir"])
    assert job_dir.is_dir()

    job = json.loads((job_dir / "job.json").read_text(encoding="utf-8"))
    assert job["input"]["path"] == str(tiny_video.resolve())
    assert job["input"]["size_bytes"] == tiny_video.stat().st_size

    state = json.loads((job_dir / "state.json").read_text(encoding="utf-8"))
    probe = state["steps"]["probe"]
    assert probe["status"] == "done"
    assert probe["summary"]["width"] == 320
    assert probe["summary"]["height"] == 240
    assert abs(probe["summary"]["duration_seconds"] - 2.0) < 0.2
    assert probe["summary"]["fps"] == 30.0
    assert "aac" in probe["summary"]["audio_codecs"]
    assert (job_dir / probe["artifact"]).is_file()
