import json
import subprocess
import time


def _render_payload(run_cli, job_dir):
    result = run_cli("render", job_dir, "--json")
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_check_passes_for_good_clip(run_cli, rendered_job):
    result = run_cli("check", rendered_job, "--json")

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["failed_checks"] == []
    assert payload["reused"] is False
    names = [item["name"] for item in payload["checks"]]
    assert "duration" in names
    assert "audio_level" in names
    assert "black_frames" in names
    assert "subtitle_limits" in names

    report_path = rendered_job / payload["report"]
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["ok"] is True

    state = json.loads(
        (rendered_job / "state.json").read_text(encoding="utf-8")
    )
    assert state["steps"]["check"]["status"] == "done"


def test_check_rerun_reuses_report(run_cli, rendered_job):
    first = run_cli("check", rendered_job, "--json")
    assert first.returncode == 0, first.stderr
    report_path = rendered_job / json.loads(first.stdout)["report"]
    report_mtime = report_path.stat().st_mtime_ns

    time.sleep(1.1)
    second = run_cli("check", rendered_job, "--json")

    assert second.returncode == 0, second.stderr
    assert json.loads(second.stdout)["reused"] is True
    assert report_path.stat().st_mtime_ns == report_mtime


def test_check_detects_black_silent_output(run_cli, rendered_job):
    payload = _render_payload(run_cli, rendered_job)
    output = rendered_job / payload["output"]

    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=320x240:r=30:d=10",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=channel_layout=stereo:sample_rate=44100",
            "-t",
            "10",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(output),
        ],
        check=True,
    )

    result = run_cli("check", rendered_job, "--json")

    assert result.returncode == 1
    checked = json.loads(result.stdout)
    assert checked["ok"] is False
    assert "black_frames" in checked["failed_checks"]
    assert "audio_level" in checked["failed_checks"]
    state = json.loads(
        (rendered_job / "state.json").read_text(encoding="utf-8")
    )
    assert state["steps"]["check"]["status"] == "failed"


def test_check_detects_corrupted_subtitle(run_cli, rendered_job):
    payload = _render_payload(run_cli, rendered_job)
    state = json.loads(
        (rendered_job / "state.json").read_text(encoding="utf-8")
    )
    subtitle_manifest = json.loads(
        (rendered_job / state["steps"]["subtitles"]["artifact"]).read_text(
            encoding="utf-8"
        )
    )
    ja_srt = rendered_job / subtitle_manifest["files"]["ja_srt"]
    text = ja_srt.read_text(encoding="utf-8")
    lines = text.splitlines()
    lines[2] = "长" * 24
    ja_srt.write_text("\n".join(lines) + "\n", encoding="utf-8")

    result = run_cli("check", rendered_job, "--json")

    assert result.returncode == 1
    checked = json.loads(result.stdout)
    assert "subtitle_limits" in checked["failed_checks"]


def test_check_requires_render(run_cli, transcribed_job):
    result = run_cli("check", transcribed_job, "--json")

    assert result.returncode == 1
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert "pipeline" in payload["failed_checks"]
