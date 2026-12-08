"""Offline trim acceptance through the local HTTP surface and real media."""

import json
import math
import struct
import subprocess
import time
import wave

import pytest

from clipkit.llm import ChatProvider
from clipkit.workbench import Workbench
from clipkit.workbench_fixtures import FIXTURE_LINK, FixtureAsr, FixtureChat, FixtureSource, fixture_select
from test_workbench import current, ffmpeg_available, finished, request, running, start


def post(port, path, payload, *, headers=None):
    return request(
        port, "POST", path, body=json.dumps(payload),
        headers={"Content-Type": "application/json", **(headers or {})},
    )


def wait_for(port, path, key, *pending_states):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        status, _, body = request(port, "GET", path)
        assert status == 200, body
        item = json.loads(body)[key]
        if item["status"] not in pending_states:
            return item
        time.sleep(0.02)
    pytest.fail(f"剪辑台操作未结束：{item}")


def prepare_original(port):
    status, _, body = post(port, "/api/source", {"link": FIXTURE_LINK})
    assert status == 202, body
    submitted = json.loads(body)["source"]
    source = wait_for(port, f"/api/source/{submitted['id']}", "source", "queued", "preparing")
    assert source["status"] == "ready", source
    return source


def test_original_is_seekable_without_ai_or_subtitle_preparation(tmp_path, ffmpeg_available):
    events = []

    class ObservedAsr(FixtureAsr):
        def transcribe(self, *args, **kwargs):
            events.append("transcribe")
            return super().transcribe(*args, **kwargs)

    class ObservedChat(FixtureChat):
        def complete_json(self, system, user):
            events.append(json.loads(user)["task"])
            return super().complete_json(system, user)

    workbench = Workbench(tmp_path / "runs", source=FixtureSource(), asr=ObservedAsr(),
                          llm=ObservedChat(), select=lambda _: events.append("select"))
    with running(workbench) as port:
        source = prepare_original(port)
        assert current(port) is None
        assert source["duration_seconds"] == 18
        url = source["preview_url"]
        status, headers, data = request(port, "HEAD", url)
        assert status == 200 and not data
        assert headers["Accept-Ranges"] == "bytes"
        assert headers.get_content_type() == "video/mp4"
        status, headers, data = request(port, "GET", url, headers={"Range": "bytes=0-31"})
        assert status == 206 and len(data) == 32
        assert headers["Content-Range"].startswith("bytes 0-31/")
        assert request(port, "GET", url, headers={"Origin": "https://foreign.invalid"})[0] == 403
    assert events == []


def export_range(port, source_id, start, end):
    return export_ranges(port, source_id, [{"start": start, "end": end}])


def export_ranges(port, source_id, ranges):
    status, _, body = post(port, "/api/trim", {"source_id": source_id, "source_ranges": ranges})
    assert status == 202, body.decode()
    edit = json.loads(body)["edit"]
    return wait_for(port, f"/api/trim/{edit['id']}", "edit", "queued", "running")


class MarkedSource(FixtureSource):
    """At 7s both color and the retained audio pitch change."""

    def acquire(self, source, destination):
        subprocess.run([
            "ffmpeg", "-nostdin", "-v", "error",
            "-f", "lavfi", "-i", "color=red:s=640x360:r=24:d=7",
            "-f", "lavfi", "-i", "sine=440:d=7",
            "-f", "lavfi", "-i", "color=blue:s=640x360:r=24:d=11",
            "-f", "lavfi", "-i", "sine=880:d=11",
            "-filter_complex", "[0:v][1:a][2:v][3:a]concat=n=2:v=1:a=1[v][a]",
            "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", "ultrafast",
            "-pix_fmt", "yuv420p", "-c:a", "aac", str(destination),
        ], check=True, capture_output=True)


class SplitSource(FixtureSource):
    """Red/440 Hz from 0–7, green/660 Hz from 7–10, blue/880 Hz from 10–18."""

    def acquire(self, source, destination):
        inputs = []
        for color, pitch, duration in [("red", 440, 7), ("lime", 660, 3), ("blue", 880, 8)]:
            inputs += ["-f", "lavfi", "-i", f"color={color}:s=640x360:r=24:d={duration}",
                       "-f", "lavfi", "-i", f"sine={pitch}:d={duration}"]
        subprocess.run([
            "ffmpeg", "-nostdin", "-v", "error", *inputs,
            "-filter_complex", "[0:v][1:a][2:v][3:a][4:v][5:a]concat=n=3:v=1:a=1[v][a]",
            "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", "ultrafast",
            "-pix_fmt", "yuv420p", "-c:a", "aac", str(destination),
        ], check=True, capture_output=True)


def ffmpeg_read(path, position, *args):
    return subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-ss", str(position), "-i", str(path),
        *args, "-",
    ], check=True, capture_output=True).stdout


def frame_at(path, position):
    frame = ffmpeg_read(path, position, "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24")
    assert len(frame) == 640 * 360 * 3
    return frame


def audio_pitch_at(path, position):
    pcm = ffmpeg_read(path, position, "-vn", "-t", "0.2", "-ac", "1", "-ar", "44100", "-f", "s16le")
    samples = [value for value, in struct.iter_unpack("<h", pcm)]
    assert len(samples) == 8820
    return sum(a <= 0 < b for a, b in zip(samples, samples[1:])) / 0.2


def bright_rows(frame, top, bottom):
    return sum(
        1 for offset in range(top * 640 * 3, bottom * 640 * 3, 3)
        if min(frame[offset:offset + 3]) > 190
    )


def test_original_only_exports_the_trimmed_audio_video_and_two_rebased_subtitles(
    tmp_path, ffmpeg_available,
):
    def no_selection(_):
        pytest.fail("manual export may not invoke selection")

    class TranslationOnly(FixtureChat):
        def complete_json(self, system, user):
            assert json.loads(user)["task"] in {"glossary", "translate"}
            return super().complete_json(system, user)

    workbench = Workbench(tmp_path / "runs", source=MarkedSource(), asr=FixtureAsr(),
                          llm=TranslationOnly(), select=no_selection)
    with running(workbench) as port:
        source = prepare_original(port)
        before = request(port, "GET", source["preview_url"])[2]
        edit = export_range(port, source["id"], 6.4, 12.8)
        assert edit["status"] == "completed", edit
        assert edit["source_id"] == source["id"]
        assert edit["source_ranges"] == [{"start": 6.4, "end": 12.8}]
        assert edit["preview_url"] != source["preview_url"]
        status, headers, saved = request(port, "GET", edit["download_url"])
        assert status == 200 and headers["Content-Disposition"].startswith("attachment;")
        assert request(port, "GET", edit["preview_url"])[2] == saved
        assert request(port, "GET", source["preview_url"])[2] == before
        assert current(port) is None

    output = tmp_path / "saved.mp4"
    output.write_bytes(saved)
    info = json.loads(subprocess.run([
        "ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(output),
    ], check=True, capture_output=True).stdout)
    assert {stream["codec_name"] for stream in info["streams"]} == {"h264", "aac"}
    assert float(info["format"]["duration"]) == pytest.approx(6.4, abs=0.06)
    before_cue = frame_at(output, 0.2)
    during_cue = frame_at(output, 1.1)
    # Relative to 6.4s the first retained cue (6.8s) appears at 0.4s, and
    # the red+440Hz to blue+880Hz transition (7s) appears at 0.6s.
    assert before_cue[0] > 200 and before_cue[2] < 20
    assert during_cue[0] < 20 and during_cue[2] > 200
    assert audio_pitch_at(output, 0.2) == pytest.approx(440, abs=10)
    assert audio_pitch_at(output, 1.1) == pytest.approx(880, abs=10)
    assert bright_rows(before_cue, 310, 360) == 0
    assert bright_rows(during_cue, 310, 328) > 10  # Japanese line
    assert bright_rows(during_cue, 333, 355) > 10  # Chinese line
    assert bright_rows(frame_at(output, 3.3), 310, 360) == 0  # between cues


def test_export_omits_the_middle_and_closes_the_gap_in_audio_video_and_both_subtitles(
    tmp_path, ffmpeg_available,
):
    submitted_seconds = []

    class RetainedAudioOnly(FixtureAsr):
        def transcribe(self, audio_path, *, language="ja"):
            with wave.open(str(audio_path), "rb") as audio:
                submitted_seconds.append(audio.getnframes() / audio.getframerate())
            return super().transcribe(audio_path, language=language)

    class RetainedLinesOnly(FixtureChat):
        def complete_json(self, system, user):
            payload = json.loads(user)
            assert payload["task"] in {"glossary", "translate"}
            assert "もう少し近づいてみよう。" not in user
            return super().complete_json(system, user)

    workbench = Workbench(tmp_path / "runs", source=SplitSource(), asr=RetainedAudioOnly(),
                          llm=RetainedLinesOnly(), select=lambda _: pytest.fail("unexpected select"))
    ranges = [{"start": 3.125, "end": 6.75}, {"start": 10, "end": 14.625}]
    with running(workbench) as port:
        source = prepare_original(port)
        before = request(port, "GET", source["preview_url"])[2]
        status, _, body = post(port, "/api/trim", {"source_id": source["id"], "source_ranges": ranges})
        assert status == 202, body.decode()
        edit = json.loads(body)["edit"]
        edit = wait_for(port, f"/api/trim/{edit['id']}", "edit", "queued", "running")
        assert edit["status"] == "completed", edit
        assert edit["source_ranges"] == ranges
        assert edit["duration_seconds"] == pytest.approx(8.25, abs=0.05)
        assert edit["preview_url"] != source["preview_url"]
        status, headers, saved = request(port, "GET", edit["download_url"])
        assert status == 200 and headers["Content-Disposition"].startswith("attachment;")
        assert request(port, "GET", source["preview_url"])[2] == before
        assert current(port) is None

    assert sorted(submitted_seconds) == pytest.approx([3.625, 4.625], abs=0.002)
    output = tmp_path / "cut.mp4"
    output.write_bytes(saved)
    colors = ffmpeg_read(output, 0, "-vf", "crop=2:2:0:0", "-fps_mode", "passthrough",
                         "-pix_fmt", "rgb24", "-f", "rawvideo")
    pixels = (colors[index:index + 3] for index in range(0, len(colors), 12))
    markers = {rgb.index(max(rgb)) for rgb in pixels}
    assert markers == {0, 2}  # Red and blue were retained; no green video frame.
    assert frame_at(output, 3.55)[0] > 200
    assert frame_at(output, 3.70)[2] > 200
    assert audio_pitch_at(output, 3.35) == pytest.approx(440, abs=10)
    assert audio_pitch_at(output, 3.67) == pytest.approx(880, abs=10)
    pcm = ffmpeg_read(output, 0, "-vn", "-ac", "1", "-ar", "44100", "-f", "s16le")
    samples = [sample for sample, in struct.iter_unpack("<h", pcm)]
    # Check every 100 ms for the discarded tone, not just the samples around the join.
    weights = [complex(math.cos(i * math.tau * 660 / 44100), math.sin(i * math.tau * 660 / 44100))
               for i in range(4410)]
    assert max(abs(sum(s * w for s, w in zip(samples[i:i + 4410], weights))) / 4410
               for i in range(0, len(samples), 4410)) < 250  # A retained tone peaks near 2,000.
    # Source cue 10.2–12.7 moves to 3.825–6.325 on BOTH subtitle rows.
    assert bright_rows(frame_at(output, 3.73), 310, 360) == 0
    later_cue = frame_at(output, 4.0)
    assert bright_rows(later_cue, 310, 328) > 10
    assert bright_rows(later_cue, 333, 355) > 10
    assert bright_rows(frame_at(output, 6.4), 310, 360) == 0


def test_subtitles_clipped_by_the_cut_do_not_linger_after_the_splice(tmp_path, ffmpeg_available):
    workbench = Workbench(tmp_path / "runs", source=SplitSource(), asr=FixtureAsr(),
                          llm=FixtureChat(), select=lambda _: pytest.fail("unexpected select"))
    with running(workbench) as port:
        source = prepare_original(port)
        edit = export_ranges(port, source["id"], [
            {"start": 3.125, "end": 3.55}, {"start": 10, "end": 12.8},
        ])
        assert edit["status"] == "completed", edit
        output = tmp_path / "clipped-cue.mp4"
        output.write_bytes(request(port, "GET", edit["download_url"])[2])

    assert bright_rows(frame_at(output, 0.34), 310, 328) > 10
    assert bright_rows(frame_at(output, 0.34), 333, 355) > 10
    # Early cue clipped at 0.425, later cue starts at 0.625: both must be absent in between.
    blue = frame_at(output, 0.50)
    assert blue[2] > 200 and bright_rows(blue, 310, 360) == 0
    assert bright_rows(frame_at(output, 0.72), 310, 328) > 10
    assert bright_rows(frame_at(output, 0.72), 333, 355) > 10


def test_ai_range_reopens_the_original_and_reuses_subtitles_without_overwriting_clips(
    tmp_path, ffmpeg_available,
):
    calls = []

    class OnceAsr(FixtureAsr):
        def transcribe(self, *args, **kwargs):
            calls.append("asr")
            return super().transcribe(*args, **kwargs)

    class OnceChat(FixtureChat):
        def complete_json(self, system, user):
            calls.append(json.loads(user)["task"])
            return super().complete_json(system, user)

    def select(job):
        calls.append("select")
        fixture_select(job)

    workbench = Workbench(tmp_path / "runs", source=MarkedSource(), asr=OnceAsr(),
                          llm=OnceChat(), select=select)
    with running(workbench) as port:
        assert start(port, FIXTURE_LINK)[0] == 202
        original_run = finished(port)
        ai, = original_run["clips"]
        assert ai["source_id"] == original_run["source_id"]
        assert ai["source_range"] == {"start": 3, "end": 15}
        source = wait_for(port, f"/api/source/{ai['source_id']}", "source")
        assert source["status"] == "ready" and source["duration_seconds"] == 18
        assert source["preview_url"] != ai["preview_url"]
        source_before = request(port, "GET", source["preview_url"])[2]
        ai_before = request(port, "GET", ai["preview_url"])[2]
        calls_before = calls.copy()

        first = export_range(port, source["id"], **ai["source_range"])
        assert first["status"] == "completed", first
        first_before = request(port, "GET", first["preview_url"])[2]
        second = export_range(port, source["id"], 1, 11.75)
        assert second["status"] == "completed", second
        assert second["source_ranges"] == [{"start": 1, "end": 11.75}]
        ranges = [{"start": 3, "end": 6.75}, {"start": 10, "end": 15}]
        split = export_ranges(port, source["id"], ranges)
        assert split["status"] == "completed", split
        assert split["source_ranges"] == ranges
        assert split["duration_seconds"] == pytest.approx(8.75, abs=0.05)
        assert len({clip["preview_url"] for clip in (first, second, split, ai)}) == 4
        assert calls == calls_before  # Cue data was already paid for on this original.
        assert current(port) == original_run
        assert request(port, "GET", source["preview_url"])[2] == source_before
        assert request(port, "GET", ai["preview_url"])[2] == ai_before
        assert request(port, "GET", first["preview_url"])[2] == first_before
        output = tmp_path / "edited-ai.mp4"
        output.write_bytes(request(port, "GET", second["download_url"])[2])

    # The original change at 7s now happens at 6s, not AI-relative 4s.
    assert audio_pitch_at(output, 5.2) == pytest.approx(440, abs=10)
    assert audio_pitch_at(output, 6.2) == pytest.approx(880, abs=10)
    assert bright_rows(frame_at(output, 2.0), 310, 360) == 0  # Before 3.4s cue.
    assert bright_rows(frame_at(output, 2.8), 310, 360) > 10


def test_manual_export_only_translates_missing_cues_and_respects_cumulative_budget(
    tmp_path, ffmpeg_available, monkeypatch,
):
    monkeypatch.delenv("CLIPKIT_ALLOW_OVER_80", raising=False)
    sent = []

    class MeteredChat(FixtureChat):
        def complete_json(self, system, user):
            payload = json.loads(user)
            result, _ = super().complete_json(system, user)
            sent.append([line["text"] for line in payload.get("lines", [])])
            # $0.10 for the glossary and $1.20 per distinct translation request.
            return result, {"prompt_tokens": 1200 if payload["task"] == "translate" else 100}

    workbench = Workbench(tmp_path / "runs", source=FixtureSource(), asr=FixtureAsr(),
                          llm=MeteredChat(), select=lambda _: pytest.fail("unexpected select"),
                          llm_price_per_1m_input_usd=1000)
    with running(workbench) as port:
        source = prepare_original(port)
        assert export_range(port, source["id"], 3, 6)["status"] == "completed"
        assert export_range(port, source["id"], 3, 9.5)["status"] == "completed"
        assert sent == [[], ["あれ、何か光ってる。"], ["もう少し近づいてみよう。"]]
        denied = export_range(port, source["id"], 3, 12.8)
        assert denied["status"] == "failed" and "80%" in denied["message"]
        assert denied["preview_url"] is None and denied["download_url"] is None
        assert export_range(port, source["id"], 4, 9.2)["status"] == "completed"
        assert len(sent) == 3


def test_manual_split_bills_a_504_and_cannot_retry_past_unapproved_80_percent(
    tmp_path, ffmpeg_available, fake_llm, run_cli, monkeypatch,
):
    monkeypatch.delenv("CLIPKIT_ALLOW_OVER_80", raising=False)
    fake_llm.usage_by_task = {"glossary": {"prompt_tokens": 100}, "translate": {"prompt_tokens": 2200}}
    fake_llm.fail_at = 3
    fake_llm.failure_status = 504
    fake_llm.failure_usage = {"prompt_tokens": 200}
    chat = ChatProvider(f"http://127.0.0.1:{fake_llm.server_port}/v1", "fake-llm")
    runs = tmp_path / "runs"
    asr_calls = []

    class ObservedAsr(FixtureAsr):
        def transcribe(self, *args, **kwargs):
            asr_calls.append("transcribe")
            return super().transcribe(*args, **kwargs)

    workbench = Workbench(runs, source=SplitSource(), asr=ObservedAsr(), llm=chat,
                          select=lambda _: pytest.fail("unexpected select"), llm_price_per_1m_input_usd=1000)
    with running(workbench) as port:
        source = prepare_original(port)
        original = request(port, "GET", source["preview_url"])[2]
        prior = export_range(port, source["id"], 3, 6)
        assert prior["status"] == "completed", prior
        saved = request(port, "GET", prior["download_url"])[2]
        job, = runs.glob("*/jobs/source-*")

        def ledger():
            return json.loads(run_cli("state", job).stdout)["budget"]["spent_usd"]

        assert ledger() == 2.30

        ranges = [{"start": 3, "end": 6}, {"start": 10, "end": 13}]
        failed = export_ranges(port, source["id"], ranges)
        assert failed["status"] == "failed" and failed["download_url"] is None
        assert "injected llm failure" not in failed["message"]
        assert ledger() == 2.50
        blocked = export_ranges(port, source["id"], ranges)
        assert blocked["status"] == "failed" and "80%" in blocked["message"]
        assert ledger() == 2.50
        assert [call["task"] for call in fake_llm.calls] == ["glossary", "translate", "translate"]
        assert len(asr_calls) == 2

        cached = export_range(port, source["id"], 3, 6)
        assert cached["status"] == "completed", cached
        assert len(fake_llm.calls) == 3 and len(asr_calls) == 2
        assert request(port, "GET", prior["download_url"])[2] == saved
        assert request(port, "GET", source["preview_url"])[2] == original


def test_invalid_or_silent_ranges_cannot_publish_an_edit(tmp_path, ffmpeg_available):
    class NoTranslation(FixtureChat):
        def complete_json(self, *args):
            pytest.fail("invalid or silent range may not invoke the language model")

    workbench = Workbench(tmp_path / "runs", source=FixtureSource(), asr=FixtureAsr(),
                          llm=NoTranslation(), select=lambda _: pytest.fail("unexpected select"))
    with running(workbench) as port:
        assert post(port, "/api/source", {"link": "file:///original.mp4"})[0] == 400
        source = prepare_original(port)
        interval = {"start": 3, "end": 6}
        body = {"source_id": source["id"], "source_ranges": [interval]}
        assert post(port, "/api/trim", body, headers={"Origin": "https://foreign.invalid"})[0] == 403
        assert post(port, "/api/trim", {**body, "source_id": "f" * 32})[0] == 404
        for invalid in (
            None, [], interval, [None], [{"start": 3}], [{"start": -1, "end": 3}],
            [{"start": 3, "end": 3}], [{"start": 8, "end": 6}],
            [{"start": 3, "end": 18.001}], [{"start": True, "end": 3}],
            [{"start": 3, "end": "6"}], [{"start": 3, "end": float("inf")}],
            [{"start": float("nan"), "end": 6}], [{"start": 3, "end": 3.0001}],
            [interval, {"start": 5, "end": 8}], [{"start": 8, "end": 10}, interval],
        ):
            status, _, data = post(port, "/api/trim", {**body, "source_ranges": invalid})
            assert status == 400 and "edit" not in json.loads(data), (invalid, data)
        silent = export_range(port, source["id"], 0, 2)
        assert silent["status"] == "failed" and "没有日语台词" in silent["message"]
        assert silent["preview_url"] is None and silent["download_url"] is None


def test_a_replaced_original_is_neither_previewable_nor_exportable(tmp_path, ffmpeg_available):
    class ReplaceableSource(FixtureSource):
        def acquire(self, source, destination):
            super().acquire(source, destination)
            self.recording = destination

    adapter = ReplaceableSource()
    workbench = Workbench(tmp_path / "runs", source=adapter, asr=FixtureAsr(), llm=FixtureChat(),
                          select=lambda _: pytest.fail("unexpected select"))
    with running(workbench) as port:
        source = prepare_original(port)
        adapter.recording.rename(adapter.recording.with_name("old.mp4"))
        adapter.recording.write_bytes(b"other bytes")
        assert request(port, "GET", source["preview_url"])[0] == 404
        assert request(port, "GET", f"/api/source/{source['id']}")[0] == 404
        assert post(port, "/api/trim", {
            "source_id": source["id"], "source_ranges": [{"start": 3, "end": 6}],
        })[0] == 404


def test_trim_uses_video_bounds_when_the_audio_track_ends_first(tmp_path, ffmpeg_available):
    class ShorterAudioSource(FixtureSource):
        def acquire(self, source, destination):
            subprocess.run([
                "ffmpeg", "-nostdin", "-v", "error",
                "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24:duration=18",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=15",
                "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(destination),
            ], check=True, capture_output=True)

    workbench = Workbench(tmp_path / "runs", source=ShorterAudioSource(), asr=FixtureAsr(),
                          llm=FixtureChat(), select=lambda _: pytest.fail("unexpected select"))
    with running(workbench) as port:
        source = prepare_original(port)
        result = export_range(port, source["id"], 11.8, 16.5)
        assert result["status"] == "completed", result
        assert result["source_ranges"] == [{"start": 11.8, "end": 16.5}]
        assert result["duration_seconds"] == pytest.approx(4.7, abs=0.06)


def test_a_historical_ai_clip_can_edit_its_own_original_after_restart(tmp_path, ffmpeg_available):
    runs = tmp_path / "runs"
    initial = Workbench(runs, source=FixtureSource(), asr=FixtureAsr(),
                        llm=FixtureChat(), select=fixture_select)
    with running(initial) as port:
        assert start(port, FIXTURE_LINK)[0] == 202
        older = finished(port)
        original_ai, = older["clips"]
        ai_before = request(port, "GET", original_ai["preview_url"])[2]
        assert start(port, FIXTURE_LINK)[0] == 202
        latest = finished(port)

    class OfflineReplaySource(FixtureSource):
        def acquire(self, *args):
            pytest.fail("editing a restored AI result must use the original that was already acquired")

    class OfflineReplayChat(FixtureChat):
        def complete_json(self, *args):
            pytest.fail("the restored source already has these translations")

    workbench = Workbench(runs, source=OfflineReplaySource(), asr=FixtureAsr(),
                          llm=OfflineReplayChat(), select=lambda _: pytest.fail("unexpected select"))
    with running(workbench) as port:
        assert current(port) == latest
        status, _, body = request(port, "GET", f"/api/runs/{older['id']}")
        assert status == 200
        historical = json.loads(body)["run"]
        source = wait_for(port, f"/api/source/{historical['source_id']}", "source")
        assert source["duration_seconds"] == 18
        assert source["id"] != latest["source_id"]
        assert request(port, "HEAD", source["preview_url"])[0] == 200
        edit = export_range(port, source["id"], 4, 12.8)
        assert edit["status"] == "completed", edit
        assert edit["preview_url"] != original_ai["preview_url"]
        assert request(port, "GET", original_ai["preview_url"])[2] == ai_before
        assert current(port) == latest
