import hashlib
import io
import json
import subprocess
import threading
from urllib.error import HTTPError

import pytest

from clipkit import llm
from clipkit.jobio import read_json, write_json
from clipkit.selection import select_moment
from clipkit.workbench import SourceRef, Workbench
from clipkit.workbench_batch import SELECTION_REQUEST_PATH
from clipkit.workbench_fixtures import FIXTURE_LINK
from test_workbench import current, ffmpeg_available, finished, request, resume, running, start
from test_workbench_batch import RankedChat, Recording, Transcript
from test_workbench_history import recent
from test_workbench_stop import SCENES, stop

PAGE_TWO = FIXTURE_LINK + "?p=2"


def run_at(port, run_id):
    status, _, body = request(port, "GET", f"/api/runs/{run_id}")
    assert status == 200, body
    return json.loads(body)["run"]


def verified_download(port, clip, tmp_path):
    status, headers, data = request(port, "GET", clip["download_url"])
    assert status == 200 and headers["Content-Disposition"].startswith("attachment;")
    assert request(port, "GET", clip["preview_url"], headers={"Range": "bytes=0-127"})[2] == data[:128]
    output = tmp_path / f"{clip['id']}.mp4"
    output.write_bytes(data)
    probe = subprocess.run([
        "ffprobe", "-v", "error", "-show_entries", "stream=codec_name", "-of", "json", str(output),
    ], check=True, capture_output=True, timeout=10)
    assert {stream["codec_name"] for stream in json.loads(probe.stdout)["streams"]} == {"h264", "aac"}
    return hashlib.sha256(data).hexdigest()


def test_explicit_resume_delivers_only_the_two_missing_clips(tmp_path, monkeypatch, ffmpeg_available):
    acquired, transcribed, submitted, selections = [], [], [], []

    class ScriptedPage(Recording):
        def resolve(self, link):
            assert link == PAGE_TWO
            return SourceRef(link, "BV1CL4P1K7iT", 2)

        def acquire(self, source, destination):
            acquired.append(source.page)
            super().acquire(source, destination)

    class MeteredTranscript(Transcript):
        def transcribe(self, audio_path, *, language):
            transcribed.append(audio_path.name)
            return {**super().transcribe(audio_path, language=language), "duration": 30}

    class ScriptedTransport:
        def open(self, request, *, timeout):
            messages = json.loads(request.data)["messages"]
            payload = json.loads(messages[-1]["content"])
            task = payload["task"]
            submitted.append(task)
            if task == "translate" and submitted.count(task) == 4:
                raise HTTPError(request.full_url, 504, "offline gateway timeout", {}, io.BytesIO(
                    b'{"error":"private upstream diagnostic", "usage":{"prompt_tokens":150}}',
                ))
            reply, _ = RankedChat().complete_json(messages[0]["content"], messages[-1]["content"])
            return io.BytesIO(json.dumps({
                "choices": [{"message": {"content": json.dumps(reply)}}],
                "usage": {"prompt_tokens": 200 if task == "translate" else 100},
            }).encode())

    monkeypatch.setattr(llm, "opener_for", lambda _url: ScriptedTransport())
    choices = iter([*SCENES[:4], (2, 14, "朝的另一个版本"), *SCENES[3:]])

    def select(job_dir):
        selections.append(read_json(job_dir / SELECTION_REQUEST_PATH))
        first, last, title = next(choices)
        select_moment(job_dir, start=first, end=last, title=title, reason="有完整情节",
                      evidence=[title], core_seconds=4 if first <= 2 else first + 3)

    app = Workbench(tmp_path / "runs", source=ScriptedPage(75), asr=MeteredTranscript(SCENES),
                    llm=llm.ChatProvider("http://offline.invalid", "scripted"), select=select,
                    asr_price_per_hour_usd=36, llm_price_per_1m_input_usd=1000)
    with running(app) as port:
        status, _, body = start(port, PAGE_TWO, 5)
        assert status == 202, body
        run_id = json.loads(body)["run"]["id"]
        partial = finished(port)
        assert partial["id"] == run_id and partial["link"] == PAGE_TWO
        assert partial["status"] == "incomplete" and partial["delivered"] == 3
        hashes = [verified_download(port, clip, tmp_path) for clip in partial["clips"]]
        assert run_at(port, run_id) == partial  # No tab or request has to stay open.
        assert len(selections) == 4 and submitted.count("translate") == 4  # No auto retry.
        assert partial["spent_usd"] == 1.25  # Includes the timeout response's returned usage.
        assert partial.get("can_resume") is True, partial
        assert "private upstream diagnostic" not in partial["message"]

        status, _, body = resume(port, run_id)
        assert status == 202, body
        resumed = json.loads(body)["run"]
        assert resumed["id"] == run_id and resumed["source_id"] == partial["source_id"]
        assert resumed["clips"] == partial["clips"] and resumed["count"] == 5
        assert resumed["spent_usd"] == partial["spent_usd"]
        final = finished(port)
        assert final["status"] == "completed" and final["count"] == final["delivered"] == 5, final
        assert final["clips"][:3] == partial["clips"]
        assert [clip["title"] for clip in final["clips"]] == [scene[2] for scene in SCENES]
        assert len({clip["id"] for clip in final["clips"]}) == 5
        assert [verified_download(port, clip, tmp_path) for clip in final["clips"][:3]] == hashes
        for clip in final["clips"][3:]:
            assert verified_download(port, clip, tmp_path) not in hashes
        assert acquired == [2] and transcribed == ["chunk_000.wav"]
        assert submitted == ["coarse", "glossary", *(["translate"] * 6)]
        assert final["spent_usd"] == 1.65
        assert [len(item["delivered"]) for item in selections] == [0, 1, 2, 3, 3, 3, 4]
        assert selections[4]["count"] == 5
        assert selections[4]["delivered"] == [
            {"start": first, "end": last, "core_seconds": first + 3, "title": title}
            for first, last, title in SCENES[:3]
        ]
        assert "重复" in selections[5]["retry_reason"]


def test_restore_after_coarse_timeout_reuses_the_probed_and_transcribed_original(tmp_path, ffmpeg_available):
    calls = []

    class CountedSource(Recording):
        def acquire(self, source, destination):
            calls.append("source")
            super().acquire(source, destination)

    class CountedAsr(Transcript):
        def transcribe(self, audio_path, *, language):
            calls.append("transcribe")
            return super().transcribe(audio_path, language=language)

    class InterruptedCoarse(RankedChat):
        def complete_json(self, system, user):
            task = json.loads(user)["task"]
            calls.append(task)
            if task == "coarse" and calls.count(task) == 1:
                raise TimeoutError("private scripted timeout")
            return super().complete_json(system, user)

    def select(job_dir):
        calls.append("select")
        select_moment(job_dir, start=1, end=13, title="朝", reason="有完整情节", evidence=["朝"])

    def app():
        return Workbench(tmp_path / "runs", source=CountedSource(18), asr=CountedAsr(SCENES[:1]),
                         llm=InterruptedCoarse(), select=select)

    with running(app()) as port:
        assert start(port, FIXTURE_LINK)[0] == 202
        partial = finished(port)
        assert partial["can_resume"] is True and partial["delivered"] == 0, partial
        assert {stage["id"]: stage["status"] for stage in partial["stages"]}["coarse"] == "failed"
        assert calls == ["source", "transcribe", "coarse"]
        source = request(port, "GET", partial["source_preview_url"])[2]

    with running(app()) as reopened:
        assert current(reopened) == partial
        assert calls == ["source", "transcribe", "coarse"]
        assert resume(reopened, partial["id"])[0] == 202
        done = finished(reopened)
        assert done["id"] == partial["id"] and done["source_id"] == partial["source_id"]
        assert done["status"] == "completed" and done["delivered"] == 1, done
        assert request(reopened, "GET", done["source_preview_url"])[2] == source
        assert calls == ["source", "transcribe", "coarse", "coarse", "select", "glossary", "translate"]


def test_transcription_timeout_keeps_reported_usage_and_reuses_locally_prepared_audio(tmp_path, monkeypatch,
                                                                                       ffmpeg_available):
    from clipkit import asr

    requests = []

    class ScriptedAsrTransport:
        def open(self, request, *, timeout):
            wav = request.data.index(b"RIFF")
            size = int.from_bytes(request.data[wav + 4:wav + 8], "little") + 8
            requests.append(hashlib.sha256(request.data[wav:wav + size]).hexdigest())
            if len(requests) == 1:
                raise HTTPError(request.full_url, 408, "offline ASR timeout", {}, io.BytesIO(
                    b'{"error":"scripted timeout", "usage":{"duration":3}}',
                ))
            return io.BytesIO(b'{"duration":12,"segments":[{"start":2,"end":12,"text":"morning"}]}')

    monkeypatch.setattr(asr, "opener_for", lambda _url: ScriptedAsrTransport())

    def select(job_dir):
        select_moment(job_dir, start=1, end=13, title="朝", reason="有完整情节", evidence=["morning"])

    app = Workbench(tmp_path / "runs", source=Recording(18),
                    asr=asr.HttpAsrProvider("http://offline.invalid", "scripted"), llm=RankedChat(),
                    select=select, asr_price_per_hour_usd=36)
    with running(app) as port:
        assert start(port, FIXTURE_LINK)[0] == 202
        partial = finished(port)
        assert partial["can_resume"] is True and partial["spent_usd"] == 0.03, partial
        assert len(requests) == 1
        assert resume(port, partial["id"])[0] == 202
        completed = finished(port)
        assert completed["status"] == "completed" and completed["spent_usd"] == 0.15, completed
        assert len(requests) == 2 and requests[1] == requests[0]


def select_by_gap(job_dir):
    delivered = read_json(job_dir / SELECTION_REQUEST_PATH)["delivered"]
    first, last, title = SCENES[len(delivered)]
    select_moment(job_dir, start=first, end=last, title=title, reason="有完整情节", evidence=[title])


def test_recent_task_can_be_resumed_after_restart_but_only_one_attempt_at_a_time(tmp_path, ffmpeg_available):
    submitted, entered, release = [], threading.Event(), threading.Event()

    class TwiceUnavailable(RankedChat):
        def complete_json(self, system, user):
            payload = json.loads(user)
            if payload["task"] == "translate":
                title = payload["lines"][0]["text"]
                submitted.append(title)
                if title == "昼" and submitted.count(title) <= 2:
                    if submitted.count(title) == 2:
                        entered.set()
                        assert release.wait(15)
                    raise TimeoutError("private address and provider key")
            return super().complete_json(system, user)

    runs = tmp_path / "runs"

    def app():
        return Workbench(runs, source=Recording(30), asr=Transcript(SCENES[:2]),
                         llm=TwiceUnavailable(), select=select_by_gap)

    with running(app()) as port:
        assert start(port, FIXTURE_LINK, 2)[0] == 202
        older = finished(port)
        assert older["can_resume"] is True and older["delivered"] == 1
        assert start(port, FIXTURE_LINK, 1)[0] == 202
        newer = finished(port)
        assert newer["status"] == "completed" and newer["id"] != older["id"]

    with running(app()) as port:
        assert current(port) == newer and run_at(port, older["id"]) == older
        assert [row["id"] for row in recent(port)] == [newer["id"], older["id"]]
        assert resume(port, older["id"], body='{"source_path":"outside.mp4"}')[0] == 400
        assert resume(port, older["id"], headers={"Origin": "https://foreign.invalid"})[0] == 403
        assert resume(port, newer["id"])[0] == 409
        assert submitted == ["朝", "昼", "朝"]
        try:
            assert resume(port, older["id"])[0] == 202
            assert entered.wait(15)
            active = current(port)
            assert active["id"] == older["id"] and active["status"] == "running"
            assert resume(port, older["id"])[0] == start(port, FIXTURE_LINK, 2)[0] == 409
            assert stop(port, newer["id"])[0] == 409
            assert resume(port, "f" * 32)[0] == 404
        finally:
            release.set()
        failed_again = finished(port)
        assert failed_again["id"] == older["id"] and failed_again["count"] == 2
        assert failed_again["status"] == "incomplete" and failed_again["can_resume"]
        assert failed_again["clips"] == older["clips"] and failed_again["delivered"] == 1
        assert "private" not in failed_again["message"]
        assert submitted == ["朝", "昼", "朝", "昼"]

    with running(app()) as port:
        assert current(port) == failed_again  # The foreground task remains the resumed original.
        assert run_at(port, newer["id"]) == newer
        assert resume(port, older["id"])[0] == 202
        completed = finished(port)
        assert completed["status"] == "completed" and completed["delivered"] == 2, completed
        assert completed["clips"][0] == older["clips"][0]
        assert submitted == ["朝", "昼", "朝", "昼", "昼"]


@pytest.mark.parametrize("approved", [False, True])
def test_recovery_cannot_change_the_original_budget_authorization(tmp_path, monkeypatch, ffmpeg_available, approved):
    monkeypatch.setenv("CLIPKIT_ALLOW_OVER_80", "1" if approved else "0")
    calls = []

    class MeteredTimeout(RankedChat):
        def complete_json(self, system, user):
            task = json.loads(user)["task"]
            calls.append(task)
            if task == "translate" and calls.count(task) == 2:
                raise llm.LlmError("unavailable", usage={"prompt_tokens": 2250}, temporary=True)
            reply, _ = super().complete_json(system, user)
            return reply, {"prompt_tokens": 200 if task == "translate" else 0}

    def app():
        return Workbench(tmp_path / "runs", source=Recording(30), asr=Transcript(SCENES[:2]),
                         llm=MeteredTimeout(), select=select_by_gap, llm_price_per_1m_input_usd=1000)

    with running(app()) as port:
        assert start(port, FIXTURE_LINK, 2)[0] == 202
        partial = finished(port)
        assert partial["spent_usd"] == 2.45 and partial["delivered"] == 1
        assert partial["can_resume"] is approved
        if not approved:
            assert partial["reason_code"] == "budget_approval"

    # A different startup environment must neither give nor revoke authorization.
    monkeypatch.setenv("CLIPKIT_ALLOW_OVER_80", "0" if approved else "1")
    with running(app()) as port:
        assert current(port) == partial
        if approved:
            assert resume(port, partial["id"])[0] == 202
            complete = finished(port)
            assert complete["status"] == "completed" and complete["spent_usd"] == 2.65, complete
            assert calls == ["coarse", "glossary", "translate", "translate", "translate"]
        else:
            assert resume(port, partial["id"])[0] == 409
            assert current(port) == partial
            assert calls == ["coarse", "glossary", "translate", "translate"]


@pytest.mark.parametrize("damage", ["original", "transcript", "clip", "receipt", "selection"])
def test_missing_or_changed_managed_state_disables_resume_without_charging(tmp_path, ffmpeg_available, damage):
    calls = []

    class PauseOnSecond(RankedChat):
        def complete_json(self, system, user):
            task = json.loads(user)["task"]
            calls.append(task)
            if task == "translate" and calls.count(task) == 2:
                raise llm.LlmError("unavailable", usage={"prompt_tokens": 150}, temporary=True)
            return super().complete_json(system, user)

    runs = tmp_path / "runs"
    app = Workbench(runs, source=Recording(30), asr=Transcript(SCENES[:2]), llm=PauseOnSecond(),
                    select=select_by_gap, llm_price_per_1m_input_usd=1000)
    with running(app) as port:
        assert start(port, FIXTURE_LINK, 2)[0] == 202
        partial = finished(port)
        assert partial["can_resume"] is True and partial["spent_usd"] == 0.15
        run_dir = runs / partial["id"]
        manifest = read_json(run_dir / "run.json")
        if damage == "original":
            (run_dir / "source.mp4").unlink()
        elif damage == "transcript":
            (run_dir / manifest["preparation"]["transcript"]).write_bytes(b"{}")
        elif damage == "clip":
            (run_dir / manifest["clips"][0]["media"]).unlink()
        elif damage == "receipt":
            state_path = run_dir / manifest["preparation"]["directory"] / "state.json"
            state = read_json(state_path)
            state["steps"]["translate"]["cost_usd"] = state["budget"]["spent_usd"] = 0
            write_json(state_path, state)
        else:
            selection_path = run_dir / manifest["selections"][0]["record"]
            selection = read_json(selection_path)
            selection["core_seconds"] += 1
            write_json(selection_path, selection)

        unsafe = run_at(port, partial["id"])
        assert not unsafe["can_resume"] and unsafe["reason_code"] == "resume_unavailable", unsafe
        assert unsafe["clips"] == partial["clips"] and unsafe["spent_usd"] == 0.15
        status, _, body = resume(port, partial["id"])
        assert status == 409 and str(run_dir).encode() not in body
        assert current(port) == unsafe and calls == ["coarse", "glossary", "translate", "translate"]
