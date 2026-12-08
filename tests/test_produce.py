import json


def _select(run_cli, job_dir):
    result = run_cli(
        "select",
        job_dir,
        "--start",
        "0",
        "--end",
        "10",
        "--title",
        "完整的一小段",
        "--reason",
        "开头到结尾能独立看懂，适合做测试。",
        "--evidence",
        "00:00:04.400 模拟转写证据",
        "--json",
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _produce(run_cli, job_dir, fake_llm, *extra):
    return run_cli(
        "produce",
        job_dir,
        "--llm-base-url",
        f"http://127.0.0.1:{fake_llm.server_address[1]}/v1",
        "--llm-model",
        "fake-llm",
        "--json",
        *extra,
    )


def test_produce_builds_clip_and_report(
    run_cli, transcribed_job, fake_llm
):
    _select(run_cli, transcribed_job)

    result = _produce(run_cli, transcribed_job, fake_llm)

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["reused"] is False
    assert payload["check"]["ok"] is True
    assert (transcribed_job / payload["output"]).is_file()

    report = json.loads(
        (transcribed_job / payload["report_json"]).read_text(encoding="utf-8")
    )
    assert report["selection"]["title"] == "完整的一小段"
    assert report["lines"]
    assert all(line["zh"].startswith("译:") for line in report["lines"])
    assert report["check"]["ok"] is True

    markdown = (transcribed_job / payload["report_md"]).read_text(
        encoding="utf-8"
    )
    assert "# 完整的一小段" in markdown
    assert "## 双语字幕" in markdown
    assert "## 自检明细" in markdown
    assert "## 候选对比" in markdown
    assert "## 运行信息" in markdown
    assert "## 审核" in markdown
    assert "- [ ] 通过" in markdown

    state = json.loads(
        (transcribed_job / "state.json").read_text(encoding="utf-8")
    )
    assert state["steps"]["produce"]["status"] == "done"
    assert state["steps"]["translate"]["status"] == "done"
    assert state["steps"]["render"]["status"] == "done"
    assert state["steps"]["check"]["status"] == "done"


def test_produce_rerun_reuses_steps(run_cli, transcribed_job, fake_llm):
    _select(run_cli, transcribed_job)
    first = _produce(run_cli, transcribed_job, fake_llm)
    assert first.returncode == 0, first.stderr

    second = _produce(run_cli, transcribed_job, fake_llm)

    assert second.returncode == 0, second.stderr
    assert json.loads(second.stdout)["reused"] is True


def test_produce_requires_selection(run_cli, transcribed_job, fake_llm):
    result = _produce(run_cli, transcribed_job, fake_llm)

    assert result.returncode == 1
    assert "选片" in result.stderr


def test_produce_stops_before_render_when_subtitles_exceed_cps(
    run_cli, transcribed_job, fake_llm
):
    _select(run_cli, transcribed_job)

    result = _produce(
        run_cli, transcribed_job, fake_llm, "--max-cps", "1"
    )

    assert result.returncode == 1
    assert "语速" in result.stderr
    clips = list((transcribed_job / "artifacts" / "clips").glob("*/clip.mp4"))
    assert clips == []

    state = json.loads(
        (transcribed_job / "state.json").read_text(encoding="utf-8")
    )
    assert state["steps"]["produce"]["status"] == "failed"
    assert state["steps"].get("render", {}).get("status") != "done"
