import json
import os
from pathlib import Path


def test_changed_video_creates_a_new_job(run_cli, tiny_video, tmp_path):
    jobs_dir = tmp_path / "jobs"

    first = run_cli("run", tiny_video, "--jobs-dir", jobs_dir, "--json")
    assert first.returncode == 0, first.stderr
    first_payload = json.loads(first.stdout)

    stat = tiny_video.stat()
    os.utime(tiny_video, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))

    second = run_cli("run", tiny_video, "--jobs-dir", jobs_dir, "--json")
    assert second.returncode == 0, second.stderr
    second_payload = json.loads(second.stdout)

    assert second_payload["reused"] is False
    assert second_payload["job_dir"] != first_payload["job_dir"]
    assert len([p for p in jobs_dir.iterdir() if p.is_dir()]) == 2


def test_same_video_at_a_different_path_gets_its_own_job(run_cli, tiny_video, tmp_path):
    copied = tmp_path / "copy.mp4"
    copied.write_bytes(tiny_video.read_bytes())

    jobs_dir = tmp_path / "jobs"
    first = run_cli("run", tiny_video, "--jobs-dir", jobs_dir, "--json")
    second = run_cli("run", copied, "--jobs-dir", jobs_dir, "--json")

    assert first.returncode == 0, first.stderr
    assert second.returncode == 0, second.stderr
    first_payload = json.loads(first.stdout)
    second_payload = json.loads(second.stdout)
    assert first_payload["job_dir"] != second_payload["job_dir"]
    assert Path(second_payload["job_dir"]).is_dir()
