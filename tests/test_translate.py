import json
import time


def _translate(run_cli, job_dir, fake_llm, *extra):
    return run_cli(
        "translate",
        job_dir,
        "--start",
        "0",
        "--end",
        "10",
        "--context-seconds",
        "1",
        "--llm-base-url",
        f"http://127.0.0.1:{fake_llm.server_address[1]}/v1",
        "--llm-model",
        "fake-llm",
        "--json",
        *extra,
    )


def test_translate_produces_bilingual_lines(run_cli, transcribed_job, fake_llm):
    result = _translate(run_cli, transcribed_job, fake_llm)

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["reused"] is False
    assert payload["line_count"] >= 1
    assert payload["glossary_count"] == 2

    artifact_path = transcribed_job / payload["artifact"]
    artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
    lines = artifact["lines"]
    assert len(lines) == payload["line_count"]
    assert [line["index"] for line in lines] == list(range(len(lines)))
    for line in lines:
        assert line["ja"]
        assert line["zh"] == "译:" + line["ja"]
        assert line["end"] > line["start"]

    assert [term["source"] for term in artifact["glossary"]] == [
        "鸣潮",
        "漂泊者",
    ]

    state = json.loads(
        (transcribed_job / "state.json").read_text(encoding="utf-8")
    )
    assert state["steps"]["translate"]["status"] == "done"
    assert [call["task"] for call in fake_llm.calls] == ["glossary", "translate"]


def test_translate_rerun_reuses_artifact(run_cli, transcribed_job, fake_llm):
    first = _translate(run_cli, transcribed_job, fake_llm)
    assert first.returncode == 0, first.stderr
    artifact_path = transcribed_job / json.loads(first.stdout)["artifact"]
    artifact_mtime = artifact_path.stat().st_mtime_ns
    calls = len(fake_llm.calls)

    time.sleep(1.1)
    second = _translate(run_cli, transcribed_job, fake_llm)

    assert second.returncode == 0, second.stderr
    assert json.loads(second.stdout)["reused"] is True
    assert len(fake_llm.calls) == calls
    assert artifact_path.stat().st_mtime_ns == artifact_mtime


def test_translate_resumes_after_model_failure(
    run_cli, transcribed_job, fake_llm
):
    fake_llm.fail_at = 1
    first = _translate(run_cli, transcribed_job, fake_llm)
    assert first.returncode == 1
    assert "500" in first.stderr

    state = json.loads(
        (transcribed_job / "state.json").read_text(encoding="utf-8")
    )
    assert state["steps"]["translate"]["status"] == "failed"

    fake_llm.fail_at = None
    second = _translate(run_cli, transcribed_job, fake_llm)
    assert second.returncode == 0, second.stderr
    assert json.loads(second.stdout)["reused"] is False
    assert [call["task"] for call in fake_llm.calls] == [
        "glossary",
        "glossary",
        "translate",
    ]


def test_translate_uses_edited_glossary(
    run_cli, transcribed_job, fake_llm
):
    first = _translate(run_cli, transcribed_job, fake_llm)
    assert first.returncode == 0, first.stderr
    glossary_path = transcribed_job / "artifacts" / "glossary.json"
    glossary = json.loads(glossary_path.read_text(encoding="utf-8"))
    assert glossary["terms"][0]["source"] == "鸣潮"
    glossary["terms"][0]["target"] = "用户改的译名"
    glossary_path.write_text(
        json.dumps(glossary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    calls_before = len(fake_llm.calls)

    second = _translate(run_cli, transcribed_job, fake_llm)

    assert second.returncode == 0, second.stderr
    payload = json.loads(second.stdout)
    artifact = json.loads(
        (transcribed_job / payload["artifact"]).read_text(encoding="utf-8")
    )
    assert artifact["glossary"][0]["target"] == "用户改的译名"
    assert payload["glossary_path"] == "artifacts/glossary.json"
    assert [call["task"] for call in fake_llm.calls[calls_before:]] == [
        "translate"
    ]


def test_translate_rejects_empty_range(run_cli, transcribed_job, fake_llm):
    result = run_cli(
        "translate",
        transcribed_job,
        "--start",
        "5",
        "--end",
        "5",
        "--llm-base-url",
        f"http://127.0.0.1:{fake_llm.server_address[1]}/v1",
    )

    assert result.returncode == 1
    assert "结束时间" in result.stderr
