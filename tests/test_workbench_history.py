import json
import multiprocessing
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from test_workbench import current, ffmpeg_available, finished, request, resume, running, start


def recent(port):
    status, _, body = request(port, "GET", "/api/run")
    assert status == 200, body
    return json.loads(body)["recent_runs"]


def details(port, run_id):
    status, _, body = request(port, "GET", f"/api/runs/{run_id}")
    assert status == 200, body
    return json.loads(body)["run"]


def test_recent_tasks_keep_each_original_clip_after_new_delivery_and_restart(tmp_path, ffmpeg_available):
    from clipkit.selection import select_moment
    from clipkit.workbench import Workbench
    from clipkit.workbench_fixtures import (
        FIXTURE_LINK, FixtureAsr, FixtureChat, FixtureSource, fixture_workbench,
    )

    selections = iter([(15, "第一条成片"), (16, "第二条成片")])

    def select(job_dir):
        end, title = next(selections)
        select_moment(job_dir, start=3, end=end, title=title,
                      reason="离线测试中的可辨得成片", evidence=["見て、色が変わった！"])

    runs_dir = tmp_path / "runs"
    workbench = Workbench(runs_dir, source=FixtureSource(), asr=FixtureAsr(),
                          llm=FixtureChat(), select=select)
    with running(workbench) as port:
        assert recent(port) == []
        assert start(port, FIXTURE_LINK)[0] == 202
        first = finished(port)
        first_clip, = first["clips"]
        status, _, original = request(port, "GET", first_clip["preview_url"])
        assert status == 200 and len(original) > 1000

        assert start(port, FIXTURE_LINK)[0] == 202
        second = finished(port)
        second_clip, = second["clips"]
        assert second["id"] != first["id"] and second_clip["id"] != first_clip["id"]
        assert current(port) == second
        assert [
            (row["id"], row["status"], row["delivered"], row["count"]) for row in recent(port)
        ] == [(second["id"], "completed", 1, 1), (first["id"], "completed", 1, 1)]
        assert details(port, first["id"]) == first

        status, headers, preview = request(port, "GET", first_clip["preview_url"])
        assert status == 200 and headers.get_content_type() == "video/mp4" and preview == original
        status, headers, saved = request(port, "GET", first_clip["download_url"])
        assert status == 200 and headers["Content-Disposition"].startswith("attachment;")
        assert saved == original
        status, _, other = request(port, "GET", second_clip["preview_url"])
        assert status == 200 and other != original

        detail_url = f"/api/runs/{first['id']}"
        for url in ("/api/run", detail_url, first_clip["download_url"]):
            assert request(port, "GET", url, headers={"Origin": "https://foreign.invalid"})[0] == 403
        assert request(port, "GET", f"/media/{second['id']}/{first_clip['id']}.mp4")[0] == 404
        assert request(port, "GET", f"/api/runs/{'0' * 32}")[0] == 404

    with running(fixture_workbench(runs_dir)) as reopened:
        assert current(reopened) == second
        assert [row["id"] for row in recent(reopened)] == [second["id"], first["id"]]
        assert details(reopened, first["id"]) == first
        assert request(reopened, "GET", first_clip["download_url"])[2] == original
        assert request(reopened, "GET", second_clip["preview_url"])[2] == other
        assert request(reopened, "GET", f"/media/{first['id']}/{first['source_id']}.mp4")[0] == 404


def _serve_blocked_fixture(runs_dir, ready):
    from clipkit.workbench import Workbench
    from clipkit.workbench_fixtures import FixtureAsr, FixtureChat, FixtureSource, fixture_select
    from clipkit.workbench_http import create_server

    class BlockedAsr(FixtureAsr):
        def transcribe(self, audio_path, *, language="ja"):
            threading.Event().wait(timeout=90)
            raise AssertionError("the test did not stop the process")

    with Workbench(runs_dir, source=FixtureSource(), asr=BlockedAsr(),
                   llm=FixtureChat(), select=fixture_select) as workbench:
        with create_server(workbench, port=0) as server:
            ready.send(server.server_port)
            ready.close()
            server.serve_forever()


def test_stopping_the_app_preserves_delivery_but_does_not_resume_processing(tmp_path, ffmpeg_available):
    from clipkit.workbench_fixtures import FIXTURE_LINK, fixture_workbench

    runs_dir = tmp_path / "runs"
    with running(fixture_workbench(runs_dir)) as port:
        assert start(port, FIXTURE_LINK)[0] == 202
        completed = finished(port)
        clip, = completed["clips"]
        status, _, original = request(port, "GET", clip["preview_url"])
        assert status == 200

    context = multiprocessing.get_context("spawn")
    receiver, sender = context.Pipe(duplex=False)
    process = context.Process(target=_serve_blocked_fixture, args=(runs_dir, sender))
    process.start()
    sender.close()
    try:
        assert receiver.poll(15), "fixture HTTP process did not start"
        port = receiver.recv()
        status, _, receipt = start(port, FIXTURE_LINK)
        assert status == 202, receipt
        run_id = json.loads(receipt)["run"]["id"]
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            before = current(port)
            stages = {row["id"]: row["status"] for row in before["stages"]}
            if stages["transcribe"] == "running":
                break
            time.sleep(0.02)
        else:
            pytest.fail(f"未到达日语转写：{before}")
        assert before["id"] == run_id and before["status"] == "running"
        assert stages["audio"] == "done" and stages["coarse"] == "pending"
    finally:
        receiver.close()
        process.kill()
        process.join(timeout=10)
    assert process.exitcode not in (0, None)

    with running(fixture_workbench(runs_dir)) as port:
        stopped = current(port)
        assert stopped["id"] == run_id and stopped["source_id"] == before["source_id"]
        assert stopped["status"] == "incomplete" and stopped["delivered"] == 0
        assert "中断" in stopped["message"] and "未自动继续" in stopped["message"]
        assert not stopped["can_resume"] and resume(port, stopped["id"])[0] == 409
        assert {row["id"]: row["status"] for row in stopped["stages"]} == {
            **stages, "transcribe": "interrupted",
        }
        assert details(port, completed["id"]) == completed
        assert request(port, "GET", clip["download_url"])[2] == original


def test_two_clients_cannot_admit_two_jobs_and_a_fresh_client_reattaches(tmp_path, ffmpeg_available):
    from clipkit.workbench import Workbench
    from clipkit.workbench_fixtures import (
        FIXTURE_LINK, FixtureAsr, FixtureChat, FixtureSource, fixture_select,
    )

    entered = threading.Event()
    release = threading.Event()
    simultaneous = threading.Barrier(2)

    class BlockedAsr(FixtureAsr):
        def transcribe(self, audio_path, *, language="ja"):
            entered.set()
            if not release.wait(timeout=15):
                raise AssertionError("the test did not release ASR")
            return super().transcribe(audio_path, language=language)

    def submit(port):
        simultaneous.wait(timeout=5)
        return start(port, FIXTURE_LINK)

    workbench = Workbench(tmp_path / "runs", source=FixtureSource(), asr=BlockedAsr(),
                          llm=FixtureChat(), select=fixture_select)
    with running(workbench) as port:
        try:
            with ThreadPoolExecutor(max_workers=2) as clients:
                calls = [clients.submit(submit, port) for _ in range(2)]
                accepted, rejected = sorted((call.result() for call in calls), key=lambda response: response[0])
            assert accepted[0] == 202 and rejected[0] == 409
            assert "正在处理" in json.loads(rejected[2])["error"]
            run_id = json.loads(accepted[2])["run"]["id"]
            assert entered.wait(timeout=10)
            reattached = current(port)
            assert reattached["id"] == run_id and reattached["status"] == "running"
            assert {row["id"]: row["status"] for row in reattached["stages"]}["transcribe"] == "running"
            assert [row["id"] for row in recent(port)] == [run_id]
        finally:
            release.set()
        delivered = finished(port)
        assert delivered["id"] == run_id and delivered["status"] == "completed"
        assert delivered["delivered"] == 1
        assert [row["id"] for row in recent(port)] == [run_id]
