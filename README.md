# Clip Agent

把一场日语 VTuber 直播录播，自动变成一个带日语/简体中文双语字幕的成片片段，并留下选片理由、证据和全部中间产物。

## 本机剪辑台

需要 `uv`、带 `libx264` 和 `libass` 的 FFmpeg、`ffprobe`，以及能显示中日文字的系统字体。

**公开录播模式**：按 [配置说明](docs/acceptance.md#1-配置环境变量) 给本机后端设置 ASR、聊天模型和实际单价，使用支持 `--restricted` 的 Claude Code，确保它能从终端环境使用配置的模型或代理。剪辑台沿用任务预算和 `CLIPKIT_ALLOW_OVER_80` 授权，不自动放宽预算。

```sh
uv run clipkit workbench
```

1. 打开终端给出的 `http://127.0.0.1:8765/`。可用 `--port` 换端口。
2. 粘贴有权处理的 B 站公开 `/video/BV…` 链接（或指向同类录播的 `b23.tv` 短链接）。「一键剪」和「从原片开剪」都只下载一 P：单 P 或链接有有效 `?p=N` 时直接开始；多 P 未指定时，在同一处选定一 P，再点所需按钮。
3. **一键剪**：指定成片数可填 1–10，默认 3。同页查看处理阶段；每条成片通过自检后可立即播放或「保存 MP4」。若未交齐，剪辑台显示「未完成」、实际交付条数和原因，已交付成片仍可用。点「从 AI 区间开剪」会从该成片所属的原录播定位选片区间，不会再剪已烧录字幕的 MP4。
4. **手动剪辑**：点「从原片开剪」，无需先跑一键剪；也可从上一步的 AI 区间开始。拖动选中段两端或输入起止秒数。点击轨道定位，点「在播放点切开」，再选择要删的段，点「删除选中段」。「播放保留区间」在原片上跳过删掉的部分；「生成双语 MP4」用同一组区间，接合音画和中日字幕，另存为新成片。至少保留一段才能导出。

只请求 B 站公开提供的匿名音视频，不使用登录 Cookie；当前支持不高于公开 480p 的 AVC/AAC 录播。直播、要求登录、禁下载、试看和其他不支持的来源会停止处理。无效链接或分 P、下载失败及不够 10 秒的录播不会进入付费备料。选定录播的音频、转写及画面会用于已配置的模型 API。

**离线测试模式**：

```sh
uv run clipkit workbench --fixture
```

点「填入测试链接」后可一键剪或手动剪辑。测试录播最多交付 5 条 AI 成片。此模式不访问 B 站或模型 API：使用合成音画、固定双语台词和模拟 Agent，实际执行备料、FFmpeg 渲染及校验，不代表真实录播验收。

任务由本机进程持有：关掉标签页不会中断，重开可看到相同一键剪任务的阶段和已交付成片。一次只能处理一个一键剪任务，忙时不排队。通过同页「最近任务」可预览、保存旧 AI 成片或从其原片区间开剪；查看历史不影响当前任务。

一键剪处理中可在同页点「停止」。该一键剪不再启动新的处理或选片 Agent，不影响独立的手动剪辑。已提交的请求和已启动的 Agent 仍可能计费：停止不会取消 Agent 的内部请求或撤销账单，已返回的用量会更新到「已计花费」。预算保护沿用任务上限、80% 授权门槛和选片 Agent 的单独上限。未交齐时显示「未完成 · 已出/指定」及原因，已交付的 MP4 仍可播放和保存。

`--runs-dir` 可指定本机存储位置（默认 `data/workbench`）。任务使用独立目录，不覆盖或清理旧文件。已登记的一键剪任务及其媒体在重启后仍可用；「最近任务」显示最近 20 次，没有历史记录的旧目录不自动导入。退出时仍在处理的任务显示为已中断，不会自动继续。

如果模型服务暂时不可用或超时，且原录播、备料和交付记录仍有效，可在成片区点「补齐」（也可从「最近任务」打开）。补齐沿用原分 P、指定成片数、已交付的成片及原预算授权，只继续缺的条数。之前已计花费不清零，复用备料不重复计费。手动停止、预算拦截、原片没有更多不同的时刻或记录不完整时不能补齐。

打开原片预览不会触发模型。生成手动成片时复用可用的转写和字幕，只对保留区间补做转写、翻译尚未翻译的台词；付费请求沿用任务预算。所有保留区间都没有可用台词时不会交付无字幕的文件。手动成片和此前成片互不覆盖，且不计入一键剪交付条数。

`<任务目录>/run.json` 用独立 ID 和相对路径关联原片、共享备料、各条选片记录与通过自检的 MP4。每次手动导出保存独立的 `edits/<成片 ID>/clip.mp4` 及 `edit.json` 原片区间记录。网页只拿到安全标识和受任务管理的同源媒体 URL，不拿本机文件路径。

剪辑台的选片适配器接收共享的 `job_dir`。每次调用前，`artifacts/workbench-selection-request.json` 会列出指定数、已交付时刻和重选原因，供 Agent 避开旧时刻并在必要时细看次优候选。Agent 用 `clipkit select --candidate … --core …` 留下选片记录，生产与交付由剪辑台负责。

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

测试只使用模型替身和 FFmpeg 合成媒体，不产生付费调用。`uv run pytest -q tests/test_workbench.py tests/test_workbench_batch.py tests/test_workbench_bilibili.py tests/test_workbench_stop.py tests/test_workbench_trim.py tests/test_agent.py` 会检查剪辑台 HTTP 入口、批量交付、公开来源和选片子进程（均用离线替身）、停止与预算保护、手动区间的音画与字幕对齐，以及原单条全自动 CLI；全量测试还覆盖各个 CLI 步骤、断点复用、失败恢复、字幕排版、烧录和自检。

架构决定见 [docs/adr](docs/adr/)，领域词汇见 [GLOSSARY.md](GLOSSARY.md)。
