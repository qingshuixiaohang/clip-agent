import io
import json
import subprocess
import threading
import time
from urllib.error import HTTPError

import pytest

from clipkit.selection import select_moment
from clipkit.workbench import Workbench
from clipkit.workbench_fixtures import FIXTURE_LINK, fixture_workbench
from test_workbench import current, ffmpeg_available, finished, request, resume, running, start
from test_workbench_batch import RankedChat, Recording, Transcript


SCENES = [(1, 13, "朝"), (16, 28, "昼"), (31, 43, "夜"), (46, 58, "空"), (61, 73, "星")]


def choose_scenes():
    chosen = []

    def select(job_dir):
        start, end, title = SCENES[len(chosen)]
        chosen.append(title)
        select_moment(job_dir, start=start, end=end, title=title, reason="有完整情节", evidence=[title])

    return select, chosen


def stop(port, run_id, *, headers=None, body="{}"):
    return request(port, "POST", f"/api/runs/{run_id}/stop", body=body,
                   headers={"Content-Type": "application/json", **(headers or {})})


def assert_three_deliveries_are_usable(port, run, tmp_path):
    assert run["delivered"] == len(run["clips"]) == 3 and run["count"] == 5
    for clip in run["clips"]:
        status, headers, prefix = request(port, "GET", clip["preview_url"], headers={"Range": "bytes=0-127"})
        assert status == 206 and headers.get_content_type() == "video/mp4"
        status, headers, saved = request(port, "GET", clip["download_url"])
        assert status == 200 and headers["Content-Disposition"].startswith("attachment;")
        assert prefix == saved[:128]
        output = tmp_path / f"{clip['id']}.mp4"
        output.write_bytes(saved)
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(output)],
            check=True, capture_output=True, text=True, timeout=10,
        )
        assert {row["codec_name"] for row in json.loads(probe.stdout)["streams"]} == {"h264", "aac"}


def test_manual_stop_drains_only_already_started_work_and_preserves_three_of_five(tmp_path, ffmpeg_available):
    select, chosen = choose_scenes()
    entered = threading.Event()
    release = threading.Event()
    requests = []

    class PausedChat(RankedChat):
        def complete_json(self, system, user):
            task = json.loads(user)["task"]
            requests.append(task)
            if task == "translate" and requests.count(task) == 4:
                entered.set()
                if not release.wait(timeout=25):
                    raise AssertionError("离线翻译替身未释放")
            raw, _ = super().complete_json(system, user)
            return raw, {"prompt_tokens": 200}

    runs = tmp_path / "runs"
    app = Workbench(runs, source=Recording(75), asr=Transcript(SCENES), llm=PausedChat(), select=select,
                    llm_price_per_1m_input_usd=1000)
    with running(app) as port:
        assert start(port, FIXTURE_LINK, 5)[0] == 202
        try:
            assert entered.wait(timeout=25)
            before = current(port)
            assert before["status"] == "running" and before["delivered"] == 3
            assert before["spent_usd"] == 1.0
            assert stop(port, "f" * 32)[0] == 404
            for header in ({"Host": "foreign.invalid"}, {"Origin": "https://foreign.invalid"},
                           {"Sec-Fetch-Site": "cross-site"}):
                assert stop(port, before["id"], headers=header)[0] == 403
            assert stop(port, before["id"], body='{"approve_over_80":true}')[0] == 400
            status, _, body = stop(port, before["id"])
            assert status == 202, body
            assert json.loads(body)["run"]["reason_code"] == "manual_stop"
            assert start(port, FIXTURE_LINK, 5)[0] == 409
        finally:
            release.set()
        final = finished(port)
        assert final["status"] == "incomplete" and final["reason_code"] == "manual_stop"
        assert not final["can_resume"] and resume(port, final["id"])[0] == 409
        assert final["spent_usd"] == 1.2  # Only the four submitted translations plus shared prep/glossary.
        assert "手动停止" in final["message"] and "仍可能计费" in final["message"]
        assert final["clips"] == before["clips"]
        assert {row["id"]: row["status"] for row in final["stages"]}["subtitles"] == "pending"
        assert requests == ["coarse", "glossary", *(["translate"] * 4)]
        assert chosen == ["朝", "昼", "夜", "空"]
        assert_three_deliveries_are_usable(port, final, tmp_path)

    with running(fixture_workbench(runs)) as reopened:
        assert current(reopened) == final
        assert all(request(reopened, "HEAD", clip["preview_url"])[0] == 200 for clip in final["clips"])


def test_stopping_one_click_leaves_an_independent_split_export_running(tmp_path, ffmpeg_available):
    from clipkit.workbench_fixtures import FixtureAsr, FixtureChat, FixtureSource
    from test_workbench_trim import post, prepare_original, wait_for

    entered, release = threading.Event(), threading.Event()

    class PausedManualAsr(FixtureAsr):
        def transcribe(self, audio_path, *, language):
            entered.set()
            assert release.wait(15)
            return super().transcribe(audio_path, language=language)

    app = Workbench(tmp_path / "runs", source=FixtureSource(), asr=PausedManualAsr(), llm=FixtureChat(),
                    select=lambda _job: pytest.fail("stopped one-click task reached selection"))
    ranges = [{"start": 3, "end": 6}, {"start": 10, "end": 15}]
    with running(app) as port:
        source = prepare_original(port)
        status, _, body = post(port, "/api/trim", {"source_id": source["id"], "source_ranges": ranges})
        try:
            assert status == 202 and entered.wait(15), body
            edit_id = json.loads(body)["edit"]["id"]
            status, _, body = start(port, FIXTURE_LINK, 2)
            assert status == 202
            run = json.loads(body)["run"]
            assert current(port)["status"] == "queued"
            assert stop(port, run["id"])[0] == 202
        finally:
            release.set()
        edit = wait_for(port, f"/api/trim/{edit_id}", "edit", "queued", "running")
        assert edit["status"] == "completed" and edit["source_ranges"] == ranges, edit
        assert edit["source_id"] == source["id"]
        assert request(port, "HEAD", edit["preview_url"])[0] == 200
        final = finished(port)
        assert final["status"] == "incomplete" and final["reason_code"] == "manual_stop"
        assert final["delivered"] == 0 and final["spent_usd"] == 0.0
        assert all(stage["status"] == "pending" for stage in final["stages"])


@pytest.mark.parametrize("approved,last_tokens,total,reason", [
    (False, 500, 2.4, "budget_approval"),
    (True, 1100, 3.0, "budget_limit"),
])
def test_budget_counts_current_usage_and_blocks_fourth_selection_at_three_of_five(
    tmp_path, monkeypatch, ffmpeg_available, approved, last_tokens, total, reason,
):
    if approved:
        monkeypatch.setenv("CLIPKIT_ALLOW_OVER_80", "1")
    else:
        monkeypatch.delenv("CLIPKIT_ALLOW_OVER_80", raising=False)
    select, chosen = choose_scenes()
    entered = threading.Event()
    release = threading.Event()
    submitted = []

    class MeteredAsr(Transcript):
        def transcribe(self, audio_path, *, language):
            # Provider-reported billable duration is 30 seconds ($0.50), not the 75-second upload.
            return {**super().transcribe(audio_path, language=language), "duration": 30}

    class MeteredChat(RankedChat):
        def complete_json(self, system, user):
            task = json.loads(user)["task"]
            submitted.append(task)
            if task == "translate" and submitted.count(task) == 3:
                entered.set()
                if not release.wait(timeout=25):
                    raise AssertionError("离线翻译替身未释放")
                tokens = last_tokens
            else:
                tokens = {"coarse": 200, "glossary": 200, "translate": 500}[task]
            raw, _ = super().complete_json(system, user)
            return raw, {"prompt_tokens": tokens}

    runs = tmp_path / "runs"
    app = Workbench(runs, source=Recording(75), asr=MeteredAsr(SCENES), llm=MeteredChat(), select=select,
                    asr_price_per_hour_usd=60, llm_price_per_1m_input_usd=1000)
    with running(app) as port:
        assert start(port, FIXTURE_LINK, 5)[0] == 202
        try:
            assert entered.wait(timeout=25)
            live = current(port)
            assert live["status"] == "running" and live["delivered"] == 2
            assert live["spent_usd"] == 1.9
        finally:
            release.set()
        final = finished(port)
        assert final["status"] == "incomplete" and final["reason_code"] == reason, final
        assert not final["can_resume"] and resume(port, final["id"])[0] == 409
        assert final["spent_usd"] == total
        assert "预算" in final["message"] and f"${total:.2f}" in final["message"]
        assert submitted == ["coarse", "glossary", "translate", "translate", "translate"]
        assert chosen == ["朝", "昼", "夜"]
        assert_three_deliveries_are_usable(port, final, tmp_path)

    with running(fixture_workbench(runs)) as reopened:
        assert current(reopened) == final


class LongRecording(Recording):
    def acquire(self, source, destination):
        # Long enough to queue requests, without large decoded frames.
        subprocess.run([
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=size=32x24:rate=1:duration={self.duration}",
            "-f", "lavfi", "-i", f"sine=sample_rate=8000:duration={self.duration}",
            "-c:v", "libx264", "-preset", "ultrafast", "-threads", "1", "-c:a", "pcm_s16le",
            "-shortest", "-f", "matroska", str(destination),
        ], check=True, timeout=60)


@pytest.mark.parametrize("phase,seconds,expected", [("transcribe", 1400, 2.43), ("coarse", 5000, 2.475)])
def test_budget_denies_queued_paid_work_before_provider_submission(
    tmp_path, ffmpeg_available, monkeypatch, phase, seconds, expected,
):
    monkeypatch.delenv("CLIPKIT_ALLOW_OVER_80", raising=False)
    entered = threading.Event()
    release_first = threading.Event()
    release_others = threading.Event()
    lock = threading.Lock()
    submitted = []

    def hold_submission():
        with lock:
            index = len(submitted)
            submitted.append(index)
            if len(submitted) == 4:
                entered.set()
        gate = release_first if index == 0 else release_others
        if not gate.wait(timeout=30):
            raise AssertionError("离线付费替身未释放")
        return index == 0

    class PreparedAsr(Transcript):
        def transcribe(self, audio_path, *, language):
            result = super().transcribe(audio_path, language=language)
            if phase == "transcribe":
                # Offline script forces returned usage above the preflight upload estimate.
                result["duration"] = 2400 if hold_submission() else 10
            return result

    class PreparedChat(RankedChat):
        def complete_json(self, system, user):
            assert phase == "coarse" and json.loads(user)["task"] == "coarse"
            raw, _ = super().complete_json(system, user)
            return raw, {"prompt_tokens": 2400 if hold_submission() else 25}

    def unexpected_selection(_job):
        raise AssertionError("Agent must not be started")

    app = Workbench(tmp_path / "runs", source=LongRecording(seconds),
                    asr=PreparedAsr([(10, 16, "入口"), (110, 116, "橋"), (210, 216, "出口")]),
                    llm=PreparedChat(), select=unexpected_selection,
                    asr_price_per_hour_usd=3.6 if phase == "transcribe" else 0,
                    llm_price_per_1m_input_usd=1000)
    with running(app) as port:
        assert start(port, FIXTURE_LINK, 5)[0] == 202
        try:
            assert entered.wait(timeout=60), current(port)
            release_first.set()
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                live = current(port)
                if live["spent_usd"] == 2.4:
                    break
                time.sleep(0.03)
            else:
                pytest.fail(f"已返回的用量没有更新到页面：{live}")
            assert live["status"] == "running" and live["delivered"] == 0
        finally:
            release_first.set()
            release_others.set()
        final = finished(port)
        assert final["status"] == "incomplete" and final["reason_code"] == "budget_approval", final
        assert final["spent_usd"] == expected
        assert submitted == [0, 1, 2, 3]  # No fifth (or later) request hit either provider.


@pytest.mark.parametrize("reject,reason,spent", [
    (False, "budget_approval", 2.4),
    (True, "temporary_provider_failure", 0.125),
])
def test_workbench_books_returned_glossary_usage_without_submitting_translation(
    tmp_path, ffmpeg_available, monkeypatch, reject, reason, spent,
):
    from clipkit import llm

    monkeypatch.delenv("CLIPKIT_ALLOW_OVER_80", raising=False)
    submitted = []

    class LocalModel:
        def open(self, request, *, timeout):
            messages = json.loads(request.data)["messages"]
            task = json.loads(messages[-1]["content"])["task"]
            submitted.append(task)
            assert task in {"coarse", "glossary"}, "translation crossed a closed gate"
            reply, _ = RankedChat().complete_json(messages[0]["content"], messages[-1]["content"])
            if task == "glossary" and reject:
                raise HTTPError(request.full_url, 503, "offline failure", {}, io.BytesIO(
                    b'{"error":"unavailable","usage":{"prompt_tokens":125}}',
                ))
            return io.BytesIO(json.dumps({
                "choices": [{"message": {"content": json.dumps(reply)}}],
                "usage": {"prompt_tokens": 2400 if task == "glossary" else 0},
            }).encode())

    monkeypatch.setattr(llm, "opener_for", lambda _url: LocalModel())
    app = Workbench(tmp_path / "runs", source=Recording(18), asr=Transcript(SCENES[:1]),
                    llm=llm.ChatProvider("http://offline.invalid", "scripted"), select=choose_scenes()[0],
                    llm_price_per_1m_input_usd=1000)
    with running(app) as port:
        assert start(port, FIXTURE_LINK, 1)[0] == 202
        final = finished(port)
        assert final["status"] == "incomplete" and final["reason_code"] == reason, final
        assert final["spent_usd"] == spent
        assert final["delivered"] == 0 and submitted == ["coarse", "glossary"]


def test_scripted_agent_receipts_count_and_a_duplicate_retry_cannot_bypass_budget(
    tmp_path, ffmpeg_available, monkeypatch,
):
    from clipkit.jobio import load_state, recompute_budget, save_state

    monkeypatch.delenv("CLIPKIT_ALLOW_OVER_80", raising=False)
    invocations = []
    entered = threading.Event()
    release = threading.Event()

    def select(job_dir):
        index = len(invocations)
        invocations.append(index)
        if index == 3:
            entered.set()
            if not release.wait(timeout=25):
                raise AssertionError("离线选片替身未释放")
        start, end, title = SCENES[min(index, 2)]
        select_moment(job_dir, start=start, end=end, title=title, reason="scripted", evidence=[title])
        # The selector adapter accounts for returned token usage in the prepared job.
        state = load_state(job_dir)
        state["steps"]["agent"] = {"cost_usd": [0.10, 0.20, 0.30, 0.90][index]}
        recompute_budget(state)
        save_state(job_dir, state)

    class MeteredAsr(Transcript):
        def transcribe(self, audio_path, *, language):
            return {**super().transcribe(audio_path, language=language), "duration": 30}

    class MeteredChat(RankedChat):
        def complete_json(self, system, user):
            raw, _ = super().complete_json(system, user)
            return raw, {"prompt_tokens": 200}

    app = Workbench(tmp_path / "runs", source=Recording(75), asr=MeteredAsr(SCENES), llm=MeteredChat(),
                    select=select, asr_price_per_hour_usd=60, llm_price_per_1m_input_usd=1000)
    with running(app) as port:
        assert start(port, FIXTURE_LINK, 5)[0] == 202
        try:
            assert entered.wait(timeout=25), current(port)
            live = current(port)
            assert live["status"] == "running" and live["spent_usd"] == 1.8
            assert live["delivered"] == 3
        finally:
            release.set()
        final = finished(port)
        assert final["status"] == "incomplete" and final["reason_code"] == "budget_approval", final
        assert final["spent_usd"] == 2.4
        assert invocations == [0, 1, 2, 3]
        assert_three_deliveries_are_usable(port, final, tmp_path)


def test_stop_during_request_preparation_prevents_http_submission(tmp_path, ffmpeg_available, monkeypatch):
    from clipkit import llm

    prepared = threading.Event()
    release = threading.Event()
    submitted = []

    class LocalModel:
        def open(self, request, *, timeout):
            submitted.append(request.full_url)
            raise AssertionError("stopped request reached the HTTP transport")

    def prepare_transport(_url):
        prepared.set()
        if not release.wait(timeout=15):
            raise AssertionError("离线传输替身未释放")
        return LocalModel()

    monkeypatch.setattr(llm, "opener_for", prepare_transport)
    app = Workbench(tmp_path / "runs", source=Recording(18), asr=Transcript(SCENES[:1]),
                    llm=llm.ChatProvider("http://offline.invalid", "scripted"), select=choose_scenes()[0])
    with running(app) as port:
        assert start(port, FIXTURE_LINK, 1)[0] == 202
        try:
            assert prepared.wait(timeout=15)
            run = current(port)
            stages = {stage["id"]: stage["status"] for stage in run["stages"]}
            assert stages["coarse"] == "running"
            assert stop(port, run["id"])[0] == 202
        finally:
            release.set()
        final = finished(port)
        assert final["status"] == "incomplete" and final["reason_code"] == "manual_stop"
        assert final["spent_usd"] == 0.0 and submitted == []
