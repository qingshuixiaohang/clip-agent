import json


def test_non_video_file_records_failure(run_cli, tmp_path):
    bad = tmp_path / "not-a-video.mp4"
    bad.write_text("hello", encoding="utf-8")
    jobs_dir = tmp_path / "jobs"

    result = run_cli("run", bad, "--jobs-dir", jobs_dir)

    assert result.returncode == 1
    assert "读取视频信息失败" in result.stderr
    job_dirs = [p for p in jobs_dir.iterdir() if p.is_dir()]
    assert len(job_dirs) == 1
    state = json.loads((job_dirs[0] / "state.json").read_text(encoding="utf-8"))
    probe = state["steps"]["probe"]
    assert probe["status"] == "failed"
    assert probe["error"]


def test_missing_video_fails_without_creating_job(run_cli, tmp_path):
    jobs_dir = tmp_path / "jobs"

    result = run_cli("run", tmp_path / "missing.mp4", "--jobs-dir", jobs_dir)

    assert result.returncode == 1
    assert "找不到视频文件" in result.stderr
    assert not jobs_dir.exists()
