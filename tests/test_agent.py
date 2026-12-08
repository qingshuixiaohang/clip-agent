import json
import sys
from pathlib import Path

import pytest

from clipkit.agent import _parse_claude_output


FAKE_SELECT = """
import json
import os
import subprocess
import sys

job = os.environ["CLIPKIT_JOB_DIR"]
result = subprocess.run(
    [
        sys.executable,
        "-m",
        "clipkit",
        "select",
        job,
        "--start",
        "0",
        "--end",
        "10",
        "--title",
        "模拟选片",
        "--reason",
        "模拟理由，用来测试自动流程。",
        "--evidence",
        "00:00:04.400 模拟转写证据",
        "--json",
    ],
    capture_output=True,
    text=True,
    env=os.environ,
)
if result.returncode != 0:
    sys.stderr.write(result.stdout)
    sys.stderr.write(result.stderr)
    sys.exit(result.returncode)
print(
    json.dumps(
        {
            "result": "选好了",
            "session_id": "fake-session",
            "total_cost_usd": 0.01,
            "usage": {
                "input_tokens": 1000,
                "cache_read_input_tokens": 2000,
                "output_tokens": 500,
            },
        },
        ensure_ascii=False,
    )
)
"""

FAKE_NO_SELECT = """
import json
print(json.dumps({"result": "我什么都没选", "session_id": "fake-session"}))
"""

FAKE_SELECT_THEN_RETRY = """
import json
import os
import subprocess
import sys
from pathlib import Path

counter = Path(os.environ["CLIPKIT_TEST_COUNTER"])
attempt = int(counter.read_text()) if counter.is_file() else 0
counter.write_text(str(attempt + 1))
start, end = ("10", "20") if attempt == 0 else ("0", "10")
job = os.environ["CLIPKIT_JOB_DIR"]
result = subprocess.run(
    [
        sys.executable,
        "-m",
        "clipkit",
        "select",
        job,
        "--start",
        start,
        "--end",
        end,
        "--title",
        "第一版" if attempt == 0 else "重选版",
        "--reason",
        "模拟理由，用来测试自检失败后的重选。",
        "--evidence",
        "00:00:04.400 模拟转写证据",
        "--json",
    ],
    capture_output=True,
    text=True,
    env=os.environ,
)
if result.returncode != 0:
    sys.stderr.write(result.stdout)
    sys.stderr.write(result.stderr)
    sys.exit(result.returncode)
print(
    json.dumps(
        {
            "result": "选好了",
            "session_id": f"fake-session-{attempt + 1}",
            "total_cost_usd": 0.01,
        },
        ensure_ascii=False,
    )
)
"""


def _env(fake_asr, fake_llm):
    return {
        "CLIPKIT_ASR_BASE_URL": (
            f"http://127.0.0.1:{fake_asr.server_address[1]}/v1"
        ),
        "CLIPKIT_ASR_MODEL": "fake-asr",
        "CLIPKIT_LLM_BASE_URL": (
            f"http://127.0.0.1:{fake_llm.server_address[1]}/v1"
        ),
        "CLIPKIT_LLM_MODEL": "fake-llm",
    }


def _fake_command(tmp_path, source):
    script = tmp_path / "fake_claude.py"
    script.write_text(source, encoding="utf-8")
    return f'"{sys.executable}" "{script}"'


def test_agent_runs_claude_and_produces(
    run_cli, transcribed_job, silent_video, fake_asr, fake_llm, tmp_path
):
    command = _fake_command(tmp_path, FAKE_SELECT)

    result = run_cli(
        "agent",
        silent_video,
        "--jobs-dir",
        transcribed_job.parent,
        "--claude-command",
        command,
        "--model",
        "fake-model",
        "--json",
        env_extra=_env(fake_asr, fake_llm),
    )

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["agent"]["session_id"] == "fake-session"
    assert payload["cost_usd"] >= 0.01
    assert (transcribed_job / payload["output"]).is_file()
    assert (transcribed_job / payload["record"]).is_file()
    assert (transcribed_job / payload["report_md"]).is_file()

    state = json.loads(
        (transcribed_job / "state.json").read_text(encoding="utf-8")
    )
    assert state["steps"]["agent"]["status"] == "done"
    assert state["steps"]["select"]["status"] == "done"
    assert state["steps"]["produce"]["status"] == "done"

    record = json.loads(
        (transcribed_job / payload["record"]).read_text(encoding="utf-8")
    )
    assert record["agent"]["session_id"] == "fake-session"
    assert record["selection"]["title"] == "模拟选片"


def test_parse_claude_output_uses_token_prices():
    raw = json.dumps(
        {
            "result": "选好了",
            "session_id": "fake-session",
            "total_cost_usd": 9.99,
            "usage": {
                "input_tokens": 1000,
                "cache_read_input_tokens": 2000,
                "output_tokens": 500,
            },
        }
    )

    info = _parse_claude_output(raw, price_in=1.0, price_out=2.0)

    assert info["cost_usd"] == pytest.approx(0.004)
    assert info["reported_cost_usd"] == pytest.approx(9.99)


def test_parse_claude_output_falls_back_to_reported_cost():
    raw = json.dumps(
        {
            "result": "选好了",
            "total_cost_usd": 9.99,
            "usage": {"input_tokens": 1000, "output_tokens": 500},
        }
    )

    info = _parse_claude_output(raw)

    assert info["cost_usd"] == pytest.approx(9.99)


def test_agent_charges_token_prices_not_reported_cost(
    run_cli,
    transcribed_job,
    silent_video,
    fake_asr,
    fake_llm,
    tmp_path,
):
    command = _fake_command(tmp_path, FAKE_SELECT)

    result = run_cli(
        "agent",
        silent_video,
        "--jobs-dir",
        transcribed_job.parent,
        "--claude-command",
        command,
        "--model",
        "fake-model",
        "--agent-price-per-1m-input-usd",
        "1",
        "--agent-price-per-1m-output-usd",
        "2",
        "--json",
        env_extra=_env(fake_asr, fake_llm),
    )

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["agent"]["cost_usd"] == pytest.approx(0.004)
    record = json.loads(
        (transcribed_job / payload["record"]).read_text(encoding="utf-8")
    )
    attempt = record["agent"]["attempts"][0]
    assert attempt["cost_usd"] == pytest.approx(0.004)
    assert attempt["reported_cost_usd"] == pytest.approx(0.01)


@pytest.mark.parametrize("usage", [None, {"input_tokens": "not-a-count", "output_tokens": 20}])
def test_priced_legacy_agent_without_usable_receipt_does_not_book_proxy_estimate(
    run_cli, transcribed_job, silent_video, fake_asr, fake_llm, tmp_path, usage,
):
    reply = {"result": "failed", "is_error": True, "total_cost_usd": 9.99, "usage": usage}
    command = _fake_command(tmp_path, f"import json\nprint(json.dumps({reply!r}))\nraise SystemExit(1)\n")
    result = run_cli(
        "agent", silent_video, "--jobs-dir", transcribed_job.parent, "--claude-command", command,
        "--agent-price-per-1m-input-usd", "1000", "--agent-price-per-1m-output-usd", "10",
        "--asr-price-per-hour-usd", "0", "--llm-price-per-1m-input-usd", "0",
        "--llm-price-per-1m-output-usd", "0", "--json", env_extra=_env(fake_asr, fake_llm),
    )
    assert result.returncode == 1, result.stderr
    payload = json.loads(result.stdout)
    assert payload["cost_usd"] == 0.0
    assert payload["agent"]["usage_incomplete"] is True
    assert json.loads(run_cli("state", transcribed_job).stdout)["budget"]["spent_usd"] == 0.0


def test_repeated_failed_legacy_agent_attempts_keep_the_video_ledger(
    run_cli, transcribed_job, silent_video, fake_asr, fake_llm, tmp_path,
):
    counter = tmp_path / "billed-attempts.txt"
    command = _fake_command(tmp_path, """
import json
import os
from pathlib import Path

counter = Path(os.environ["CLIPKIT_TEST_COUNTER"])
previous = counter.read_text() if counter.exists() else ""
usage = [2380, 30][len(previous)]
counter.write_text(previous + "+")
print(json.dumps({"is_error": True, "usage": {"input_tokens": usage, "output_tokens": 0},
                  "total_cost_usd": 9.99, "result": "scripted failure"}))
raise SystemExit(1)
""")
    env = {**_env(fake_asr, fake_llm), "CLIPKIT_TEST_COUNTER": str(counter), "CLIPKIT_ALLOW_OVER_80": "0"}

    def attempt():
        return run_cli(
            "agent", silent_video, "--jobs-dir", transcribed_job.parent, "--claude-command", command,
            "--agent-price-per-1m-input-usd", "1000", "--agent-price-per-1m-output-usd", "0",
            "--asr-price-per-hour-usd", "0", "--llm-price-per-1m-input-usd", "0",
            "--llm-price-per-1m-output-usd", "0", "--json", env_extra=env,
        )

    for expected in (2.38, 2.41):
        result = attempt()
        assert result.returncode == 1, result.stderr
        payload = json.loads(result.stdout)
        assert not payload["ok"] and payload["cost_usd"] == expected, payload
        ledger = json.loads(run_cli("state", transcribed_job).stdout)
        assert ledger["budget"]["spent_usd"] == ledger["steps"]["agent"]["cost_usd"] == expected

    refused = attempt()
    assert refused.returncode == 1 and "80%" in (refused.stdout + refused.stderr)
    assert counter.read_text() == "++"
    ledger = json.loads(run_cli("state", transcribed_job).stdout)
    assert ledger["budget"]["spent_usd"] == ledger["steps"]["agent"]["cost_usd"] == 2.41


def test_agent_retries_once_after_failed_check(
    run_cli,
    partly_silent_video,
    fake_asr,
    fake_llm,
    tmp_path,
):
    fake_asr.segments_every = 2.0
    jobs_dir = tmp_path / "jobs"
    counter = tmp_path / "agent-counter.txt"
    command = _fake_command(tmp_path, FAKE_SELECT_THEN_RETRY)
    env_extra = _env(fake_asr, fake_llm)
    env_extra["CLIPKIT_TEST_COUNTER"] = str(counter)

    result = run_cli(
        "agent",
        partly_silent_video,
        "--jobs-dir",
        jobs_dir,
        "--claude-command",
        command,
        "--model",
        "fake-model",
        "--json",
        env_extra=env_extra,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["agent"]["attempts"] == 2
    assert payload["cost_usd"] >= 0.02
    assert counter.read_text(encoding="utf-8") == "2"
    assert payload["selection"]["title"] == "重选版"
    assert payload["selection"]["start"] == 0

    job_dir = Path(payload["job_dir"])
    record = json.loads(
        (job_dir / payload["record"]).read_text(encoding="utf-8")
    )
    assert len(record["agent"]["attempts"]) == 2
    assert record["agent"]["cost_usd"] >= 0.02
    assert record["agent"]["attempts"][0]["session_id"] == "fake-session-1"
    assert record["agent"]["attempts"][1]["session_id"] == "fake-session-2"
    assert (job_dir / record["agent"]["attempts"][0]["logs"]["prompt"]).is_file()
    assert (job_dir / record["agent"]["attempts"][1]["logs"]["prompt"]).is_file()

    state = json.loads(
        (job_dir / "state.json").read_text(encoding="utf-8")
    )
    assert state["steps"]["agent"]["status"] == "done"
    assert state["steps"]["agent"]["summary"]["attempts"] == 2


def test_legacy_agent_timeout_still_records_the_receipt_it_already_read(
    run_cli, transcribed_job, silent_video, fake_asr, fake_llm, tmp_path,
):
    command = _fake_command(tmp_path, """
import json, time
print(json.dumps({"usage": {"input_tokens": 20, "output_tokens": 10}, "total_cost_usd": 9.99}), flush=True)
time.sleep(20)
""")
    result = run_cli(
        "agent", silent_video, "--jobs-dir", transcribed_job.parent, "--claude-command", command,
        "--agent-price-per-1m-input-usd", "1000", "--agent-price-per-1m-output-usd", "1000",
        "--timeout", "2", "--json", env_extra=_env(fake_asr, fake_llm),
    )
    assert result.returncode == 1, result.stderr
    payload = json.loads(result.stdout)
    assert "已终止" in payload["error"] and payload["agent"]["cost_usd"] == 0.03
    assert payload["agent"]["usage_incomplete"] is False


def test_agent_fails_when_no_selection(
    run_cli, transcribed_job, silent_video, fake_asr, fake_llm, tmp_path
):
    command = _fake_command(tmp_path, FAKE_NO_SELECT)

    result = run_cli(
        "agent",
        silent_video,
        "--jobs-dir",
        transcribed_job.parent,
        "--claude-command",
        command,
        "--json",
        env_extra=_env(fake_asr, fake_llm),
    )

    assert result.returncode == 1
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert "clipkit select" in payload["error"]
    assert (transcribed_job / payload["record"]).is_file()
