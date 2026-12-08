import json


def _select(run_cli, job_dir, *extra):
    return run_cli(
        "select",
        job_dir,
        "--title",
        "测试片段",
        "--reason",
        "这一段前因后果完整，适合独立观看。",
        "--evidence",
        "00:00:04.400 模拟转写证据",
        "--json",
        *extra,
    )


def test_select_records_choice(run_cli, transcribed_job):
    result = _select(run_cli, transcribed_job, "--start", "0", "--end", "10")

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["reused"] is False
    assert payload["start"] == 0
    assert payload["end"] == 10
    assert payload["title"] == "测试片段"

    selection = json.loads(
        (transcribed_job / payload["selection"]).read_text(encoding="utf-8")
    )
    assert selection["reason"].startswith("这一段")
    assert selection["evidence"] == ["00:00:04.400 模拟转写证据"]
    assert selection["line_count"] >= 1

    state = json.loads(
        (transcribed_job / "state.json").read_text(encoding="utf-8")
    )
    assert state["steps"]["select"]["status"] == "done"


def test_select_rerun_reuses_selection(run_cli, transcribed_job):
    first = _select(run_cli, transcribed_job, "--start", "0", "--end", "10")
    assert first.returncode == 0, first.stderr
    payload = json.loads(first.stdout)

    second = _select(run_cli, transcribed_job, "--start", "0", "--end", "10")

    assert second.returncode == 0, second.stderr
    assert json.loads(second.stdout)["reused"] is True
    assert json.loads(second.stdout)["selection"] == payload["selection"]


def test_select_requires_evidence(run_cli, transcribed_job):
    result = run_cli(
        "select",
        transcribed_job,
        "--start",
        "0",
        "--end",
        "10",
        "--title",
        "标题",
        "--reason",
        "理由",
    )

    assert result.returncode == 1
    assert "证据" in result.stderr


def test_select_rejects_short_clip(run_cli, transcribed_job):
    result = _select(run_cli, transcribed_job, "--start", "0", "--end", "5")

    assert result.returncode == 1
    assert "短于下限" in result.stderr


def test_select_rejects_unknown_candidate(
    run_cli, transcribed_job, fake_llm
):
    coarse = run_cli(
        "coarse",
        transcribed_job,
        "--llm-base-url",
        f"http://127.0.0.1:{fake_llm.server_address[1]}/v1",
        "--llm-model",
        "fake-llm",
        "--json",
    )
    assert coarse.returncode == 0, coarse.stderr

    result = _select(
        run_cli,
        transcribed_job,
        "--start",
        "0",
        "--end",
        "10",
        "--candidate",
        "c999",
    )

    assert result.returncode == 1
    assert "c999" in result.stderr


def test_select_snaps_boundaries_off_mid_sentence(run_cli, transcribed_job):
    (transcribed_job / "artifacts" / "transcript.json").write_text(
        json.dumps(
            {
                "duration_seconds": 10,
                "segments": [
                    {"start": 1.0, "end": 2.0, "text": "一句"},
                    {"start": 5.0, "end": 6.5, "text": "两句"},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    result = _select(
        run_cli,
        transcribed_job,
        "--start",
        "1.5",
        "--end",
        "5.5",
        "--min-seconds",
        "2",
    )

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["boundaries_adjusted"] is True
    assert payload["requested_start"] == 1.5
    assert payload["start"] == 0.8
    assert payload["end"] == 6.7


def test_select_none_records_rejection(run_cli, transcribed_job, fake_llm):
    result = run_cli(
        "select",
        transcribed_job,
        "--none",
        "--reason",
        "整场都是重复跑图，没有能独立成段的情节。",
        "--evidence",
        "00:00:04.400 模拟转写里只有报点",
        "--json",
    )

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["none"] is True
    assert payload["reason"].startswith("整场都是重复跑图")

    selection = json.loads(
        (transcribed_job / payload["selection"]).read_text(encoding="utf-8")
    )
    assert selection["none"] is True
    assert selection["evidence"] == ["00:00:04.400 模拟转写里只有报点"]

    produced = run_cli(
        "produce",
        transcribed_job,
        "--llm-base-url",
        f"http://127.0.0.1:{fake_llm.server_address[1]}/v1",
        "--llm-model",
        "fake-llm",
        "--json",
    )
    assert produced.returncode == 1
    assert "整场不剪" in produced.stderr


def test_select_none_rejects_range_arguments(run_cli, transcribed_job):
    result = run_cli(
        "select",
        transcribed_job,
        "--none",
        "--start",
        "0",
        "--end",
        "10",
        "--reason",
        "不算",
        "--evidence",
        "证据",
    )

    assert result.returncode == 1
    assert "--none" in result.stderr


def test_select_requires_range_without_none(run_cli, transcribed_job):
    result = run_cli(
        "select",
        transcribed_job,
        "--reason",
        "理由",
        "--evidence",
        "证据",
    )

    assert result.returncode == 1
    assert "--start" in result.stderr


def test_select_requires_transcript(run_cli, tiny_video, tmp_path):
    jobs_dir = tmp_path / "jobs"
    run = run_cli("run", tiny_video, "--jobs-dir", jobs_dir, "--json")
    assert run.returncode == 0, run.stderr
    job_dir = json.loads(run.stdout)["job_dir"]

    result = _select(run_cli, job_dir, "--start", "0", "--end", "2")

    assert result.returncode == 1
    assert "prepare" in result.stderr
