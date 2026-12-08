import argparse
import json
import math
import os
import sys
from functools import partial
from pathlib import Path

from . import __version__
from .agent import DEFAULT_MODEL, run_agent
from .asr import (
    DEFAULT_ASR_WORKERS,
    AsrProvider,
    BailianAsrProvider,
    HttpAsrProvider,
    transcribe_job,
)
from .audio import prepare_audio
from .checks import check_job
from .coarse import DEFAULT_COARSE_WORKERS, coarse_job
from .doctor import doctor
from .errors import ClipkitError
from .frames import extract_frames
from .index import query_transcript
from .jobio import save_state as save_job_state
from .jobs import load_state, run_job
from .llm import ChatProvider
from .prepare import prepare_job
from .produce import produce_job
from .render import render_clip
from .selection import reject_moment, select_moment
from .subtitles import (
    DEFAULT_FONT,
    DEFAULT_MAX_CHARS,
    DEFAULT_MAX_CPS,
    DEFAULT_MAX_LINES,
    build_subtitles,
)
from .translation import translate_range


def _env_float(name: str, default: float = 0.0) -> float:
    try:
        return float(os.environ.get(name) or default)
    except ValueError:
        return default


def _env_float_optional(name: str) -> float | None:
    raw = os.environ.get(name)
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def _add_asr_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--asr-provider",
        default=os.environ.get("CLIPKIT_ASR_PROVIDER") or "http",
        choices=["http", "bailian"],
        help=(
            "http = OpenAI 兼容 /audio/transcriptions；"
            "bailian = 百炼 Qwen-Audio-ASR 原生接口（带时间戳）"
        ),
    )
    parser.add_argument(
        "--asr-base-url",
        default=None,
        help=(
            "ASR 接口地址。http 模式填到 /v1；"
            "bailian 模式填 https://dashscope.aliyuncs.com"
        ),
    )
    parser.add_argument(
        "--asr-model",
        default=os.environ.get("CLIPKIT_ASR_MODEL") or "qwen-audio-3.1-asr-flash",
    )
    parser.add_argument("--asr-api-key-env", default="CLIPKIT_ASR_API_KEY")
    parser.add_argument(
        "--asr-price-per-hour-usd",
        type=float,
        default=_env_float("CLIPKIT_ASR_PRICE_PER_HOUR_USD"),
    )
    parser.add_argument(
        "--asr-workers",
        type=int,
        default=DEFAULT_ASR_WORKERS,
        help="并行转写的音频块数，默认 4；遇到限流可调小到 1",
    )
    parser.add_argument("--language", default="ja")


def _add_llm_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--llm-base-url", default=None)
    parser.add_argument(
        "--llm-model",
        default=os.environ.get("CLIPKIT_LLM_MODEL") or "glm-5.3-flash",
    )
    parser.add_argument("--llm-api-key-env", default="CLIPKIT_LLM_API_KEY")
    parser.add_argument(
        "--llm-price-per-1m-input-usd",
        type=float,
        default=_env_float("CLIPKIT_LLM_PRICE_INPUT_PER_1M_USD"),
    )
    parser.add_argument(
        "--llm-price-per-1m-output-usd",
        type=float,
        default=_env_float("CLIPKIT_LLM_PRICE_OUTPUT_PER_1M_USD"),
    )


def _add_agent_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--claude-command", default=os.environ.get("CLIPKIT_CLAUDE_COMMAND") or "claude",
        help="Claude Code 可执行文件，默认 claude",
    )
    parser.add_argument("--model", default=os.environ.get("CLIPKIT_AGENT_MODEL") or DEFAULT_MODEL)
    parser.add_argument(
        "--agent-price-per-1m-input-usd", type=float,
        default=_env_float_optional("CLIPKIT_AGENT_PRICE_INPUT_PER_1M_USD"),
        help="选片 Agent 的输入单价（美元/百万 token），默认跟随 LLM 单价",
    )
    parser.add_argument(
        "--agent-price-per-1m-output-usd", type=float,
        default=_env_float_optional("CLIPKIT_AGENT_PRICE_OUTPUT_PER_1M_USD"),
        help="选片 Agent 的输出单价（美元/百万 token），默认跟随 LLM 单价",
    )
    parser.add_argument("--timeout", type=float, default=3600.0)
    parser.add_argument(
        "--agent-max-budget-usd", type=float, default=None,
        help="选片 Agent 的花费上限；默认用剩余预算的 80%%",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="clipkit", description="Clip Agent 的确定性媒体工具包"
    )
    parser.add_argument("--version", action="version", version=f"clipkit {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="为视频建立任务文件夹并读取视频信息")
    run.add_argument("video", type=Path)
    run.add_argument("--jobs-dir", type=Path, default=Path("data/jobs"))
    run.add_argument("--json", action="store_true", dest="as_json")

    state = sub.add_parser("state", help="读取任务进度")
    state.add_argument("job", type=Path)
    state.add_argument("--jobs-dir", type=Path, default=Path("data/jobs"))

    audio = sub.add_parser("audio", help="抽取音频并按静音处切片")
    audio.add_argument("job", type=Path)
    audio.add_argument("--jobs-dir", type=Path, default=Path("data/jobs"))
    audio.add_argument(
        "--max-chunk-seconds",
        type=float,
        default=270.0,
        help="每段最长秒数，默认 270（给 Qwen3-ASR 5 分钟/10MB 限制留余量）",
    )
    audio.add_argument("--min-chunk-seconds", type=float, default=30.0)
    audio.add_argument("--search-window-seconds", type=float, default=30.0)
    audio.add_argument("--silence-noise-db", type=float, default=-35.0)
    audio.add_argument("--silence-min-seconds", type=float, default=0.5)
    audio.add_argument("--json", action="store_true", dest="as_json")

    transcribe = sub.add_parser("transcribe", help="调用语音识别，生成整场日语转写")
    transcribe.add_argument("job", type=Path)
    transcribe.add_argument("--jobs-dir", type=Path, default=Path("data/jobs"))
    _add_asr_args(transcribe)
    transcribe.add_argument("--json", action="store_true", dest="as_json")

    index = sub.add_parser("index", help="按关键词或时间段查整场转写")
    index.add_argument("job", type=Path)
    index.add_argument("--jobs-dir", type=Path, default=Path("data/jobs"))
    index.add_argument("--keyword", default=None)
    index.add_argument("--start", type=float, default=None)
    index.add_argument("--end", type=float, default=None)
    index.add_argument(
        "--context", type=float, default=0.0, help="命中前后额外带多少秒"
    )
    index.add_argument(
        "--limit", type=int, default=200, help="最多返回多少条；0 表示不限制"
    )
    index.add_argument("--json", action="store_true", dest="as_json")

    coarse = sub.add_parser("coarse", help="用便宜模型粗筛候选窗口")
    coarse.add_argument("job", type=Path)
    coarse.add_argument("--jobs-dir", type=Path, default=Path("data/jobs"))
    coarse.add_argument("--llm-base-url", default=None)
    coarse.add_argument("--llm-model", default="glm-5.3-flash")
    coarse.add_argument("--llm-api-key-env", default="CLIPKIT_LLM_API_KEY")
    coarse.add_argument("--llm-price-per-1m-input-usd", type=float, default=0.0)
    coarse.add_argument("--llm-price-per-1m-output-usd", type=float, default=0.0)
    coarse.add_argument("--window-seconds", type=float, default=180.0)
    coarse.add_argument("--overlap-seconds", type=float, default=60.0)
    coarse.add_argument("--top", type=int, default=15)
    coarse.add_argument("--batch-size", type=int, default=10)
    coarse.add_argument(
        "--coarse-workers",
        type=int,
        default=DEFAULT_COARSE_WORKERS,
        help="并行粗筛的批次数，默认 4；遇到限流可调小到 1",
    )
    coarse.add_argument("--json", action="store_true", dest="as_json")

    frames = sub.add_parser("frames", help="按时间范围抽若干帧给 Agent 看画面")
    frames.add_argument("job", type=Path)
    frames.add_argument("--jobs-dir", type=Path, default=Path("data/jobs"))
    frames.add_argument("--start", type=float, required=True, help="开始秒数")
    frames.add_argument("--end", type=float, required=True, help="结束秒数")
    frames.add_argument(
        "--count", type=int, default=8, help="抽几帧，默认 8（范围 1-24）"
    )
    frames.add_argument(
        "--width", type=int, default=640, help="缩放宽度，默认 640；0 表示保持原尺寸"
    )
    frames.add_argument("--json", action="store_true", dest="as_json")

    translate = sub.add_parser("translate", help="把选中的片段翻译成简体中文")
    translate.add_argument("job", type=Path)
    translate.add_argument("--jobs-dir", type=Path, default=Path("data/jobs"))
    translate.add_argument("--start", type=float, required=True, help="开始秒数")
    translate.add_argument("--end", type=float, required=True, help="结束秒数")
    translate.add_argument(
        "--context-seconds",
        type=float,
        default=60.0,
        help="前后各取多少秒字幕做语境和术语表，默认 60",
    )
    translate.add_argument("--llm-base-url", default=None)
    translate.add_argument("--llm-model", default="glm-5.3-flash")
    translate.add_argument("--llm-api-key-env", default="CLIPKIT_LLM_API_KEY")
    translate.add_argument("--llm-price-per-1m-input-usd", type=float, default=0.0)
    translate.add_argument("--llm-price-per-1m-output-usd", type=float, default=0.0)
    translate.add_argument("--json", action="store_true", dest="as_json")

    subtitles = sub.add_parser("subtitles", help="生成日语、中文和双语字幕文件")
    subtitles.add_argument("job", type=Path)
    subtitles.add_argument("--jobs-dir", type=Path, default=Path("data/jobs"))
    subtitles.add_argument(
        "--translation", default=None, help="翻译 JSON；默认用最近一次翻译"
    )
    subtitles.add_argument(
        "--max-chars", type=int, default=DEFAULT_MAX_CHARS, help="每行最多几个字"
    )
    subtitles.add_argument(
        "--max-lines", type=int, default=DEFAULT_MAX_LINES, help="每屏最多几行"
    )
    subtitles.add_argument(
        "--max-cps", type=float, default=DEFAULT_MAX_CPS, help="每秒最多几个字"
    )
    subtitles.add_argument("--font", default=DEFAULT_FONT, help="字幕字体名")
    subtitles.add_argument(
        "--subtitle-position",
        choices=("bottom", "top"),
        default="bottom",
        help="双语字幕放画面底部还是顶部，默认 bottom",
    )
    subtitles.add_argument("--json", action="store_true", dest="as_json")

    render = sub.add_parser("render", help="剪出片段并烧录双语字幕")
    render.add_argument("job", type=Path)
    render.add_argument("--jobs-dir", type=Path, default=Path("data/jobs"))
    render.add_argument(
        "--subtitles", default=None, help="字幕清单；默认用最近一次字幕"
    )
    render.add_argument("--output", type=Path, default=None)
    render.add_argument("--crf", type=int, default=20)
    render.add_argument("--preset", default="veryfast")
    render.add_argument("--json", action="store_true", dest="as_json")

    check = sub.add_parser("check", help="自检成片：时长、音轨、黑屏、字幕排版")
    check.add_argument("job", type=Path)
    check.add_argument("--jobs-dir", type=Path, default=Path("data/jobs"))
    check.add_argument(
        "--silent-db",
        type=float,
        default=-45.0,
        help="最大音量低于这个值就当作没声音，默认 -45 dB",
    )
    check.add_argument(
        "--black-ratio",
        type=float,
        default=0.7,
        help="黑屏时长占比上限，默认 0.7",
    )
    check.add_argument("--json", action="store_true", dest="as_json")

    prepare = sub.add_parser(
        "prepare", help="建任务、抽音频、转写、粗筛，给选片 Agent 备料"
    )
    prepare.add_argument("video", type=Path)
    prepare.add_argument("--jobs-dir", type=Path, default=Path("data/jobs"))
    _add_asr_args(prepare)
    _add_llm_args(prepare)
    prepare.add_argument(
        "--no-coarse", action="store_true", help="跳过粗筛，直接看整场转写"
    )
    prepare.add_argument(
        "--coarse-workers",
        type=int,
        default=DEFAULT_COARSE_WORKERS,
        help="并行粗筛的批次数，默认 4",
    )
    prepare.add_argument("--json", action="store_true", dest="as_json")

    select = sub.add_parser("select", help="记录 Agent 选中的片段和理由")
    select.add_argument("job", type=Path)
    select.add_argument("--jobs-dir", type=Path, default=Path("data/jobs"))
    select.add_argument(
        "--none",
        action="store_true",
        help="整场没有值得剪的片段时使用，只写理由和证据",
    )
    select.add_argument("--start", type=float, default=None, help="开始秒数")
    select.add_argument("--end", type=float, default=None, help="结束秒数")
    select.add_argument("--title", default=None)
    select.add_argument("--reason", required=True)
    select.add_argument(
        "--evidence",
        action="append",
        default=[],
        help="真实转写原句或画面说明，可重复",
    )
    select.add_argument("--candidate", default=None, help="候选编号，例如 c001")
    select.add_argument("--core", type=float, default=None, help="核心时刻在原片中的秒数")
    select.add_argument("--confidence", type=float, default=0.7)
    select.add_argument("--min-seconds", type=float, default=10.0)
    select.add_argument(
        "--max-seconds",
        type=float,
        default=0.0,
        help="自定义硬上限；0 表示不设上限（超过 15 分钟需 --long-reason）",
    )
    select.add_argument(
        "--long-reason",
        default="",
        help="片段超过 15 分钟时，说明为什么必须保留完整长度",
    )
    select.add_argument("--json", action="store_true", dest="as_json")

    produce = sub.add_parser(
        "produce", help="按选片结果翻译、做字幕、渲染并自检"
    )
    produce.add_argument("job", type=Path)
    produce.add_argument("--jobs-dir", type=Path, default=Path("data/jobs"))
    _add_llm_args(produce)
    produce.add_argument("--font", default=DEFAULT_FONT)
    produce.add_argument("--max-chars", type=int, default=DEFAULT_MAX_CHARS)
    produce.add_argument("--max-lines", type=int, default=DEFAULT_MAX_LINES)
    produce.add_argument("--max-cps", type=float, default=DEFAULT_MAX_CPS)
    produce.add_argument(
        "--subtitle-position",
        choices=("bottom", "top"),
        default="bottom",
        help="双语字幕放画面底部还是顶部，默认 bottom",
    )
    produce.add_argument("--crf", type=int, default=20)
    produce.add_argument("--preset", default="veryfast")
    produce.add_argument("--silent-db", type=float, default=-45.0)
    produce.add_argument("--black-ratio", type=float, default=0.7)
    produce.add_argument("--json", action="store_true", dest="as_json")

    agent = sub.add_parser(
        "agent", help="全自动：备料后让 Claude Code 选片，再产出成片"
    )
    agent.add_argument("video", type=Path)
    agent.add_argument("--jobs-dir", type=Path, default=Path("data/jobs"))
    _add_asr_args(agent)
    _add_llm_args(agent)
    agent.add_argument("--no-coarse", action="store_true")
    agent.add_argument(
        "--coarse-workers",
        type=int,
        default=DEFAULT_COARSE_WORKERS,
        help="并行粗筛的批次数，默认 4",
    )
    _add_agent_args(agent)
    agent.add_argument(
        "--claude-arg",
        action="append",
        default=[],
        dest="claude_args",
        help="额外传给 Claude Code 的参数，可重复",
    )
    agent.add_argument("--json", action="store_true", dest="as_json")

    workbench = sub.add_parser("workbench", help="打开本机剪辑台（B 站公开录播）")
    workbench.add_argument("--port", type=int, default=8765)
    workbench.add_argument("--runs-dir", type=Path, default=Path("data/workbench"))
    workbench.add_argument("--fixture", action="store_true", help="只用离线测试录播和模型替身，不联网")
    _add_asr_args(workbench)
    _add_llm_args(workbench)
    _add_agent_args(workbench)

    doctor_cmd = sub.add_parser("doctor", help="检查 FFmpeg、依赖和模型配置")
    doctor_cmd.add_argument("--json", action="store_true", dest="as_json")

    budget = sub.add_parser(
        "budget", help="查看或调整任务预算，确认超过 80%% 后继续"
    )
    budget.add_argument("job", type=Path)
    budget.add_argument("--jobs-dir", type=Path, default=Path("data/jobs"))
    budget.add_argument("--limit-usd", type=float, default=None)
    budget.add_argument("--approve-over-80", action="store_true")
    budget.add_argument("--json", action="store_true", dest="as_json")

    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "run":
            return _cmd_run(args)
        if args.command == "state":
            return _cmd_state(args)
        if args.command == "audio":
            return _cmd_audio(args)
        if args.command == "transcribe":
            return _cmd_transcribe(args)
        if args.command == "index":
            return _cmd_index(args)
        if args.command == "coarse":
            return _cmd_coarse(args)
        if args.command == "frames":
            return _cmd_frames(args)
        if args.command == "translate":
            return _cmd_translate(args)
        if args.command == "subtitles":
            return _cmd_subtitles(args)
        if args.command == "render":
            return _cmd_render(args)
        if args.command == "check":
            return _cmd_check(args)
        if args.command == "prepare":
            return _cmd_prepare(args)
        if args.command == "select":
            return _cmd_select(args)
        if args.command == "produce":
            return _cmd_produce(args)
        if args.command == "agent":
            return _cmd_agent(args)
        if args.command == "workbench":
            return _cmd_workbench(args)
        if args.command == "doctor":
            return _cmd_doctor(args)
        if args.command == "budget":
            return _cmd_budget(args)
    except ClipkitError as exc:
        print(f"clipkit: {exc}", file=sys.stderr)
        return 1
    return 2


def _cmd_workbench(args) -> int:
    from .workbench_fixtures import fixture_workbench
    from .workbench_http import create_server

    if not 0 <= args.port <= 65535:
        raise ClipkitError("端口必须在 0 到 65535 之间")
    workbench = fixture_workbench(args.runs_dir) if args.fixture else _live_workbench(args)
    mode = "离线测试" if args.fixture else "公开录播"
    try:
        with workbench, create_server(workbench, port=args.port) as server:
            print(f"剪辑台（{mode}）：http://127.0.0.1:{server.server_port}/", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
    except OSError as exc:
        raise ClipkitError(f"无法启动本机剪辑台：{exc}") from exc
    return 0


def _live_workbench(args):
    from .agent import select_with_agent
    from .bilibili import BilibiliSource
    from .workbench import Workbench

    asr, llm = _asr_provider(args), _chat_provider(args)
    asr_price = args.asr_price_per_hour_usd
    llm_in, llm_out = args.llm_price_per_1m_input_usd, args.llm_price_per_1m_output_usd
    agent_in = args.agent_price_per_1m_input_usd
    agent_out = args.agent_price_per_1m_output_usd
    agent_in = llm_in if agent_in is None else agent_in
    agent_out = llm_out if agent_out is None else agent_out
    rates = (asr_price, llm_in, llm_out, agent_in, agent_out)
    if (not all(math.isfinite(rate) and rate >= 0 for rate in rates) or asr_price <= 0
            or llm_in + llm_out <= 0):
        raise ClipkitError("请配置实际的 ASR、LLM 单价，确保剪辑台能执行预算保护；离线测试请用 --fixture")
    if (not math.isfinite(args.timeout) or args.timeout <= 0 or args.asr_workers < 1
            or (args.agent_max_budget_usd is not None and (
                not math.isfinite(args.agent_max_budget_usd) or args.agent_max_budget_usd <= 0.01
            ))):
        raise ClipkitError("Agent 的超时时间必须大于 0，Agent 预算必须大于 $0.01，ASR 并行数至少为 1")
    return Workbench(
        args.runs_dir, source=BilibiliSource(), asr=asr, llm=llm,
        asr_workers=args.asr_workers, language=args.language,
        asr_price_per_hour_usd=asr_price,
        llm_price_per_1m_input_usd=llm_in, llm_price_per_1m_output_usd=llm_out,
        agent_max_budget_usd=args.agent_max_budget_usd,
        select_paid=partial(
            select_with_agent, claude_command=args.claude_command, model=args.model,
            price_in=agent_in, price_out=agent_out, timeout=args.timeout,
            max_budget_usd=args.agent_max_budget_usd,
            provider_key_names=(args.asr_api_key_env, args.llm_api_key_env),
        ),
    )


def _cmd_run(args) -> int:
    result = run_job(args.video, args.jobs_dir)
    if args.as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _print_run(result)
    return 0


def _cmd_state(args) -> int:
    _, state = load_state(args.job, args.jobs_dir)
    print(json.dumps(state, ensure_ascii=False, indent=2))
    return 0


def _cmd_audio(args) -> int:
    job_dir = _resolve_job(args.job, args.jobs_dir)
    result = prepare_audio(
        job_dir,
        max_chunk_seconds=args.max_chunk_seconds,
        min_chunk_seconds=args.min_chunk_seconds,
        search_window_seconds=args.search_window_seconds,
        silence_noise_db=args.silence_noise_db,
        silence_min_seconds=args.silence_min_seconds,
    )
    if args.as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _print_audio(result)
    return 0


def _cmd_transcribe(args) -> int:
    job_dir = _resolve_job(args.job, args.jobs_dir)
    provider = _asr_provider(args)
    result = transcribe_job(
        job_dir,
        provider,
        language=args.language,
        price_per_hour_usd=args.asr_price_per_hour_usd,
        workers=args.asr_workers,
    )
    if args.as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _print_transcribe(result)
    return 0


def _cmd_index(args) -> int:
    job_dir = _resolve_job(args.job, args.jobs_dir)
    result = query_transcript(
        job_dir,
        keyword=args.keyword,
        start=args.start,
        end=args.end,
        context=args.context,
        limit=args.limit,
    )
    if args.as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _print_index(result)
    return 0


def _cmd_coarse(args) -> int:
    job_dir = _resolve_job(args.job, args.jobs_dir)
    provider = _chat_provider(args)
    result = coarse_job(
        job_dir,
        provider,
        window_seconds=args.window_seconds,
        overlap_seconds=args.overlap_seconds,
        top=args.top,
        batch_size=args.batch_size,
        price_per_1m_input_usd=args.llm_price_per_1m_input_usd,
        price_per_1m_output_usd=args.llm_price_per_1m_output_usd,
        workers=args.coarse_workers,
    )
    if args.as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _print_coarse(result)
    return 0


def _cmd_translate(args) -> int:
    job_dir = _resolve_job(args.job, args.jobs_dir)
    provider = _chat_provider(args)
    result = translate_range(
        job_dir,
        provider,
        start=args.start,
        end=args.end,
        context_seconds=args.context_seconds,
        price_per_1m_input_usd=args.llm_price_per_1m_input_usd,
        price_per_1m_output_usd=args.llm_price_per_1m_output_usd,
    )
    if args.as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _print_translate(result)
    return 0


def _chat_provider(args) -> ChatProvider:
    base_url = args.llm_base_url or os.environ.get("CLIPKIT_LLM_BASE_URL")
    if not base_url:
        raise ClipkitError("需要 --llm-base-url 或环境变量 CLIPKIT_LLM_BASE_URL")
    return ChatProvider(
        base_url,
        args.llm_model,
        api_key=os.environ.get(args.llm_api_key_env),
    )


def _asr_provider(args) -> AsrProvider:
    base_url = args.asr_base_url or os.environ.get("CLIPKIT_ASR_BASE_URL")
    if not base_url:
        raise ClipkitError("需要 --asr-base-url 或环境变量 CLIPKIT_ASR_BASE_URL")
    provider = (
        getattr(args, "asr_provider", None)
        or os.environ.get("CLIPKIT_ASR_PROVIDER")
        or "http"
    )
    api_key = os.environ.get(args.asr_api_key_env)
    if provider == "bailian":
        return BailianAsrProvider(base_url, args.asr_model, api_key=api_key)
    return HttpAsrProvider(base_url, args.asr_model, api_key=api_key)


def _cmd_subtitles(args) -> int:
    job_dir = _resolve_job(args.job, args.jobs_dir)
    result = build_subtitles(
        job_dir,
        translation_path=args.translation,
        max_chars=args.max_chars,
        max_lines=args.max_lines,
        max_cps=args.max_cps,
        font_name=args.font,
        position=args.subtitle_position,
    )
    if args.as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _print_subtitles(result)
    return 0


def _cmd_render(args) -> int:
    job_dir = _resolve_job(args.job, args.jobs_dir)
    result = render_clip(
        job_dir,
        subtitles_path=args.subtitles,
        output_path=args.output,
        crf=args.crf,
        preset=args.preset,
    )
    if args.as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _print_render(result)
    return 0


def _cmd_check(args) -> int:
    job_dir = _resolve_job(args.job, args.jobs_dir)
    result = check_job(
        job_dir,
        silent_db=args.silent_db,
        black_ratio_limit=args.black_ratio,
    )
    if args.as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _print_check(result)
    return 0 if result["ok"] else 1


def _cmd_prepare(args) -> int:
    llm_provider = None
    if not args.no_coarse and (
        args.llm_base_url or os.environ.get("CLIPKIT_LLM_BASE_URL")
    ):
        llm_provider = _chat_provider(args)
    result = prepare_job(
        args.video,
        args.jobs_dir,
        asr_provider=_asr_provider(args),
        asr_price_per_hour_usd=args.asr_price_per_hour_usd,
        language=args.language,
        llm_provider=llm_provider,
        llm_price_per_1m_input_usd=args.llm_price_per_1m_input_usd,
        llm_price_per_1m_output_usd=args.llm_price_per_1m_output_usd,
        asr_workers=args.asr_workers,
        coarse_workers=args.coarse_workers,
        coarse=not args.no_coarse,
    )
    if args.as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _print_prepare(result)
    return 0


def _cmd_select(args) -> int:
    job_dir = _resolve_job(args.job, args.jobs_dir)
    if args.none:
        if (
            args.start is not None
            or args.end is not None
            or args.title
            or args.candidate
            or args.core is not None
            or args.long_reason
        ):
            raise ClipkitError(
                "--none 不能和 --start/--end/--title/--candidate/--core/"
                "--long-reason 一起用"
            )
        result = reject_moment(
            job_dir,
            reason=args.reason,
            evidence=args.evidence,
        )
    else:
        missing = [
            name
            for name, value in (
                ("--start", args.start),
                ("--end", args.end),
                ("--title", args.title),
            )
            if value is None or value == ""
        ]
        if missing:
            raise ClipkitError(
                "选片段需要 " + "、".join(missing) + "；整场不剪请用 --none"
            )
        result = select_moment(
            job_dir,
            start=args.start,
            end=args.end,
            title=args.title,
            reason=args.reason,
            evidence=args.evidence,
            candidate_id=args.candidate,
            core_seconds=args.core,
            confidence=args.confidence,
            min_seconds=args.min_seconds,
            max_seconds=args.max_seconds,
            long_reason=args.long_reason,
        )
    if args.as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _print_select(result)
    return 0


def _cmd_produce(args) -> int:
    job_dir = _resolve_job(args.job, args.jobs_dir)
    result = produce_job(
        job_dir,
        _chat_provider(args),
        price_per_1m_input_usd=args.llm_price_per_1m_input_usd,
        price_per_1m_output_usd=args.llm_price_per_1m_output_usd,
        font_name=args.font,
        max_chars=args.max_chars,
        max_lines=args.max_lines,
        max_cps=args.max_cps,
        subtitle_position=args.subtitle_position,
        crf=args.crf,
        preset=args.preset,
        silent_db=args.silent_db,
        black_ratio_limit=args.black_ratio,
    )
    if args.as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _print_produce(result)
    return 0 if result["ok"] else 1


def _cmd_agent(args) -> int:
    result = run_agent(
        args.video,
        args.jobs_dir,
        asr_provider=_asr_provider(args),
        llm_provider=_chat_provider(args),
        asr_price_per_hour_usd=args.asr_price_per_hour_usd,
        llm_price_per_1m_input_usd=args.llm_price_per_1m_input_usd,
        llm_price_per_1m_output_usd=args.llm_price_per_1m_output_usd,
        agent_price_per_1m_input_usd=args.agent_price_per_1m_input_usd,
        agent_price_per_1m_output_usd=args.agent_price_per_1m_output_usd,
        language=args.language,
        asr_workers=args.asr_workers,
        coarse_workers=args.coarse_workers,
        coarse=not args.no_coarse,
        claude_command=args.claude_command,
        model=args.model,
        extra_args=args.claude_args,
        timeout=args.timeout,
        max_budget_usd=args.agent_max_budget_usd,
        project_root=_project_root(),
    )
    if args.as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _print_agent(result)
    return 0 if result["ok"] else 1


def _cmd_doctor(args) -> int:
    result = doctor()
    if args.as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _print_doctor(result)
    return 0 if result["ok"] else 1


def _cmd_budget(args) -> int:
    job_dir, state = load_state(args.job, args.jobs_dir)
    budget = state.setdefault(
        "budget", {"limit_usd": 3.0, "spent_usd": 0.0}
    )
    changed = False
    if args.limit_usd is not None:
        if args.limit_usd <= 0:
            raise ClipkitError("预算上限必须大于 0")
        budget["limit_usd"] = float(args.limit_usd)
        changed = True
    if args.approve_over_80:
        budget["over_80_approved"] = True
        changed = True
    if changed:
        save_job_state(job_dir, state)
    result = {
        "job_dir": str(job_dir),
        "limit_usd": float(budget.get("limit_usd") or 0.0),
        "spent_usd": float(budget.get("spent_usd") or 0.0),
        "remaining_usd": round(
            float(budget.get("limit_usd") or 0.0)
            - float(budget.get("spent_usd") or 0.0),
            6,
        ),
        "over_80_approved": bool(budget.get("over_80_approved")),
        "changed": changed,
    }
    if args.as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"任务目录：{result['job_dir']}")
        print(
            f"预算：上限 ${result['limit_usd']}，"
            f"已花 ${result['spent_usd']}，"
            f"剩余 ${result['remaining_usd']}"
        )
        print(
            "80% 确认："
            + ("已确认" if result["over_80_approved"] else "未确认")
        )
    return 0


def _cmd_frames(args) -> int:
    job_dir = _resolve_job(args.job, args.jobs_dir)
    result = extract_frames(
        job_dir,
        start=args.start,
        end=args.end,
        count=args.count,
        width=args.width,
    )
    if args.as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _print_frames(result)
    return 0


def _project_root() -> Path:
    candidates = [
        Path.cwd(),
        Path(__file__).resolve().parents[2],
    ]
    for candidate in candidates:
        if (
            candidate / ".claude" / "skills" / "clipkit" / "SKILL.md"
        ).is_file():
            return candidate
    return Path.cwd()


def _resolve_job(job: Path, jobs_dir: Path) -> Path:
    job_dir = job if job.is_dir() else jobs_dir / job
    job_dir = job_dir.resolve()
    if not (job_dir / "job.json").is_file():
        raise ClipkitError(f"找不到任务：{job_dir}")
    return job_dir


def _print_audio(result: dict) -> None:
    print(f"任务目录：{result['job_dir']}")
    print(f"音频：{result['audio']}（{result['duration_seconds']} 秒）")
    print(f"切片：{result['chunk_count']} 段")
    print(f"复用：{'是' if result['reused'] else '否'}")


def _print_transcribe(result: dict) -> None:
    print(f"任务目录：{result['job_dir']}")
    print(
        f"转写：{result['segment_count']} 条，来自 {result['chunk_count']} 个音频切片"
    )
    print(f"模型：{result['provider']}/{result['model']}")
    print(f"花费：${result['cost_usd']}")
    print(f"复用：{'是' if result['reused'] else '否'}")


def _print_index(result: dict) -> None:
    if result["count"] == 0:
        print("没有命中")
        return
    if result["truncated"]:
        print(f"命中 {result['total']} 条，显示前 {result['count']} 条：")
    else:
        print(f"命中 {result['total']} 条：")
    for segment in result["segments"]:
        print(
            f"[{_format_time(segment['start'])} - "
            f"{_format_time(segment['end'])}] {segment['text']}"
        )


def _print_coarse(result: dict) -> None:
    print(f"任务目录：{result['job_dir']}")
    print(
        f"候选：{result['candidate_count']} 个（从 {result['window_count']} 个窗口）"
    )
    print(f"花费：${result['cost_usd']}")
    print(f"复用：{'是' if result['reused'] else '否'}")
    for candidate in result["candidates"]:
        print(
            f"  {candidate['id']} "
            f"[{_format_time(candidate['start'])} - "
            f"{_format_time(candidate['end'])}] "
            f"{candidate['score']} 分 — {candidate['reason']}"
        )


def _print_translate(result: dict) -> None:
    print(f"任务目录：{result['job_dir']}")
    print(
        f"翻译：{result['line_count']} 行，术语 {result['glossary_count']} 个"
    )
    print(f"花费：${result['cost_usd']}")
    print(f"文件：{result['artifact']}")
    print(f"复用：{'是' if result['reused'] else '否'}")


def _print_subtitles(result: dict) -> None:
    print(f"任务目录：{result['job_dir']}")
    print(
        f"字幕：日语 {result['event_count'].get('ja', 0)} 条，"
        f"中文 {result['event_count'].get('zh', 0)} 条"
    )
    print(f"最高语速：{result['max_cps_observed']} 字/秒")
    if result["cps_violation_count"]:
        print(f"注意：{result['cps_violation_count']} 条超过语速上限")
    for name, path in result["files"].items():
        print(f"  {name}: {path}")
    print(f"复用：{'是' if result['reused'] else '否'}")


def _print_render(result: dict) -> None:
    print(f"任务目录：{result['job_dir']}")
    print(f"成片：{result['output_path']}")
    print(
        f"时长：{result['duration_seconds']} 秒，"
        f"{result['width']}x{result['height']}，"
        f"{result['size_bytes']} 字节"
    )
    print(f"复用：{'是' if result['reused'] else '否'}")


def _print_check(result: dict) -> None:
    print(f"任务目录：{result['job_dir']}")
    for item in result["checks"]:
        mark = "通过" if item["ok"] else "失败"
        print(f"  [{mark}] {item['name']}：{item['detail']}")
    for warning in result["warnings"]:
        print(f"  注意：{warning}")
    print(f"结论：{'合格' if result['ok'] else '不合格'}")
    print(f"报告：{result['report']}")
    print(f"复用：{'是' if result['reused'] else '否'}")


def _print_frames(result: dict) -> None:
    print(f"任务目录：{result['job_dir']}")
    print(
        f"帧：{result['frame_count']} 张，"
        f"[{_format_time(result['start'])} - "
        f"{_format_time(result['end'])}]，宽 {result['width']} 像素"
    )
    print(f"清单：{result['manifest']}")
    print(f"复用：{'是' if result['reused'] else '否'}")
    for frame in result["frames"]:
        print(f"  {frame['path']} @ {_format_time(frame['time'])}")


def _print_doctor(result: dict) -> None:
    for item in result["checks"]:
        mark = "通过" if item["ok"] else "注意"
        suffix = "" if item["required"] else "（可选）"
        print(f"  [{mark}] {item['name']}{suffix}：{item['detail']}")
    if result["warnings"]:
        print("提示：可选配置还没就绪，不影响本地命令，但跑不了完整流程。")
    print(f"结论：{'核心环境可用' if result['ok'] else '核心环境有问题'}")


def _print_prepare(result: dict) -> None:
    print(f"任务目录：{result['job_dir']}")
    transcript = result["transcript"]
    print(f"转写：{transcript['segment_count']} 条（花费 ${transcript['cost_usd']}）")
    print(f"音频：{result['audio']['chunk_count']} 段")
    coarse = result.get("coarse")
    if coarse:
        print(
            f"粗筛：{coarse['candidate_count']} 个候选"
            f"（花费 ${coarse['cost_usd']}）"
        )
    else:
        print("粗筛：跳过（没有配置聊天模型）")
    print("下一步：让 Agent 看候选和画面，然后用 clipkit select 记录选择")


def _print_select(result: dict) -> None:
    print(f"任务目录：{result['job_dir']}")
    if result.get("none"):
        print("结论：整场不剪")
        print(f"理由：{result['reason']}")
        for item in result["evidence"]:
            print(f"  证据：{item}")
        print(f"记录：{result['selection']}")
        print(f"复用：{'是' if result['reused'] else '否'}")
        return
    print(f"选中：{result['title']}")
    print(
        f"时间：{_format_time(result['start'])} – "
        f"{_format_time(result['end'])}"
        f"（{result['duration_seconds']} 秒，置信度 {result['confidence']}）"
    )
    print(f"理由：{result['reason']}")
    for item in result["evidence"]:
        print(f"  证据：{item}")
    print(f"记录：{result['selection']}")
    print(f"复用：{'是' if result['reused'] else '否'}")


def _print_produce(result: dict) -> None:
    print(f"任务目录：{result['job_dir']}")
    print(f"片段：{result['selection'].get('title')}")
    print(f"成片：{result['output_path']}")
    print(f"总花费：${result['cost_usd']}")
    print(f"报告：{result['report_md']}")
    print(f"自检：{'合格' if result['ok'] else '不合格'}")
    for item in result["check"]["checks"]:
        if not item["ok"]:
            print(f"  失败：{item['name']}：{item['detail']}")
    print(f"复用：{'是' if result['reused'] else '否'}")


def _print_agent(result: dict) -> None:
    print(f"任务目录：{result['job_dir']}")
    agent = result.get("agent") or {}
    print(
        f"选片 Agent：{agent.get('model')}，"
        f"{agent.get('elapsed_seconds')} 秒，"
        f"${agent.get('cost_usd')}"
    )
    if agent.get("usage_incomplete"):
        print("选片 Agent 用量未完整返回，以上只包含已计花费。")
    if not result["ok"]:
        print(f"失败：{result.get('error')}")
        print(f"记录：{result['record']}")
        return
    print(f"成片：{result['output_path']}")
    print(f"总花费：${result['cost_usd']}")
    print(f"报告：{result['report_md']}")
    print(f"自检：合格（{len(result['check']['checks'])} 项）")


def _format_time(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    remainder = seconds % 60
    return f"{hours:02d}:{minutes:02d}:{remainder:06.3f}"


def _print_run(result: dict) -> None:
    video = result.get("video") or {}
    print(f"任务目录：{result['job_dir']}")
    if video:
        print(
            "视频：{width}x{height}，{fps} fps，{duration} 秒，{codec}，音频 {audio}".format(
                width=video.get("width"),
                height=video.get("height"),
                fps=video.get("fps"),
                duration=video.get("duration_seconds"),
                codec=video.get("video_codec"),
                audio=", ".join(video.get("audio_codecs") or []) or "无",
            )
        )
    print(f"进度：{', '.join(f'{k}={v}' for k, v in result['steps'].items())}")
    print(f"复用：{'是' if result['reused'] else '否'}")
