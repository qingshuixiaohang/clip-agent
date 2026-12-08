import http.client
import json
import shutil
import subprocess
import threading
import time
from contextlib import contextmanager

import pytest


def request(port, method, path, *, body=None, headers=None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        return response.status, response.headers, response.read()
    finally:
        connection.close()


def start(port, link, count=1):
    return request(
        port, "POST", "/api/run",
        body=json.dumps({"link": link, "count": count}),
        headers={"Content-Type": "application/json"},
    )


def resume(port, run_id, *, body="{}", headers=None):
    return request(port, "POST", f"/api/runs/{run_id}/resume", body=body,
                   headers={"Content-Type": "application/json", **(headers or {})})


@contextmanager
def running(workbench):
    from clipkit.workbench_http import create_server

    with workbench, create_server(workbench, port=0) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join()


def current(port):
    status, _, body = request(port, "GET", "/api/run")
    assert status == 200, body
    return json.loads(body)["run"]


def finished(port):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        snapshot = current(port)
        if snapshot["status"] not in {"queued", "running"}:
            return snapshot
        time.sleep(0.02)
    pytest.fail(f"剪辑台任务未结束：{snapshot}")


@pytest.fixture
def ffmpeg_available():
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg/ffprobe 未安装")


def test_one_click_delivers_one_playable_mp4_from_the_fixture_link(tmp_path, ffmpeg_available):
    from clipkit.workbench_fixtures import fixture_workbench

    with running(fixture_workbench(tmp_path / "runs")) as port:
        status, headers, page = request(port, "GET", "/")
        assert status == 200 and headers.get_content_type() == "text/html"
        assert b'<video ' in page and "一键剪" in page.decode()

        status, _, body = request(port, "GET", "/api/run")
        assert status == 200
        initial = json.loads(body)
        assert initial["run"] is None
        assert initial["fixture_link"].startswith("https://www.bilibili.com/video/BV")

        status, _, body = start(port, initial["fixture_link"])
        assert status == 202, body
        submitted = json.loads(body)["run"]
        assert submitted["status"] == "queued" and submitted["delivered"] == 0
        snapshot = finished(port)
        assert snapshot["id"] == submitted["id"]
        assert snapshot["status"] == "completed", snapshot
        assert snapshot["delivered"] == snapshot["count"] == len(snapshot["clips"]) == 1
        assert snapshot["stages"] == [
            {"id": stage, "status": "done"}
            for stage in (
                "source", "probe", "audio", "transcribe", "coarse", "select",
                "translate", "subtitles", "render", "check",
            )
        ]
        clip, = snapshot["clips"]
        status, headers, media = request(port, "GET", clip["preview_url"])
        assert status == 200 and headers.get_content_type() == "video/mp4"
        status, headers, saved = request(port, "GET", clip["download_url"])
        assert status == 200
        assert headers["Content-Disposition"].startswith("attachment;")
        assert saved == media

    downloaded = tmp_path / "saved.mp4"
    downloaded.write_bytes(saved)
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(downloaded)],
        check=True, capture_output=True, text=True,
    )
    info = json.loads(probe.stdout)
    assert {stream["codec_name"] for stream in info["streams"]} == {"h264", "aac"}
    assert float(info["format"]["duration"]) == pytest.approx(12.0, abs=0.10)


def test_page_defaults_to_three_and_run_entry_accepts_only_one_to_ten(tmp_path, ffmpeg_available):
    from clipkit.workbench_fixtures import FIXTURE_LINK, fixture_workbench

    runs_dir = tmp_path / "runs"
    with running(fixture_workbench(runs_dir)) as port:
        for count in (0, -1, 11, 1.5, 3.0, True, "5", None):
            status, _, body = start(port, FIXTURE_LINK, count)
            assert status == 400, (count, body)
        assert current(port) is None and not runs_dir.exists()

        status, _, body = start(port, FIXTURE_LINK, 10)
        assert status == 202, body
        assert json.loads(body)["run"]["count"] == 10

        _, _, page = request(port, "GET", "/")
        assert b'<input id="count" type="number" required min="1" max="10" step="1" value="3">' in page


def test_player_can_seek_with_byte_ranges(tmp_path, ffmpeg_available):
    from clipkit.workbench_fixtures import FIXTURE_LINK, fixture_workbench

    with running(fixture_workbench(tmp_path / "runs")) as port:
        assert start(port, FIXTURE_LINK)[0] == 202
        clip, = finished(port)["clips"]
        url = clip["preview_url"]
        status, _, full = request(port, "GET", url)
        assert status == 200

        status, headers, data = request(port, "HEAD", url)
        assert status == 200 and data == b""
        assert int(headers["Content-Length"]) == len(full)
        assert headers["Accept-Ranges"] == "bytes"

        for spec, offset, end in (("bytes=13-29", 13, 29),
                                  ("bytes=-11", len(full) - 11, len(full) - 1),
                                  (f"bytes={len(full) - 5}-", len(full) - 5, len(full) - 1)):
            status, headers, data = request(port, "GET", url, headers={"Range": spec})
            assert status == 206
            assert headers["Content-Range"] == f"bytes {offset}-{end}/{len(full)}"
            assert data == full[offset:end + 1]

        status, headers, _ = request(port, "GET", url, headers={"Range": f"bytes={len(full)}-"})
        assert status == 416
        assert headers["Content-Range"] == f"bytes */{len(full)}"


def test_only_the_local_page_and_supported_fixture_can_start_a_run(tmp_path):
    from clipkit.workbench_fixtures import FIXTURE_LINK, fixture_workbench

    runs_dir = tmp_path / "runs"
    with running(fixture_workbench(runs_dir)) as port:
        body = json.dumps({"link": FIXTURE_LINK, "count": 1})
        for headers in (
            {"Host": "foreign.invalid"},
            {"Origin": "https://foreign.invalid"},
            {"Sec-Fetch-Site": "cross-site"},
        ):
            status, response_headers, _ = request(
                port, "POST", "/api/run", body=body,
                headers={**headers, "Content-Type": "application/json"},
            )
            assert status == 403
            assert "Access-Control-Allow-Origin" not in response_headers
        assert request(port, "POST", "/api/run", body=body)[0] == 415
        assert start(port, "file:///outside.mp4")[0] == 400
        assert start(port, "https://www.bilibili.com/video/BV1CL4P1K7iT/?p=2")[0] == 400
        assert request(port, "GET", "/media/%2e%2e/source.mp4")[0] == 404
        assert request(port, "GET", f"/media/{'0' * 32}/{'0' * 32}.mp4")[0] == 404
        assert current(port) is None
    assert not runs_dir.exists()


def test_delivery_keeps_the_source_preparation_and_selection_for_editing(tmp_path, ffmpeg_available):
    from clipkit.workbench_fixtures import FIXTURE_LINK, fixture_workbench

    runs_dir = tmp_path / "runs"
    with running(fixture_workbench(runs_dir)) as port:
        assert start(port, FIXTURE_LINK)[0] == 202
        run = finished(port)
        clip, = run["clips"]

        run_dir = runs_dir / run["id"]
        manifest = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
        source = manifest["source"]
        preparation = manifest["preparation"]
        selection = manifest["selection"]
        assert source["link"] == FIXTURE_LINK and source["page"] == 1
        assert source["id"] == run["source_id"] == selection["source_id"]
        assert manifest["clip"]["id"] == clip["id"]
        assert manifest["clip"]["selection_id"] == clip["selection_id"] == selection["id"]
        assert clip["source_range"] == {"start": 3.0, "end": 15.0}

        def read_record(key):
            return json.loads((run_dir / key).read_text(encoding="utf-8"))

        recorded = read_record(selection["record"])
        assert recorded["video_fingerprint"] == preparation["source_fingerprint"]
        candidates = read_record(preparation["candidates"])["candidates"]
        assert recorded["candidate_id"] in {row["id"] for row in candidates}
        assert read_record(preparation["transcript"])["segments"][0]["text"] == "あれ、何か光ってる。"
        assert read_record(manifest["clip"]["check"])["ok"] is True
        assert (run_dir / source["media"]).is_file()

        status, _, output = request(port, "GET", clip["preview_url"])
        assert status == 200 and output == (run_dir / manifest["clip"]["media"]).read_bytes()
        assert str(runs_dir) not in json.dumps(run) and "artifacts/" not in json.dumps(run)
        assert request(port, "GET", f"/media/{run['id']}/{source['id']}.mp4")[0] == 404
        assert start(port, FIXTURE_LINK)[0] == 202
        another = finished(port)
        assert another["id"] != run["id"] and another["source_id"] != run["source_id"]
        assert request(port, "GET", clip["preview_url"])[2] == output


def test_a_real_self_check_failure_cannot_deliver_an_mp4(tmp_path, partly_silent_video):
    from clipkit.selection import select_moment
    from clipkit.workbench import Workbench
    from clipkit.workbench_fixtures import FIXTURE_LINK, FixtureAsr, FixtureChat, FixtureSource

    class SilentRangeSource(FixtureSource):
        def acquire(self, source, destination):
            shutil.copyfile(partly_silent_video, destination)

    def select_silent_range(job_dir):
        select_moment(job_dir, start=9.5, end=20, title="测试静音片段",
                      reason="覆盖静音自检", evidence=["見て、色が変わった！"])

    runs_dir = tmp_path / "runs"
    workbench = Workbench(runs_dir, source=SilentRangeSource(), asr=FixtureAsr(),
                          llm=FixtureChat(), select=select_silent_range)
    with running(workbench) as port:
        assert start(port, FIXTURE_LINK)[0] == 202
        run = finished(port)
        assert run["status"] == "incomplete", run
        assert run["delivered"] == 0 and run["clips"] == []
        assert run["stages"][-1] == {"id": "check", "status": "failed"}
        assert "音量过低" in run["message"]
        run_dir = runs_dir / run["id"]
        manifest = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
        assert "selection" in manifest and "clip" not in manifest


def test_processing_survives_a_closed_connection_and_hides_provider_errors(tmp_path, ffmpeg_available):
    from clipkit.workbench import Workbench
    from clipkit.workbench_fixtures import (
        FIXTURE_LINK, FixtureAsr, FixtureChat, FixtureSource, fixture_select,
    )

    entered = threading.Event()
    release = threading.Event()
    private = "test-key-not-for-clients"

    class BlockedAsr(FixtureAsr):
        def transcribe(self, audio_path, *, language="ja"):
            entered.set()
            if not release.wait(timeout=10):
                raise AssertionError("test did not release the ASR fixture")
            raise RuntimeError(f"{private}: {audio_path}")

    workbench = Workbench(tmp_path / "runs", source=FixtureSource(), asr=BlockedAsr(),
                          llm=FixtureChat(), select=fixture_select)
    with running(workbench) as port:
        # start() closes its connection; a new client sees the same active run.
        status, _, receipt = start(port, FIXTURE_LINK)
        try:
            assert status == 202 and entered.wait(timeout=10)
            run = current(port)
            assert run["id"] == json.loads(receipt)["run"]["id"]
            assert run["delivered"] == 0
            stages = {stage["id"]: stage["status"] for stage in run["stages"]}
            assert stages["audio"] == "done" and stages["transcribe"] == "running"
            assert stages["select"] == "pending"
            assert start(port, FIXTURE_LINK)[0] == 409
        finally:
            release.set()
        failed = finished(port)
        assert failed["id"] == run["id"] and failed["status"] == "incomplete"
        assert failed["delivered"] == 0 and not failed["clips"]
        assert {s["id"]: s["status"] for s in failed["stages"]}["transcribe"] == "failed"
        body = json.dumps(failed)
        assert private not in body and "Traceback" not in body and "chunk_" not in body


def test_agent_with_no_usable_workbench_moments_leaves_the_request_incomplete(tmp_path, ffmpeg_available):
    from clipkit.selection import reject_moment
    from clipkit.workbench import Workbench
    from clipkit.workbench_fixtures import FIXTURE_LINK, FixtureAsr, FixtureChat, FixtureSource

    def reject(job_dir):
        reject_moment(job_dir, reason="没有值得剪的时刻", evidence=["あれ、何か光ってる。"])

    workbench = Workbench(tmp_path / "runs", source=FixtureSource(), asr=FixtureAsr(),
                          llm=FixtureChat(), select=reject)
    with running(workbench) as port:
        assert start(port, FIXTURE_LINK)[0] == 202
        run = finished(port)
        assert run["status"] == "incomplete" and run["delivered"] == 0 and not run["clips"]
        stages = {stage["id"]: stage["status"] for stage in run["stages"]}
        assert stages["select"] == "done" and stages["translate"] == "pending"
        assert "没有更多" in run["message"] and "整场不剪" not in run["message"]
