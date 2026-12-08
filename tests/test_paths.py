import json
import shutil
from pathlib import Path


def test_run_handles_chinese_and_spaces_in_path(run_cli, tiny_video, tmp_path):
    folder = tmp_path / "测试 素材"
    folder.mkdir()
    video = folder / "鸣潮 直播 01.mp4"
    shutil.copy2(tiny_video, video)

    jobs_dir = tmp_path / "jobs"
    result = run_cli("run", video, "--jobs-dir", jobs_dir, "--json")

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["reused"] is False

    job_dir = Path(payload["job_dir"])
    assert job_dir.is_dir()
    job = json.loads((job_dir / "job.json").read_text(encoding="utf-8"))
    assert job["input"]["path"] == str(video.resolve())
