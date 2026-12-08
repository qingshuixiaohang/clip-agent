"""Offline fixture adapters; no media downloads, model credentials, or Agent process."""

import json
import subprocess
from pathlib import Path

from .jobio import read_json
from .media import ffmpeg_path
from .selection import CANDIDATES_PATH, reject_moment, select_moment
from .workbench import SourceRef, Workbench
from .workbench_batch import SELECTION_REQUEST_PATH

FIXTURE_LINK = "https://www.bilibili.com/video/BV1CL4P1K7iT/"
_FIXTURE_SOURCE = SourceRef(FIXTURE_LINK, "BV1CL4P1K7iT", 1)
_DIALOGUE = (
    (3.4, 5.8, "あれ、何か光ってる。", "咦，好像有什么在发光。"),
    (6.8, 9.2, "もう少し近づいてみよう。", "再靠近一点看看吧。"),
    (10.2, 12.7, "見て、色が変わった！", "快看，颜色变了！"),
    (12.9, 14.7, "やったね。", "太好了。"),
)

_BATCH_MOMENTS = (
    (3, 15, "发现了发光的图案", "从发现亮光到看到颜色变化，前后完整。", _DIALOGUE),
    (19, 31, "用钥匙找到了宝箱", "试错之后打开了真正的宝箱。", (
        (20.5, 23.0, "この鍵、扉じゃなかった。", "这把钥匙原来不是开门的。"),
        (25.6, 28.8, "あ、宝箱が開いた！", "啊，宝箱打开了！"),
    )),
    (36, 48, "桥上结识了小狐狸", "本来怕过桥，后来跟着狐狸走了过去。", (
        (37.5, 40.1, "この橋、渡るの怖いな。", "这桥看着不敢走啊。"),
        (43.0, 46.0, "キツネについて行こう。", "跟着狐狸走吧。"),
    )),
    (53, 66, "在雨里撑开了伞", "从天气突然变化，到找到避雨办法。", (
        (54.0, 56.0, "急に降ってきた。", "突然下雨了。"),
        (61.0, 64.0, "よかった、傘があった！", "太好了，有伞！"),
    )),
    (72, 84, "在山顶看见流星", "登顶后的意外收获。", (
        (73.0, 75.6, "やっと山の上に着いた。", "终于到山顶了。"),
        (79.0, 82.0, "ほら、流れ星だ。", "快看，是流星。"),
    )),
)
_BATCH_DIALOGUE = tuple(line for *_, dialogue in _BATCH_MOMENTS for line in dialogue)


class FixtureSource:
    def __init__(self, *, duration: int = 18):
        self.duration = duration

    def resolve(self, link: str) -> SourceRef | None:
        return _FIXTURE_SOURCE if link in (FIXTURE_LINK, FIXTURE_LINK.rstrip("/")) else None

    def acquire(self, source: SourceRef, destination: Path) -> None:
        # The link is an identifier only. FFmpeg's inputs are generated locally.
        subprocess.run(
            [
                ffmpeg_path(), "-nostdin", "-v", "error",
                "-f", "lavfi", "-i", f"testsrc2=size=640x360:rate=24:duration={self.duration}",
                "-f", "lavfi", "-i", f"sine=frequency=523:duration={self.duration}",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-shortest", str(destination),
            ],
            check=True, timeout=60,
        )


class FixtureAsr:
    name = "fixture"
    model = "scripted-ja"

    def __init__(self, dialogue=_DIALOGUE):
        self._dialogue = dialogue

    def transcribe(self, audio_path: Path, *, language: str = "ja") -> dict:
        # Like ASR, the fixture returns timestamps relative to the submitted WAV.
        manifest = read_json(audio_path.with_name("chunks.json"))
        chunk = next(item for item in manifest["chunks"] if Path(item["path"]).name == audio_path.name)
        offset = manifest.get("source_range", [0])[0]
        first, last = offset + chunk["start"], offset + chunk["end"]
        return {
            "language": language,
            "segments": [
                {"start": max(start, first) - first, "end": min(end, last) - first, "text": ja}
                for start, end, ja, _ in self._dialogue if start < last and end > first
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
            translations = {ja: zh for _, _, ja, zh in _BATCH_DIALOGUE}
            return {"lines": [
                {"index": line["index"], "target": translations[line["text"]]}
                for line in payload["lines"]
            ]}, {}
        raise ValueError("未知的测试模型请求")


def fixture_select(job_dir: Path) -> None:
    request_path = job_dir / SELECTION_REQUEST_PATH
    delivered = read_json(request_path)["delivered"] if request_path.is_file() else []
    if len(delivered) == len(_BATCH_MOMENTS):
        reject_moment(job_dir, reason="测试录播只有五个完整时刻。", evidence=["ほら、流れ星だ。"])
        return
    start, end, title, reason, dialogue = _BATCH_MOMENTS[len(delivered)]
    candidates = read_json(job_dir / CANDIDATES_PATH)["candidates"]
    select_moment(
        job_dir, start=start, end=end, title=title, reason=reason,
        evidence=[line[2] for line in dialogue], candidate_id=candidates[0]["id"],
        core_seconds=dialogue[-1][0],
    )


def fixture_workbench(runs_dir: Path) -> Workbench:
    return Workbench(
        runs_dir, source=FixtureSource(duration=86), asr=FixtureAsr(_BATCH_DIALOGUE),
        llm=FixtureChat(), select=fixture_select, fixture_link=FIXTURE_LINK,
    )
