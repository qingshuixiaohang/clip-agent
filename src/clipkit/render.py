import hashlib
import subprocess
import time
from pathlib import Path

from .errors import ClipkitError
from .jobio import (
    fingerprint,
    load_job,
    load_state,
    now,
    read_json,
    save_state,
    write_json,
)
from .media import ffmpeg_path
from .probe import probe_video

CLIPS_DIR = "artifacts/clips"


def render_clip(
    job_dir: Path,
    *,
    subtitles_path: str | Path | None = None,
    output_path: str | Path | None = None,
    source_ranges: tuple[tuple[float, float], ...] | None = None,
    crf: int = 20,
    preset: str = "veryfast",
) -> dict:
    if not 0 <= crf <= 51:
        raise ClipkitError("CRF 必须在 0 到 51 之间")

    job = load_job(job_dir)
    state = load_state(job_dir)
    manifest_path = _resolve_manifest(job_dir, state, subtitles_path)
    manifest_bytes = manifest_path.read_bytes()
    try:
        manifest = read_json(manifest_path)
    except (OSError, ValueError) as exc:
        raise ClipkitError(f"字幕清单不是合法 JSON：{manifest_path}") from exc

    files = manifest.get("files") or {}
    ass_relative = files.get("bilingual_ass")
    if not ass_relative:
        raise ClipkitError("字幕清单里没有双语 ASS 文件")
    ass_path = (job_dir / ass_relative).resolve()
    if not ass_path.is_file():
        raise ClipkitError(f"找不到双语字幕文件：{ass_path}")

    start = float(manifest.get("start") or 0.0)
    end = float(manifest.get("end") or 0.0)
    duration = end - start
    if duration <= 0:
        raise ClipkitError("字幕清单的起止时间不合法")

    video = Path(job["input"]["path"])
    if not video.is_file():
        raise ClipkitError(f"找不到视频文件：{video}")

    subtitle_key = ass_path.parent.name
    if output_path is None:
        output = job_dir / CLIPS_DIR / subtitle_key / "clip.mp4"
    else:
        output = Path(output_path).expanduser().resolve()
    try:
        relative_output = output.relative_to(job_dir.resolve()).as_posix()
    except ValueError:
        relative_output = str(output)

    step_fingerprint = fingerprint(
        {
            "video": job["input_fingerprint"],
            "subtitles": hashlib.sha256(manifest_bytes).hexdigest(),
            "start": start,
            "end": end,
            **({"source_ranges": source_ranges} if source_ranges is not None else {}),
            "crf": int(crf),
            "preset": preset,
        }
    )
    summary_path = job_dir / CLIPS_DIR / subtitle_key / "render.json"
    step = state.get("steps", {}).get("render", {})
    if (
        step.get("status") == "done"
        and step.get("input_fingerprint") == step_fingerprint
        and output.is_file()
        and output.stat().st_size > 0
    ):
        summary = (
            read_json(summary_path)
            if summary_path.is_file()
            else _summary(output, relative_output, start, end, manifest)
        )
        return _result(job_dir, job, summary, reused=True)

    step = {
        "status": "running",
        "input_fingerprint": step_fingerprint,
        "artifact": None,
        "started_at": now(),
        "finished_at": None,
        "duration_seconds": None,
        "cost_usd": 0.0,
        "error": None,
    }
    state.setdefault("steps", {})["render"] = step
    save_state(job_dir, state)

    started = time.perf_counter()
    target = output if source_ranges is None else output.with_suffix(".partial.mp4")
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        inputs = (
            _edit_inputs(video, source_ranges)
            if source_ranges is not None else
            ["-ss", f"{start:.3f}", "-i", str(video), "-t", f"{duration:.3f}",
             "-vf", "subtitles=bilingual.ass"]
        )
        command = [
            ffmpeg_path(),
            "-y",
            "-v",
            "error",
            *inputs,
            "-c:v",
            "libx264",
            "-preset",
            preset,
            "-crf",
            str(crf),
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-movflags",
            "+faststart",
            str(target),
        ]
        result = subprocess.run(
            command,
            cwd=str(ass_path.parent),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if result.returncode != 0 or not target.is_file():
            message = (
                result.stderr.strip() or f"ffmpeg 退出码 {result.returncode}"
            )
            raise ClipkitError(f"渲染视频失败：{message}")
        if target.stat().st_size <= 0:
            raise ClipkitError("渲染出来的视频是空文件")

        summary = _summary(target, relative_output, start, end, manifest,
                           exact_cut=source_ranges is not None)
        if target != output:
            target.replace(output)
        write_json(summary_path, summary)
        step.update(
            status="done",
            artifact=summary_path.relative_to(job_dir).as_posix(),
            finished_at=now(),
            duration_seconds=round(time.perf_counter() - started, 3),
            summary={
                "output": relative_output,
                "duration_seconds": summary["duration_seconds"],
                "size_bytes": summary["size_bytes"],
            },
        )
    except Exception as exc:
        step.update(
            status="failed",
            finished_at=now(),
            duration_seconds=round(time.perf_counter() - started, 3),
            error=str(exc),
        )
        save_state(job_dir, state)
        if isinstance(exc, ClipkitError):
            raise
        raise ClipkitError(f"渲染失败：{exc}") from exc
    finally:
        if target != output:
            target.unlink(missing_ok=True)

    save_state(job_dir, state)
    return _result(job_dir, job, summary, reused=False)


def _edit_inputs(video: Path, ranges: tuple[tuple[float, float], ...]) -> list[str]:
    inputs, graph = [], []
    offset_ms = 0
    for i, (start, end) in enumerate(ranges):
        length_ms = round(end * 1000) - round(start * 1000)
        inputs += ["-threads", "1", "-ss", f"{start:.3f}", "-i", str(video)]
        # A separate seek avoids decoding the gap. Place each video explicitly on
        # the output clock: concat's frame rounding must not accumulate at joins.
        graph.append(f"[{i}:v:0]trim=end={length_ms / 1000:.3f},settb=AVTB,"
                     f"setpts=PTS-STARTPTS+{offset_ms * 1000}[v{i}]")
        # Cut audio to the exact sample, padding only if the original track ends
        # before the retained range does. This keeps subsequent joins aligned.
        graph.append(f"[{i}:a:0]aresample=48000:async=1:first_pts=0,apad,"
                     f"atrim=end_sample={length_ms * 48},asetpts=N/SR/TB[a{i}]")
        offset_ms += length_ms
    video_inputs = "".join(f"[v{i}]" for i in range(len(ranges)))
    audio_inputs = "".join(f"[a{i}]" for i in range(len(ranges)))
    if len(ranges) > 1:
        graph.append(f"{video_inputs}interleave=nb_inputs={len(ranges)}[joined]")
        graph.append(f"{audio_inputs}concat=n={len(ranges)}:v=0:a=1[audio]")
        video_inputs, audio_inputs = "[joined]", "[audio]"
    graph.append(f"{video_inputs}subtitles=bilingual.ass[video]")
    return [*inputs, "-filter_complex_threads", "1", "-filter_complex", ";".join(graph),
            "-map", "[video]", "-map", audio_inputs, "-fps_mode", "vfr", "-enc_time_base:v", "1:1000"]


def _summary(
    output: Path,
    relative_output: str,
    start: float,
    end: float,
    subtitle_manifest: dict,
    *,
    exact_cut: bool = False,
) -> dict:
    _, probe = probe_video(output)
    expected = end - start
    actual = float(probe.get("duration_seconds") or 0.0)
    tolerance = max(0.05, 1 / (probe.get("fps") or 24) + 0.01) if exact_cut else 1.5
    if actual <= 0 or abs(actual - expected) > tolerance:
        raise ClipkitError(
            f"渲染时长不对：期望 {expected:.2f} 秒，实际 {actual:.2f} 秒"
        )
    if not probe.get("audio_codecs"):
        raise ClipkitError("渲染出来的视频没有音频流")
    return {
        "schema_version": 1,
        "output": relative_output,
        "start": start,
        "end": end,
        "duration_seconds": actual,
        "size_bytes": output.stat().st_size,
        "width": probe.get("width"),
        "height": probe.get("height"),
        "fps": probe.get("fps"),
        "video_codec": probe.get("video_codec"),
        "audio_codecs": probe.get("audio_codecs", []),
        "subtitles": subtitle_manifest.get("files", {}),
        "max_cps_observed": subtitle_manifest.get("max_cps_observed"),
    }


def _resolve_manifest(
    job_dir: Path, state: dict, subtitles_path: str | Path | None
) -> Path:
    value = subtitles_path
    if value is None:
        value = state.get("steps", {}).get("subtitles", {}).get("artifact")
    if not value:
        raise ClipkitError("还没有字幕，请先运行 clipkit subtitles")
    path = Path(value)
    if not path.is_absolute():
        path = job_dir / path
    path = path.resolve()
    if not path.is_file():
        raise ClipkitError(f"找不到字幕清单：{path}")
    return path


def _result(job_dir: Path, job: dict, summary: dict, reused: bool) -> dict:
    return {
        "ok": True,
        "job_id": job.get("job_id", job_dir.name),
        "job_dir": str(job_dir),
        "reused": reused,
        "output": summary.get("output"),
        "output_path": str(job_dir / summary["output"])
        if not Path(summary["output"]).is_absolute()
        else summary["output"],
        "start": summary.get("start"),
        "end": summary.get("end"),
        "duration_seconds": summary.get("duration_seconds"),
        "size_bytes": summary.get("size_bytes"),
        "width": summary.get("width"),
        "height": summary.get("height"),
        "audio_codecs": summary.get("audio_codecs", []),
        "cost_usd": 0.0,
    }
