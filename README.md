# Clip Agent

把一场日语 VTuber 直播录播，自动变成一个带日语/简体中文双语字幕的成片片段，并留下选片理由、证据和全部中间产物。

当前状态：**壳子已搭好，等待真实素材和模型 API 配置**。所有流程都用本地假服务器和 ffmpeg 合成视频测过，没有调用付费 API。

## 它怎么工作

```
视频
 └─ prepare（确定性）
     ├─ 建任务、ffprobe 读视频信息
     ├─ 抽 16k 单声道音频，按静音处切片
     ├─ 调用 ASR：整场日语转写（带时间戳，按切片缓存）
     └─ 调用便宜聊天模型：整场字幕粗筛，得到候选窗口
          ↓
     Agent 选片（Claude Code + .claude/skills/clipkit/SKILL.md）
     ├─ 读候选和转写前后文
     ├─ 抽帧、用 Read 看画面
     └─ 用 `clipkit select` 记录起止时间、标题、理由、证据
          ↓
     produce（确定性）
     ├─ 术语表 + 日语→简体中文翻译
     ├─ 生成 ja.srt / zh.srt / 双语 ASS
     ├─ ffmpeg 剪出片段并烧录双语字幕
     └─ 自检：时长、音视频流、音量、黑屏、字幕排版
          ↓
     成片 MP4 + report.md / report.json
```

设计要点：**选片是 Agent 的判断，生产是确定性命令**。Agent 不能绕过 `select` 的校验，也不能伪造自检结果。

## 快速开始

```powershell
uv sync
uv run clipkit doctor
```

配置模型接口（只支持付费 API，不做本地模型部署）：

```powershell
$env:CLIPKIT_ASR_PROVIDER="bailian"
$env:CLIPKIT_ASR_BASE_URL="https://dashscope.aliyuncs.com"
$env:CLIPKIT_ASR_API_KEY="sk-..."
$env:CLIPKIT_ASR_MODEL="qwen-audio-3.0-asr-flash"
$env:CLIPKIT_LLM_BASE_URL="https://你的聊天模型服务/v1"
$env:CLIPKIT_LLM_API_KEY="sk-..."
$env:CLIPKIT_LLM_MODEL="glm-5.3-flash"
```

一条命令跑完整流程：

```powershell
uv run clipkit agent "G:\videos\vod.mp4" --jobs-dir data/jobs
```

详细验收步骤见 [docs/acceptance.md](docs/acceptance.md)。

## 命令

| 命令 | 作用 |
| --- | --- |
| `prepare` | 建任务、抽音频、转写、粗筛，给选片 Agent 备料 |
| `select` | 记录选中的起止时间、标题、理由、证据；`--none` 记录整场不剪 |
| `produce` | 翻译、字幕、渲染、自检，写出报告 |
| `agent` | `prepare` → Claude Code 选片 → `produce` 全自动；自检失败自动重选一次 |
| `run` / `state` | 只建任务 / 查看任务进度 |
| `audio` / `transcribe` / `coarse` | 单独跑某一步（调试用） |
| `index` | 按关键词或时间段查整场转写 |
| `frames` | 按时间段抽 JPEG 给 Agent 看画面 |
| `translate` / `subtitles` / `render` / `check` | 单独跑生产链路的某一步 |
| `doctor` | 检查 FFmpeg、依赖和模型配置 |
| `budget` | 查看花费、调整上限、确认超过 80% 后继续 |

所有命令都支持 `--json`（`doctor` 也支持）。任务产物在 `data/jobs/<任务名>-<指纹>/`：

```
job.json          输入视频信息
state.json        每一步的状态、产物、花费、错误
artifacts/
  transcript.json 整场转写
  candidates.json 粗筛候选
  selection.json  选片决定
  translate/...   翻译与术语表
  subtitles/...   ja.srt、zh.srt、bilingual.ass
  clips/...       clip.mp4
  check.json      自检报告
  report.md       给人看的完整报告
  report.json     给程序看的完整报告
  agent.json      全自动运行记录
```

## 开发

```powershell
uv run pytest -q
```

测试只使用本地假 ASR/聊天模型服务器和 ffmpeg 合成的短视频，不产生付费调用。测试覆盖 CLI 全部命令、断点复用、失败恢复、字幕排版、烧录和自检。

架构决定见 [docs/adr](docs/adr/)，领域词汇见 [GLOSSARY.md](GLOSSARY.md)。
