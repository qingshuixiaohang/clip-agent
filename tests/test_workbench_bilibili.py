import io
import json
import shutil
import subprocess
import threading
from contextlib import contextmanager
from email.message import Message
from queue import Queue
from urllib.parse import parse_qs, urlsplit

import pytest

from clipkit.workbench import Workbench
from clipkit.workbench_fixtures import FixtureAsr, FixtureChat, fixture_select
from test_workbench import current, finished, request, running, start
from test_workbench_trim import audio_pitch_at, export_range, post, wait_for


BVID = "BV1CL4P1K7iT"
LINK = f"https://www.bilibili.com/video/{BVID}/"
CDN = "https://upos-test.bilivideo.com"


class Response(io.BytesIO):
    def __init__(self, body=b"", *, status=200, headers=None):
        super().__init__(body)
        self.status = status
        self.headers = Message()
        for key, value in {"Content-Length": str(len(body)), **(headers or {})}.items():
            self.headers[key] = value


class BilibiliTransport:
    def __init__(self, streams=(b"not a video", b"not an audio track"), *, duration=18):
        self.duration = duration
        self.pages = [{"page": 1, "cid": 611, "part": "前半", "duration": duration}]
        self.rights = {"download": 1}
        self.view_fields = {}
        self.extra_video_tracks = []
        self.streams = streams
        self.media_by_path = {}
        self.requests = []
        self.play_requests = []
        self.downloads = []
        self.on_download = lambda: None

    def __call__(self, url):
        self.requests.append(url)
        target = urlsplit(url)
        if target.netloc == "api.bilibili.com":
            query = parse_qs(target.query)
            if target.path == "/x/web-interface/view":
                assert query == {"bvid": [BVID]}
                payload = {"bvid": BVID, "state": 0, "rights": self.rights, "pages": self.pages, **self.view_fields}
            else:
                assert target.path == "/x/player/playurl"
                assert query["bvid"] == [BVID]
                cid = int(query["cid"][0])
                self.play_requests.append(cid)
                payload = {"timelength": self.duration * 1000, "quality": 32, "dash": {
                    "video": [{"id": 32, "codecs": "avc1.64001F", "baseUrl": f"{CDN}/{cid}.video"},
                              *self.extra_video_tracks],
                    "audio": [{"id": 30280, "codecs": "mp4a.40.2", "base_url": f"{CDN}/{cid}.audio"}],
                }}
            return Response(json.dumps({"code": 0, "data": payload}).encode())
        assert target.netloc == "upos-test.bilivideo.com", url
        self.downloads.append(target.path)
        self.on_download()
        default = self.streams[0 if target.path.endswith(".video") else 1]
        return Response(self.media_by_path.get(target.path, default))


@pytest.fixture(scope="module")
def dash_streams(tmp_path_factory):
    return synthesize_dash(tmp_path_factory.mktemp("dash"), 18)


def synthesize_dash(folder, duration, *, tone=523):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg/ffprobe 未安装")
    video, audio = folder / "picture.mp4", folder / "sound.m4a"
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error",
         "-f", "lavfi", "-i", f"testsrc2=size=320x180:rate=24:duration={duration}",
         "-f", "lavfi", "-i", f"sine=frequency={tone}:duration={duration}",
         "-map", "0:v", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video),
         "-map", "1:a", "-c:a", "aac", str(audio)],
        check=True, capture_output=True, timeout=20,
    )
    return video.read_bytes(), audio.read_bytes()


class ModelCalls:
    def __init__(self):
        self.calls = []

    def workbench(self, runs_dir, transport):
        from clipkit.bilibili import BilibiliSource

        calls = self.calls

        class Asr(FixtureAsr):
            def transcribe(self, audio_path, *, language="ja"):
                calls.append("ASR")
                return super().transcribe(audio_path, language=language)

        class Chat(FixtureChat):
            def complete_json(self, system, user):
                calls.append("LLM")
                return super().complete_json(system, user)

        def select(job_dir):
            calls.append("Agent")
            fixture_select(job_dir)

        return Workbench(runs_dir, source=BilibiliSource(open_url=transport),
                         asr=Asr(), llm=Chat(), select=select)


def decode_mp4(tmp_path, name, media, seconds):
    path = tmp_path / name
    path.write_bytes(media)
    probed = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
        check=True, capture_output=True, timeout=10,
    )
    info = json.loads(probed.stdout)
    assert {stream["codec_name"] for stream in info["streams"]} == {"h264", "aac"}
    assert float(info["format"]["duration"]) == pytest.approx(seconds, abs=0.1)
    subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-i", str(path), "-f", "null", "-"],
                   check=True, capture_output=True, timeout=20)


def test_one_p_downloads_before_paid_work_and_delivers_original_and_clip(tmp_path, dash_streams):
    transport = BilibiliTransport(dash_streams)
    transport.extra_video_tracks = [{
        "id": 80, "codecs": "avc1.64001F", "baseUrl": f"{CDN}/higher-quality.video",
    }]
    models = ModelCalls()
    downloading, release = threading.Event(), threading.Event()

    def wait_for_download():
        downloading.set()
        assert release.wait(10)

    transport.on_download = wait_for_download
    with running(models.workbench(tmp_path / "runs", transport)) as port:
        status, _, body = start(port, LINK + "?spm_id_from=tracking")
        try:
            assert status == 202, body
            assert downloading.wait(10)
            run = current(port)
            assert run["id"] == json.loads(body)["run"]["id"]
            assert run["stages"][0] == {"id": "source", "status": "running"}
            assert not run["source_preview_url"] and models.calls == []
        finally:
            release.set()
        run = finished(port)
        assert run["status"] == "completed", run
        assert run["link"] == LINK + "?p=1"
        assert run["delivered"] == 1
        original_url = run["source_preview_url"]
        assert run["source_id"] in original_url and run["id"] in original_url
        status, headers, original = request(port, "GET", original_url)
        assert status == 200 and headers.get_content_type() == "video/mp4"
        clip, = run["clips"]
        status, headers, saved = request(port, "GET", clip["download_url"])
        assert status == 200 and headers["Content-Disposition"].startswith("attachment;")
        assert request(port, "GET", clip["preview_url"])[2] == saved
        assert request(port, "GET", original_url, headers={"Origin": "https://foreign.invalid"})[0] == 403
        assert request(port, "GET", original_url.replace(run["source_id"], clip["id"]))[0] == 404
        status, _, initial_bytes = request(port, "GET", original_url, headers={"Range": "bytes=0-127"})
        assert status == 206 and initial_bytes == original[:128]
        assert str(tmp_path) not in json.dumps(run) and CDN not in json.dumps(run)

    with running(models.workbench(tmp_path / "runs", transport)) as reopened:
        assert current(reopened)["source_id"] == run["source_id"]
        assert request(reopened, "GET", original_url)[2] == original

    assert transport.play_requests == [611]
    assert transport.downloads == ["/611.video", "/611.audio"]
    assert {"ASR", "LLM", "Agent"} == set(models.calls)
    decode_mp4(tmp_path, "original.mp4", original, 18)
    decode_mp4(tmp_path, "saved.mp4", saved, 12)


def test_stop_during_video_download_prevents_audio_request_and_paid_preparation(tmp_path, dash_streams):
    from test_workbench_stop import stop

    transport = BilibiliTransport(dash_streams)
    models = ModelCalls()
    downloading, release = threading.Event(), threading.Event()

    def pause_video():
        if transport.downloads == ["/611.video"]:
            downloading.set()
            assert release.wait(10)

    transport.on_download = pause_video
    with running(models.workbench(tmp_path / "runs", transport)) as port:
        assert start(port, LINK)[0] == 202
        try:
            assert downloading.wait(10)
            live = current(port)
            assert live["stages"][0] == {"id": "source", "status": "running"}
            assert stop(port, live["id"])[0] == 202
        finally:
            release.set()
        final = finished(port)
        assert final["status"] == "incomplete" and final["reason_code"] == "manual_stop", final
        assert transport.downloads == ["/611.video"]
        assert final["source_preview_url"] is None and final["spent_usd"] == 0.0
        assert models.calls == []


def test_multi_p_choice_binds_direct_and_ai_seeded_trims_to_their_originals(tmp_path, dash_streams):
    transport = BilibiliTransport(dash_streams)
    transport.pages.insert(0, {"page": 2, "cid": 922, "part": "后半", "duration": 18})
    _, transport.media_by_path["/922.audio"] = synthesize_dash(tmp_path, 18, tone=880)
    models = ModelCalls()
    with running(models.workbench(tmp_path / "runs", transport)) as port:
        status, _, auto_choice = start(port, LINK)
        assert status == 422, auto_choice
        status, _, manual_choice = post(port, "/api/source", {"link": LINK})
        assert status == 422 and json.loads(manual_choice) == json.loads(auto_choice)
        choices = json.loads(manual_choice)["pages"]
        assert choices == [
            {"page": 1, "title": "前半", "link": LINK + "?p=1"},
            {"page": 2, "title": "后半", "link": LINK + "?p=2"},
        ]
        assert post(port, "/api/source", {"link": LINK + "?p=3"})[0] == 400
        assert current(port) is None
        assert models.calls == transport.play_requests == transport.downloads == []

        status, _, body = post(port, "/api/source", {"link": choices[0]["link"]})
        assert status == 202, body
        source_id = json.loads(body)["source"]["id"]
        direct = wait_for(port, f"/api/source/{source_id}", "source", "queued", "preparing")
        assert direct["status"] == "ready" and direct["link"] == LINK + "?p=1", direct
        assert request(port, "HEAD", direct["preview_url"])[0] == 200
        assert transport.play_requests == [611] and models.calls == []
        manual = export_range(port, direct["id"], 6.4, 12.8)
        assert manual["status"] == "completed" and manual["source_id"] == direct["id"], manual
        status, _, direct_mp4 = request(port, "GET", manual["download_url"])
        assert status == 200 and current(port) is None and "Agent" not in models.calls

        assert start(port, choices[1]["link"])[0] == 202
        run = finished(port)
        assert run["status"] == "completed" and run["link"] == LINK + "?p=2", run
        clip, = run["clips"]
        assert clip["source_id"] == run["source_id"] != direct["id"]
        original = wait_for(port, f"/api/source/{clip['source_id']}", "source")
        assert original["status"] == "ready" and original["link"] == LINK + "?p=2", original
        assert original["preview_url"] == run["source_preview_url"] != clip["preview_url"]
        assert request(port, "HEAD", original["preview_url"])[0] == 200
        assert request(port, "HEAD", original["preview_url"].replace(original["id"], direct["id"]))[0] == 404
        calls_before = models.calls.copy()
        seeded = export_range(port, original["id"], **clip["source_range"])
        assert seeded["status"] == "completed" and seeded["source_id"] == original["id"], seeded
        assert seeded["source_ranges"] == [clip["source_range"]] and models.calls == calls_before
        status, _, seeded_mp4 = request(port, "GET", seeded["download_url"])
        assert status == 200
        assert transport.play_requests == [611, 922]
        assert transport.downloads == ["/611.video", "/611.audio", "/922.video", "/922.audio"]

    decode_mp4(tmp_path, "direct-p1.mp4", direct_mp4, 6.4)
    decode_mp4(tmp_path, "seeded-p2.mp4", seeded_mp4, 12)
    assert audio_pitch_at(tmp_path / "direct-p1.mp4", 1) == pytest.approx(523, abs=10)
    assert audio_pitch_at(tmp_path / "seeded-p2.mp4", 1) == pytest.approx(880, abs=10)


@pytest.mark.parametrize("suffix", ["?p=3", "?p=0", "?p=", "?p=2.5", "?p=1&p=2"])
def test_invalid_explicit_p_is_never_replaced_by_another_page(tmp_path, suffix):
    transport = BilibiliTransport()
    transport.pages.append({"page": 2, "cid": 922})
    models = ModelCalls()
    with running(models.workbench(tmp_path / "runs", transport)) as port:
        status, _, body = start(port, LINK + suffix)
        assert status == 400 and "分 P" in json.loads(body)["error"]
        assert current(port) is None
    assert models.calls == transport.play_requests == transport.downloads == []


@pytest.mark.parametrize("destination,valid", [
    ("//www.bilibili.com/video/BV1CL4P1K7iT/?p=2&from=share", True),
    ("https://www.bilibili.com/video/BV1CL4P1K7iT/?p=1", False),
    ("http://127.0.0.1/private", False),
    ("https://www.bilibili.com.evil.invalid/video/BV1CL4P1K7iT/", False),
    ("https://live.bilibili.com/123", False),
])
def test_short_link_can_only_resolve_to_its_unambiguous_video_page(tmp_path, destination, valid):
    transport = BilibiliTransport()  # Intentionally no media, only test resolution.
    transport.pages.append({"page": 2, "cid": 922})
    short_requests = []

    def open_url(url):
        if url == "https://b23.tv/Xa123bC":
            short_requests.append(url)
            return Response(status=302, headers={"Location": destination})
        if url.startswith(CDN + "/"):
            return Response(status=503)
        return transport(url)

    models = ModelCalls()
    with running(models.workbench(tmp_path / "runs", open_url)) as port:
        status, _, body = start(port, "https://b23.tv/Xa123bC?p=2")
        assert short_requests == ["https://b23.tv/Xa123bC"]
        if valid:
            assert status == 202 and json.loads(body)["run"]["link"] == LINK + "?p=2", body
            assert finished(port)["status"] == "incomplete"
            assert transport.play_requests == [922]
        else:
            assert status == 400, body
            assert current(port) is None and transport.requests == []
    assert models.calls == []


@pytest.mark.parametrize("view_fields", [
    {"is_upower_exclusive": True},
    {"rights": {"download": 0}},
    {"rights": {"download": 1, "pay": 1}},
])
def test_restricted_view_is_rejected_before_play_or_models(tmp_path, view_fields):
    transport = BilibiliTransport()
    transport.view_fields = view_fields
    models = ModelCalls()
    with running(models.workbench(tmp_path / "runs", transport)) as port:
        status, _, body = start(port, LINK)
        assert status == 400 and "限制" in json.loads(body)["error"]
        assert current(port) is None
    assert transport.play_requests == transport.downloads == models.calls == []


def test_partial_but_decodable_download_never_starts_asr(tmp_path, dash_streams):
    # Video and audio are independently valid MP4 tracks, but the audio
    # response stopped well before the end of the selected P.
    audio, cut = tmp_path / "audio.m4a", tmp_path / "cut.m4a"
    audio.write_bytes(dash_streams[1])
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(audio), "-t", "3", "-c", "copy", str(cut)],
                   check=True, capture_output=True, timeout=10)
    models = ModelCalls()
    transport = BilibiliTransport((dash_streams[0], cut.read_bytes()))
    with running(models.workbench(tmp_path / "runs", transport)) as port:
        assert start(port, LINK)[0] == 202
        failed = finished(port)
        assert failed["status"] == "incomplete" and "不完整" in failed["message"], failed
        assert failed["stages"][0] == {"id": "source", "status": "failed"}
        assert not failed["source_preview_url"] and not failed["clips"]
    assert not models.calls


@pytest.mark.parametrize("link", [
    "file:///C:/outside.mp4",
    "https://live.bilibili.com/123",
    f"https://www.bilibili.com@127.0.0.1/video/{BVID}/",
    f"https://www.bilibili.com:8000/video/{BVID}/",
    f"https://www.bilibili.com.evil.invalid/video/{BVID}/",
])
def test_unsupported_link_never_contacts_an_upstream(tmp_path, link):
    transport = BilibiliTransport()
    models = ModelCalls()
    with running(models.workbench(tmp_path / "runs", transport)) as port:
        assert start(port, link)[0] == 400
        assert current(port) is None
    assert transport.requests == models.calls == []


@pytest.mark.parametrize("failure", ["foreign-url", "cdn-redirect", "incomplete-body", "not-media", "preview"])
def test_unsupported_or_failed_streams_never_trigger_models(tmp_path, dash_streams, failure):
    transport = BilibiliTransport(dash_streams)
    outside = "https://127.0.0.1/private?token=never-echo-this"
    downloads = []

    def open_url(url):
        if url.startswith(CDN + "/"):
            downloads.append(url)
            if failure == "cdn-redirect":
                return Response(status=302, headers={"Location": outside})
            if failure == "incomplete-body":
                return Response(b"truncated", headers={"Content-Length": "100"})
            if failure == "not-media":
                return Response(b"not an MP4")
        assert url != outside, "attempted to visit an untrusted URL"
        response = transport(url)
        if "/x/player/playurl?" in url and failure in {"foreign-url", "preview"}:
            with response:
                payload = json.load(response)
            if failure == "foreign-url":
                payload["data"]["dash"]["video"][0]["baseUrl"] = outside
            else:
                payload["data"]["is_preview"] = 1
            return Response(json.dumps(payload).encode())
        return response

    models = ModelCalls()
    with running(models.workbench(tmp_path / "runs", open_url)) as port:
        assert start(port, LINK)[0] == 202
        run = finished(port)
        assert run["status"] == "incomplete" and run["stages"][0]["status"] == "failed"
        assert not run["source_preview_url"] and run["clips"] == []
        assert "never-echo-this" not in run["message"] and str(tmp_path) not in run["message"]
        assert "查看详细信息" not in run["message"], run["message"]
    assert not models.calls
    if failure in {"foreign-url", "preview"}:
        assert downloads == []


def test_under_ten_seconds_never_starts_paid_preparation(tmp_path, tiny_video):
    video, audio = tmp_path / "short.mp4", tmp_path / "short.m4a"
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(tiny_video), "-map", "0:v", "-c", "copy", str(video),
                    "-map", "0:a", "-c", "copy", str(audio)], check=True, capture_output=True, timeout=10)
    transport = BilibiliTransport((video.read_bytes(), audio.read_bytes()))
    transport.pages[0]["duration"] = 2

    def open_url(url):
        response = transport(url)
        if "/x/player/playurl?" in url:
            with response:
                payload = json.load(response)
            payload["data"]["timelength"] = 2000
            return Response(json.dumps(payload).encode())
        return response

    models = ModelCalls()
    with running(models.workbench(tmp_path / "runs", open_url)) as port:
        assert start(port, LINK)[0] == 202
        run = finished(port)
        assert run["status"] == "incomplete" and "不足 10 秒" in run["message"]
        assert not run["source_preview_url"]
    assert models.calls == []


@contextmanager
def cli_running(monkeypatch, *args):
    from clipkit import workbench_http
    from clipkit.cli import main

    bound = Queue()
    create_server = workbench_http.create_server

    def observe_server(*args, **kwargs):
        server = create_server(*args, **kwargs)
        bound.put(server)
        return server

    def launch():
        try:
            bound.put(main(["workbench", "--port", "0", *map(str, args)]))
        except BaseException as exc:
            bound.put(exc)

    # Observe the chosen ephemeral port and shut down the actual listening
    # server at the end; HTTP requests still use the real adapter.
    monkeypatch.setattr(workbench_http, "create_server", observe_server)
    thread = threading.Thread(target=launch, daemon=True)
    thread.start()
    server = bound.get(timeout=10)
    assert hasattr(server, "server_port"), f"workbench CLI failed to start: {server!r}"
    try:
        yield server.server_port
    finally:
        server.shutdown()
        thread.join(timeout=10)
    assert bound.get(timeout=1) == 0


def configure_model_substitutes(monkeypatch, fake_asr, fake_llm, asr_rate="10"):
    fake_asr.segments_every = 2.0
    for name, value in {
        "CLIPKIT_ASR_PROVIDER": "http",
        "CLIPKIT_ASR_BASE_URL": f"http://127.0.0.1:{fake_asr.server_port}/v1",
        "CLIPKIT_ASR_MODEL": "workbench-asr",
        "CLIPKIT_ASR_PRICE_PER_HOUR_USD": asr_rate,
        "CLIPKIT_LLM_BASE_URL": f"http://127.0.0.1:{fake_llm.server_port}/v1",
        "CLIPKIT_LLM_MODEL": "workbench-chat",
        "CLIPKIT_LLM_PRICE_INPUT_PER_1M_USD": "1",
        "CLIPKIT_LLM_PRICE_OUTPUT_PER_1M_USD": "2",
        "CLIPKIT_AGENT_MODEL": "workbench-agent",
        "CLIPKIT_AGENT_PRICE_INPUT_PER_1M_USD": "3",
        "CLIPKIT_AGENT_PRICE_OUTPUT_PER_1M_USD": "4",
        "CLIPKIT_LLM_API_KEY": "model-key-must-stay-on-server",
        "CLIPKIT_TEST_ASR_KEY": "asr-key-must-stay-on-server",
    }.items():
        monkeypatch.setenv(name, value)


@pytest.mark.parametrize("asr_rate", ["10", "999"])
def test_live_cli_uses_configured_models_and_prices(
    tmp_path, dash_streams, monkeypatch, fake_asr, fake_llm, asr_rate,
):
    from clipkit import bilibili
    from test_agent import _fake_command

    configure_model_substitutes(monkeypatch, fake_asr, fake_llm, asr_rate)
    monkeypatch.setenv("CLIPKIT_TEST_CLIP_COUNT", "1")
    monkeypatch.setenv("CLIPKIT_TEST_OMIT_CORE", "0")
    transport = BilibiliTransport(dash_streams)
    monkeypatch.setattr(bilibili, "_anonymous_get", transport)
    fake_agent = _fake_command(tmp_path, '''
import os, sys
assert sys.argv[sys.argv.index("--model") + 1] == "workbench-agent"
assert sys.argv[sys.argv.index("--max-budget-usd") + 1] == "0.1200"
assert os.getcwd() == os.environ["CLIPKIT_JOB_DIR"]
assert "CLIPKIT_LLM_API_KEY" not in os.environ
assert "CLIPKIT_TEST_ASR_KEY" not in os.environ
''' + _BATCH_AGENT)
    runs = tmp_path / "runs"
    with cli_running(monkeypatch, "--runs-dir", runs, "--claude-command", fake_agent,
                     "--agent-max-budget-usd", "0.12", "--asr-api-key-env", "CLIPKIT_TEST_ASR_KEY") as port:
        status, _, body = request(port, "GET", "/api/run")
        assert status == 200 and json.loads(body)["fixture_link"] is None
        assert start(port, LINK)[0] == 202
        run = finished(port)
        assert "must-stay-on-server" not in json.dumps(run)
        if asr_rate == "999":
            assert run["status"] == "incomplete" and run["clips"] == [], run
            assert run["source_preview_url"]
            assert {s["id"]: s["status"] for s in run["stages"]}["transcribe"] == "failed"
            assert fake_asr.calls == fake_llm.calls == []
            return
        assert run["status"] == "completed", run
        clip, = run["clips"]
        status, _, saved = request(port, "GET", clip["download_url"])
        assert status == 200

    assert len(fake_asr.calls) == 1
    assert {call["task"] for call in fake_llm.calls} == {"coarse", "glossary", "translate"}
    assert all(call["model"] == "workbench-chat" for call in fake_llm.calls)
    run_dir = runs / run["id"]
    manifest = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    job = run_dir / manifest["preparation"]["directory"]
    costs = json.loads((job / "state.json").read_text(encoding="utf-8"))["steps"]
    assert costs["transcribe"]["cost_usd"] == pytest.approx(0.05, abs=0.0001)
    assert costs["agent"]["cost_usd"] == pytest.approx(0.011)
    assert costs["coarse"]["cost_usd"] > 0 and costs["translate"]["cost_usd"] > 0
    decode_mp4(tmp_path, "live-entry.mp4", saved, 10)


_BATCH_AGENT_SELECTION = '''
import json
import os
import subprocess
import sys
from pathlib import Path

prompt = sys.argv[sys.argv.index("-p") + 1]
request_path = "artifacts/workbench-selection-request.json"
assert request_path in prompt and "--candidate" in prompt and "--core" in prompt
job = Path(os.environ["CLIPKIT_JOB_DIR"])
request = json.loads((job / request_path).read_text(encoding="utf-8"))
assert request["count"] == int(os.environ["CLIPKIT_TEST_CLIP_COUNT"])
assert "次优候选" in request["guidance"]
delivered = [(item["start"], item["end"], item["core_seconds"]) for item in request["delivered"]]
assert delivered == [(2, 14, 8), (18, 30, 24)][:len(delivered)]
if not delivered:
    assert request["retry_reason"] is None
    choice = (0, 10, 4) if request["count"] == 1 else (2, 14, 8)
elif len(delivered) == 1 and request["retry_reason"] is None:
    # Try an alternative edit of the first highlight; it must not be counted.
    choice = (4, 16, 8)
elif len(delivered) == 1:
    assert "重复" in request["retry_reason"]
    choice = (18, 30, 24)
else:
    assert request["retry_reason"] is None
    choice = None

if choice is None:
    args = ["--none", "--reason", "没有第三个独立时刻"]
else:
    start, end, core = choice
    args = ["--start", str(start), "--end", str(end), "--title", f"测试 {core}",
            "--candidate", "c001", "--reason", "有完整情节"]
    if os.environ.get("CLIPKIT_TEST_OMIT_CORE") != "1":
        args += ["--core", str(core)]
subprocess.run([sys.executable, "-m", "clipkit", "select", str(job), *args,
                "--evidence", "chunk-0-1", "--json"], check=True, stdout=subprocess.DEVNULL)
'''
_BATCH_AGENT = _BATCH_AGENT_SELECTION + '''
print(json.dumps({"result": "recorded", "total_cost_usd": 0.99,
                  "usage": {"input_tokens": 3000, "output_tokens": 500}}))
'''


@pytest.mark.parametrize("count,cap,omit_core,delivered,attempts,message", [
    (2, 0.12, False, 2, 3, None),
    (3, 0.12, False, 2, 4, "没有更多"),
    (2, 0.012, False, 1, 1, "预算"),
    (2, 0.12, True, 0, 1, "未交齐"),
], ids=["deduplicated", "shortage", "budget", "explicit-core-required"])
def test_live_batch_uses_distinct_moments_within_the_agent_budget(
    tmp_path, monkeypatch, fake_asr, fake_llm, count, cap, omit_core, delivered, attempts, message,
):
    from clipkit import bilibili
    from test_agent import _fake_command

    configure_model_substitutes(monkeypatch, fake_asr, fake_llm)
    monkeypatch.setenv("CLIPKIT_TEST_CLIP_COUNT", str(count))
    monkeypatch.setenv("CLIPKIT_TEST_OMIT_CORE", "1" if omit_core else "0")
    transport = BilibiliTransport(synthesize_dash(tmp_path, 34), duration=34)
    transport.pages.append({"page": 2, "cid": 922, "part": "后半", "duration": 34})
    monkeypatch.setattr(bilibili, "_anonymous_get", transport)
    runs = tmp_path / "runs"
    fake_agent = _fake_command(tmp_path, _BATCH_AGENT)
    with cli_running(monkeypatch, "--runs-dir", runs, "--claude-command", fake_agent,
                     "--agent-max-budget-usd", cap) as port:
        status, _, choices = start(port, LINK, count)
        assert status == 422 and current(port) is None
        assert fake_asr.calls == fake_llm.calls == transport.downloads == []
        chosen = json.loads(choices)["pages"][1]["link"]
        assert start(port, chosen, count)[0] == 202
        run = finished(port)
        assert run["status"] == ("completed" if message is None else "incomplete"), run
        assert run["link"] == LINK + "?p=2" and run["count"] == count
        assert run["delivered"] == delivered, run
        assert [clip["source_range"] for clip in run["clips"]] == [
            {"start": 2, "end": 14}, {"start": 18, "end": 30},
        ][:delivered]
        if message is not None:
            assert message in run["message"]
        assert request(port, "HEAD", run["source_preview_url"])[0] == 200
        for index, clip in enumerate(run["clips"]):
            status, _, saved = request(port, "GET", clip["download_url"])
            assert status == 200
            decode_mp4(tmp_path, f"batch-{index}.mp4", saved, 12)

    assert transport.play_requests == [922] and transport.downloads == ["/922.video", "/922.audio"]
    assert len(fake_asr.calls) == 1
    run_dir = runs / run["id"]
    manifest = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    job = run_dir / manifest["preparation"]["directory"]
    agent = json.loads((job / "artifacts/agent.json").read_text(encoding="utf-8"))["agent"]
    commands = [attempt["command"] for attempt in agent["attempts"]]
    assert [float(cmd[cmd.index("--max-budget-usd") + 1]) for cmd in commands] == pytest.approx(
        [cap - index * 0.011 for index in range(attempts)], abs=0.0001,
    )
    assert len({attempt["logs"]["stdout"] for attempt in agent["attempts"]}) == attempts
    state = json.loads((job / "state.json").read_text(encoding="utf-8"))
    assert state["steps"]["agent"]["cost_usd"] == pytest.approx(0.011 * attempts)


def test_stop_during_configured_agent_retry_preparation_blocks_subprocess(
    tmp_path, monkeypatch, fake_asr, fake_llm,
):
    import sys

    from clipkit import bilibili
    from test_agent import _fake_command
    from test_workbench_stop import stop

    configure_model_substitutes(monkeypatch, fake_asr, fake_llm)
    monkeypatch.setenv("CLIPKIT_TEST_CLIP_COUNT", "2")
    monkeypatch.setenv("CLIPKIT_TEST_OMIT_CORE", "0")
    transport = BilibiliTransport(synthesize_dash(tmp_path, 34), duration=34)
    monkeypatch.setattr(bilibili, "_anonymous_get", transport)
    launches = tmp_path / "agent-launches"
    fake_agent = _fake_command(tmp_path, f'''
from pathlib import Path
with Path({str(launches)!r}).open("a", encoding="utf-8") as log:
    log.write("launched\\n")
''' + _BATCH_AGENT)
    preparing_retry, release = threading.Event(), threading.Event()
    resolve_executable = shutil.which

    def slow_executable_lookup(command, *args, **kwargs):
        if command == sys.executable and launches.exists() and launches.read_text().count("launched") == 2:
            # Two processes already exited: one valid selection and one duplicate.
            # Let Stop arrive while the configured adapter is preparing the correction.
            preparing_retry.set()
            assert release.wait(20)
        return resolve_executable(command, *args, **kwargs)

    monkeypatch.setattr(shutil, "which", slow_executable_lookup)
    with cli_running(monkeypatch, "--runs-dir", tmp_path / "runs", "--claude-command", fake_agent) as port:
        assert start(port, LINK, 2)[0] == 202
        try:
            assert preparing_retry.wait(25), current(port)
            live = current(port)
            assert live["status"] == "running" and live["delivered"] == 1
            assert stop(port, live["id"])[0] == 202
        finally:
            release.set()
        final = finished(port)
        assert final["status"] == "incomplete" and final["reason_code"] == "manual_stop", final
        assert launches.read_text().splitlines() == ["launched", "launched"]
        assert final["spent_usd"] == live["spent_usd"] and final["clips"] == live["clips"]
        clip, = final["clips"]
        assert request(port, "HEAD", clip["download_url"])[0] == 200


def configure_agent_only_spend(monkeypatch, fake_asr, fake_llm):
    # The source, ASR and chat paths still run; their receipts round to zero so
    # the expected dollars don't depend on synthetic audio/prompt lengths.
    configure_model_substitutes(monkeypatch, fake_asr, fake_llm, asr_rate="0.000001")
    monkeypatch.setenv("CLIPKIT_LLM_PRICE_INPUT_PER_1M_USD", "0.000001")
    monkeypatch.setenv("CLIPKIT_LLM_PRICE_OUTPUT_PER_1M_USD", "0.000001")
    monkeypatch.setenv("CLIPKIT_TEST_CLIP_COUNT", "2")
    monkeypatch.setenv("CLIPKIT_TEST_OMIT_CORE", "0")
    monkeypatch.delenv("CLIPKIT_ALLOW_OVER_80", raising=False)


_FIVE_SCENE_SELECTOR = '''
import json, subprocess, sys, time
from pathlib import Path

folder = Path(__file__).parent
request = json.loads(Path("artifacts/workbench-selection-request.json").read_text(encoding="utf-8"))
slot = len(request["delivered"])
with (folder / "selector-slots").open("a") as log:
    print(slot, file=log)

def emit(payload):
    print(json.dumps(payload), flush=True)

usage = {"input_tokens": 10000, "output_tokens": 0}
'''
_RECORD_SCENE = '''
core = 16 * slot + 6
candidates = json.loads(Path("artifacts/candidates.json").read_text(encoding="utf-8"))["candidates"]
candidate = next(c for c in candidates if c["start"] <= core < c["end"])["id"]
subprocess.run([sys.executable, "-m", "clipkit", "select", ".", "--start", str(16 * slot + 1),
                "--end", str(16 * slot + 13), "--title", f"Scene {slot + 1}", "--reason", "complete scene",
                "--evidence", "synthetic speech", "--candidate", candidate, "--core", str(core)],
               check=True, stdout=subprocess.DEVNULL, timeout=10)
emit({"type": "assistant", "message": {"id": "completed-turn", "usage": usage}})
emit({"type": "result", "subtype": "success", "result": "recorded", "usage": usage, "total_cost_usd": 9.99})
'''


def test_stop_cancels_the_running_selector_and_its_children_but_keeps_returned_usage(
    tmp_path, monkeypatch, fake_asr, fake_llm,
):
    import sys
    import time

    from clipkit import bilibili
    from test_agent import _fake_command
    from test_workbench import resume
    from test_workbench_stop import assert_three_deliveries_are_usable, stop

    configure_agent_only_spend(monkeypatch, fake_asr, fake_llm)
    transport = BilibiliTransport(synthesize_dash(tmp_path, 80), duration=80)
    monkeypatch.setattr(bilibili, "_anonymous_get", transport)
    # The child inherits the selector's pipes: a leaked child delays drain and
    # records another paid turn when the test releases the barrier.
    wait_child = """
import sys, time
from pathlib import Path
folder = Path(sys.argv[1])
(folder / "child-waiting").touch()
while not (folder / "allow-later-turn").is_file():
    time.sleep(0.02)
(folder / "later-child-turn").touch()
"""
    fake_agent = _fake_command(tmp_path, _FIVE_SCENE_SELECTOR + f'''
if slot == 3:
    receipt = {{"type": "assistant", "message": {{"id": "first-turn", "usage": usage}}}}
    emit(receipt)
    emit(receipt)  # A multi-block message can repeat the same receipt.
    child = subprocess.Popen([sys.executable, "-c", {wait_child!r}, str(folder)])
    while not (folder / "allow-later-turn").is_file():
        time.sleep(0.02)
    (folder / "later-selector-turn").touch()
    child.wait(timeout=5)
    raise SystemExit(0)
''' + _RECORD_SCENE)
    # An unrelated process must not be terminated by Stop.
    with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]) as unrelated:
        try:
            with cli_running(monkeypatch, "--runs-dir", tmp_path / "runs", "--claude-command", fake_agent,
                             "--timeout", 20) as port:
                try:
                    assert start(port, LINK, 5)[0] == 202
                    deadline = time.monotonic() + 25
                    while not (tmp_path / "child-waiting").is_file():
                        assert time.monotonic() < deadline, current(port)
                        time.sleep(0.02)
                    live = current(port)
                    assert live["status"] == "running" and live["delivered"] == 3 and live["spent_usd"] == 0.09
                    status, _, body = stop(port, live["id"])
                    assert status == 202 and json.loads(body)["run"]["reason_code"] == "manual_stop"
                    deadline = time.monotonic() + 5
                    while (final := current(port))["status"] == "running":
                        assert time.monotonic() < deadline, "Stop did not settle the owned selector and child"
                        time.sleep(0.02)
                    assert unrelated.poll() is None
                    assert final["status"] == "incomplete" and final["reason_code"] == "manual_stop"
                    assert final["spent_usd"] == 0.12 and final["usage_incomplete"] is True, final
                    assert "仍可能计费" in final["message"]
                    assert final["clips"] == live["clips"] and resume(port, live["id"])[0] == 409
                    assert_three_deliveries_are_usable(port, final, tmp_path)
                finally:
                    (tmp_path / "allow-later-turn").touch()
        finally:
            unrelated.kill()
    assert not list(tmp_path.glob("later-*-turn"))
    assert (tmp_path / "selector-slots").read_text().splitlines() == ["0", "1", "2", "3"]
    assert [call["task"] for call in fake_llm.calls] == ["coarse", "glossary", *(["translate"] * 3)]


@pytest.mark.parametrize("terminal", ["structured", "cli-error"], ids=["structured-and-safe", "terminal-cache-missing"])
def test_configured_selector_504_allows_only_explicit_resume_with_safe_cache(
    tmp_path, monkeypatch, fake_asr, fake_llm, terminal,
):
    from clipkit import bilibili
    from test_agent import _fake_command
    from test_workbench import resume
    from test_workbench_stop import assert_three_deliveries_are_usable

    configure_agent_only_spend(monkeypatch, fake_asr, fake_llm)
    transport = BilibiliTransport(synthesize_dash(tmp_path, 80), duration=80)
    monkeypatch.setattr(bilibili, "_anonymous_get", transport)
    failure = ({"error": {"status_code": 504, "message": "private upstream diagnostic"}}
               if terminal == "structured" else {"errors": ["API Error: 504 private upstream diagnostic"]})
    fake_agent = _fake_command(tmp_path, _FIVE_SCENE_SELECTOR + f'''
marker = folder / "selector-failed"
if slot == 3 and not marker.is_file():
    marker.touch()
    aggregate = usage
    if {terminal == 'cli-error'!r}:
        # A failed CLI can return a zeroed aggregate after it has reported a paid turn.
        emit({{"type": "assistant", "message": {{"id": "completed-turn", "usage": usage}}}})
        aggregate = {{"input_tokens": 0, "output_tokens": 0}}
    emit({{"type": "result", "subtype": "error_during_execution", "is_error": True,
          "usage": aggregate, "total_cost_usd": 9.99, **{failure!r}}})
    raise SystemExit(1)
''' + _RECORD_SCENE)
    runs = tmp_path / "runs"
    with cli_running(monkeypatch, "--runs-dir", runs, "--claude-command", fake_agent,
                     "--agent-max-budget-usd", 0.50) as port:
        assert start(port, LINK, 5)[0] == 202
        partial = finished(port)
        assert partial["status"] == "incomplete" and partial["delivered"] == 3, partial
        assert partial["spent_usd"] == 0.12, partial
        assert partial["usage_incomplete"] == (terminal == "cli-error"), partial
        assert partial["can_resume"] and partial["reason_code"] == "temporary_provider_failure", partial
        assert "private upstream" not in json.dumps(partial) and "9.99" not in json.dumps(partial)
        assert_three_deliveries_are_usable(port, partial, tmp_path)
        assert current(port) == partial  # Reading the failure never starts another attempt.
        launches = tmp_path / "selector-slots"
        assert launches.read_text().splitlines() == ["0", "1", "2", "3"]
        if terminal == "cli-error":
            transcript, = (runs / partial["id"]).glob("jobs/*/artifacts/transcript.json")
            transcript.write_text("{}")  # Cannot resume the same task with changed preparation.
            unsafe = current(port)
            assert not unsafe["can_resume"] and unsafe["reason_code"] == "resume_unavailable", unsafe
            assert unsafe["clips"] == partial["clips"]
            assert resume(port, partial["id"])[0] == 409
            assert launches.read_text().splitlines() == ["0", "1", "2", "3"]
            return

        status, _, body = resume(port, partial["id"])
        assert status == 202, body
        complete = finished(port)
        assert complete["status"] == "completed" and complete["id"] == partial["id"]
        assert complete["count"] == complete["delivered"] == 5 and complete["spent_usd"] == 0.18
        assert complete["source_id"] == partial["source_id"] and complete["clips"][:3] == partial["clips"]
        for clip in complete["clips"][:3]:
            assert request(port, "GET", clip["download_url"])[2] == (tmp_path / f"{clip['id']}.mp4").read_bytes()
    assert launches.read_text().splitlines() == ["0", "1", "2", "3", "3", "4"]
    assert len(fake_asr.calls) == 1 and len(transport.downloads) == 2
    assert [call["task"] for call in fake_llm.calls] == ["coarse", "glossary", *(["translate"] * 5)]


@pytest.mark.parametrize("failure,code,spent,unknown_usage", [
    pytest.param('emit({"type": "result", "is_error": True, "error": {"status": 400}, '
                 '"result": "API Error: 504 example", "usage": usage})', 1, 0.06, False, id="validation"),
    pytest.param('print(\'{"type":"assistant","message":{"content":"API Error: 504\')', 1, 0.03, True,
                 id="malformed-transcript"),
    pytest.param('emit({"type": "result", "subtype": "success", "result": "API Error: 504 example", '
                 '"usage": usage})', 0, 0.06, False, id="no-selection"),
])
def test_configured_permanent_failures_or_missing_selection_cannot_resume(
    tmp_path, monkeypatch, fake_asr, fake_llm, failure, code, spent, unknown_usage,
):
    from clipkit import bilibili
    from test_agent import _fake_command
    from test_workbench import resume

    configure_agent_only_spend(monkeypatch, fake_asr, fake_llm)
    transport = BilibiliTransport(synthesize_dash(tmp_path, 34), duration=34)
    monkeypatch.setattr(bilibili, "_anonymous_get", transport)
    fake_agent = _fake_command(tmp_path, _FIVE_SCENE_SELECTOR + f"\nif slot == 1:\n    {failure}\n    raise SystemExit({code})\n"
                               + _RECORD_SCENE)
    with cli_running(monkeypatch, "--runs-dir", tmp_path / "runs", "--claude-command", fake_agent) as port:
        assert start(port, LINK, 2)[0] == 202
        partial = finished(port)
        assert partial["status"] == "incomplete" and partial["delivered"] == 1
        assert partial["spent_usd"] == spent and partial["usage_incomplete"] == unknown_usage
        assert not partial["can_resume"] and partial["reason_code"] == "processing_error", partial
        assert resume(port, partial["id"])[0] == 409
    assert (tmp_path / "selector-slots").read_text().splitlines() == ["0", "1"]
    assert [call["task"] for call in fake_llm.calls] == ["coarse", "glossary", "translate"]


def test_resume_is_not_offered_when_only_half_a_cent_remains_before_approval(
    tmp_path, monkeypatch, fake_asr, fake_llm,
):
    from clipkit import bilibili
    from test_agent import _fake_command
    from test_workbench import resume

    configure_agent_only_spend(monkeypatch, fake_asr, fake_llm)
    monkeypatch.setenv("CLIPKIT_LLM_PRICE_INPUT_PER_1M_USD", "1000")
    fake_llm.usage_by_task = {task: {} for task in ("coarse", "glossary", "translate")}
    fake_llm.fail_at, fake_llm.failure_status = 4, 504
    fake_llm.failure_usage = {"prompt_tokens": 2335}  # $2.335 plus $0.060 of selector receipts.
    transport = BilibiliTransport(synthesize_dash(tmp_path, 34), duration=34)
    monkeypatch.setattr(bilibili, "_anonymous_get", transport)
    fake_agent = _fake_command(tmp_path, _FIVE_SCENE_SELECTOR + _RECORD_SCENE)
    with cli_running(monkeypatch, "--runs-dir", tmp_path / "runs", "--claude-command", fake_agent) as port:
        assert start(port, LINK, 2)[0] == 202
        partial = finished(port)
        assert partial["status"] == "incomplete" and partial["delivered"] == 1
        assert partial["spent_usd"] == 2.395
        assert not partial["can_resume"] and partial["reason_code"] == "agent_budget", partial
        monkeypatch.setenv("CLIPKIT_ALLOW_OVER_80", "1")  # Must not rewrite the recorded approval.
        assert resume(port, partial["id"])[0] == 409
        assert current(port) == partial
        assert request(port, "HEAD", partial["clips"][0]["download_url"])[0] == 200
    assert (tmp_path / "selector-slots").read_text().splitlines() == ["0", "1"]
    assert len(fake_llm.calls) == 4


@pytest.mark.parametrize("has_receipt,stop_in_flight,spent,reason", [
    pytest.param(True, False, 0.063, "processing_error", id="failed-with-receipt"),
    pytest.param(False, False, 0.022, "processing_error", id="failed-without-receipt"),
    pytest.param(True, True, 0.063, "manual_stop", id="stop-during-failed-attempt"),
])
def test_configured_agent_failure_keeps_actual_receipts_without_proxy_estimates(
    tmp_path, monkeypatch, fake_asr, fake_llm, has_receipt, stop_in_flight, spent, reason,
):
    import time

    from clipkit import bilibili
    from test_agent import _fake_command
    from test_workbench_stop import stop

    configure_agent_only_spend(monkeypatch, fake_asr, fake_llm)
    transport = BilibiliTransport(synthesize_dash(tmp_path, 34), duration=34)
    monkeypatch.setattr(bilibili, "_anonymous_get", transport)
    entered, release = tmp_path / "correction-started", tmp_path / "release-correction"
    failure = {"result": "private-agent-result", "session_id": "private-agent-session", "total_cost_usd": 9.75}
    if has_receipt:
        # 7,000 input tokens (including cache) at $3/M plus 5,000 output at $4/M: $0.041.
        failure["usage"] = {"input_tokens": 4000, "cache_read_input_tokens": 1000,
                            "cache_creation_input_tokens": 2000, "output_tokens": 5000}
    fake_agent = _fake_command(tmp_path, f'''
import json, sys, time
from pathlib import Path
request = json.loads(Path("artifacts/workbench-selection-request.json").read_text(encoding="utf-8"))
if request["retry_reason"]:
    if {stop_in_flight!r}:
        # This receipt was flushed *before* Stop, not by a process allowed to keep working afterward.
        print(json.dumps({failure!r}), flush=True)
    Path({str(entered)!r}).touch()
    deadline = time.monotonic() + 20
    while not Path({str(release)!r}).is_file():
        assert time.monotonic() < deadline, "test did not release Agent"
        time.sleep(0.02)
    if not {stop_in_flight!r}:
        print(json.dumps({failure!r}))
    print("private-agent-stderr", file=sys.stderr)
    sys.exit(7)
''' + _BATCH_AGENT)
    with cli_running(monkeypatch, "--runs-dir", tmp_path / "runs", "--claude-command", fake_agent) as port:
        assert start(port, LINK, 2)[0] == 202
        try:
            deadline = time.monotonic() + 25
            while not entered.is_file():
                assert time.monotonic() < deadline, current(port)
                time.sleep(0.02)
            live = current(port)
            assert live["status"] == "running" and live["delivered"] == 1
            assert live["spent_usd"] == 0.022  # One delivered selection and one duplicate.
            if stop_in_flight:
                status, _, body = stop(port, live["id"])
                assert status == 202, body
                stopping = json.loads(body)["run"]
                assert stopping["status"] == "running" and stopping["reason_code"] == "manual_stop"
                assert stopping["spent_usd"] == 0.022
        finally:
            release.touch()
        final = finished(port)
        assert final["status"] == "incomplete" and final["reason_code"] == reason, final
        assert final["spent_usd"] == spent and final["clips"] == live["clips"]
        clip, = final["clips"]
        assert request(port, "HEAD", clip["preview_url"])[0] == 200
        _, _, body = request(port, "GET", f"/api/runs/{final['id']}")
        assert json.loads(body)["run"] == final
        assert b"private-agent-" not in body and b"total_cost_usd" not in body and b"input_tokens" not in body
        assert str(tmp_path).replace("\\", "/").encode() not in body
    assert [call["task"] for call in fake_llm.calls] == ["coarse", "glossary", "translate"]


@pytest.mark.parametrize("approved,cap,duplicate_tokens,spent,reason,allowances", [
    pytest.param(False, 0.05, 9750, 0.05, "agent_budget", [0.05, 0.039], id="agent-cap"),
    pytest.param(False, 5, 597250, 2.4, "budget_approval", [2.4, 2.389], id="unapproved-80-percent"),
    pytest.param(True, 5, 747250, 3.0, "budget_limit", [3.0, 2.989], id="approved-job-limit"),
])
def test_configured_agent_budget_blocks_correction_after_billable_duplicate(
    tmp_path, monkeypatch, fake_asr, fake_llm, approved, cap, duplicate_tokens, spent, reason, allowances,
):
    from clipkit import bilibili
    from test_agent import _fake_command

    configure_agent_only_spend(monkeypatch, fake_asr, fake_llm)
    if approved:
        monkeypatch.setenv("CLIPKIT_ALLOW_OVER_80", "1")
    transport = BilibiliTransport(synthesize_dash(tmp_path, 34), duration=34)
    monkeypatch.setattr(bilibili, "_anonymous_get", transport)
    launches = tmp_path / "agent-allowances"
    fake_agent = _fake_command(tmp_path, f'''
import sys
from pathlib import Path
with Path({str(launches)!r}).open("a", encoding="utf-8") as log:
    log.write(sys.argv[sys.argv.index("--max-budget-usd") + 1] + "\\n")
''' + _BATCH_AGENT_SELECTION + f'''
usage = {{"input_tokens": 3000, "output_tokens": 500}} if not delivered else {{"output_tokens": {duplicate_tokens}}}
print(json.dumps({{"result": "recorded", "total_cost_usd": 9.75, "usage": usage}}))
''')
    with cli_running(monkeypatch, "--runs-dir", tmp_path / "runs", "--claude-command", fake_agent,
                     "--agent-max-budget-usd", cap) as port:
        assert start(port, LINK, 2)[0] == 202
        final = finished(port)
        assert final["status"] == "incomplete" and final["count"] == 2, final
        assert final["delivered"] == 1 and final["spent_usd"] == spent
        # The limit applies to actual launch arguments, and no correction started.
        assert [float(value) for value in launches.read_text().splitlines()] == pytest.approx(allowances, abs=0.0001)
        assert final["reason_code"] == reason and f"${spent:.2f}" in final["message"], final
        clip, = final["clips"]
        assert request(port, "GET", clip["preview_url"], headers={"Range": "bytes=0-127"})[0] == 206
        assert request(port, "HEAD", clip["download_url"])[0] == 200


def test_resumed_configured_agent_keeps_its_allocated_cap_and_prior_receipts(tmp_path, monkeypatch, fake_asr, fake_llm):
    from urllib.error import HTTPError

    from clipkit import bilibili, llm
    from test_agent import _fake_command
    from test_workbench import resume

    configure_agent_only_spend(monkeypatch, fake_asr, fake_llm)
    transport = BilibiliTransport(synthesize_dash(tmp_path, 34), duration=34)
    monkeypatch.setattr(bilibili, "_anonymous_get", transport)
    opener_for = llm.opener_for
    translated = []

    class TimeoutSecondTranslation:
        def open(self, request, *, timeout):
            task = json.loads(json.loads(request.data)["messages"][-1]["content"])["task"]
            if task == "translate":
                translated.append(task)
                if len(translated) == 2:
                    raise HTTPError(request.full_url, 504, "scripted timeout", {}, io.BytesIO(b"{}"))
            return opener_for(request.full_url).open(request, timeout=timeout)

    monkeypatch.setattr(llm, "opener_for", lambda _url: TimeoutSecondTranslation())
    launches = tmp_path / "resume-agent-allowances"
    fake_agent = _fake_command(tmp_path, f'''
import sys
from pathlib import Path
with Path({str(launches)!r}).open("a", encoding="utf-8") as log:
    log.write(sys.argv[sys.argv.index("--max-budget-usd") + 1] + "\\n")
''' + _BATCH_AGENT)
    runs = tmp_path / "runs"
    with cli_running(monkeypatch, "--runs-dir", runs, "--claude-command", fake_agent,
                     "--agent-max-budget-usd", "0.08") as port:
        assert start(port, LINK, 2)[0] == 202
        partial = finished(port)
        assert partial["can_resume"] and partial["delivered"] == 1
        assert partial["spent_usd"] == 0.033

    with cli_running(monkeypatch, "--runs-dir", runs, "--claude-command", fake_agent,
                     "--agent-max-budget-usd", "0.25") as port:
        assert resume(port, partial["id"])[0] == 202
        final = finished(port)
        assert final["id"] == partial["id"] and final["status"] == "completed"
        assert final["delivered"] == 2 and final["spent_usd"] == 0.055
    assert [float(value) for value in launches.read_text().splitlines()] == pytest.approx(
        [0.08, 0.069, 0.058, 0.047, 0.036], abs=0.0001,
    )
    assert len(fake_asr.calls) == 1 and transport.play_requests == [611]


def test_cli_fixture_mode_works_without_configured_services(tmp_path, dash_streams, monkeypatch):
    from clipkit import bilibili

    def unexpected(_url):
        pytest.fail("The offline fixture mode attempted a Bilibili request")

    monkeypatch.setattr(bilibili, "_anonymous_get", unexpected)
    for name in ("CLIPKIT_ASR_BASE_URL", "CLIPKIT_LLM_BASE_URL", "CLIPKIT_CLAUDE_COMMAND"):
        monkeypatch.delenv(name, raising=False)
    with cli_running(monkeypatch, "--fixture", "--runs-dir", tmp_path / "runs") as port:
        status, _, body = request(port, "GET", "/api/run")
        assert status == 200 and json.loads(body)["fixture_link"] == LINK
        shorthand = LINK.rstrip("/")
        status, _, body = post(port, "/api/source", {"link": shorthand})
        assert status == 202, body
        source_id = json.loads(body)["source"]["id"]
        original = wait_for(port, f"/api/source/{source_id}", "source", "queued", "preparing")
        assert original["status"] == "ready" and original["link"] == LINK
        assert request(port, "HEAD", original["preview_url"])[0] == 200
        assert start(port, shorthand)[0] == 202
        assert finished(port)["status"] == "completed"
