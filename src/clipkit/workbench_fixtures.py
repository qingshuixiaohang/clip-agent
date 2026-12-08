"""Offline fixture adapters; no media downloads, model credentials, or Agent process."""

import json
import subprocess
from pathlib import Path

from .jobio import read_json
from .media import ffmpeg_path
from .selection import CANDIDATES_PATH, select_moment
from .workbench import SourceRef, Workbench

FIXTURE_LINK = "https://www.bilibili.com/video/BV1CL4P1K7iT/"
_FIXTURE_SOURCE = SourceRef(FIXTURE_LINK, "BV1CL4P1K7iT", 1)
_DIALOGUE = (
    (3.4, 5.8, "あれ、何か光ってる。", "咦，好像有什么在发光。"),
    (6.8, 9.2, "もう少し近づいてみよう。", "再靠近一点看看吧。"),
    (10.2, 12.7, "見て、色が変わった！", "快看，颜色变了！"),
    (12.9, 14.7, "やったね。", "太好了。"),
)


class FixtureSource:
    def resolve(self, link: str) -> SourceRef | None:
        return _FIXTURE_SOURCE if link in (FIXTURE_LINK, FIXTURE_LINK.rstrip("/")) else None

    def acquire(self, source: SourceRef, destination: Path) -> None:
        # The link is an identifier only. FFmpeg's inputs are generated locally.
        subprocess.run(
            [
                ffmpeg_path(), "-nostdin", "-v", "error",
                "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24:duration=18",
                "-f", "lavfi", "-i", "sine=frequency=523:duration=18",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-shortest", str(destination),
            ],
            check=True, timeout=60,
        )


class FixtureAsr:
    name = "fixture"
    model = "scripted-ja"

    def transcribe(self, audio_path: Path, *, language: str = "ja") -> dict:
        return {
            "language": language,
            "segments": [
                {"start": start, "end": end, "text": ja}
                for start, end, ja, _ in _DIALOGUE
            ],
        }


class FixtureChat:
    name = "fixture"
    model = "scripted-zh"

    def complete_json(self, system: str, user: str) -> tuple[dict, dict]:
        payload = json.loads(user)
        if payload["task"] == "coarse":
            return {"scores": [
                {"id": window["id"], "score": 85, "reason": "测试台词有起因与回应"}
                for window in payload["windows"]
            ]}, {}
        if payload["task"] == "glossary":
            return {"terms": []}, {}
        if payload["task"] == "translate":
            translations = {ja: zh for _, _, ja, zh in _DIALOGUE}
            return {"lines": [
                {"index": line["index"], "target": translations[line["text"]]}
                for line in payload["lines"]
            ]}, {}
        raise ValueError("未知的测试模型请求")


def fixture_select(job_dir: Path) -> None:
    candidates = read_json(job_dir / CANDIDATES_PATH)["candidates"]
    select_moment(
        job_dir, start=3, end=15, title="发现了发光的图案",
        reason="测试台词从发现亮光到看到颜色变化，前后完整。",
        evidence=[_DIALOGUE[0][2], _DIALOGUE[2][2]], candidate_id=candidates[0]["id"],
    )


def fixture_workbench(runs_dir: Path) -> Workbench:
    return Workbench(
        runs_dir, source=FixtureSource(), asr=FixtureAsr(), llm=FixtureChat(),
        select=fixture_select, fixture_link=FIXTURE_LINK,
    )
