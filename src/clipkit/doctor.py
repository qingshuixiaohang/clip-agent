import importlib.metadata
import os
import shlex
import shutil
import subprocess
import sys

from .errors import ClipkitError
from .media import ffmpeg_path, ffprobe_path


def doctor() -> dict:
    checks = []

    python_ok = sys.version_info >= (3, 12)
    checks.append(
        {
            "name": "python",
            "ok": python_ok,
            "required": True,
            "detail": f"Python {sys.version.split()[0]}（需要 3.12 以上）",
        }
    )

    for name, getter in (("ffmpeg", ffmpeg_path), ("ffprobe", ffprobe_path)):
        try:
            path = getter()
            checks.append(
                {
                    "name": name,
                    "ok": True,
                    "required": True,
                    "detail": f"{path}（{_version_line(path)}）",
                }
            )
        except ClipkitError as exc:
            checks.append(
                {
                    "name": name,
                    "ok": False,
                    "required": True,
                    "detail": str(exc),
                }
            )

    try:
        pysubs2_version = importlib.metadata.version("pysubs2")
        checks.append(
            {
                "name": "pysubs2",
                "ok": True,
                "required": True,
                "detail": f"pysubs2 {pysubs2_version}",
            }
        )
    except importlib.metadata.PackageNotFoundError:
        checks.append(
            {
                "name": "pysubs2",
                "ok": False,
                "required": True,
                "detail": "没有安装 pysubs2，请运行 uv sync",
            }
        )

    configured = {
        "asr_base_url": bool(os.environ.get("CLIPKIT_ASR_BASE_URL")),
        "asr_api_key": bool(os.environ.get("CLIPKIT_ASR_API_KEY")),
        "asr_model": os.environ.get("CLIPKIT_ASR_MODEL") or "qwen-audio-3.1-asr-flash",
        "llm_base_url": bool(os.environ.get("CLIPKIT_LLM_BASE_URL")),
        "llm_api_key": bool(os.environ.get("CLIPKIT_LLM_API_KEY")),
        "llm_model": os.environ.get("CLIPKIT_LLM_MODEL") or "glm-5.3-flash",
        "agent_model": os.environ.get("CLIPKIT_AGENT_MODEL")
        or "workbuddy/deepseek-v4.1-flash",
    }
    checks.append(
        {
            "name": "asr_config",
            "ok": configured["asr_base_url"] and configured["asr_api_key"],
            "required": False,
            "detail": "ASR 接口"
            + ("已配置" if configured["asr_base_url"] else "缺少 CLIPKIT_ASR_BASE_URL")
            + "，API key "
            + ("已配置" if configured["asr_api_key"] else "缺少 CLIPKIT_ASR_API_KEY")
            + f"，模型 {configured['asr_model']}",
        }
    )
    checks.append(
        {
            "name": "llm_config",
            "ok": configured["llm_base_url"] and configured["llm_api_key"],
            "required": False,
            "detail": "聊天模型接口"
            + ("已配置" if configured["llm_base_url"] else "缺少 CLIPKIT_LLM_BASE_URL")
            + "，API key "
            + ("已配置" if configured["llm_api_key"] else "缺少 CLIPKIT_LLM_API_KEY")
            + f"，模型 {configured['llm_model']}",
        }
    )

    claude_command = os.environ.get("CLIPKIT_CLAUDE_COMMAND") or "claude"
    claude_path = _which_command(claude_command)
    checks.append(
        {
            "name": "agent_cli",
            "ok": claude_path is not None,
            "required": False,
            "detail": (
                f"Claude Code：{claude_path}"
                if claude_path
                else f"找不到 {claude_command}；全自动模式需要它"
            ),
        }
    )

    required_ok = all(
        item["ok"] for item in checks if item["required"]
    )
    return {
        "ok": required_ok,
        "checks": checks,
        "configured": configured,
        "warnings": [
            item["name"] for item in checks if not item["ok"] and not item["required"]
        ],
    }


def _version_line(path: str) -> str:
    try:
        result = subprocess.run(
            [path, "-version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "版本未知"
    first = (result.stdout or "").splitlines()
    return first[0].strip() if first else "版本未知"


def _which_command(command: str) -> str | None:
    try:
        parts = shlex.split(command, posix=True)
    except ValueError:
        return None
    if not parts:
        return None
    return shutil.which(parts[0])
