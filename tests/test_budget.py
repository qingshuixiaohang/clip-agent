import json


def test_translate_stops_when_budget_is_used(run_cli, transcribed_job, fake_llm):
    state_path = transcribed_job / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["budget"]["spent_usd"] = state["budget"]["limit_usd"]
    state_path.write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    result = run_cli(
        "translate",
        transcribed_job,
        "--start",
        "0",
        "--end",
        "10",
        "--llm-base-url",
        f"http://127.0.0.1:{fake_llm.server_address[1]}/v1",
        "--llm-model",
        "fake-llm",
        "--json",
    )

    assert result.returncode == 1
    assert "预算" in result.stderr
    assert fake_llm.calls == []


def test_budget_pauses_at_80_percent_until_approved(
    run_cli, transcribed_job, fake_llm
):
    state_path = transcribed_job / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["budget"]["spent_usd"] = state["budget"]["limit_usd"] * 0.8
    state_path.write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    result = run_cli(
        "translate",
        transcribed_job,
        "--start",
        "0",
        "--end",
        "10",
        "--llm-base-url",
        f"http://127.0.0.1:{fake_llm.server_address[1]}/v1",
        "--llm-model",
        "fake-llm",
        "--json",
    )

    assert result.returncode == 1
    assert "80%" in result.stderr
    assert fake_llm.calls == []

    approved = run_cli(
        "budget", transcribed_job, "--approve-over-80", "--json"
    )
    assert approved.returncode == 0, approved.stderr
    assert json.loads(approved.stdout)["over_80_approved"] is True

    retry = run_cli(
        "translate",
        transcribed_job,
        "--start",
        "0",
        "--end",
        "10",
        "--llm-base-url",
        f"http://127.0.0.1:{fake_llm.server_address[1]}/v1",
        "--llm-model",
        "fake-llm",
        "--json",
    )
    assert retry.returncode == 0, retry.stderr
