import json
import shutil
import subprocess
import threading

import pytest

from clipkit.jobio import read_json
from clipkit.selection import CANDIDATES_PATH, reject_moment, select_moment
from clipkit.workbench import Workbench
from clipkit.workbench_fixtures import FIXTURE_LINK, FixtureSource, fixture_workbench
from test_workbench import current, finished, request, resume, running, start

pytestmark = pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="需要 FFmpeg 和 FFprobe",
)


class Recording(FixtureSource):
    def __init__(self, duration, *, silent_from=None):
        self.duration = duration
        self.silent_from = silent_from

    def acquire(self, source, destination):
        audio = f"sine=frequency=523:duration={self.duration}"
        command = [
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i",
            f"testsrc2=size=320x180:rate=12:duration={self.duration}",
            "-f", "lavfi", "-i", audio,
        ]
        if self.silent_from is not None:
            command += ["-af", f"volume=0:enable='gte(t,{self.silent_from})'"]
        subprocess.run([
            *command, "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", str(destination),
        ], check=True, timeout=30)


class Transcript:
    name = "fixture"
    model = "scripted-ja"

    def __init__(self, scenes):
        self.scenes = scenes

    def transcribe(self, audio_path, *, language):
        return {"language": language, "segments": [
            {"start": start + 1, "end": end - 1, "text": text}
            for start, end, text in self.scenes
        ]}


class RankedChat:
    name = "fixture"
    model = "scripted-zh"

    def complete_json(self, system, user):
        payload = json.loads(user)
        match payload["task"]:
            case "coarse":
                return {"scores": [
                    {"id": window["id"], "score": 96 if window["start"] == 0 else 47,
                     "reason": "测试录播候选窗口"}
                    for window in payload["windows"]
                ]}, {}
            case "glossary":
                return {"terms": []}, {}
            case "translate":
                return {"lines": [
                    {"index": line["index"], "target": "发现了" + line["text"]}
                    for line in payload["lines"]
                ]}, {}
        raise AssertionError(f"未知模型请求：{payload['task']}")


def test_built_in_offline_recording_can_deliver_the_default_three(tmp_path):
    with running(fixture_workbench(tmp_path / "runs")) as port:
        assert start(port, FIXTURE_LINK, 3)[0] == 202
        run = finished(port)
        assert run["status"] == "completed" and run["delivered"] == 3, run


def test_reaches_five_distinct_moments_with_lower_ranked_windows(tmp_path):
    scenes = [(3, 15, "地図"), (23, 35, "宝箱"), (43, 55, "隠し扉"),
              (181, 193, "手紙"), (204, 216, "星空")]
    # The simulated Agent initially tries to reuse the first highlight with different boundaries.
    choices = iter([scenes[0], (3.5, 15.5, "地図"), *scenes[1:]])

    def select(job_dir):
        start, end, text = next(choices)
        ranked = read_json(job_dir / CANDIDATES_PATH)["candidates"]
        window = next(window for window in ranked if window["start"] <= start < window["end"])
        assert window["score"] == (96 if start < 60 else 47)
        select_moment(job_dir, start=start, end=end, title=text, reason="有完整情节",
                      evidence=[text], candidate_id=window["id"])

    app = Workbench(tmp_path / "runs", source=Recording(220), asr=Transcript(scenes),
                    llm=RankedChat(), select=select)
    with running(app) as port:
        assert start(port, FIXTURE_LINK, 5)[0] == 202
        run = finished(port)
        assert run["status"] == "completed", run
        assert run["count"] == run["delivered"] == len(run["clips"]) == 5
        assert [clip["title"] for clip in run["clips"]] == ["地図", "宝箱", "隠し扉", "手紙", "星空"]
        assert [clip["source_range"] for clip in run["clips"]] == [
            {"start": 3, "end": 15}, {"start": 23, "end": 35}, {"start": 43, "end": 55},
            {"start": 181, "end": 193}, {"start": 204, "end": 216},
        ]
        assert len({clip["id"] for clip in run["clips"]}) == 5
        assert all(request(port, "HEAD", clip["preview_url"])[0] == 200 for clip in run["clips"])


def test_a_new_edit_of_the_same_core_is_not_counted_and_words_outweigh_length(tmp_path):
    scenes = [(19, 27, "告白"), (98, 122, "約束")]
    choices = iter([(0, 28, 23, "告白"), (20, 48, 23.4, "告白的另一个版本"),
                    (28, 118, 108, "約束")])

    def select(job_dir):
        start, end, core, text = next(choices)
        select_moment(job_dir, start=start, end=end, title=text, reason="有完整情节",
                      evidence=["告白" if core < 28 else "約束"], core_seconds=core)

    app = Workbench(tmp_path / "runs", source=Recording(125), asr=Transcript(scenes),
                    llm=RankedChat(), select=select)
    with running(app) as port:
        assert start(port, FIXTURE_LINK, 2)[0] == 202
        run = finished(port)
        assert run["status"] == "completed", run
        assert [clip["title"] for clip in run["clips"]] == ["告白", "約束"]
        # Ending at 118 would cut through a sentence ending at 121, even though
        # 118 would have made the second clip exactly 90 seconds.
        assert run["clips"][1]["source_range"] == {"start": 28, "end": 121.2}


def test_separate_validated_cores_may_share_context_but_a_boundary_tweak_does_not_count(tmp_path):
    scenes = [(2, 10, "朝日"), (91, 99, "星空")]
    # Changing the core to an edge of a nearly identical edit still cannot count twice.
    choices = iter([(0, 70, 5, "朝日"), (6, 76, 75, "朝日的另一个版本"), (30, 100, 95, "星空")])

    def select(job_dir):
        start, end, core, title = next(choices)
        ranked = read_json(job_dir / CANDIDATES_PATH)["candidates"]
        candidate = next(window["id"] for window in ranked if window["start"] <= core < window["end"])
        select_moment(job_dir, start=start, end=end, title=title, reason="有完整情节",
                      evidence=["朝日" if core < 10 else "星空"], candidate_id=candidate, core_seconds=core)

    app = Workbench(tmp_path / "runs", source=Recording(100), asr=Transcript(scenes),
                    llm=RankedChat(), select=select)
    with running(app) as port:
        assert start(port, FIXTURE_LINK, 2)[0] == 202
        run = finished(port)
        assert run["status"] == "completed", run
        assert [clip["title"] for clip in run["clips"]] == ["朝日", "星空"]
        assert [clip["source_range"] for clip in run["clips"]] == [
            {"start": 0, "end": 70}, {"start": 30, "end": 100},
        ]


def test_first_verified_clip_is_playable_and_downloadable_while_the_second_is_processing(tmp_path):
    scenes = [(2, 14, "山道"), (17, 29, "狐")]
    choices = iter(scenes)
    second_started = threading.Event()
    release = threading.Event()

    def select(job_dir):
        start, end, text = next(choices)
        if text == "狐":
            second_started.set()
            if not release.wait(timeout=20):
                raise AssertionError("第二条模拟选片未释放")
        select_moment(job_dir, start=start, end=end, title=text, reason="有完整情节", evidence=[text])

    app = Workbench(tmp_path / "runs", source=Recording(32), asr=Transcript(scenes),
                    llm=RankedChat(), select=select)
    with running(app) as port:
        assert start(port, FIXTURE_LINK, 2)[0] == 202
        try:
            assert second_started.wait(timeout=20)
            run = current(port)
            assert run["status"] == "running" and run["delivered"] == 1
            assert {stage["id"]: stage["status"] for stage in run["stages"]}["check"] == "pending"
            clip, = run["clips"]
            status, headers, media = request(port, "GET", clip["preview_url"])
            assert status == 200 and headers.get_content_type() == "video/mp4"
            status, headers, saved = request(port, "GET", clip["download_url"])
            assert status == 200 and headers["Content-Disposition"].startswith("attachment;")
            assert saved == media

            downloaded = tmp_path / "early.mp4"
            downloaded.write_bytes(saved)
            probe = subprocess.run([
                "ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(downloaded),
            ], check=True, capture_output=True, text=True)
            info = json.loads(probe.stdout)
            assert {stream["codec_name"] for stream in info["streams"]} == {"h264", "aac"}
            assert float(info["format"]["duration"]) == pytest.approx(12.0, abs=0.15)
        finally:
            release.set()

        final = finished(port)
        assert final["status"] == "completed" and final["delivered"] == 2
        assert final["clips"][0] == clip
        assert request(port, "GET", clip["download_url"])[2] == saved


def test_shortage_preserves_three_of_five_with_a_reason(tmp_path):
    scenes = [(1, 13, "洞窟"), (19, 31, "池"), (36, 48, "出口")]
    choices = iter(scenes)

    def select(job_dir):
        choice = next(choices, None)
        if choice is None:
            reject_moment(job_dir, reason="只找到三个能单独理解的情节", evidence=["出口"])
            return
        start, end, text = choice
        select_moment(job_dir, start=start, end=end, title=text, reason="有完整情节", evidence=[text])

    app = Workbench(tmp_path / "runs", source=Recording(50), asr=Transcript(scenes),
                    llm=RankedChat(), select=select)
    with running(app) as port:
        assert start(port, FIXTURE_LINK, 5)[0] == 202
        run = finished(port)
        assert run["status"] == "incomplete", run
        assert run["count"] == 5 and run["delivered"] == len(run["clips"]) == 3
        assert "没有更多" in run["message"] and "整场不剪" not in run["message"]
        assert not run["can_resume"] and resume(port, run["id"])[0] == 409
        assert current(port) == run
        for clip in run["clips"]:
            assert request(port, "GET", clip["download_url"])[0] == 200

    with running(fixture_workbench(tmp_path / "runs")) as reopened:
        assert current(reopened) == run
        for clip in run["clips"]:
            assert request(reopened, "HEAD", clip["preview_url"])[0] == 200


def test_a_failed_self_check_does_not_count_or_remove_an_earlier_delivery(tmp_path):
    scenes = [(1, 13, "鏡"), (19, 31, "仮面")]
    choices = iter(scenes)

    def select(job_dir):
        start, end, text = next(choices)
        select_moment(job_dir, start=start, end=end, title=text, reason="有完整情节", evidence=[text])

    app = Workbench(tmp_path / "runs", source=Recording(34, silent_from=17), asr=Transcript(scenes),
                    llm=RankedChat(), select=select)
    with running(app) as port:
        assert start(port, FIXTURE_LINK, 2)[0] == 202
        run = finished(port)
        assert run["status"] == "incomplete" and run["count"] == 2, run
        assert run["delivered"] == len(run["clips"]) == 1
        assert run["stages"][-1] == {"id": "check", "status": "failed"}
        assert "音量过低" in run["message"]
        clip, = run["clips"]
        assert clip["title"] == "鏡"
        assert request(port, "GET", clip["download_url"])[0] == 200


def test_one_budget_counts_shared_preparation_and_each_paid_production(tmp_path, monkeypatch):
    monkeypatch.delenv("CLIPKIT_ALLOW_OVER_80", raising=False)
    scenes = [(1, 13, "朝"), (19, 31, "昼"), (36, 48, "夜")]
    choices = iter(scenes)

    def select(job_dir):
        start, end, text = next(choices)
        select_moment(job_dir, start=start, end=end, title=text, reason="有完整情节", evidence=[text])

    class MeteredChat(RankedChat):
        def __init__(self):
            self.requests = []

        def complete_json(self, system, user):
            task = json.loads(user)["task"]
            self.requests.append(task)
            response, _ = super().complete_json(system, user)
            return response, {"prompt_tokens": {"coarse": 400, "glossary": 100, "translate": 1000}[task]}

    chat = MeteredChat()
    app = Workbench(tmp_path / "runs", source=Recording(50), asr=Transcript(scenes), llm=chat,
                    select=select, llm_price_per_1m_input_usd=1000)
    with running(app) as port:
        assert start(port, FIXTURE_LINK, 3)[0] == 202
        run = finished(port)
        assert run["status"] == "incomplete" and run["delivered"] == 2, run
        assert "预算" in run["message"] and "$2.50" in run["message"]
        assert chat.requests == ["coarse", "glossary", "translate", "translate"]
        for clip in run["clips"]:
            assert request(port, "GET", clip["preview_url"])[0] == 200
