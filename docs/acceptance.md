# 真实素材验收清单

这份清单用来验证 MVP：**一场真实日语 VTuber 直播录播进，一个 Agent 自己选的、带日语和简体中文双语字幕的 MP4 出**。验收时不能手动指定时间戳，也不能用假数据。

## 0. 准备

- [ ] Windows / macOS / Linux 上装好 Python 3.12、`uv`、FFmpeg（需要 libass，能跑 `subtitles` 滤镜）。
- [ ] 自己准备一段真实日语 VTuber 游戏直播录播（优先《鸣潮》剧情回放），不要预先剪好，也不要告诉 Agent 时间点。
- [ ] 准备两个付费 API：
  - ASR：默认按阿里云百炼 Qwen-Audio-ASR 原生接口写（带毫秒时间戳，支持本地音频 base64）。也可以把 `CLIPKIT_ASR_PROVIDER` 设为 `http`，改用任意 OpenAI 兼容的 `/audio/transcriptions`（需要 `verbose_json` 和分段时间戳）。
  - 聊天模型：OpenAI 兼容的 `/chat/completions`，支持 `response_format: json_object`。粗筛和翻译共用。
- [ ] 知道两个模型的价格，填进环境变量；不知道就填 0，报告里会记 0，但预算保护会失效。

## 1. 配置环境变量

PowerShell：

```powershell
$env:CLIPKIT_ASR_PROVIDER="bailian"
$env:CLIPKIT_ASR_BASE_URL="https://dashscope.aliyuncs.com"
$env:CLIPKIT_ASR_API_KEY="sk-..."
$env:CLIPKIT_ASR_MODEL="qwen-audio-3.1-asr-flash"
$env:CLIPKIT_ASR_PRICE_PER_HOUR_USD="0.10"

$env:CLIPKIT_LLM_BASE_URL="https://你的服务/v1"
$env:CLIPKIT_LLM_API_KEY="sk-..."
$env:CLIPKIT_LLM_MODEL="glm-5.3-flash"
$env:CLIPKIT_LLM_PRICE_INPUT_PER_1M_USD="0.10"
$env:CLIPKIT_LLM_PRICE_OUTPUT_PER_1M_USD="0.30"

# 可选：Claude Code 的命令和模型
$env:CLIPKIT_CLAUDE_COMMAND="claude"
$env:CLIPKIT_AGENT_MODEL="workbuddy/deepseek-v4.1-flash"

# 按 ADR-0004，避免 Claude Code 的辅助调用走 GPT
$env:ANTHROPIC_SMALL_FAST_MODEL="workbuddy/deepseek-v4.1-flash"
$env:ANTHROPIC_DEFAULT_HAIKU_MODEL="workbuddy/deepseek-v4.1-flash"
```

bash / zsh 用 `export 名字=值`。

- [ ] `uv run clipkit doctor` 的四项核心检查全部通过，`asr_config`、`llm_config`、`agent_cli` 也显示已配置。
- [ ] 直接在终端跑一次 `claude -p "用一句话回答：你好" --model workbuddy/deepseek-v4.1-flash`，确认 Claude Code 的模型和代理环境是通的。

## 2. 全自动跑

```powershell
uv run clipkit agent "G:\videos\真实录播.mp4" --jobs-dir data/jobs
```

Agent 会：

1. 备料（转写、粗筛）。
2. 读候选与转写，抽帧看画面。
3. 用 `clipkit select` 记录唯一选择。
4. 由外层自动跑翻译、字幕、渲染、自检；自检不合格时，再给 Agent 一次重选机会。

- [ ] 命令退出码为 0。
- [ ] 控制台最后给出成片路径和报告路径。

## 3. 验收成片

找到任务目录：`data/jobs/<任务名>-<指纹>/`。

- [ ] `artifacts/selection.json` 存在，`start`/`end` 是 Agent 自己定的，不是人工填的。
- [ ] `selection.json` 里有非空 `title`、`reason`、`evidence`；证据能对应到真实转写或真实画面。
- [ ] `artifacts/report.md` 存在，包含选片理由、证据、双语字幕表、自检明细。
- [ ] 成片 MP4 能播放；画面底部有中文，中文上方有日语；两条字幕都清晰可读。
- [ ] 成片时长等于 `selection.end - selection.start`，有声音，不是黑屏。
- [ ] `artifacts/check.json` 的 `ok` 为 `true`，且 `cues`/`subtitle_limits` 没有失败项。
- [ ] `state.json` 里 `prepare` 相关步骤、`select`、`translate`、`subtitles`、`render`、`check` 都是 `done`。
- [ ] `state.json` 的 `budget.spent_usd` 没有超过 $3。
- [ ] 中间产物齐全：转写、候选、翻译、术语表、三种字幕文件、渲染记录。

## 4. 人工复核

- [ ] 把成片给一个没看过原直播的人看，能独立看懂这一小段在讲什么。
- [ ] 对照原视频，确认选段没有关键前因被切掉、没有明显跳帧。
- [ ] 抽查 5 句翻译，没有把专有名词译乱；术语表里的译名在字幕里保持一致。
- [ ] 记录问题：误选、漏选、翻译错误、字幕排版、画面遮挡、花费异常。

## 5. 盲测流程（推荐）

1. 准备 3 场不同直播：30–60 分钟各一场，另加一场 3 小时完整回放。
2. 每次只把视频路径给 `clipkit agent`，不透露剧情、不指定时间。
3. 每场记录：是否选出片段、成片是否合格、总花费、耗时。
4. 三场都能出合格成片后，再进入长视频（3 小时）验收；长视频重点看 ASR 切片、上下文窗口和 $3 预算。

## 6. 失败时看哪里

- `state.json`：哪一步 `failed`，`error` 是什么。
- `artifacts/asr/`：按切片缓存的原始 ASR 结果，重跑会跳过成功切片。
- `artifacts/coarse/`：粗筛每批原始返回，重跑会复用。
- `artifacts/translate/`：术语表和翻译原始返回。
- `artifacts/agent.json`：Claude Code 的完整运行记录、退出码、stdout/stderr 末尾、预算上限。
- `logs/agent.*.log`：Agent 的完整提示词和标准输出/错误，长任务失败时先看这里。
- 模型返回格式错误：删掉对应缓存再重跑，例如 `artifacts/coarse/batch_*.json`、`artifacts/asr/chunk_*.json`、`artifacts/translate/*/response.json`；成功的缓存会保留，不会重复付费。
- `artifacts/check.json`：每一项自检的通过情况和指标。

## 已知边界

- 没有自动发布、没有流发现、没有多主播批量，这些不在 MVP。
- 画面理解依赖 Claude Code 能 Read 本地 JPEG；当前用 workbuddy 模型实测可用。
- 字幕烧录字体默认 `Microsoft YaHei`；没有该字体的系统用 `--font` 指定本机中文字体。
- 翻译长度按每行 16 字、每屏 2 行、每秒 9 字切分；如果原句信息密度太高，会报语速超标而不是偷偷截断。
