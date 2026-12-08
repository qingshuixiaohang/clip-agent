# Clip Agent：日语 ASR、翻译与字幕技术栈调研

> **2026-12-01 约束：仅付费 API，不考虑本地部署模型。**
>
> 本报告针对日语 VTuber 游戏直播 VOD（2–4 小时，Wuthering Waves 剧情流）的转写与简体中文字幕。所有价格、模型名和限额均以 2026-12-01 官方页面为准；API 价格和模型版本变化快，采购前请复核。文中会明确区分「独立基准」「厂商公布」「厂商声称」「按单价估算」。

---

## 0. 推荐摘要

- **ASR 主选（长音频 + 时间戳 + 说话人分离）**：**ElevenLabs Scribe v3**。$0.20/音频小时；单文件 15 h / 5 GB；词级/字符级时间戳；diarization 最多 32 人；异步 webhook。日语证据：DAI-ASR-I18N 2026-11-24 非脚本对话 CER 6.53%（v3），asr-ja-bench v1.1 严格 CER 5.44%（v2），Verli FLEURS 2.52%（v1/v2）。但 v3 尚无官方日语专项数字，必须用真实 VOD 复测。
- **ASR 备选（低成本 + 异步）**：**AssemblyAI STT-3.7 + diarization**。$0.23/h；5 GB / 10 h；最多 30 人；毫秒级词时间戳；异步队列。注意：STT-3.7 没有独立日语数字；Universal-2 在 Specific Labs 对话测试中 CER 16.6%，是现有最接近 VTuber 对话的独立数据之一。
- **第三备选**：**Deepgram Nova-3**（$0.258/h，录制 diarization 含；2 GB / 无时长上限；异步 callback）；**Speechmatics Melia-1**（$0.24/h，diarization 含；<1 GB 直传；日语标点/格式化好，但 Melia 没有独立日语数字）。
- **最低成本批处理**：**Azure Batch**（$0.18/h，含 diarization，最多 35 人，240 min/文件）但队列最长 24 h、p90 <6 h，且需要 Blob；不是交互式 MVP 首选。**Groq whisper-large-v3-turbo**（$0.04/h，词/段时间戳，无 diarization）是更便宜的 ASR-only 基线，但受 2 h 音频/小时限流。
- **不推荐 OpenAI 作为时间轴主链路**：当前 `gpt-transcribe` 没有文档化的时间戳或 diarization；`whisper-1`、`gpt-4o-transcribe-diarize` 等已弃用，**2027-02-26 关停**；25 MB 上传限制。若必须用 OpenAI，只能用 `whisper-1`（有时间戳）或已弃用的 diarize 模型，迁移风险高。
- **翻译**：**Claude Sonnet 5.5**（$2/$10 per MTok）作为质量档首选；**Claude Haiku 5.5**（$0.10/$0.50）做成本档 A/B；**GPT-6.2-sol**、**Gemini 3.6 Flash** 备选。无公开 JA→ZH 字幕基准，必须用真实字幕集评测。
- **字幕**：ASR 词级时间戳 → 句子/场景切分 → 术语表注入 + 两遍翻译 → 按简体中文 16 字/行、2 行、9 CPS 重排 → pysubs2 输出 SRT（主交付）+ ASS（烧录/样式）；FFmpeg/libass 烧录。
- **VAD**：默认用 API 侧分段；Silero 本地 VAD 属于本地模型推理，与「仅付费 API」约束冲突，仅作为**需要用户确认**的可选预处理；非 ML 的 ffmpeg `silencedetect` 可用于分片边界。
- **成本/时间**：3 h VOD 的 ASR 约 **$0.12–$2.88**，推荐组合约 **$0.60–$0.69**；翻译约 **$0.03–$1.1**；合计约 **$0.7–$2**。异步 API 通常分钟级；Azure Batch 小时级；Groq 受 2 h 音频/小时限流。

---

## 1. 日语 ASR 付费 API 对比

### 1.1 范围与方法

- 只考虑**付费 API**，不评估本地部署。
- 目标音频：2–4 小时日语游戏直播，包含 BGM、游戏角色语音、音效与流主说话重叠。
- 必需能力：日语转写、**词级或段级时间戳**（字幕切分依赖）、可接受的长音频上传/异步处理。
- 加分能力：diarization、日语标点/格式化、批量折扣、低延迟。
- 价格按 **3 小时（180 分钟）** 统一折算，使用 2026-12-01 官方单价，不含重试、税费、存储和上传流量。

### 1.2 候选能力与价格对比

| 供应商 / 模型 | 日语 | 时间戳 | Diarization | 3 h 价格（按单价估算） | 单文件限制 | 异步 / 批处理 | 日语准确率证据（摘要） |
|---|---|---|---|---|---|---|---|
| **ElevenLabs Scribe v3** | 支持（102 语言） | 词级/字符级；SRT/segmented_json | 最多 32 人，含在价格内 | **$0.60**（$0.20/h） | 5 GB / 15 h | 同一端点，`webhook=true` 异步 | DAI 6.53%（v3 对话）；asr-ja-bench 5.44%（v2）；FLEURS 2.52–3.3% |
| **AssemblyAI STT-3.7** | 支持（32 语言） | 词级（毫秒）；utterance 需 diarization | 最多 30 人（>10 min）；+$0.02/h | **$0.69**（$0.21 + $0.02） | 5 GB / 10 h | 异步 `POST /v2/transcript` + webhook | STT-3.7 未单独测；Universal-2 对话 16.6%；FLEURS 3.93% |
| **Deepgram Nova-3** | 支持（`language=ja`） | 词级 + utterance | 录制含，最多人数未公布 | **$0.774**（$0.0043/min） | 2 GB；无时长上限 | 异步 callback；同步 10 min 超时 | FLEURS 5.80%（Verli）；对话 24.9%（Specific Labs） |
| **Speechmatics Melia-1** | 支持（`ja`，`language=multi`） | 词级 JSON / SRT | 含，最多人数未公布 | **$0.72**（$0.24/h） | <1 GB 直传；无时长上限 | 异步 batch；20,000 并发 | Melia 无日语数字；Enhanced FLEURS 4.79%（厂商） |
| **Azure Batch** | 支持 `ja-JP` | 词级 + phrase | 最多 35 人；仅单声道 | **$0.54**（$0.18/h） | 1 GB；含 diarization 240 min/文件 | 异步批处理；作业排队 | 无独立日语数字；MAI-2 声称 1.8%（不同产品） |
| **Azure Fast / MAI-Transcribe-2** | 支持 `ja-JP` / `ja` | 词级 + 段级 | 是 | Fast **$1.08**（$0.36/h）；MAI-2 促销 **$0.30**（$0.10/h，至 2026-12-31），列表 $1.62（$0.54/h） | Fast <5 h / 500 MB；MAI 另有更短限制 | 同步 | MAI-2 声称 1.8% FLEURS；DAI 5.64% 对话 |
| **Google Chirp 3** | 支持 `ja-JP` | 词级（Batch/Recognize）；流式不支持 | 是，但日语仅 `us`/`eu` | **$2.88**（$0.016/min） | 带词时间戳 20 min/文件；不带 1 h | BatchRecognize（GCS） | 无日语 WER；26-locale 平均 5.66% |
| **OpenAI `gpt-transcribe`** | 多语言；日语未逐项列出 | **无文档化** | **无** | **$0.81**（$0.0045/min） | 25 MB | 同步；音频 Batch 不支持 | 无官方日语；asr-ja-bench 6.07%（GPT-Transcribe） |
| **OpenAI `whisper-1`（弃用）** | 支持 `ja` | 词级 + 段级（`verbose_json`） | 无 | **$1.08**（$0.006/min） | 25 MB | 同步 | FLEURS 5.3%（large-v2 论文）；对话 23.4%；**2027-02-26 关停** |
| **Groq `whisper-large-v3` / `turbo`** | 支持（Whisper 99 语言） | 词级 + 段级 | **无** | large-v3 **$0.333**（$0.111/h）；turbo **$0.12**（$0.04/h） | 25 MB 免费 / 100 MB 开发者；直传 25 MB | Batch 50% off；限流 7,200 音频秒/h、28,800/天 | large-v3 FLEURS 6.10%；对话 19.7%；turbo FLEURS 6.03% |

> 价格换算均为「官方单价 × 3 h」的算术结果，不是厂商报价。Azure 价格来自 Retail Prices API/定价页嵌入数据，官方页面当前显示占位符（「$- per hour」），采购前需在 Portal 复核。Azure Fast 的文件限制在官方 how-to 与 REST 参考之间不一致（<5 h/500 MB vs <2 h/250 MB），以实际 API 版本为准。

### 1.3 日语准确率证据：先看结论，再看数字

**结论：没有公开基准覆盖「日语 VTuber 游戏直播 + BGM + 角色语音 + 重叠说话」。** 现有数字分成三类，不能混用：

1. **朗读/广播语料**（FLEURS、Common Voice、JSUT、ReazonSpeech）：数字漂亮，但与直播口语差距大。
2. **通用对话/会议**（Specific Labs、DAI-ASR-I18N）：更接近直播，但仍没有游戏 BGM/角色语音。
3. **厂商自测**：常被引用，但测试集、归一化、样本量不透明，只能当方向性证据。

日语没有空格分词，**WER 高度依赖分词器**；同一模型在不同归一化下 CER 可差 2–4 倍。因此本报告优先引用 **CER（字符错误率）**，并标注归一化方式。下表中的数字不能直接横向比较，除非来自同一基准。

| 基准 / 日期 | 数据类型与规模 | 模型 / API 与日语 CER | 备注 |
|---|---|---|---|
| **Specific Labs，2026-06**（独立数据供应商） | 非脚本日语对话，含重叠说话、笑声、语码转换；16 kHz 单声道；样本量未公开（小） | AssemblyAI Universal-2 **16.6%**；Groq whisper-large-v3 **19.7%**；ElevenLabs Scribe v2 **19.9%**；MAI-Transcribe-1.5 **22.0%**；Gemini 3.5 Flash **22.2%**；OpenAI gpt-4o-mini-transcribe **23.2%**；OpenAI whisper-1 **23.4%**；Deepgram Nova-3 **24.9%**；OpenAI gpt-4o-transcribe **38.2%** | 目前最接近 VTuber 对话的独立测试；样本小、5 次运行，OpenAI 方差大；不含 Azure Speech、Google Chirp、Speechmatics |
| **DAI-ASR-I18N v1.6，2026-11-24** | 147 h、21 语言、非脚本双人对话；日语按 CER | MAI-Transcribe-2 **5.64%**；ElevenLabs Scribe v3 **6.53%**；Scribe v2 **7.01%** | 无 AssemblyAI、Deepgram、Speechmatics |
| **asr-ja-bench v1.1，2026-11**（厂商自跑，公开数据） | 18,318 条 / 23.38 h：JSUT、JVNV、TEDxJP-10K、FLEURS、SpeechBSD；严格 CER | MAI-Transcribe-2 **4.62%**；ElevenLabs Scribe v2 **5.44%**；Gemini 3.1 Pro **5.54%**；GPT-Transcribe **6.07%**；Whisper large-v3 **7.22%**；Qwen3-ASR 1.7B **7.59%** | 无 Azure Speech、Google Chirp、Deepgram、AssemblyAI、Speechmatics、Groq |
| **Verli，2026-07（rev. 2026-11）**（厂商自跑） | FLEURS 日语 200 条；CER，Whisper `BasicTextNormalizer` | ElevenLabs **2.52%**；Soniox **2.92%**；gpt-4o-transcribe **3.66%**；Azure **3.75%**；AssemblyAI **3.93%**；Gemini 2.5 Flash **4.47%**；Speechmatics **4.89%**；Groq Whisper v3 **5.11%**；Deepgram Nova-3 **5.80%**；Chirp 2 **7.68%** | 最广的单一日语 API 对比；但 FLEURS 朗读、归一化激进，不代表直播 |
| **WildASR，arXiv 2603.25727，2026-03**（学术 preprint） | FLEURS ja；CER | Gemini 3 Pro **2.7%**；GPT-4o Transcribe **3.0%**；Whisper large-v3 **4.6%**；ElevenLabs Scribe v1 **4.8%**；Deepgram Nova-2 **7.0%** | 论文 Table 2：日语在 MagicData 对话上 aggregate **19.7%**，FLEURS 朗读 **5.1%**，说明域差异远大于厂商差异 |
| **Picovoice，2025–2026**（厂商自跑） | 流式；Common Voice JA / JSUT / FLEURS | Azure 平均 **10.1%**；Google 流式 **12.7%**；Amazon **14.6%** | 仅流式引擎；竞争厂商维护，方向性参考 |
| **ja-asr-leaderboard-2026**（个人/开放模型） | FLEURS 650 条；ReazonSpeech 广播 1,000 条 | Whisper large-v3 **6.10% / 14.78%**；turbo **6.03% / 13.64%**；kotoba-whisper v2.0 **6.99% / 11.80%**；ReazonSpeech NeMo v2 **7.46% / 11.00%** | 开放模型；用于校准「同一模型换测试集」的波动 |

**厂商自己公布的日语数字（选择性引用）：**

- **ElevenLabs**：日语页称 Scribe v1 FLEURS **3.3%**、Common Voice **5.5%**，同一页开头又写 **3.1%**（内部不一致）；Scribe v3 发布博客称相对 v2 在 102 种语言上平均 **27% WER 降低**，但**没有日语专项数字**。
- **Azure MAI-Transcribe-2**：Microsoft 发布材料称 60 种 FLEURS 语言平均 **5.2% WER**，二次报道给出日语 **1.8%**；这是**厂商声称**，且 MAI-Transcribe-2 与 Azure Batch 的默认模型不是同一个产品。
- **Speechmatics**：日语页称 Enhanced 在 FLEURS 上 **4.79%**；Melia-1 / Oak-1 没有日语数字。
- **Google Chirp 3**：没有日语 WER；Google DeepMind 的 2026-08 评估只给 26 个 locale 的平均 **5.66%**，日语在其中但不单列。
- **OpenAI**：`gpt-transcribe` 没有日语专项数字；`gpt-4o-mini-transcribe` 的模型页把日语列为优势语言，但没有给出 CER；Whisper 论文只给 large-v2 的 FLEURS **5.3%** / CommonVoice9 **9.1%**。
- **Deepgram / AssemblyAI**：Deepgram 没有日语 WER，只有泛化的「state-of-the-art」；AssemblyAI 把日语归入 Universal-2 的「≤10% WER」档，但这是**阈值分档**，不是日语实测值。

**怎么读这些数字：**

- 在**朗读 FLEURS** 上，ElevenLabs、GPT-4o、Gemini、Azure 都能做到 2.5–4%；在**非脚本对话**上，最好的专用 ASR 也只有 16–20% CER。VTuber 直播更接近后者，不是前者。
- **Specific Labs** 的排序（AssemblyAI 16.6 < Groq 19.7 ≈ ElevenLabs 19.9 < Deepgram 24.9 < OpenAI 23–38）与 **Verli/FLEURS** 的排序（ElevenLabs 2.52 < AssemblyAI 3.93 < Speechmatics 4.89 < Deepgram 5.80）明显不同。这不是谁「造假」，而是**测试域**不同。
- **DAI** 的双人对话给出 Scribe v3 6.53%、MAI-2 5.64%，说明 Scribe v3 在更「干净」的对话上可以很好；但 Specific Labs 的 Scribe v2 19.9% 提醒我们，重叠说话、笑声、语码转换会把数字拉高。
- 因此：**厂商排名只能用来缩小候选，不能用来定稿。** 必须在真实 VOD 上做 30–60 分钟金标复测（见第 6 节）。

### 1.4 逐家分析

#### ElevenLabs Scribe v3

- **能力**：`scribe_v3`（2026-11-10 发布）支持 102 种语言，日语气 `jpn`；`timestamps_granularity=word|character`；`diarize=true`，`num_speakers` 1–32；SRT / segmented_json 导出；最大 5 GB / 15 h 单文件；`webhook=true` 异步。
- **价格**：$0.20/音频小时，按秒计费，无最低消费。
- **证据**：DAI v3 对话 CER **6.53%**；asr-ja-bench v2 **5.44%**；Verli v1/v2 **2.52%**；Specific Labs v2 对话 **19.9%**。v3 没有官方日语专项数字。
- **优点**：单文件覆盖 3 h、时间戳和 diarization 齐全、价格低、异步回调，综合最均衡。
- **风险**：v3 日语准确率只有间接证据；日语 diarization DER 未公布；15 h/5 GB 与 32 人上限需在账户内复核。

#### AssemblyAI STT-3.7

- **能力**：`assemblyai-stt-3-7` 支持 32 种语言（含日语）；`language_code: "ja"`；词级时间戳（毫秒）；`speaker_labels=true` 后输出 `utterances` 和词级 speaker；最多 30 人（音频 >10 min）；5 GB / 10 h；异步 `POST /v2/transcript` + webhook。
- **价格**：$0.21/h；标准 diarization +$0.02/h = **$0.23/h**。
- **证据**：STT-3.7 没有独立日语数字；上一代 Universal-2 在 Specific Labs 对话 CER **16.6%**（该测试中最好的专用 API），Verli FLEURS **3.93%**。
- **优点**：长音频、异步、便宜、30 人 diarization；适合批处理。
- **风险**：当前模型 STT-3.7 的日语准确率是空白；如果它不如 Universal-2，Specific Labs 的数字不能直接套用。必须实测。

#### Deepgram Nova-3

- **能力**：`nova-3` / `nova-3-general`，`language=ja`（也支持 `language=multi`）；词级 `words[].start/end` + `utterances=true`（默认 `utt_split=0.8 s`）；`diarize_model=v2`（batch），录制 diarization 不额外收费；最大 2 GB，无公布时长上限；同步请求超过 10 min 可能 504，长音频用 `callback`。
- **价格**：$0.0043/min = **$0.258/h**；多语言 $0.0052/min = $0.312/h；3 h 约 **$0.774**。
- **证据**：Verli FLEURS **5.80%**；Specific Labs 对话 **24.9%**；WildASR 用的是 Nova-2 **7.0%**。没有 Nova-3 的学术级日语基准。
- **风险**：社区报告日语输出会在词间插空格、句末标点错位（Deepgram GitHub discussion #796）；官方没有修复说明。`paragraphs` 只适用于空格分词语言，不适合日语。
- **适用**：需要极简异步 callback、且能接受日语口语准确率不确定时。

#### Speechmatics Melia-1

- **能力**：Melia-1 支持日语（`language: multi`，逐词语言标签）；词级 `start_time`/`end_time`；`diarization=speaker` 含在价格内；SRT/JSON 输出；直传 <1 GB，超过用 fetch URL；无公布最大时长；20,000 并发；日语标点默认全角「。、」，支持 hesitation 标记/移除。
- **价格**：Melia-1 **$0.24/h**；Oak-1 $0.30/h；Enhanced $0.75/h；Standard $0.45/h；3 h Melia 约 **$0.72**。
- **证据**：Melia-1/Oak-1 没有日语数字；只有 Enhanced 的 FLEURS **4.79%**（厂商）。没有独立日语基准。
- **优点**：日语标点/格式化做得最细，diarization 免费，长音频直传方便。
- **风险**：准确率证据最弱；diarization 有 10–50% 处理开销；最大说话人数未公布；音频/转写在 7 天后删除（对重跑不友好）。

#### Azure AI Speech

- **能力**：Batch 支持 `ja-JP`，词级时间戳（`wordLevelTimestampsEnabled`），diarization 最多 35 人，但**仅单声道**，含 diarization 时单文件最长 **240 min**；1 GB/文件；异步批处理，需 Blob/SAS。
- **价格**：Batch **$0.18/h**（3 h **$0.54**）；Fast **$0.36/h**（3 h **$1.08**）；Real-time **$1.00/h**（3 h **$3.00**）；MAI-Transcribe-2 促销 **$0.10/h** 至 2026-12-31（3 h **$0.30**），列表 $0.54/h（3 h **$1.62**）。以上来自 Retail Prices API/定价页嵌入数据，官方页面当前显示占位符，需 Portal 复核。
- **证据**：Azure Speech 没有独立日语基准；Picovoice 流式平均 **10.1%**；Verli FLEURS **3.75%**；MAI-Transcribe-2 的 **1.8% FLEURS** 是厂商声称，且与 Batch 默认模型不同。DAI 对话 **5.64%**（MAI-2）。
- **优点**：Batch 单价最低、diarization 人数上限最高（35）、240 min/文件适合 3 h。
- **风险**：队列最长 24 h、p90 <6 h；每区域同时只处理一个作业；Blob 配置重；Batch 默认模型的日语准确率未独立验证。适合「隔夜批处理」，不适合交互式。

#### Google Cloud Speech-to-Text / Chirp 3

- **能力**：Chirp 3 支持 `ja-JP`、自动标点、词级时间戳（Batch/Recognize，流式不支持）、diarization（`speakerLabel` 逐词）；但**带词时间戳的 Batch 单文件上限 20 min**，不带词时间戳 1 h；Batch 必须 GCS；日语 diarization 仅 `us`/`eu`，当前语言表没有东京区域。
- **价格**：标准 V2 **$0.016/min = $0.96/h**（3 h **$2.88**）；Dynamic Batch **$0.003/min = $0.18/h**（3 h **$0.54**），但 Chirp 3 是否适用 Dynamic Batch **未明确**；免费 60 min/月。
- **证据**：Chirp 3 没有日语 WER；26-locale 平均 **5.66%**（Google 自评）；Picovoice 流式 Google 平均 **12.7%**；Verli Chirp 2 **7.68%**。
- **风险**：3 h 需要 9–12 个 20 min 分片；GCS 与区域限制；价格高。不适合 MVP 主链路。

#### OpenAI

- **当前模型**：`gpt-transcribe`（录制文件；$0.0045/min；25 MB；无音频 Batch；**没有文档化时间戳/diarization**）；`gpt-live-transcribe`、`gpt-realtime-whisper`（实时，$0.017/min）。
- **弃用模型**：`whisper-1`、`gpt-4o-transcribe`、`gpt-4o-mini-transcribe`、`gpt-4o-transcribe-diarize` 等，**2027-02-26 关停**。其中 `whisper-1` 支持 `verbose_json` + `timestamp_granularities[]=segment|word`；`gpt-4o-transcribe-diarize` 支持段级 `diarized_json` 和最多 4 个已知说话人参考（每个 2–10 s），但没有词级时间戳。
- **日语证据**：`gpt-transcribe` 无日语专项；`gpt-4o-transcribe` WildASR FLEURS **3.0%**，但 Specific Labs 对话 **38.2%**（5 次运行方差大）；`whisper-1` 对话 **23.4%**。
- **结论**：**不适合作为字幕时间轴主链路**。如果只是用 OpenAI 做翻译（文本 LLM），不受此限制；但 ASR 不要押注即将关停的模型。

#### Groq

- **能力**：`whisper-large-v3`（$0.111/h）、`whisper-large-v3-turbo`（$0.04/h）；`response_format=verbose_json` + `timestamp_granularities[]=segment|word`；无 diarization；25 MB 免费 / 100 MB 开发者，直传 25 MB，更大用 URL；Batch 50% off（24 h–7 d）。
- **限流**：文档显示 20 RPM、2,000 RPD、**7,200 音频秒/小时、28,800 音频秒/天**。3 h = 10,800 s，**超过小时配额**，至少需要 1.5 h 墙钟（或走 Batch）。这一点比价格更影响体验。
- **证据**：Whisper large-v3 FLEURS **6.10%**；turbo **6.03%**；Specific Labs 对话 large-v3 **19.7%**；turbo 无稳健对话数字。
- **适用**：不需要 diarization、追求最低成本的 ASR-only 基线；不适合要求「3 h 内即时出结果」的场景。

### 1.5 上传限制与 ffmpeg 分片策略

| 供应商 | 单文件上限 | 时长/其他限制 | 3 h 是否需要分片 | 备注 |
|---|---|---|---|---|
| ElevenLabs | 5 GB | 15 h；5 声道合计 <15 h | 否 | 单文件直接传；`webhook=true` |
| AssemblyAI | 5 GB | 10 h；30 人 diarization | 否 | 异步队列 |
| Deepgram | 2 GB | 无公布时长；同步 >10 min 易 504 | 否（用 callback） | 3 h 压缩后远小于 2 GB |
| Speechmatics | <1 GB 直传 | 无公布最大时长 | 否 | 7 天保留；更大用 fetch URL |
| Azure Batch | 1 GB | 含 diarization 240 min/文件 | 否 | 需 Blob；3 h 单声道 WAV 约 345 MB |
| Google Chirp 3 | GCS | 带词时间戳 20 min/文件；不带 1 h | **是**（约 9–12 片） | 日语 diarization 仅 us/eu |
| OpenAI | **25 MB** | 无总时长上限；音频 Batch 不支持 | **是**（约 4 片，64 kbps MP3） | 25 MB ≈ 52 min @64 kbps |
| Groq | 25 MB 免费 / 100 MB 开发者 | 直传 25 MB；限流 2 h 音频/h | 免费层是；开发者层 3 h 约 86 MB 可单文件 | 受小时配额限制 |
| OpenAI `whisper-1` | 25 MB | 同步 | 是 | 有时间戳，但弃用 |

**通用 ffmpeg 策略（示例命令，需在样本上验证）：**

```bash
# 1) 抽取 16 kHz 单声道 64 kbps MP3，供 API 上传
ffmpeg -i input.mkv -vn -ac 1 -ar 16000 -c:a libmp3lame -b:a 64k audio_16k.mp3

# 2) 每 45 分钟切片（25 MB 限制下约 24 MB/片），保留独立时间戳
ffmpeg -i audio_16k.mp3 -f segment -segment_time 2700 -reset_timestamps 1 chunk_%03d.mp3

# 3) 找静音点，优先在静音处切，避免切断词
ffmpeg -i input.mkv -af silencedetect=noise=-35dB:d=0.5 -f null -
```

- 25 MB 是二进制 MB；64 kbps MP3 约 8 KB/s，1 h ≈ 28.8 MB，所以 45–50 min/片较安全。
- 分片之间保留 **1–2 s 重叠**，合并时按分片起始偏移加时间戳，并去掉重叠区重复文本。
- 如果 API 接受 WAV/FLAC，可保留无损母版；但 OpenAI 25 MB 限制下必须压缩或切片。
- **MKV 不是所有 API 都接受**（Deepgram、AssemblyAI 的格式列表都没有 MKV）；统一先抽成 MP3/WAV/FLAC。
- 分片边界的时间戳漂移、重复文本和漏词，必须在真实 VOD 上测；不同 API 的 VAD/分段行为不同。

### 1.6 曾被考虑、用户已排除：本地方案

以下方案在 2026-12-01 新约束前做过可行性调研，**现已排除，不作为推荐**，仅记录背景：

- **faster-whisper large-v3**：1,550M 参数；官方基准（RTX 3070 Ti 8 GB）13 min 音频 fp16 用 63 s、4,525 MB；int8 59 s、2,926 MB；batch 8 可到 17 s、6,090 MB。8 GB 可跑，但不是本项目现在的选项。
- **large-v3-turbo**：809M 参数，解码层从 32 降到 4；有报告在 RTX 4060 Laptop 8 GB 上 int8_float16 约 20× 实时、显存约 1.2 GB。数字来自第三方项目，不是官方基准。
- **kotoba-whisper v2.0**：756M，日语专用蒸馏；CER 为 CommonVoice8 **9.2%**、JSUT **8.4%**、ReazonSpeech **11.6%**，并非在所有集上都优于 large-v3（8.5/7.1/14.9）。
- **WhisperX**：faster-whisper 后端 + wav2vec2 对齐 + pyannote diarization；large-v2 <8 GB；需要 HF token 和模型使用条款。
- **排除原因**：用户明确要求 MVP 不做本地模型部署；本地部署还要处理 CUDA/cuDNN、模型下载、显存争用、长任务恢复；而付费 API 在长音频、时间戳、diarization 上已经够用。**本地 4060 8 GB 现在只承担 ffmpeg 解码/切片、字幕渲染和 API 编排。**

**本节来源：**

- ElevenLabs 定价：https://elevenlabs.io/pricing/api
- ElevenLabs STT 能力：https://elevenlabs.io/docs/capabilities/speech-to-text
- ElevenLabs 模型：https://elevenlabs.io/docs/models
- AssemblyAI 定价：https://www.assemblyai.com/pricing
- AssemblyAI 日语支持：https://www.assemblyai.com/docs/pre-recorded-audio/supported-languages
- AssemblyAI diarization：https://www.assemblyai.com/docs/pre-recorded-audio/label-speakers
- AssemblyAI 文件限制：https://assemblyai.com/docs/faq/are-there-any-limits-on-file-size-or-file-duration-for-files-submitted-to-the-api
- Deepgram 定价：https://deepgram.com/pricing
- Deepgram 模型/语言：https://developers.deepgram.com/docs/models-languages-overview
- Deepgram diarization：https://developers.deepgram.com/docs/diarization
- Deepgram prerecorded：https://developers.deepgram.com/docs/pre-recorded-audio
- Speechmatics 定价：https://www.speechmatics.com/pricing
- Speechmatics 模型：https://docs.speechmatics.com/speech-to-text/models
- Speechmatics batch 限制：https://docs.speechmatics.com/speech-to-text/batch/limits
- Speechmatics diarization：https://docs.speechmatics.com/speech-to-text/batch/batch-diarization
- Azure Speech 定价：https://azure.microsoft.com/en-us/pricing/details/cognitive-services/speech-services/
- Azure batch：https://learn.microsoft.com/en-us/azure/ai-services/speech-service/batch-transcription
- Azure 配额：https://learn.microsoft.com/en-us/azure/ai-services/speech-service/speech-services-quotas-and-limits
- Azure diarization：https://learn.microsoft.com/en-us/azure/ai-services/speech-service/configure-language-identification-diarization
- Azure MAI-Transcribe：https://learn.microsoft.com/en-us/azure/ai-services/speech-service/mai-transcribe
- Google STT 定价：https://cloud.google.com/speech-to-text/pricing
- Google Chirp 3：https://docs.cloud.google.com/speech-to-text/docs/models/chirp-3
- Google 支持语言：https://docs.cloud.google.com/speech-to-text/docs/speech-to-text-supported-languages
- Google 配额：https://docs.cloud.google.com/speech-to-text/v2/quotas
- OpenAI STT 指南：https://developers.openai.com/api/docs/guides/speech-to-text
- OpenAI 定价：https://developers.openai.com/api/docs/pricing
- OpenAI gpt-transcribe：https://developers.openai.com/api/docs/models/gpt-transcribe
- OpenAI 弃用：https://developers.openai.com/api/docs/deprecations
- Groq STT：https://console.groq.com/docs/speech-to-text
- Groq 限流：https://console.groq.com/docs/rate-limits
- Groq Batch：https://console.groq.com/docs/batch
- Specific Labs 基准：https://www.withspecific.com/benchmarks/speech-to-text
- DAI-ASR-I18N：https://research.withdavid.ai/blog/asr-i18n
- asr-ja-bench：https://huggingface.co/datasets/third-intelligence/asr-ja-bench
- Verli 基准：https://verli.app/blog/per-language-speech-to-text-accuracy
- WildASR：https://arxiv.org/abs/2603.25727
- Picovoice 基准：https://github.com/Picovoice/speech-to-text-benchmark
- ja-asr-leaderboard-2026：https://huggingface.co/datasets/yukobayashi500/ja-asr-leaderboard-2026
- faster-whisper：https://github.com/SYSTRAN/faster-whisper
- kotoba-whisper v2.0：https://huggingface.co/kotoba-tech/kotoba-whisper-v2.0
- WhisperX：https://github.com/m-bain/whisperX

---

## 2. VAD（语音活动检测）

### 2.1 Silero VAD 能买到什么

- **模型很小**：JIT 模型约 **2 MB**；支持 **8 kHz / 16 kHz**；30 ms 音频块在单 CPU 线程上 **<1 ms**；ONNX 可再快 **4–5×**。
- **作用**：输出语音区间，把非语音（静音、纯 BGM、音效）排除在 ASR 之外；对 Whisper 系模型尤其重要，因为长静音/音乐容易触发重复、幻觉字幕。
- **典型集成**：faster-whisper 的 `vad_filter=True`、WhisperX 的 VAD 预处理、whisper.cpp 的 VAD。但这些都属于本地模型部署，**不在本次 API-only MVP 内**。

### 2.2 API-only MVP 的默认做法

- **默认依赖 API 侧 VAD/分段**：OpenAI `gpt-4o-transcribe-diarize` 对 >30 s 录音要求 `chunking_strategy` 或服务端 VAD；Deepgram 用 `utterances=true`（默认 `utt_split=0.8 s`）做停顿分段；AssemblyAI 的 `utterances` 只在 diarization/多声道时出现；Azure 实时识别有 segmentation silence timeout；Speechmatics 有基于音量的 `audio_filtering_config` 和 audio events（music/silence，但日语支持未公布）；Google 自动处理；ElevenLabs 没有显式 VAD 参数，只提供 `tag_audio_events` / `no_verbatim`。
- **API 侧 VAD 不透明**：厂商不会暴露「这段是 BGM 还是人声」的判定；对游戏 BGM、角色语音、音效混合的音频，不要假设 API 会自动过滤干净。
- **分片边界**：即使不做 VAD，长音频也必须分片（OpenAI 25 MB、Google 20 min）；用 ffmpeg `silencedetect` 找静音点，优先在静音处切，避免切断词。这是**非 ML** 的轻量预处理，不违反 API-only 约束。

### 2.3 Silero 的边界

Silero 本身是本地模型推理。如果严格执行「所有模型推理只走付费 API」，**不应把 Silero 放进主链路**。它最多作为「用户明确批准的可选本地预处理」，用于：

- 先切掉大段静音/BGM，减少上传量和 API 费用；
- 在分片前给出语音区间，改善切点。

但需要用户确认这一边界；如果不确认，就用 API 侧 VAD + ffmpeg 静音检测。**VAD 不是本项目的核心差异化能力，不建议为它增加本地模型依赖。**

**本节来源：**

- Silero VAD：https://github.com/snakers4/silero-vad
- faster-whisper VAD 参数：https://github.com/SYSTRAN/faster-whisper
- OpenAI STT 指南（chunking/VAD）：https://developers.openai.com/api/docs/guides/speech-to-text
- Deepgram utterances：https://developers.deepgram.com/docs/utterances
- AssemblyAI diarization/utterances：https://www.assemblyai.com/docs/pre-recorded-audio/label-speakers
- Speechmatics audio filtering：https://docs.speechmatics.com/speech-to-text/features/audio-filtering
- Speechmatics audio events：https://docs.speechmatics.com/features/audio-events

---

## 3. 说话人处理（diarization）

### 3.1 各 API 的 diarization 能力

| 供应商 | Diarization | 最大说话人数 | 费用 | 关键限制 |
|---|---|---|---|---|
| **ElevenLabs Scribe v3** | 是，`diarize=true` | **32** | 含在 $0.20/h | 日语 DER 未公布 |
| **AssemblyAI STT-3.7** | 是，`speaker_labels=true` | **30**（>10 min；2–10 min 为 10） | +$0.02/h | 日语 DER 未公布；`utterances` 需 diarization |
| **Deepgram Nova-3** | 是，`diarize_model=v2` | 未公布 | 录制含 | 日语 DER 未公布；社区报告日语空格问题 |
| **Azure Batch** | 是，`diarizationEnabled` | **35** | 含在 $0.18/h | **仅单声道**；含 diarization 240 min/文件 |
| **Google Chirp 3** | 是，`speakerLabel` | 自动判定，未公布 | 含在 $0.016/min | 日语仅 `us`/`eu`；带词时间戳 20 min/文件 |
| **Speechmatics Melia-1** | 是，`diarization=speaker` | 未公布 | 含在 $0.24/h | 处理开销 10–50%；最大人数未公布 |
| **OpenAI `gpt-4o-transcribe-diarize`** | 是，`diarized_json` | 4 个**已知**说话人参考；未知总数未公布 | $0.006/min | **2027-02-26 弃用**；仅段级时间戳；25 MB |
| **Groq Whisper** | **否** | — | — | 完全没有 speaker 字段 |

### 3.2 根本限制：diarization 不是 source separation

- Diarization 做的是「谁在什么时间段说话」的**聚类**：把音频切成说话人 turn，再给每个 turn 贴标签。它**不分离**混合在一起的声源。
- 当流主说话与游戏角色语音、BGM、音效重叠时：
  - 重叠区可能被归给错误的人；
  - 角色语音可能被当成额外说话人，导致说话人数虚高；
  - BGM/音效可能被误判为语音或直接漏掉；
  - 流主的声音可能被角色语音「污染」，反之亦然。
- 这不是某个 API 的缺陷，而是 diarization 的任务定义决定的。即使本地 pyannote 也一样：pyannote `speaker-diarization-3.1` 在 AMI 上 DER **18.8%**、DIHARD 3 **21.7%**、VoxConverse **11.3%**、AVA-AVD **50.0%**；`community-1` 在 12 个数据集中 10 个更好（AMI 17.0%、DIHARD 20.2%、AVA-AVD 44.6%），但这些是会议/通话数据，**不是游戏直播**。没有任何厂商公布日语 VTuber 游戏音频的 DER。
- **结论**：把 diarization 当作「辅助元数据」，不要当作「分离出流主声音」的可靠手段。字幕 MVP 可以不依赖说话人标签；如果要多说话人字幕，必须人工抽检。

### 3.3 便宜的启发式（在考虑 source separation 之前）

1. **单声道 16 kHz 混音**：多数 API 会把多声道平均成单声道；不要指望声道分离（Azure diarization 明确仅单声道）。
2. **响度归一化/高通滤波**：用 ffmpeg 做，不是模型；降低 BGM 低频轰鸣，但不能去掉 BGM。
3. **已知说话人注册**：Speechmatics 支持 5–30 s 的 voice identifier；OpenAI diarize 支持最多 4 个 2–10 s 参考；ElevenLabs 支持 `infer_speaker_names`。用流主的短样本注册，可提高流主标签稳定性。
4. **主导说话人启发式**： solo 直播中流主通常占据最长/最频繁的 turn；保留主导 cluster，其他 cluster 标为「角色/游戏音频/未知」，不要强行合并。
5. **置信度/短段过滤**：丢弃 <0.5 s 或低置信度的 speaker turn；对重复、幻觉文本做规则过滤（如高压缩比、重复 n-gram）。
6. **文本/场景先验**：结合游戏剧情上下文，角色名和台词可由术语表/剧情摘要辅助判断；不要让模型「猜」说话人。
7. **人工抽检 10 分钟**：分别统计流主、角色、BGM 三类的漏检/误判；这比看厂商 DER 更有意义。

### 3.4 是否要做 source separation（Demucs / UVR）

- 本次约束下**不做**：Demucs/UVR 都是本地模型，违反「仅付费 API」；且没有证据表明它们在「游戏 BGM + 角色语音 + 流主」混合上能稳定提升 ASR。
- 即使未来允许本地模型，也应先做小规模 AB：30–60 s 片段，比较分离前后 ASR CER、显存/时间；不要在 3 h VOD 上直接上 Demucs。现有证据主要来自音乐源分离（MUSDB），不是游戏直播混音。
- **建议**：MVP 先不做 source separation；用 diarization + 启发式 + 人工抽检。若实测发现角色语音严重污染流主转写，再单独评估。

**本节来源：**

- ElevenLabs diarization：https://elevenlabs.io/docs/capabilities/speech-to-text
- AssemblyAI speaker labels：https://www.assemblyai.com/docs/pre-recorded-audio/label-speakers
- Deepgram diarization：https://developers.deepgram.com/docs/diarization
- Azure diarization：https://learn.microsoft.com/en-us/azure/ai-services/speech-service/configure-language-identification-diarization
- Google diarization：https://docs.cloud.google.com/speech-to-text/docs/multiple-voices
- Speechmatics diarization：https://docs.speechmatics.com/speech-to-text/batch/batch-diarization
- Speechmatics speaker identification：https://docs.speechmatics.com/speech-to-text/features/speaker-identification
- OpenAI diarization（STT 指南）：https://developers.openai.com/api/docs/guides/speech-to-text
- pyannote speaker-diarization-3.1：https://huggingface.co/pyannote/speaker-diarization-3.1
- pyannote community-1：https://huggingface.co/pyannote/speaker-diarization-community-1

---

## 4. 翻译（JA→ZH）与字幕工程

### 4.1 付费 LLM API 对比

当前可用的文本 LLM 价格（USD / 1M tokens，2026-12-01 官方页）：

| 模型 | 输入 | 输出 | Batch | 缓存输入 | 备注 |
|---|---:|---:|---|---:|---|
| **Claude Sonnet 5.5** | $2.00 | $10.00 | 50% off | $0.10 | 1M context；质量/成本平衡 |
| **Claude Haiku 5.5** | $0.10 | $0.50 | 50% off | $0.01 | ≤100K prompt；低成本 A/B |
| **Claude Opus 5.5** | $4.00 | $20.00 | 50% off | $0.20 | 质量优先时可选 |
| **GPT-6.2-sol** | $2.00 | $10.00 | 50% off | $0.10 | 质量档 |
| **GPT-6-luna** | $0.10 | $0.50 | 50% off | $0.01 | 成本档 |
| **Gemini 3.6 Flash** | $0.75 | $3.75 | 50% off | $0.075 | 中档；2027-01-01 起 $1.50/$7.50 |
| **Gemini 3.1 Flash-Lite** | $0.25 | $1.50 | 50% off | $0.025 | 低成本档 |

> 注意：Claude 4.7+ 的新 tokenizer 对同一段文本可能多出约 **30%** token；成本估算要留余量。Gemini 3.6 Flash 的 $0.75/$3.75 是 2026-12-31 前价格，之后翻倍；长期预算不要按促销价算。

**日语→中文字幕的质量证据非常薄。** 没有找到针对 JA→ZH 字幕的同行评审基准。可参考的只有：

- **Alconost 多语言字幕基准**（2026）：6 模型、6 语言对，含 EN→ZH 但不含 JA→ZH；TranslateGemma-12B TQI 0.6335 最高，Gemini 3.1 Flash-Lite 0.5981、DeepSeek v3.2 0.5946、Claude Sonnet 4.6 0.5811、GPT-5.4-mini 0.5785、GPT-5.4-nano 0.5562。模型间差距不大，且 TranslateGemma 是本地模型（本次排除）。
- **实践者工具**：subtrans 的两遍流程、LLM-Subtrans 的术语表、WhisperJAV 的日语字幕教程，都是工程经验，不是受控评测。
- **结论**：翻译模型必须用 200–300 条真实字幕做人工/自动混合评测；不要仅凭价格或英文基准选型。

### 4.2 术语/人名一致性的可落地做法

以下三种做法可以组合，均有实践者文档支持，但**没有 JA→ZH 的受控对比数据**，因此按「最佳实践」而非「已证最优」看待。

1. **术语表注入（glossary injection）**
   - 先从全片或分场景提取角色名、地名、技能、组织、物品，生成 JSON 术语表：`{ja, zh, reading, note}`。例：`漂泊者→漂泊者`、`音骸→声骸`、`共鸣者→共鸣者`。
   - 每次翻译请求都把术语表放进 system prompt，要求「必须使用表内译名；表外新词保留日文并用【】标注，同时输出到 `new_terms`」。
   - 用结构化输出（JSON schema）强制返回 `{translated_lines, terms_used, new_terms}`，便于自动校验。
   - 术语表是稳定前缀，适合放在缓存段（Claude prompt caching / OpenAI cached input / Gemini context caching），降低重复成本。

2. **两遍翻译（translate-then-review）**
   - **Pass A（上下文提取）**：把全片转写或分场景摘要交给模型，提取角色关系、语气、术语、禁译项；输出术语表和风格指南。subtrans 的做法就是先分析整部字幕，再分批翻译；作者称这对反复出现的角色/术语/语气「显著提升」。
   - **Pass B（带术语表翻译）**：按场景/句群翻译，注入 Pass A 的术语表、前后文摘要、说话人。
   - **Pass C（一致性审校，可选）**：只检查术语、漏译、人称/语气，不做全文重译；输出 diff 或修正后的行。LLM-Subtrans 用「Terminology Map」累积每批的标准译名，解决批次间遗忘（Alice→爱丽丝/艾丽斯/爱丽）。
   - 成本：Pass A 很便宜（输出仅术语表/摘要）；Pass C 可用小模型或只对术语命中行做检查。

3. **上下文感知分块（context-aware chunking）**
   - 按**场景/句群**切，不按固定字数切；每块 10–20 条字幕，保留 1–2 条前后重叠。
   - 每块带：前情摘要（3–5 句）、角色表、术语表、说话人、游戏场景（战斗/剧情/闲聊）。
   - 跨块维护滚动术语表；新术语先进入「待确认」，人工确认后再全局生效。
   - 对 3 h VOD，约 100–300 个翻译请求；用 Batch API（50% off）比逐条调用便宜且稳定。

**自动 QA 建议：**

- 术语一致性：用别名/正则表检查每个术语是否只用了一个译名；统计违规行。
- 漏译/增译：对齐源/目标行数、字符数比例；异常短/长为可疑。
- 字幕可读性：CPS、每行字数、行数、标点开头/结尾。
- 人工抽检：每 10 分钟抽 20–30 条，按「术语、语义、语气、可读性」1–5 分。

### 4.3 字幕长度与时间约束

**简体中文（目标）——Netflix 简体中文 Timed Text Style Guide：**

- **每行最多 16 个字符**（SDH 可到 **18**）。
- **每条最多 2 行**；描述性字幕可占第 3 行，屏幕文字可占 3 行。
- **阅读速度 9 CPS**（成人；儿童 7 CPS）；SDH 成人 **11**、儿童 **9**。
- **标点**：句中和句末的逗号/句号用**一个空格**替代；问句用全角「？」，感叹用全角「！」；省略号用 U+2026「…」，不用 U+22EF「⋯」；停顿 ≥2 秒用省略号。
- 官方摘录**没有给出最短/最长显示时长**；第三方汇总常写「最短 5/6 秒、最长 7 秒」，但未在官方页确认，按经验值使用并标注为未证实。

**日语（源）——Netflix 日语 Timed Text Style Guide：**

- 横排每行 **13 个全角字符**（竖排 11）；半角字符计 0.5。
- 每条最多 **2 行**。
- 阅读速度 **4 字符/秒**。
- 单条最短 **500 ms**；未给最长时长。

**工程目标（建议）：**

- 简体中文字幕：**14–16 字/行、最多 2 行、≤9 CPS**；每条 1–7 秒；相邻条至少 2 帧间隙。
- 翻译变长时：优先延长到后续静音（最多 7 秒）；仍超长则**拆分字幕条**，不要加速视频。
- 每行避免以标点开头；人名/术语不拆开；必要时手动换行，不要依赖播放器自动折行。
- 用「字符数 ÷ 显示时长 ≤ 9」做硬校验；超标的条必须改写或拆分。

### 4.4 SRT vs ASS

| 维度 | SRT | ASS |
|---|---|---|
| 内容 | 纯文本 + 起止时间 | 文本 + 样式、位置、字体、颜色、轮廓、动画、卡拉 OK |
| 兼容性 | 极广（播放器、YouTube、剪辑软件） | 较广，但依赖 libass/播放器；不如 SRT 通用 |
| 样式控制 | 无 | 强：九宫格对齐、坐标、旋转、剪切、矢量图形 |
| 字体 | 由播放器决定 | 可指定字体/字号/缩放/字距；配合 `fontsdir` |
| 适合 | 主交付、存档、审校 diff | 烧录、样式化发布、特效字幕 |
| 工具 | pysubs2、FFmpeg | pysubs2、Aegisub、FFmpeg/libass |

- **pysubs2** 支持 SubRip (SRT)、SubStation Alpha (ASS)、WebVTT；内部模型以 ASS 为中心；支持 `shift(s=...)` 等时间操作，Python 3.12+。格式转换可能丢失 ASS 样式，官方没有完整的保真矩阵。
- **FFmpeg `subtitles` filter** 用 libass 渲染；本机 `ffmpeg -h filter=subtitles` 确认支持 `filename`、`original_size`、`fontsdir`、`alpha`、`charenc`、`stream_index`、`force_style`、`wrap_unicode`。
- **建议**：以 SRT 作为**规范交付**（易 diff、易审校、兼容性好）；另生成一份带样式的 ASS 用于烧录/发布。两者从同一 cue 模型生成，避免手工维护两份。

烧录示例：

```bash
# ASS 烧录（libass；字体目录按实际修改）
ffmpeg -i input.mp4 -vf "subtitles=sub.ass:fontsdir=fonts" -c:a copy output.mp4

# SRT 烧录并强制中文字体/字号/换行
ffmpeg -i input.mp4 -vf "subtitles=sub.srt:force_style='FontName=Noto Sans CJK SC,FontSize=20':wrap_unicode=true" -c:a copy output.mp4
```

### 4.5 对齐与重定时工具

- **ASR 词级时间戳是首选**：ElevenLabs、AssemblyAI、Deepgram、Speechmatics、Azure、Google Chirp 3、Groq 都能给词级；OpenAI 只有弃用的 `whisper-1` 能给词级。
- **不要为了时间戳引入本地 WhisperX**：本地对齐模型违反本次约束；选一个带词级时间戳的 ASR 更简单。若只有段级时间戳，可按字符数比例分配词时间，但精度较差。
- **pysubs2**：用 `SSAFile.shift(s=...)` 做整体平移；用 `transform`/逐条修改做局部重定时；CLI 也支持批量平移。
- **FFmpeg**：`subtitles` filter 负责渲染/烧录；`-itsoffset` 可做全局偏移；`setpts` 用于视频变速后的整体对齐。cue 级重定时仍建议在 pysubs2 里做。
- **重定时规则**：
  1. 以 ASR 词时间戳为锚点，按标点/停顿切句；
  2. 计算译文所需时长 = 字符数 ÷ 9 CPS；
  3. 若原文时长足够，保持原起止；不足则向后延伸到静音，最多 7 秒；
  4. 仍不足则拆分字幕条，或压缩译文（不改变语义）；
  5. 检查重叠、间隙、每行字数、CPS；
  6. 输出 SRT + ASS，抽检 10%。

### 4.6 翻译成本估算（3 h VOD）

假设：日语转写 4–6 万字，输入约 3–5 万 token，输出中文约 2.5–4 万 token；两遍流程按 1.5–2× 输入/输出估算。**这是估算，不是实测**；Claude 新 tokenizer 可能再高约 30%。

| 模型 | 单遍估算 | 两遍估算 | 备注 |
|---|---:|---:|---|
| Claude Haiku 5.5 | $0.02–0.04 | $0.03–0.06 | 最便宜；质量待测 |
| Claude Sonnet 5.5 | $0.3–0.6 | $0.6–1.1 | 质量档首选 |
| GPT-6-luna | $0.02–0.04 | $0.03–0.06 | 成本档 |
| GPT-6.2-sol | $0.3–0.6 | $0.6–1.1 | 质量档 |
| Gemini 3.6 Flash | $0.1–0.2 | $0.2–0.4 | 2027 年起涨价 |
| Gemini 3.1 Flash-Lite | $0.04–0.08 | $0.08–0.15 | 低成本档 |

- Batch API 全部 50% off；术语表/系统提示可用缓存，进一步降低重复输入成本。
- 翻译成本相对 ASR 很小；不要为了省几美分牺牲术语一致性。**质量档（Sonnet 5.5 / GPT-6.2-sol）在 3 h VOD 上通常 <$1.1，值得先用。**

**本节来源：**

- Claude 定价：https://platform.claude.com/docs/en/about-claude/pricing
- OpenAI 定价：https://developers.openai.com/api/docs/pricing
- Gemini 定价：https://aistudio.google.com/docs/pricing
- Netflix 简体中文样式指南：https://partnerhelp.netflixstudios.com/hc/en-us/articles/215986007-Chinese-Simplified-Timed-Text-Style-Guide
- Netflix 日语样式指南：https://partnerhelp.netflixstudios.com/hc/en-us/articles/215767517-Japanese-Timed-Text-Style-Guide
- pysubs2：https://pysubs2.readthedocs.io/en/latest/
- FFmpeg subtitles filter：https://ffmpeg.org/ffmpeg-filters.html#subtitles
- Aegisub ASS 标签：https://aegisub.org/docs/latest/ass_tags/
- subtrans 两遍流程：https://github.com/lepinkainen/subtrans
- LLM-Subtrans 术语表：https://github.com/machinewrapped/llm-subtrans
- Alconost 字幕基准：https://www.opcnew.com/en/translategemma-12b-subtitle-translation-benchmark-chinese-bug-zh

---

## 5. 成本与时间预算（3 小时 VOD）

### 5.1 ASR 成本

| 方案 | 单价 | 3 h 成本 | 备注 |
|---|---:|---:|---|
| Groq whisper-large-v3-turbo | $0.04/h | **$0.12** | 无 diarization；Batch 半价；受 2 h 音频/h 限流 |
| Groq whisper-large-v3 | $0.111/h | **$0.333** | 无 diarization；Batch 半价 |
| OpenAI gpt-transcribe | $0.0045/min | **$0.81** | 无时间戳/diarization；25 MB 分片 |
| OpenAI whisper-1 | $0.006/min | **$1.08** | 有时间戳；2027-02-26 弃用 |
| Deepgram Nova-3 | $0.0043/min | **$0.774** | diarization 含；2 GB；异步 |
| AssemblyAI STT-3.7 + diarization | $0.23/h | **$0.69** | 5 GB/10 h；30 人 |
| AssemblyAI Universal-2 + diarization | $0.17/h | **$0.51** | 旧模型；日语数字来自 Specific Labs |
| Azure Batch | $0.18/h | **$0.54** | 35 人；240 min/文件；队列慢 |
| Azure Fast | $0.36/h | **$1.08** | 同步；文件限制更短 |
| Azure MAI-Transcribe-2（促销） | $0.10/h | **$0.30** | 至 2026-12-31；列表价 $0.54/h |
| Google Chirp 3 标准 | $0.016/min | **$2.88** | 20 min/文件（带词时间戳） |
| Google Dynamic Batch | $0.003/min | **$0.54** | Chirp 3 适用性未明确 |
| ElevenLabs Scribe v3 | $0.20/h | **$0.60** | 15 h/5 GB；32 人 |
| Speechmatics Melia-1 | $0.24/h | **$0.72** | <1 GB 直传；diarization 含 |
| Speechmatics Enhanced | $0.75/h | **$2.25** | 日语证据较强（厂商） |

**推荐组合（3 h）：** ElevenLabs Scribe v3 **$0.60** 或 AssemblyAI STT-3.7 + diarization **$0.69**；加翻译后通常 <$2/VOD。

### 5.2 翻译成本

见 4.6 节。结论：质量档 Claude Sonnet 5.5 两遍约 **$0.6–1.1**；成本档 Haiku 5.5 / GPT-6-luna 约 **$0.03–0.06**；Gemini 3.6 Flash 约 **$0.2–0.4**。Batch 再半价。**翻译不是成本瓶颈，ASR 和人工校对才是。**

### 5.3 时间预算

| 方案 | 处理时间 | 依据 |
|---|---|---|
| AssemblyAI | 3 h 音频约 **2–5 min** + 队列 | 厂商示例：501 min 音频 300 s 完成；RTF 0.008× |
| Deepgram | 未公布；异步 callback，通常分钟级 | 官方未给 turnaround；需实测 |
| ElevenLabs | 未公布；异步 webhook，通常分钟级 | 官方未给 turnaround；需实测 |
| Speechmatics | 未公布；异步 batch，通常分钟级 | 官方未给 turnaround；需实测 |
| Azure Batch | 启动最长 30 min；完成最长 24 h；p90 <6 h；约 5× 实时 | 3 h 音频约 36 min 处理 + 排队 |
| Google Chirp 3 | 9–12 个 20 min 分片 + BatchRecognize；未公布 turnaround | 受 20 min/片限制 |
| Groq | 3 h 音频至少 **1.5 h 墙钟**（7,200 s/h 配额）；Batch 24 h–7 d | 限流页 |
| OpenAI | 4 个 25 MB 分片，同步；速度未公布；无时间戳 | 需实测 |

- **交互式/近实时**：AssemblyAI、ElevenLabs、Deepgram、Speechmatics 更合适。
- **隔夜批处理**：Azure Batch 最便宜，但队列不可控。
- **最快出结果**：Groq turbo 单请求很快，但 3 h 会被小时配额卡住；适合短片段或 Batch。
- **不要用**：OpenAI `gpt-transcribe`（无时间戳）、Google Chirp 3（20 min 分片 + 高单价）作为 3 h 主链路。

### 5.4 API 限额与失败模式

- **OpenAI**：25 MB/文件；音频 Batch 不支持；时间戳模型弃用；同步调用超时/重试需自己处理。
- **Groq**：25/100 MB；直传 25 MB；7,200 音频秒/h、28,800/天；无 diarization；Batch 24 h–7 d。
- **Deepgram**：2 GB；无时长上限；同步 >10 min 可能 504；用 callback；日语输出空格问题。
- **AssemblyAI**：5 GB/10 h；30 人；异步队列；`utterances` 依赖 diarization。
- **Azure**：1 GB；含 diarization 240 min/文件；仅单声道；每区域同时一个作业；Blob 配置。
- **Google**：Chirp 3 带词时间戳 20 min/文件；GCS；日语 diarization 仅 us/eu；区域/配额限制。
- **ElevenLabs**：5 GB/15 h；32 人；异步 webhook；并发按套餐（Free 8、Pro 40、Scale 60）。
- **Speechmatics**：<1 GB 直传；无公布最大时长；7 天保留；diarization 10–50% 开销。

**本节来源：**

- 同 1.5 与 4.6 的官方定价/限额链接。
- AssemblyAI turnaround：https://assemblyai.com/docs/faq/how-long-does-it-take-to-transcribe-a-file
- Azure batch 行为/队列：https://learn.microsoft.com/en-us/azure/ai-services/speech-service/batch-transcription
- Groq 限流：https://console.groq.com/docs/rate-limits

---

## 6. 基于付费 API 的初步建议与待实测项

### 6.1 建议的 MVP 栈

| 层 | 建议 | 备选 | 说明 |
|---|---|---|---|
| **ASR** | **ElevenLabs Scribe v3**（$0.20/h；15 h/5 GB；词/字符时间戳；32 人 diarization） | **AssemblyAI STT-3.7 + diarization**（$0.23/h；10 h；30 人）；**Deepgram Nova-3**（$0.258/h；异步 callback） | 先用 ElevenLabs 跑通；AssemblyAI 做成本/吞吐对照；Deepgram 做第三备选 |
| **翻译** | **Claude Sonnet 5.5**（$2/$10） | **Claude Haiku 5.5**（$0.10/$0.50）成本档；**GPT-6.2-sol**、**Gemini 3.6 Flash** 对照 | 无 JA→ZH 基准；用 200–300 条真实字幕评测后再定 |
| **字幕** | **pysubs2** 生成 SRT + ASS；**FFmpeg/libass** 烧录 | Aegisub 人工校对 | 简体中文 16 字/行、2 行、9 CPS；日语源 13 字/4 CPS 仅作参考 |
| **VAD** | API 侧分段 + ffmpeg `silencedetect` 分片 | Silero 本地 VAD（需用户确认） | Silero 是本地模型推理，默认不启用 |
| **Diarization** | 可选，输出 speaker 元数据 | 人工抽检校正 | 不当作 source separation；角色语音/BGM 会干扰 |
| **编排** | Python 3.12/3.13 + uv；ffmpeg 8.0.1；本机 4060 8 GB 只做解码/切片/渲染 | — | 模型推理全部走 API |

### 6.2 本机（4060 8 GB）的角色

- **模型推理不再由本机承担**；8 GB VRAM 不再是可行性约束。本机负责：
  - ffmpeg 解码、抽音轨、16 kHz 单声道转码、分片、静音检测；
  - 字幕渲染/烧录（libass）；
  - API 客户端、重试、缓存、成本统计；
  - 人工校对界面/脚本。
- 如果未来允许本地预处理（Silero VAD、Demucs），再单独评估显存和时间；当前不纳入主链路。

### 6.3 必须在本机实测的项目

1. **构建 30–60 分钟真实 VOD 金标**
   - 选一段包含：流主说话、角色语音、BGM、战斗音效、重叠说话。
   - 人工转写日语（或双人复核），标注说话人（流主/角色/BGM/未知）与时间戳。
   - 计算 CER（NFKC、去标点/空白）、术语准确率、时间戳漂移。

2. **ASR bake-off**
   - 至少对比：ElevenLabs Scribe v3、AssemblyAI STT-3.7 + diarization、Deepgram Nova-3；有余力加 Speechmatics Melia-1、Azure MAI-Transcribe-2。
   - 指标：CER、时间戳与金标偏差（词边界/段边界）、diarization 流主纯度、3 h 成本、墙钟时间、失败/重试率。
   - 特别关注：BGM 段是否产生幻觉字幕；角色语音是否被误归流主；分片边界是否重复/漏词。

3. **Diarization 专项**
   - 10 分钟片段：流主 + 1–2 个角色语音 + BGM；统计流主 turn 的召回/误判、角色被当成额外说话人的比例。
   - 测试已知说话人注册（Speechmatics 5–30 s；OpenAI 2–10 s；ElevenLabs `infer_speaker_names`）。
   - 结论应是「是否值得保留 diarization」，而不是「DER 多少」。

4. **翻译评测**
   - 200–300 条真实字幕，覆盖角色名、技能名、口语、吐槽、游戏术语。
   - 对比：Claude Sonnet 5.5、Claude Haiku 5.5、GPT-6.2-sol、Gemini 3.6 Flash；单遍 vs 两遍+术语表。
   - 指标：术语一致率、漏译/增译、语义 1–5 分、语气 1–5 分、CPS/行数超标率。
   - 人工盲评，至少两人；不要只看 BLEU/chrF。

5. **端到端 3 h VOD**
   - 记录：上传/分片、ASR、翻译、字幕生成、烧录各阶段耗时与费用；失败重试；API 限流。
   - 验证：3 h 单文件 vs 分片的时间戳拼接；字幕总条数、CPS 超标率、人工修正分钟数。
   - 成本目标：**<$2/VOD**；时间目标：**<30 min**（不含人工校对）。

6. **API 合同风险**
   - 复核当前模型名/价格/限额；OpenAI 时间戳模型 **2027-02-26** 关停；Gemini 3.6 Flash **2027-01-01** 涨价；ElevenLabs v3 是新模型，限额可能调整。
   - 核对数据保留/训练使用政策；Speechmatics 明确 7 天保留，其他家未逐一核实。
   - 为 ASR/翻译各留一个可切换的备选，避免单点。

### 6.4 最大的不确定性

1. **没有公开的「日语 VTuber 游戏直播」ASR 基准。** 现有数字来自朗读（FLEURS/JSUT）、广播（ReazonSpeech）、会议（AMI/DIHARD）或通用对话（Specific Labs/DAI）；BGM、角色语音、重叠说话会把 CER 和 diarization 都拉差。**厂商排名不能直接迁移。**
2. **日语 diarization DER 全部未公布。** 没有任何一家给出日语游戏音频的说话人分离指标；只能实测。
3. **OpenAI 的时间戳能力正在退场。** 当前 `gpt-transcribe` 无时间戳/diarization；`whisper-1`、`gpt-4o-transcribe-diarize` 2027-02-26 关停。不要把 OpenAI 作为字幕时间轴的单点依赖。
4. **翻译质量无 JA→ZH 字幕基准。** Alconost 是 EN→ZH，不是 JA→ZH；实践者工具没有受控对比。必须自建评测。
5. **价格/模型版本变化快。** 本文价格是 2026-12-01 快照；Gemini 3.6 Flash 下月涨价，Azure MAI 促销 2026-12-31 结束。采购前复核。

### 6.5 一句话结论

**用 ElevenLabs Scribe v3 做 3 h 单文件转写与时间戳，AssemblyAI STT-3.7 做低成本/异步备选；翻译用 Claude Sonnet 5.5 做质量档、Haiku 5.5 做成本档；字幕用 pysubs2 生成 SRT+ASS、FFmpeg/libass 烧录；VAD 交给 API，Silero 仅作为需确认的可选本地预处理。** 最大的未知是真实 VTuber 游戏音频上的日语准确率与 diarization，必须用 30–60 分钟金标实测后才能定稿。

---

调研日期：2026-12-01
