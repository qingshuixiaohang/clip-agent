import json
import shutil
import subprocess
import time

import pytest


def _frames(run_cli, job_dir, *extra):
    return run_cli(
        "frames",
        job_dir,
        "--start",
        "1",
        "--end",
        "5",
        "--count",
        "4",
        "--width",
        "320",
        "--json",
        *extra,
    )


def test_frames_extracts_evenly_spaced_images(run_cli, transcribed_job):
    result = _frames(run_cli, transcribed_job)

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["reused"] is False
    assert payload["frame_count"] == 4

    manifest = json.loads(
        (transcribed_job / payload["manifest"]).read_text(encoding="utf-8")
    )
    frames = manifest["frames"]
    assert [frame["index"] for frame in frames] == [0, 1, 2, 3]
    assert frames[0]["time"] == pytest.approx(1.5)
    assert frames[3]["time"] == pytest.approx(4.5)

    for frame in frames:
        path = transcribed_job / frame["path"]
        assert path.is_file()
        assert path.stat().st_size > 0

    ffprobe = shutil.which("ffprobe")
    probe = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height",
            "-of",
            "json",
            str(transcribed_job / frames[0]["path"]),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    info = json.loads(probe.stdout)["streams"][0]
    assert info["width"] == 320
    assert info["height"] == 240

    state = json.loads(
        (transcribed_job / "state.json").read_text(encoding="utf-8")
    )
    assert state["steps"]["frames"]["status"] == "done"


def test_frames_rerun_reuses_manifest(run_cli, transcribed_job):
    first = _frames(run_cli, transcribed_job)
    assert first.returncode == 0, first.stderr
    manifest_path = transcribed_job / json.loads(first.stdout)["manifest"]
    manifest_mtime = manifest_path.stat().st_mtime_ns

    time.sleep(1.1)
    second = _frames(run_cli, transcribed_job)

    assert second.returncode == 0, second.stderr
    assert json.loads(second.stdout)["reused"] is True
    assert manifest_path.stat().st_mtime_ns == manifest_mtime


def test_frames_rejects_invalid_count(run_cli, transcribed_job):
    result = run_cli(
        "frames",
        transcribed_job,
        "--start",
        "1",
        "--end",
        "5",
        "--count",
        "0",
    )

    assert result.returncode == 1
    assert "帧数" in result.stderr
