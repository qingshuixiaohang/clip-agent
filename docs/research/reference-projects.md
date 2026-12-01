# Clip Agent 参考项目调研

> 调研方法：2026-12-01 通过 GitHub REST API（`gh api`）与各仓库 README/源码文件实时核验。Star 数、最后 push 时间均为当日快照；`pushed_at` 为 UTC 时间。README 描述与源码不一致时以源码为准，并在文中注明。

## 总览

| 仓库 | 存在 | Stars | 最后 push（UTC） | License | 主要语言 | 一句话判断 |
|---|---:|---:|---|---|---|---|
| [modelscope/FunClip](https://github.com/modelscope/FunClip) | 是 | 6,656 | 2026-11-01 | MIT | Python | 中文 ASR + 时间戳 + SRT/烧字幕 + LLM 切片；ASR 与字幕环节值得研究，但不是自动化 Agent |
| [zhouxiaoka/autoclip](https://github.com/zhouxiaoka/autoclip) | 是 | 19,710 | 2026-12-01 | MIT | Python（另含 TypeScript/Rust/JS） | 最接近完整成品；MCP、CLI、游戏高光、视觉/OCR 都覆盖，功能面远超 MVP |
| `billietomato/ytclip` | **否（404）** | — | — | — | — | 仓库不存在；账号 `billietomato` 有 0 个公开仓库，疑似记错或已删除 |
| [Notsosmartt-cmd/OpenClawStreamClipper](https://github.com/Notsosmartt-cmd/OpenClawStreamClipper) | 是 | 0 | 2026-10-08 | MIT | Python | 8 阶段流水线 + 逐 VOD 断点续跑，架构参考价值高；个人项目、工程质量未验证 |
| [Batuktech/Cutroom](https://github.com/Batuktech/Cutroom) | 是 | 5 | 2026-11-21 | MIT | TypeScript | 多阶段候选筛选/评分/边界复核的设计最细；技术栈与 Python Agent 不匹配 |
| [Surya-OG/PeakCut](https://github.com/Surya-OG/peakcut) | 是（fork） | 1（fork）/ 2,105（上游） | 2026-11-17（fork）/ 2026-11-30（上游） | MIT | Python（上游） | 请求的是 fork，且落后上游；英文 ASR，无翻译，参考价值有限 |
| [gnilobaiter/clipgen](https://github.com/gnilobaiter/clipgen) | 是 | 0 | 2026-11-21 | **无 License** | Python | 音频事件 + 重叠窗口重排 + 边界复核值得看；无 License，代码不能复用 |

---

## 1. modelscope/FunClip

- URL：https://github.com/modelscope/FunClip
- 存在：是
- Stars：6,656
- 最后 push：2026-11-01
- License：MIT
- 主要语言：Python
- 状态：未归档，持续发布（v2.2.1，2026-09-01）

**它实际做什么**

FunClip 是阿里通义语音实验室开源的本地 Gradio 视频切片工具，底层用 FunASR 的 Paraformer 系列做带时间戳的语音识别，并集成 CAM++ 说话人识别、SeACo-Paraformer 热词增强。用户可以在识别结果里选文本或选说话人，点按钮剪出对应片段；它也支持让 LLM 读转写文本、按提示词返回时间戳区间来“AI 切片”。v2.2.0 增加了 MOSS-Transcribe-Diarize 长音频转写路径，v2.2.1 用 Pillow 内置字幕渲染，输出整片 SRT 与目标片段 SRT。另有一条 TwelveLabs Pegasus 路径，直接“看”视频并返回最多 4 个高光片段，这是它唯一的视频级多模态能力。

**关注点覆盖**

- 长视频转写与索引：**覆盖**。FunASR 自带时间戳；MOSS 路径面向长音频与说话人分离。但它输出的是转写与 SRT，没有可检索的持久化索引。
- Agent 工具设计：**未覆盖**。没有 Agent、工具调用或 MCP。
- 自动高光/候选发现：**部分**。LLM 能按提示词从转写中选片段，TwelveLabs Pegasus 能直接看视频选高光；但整体流程仍以人在 Gradio 里挑选/确认为主，没有自动排名。
- 多阶段候选筛选/排序：**未覆盖**。一次 LLM 调用返回片段，没有候选池、去重、复核或评分层级。
- 多模态（音频+文本+视觉）：**部分**。TwelveLabs Pegasus 路径是真正的视频理解，但默认路径只有语音转文本；音频情感/事件仅 SenseVoice 模型附带，未进入选片逻辑。
- 日语→中文翻译与字幕：**部分**。SRT 生成与字幕烧录有；**没有任何翻译功能**（`trans_utils.py` 只是文本归一化）。日语可通过 Fun-ASR-Nano 或 SenseVoice 识别（README 称 Fun-ASR-Nano 支持日语），但默认 Paraformer 主线是中文/英文，日语不是一等公民。
- CLI/MCP 集成：**未覆盖**。只有 `python funclip/launch.py` 的 Gradio 启动参数，不是可编排的切片 CLI，更没有 MCP。
- 任务状态保存/恢复：**未覆盖**。没有作业状态或断点续跑；模型权重另下，重跑从头开始。

**README 含糊之处**：LLM 切片的提示词策略、候选好坏标准没有文档化；TwelveLabs 路径在 README 正文中几乎未提，只能从 `funclip/llm/twelvelabs_api.py` 的 `PEGASUS_SYSTEM_PROMPT` 看出它要求模型“观看视频并选最多 4 段”。

**对 Clip Agent 的价值**：适合作为“日语 ASR + 时间戳 + SRT/字幕烧录”的工程参考，以及 TwelveLabs 式“视频级高光判断”的提示词参考。不适合作为自动化底座：它没有翻译、没有 MCP、没有任务状态，且默认面向中文内容。

来源：
- https://github.com/modelscope/FunClip
- https://github.com/modelscope/FunClip/blob/main/README.md
- https://github.com/modelscope/FunClip/blob/main/funclip/llm/twelvelabs_api.py
- https://github.com/modelscope/FunClip/blob/main/funclip/utils/trans_utils.py

---

## 2. zhouxiaoka/autoclip

- URL：https://github.com/zhouxiaoka/autoclip
- 存在：是
- Stars：19,710
- 最后 push：2026-12-01
- License：MIT
- 主要语言：Python（GitHub 语言统计：Python 约 9.1 MB、JavaScript 1.9 MB、TypeScript 1.8 MB、Rust 0.12 MB）
- 状态：未归档，当日仍有 push；发版活跃（v1.6）

**它实际做什么**

AutoClip 是“开源自托管版 OpusClip”：Tauri 桌面壳 + FastAPI 后端 + React 前端，本地完成剪辑与渲染，支持本地视频、链接以及 OBS/Twitch/YouTube/Kick/Discord 直播回放。它会找高光、做智能重构框、烧字幕、生成封面和标题，并导出到抖音、小红书、TikTok、Shorts、Reels、Bilibili 等平台；模型可走本地 Ollama/LM Studio + Whisper/SenseVoice，也可走云 API，游戏等低对白场景可开视觉模型与 OCR。它明确提供 MCP Server（`uvx autoclip-mcp`）、CLI（`autoclip produce ... --json`、`autoclip outputs PROJECT_ID`）以及 Claude Code/Codex/Cursor 的插件与 skills。

**关注点覆盖**

- 长视频转写与索引：**覆盖**。Whisper/SenseVoice/FunASR 多条本地 ASR 路径，支持长视频与直播回放。
- Agent 工具设计：**覆盖**。仓库内有 `backend/mcp_server.py`、`backend/cli.py`，README 给出 MCP 注册、CLI 子命令和 Agent skills/插件清单，是七者中唯一的 MCP + CLI + Agent 工具面完整样本。
- 自动高光/候选发现：**覆盖**。README 称自动找最佳时刻；游戏场景用视觉/OCR，且为 8 秒以上独立片段预留了更紧的视觉预算。
- 多阶段候选筛选/排序：**部分**。README 只给结果性描述，没有公开候选生成、合并、评分的阶段设计；要确认需读后端源码，文档在此处是含糊的。
- 多模态（音频+文本+视觉）：**覆盖**。转写文本送 LLM，采样帧送视觉模型，游戏场景含 OCR；README 明确“低对白玩法建议启用视觉模型”。
- 日语→中文翻译与字幕：**部分**。字幕烧录、20 种界面语言都有，但**没有 JA→ZH 字幕翻译的说明**；20 语言指 UI，不是翻译。
- CLI/MCP 集成：**覆盖**。MCP Server、`autoclip` CLI、项目级 `outputs` 查询、JSON 输出。
- 任务状态保存/恢复：**部分**。有项目 ID 与产物目录，CLI 可按项目导出；但没有文档化的阶段级断点续跑。

**README 含糊之处**：高光算法（候选人如何产生、如何排序、视觉与文本如何融合）几乎全是营销式描述，没有架构文档展开；功能清单极长（36 套模板、AI Style Cloner、自动发布），MVP 阶段容易被带偏。

**对 Clip Agent 的价值**：最值得研究的是它的“工具面”设计——把 produce/outputs 做成项目制、可 JSON 输出、可被 MCP 调用，而不是一个黑盒按钮。游戏直播的视觉/OCR 预算与本地/云模型路由也可借鉴。不建议照搬其产品体量。

来源：
- https://github.com/zhouxiaoka/autoclip
- https://github.com/zhouxiaoka/autoclip/blob/main/README.md
- https://github.com/zhouxiaoka/autoclip/blob/main/backend/mcp_server.py
- https://github.com/zhouxiaoka/autoclip/blob/main/backend/cli.py

---

## 3. billietomato/ytclip

- URL：https://github.com/billietomato/ytclip
- 存在：**否**
- Stars：—
- 最后 push：—
- License：—
- 主要语言：—

**核验结果**

`gh api repos/billietomato/ytclip` 返回 404。账号 `billietomato` 本身存在（创建于 2026-03-23），但 `public_repos = 0`，即该账号当前没有任何公开仓库。GitHub API 通常会自动跟随仓库改名，因此 404 基本可排除“改名后旧链接”的情况；更可能是仓库从未公开、已删除或名称记错。

在 GitHub 搜索 `ytclip`，最接近的同名项目是：
- [zackees/ytclip](https://github.com/zackees/ytclip)：32 stars，Python，2026-10-24 仍有 push；功能是用 yt-dlp 下载 YouTube/Rumble/BitChute 视频、再用 ffmpeg 截取片段，**没有 AI 高光、转写或翻译**。
- [rwxrob/ytclip](https://github.com/rwxrob/ytclip)：8 stars，Go，2026-03-11 push；同样只是下载/截取工具。

**结论**：该仓库不应出现在候选清单中。即便找到同名项目，它们也只是“下载 + 按时间裁切”的 ffmpeg 包装器，与 Clip Agent 的自动选段、转写、翻译目标不匹配。

来源：
- https://github.com/billietomato/ytclip（404）
- https://github.com/billietomato
- https://github.com/search?q=ytclip&type=repositories

---

## 4. Notsosmartt-cmd/OpenClawStreamClipper

- URL：https://github.com/Notsosmartt-cmd/OpenClawStreamClipper
- 存在：是
- Stars：0
- 最后 push：2026-10-08（最新提交作者时间为 2026-09-24，说明更像一次性导入的仓库）
- License：MIT
- 主要语言：Python
- 状态：未归档；无 fork、无 issue；仓库约 62 MB，提交数至少 100（API 单页返回 100 条）

**它实际做什么**

这是一个自托管的 Windows 直播 VOD 高光剪辑流水线：Discord 里通过 OpenClaw Agent（本地 LM Studio，qwen3.5-9b）把自然语言转成 `clip.cmd` 调用，Python 编排器跑 8 个阶段——发现 VOD、WhisperX 转写（词级时间戳 + 说话人分离，可回退 faster-whisper）、直播段落分类、三遍式高光检测（关键词 + LLM 分块分析 + 合并重排 + 文本质量复核）、抽帧、视觉评委两两锦标赛重排、标题/hook 丰富化、字幕/特效渲染与日志。它支持按 VOD 缓存转写与逐阶段断点续跑，输出竖屏 9:16 烧字幕成片；代码量很大，并附带了 Obsidian 知识库当文档。

**关注点覆盖**

- 长视频转写与索引：**覆盖**。WhisperX 词级时间戳、说话人分离、逐 VOD 缓存。
- Agent 工具设计：**覆盖**。OpenClaw Agent + `AGENTS.md` + `skills/stream-clipper/SKILL.md`，通过 `exec` 工具调用 `clip.cmd`，并配 `exec-approvals` 白名单；不是 MCP，但工具边界与权限设计值得看。
- 自动高光/候选发现：**覆盖**。关键词扫描 + LLM 分块 + 合并/重排/时间桶选择。
- 多阶段候选筛选/排序：**覆盖**。S4.5 文本质量评委先杀弱候选，S5.5 视觉评委再做两两锦标赛重排，是七者中阶段最完整的。
- 多模态（音频+文本+视觉）：**覆盖**。转写文本 + 音频事件（响度、笑声、尖叫等）+ 抽帧视觉判断 + 游戏画面 OCR（THE FINALS 子应用）。
- 日语→中文翻译与字幕：**未覆盖**。README 面向英文直播（Discord、THE FINALS、英文 stream），字幕只做英文烧录，没有翻译。
- CLI/MCP 集成：**部分**。有 `clip.cmd`/`run_pipeline.py` 命令行和 JSON 清单，但无 MCP。
- 任务状态保存/恢复：**覆盖**。README 明确“Per-VOD checkpoints，崩溃或停止后从该 VOD 最后完成的阶段继续”，并有转写缓存与 `.pipeline_state`。

**README 含糊/风险之处**：README 自称只是快照，权威文档在仓库内的 Obsidian vault；0 star、无 issue、单次 push，工程质量与可维护性无法从社区信号判断。项目深度绑定 Windows + LM Studio + 本地路径，直接复用成本高。

**对 Clip Agent 的价值**：架构上最接近“自动发现 → 多层过滤 → 视觉复核 → 渲染”的完整闭环，尤其适合研究阶段划分、评委式重排、逐 VOD checkpoint。建议只读架构与提示词，不作为依赖或代码来源。

来源：
- https://github.com/Notsosmartt-cmd/OpenClawStreamClipper
- https://github.com/Notsosmartt-cmd/OpenClawStreamClipper/blob/main/README.md
- https://github.com/Notsosmartt-cmd/OpenClawStreamClipper/blob/main/workspace/skills/stream-clipper/SKILL.md

---

## 5. Batuktech/Cutroom

- URL：https://github.com/Batuktech/Cutroom
- 存在：是
- Stars：5
- 最后 push：2026-11-21
- License：MIT
- 主要语言：TypeScript
- 状态：未归档；89 次提交、CI、3 个 fork、9 个 open issue；README 明确标注 pre-1.0

**它实际做什么**

Cutroom 是本地优先的视频剪辑 Web 工作台：React 19 + TypeScript + Vite 前端、Express 后端、Python worker、FFmpeg，浏览器打开 `127.0.0.1:4318`。它用本地 Whisper（Tiny/Base/Small/Large v3）或导入 SRT/VTT 得到词级时间轴，再用本地 Qwen3-8B 或 16 家云模型（含 Anthropic、OpenAI、DeepSeek 等）提出候选片段；支持 Discovery/Reviewed/Strict 三种审查强度、确定性过滤、去重、评分 rubric 和逐片段边界复核，最后烧字幕并导出 MP4/SRT。另有 Stream Autopilot：把完成的 YouTube 回放切成 1 小时项目，逐段转写、选段、渲染 9:16。

**关注点覆盖**

- 长视频转写与索引：**部分**。Whisper 可做长录音，但单项目硬限制 2 GB / 3 小时，更长需切分。
- Agent 工具设计：**未覆盖**。没有 Agent/MCP；但可以把它的选段 worker 当成一种“工具化”后端。
- 自动高光/候选发现：**覆盖**。AI review 会按 9 类兴趣（对话、幽默、建议、故事、反转、分歧、情绪、反应、金句）从转写中提候选。
- 多阶段候选筛选/排序：**覆盖且文档最细**。Discovery 单遍、Reviewed 增加上下文/结尾/具体时刻/连贯性四问、Strict 只保留全过者；另有最短词数、时长、内部停顿、重叠/近重复过滤，以及 1–3 分编辑强度粗排和共享 rubric 评分。
- 多模态（音频+文本+视觉）：**未覆盖**。README 明确“Qwen reads text, not expressions, music, video frames”；人脸辅助只是从采样帧给固定裁切，不做移动跟踪，也没有说话人分离。
- 日语→中文翻译与字幕：**部分**。字幕样式、SRT 导出、烧录都有；**无翻译功能**，也没有日语专项。
- CLI/MCP 集成：**未覆盖**。本地 Web UI + HTTP API，无 MCP/CLI。
- 任务状态保存/恢复：**部分**。本地项目存储、任务历史、可取消任务、转写历史、元数据备份；没有阶段级断点续跑。

**README 含糊之处**：README 对“AI 怎么选”讲得较克制，真正细节在 `docs/ai-suggestions.md`，且明确承认“建议可能漏掉好片段、可能少于请求数量”。它对自身限制的披露比多数项目诚实。

**对 Clip Agent 的价值**：候选筛选层的最佳教科书——宽进（Discovery）→ 复核（Reviewed）→ 严出（Strict），加上确定性硬过滤、去重、rubric 和边界复核。这些可以脱离其 Node/React 技术栈，用 Python 重写。其 2 GB/3 小时限制与纯文本选段不适合直接照搬。

来源：
- https://github.com/Batuktech/Cutroom
- https://github.com/Batuktech/Cutroom/blob/main/README.md
- https://github.com/Batuktech/Cutroom/blob/main/docs/ai-suggestions.md
- https://github.com/Batuktech/Cutroom/blob/main/server/jobs.ts

---

## 6. Surya-OG/PeakCut

- URL：https://github.com/Surya-OG/peakcut（请求的 `Surya-OG/PeakCut` 大小写不敏感地指向它）
- 存在：**是，但只是 fork**
- Stars：1（fork）；上游 [haziqahmedqasmi/PeakCut](https://github.com/haziqahmedqasmi/PeakCut) 为 2,105
- 最后 push：2026-11-17（fork）；上游 2026-11-30
- License：MIT
- 主要语言：上游 Python；fork 的 GitHub 语言字段为 null
- 状态：上游未归档、630 fork、77 open issue；fork 无 fork、1 issue，最新提交停在 2026-11-14，明显落后上游

**它实际做什么**

PeakCut 是自托管的长视频/直播切片服务：FastAPI 后端 + 无构建步骤的原生 HTML/CSS/JS 前端，粘贴 YouTube/Twitch/Kick 链接或上传文件，用 `sherpa-onnx` + Parakeet 模型本地转写，再让用户自带的 LLM（Gemini/OpenAI/Grok/Groq/OpenRouter/Claude/Ollama/任意 OpenAI 兼容端点）返回 JSON 形式的片段选择；没有 API key 时退化为按响度选段。它把片段裁成 9:16、加逐词字幕和 hook，并可发布到 YouTube/Instagram/TikTok；直播时用滚动缓冲，结合响度、聊天活动和转写实时切片。数据用 SQLite（单机）或 PostgreSQL（服务器）。

**关注点覆盖**

- 长视频转写与索引：**部分**。有本地转写与分块（README 称 1 小时视频约 4 次 AI 请求），但 ASR 是 sherpa-onnx + Parakeet，面向英文，未见日语模型说明。
- Agent 工具设计：**未覆盖**。
- 自动高光/候选发现：**覆盖**。LLM 选段 + 无 key 时的响度兜底。
- 多阶段候选筛选/排序：**部分**。按块让模型返回 JSON，未见候选池、去重、重排或多评委机制。
- 多模态（音频+文本+视觉）：**未覆盖**。转写文本 + 响度/聊天信号，没有视觉理解。
- 日语→中文翻译与字幕：**未覆盖**。只有逐词英文字幕与烧录，无翻译、无日语支持说明。
- CLI/MCP 集成：**未覆盖**。Web 服务 + 环境变量配置。
- 任务状态保存/恢复：**部分**。有 SQLite/PostgreSQL、按用户的数据目录、任务队列与 AI 用量记录；没有文档化的阶段级续跑。

**重要核验结论**：任务中点名的 `Surya-OG/PeakCut` 不是原项目，而是一个 2026-11-15 创建的 fork，star 只有 1，且落后上游两周以上。要研究应直接看 `haziqahmedqasmi/PeakCut`。另外，README 对“AI 如何选段”只给了产品级描述，具体提示词与 JSON schema 需读 `studio/ai.py`。

**对 Clip Agent 的价值**：可借鉴“LLM 必须返回可校验 JSON + 无 key 时响度兜底”的降级设计，以及直播滚动缓冲的思路。对 JA→ZH 与日语场景几乎没有直接帮助；fork 本身不建议作为参考基线。

来源：
- https://github.com/Surya-OG/peakcut
- https://github.com/haziqahmedqasmi/PeakCut
- https://github.com/haziqahmedqasmi/PeakCut/blob/main/README.md

---

## 7. gnilobaiter/clipgen

- URL：https://github.com/gnilobaiter/clipgen
- 存在：是
- Stars：0
- 最后 push：2026-11-21
- License：**无**（仓库无 LICENSE 文件，GitHub API `license = null`）
- 主要语言：Python
- 状态：未归档；22 次提交；README 标注 “Work in progress”

**它实际做什么**

ClipGen 是 Windows 桌面应用（PySide6），把本地录像/直播 VOD 转成高光片段：WhisperX 做词级对齐与可选说话人分离（pyannote），音频分析补充响度、瞬态、YAMNet 笑声/尖叫/战斗等事件信号；转写按重叠窗口分块送 LLM，候选再跨全片去重、重打分，并可选做逐片段边界复核；最后用 FFmpeg 导出 MP4（可选 NVENC、去抖、9:16），写缩略图与 JSON 元数据。它支持 Gemini/Claude/OpenAI/xAI/DeepSeek 与 OpenAI 兼容端点，转写结果可落盘缓存以复用。README 明确说它是在 [jBahrVR/jBahrs-Clip-Generator](https://github.com/jBahrVR/jBahrs-Clip-Generator) 基础上重做转写与选段管线。

**关注点覆盖**

- 长视频转写与索引：**覆盖**。WhisperX + 重叠窗口，面向长录音；有转写缓存。
- Agent 工具设计：**未覆盖**。
- 自动高光/候选发现：**覆盖**。LLM 按策略 Profile 从转写窗口选候选。
- 多阶段候选筛选/排序：**覆盖**。窗口分析 → 跨片去重 → 重打分 → 可选边界复核，且可配置片段密度、最低分。
- 多模态（音频+文本+视觉）：**部分**。文本 + 音频事件（响度、笑声、尖叫、战斗），没有视觉帧理解。
- 日语→中文翻译与字幕：**未覆盖**。转写语言可选（Whisper 支持日语），但无翻译、无中文/日文字幕流程；导出是成片与元数据。
- CLI/MCP 集成：**未覆盖**。PySide6 GUI + `main.py`，无 CLI/MCP。
- 任务状态保存/恢复：**部分**。转写缓存 + 队列；没有阶段级断点续跑。

**风险与含糊之处**：**没有 License**，且其上游 `jBahrVR/jBahrs-Clip-Generator` 同样没有 License；这意味着代码默认保留所有权利，不能直接复制/再分发。README 也承认 AI 决策与音频事件可能不准，需要人工复核。0 star、22 次提交，社区验证几乎没有。

**对 Clip Agent 的价值**：适合研究“音频事件作为候选信号”（游戏直播里的战斗、笑声、尖叫）与“重叠窗口 + 去重 + 重打分 + 边界复核”的组合；这些思路可以用自己的代码重写。因为 License 缺失，只能读思路，不能抄实现。

来源：
- https://github.com/gnilobaiter/clipgen
- https://github.com/gnilobaiter/clipgen/blob/main/README.md
- https://github.com/gnilobaiter/clipgen/blob/main/src/core/highlights.py
- https://github.com/jBahrVR/jBahrs-Clip-Generator

---

## 对 Clip Agent MVP 的借鉴点 / 不借鉴点

### 值得借鉴

1. **AutoClip 的工具面设计（MCP + CLI + 项目制）**：把能力拆成 `produce`、`outputs`、项目 ID、JSON 输出，并让 Claude Code/Codex 通过 MCP 调用。Clip Agent 可以据此把 `probe`、`transcribe`、`find_candidates`、`render_clip`、`get_job` 设计成独立工具，而不是一个“一键出片”黑盒。参考：https://github.com/zhouxiaoka/autoclip/blob/main/backend/mcp_server.py
2. **Cutroom 的多阶段筛选**：Discovery（宽进）→ Reviewed（四问复核）→ Strict（全过才留），再叠加最短词数/时长/停顿硬过滤、重叠去重、rubric 评分与边界复核。这套结构可直接映射为 Clip Agent 的 candidate pipeline，且不依赖它的 Node 栈。参考：https://github.com/Batuktech/Cutroom/blob/main/docs/ai-suggestions.md
3. **clipgen 的音频事件信号**：响度、瞬态、YAMNet 笑声/尖叫/战斗事件与转写一起送模型，对“游戏直播”比纯文本更有效；重叠窗口 + 去重 + 重打分也适合长 VOD。只学思路，不复制代码（无 License）。参考：https://github.com/gnilobaiter/clipgen/blob/main/src/core/highlights.py
4. **OpenClawStreamClipper 的阶段状态机**：8 阶段拆分、逐 VOD checkpoint、转写缓存、文本评委先杀弱候选再由视觉评委重排。这些是 MVP 最需要的“可恢复、可解释”骨架；但应作为架构参考，不作为依赖（0 star、单次 push、Windows 绑定）。参考：https://github.com/Notsosmartt-cmd/OpenClawStreamClipper/blob/main/README.md
5. **FunClip 的 ASR/字幕工程**：FunASR 时间戳、SRT 生成、Pillow 烧字幕；日语可试 Fun-ASR-Nano/SenseVoice 路径。TwelveLabs Pegasus 的“看视频选最多 4 段”提示词可作为可选的视频级评委。参考：https://github.com/modelscope/FunClip/blob/main/funclip/llm/twelvelabs_api.py
6. **PeakCut 的 JSON 约束 + 降级**：强制模型返回可校验 JSON，无 key 时按响度兜底，避免“没有 LLM 就完全不可用”。直播滚动缓冲可留作后续 Live 模式的参考。参考：https://github.com/haziqahmedqasmi/PeakCut/blob/main/README.md

### 不建议借鉴

- **`billietomato/ytclip` 不存在**，不要再花时间寻找；同名项目只是 yt-dlp + ffmpeg 的下载裁切器，无 AI 能力。
- **FunClip 不适合当自动化底座**：没有翻译、没有 MCP/CLI、没有任务状态，默认中文 Paraformer 主线，日语支持需要另换模型并自行验证。
- **AutoClip 的完整产品面不适合 MVP**：36 套模板、AI Style Cloner、自动发布、Tauri 桌面壳都是 MVP 之外的负担；其高光算法文档也过于营销化，需读源码才能判断。
- **Cutroom 的技术栈与限制**：Node/React/Express 与 Python Agent 技术栈不一致；单项目 2 GB / 3 小时上限、纯文本选段（明确不看画面/音乐）都不适合作为 Clip Agent 的基础。
- **PeakCut 的 fork 与英文 ASR**：不要研究 `Surya-OG/PeakCut`（落后上游的 fork）；上游的 sherpa-onnx Parakeet 是英文 ASR，无日语/翻译。
- **clipgen 与 OpenClawStreamClipper 的代码本身**：前者无 License（上游也无），后者是 0 star 的个人一次性快照，均不适合直接引入依赖；只读设计与提示词。

### 七个项目共同暴露的空白

- **没有任何一个项目实现日语→简体中文的字幕翻译**。七个项目里，字幕能力都停留在“识别原语言 + 烧录/导出 SRT”；JA→ZH 需要 Clip Agent 自己补：带上下文/术语表的 LLM 翻译、双语字幕排版、时间轴对齐与断句合并。
- **没有任何一个项目同时具备 MCP + 任务断点续跑 + 翻译**。最接近的组合是 AutoClip（MCP/CLI）+ OpenClawStreamClipper（checkpoint）+ 自建翻译层，但三者不能直接拼装，需按 Clip Agent 的 MVP 边界重新设计。
- **视觉理解普遍是可选增强，不是主路径**。只有 AutoClip、OpenClawStreamClipper、FunClip（TwelveLabs 路径）真正看画面；Cutroom、PeakCut、clipgen 都只读文本/音频。对“无解说、靠画面”的 VTuber 游戏片段，Clip Agent 应把视觉评委当作一等候选来源，而不是事后补丁。

调研日期：2026-12-01
