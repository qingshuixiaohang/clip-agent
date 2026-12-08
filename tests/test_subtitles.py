import json
import re
import time

import pytest

from clipkit.jobio import write_json


def _parse_srt(text):
    events = []
    for block in re.split(r"\r?\n\r?\n", text.strip()):
        lines = block.splitlines()
        if len(lines) < 3:
            continue
        match = re.match(
            r"(\d+):(\d+):(\d+),(\d+) --> (\d+):(\d+):(\d+),(\d+)", lines[1]
        )
        assert match, lines[1]
        start = (
            int(match.group(1)) * 3600
            + int(match.group(2)) * 60
            + int(match.group(3))
            + int(match.group(4)) / 1000
        )
        end = (
            int(match.group(5)) * 3600
            + int(match.group(6)) * 60
            + int(match.group(7))
            + int(match.group(8)) / 1000
        )
        events.append({"start": start, "end": end, "lines": lines[2:]})
    return events


def test_subtitles_builds_ja_zh_and_bilingual_files(
    run_cli, translated_job
):
    result = run_cli("subtitles", translated_job, "--json")

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["reused"] is False
    assert payload["cps_violation_count"] == 0

    files = payload["files"]
    for path in files.values():
        assert (translated_job / path).is_file()

    manifest = json.loads(
        (translated_job / payload["manifest"]).read_text(encoding="utf-8")
    )
    assert manifest["limits"] == {
        "max_chars_per_line": 16,
        "max_lines": 2,
        "max_cps": 12.0,
    }
    assert manifest["font"]["name"] == "Microsoft YaHei"

    ja_events = _parse_srt(
        (translated_job / files["ja_srt"]).read_text(encoding="utf-8")
    )
    zh_events = _parse_srt(
        (translated_job / files["zh_srt"]).read_text(encoding="utf-8")
    )
    assert ja_events and zh_events
    for event in ja_events + zh_events:
        assert len(event["lines"]) <= 2
        for line in event["lines"]:
            assert len(line) <= 16
        chars = sum(len(line) for line in event["lines"])
        assert chars / max(0.001, event["end"] - event["start"]) <= 12.01

    ass = (translated_job / files["bilingual_ass"]).read_text(encoding="utf-8")
    assert "PlayResX: 320" in ass
    assert "PlayResY: 240" in ass
    assert "Style: ZH,Microsoft YaHei" in ass
    assert "Style: JA,Microsoft YaHei" in ass
    assert "译:chunk-0" in ass
    assert "chunk-0" in ass

    state = json.loads(
        (translated_job / "state.json").read_text(encoding="utf-8")
    )
    assert state["steps"]["subtitles"]["status"] == "done"


def test_subtitles_splits_long_lines_and_reports_cps(
    run_cli, transcribed_job
):
    translation = {
        "schema_version": 1,
        "start": 0,
        "end": 10,
        "lines": [
            {
                "index": 0,
                "start": 0.5,
                "end": 5.5,
                "ja": "あ" * 40,
                "zh": "中" * 40,
            },
            {
                "index": 1,
                "start": 5.5,
                "end": 9.5,
                "ja": "い",
                "zh": "文",
            },
        ],
    }
    translation_path = (
        transcribed_job / "artifacts" / "translate" / "manual" / "translation.json"
    )
    write_json(translation_path, translation)
    relative = translation_path.relative_to(transcribed_job).as_posix()

    result = run_cli(
        "subtitles", transcribed_job, "--translation", relative, "--json"
    )

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["event_count"] == {"ja": 3, "zh": 3}
    assert payload["cps_violation_count"] == 0

    manifest = json.loads(
        (transcribed_job / payload["manifest"]).read_text(encoding="utf-8")
    )
    assert manifest["max_cps_observed"] <= 12.0

    for name in ("ja_srt", "zh_srt"):
        events = _parse_srt(
            (transcribed_job / payload["files"][name]).read_text(
                encoding="utf-8"
            )
        )
        assert len(events) == 3
        for event in events:
            assert len(event["lines"]) <= 2
            assert all(len(line) <= 16 for line in event["lines"])


def test_subtitles_use_clip_relative_times(run_cli, transcribed_job):
    translation = {
        "schema_version": 1,
        "start": 100.0,
        "end": 110.0,
        "lines": [
            {
                "index": 0,
                "start": 100.2,
                "end": 100.96,
                "ja": "あんこちゃん。",
                "zh": "安子酱。",
            },
            {
                "index": 1,
                "start": 100.96,
                "end": 109.5,
                "ja": "この人知ってる？",
                "zh": "你认识这个人吗？",
            },
        ],
    }
    translation_path = (
        transcribed_job / "artifacts" / "translate" / "manual" / "translation.json"
    )
    write_json(translation_path, translation)
    relative = translation_path.relative_to(transcribed_job).as_posix()

    result = run_cli(
        "subtitles",
        transcribed_job,
        "--translation",
        relative,
        "--max-cps",
        "9",
        "--json",
    )

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["cps_violation_count"] == 0

    events = _parse_srt(
        (transcribed_job / payload["files"]["ja_srt"]).read_text(
            encoding="utf-8"
        )
    )
    assert events[0]["start"] == pytest.approx(0.2, abs=0.001)
    # 7 字按 9 字/秒需要 0.78 秒，允许轻微压到下一句开头补足。
    assert events[0]["end"] == pytest.approx(0.978, abs=0.002)
    assert events[1]["start"] == pytest.approx(0.96, abs=0.001)
    assert events[1]["end"] == pytest.approx(9.5, abs=0.001)


def test_subtitles_can_place_block_at_top(run_cli, translated_job):
    result = run_cli(
        "subtitles",
        translated_job,
        "--subtitle-position",
        "top",
        "--json",
    )

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert "-top/" in payload["manifest"]

    manifest = json.loads(
        (translated_job / payload["manifest"]).read_text(encoding="utf-8")
    )
    assert manifest["position"] == "top"

    ass = (translated_job / payload["files"]["bilingual_ass"]).read_text(
        encoding="utf-8"
    )
    zh_style = next(
        line for line in ass.splitlines() if line.startswith("Style: ZH,")
    )
    assert zh_style.split(",")[18] == "8"


def test_subtitles_rerun_reuses_files(run_cli, translated_job):
    first = run_cli("subtitles", translated_job, "--json")
    assert first.returncode == 0, first.stderr
    payload = json.loads(first.stdout)
    ass_path = translated_job / payload["files"]["bilingual_ass"]
    ass_mtime = ass_path.stat().st_mtime_ns

    time.sleep(1.1)
    second = run_cli("subtitles", translated_job, "--json")

    assert second.returncode == 0, second.stderr
    assert json.loads(second.stdout)["reused"] is True
    assert ass_path.stat().st_mtime_ns == ass_mtime


def test_render_burns_subtitles_and_reports_output(run_cli, subtitled_job):
    result = run_cli("render", subtitled_job, "--json")

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["reused"] is False
    assert payload["duration_seconds"] == pytest.approx(10.0, abs=0.5)
    assert payload["width"] == 320
    assert payload["height"] == 240
    assert payload["audio_codecs"]
    output = subtitled_job / payload["output"]
    assert output.is_file()
    assert output.stat().st_size > 0

    state = json.loads(
        (subtitled_job / "state.json").read_text(encoding="utf-8")
    )
    assert state["steps"]["render"]["status"] == "done"

    time.sleep(1.1)
    again = run_cli("render", subtitled_job, "--json")
    assert again.returncode == 0, again.stderr
    assert json.loads(again.stdout)["reused"] is True


def test_render_requires_subtitles(run_cli, transcribed_job):
    result = run_cli("render", transcribed_job)

    assert result.returncode == 1
    assert "字幕" in result.stderr
