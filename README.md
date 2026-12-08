# Clip Agent

把一场日语 VTuber 直播录播，自动变成一个带日语/简体中文双语字幕的成片片段，并留下选片理由、证据和全部中间产物。

## 本机剪辑台

### 启动公开录播模式

1. 安装 `uv`、FFmpeg（含 `libx264`、`libass` 及 `ffprobe`）、能显示中日文字的系统字体，以及支持 `--restricted` 的 Claude Code。
2. 从仓库目录运行 `uv sync`。按[环境变量配置](docs/acceptance.md#1-配置环境变量)在启动终端设置 ASR、聊天模型、选片 Agent 和各自的实际单价。`uv run clipkit doctor` 可检查本机依赖和模型配置是否就绪；它不会验证服务实际可用。网页不需要填写密钥。
3. 在同一终端运行下列命令，打开终端打印的地址（默认 `http://127.0.0.1:8765/`，不要把 `127.0.0.1` 换成 `localhost`）。剪辑台只监听本机。端口占用时用 `--port` 换一个。

```sh
uv run clipkit workbench
```

### 在同一个页面剪辑

1. **选原片**：粘贴有权处理的 B 站公开 `/video/BV…` 链接或指向这种录播的 `b23.tv` 短链接。单 P 或链接已指定有效 `?p=N` 时直接开始；多 P 未指定时，先点「一键剪」或「从原片开剪」，在出现的下拉框选一 P，再点所需按钮。只下载选中的一 P。
2. **一键剪**：指定 1–10 条，默认 3 条。每条通过自检后立即出现在「成片」，无需等整批完成，就可以点标题预览或「保存 MP4」。一次只能处理一场，不会排队。关掉标签页不会中断任务；保持终端进程运行，重开同一个地址即可接着看。「最近任务」可回看、保存旧 AI 成片，不改变当前任务。
3. **手动剪辑**：点「从原片开剪」直接打开原录播，不用先跑一键剪；或点成片旁的「从 AI 区间开剪」，从选片记录定位到原录播。拖动两端或输入起止秒数，点轨道定位，再点「在播放点切开」。选中不要的区间后点「删除选中段」；「播放保留区间」会跳过它。保留至少一段，点「生成双语 MP4」，完成后在「手动成片」预览或保存新文件。导出复用可用字幕，只为保留区间补缺，不运行选片、不改原片或旧成片，也不增加一键剪的交付数。
4. **停止或补齐**：点「停止」会终止本次一键剪的选片子进程，阻止它继续发请求，不影响手动剪辑。触发预算保护后也不启动新的付费工作。「已计花费」只包含收到的用量；已发出的请求仍可能计费，即使停止后未收到用量。未交齐时显示「未完成 · 已出/指定」及原因，已交付成片仍可使用。仅在临时失败且原片、备料、交付记录和预算仍可用时显示「补齐」；它保留原分 P、指定数、已有成片和累计花费，只补缺额。手动停止、预算拦截、内容不足不自动续跑，也不提供补齐。

公开录播模式不使用登录 Cookie；当前支持不高于公开 480p 的 AVC/AAC 录播。不支持直播、登录限制、禁下载和试看。无效链接或分 P、下载失败及不足 10 秒的录播不会进入付费备料。选定录播的音频、转写和画面可能发给配置的模型 API；打开原片预览不调用模型，手动导出和一键剪均受任务预算保护。默认每任务 $3，80% 时停，除非已通过 `CLIPKIT_ALLOW_OVER_80=1` 授权继续；Agent 的单价未单独配置时沿用聊天模型单价。

产物默认保存在 `data/workbench`，也可用 `--runs-dir` 指定。旧文件不会自动清理或覆盖。在同一个存储目录重启后，仍可从「最近任务」查看最近 20 次已登记的一键剪及其交付；退出时没跑完的任务不会自动继续。记得用「保存 MP4」保存需要带走的手动成片。

### 不联网预览

```sh
uv run clipkit workbench --fixture --port 8766 --runs-dir data/workbench-preview
```

打开 `http://127.0.0.1:8766/`，点「填入测试链接」，即可试用同一个剪辑台，最多交付 5 条 AI 成片。这里不需要模型配置：使用合成媒体和固定转写、翻译、选片，运行真实 FFmpeg。本模式不能验证真实 B 站或付费模型。要复现包含来源解析、费用和故障恢复的离线浏览器验收，见[剪辑台验收步骤](docs/workbench-acceptance.md)。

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
$env:CLIPKIT_ASR_MODEL="qwen-audio-3.1-asr-flash"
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
| `workbench` | 在本机浏览器批量剪辑 B 站公开录播；`--fixture` 为离线测试模式 |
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

全量测试使用模型替身和 FFmpeg 合成媒体，不产生付费调用，覆盖剪辑台 HTTP 入口、B 站来源适配、批量交付、历史、停止与预算、补齐、手动剪辑，以及原单条全自动 CLI。真实浏览器操作和可复现的故障场景见[剪辑台整体验收](docs/workbench-acceptance.md)。

架构决定见 [docs/adr](docs/adr/)，领域词汇见 [GLOSSARY.md](GLOSSARY.md)。
