import json


def test_doctor_reports_core_environment(run_cli):
    result = run_cli("doctor", "--json")

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    names = [item["name"] for item in payload["checks"]]
    assert "ffmpeg" in names
    assert "ffprobe" in names
    assert "pysubs2" in names
    assert "python" in names
