# 国内厂商日语→简体中文字幕翻译 API 调研

> **调研日期：2026-12-01。** 仅评估中国大陆厂商的付费 API，不考虑本地部署模型。价格、模型名、限额均以当日官方页面为准；API 价格和模型版本变化快，采购前请在控制台复核。文中区分「官方文档」「厂商声称」「第三方评测」「按单价估算」，没有证据的地方明确写「未找到」。

---

## 0. 结论摘要

- **首选（推荐架构）：阿里云百炼 Qwen-MT Flash 主译 + 智谱 GLM-5.3-Flash 做上下文/语气/术语审校。** Qwen-MT 是专用翻译模型，官方明确支持日语与简体中文、原生 `terms` 术语干预、明确不用于模型训练，价格约 ¥0.7/¥1.95 每百万 token；但第三方评测指出它偏直译、连续对话时不善结合上下文调整语气，因此第二遍用 1M 上下文的 GLM 做审校，正好补齐「语气、情绪、上下文」。
- **单供应商备选：智谱 GLM-5.3-Flash。** 1M 上下文、`json_object` 结构化输出、官方翻译 Agent 支持 `ja → zh-CN` 与 `glossary` 术语表、隐私政策默认不将数据用于训练；3 小时直播成本仍低于 ¥1。
- **最低成本备选：DeepSeek V4 Flash。** 1M 上下文、JSON 模式、价格最低；但官方隐私政策允许在加密/去标识化后把 API 输入输出用于训练（除非另有书面约定），且官方未声明日语支持。适合非敏感内容的成本对照，不适合作为唯一生产链路。
- **传统机器翻译（百度、腾讯云 TMT、讯飞 xftrans、火山翻译）：不建议作为主链路。** 它们句级翻译、风格控制弱，术语库可以硬约束但容易牺牲流畅度；可作为「术语强制一致」的基线或成本对照。
- **最大风险：没有公开的日中字幕翻译基准。** 现有证据要么是厂商自测（语言对不细分），要么是英→中/中→英；Qwen-MT 的第三方评测还指出其中文口语/语境弱。因此本报告的推荐是「先缩小候选」，最终必须用真实 VTuber VOD 做 200–300 条字幕的盲测。

---

## 1. 调研口径与成本假设

- **目标场景**：2–4 小时日语 VTuber 游戏直播 VOD，转写后翻译为简体中文字幕；需要保留语气/情绪、角色名/技能名一致、结合上下文。
- **3 小时直播的字符量**：按需求给定 2–4 万日文字符。本文成本估算取 **3 万字符** 作为中位，输入 token 按 2–5 万、输出 token 按 2–4 万估算（日语/中文在不同 tokenizer 下约 0.6–1.2 token/字符；这是估算，不是实测）。
- **两遍流程**：按 1.5–2 倍 token 估算；所有价格均为「官方单价 × 估算 token」的算术结果，不含重试、税费、网络和人工。
- **「支持日中」分三档**：
  1. **明确语向**：官方文档直接写出 `ja → zh` / `Japanese → Simplified Chinese`；
  2. **语种级支持**：官方列出日语和简体中文，并称支持互译，但没有单独列该语向；
  3. **未声明**：官方只称多语言，没有语种列表或该语向说明。

---

## 2. 对比表

### 2.1 专用翻译模型 / 机器翻译 API

| 产品 | 日中支持 | 术语干预 | 结构化输出 | 上下文 / 单请求 | 价格（官方） | 质量证据 | 开通门槛 | 数据训练 |
|---|---|---|---|---|---|---|---|---|
| **阿里云百炼 Qwen-MT Flash / Plus** | **明确**：官方 92 语言列表同时含 Japanese (`ja`) 与 Simplified Chinese (`zh`) | 原生 `terms`（source/target），官方称「引导」而非硬替换；无公开条数上限；计入 8K 输入 | **不支持**结构化输出 | 总上下文 16,384；最大输入 8,192；最大输出 8,192；单轮 user，无 system/历史 | Flash **¥0.7 / ¥1.95** 每百万 token（输入/输出）；Plus ¥1.8 / ¥5.4 | 厂商：WMT24 多语言任务、10 语言人工盲测合格率 92%、优良率 >80%，称适合实时字幕；第三方：偏直译、口语/语境弱；无公开日中专项分数 | 阿里云实名认证后开通百炼；新用户每模型约 100 万 token 免费 90 天 | **明确不用于模型训练**；会存储调用数据（期限见服务协议） |
| **火山方舟 Doubao-Seed-Translation** | **语种级**：官方称 28 种语言互译，含中、英、日、韩；未单独列日中 | **未见官方术语表**；只有通用「专业语境」宣传 | **不支持**（模型列表标注无结构化输出） | 上下文 4K；最大输入 1K；最大输出 3K；无多轮 | 在线 **¥1.2 / ¥3.6** 每百万 token；批量推理五折 ¥0.6 / ¥1.8 | 厂商：通用多语言「超越或持平 GPT-4o / Gemini-2.5-Pro」；无公开日中分数 | 火山引擎实名认证；方舟控制台开通模型并接受协议 | 默认不用于训练，除非单独同意（数据授权协议/协作奖励计划） |
| **火山翻译（传统 MT）** | **语种级**：语言支持页含 `ja` 与 `zh`（简体），称大部分语种全向互译 | 术语库官方明确「只支持中、英、日三语互译」，文本翻译 API 可用 | 仅 JSON 响应，无 schema | 计费按字符；单请求上限见 API 文档（计费页未列） | 每月前 **200 万字符免费**，超出 **¥49/百万字符** | 未找到公开日中评测 | 实名认证 + 控制台申请开通 + 销售签约 | 平台条款；未在计费页明确训练用途 |
| **百度通用文本翻译** | **明确**：日语属 28 个常用语种，`jp → zh`；企业认证支持 200+ 语言 | 自定义术语库；个人/企业认证可用；`action=1` 启用；官方称「比较术语而非直接替换」，差异过大可能出错 | 仅 JSON 响应，无 schema | 未认证 1,000 字符/请求；个人/企业 6,000 字符/请求；QPS 1/10/100 | 未认证 5 万字符/月免费；个人 100 万/月；企业 200 万/月；超出 **¥49/百万字符** | 未找到公开日中评测 | 未认证可试用；术语库需个人/企业认证 | 服务协议称可能监控 API 使用以改善服务；无「不用于训练」承诺；用户协议对非个人信息权利宽泛 |
| **百度大模型文本翻译** | **明确**：文档写 `from: jp`、`to: zh`（简体）；支持 200 语言 | `termIds` 最多 10 个术语库；较早的库优先 | JSON 分段响应；无 schema/结构化生成 | 单次最大 6,000 字符（文档同时写「字节」，存在不一致）；无跨请求上下文 | 按量 **¥49/百万字符**；预付 1000 万字符 ¥450 起；个人/企业各 100/200 万字符试用 | 官方产品页称「精准地道、告别传统机翻生硬」；未给日语专项数据 | 个人/企业实名认证 | 同百度翻译平台条款；未明确不训练 |
| **腾讯云机器翻译 TMT** | **语种级**：官方称 18 语种，页面列出 15 个（含日语、中文），称互译；未单列 `ja → zh` | `TermRepoID` 术语库；控制台按源/目标语向创建；官方未列全部语向，需用 `FetchRepoLangPair` 确认 | JSON 响应；无 schema | 官方 PDF：单次最多 **2,000 字符**；社区 SDK 注释已出现 6,000 字符，需实测 | 文本翻译 **¥58/百万字符**（月量 <1 亿）；≥1 亿 ¥50；无文本免费额度 | 未找到公开日中评测 | 腾讯云实名认证（个人/企业）；后付费需手动开通 | DPSA 称按客户指示处理、保留至目的所需；**未明确承诺不用于训练** |
| **腾讯混元翻译** | **模型级**：`hunyuan-translation-lite` 明确支持简体中文、繁体中文、粤语、日语互译；标准版列日语/中文 | 官方模型页**未见**术语表参数；开源 Hy-MT 系列支持 Prompt 术语干预，但不等同托管 API | 官方模型页未列 JSON/结构化输出 | 最大输入 4K token；最大输出 4K token | `hunyuan-translation` **¥1.2 / ¥3.6**；lite **¥1 / ¥3** 每百万 token；送 100 万 token | 厂商：Hy-MT3（开源，102 语种）称游戏本地化/技能名改善、误译降 43%；但**无托管的 Hy-MT3 API**，TokenHub 仍是 Hy-MT2 系列；无公开日中分数 | 腾讯云实名认证；开通服务并启用后付费 | 同腾讯云 DPSA；未明确承诺不训练 |
| **讯飞机器翻译 xftrans** | **语种级**：产品称 70+ 语种与中文互译，含日语；API 语言表列 `ja`，中文示例用 `cn` | `header.res_id` 个性化术语资源；格式「原文\|译文」，一个资源多条；无公开条数上限 | JSON 响应；无 schema | 单次文本 0–5,000 字符（文档对是否含 5,000 有矛盾）；无跨请求上下文 | **¥0.45/万字符**（约 ¥45/百万字符）；新用户 200 万字符免费 | 未找到公开日中评测；官方仅称「效果更优质」「已在讯飞翻译机应用」 | 实名认证 + 创建应用拿 APPID/APIKey/APISecret | 星火协议：加密/去标识化后可将输入输出用于「产品及服务优化」；可邮件/反馈拒绝 |

### 2.2 通用大模型（可做字幕翻译）

| 模型 | 日中支持 | 术语干预 | JSON / 结构化输出 | 上下文 | 价格（官方） | 质量证据 | 开通门槛 | 数据训练 |
|---|---|---|---|---|---|---|---|---|
| **DeepSeek V4 Flash**（`deepseek-flash`） | **未声明**：API 文档/模型卡未列语种；第三方指南称日语为 Tier 2「良好」，非官方 | 只能 Prompt 注入，无原生术语表 | `response_format={"type":"json_object"}`；**无 JSON Schema 强约束** | 1,048,576 token 上下文；最大输出 393,216 | 错峰 **$0.15 / $0.60**；高峰 **$0.30 / $1.20** 每百万 token（输入/输出）；缓存输入更低 | 无官方日中止评；第三方个人博客称敬语处理尚可但长输出可能改语体；Alconost 英→中/英→日等 6 语言对字幕基准 TQI 0.5946 | 注册后实名认证；在线充值需实名；余额为零返回 402 | **可能用于训练**：加密/去标识化后可用于开发、训练、评估；除非另有书面约定；无自助开关；网络日志至少 6 个月 |
| **DeepSeek V4 Pro**（`deepseek-v4-pro`） | 同上 | 同上 | 同上 | 同上 | 错峰 **$0.66 / $1.98**；高峰 **$1.32 / $3.96** | 同上 | 同上 | 同上 |
| **智谱 GLM-5.3-Flash** | **翻译 Agent 明确** `ja → zh-CN`；通用 GLM 未列语种 | 翻译 Agent `glossary`（file_id）；通用模型可 Prompt 注入；无公开条数上限 | `json_object`；无 `json_schema`；Agent 返回 JSON | 1M 上下文 | **¥0.8 / ¥2.8** 每百万 token；翻译 Agent **¥20/百万 token**（整个工作流 token） | 未找到公开日中止评；官方仅称「高质量」 | 调用 API 不强制实名；充值/对公打款需实名或企业认证 | 官方隐私政策：未经单独同意，原则上不用于模型训练/优化；保留最短必要期限；无固定 API 保留期 |
| **智谱 GLM-5.3** | 同上 | 同上 | 同上 | 1M 上下文 | **¥8 / ¥28** 每百万 token | 同上 | 同上 | 同上 |
| **豆包大模型 1.8**（`doubao-seed-1-8-251228`） | **未声明**：官方模型页未列语种 | 只能 Prompt 注入；无原生术语表 | **支持结构化输出**；函数调用有 strict 模式 | 256K；最大输入 224K；最大输出 64K | **¥0.8** 输入；输出 **¥2**（≤0.2K）/ **¥8**（>0.2K）每百万 token；缓存 ¥0.16；批量五折 | 未找到公开日中止评 | 火山引擎实名认证；方舟开通模型 | 默认不用于训练，除非单独同意（同豆包服务协议） |
| **讯飞星火 X2.6**（`spark-x2.6`） | **未声明**：官方文档未列语种；通用 LLM 能力 | 只能 Prompt 注入 | HTTP 文档支持 `response_format={"type":"json_object"}`；X2.6 MaaS 文档未列结构化输出 | 1M 上下文；最大输出未公布 | 限时 6 折 **¥0.9 / ¥3.6**；缓存 ¥0.08 每百万 token；10 亿 token 免费（31 天） | 未找到公开日中止评 | 实名认证 + APPID | 星火协议：加密/去标识化后可用于服务优化；可反馈拒绝 |

> **表注**：
> - Qwen-MT-Uni 虽然支持多语种、1M 上下文和最多 100 组术语，但官方文档中**日语只列英语为目标**，不承诺日中直译，因此本报告不把它列入日中候选。来源：[Qwen-MT-Uni API](https://help.aliyun.com/zh/model-studio/qwen-mt-uni-api)。
> - `deepseek-chat` 已不在当前模型列表；旧 ID `deepseek-v4-flash` / `deepseek-v4-flash-vision-exp` 仍可用，但请求会路由到当前 Flash 后端。来源：[DeepSeek 模型列表](https://api-docs.deepseek.com/api/list-models)。
> - 价格单位：人民币（¥）或美元（$）；「每百万 token」均指 1M tokens。

### 2.3 3 小时直播成本估算（3 万日文字符，单遍 / 两遍）

| 方案 | 单遍估算 | 两遍估算 | 说明 |
|---|---:|---:|---|
| Qwen-MT Flash | **¥0.04–0.10** | **¥0.07–0.18** | 按 2–4 万输入/输出 token 与 ¥0.7/¥1.95 估算 |
| Qwen-MT Plus | ¥0.11–0.30 | ¥0.20–0.55 | ¥1.8/¥5.4 |
| GLM-5.3-Flash | ¥0.06–0.17 | ¥0.11–0.31 | ¥0.8/¥2.8 |
| GLM-5.3 | ¥0.6–1.6 | ¥1.1–3.0 | ¥8/¥28；质量档 |
| GLM 翻译 Agent | ¥1–3 | — | ¥20/百万 token，按工作流总 token 计 |
| DeepSeek V4 Flash | $0.015–0.04（约 ¥0.11–0.29） | 约 ¥0.2–0.6 | 错峰价；高峰翻倍 |
| DeepSeek V4 Pro | $0.05–0.13（约 ¥0.36–0.95） | 约 ¥0.7–1.9 | 错峰价；高峰翻倍 |
| 豆包 1.8 | ¥0.10–0.35 | ¥0.2–0.7 | 输出超过 0.2K 时按 ¥8/M 计 |
| Doubao-Seed-Translation | ¥0.10–0.25 | ¥0.2–0.5 | ¥1.2/¥3.6；批量五折 |
| 腾讯混元翻译 | ¥0.10–0.25 | ¥0.2–0.5 | ¥1.2/¥3.6；lite 更低 |
| 讯飞星火 X2.6 | ¥0.10–0.25 | ¥0.2–0.5 | 限时 6 折价 |
| 火山翻译（传统） | ¥1.0–1.5 | — | ¥49/M 字符；每月 2M 字符免费，首场可能为 0 |
| 百度通用/大模型翻译 | ¥1.0–1.5 | — | ¥49/M 字符 |
| 腾讯云 TMT | ¥1.2–1.8 | — | ¥58/M 字符 |
| 讯飞 xftrans | ¥0.9–1.4 | — | ¥45/M 字符；200 万字符免费 |

> 结论：**成本不是选型瓶颈。** 所有方案 3 小时成本都在几元人民币以内；传统 MT 与 LLM 的差距也只有 1–2 元。不要为省几毛钱牺牲术语一致性和语气。

---

## 3. 逐家分析

### 3.1 DeepSeek API

**1）是否明确支持日语→简体中文**
- 官方 API 文档与模型卡**没有列出支持语种**；模型卡只说明文本模态、1M 上下文、MIT 许可，未给日语/中文语言表：[DeepSeek V4 模型卡](https://fe-static.deepseek.com/chat/transparency/deepseek-V4-model-card-EN.pdf)。
- 第三方语言实测指南称 DeepSeek 没有官方封闭语言列表，实测把日语放在 Tier 2「翻译质量良好」，并称敬语处理得当、长输出可能改变语体：[deepseek.wang（第三方）](https://deepseek.wang/guides/deepseek-languages)。**这不是官方声明，不能当作保证。**
- 结论：**未明确声明**；必须用真实日文字幕实测。

**2）术语表 / 术语干预**
- 无原生术语表参数；只能在 system/user prompt 中注入术语表，或用 few-shot 示例。官方 JSON 指南只讲输出格式，不讲术语：[JSON Output](https://api-docs.deepseek.com/guides/json_mode)。
- 对角色名/技能名统一，需要自己实现「术语表 + 自动校验 + 重试」，一致性由 Prompt 和校验保证，不是 API 保证。

**3）结构化输出（JSON）**
- 支持 `response_format={"type":"json_object"}`，官方称返回「valid JSON strings」；需要在 prompt 里写 `json` 并给示例；**没有 JSON Schema 强约束**，也没有字段/类型保证：[JSON Output](https://api-docs.deepseek.com/guides/json_mode)。
- 适合让模型返回 `{translated_lines, terms_used, new_terms}`，但需要客户端校验和失败重试。

**4）上下文长度与分批**
- 当前模型 `deepseek-flash` / `deepseek-v4-pro`：上下文 **1,048,576 tokens**，最大输出 **393,216 tokens**：[模型列表](https://api-docs.deepseek.com/api/list-models)。
- 3 小时直播 2–5 万输入 token，整场或按场景分批都可行；长上下文足够放整场转写 + 术语表 + 角色设定。但一次性输出整场字幕容易变慢/漂移，建议按场景 10–20 条分批，带前后文摘要。

**5）价格**
- `deepseek-flash`：输入 **$0.15 / $0.30**（错峰/高峰）、输出 **$0.60 / $1.20** 每百万 token；缓存输入 $0.003/$0.006；高峰为周一至周五 01:00–04:00、06:00–10:00 UTC，中国法定假日除外：[官方定价](https://api-docs.deepseek.com/quick_start/pricing)。
- `deepseek-v4-pro`：输入 **$0.66 / $1.32**、输出 **$1.98 / $3.96**。
- 3h 成本约 **$0.015–0.04（Flash，错峰）**，两遍约 $0.03–0.08；人民币约 ¥0.1–0.6。即使全部按高峰价，也不到 ¥1。

**6）质量证据**
- 没有找到 DeepSeek 官方或独立机构的**日中翻译**评测。第三方个人博客只有小样本主观盲评（30 条左右），不足以定论。
- 可引用的间接证据是 Alconost 2026 字幕基准：DeepSeek v3.2 在英→中/英→日等 6 个语言对上的 TQI 为 **0.5946**，低于 Gemini 3.1 Flash-Lite 的 0.5981 和 TranslateGemma-12B 的 0.6335，高于 Claude Sonnet 4.6 的 0.5811；该基准**不含日中**，且 Japanese 被列为最难语言、自动指标会漏掉语义偏移：[Alconost 基准](https://alconost.com/en/blog/ai-subtitle-translation-benchmark)。
- 结论：**没有日中专项证据**，只能作为低成本对照。

**7）开通门槛**
- 注册开放平台后需**实名认证**（个人/企业），在线充值（支付宝/微信）要求实名；对公汇款仅企业用户；余额为零调用返回 402：[官方 FAQ](https://api-docs.deepseek.com/zh-cn/faq)（页面会跳转，镜像：[apifox](https://deepseek.apifox.cn/%E5%B8%B8%E8%A7%81%E9%97%AE%E9%A2%98-5904006m0)）。
- 需预充值，无免费 API 额度（官方未公布注册赠送）；网页版免费与 API 余额不互通。

**8）数据保留 / 训练**
- 官方隐私政策第七条明确：**「除与您另有书面约定外，在经安全加密技术处理和去标识化前提下，我们可能将通过开放平台提交的输入和输出用于开发、训练、评估及改进模型、算法、安全系统和相关技术。」**：[开放平台隐私政策](https://cdn.deepseek.com/policies/zh-CN/deepseek-open-platform-privacy-policy.html)。
- 没有 API 场景的自助「不训练」开关；只能通过书面协议另行约定。网络日志至少保留 6 个月（不是 API 内容保留期的承诺）。
- 对公开 VTuber 内容风险相对低，但如果处理未公开素材/付费内容，这是**硬伤**。

**小结**：便宜、长上下文、JSON 可用，适合做成本对照或非敏感内容；但官方未声明日中、术语靠 Prompt、数据可能训练，不建议作为唯一生产链路。

---

### 3.2 阿里云百炼 Qwen-MT

**1）是否明确支持日语→简体中文**
- 官方 Qwen-MT 文档的 92 语言列表同时包含 **Japanese (`ja`)** 与 **Simplified Chinese (`zh`)**；Plus/Flash 覆盖 92 语言，Lite 覆盖 31 语言：[Qwen-MT 机器翻译（英文）](https://help.aliyun.com/en/model-studio/machine-translation)。
- 文档没有单独列「ja→zh」方向，但明确两语种都在列表内并支持互译；可视为**明确支持**。
- 注意：Qwen-MT-Uni 的日语目标只列英语，**不适合日中直译**，不要混用：[Qwen-MT-Uni API](https://help.aliyun.com/zh/model-studio/qwen-mt-uni-api)。

**2）术语表 / 术语干预**
- `translation_options.terms` 传 `[{"source":"角色名","target":"统一译名"}]`，官方称用于「引导模型按术语表翻译」，保证准确性和一致性；**没有承诺硬替换**，也没有公开条数上限：[Qwen-MT 机器翻译](https://help.aliyun.com/zh/model-studio/machine-translation)。
- `tm_list` 可传原文/译文句对，作为翻译记忆引导措辞和风格；`domains` 可给领域提示，但**只支持英文**；这些内容都计入 8,192 输入 token 上限。
- 对角色名/技能名，建议只放「必须统一」的高频词，避免术语表挤占上下文；翻译后用正则/别名表做一致性校验。

**3）结构化输出（JSON）**
- **不支持**。官方 qwen-mt-flash / qwen-mt-plus 页面均把「结构化输出」标为不支持：[qwen-mt-flash](https://help.aliyun.com/zh/model-studio/qwen-mt-flash)、[qwen-mt-plus](https://help.aliyun.com/zh/model-studio/qwen-mt-plus)。
- 输出是纯文本译文，适合字幕行；如果流水线需要 JSON，需要自己解析编号行或用外层 LLM 包装。

**4）上下文长度与分批**
- 总上下文 **16,384 tokens**；最大输入 **8,192**；最大输出 **8,192**；每个请求只允许一条 user message，**不支持 system message 和对话历史**：[Qwen-MT 机器翻译（英文）](https://help.aliyun.com/en/model-studio/machine-translation)。
- 3 万字符的 3h 直播需要按场景切成约 20–40 个请求（每请求 1–2 千字符），术语表/tm_list/domain 都要算在 8K 内。
- 跨批次的上下文只能靠 `tm_list` 和滚动术语表；没有持久记忆。对于「结合上下文而不是逐句硬翻」，这是**结构性限制**，需要用第二遍 LLM 审校补足。

**5）价格**
- `qwen-mt-flash`：北京 **¥0.7 输入 / ¥1.95 输出** 每百万 token；新加坡 ¥1.174/¥3.596；法兰克福/弗吉尼亚同北京：[qwen-mt-flash](https://help.aliyun.com/zh/model-studio/qwen-mt-flash)。
- `qwen-mt-plus`：北京 **¥1.8 / ¥5.4**；新加坡 ¥18.055/¥54.09：[qwen-mt-plus](https://help.aliyun.com/zh/model-studio/qwen-mt-plus)。
- 3h 成本约 **¥0.04–0.10（Flash 单遍）**，两遍约 ¥0.07–0.18；即使加术语表/重试，也不到 ¥0.5。

**6）质量证据**
- 厂商：Qwen 官方博客称基于 Qwen3、支持 92 语言、WMT24 多语言任务上「显著优于同规模模型」（GPT-4.1-mini、Gemini-2.5-Flash、Qwen3-8B），并对 GPT-4.1/Gemini-2.5-Pro 达到「比肩」水平；官方还称 10 种核心语言人工盲测合格率 **92%**、优良率 **>80%**，适合实时字幕/直播翻译：[Qwen 官方博客](https://qwenlm.github.io/blog/qwen-mt/)、[凤凰科技转述](https://tech.ifeng.com/c/8lH83QlXhm5)。
- 第三方：CSDN 实测称日中翻译能保留「リファレンスガイド」这类半角片假名技术词、术语一致性较好：[CSDN 实测](https://adg.csdn.net/6a311aa1662f9a54cb7fd89d.html)。
- 反面：36 氪 AI 测评指出千问翻译「偏直译」，口语梗、网络流行语、文学修辞处理生硬，连续对话时不善结合上下文调整语气：[36 氪测评](https://www.36aidianping.com/note-detail/3568010593721709)。这正好命中本项目的「语气、情绪、上下文」要求。
- 没有找到独立机构的**日中视频字幕**评测；官方 92% 是 10 种核心语言的汇总人工盲测，不是日中专项。

**7）开通门槛**
- 开通百炼**需先完成阿里云实名认证**；新用户每个模型通常有 **100 万 token 免费额度**，有效期约 90 天，输入/输出共用：[新人免费额度](https://docs.bailian.console.aliyun.com/zh/model-studio/new-free-quota)。
- 额度用完后按量计费；可开启「额度用完即停」。

**8）数据保留 / 训练**
- 官方隐私说明明确：**「绝不会将您的数据用于模型训练」**；传输数据 AES-256 加密；百炼会存储模型与应用调用时产生的数据，具体期限见服务协议：[合规资质与隐私说明](https://help.aliyun.com/zh/model-studio/privacy-notice)。
- 这是本报告所有候选中**数据条款最明确、最有利于内容方**的一家。

**小结**：专用翻译 + 原生术语 + 不训练 + 极低成本，是最适合做「第一遍」的引擎；但 8K/单轮/无 system/无 JSON，语气和跨场景上下文弱，必须配第二遍审校。

---

### 3.3 智谱 GLM

**1）是否明确支持日语→简体中文**
- 官方「通用翻译 Agent」文档明确列出 **`ja` → `zh-CN`**，并支持自动检测源语言：[GLM 通用翻译 Agent](https://docs.bigmodel.cn/cn/guide/agents/translation)。
- 通用 GLM 模型（GLM-5.3/5.3-Flash/4.7 等）的模型页没有逐项列语种，但作为多语言 LLM 可通过 Prompt 翻译；如果走 Agent，语向是官方明确支持的。

**2）术语表 / 术语干预**
- 翻译 Agent 的 `glossary` 参数接受通过文件上传得到的 `file_id`；`suggestion` 可传术语映射和风格指导；官方**没有公布术语条数、文件大小上限**：[GLM 通用翻译 Agent](https://docs.bigmodel.cn/cn/guide/agents/translation)。
- 通用模型可以 Prompt 注入术语表；没有原生硬约束。对角色名/技能名，建议 Agent glossary + 翻译后校验。

**3）结构化输出（JSON）**
- 支持 `response_format={"type":"json_object"}`，需在 system message 中描述期望 JSON 结构；官方示例用 `glm-5.2`，**没有 `json_schema` 严格模式**，复杂场景可能影响回答自然性：[GLM 结构化输出](https://docs.bigmodel.cn/cn/guide/capabilities/struct-output)。
- 翻译 Agent 的非流式响应本身就是 JSON，含译文、完成状态、token 数；流式为 SSE。

**4）上下文长度与分批**
- GLM-5.3 / GLM-5.3-Flash：**1M 上下文**：[GLM 定价](https://docs.bigmodel.cn/cn/guide/start/pricing)。
- 翻译 Agent 的**最大输入长度/上下文窗口未在文档中说明**；通用模型可整场或按场景分批。1M 足够放整场转写 + 角色设定 + 术语表 + 前后文。
- 建议按场景 20–40 条分批，保留前情摘要和滚动术语表；不要一次性输出整场，避免长输出漂移。

**5）价格**
- GLM-5.3：**¥8 / ¥28** 每百万 token；GLM-5.3-Flash：**¥0.8 / ¥2.8**；GLM-5.3-FlashX：¥2/¥7；GLM-5.2：¥8/¥28：[GLM 定价](https://docs.bigmodel.cn/cn/guide/start/pricing)。
- 翻译 Agent：**¥20/百万 token**，按整个智能体工作流产生的 token 总数计费：[GLM 通用翻译 Agent](https://docs.bigmodel.cn/cn/guide/agents/translation)。
- 3h 成本：GLM-5.3-Flash 单遍约 ¥0.06–0.17，两遍 ¥0.11–0.31；Agent 约 ¥1–3；GLM-5.3 单遍约 ¥0.6–1.6。

**6）质量证据**
- 官方翻译 Agent 页面只写「高质量的翻译结果」，**没有给任何基准、准确率或日中止评**：[GLM 通用翻译 Agent](https://docs.bigmodel.cn/cn/guide/agents/translation)。
- 未找到第三方 GLM 日中止评。GLM 的中文能力和长上下文是优势，但「日中翻译质量」没有公开证据，必须实测。

**7）开通门槛**
- 官方 FAQ：**调用 API 目前不强制实名认证**；但充值/对公打款需要实名或企业认证；企业认证可对公打款，个人认证可转企业认证，反之不行：[实名认证 FAQ](https://docs.bigmodel.cn/cn/faq/authentication-issues)。
- 注册后创建 API Key；余额不足会报欠费；充值支持支付宝/微信（第三方教程，官方页面未逐项列）。

**8）数据保留 / 训练**
- 官方隐私政策：**「未经您的单独同意，大模型开放平台原则上不会将您的数据用于模型训练或优化。」** 有法律要求/提供服务等例外；保留「最短必要期限」；无固定 API 保留期；可通过工单或 service@zhipuai.cn 撤回/删除，15 天内响应：[GLM 隐私政策](https://docs.bigmodel.cn/cn/terms/privacy-policy)。
- 没有在隐私政策中看到「零数据留存」自助开关；媒体称智谱提供企业/开发者零留存选项，但应以合同/工单确认。

**小结**：GLM-5.3-Flash 是「语气/上下文优先」的最佳单模型候选：1M 上下文、JSON、Agent 术语表、默认不训练；但日中质量无公开证据，Agent 输入上限和术语条数未文档化，必须实测。

---

### 3.4 火山引擎：豆包大模型 / 火山翻译

**1）是否明确支持日语→简体中文**
- `Doubao-Seed-Translation`：官方发布公告称 **28 种语言互译**，含中、英、日、韩等；没有逐语向表：[模型发布公告](https://console.volcengine.com/ark/region:cn-beijing/docs/ark/model-release-announcement-2025)、[凤凰科技](https://tech.ifeng.com/c/8mrGUly3YnT)。
- 豆包大模型 1.8：官方模型页未列语种，只说明文本/图像输入、结构化输出等：[豆包 1.8](https://docs.volcengine.com/docs/82379/2123228?lang=zh)。
- 火山翻译（传统 MT）：语言支持页列 `ja` 与 `zh`（简体），称大部分语种全向互译：[语言支持](https://www.volcengine.com/docs/4640/35107)。
- 结论：**Seed-Translation 语种级支持；豆包 1.8 未声明；传统 MT 语种级支持**。

**2）术语表 / 术语干预**
- Seed-Translation：官方模型列表和发布公告**未提术语表**；模型本身不支持结构化输出、无多轮、无工具调用：[模型列表](https://docs.volcengine.com/docs/82379/1593703)。
- 豆包 1.8：无原生术语表，只能 Prompt 注入。
- 火山翻译：术语库官方明确**只支持中、英、日三语互译**，文本翻译 API 可用；控制台创建术语库后引用：[术语库功能](https://www.volcengine.com/docs/4640/44564)。
- 火山引擎还有「大模型机器翻译 API」，文档提到 `glossary_table_id` / `glossary_list` 术语参数（直传术语优先于术语表）；但页面正文在抓取时未完整呈现，采购前需在控制台确认：[大模型机器翻译 API](https://docs.volcengine.com/docs/doubao-voice/machine-translation-large-model-api-access-documentation?lang=zh)。

**3）结构化输出（JSON）**
- 豆包 1.8：**支持结构化输出**，函数调用提供 strict 模式：[豆包 1.8](https://docs.volcengine.com/docs/82379/2123228?lang=zh)。
- Seed-Translation：**不支持**结构化输出/工具调用/多轮：[模型列表](https://docs.volcengine.com/docs/82379/1593703)。
- 火山翻译：HTTP JSON 响应，无 schema。

**4）上下文长度与分批**
- 豆包 1.8：上下文 **256K**，最大输入 **224K**，最大输出 **64K**：[豆包 1.8](https://docs.volcengine.com/docs/82379/2123228?lang=zh)。3h 直播整场可放，但仍建议按场景分批。
- Seed-Translation：上下文 **4K**，最大输入 **1K**，最大输出 **3K**；3 万字符要切成约 30–60 个请求，每请求约 700–1000 日文字符。跨请求没有上下文，只有源/目标语言参数：[模型列表](https://docs.volcengine.com/docs/82379/1593703)。
- 火山翻译（传统）：按字符/句段调用，无跨请求上下文。

**5）价格**
- 豆包 1.8：输入 **¥0.8**/百万 token；输出 **¥2**（输出 ≤0.2K）/ **¥8**（>0.2K）；缓存输入 ¥0.16；缓存存储 ¥0.017/百万 token/小时；批量推理五折：[豆包 1.8](https://docs.volcengine.com/docs/82379/2123228?lang=zh)。
- Seed-Translation：输入 **¥1.2**、输出 **¥3.6**/百万 token；批量推理五折（¥0.6/¥1.8）：[模型价格](https://ark.volcengine.com/docs/model-pricing)、[模型列表](https://docs.volcengine.com/docs/82379/1593703)。
- 火山翻译：文本翻译每月前 **200 万字符免费**，超出 **¥49/百万字符**；图片 ¥0.04/张；音视频 ¥0.6/分钟；实时语音 ¥0.28/分钟：[产品计费](https://docs.volcengine.com/docs/machine-translation/product-billing?lang=zh)。
- 3h 成本：豆包 1.8 约 ¥0.1–0.35；Seed-Translation 约 ¥0.1–0.25；传统 MT 首场可能免费，之后约 ¥1–1.5。

**6）质量证据**
- 厂商：Seed-Translation 官方称「彻底摆脱小模型时代的翻译腔」，通用多语言「超越或持平 GPT-4o / Gemini-2.5-Pro」；没有日中专项数字：[发布公告](https://console.volcengine.com/ark/region:cn-beijing/docs/ark/model-release-announcement-2025)、[凤凰科技](https://tech.ifeng.com/c/8mrGUly3YnT)。
- 未找到独立日中评测；传统火山翻译也没有公开日中基准。

**7）开通门槛**
- 火山引擎按中国法律要求**实名认证**后才能购买/使用云服务；个人认证支持扫脸/银行卡，企业认证支持法人扫脸/对公打款：[实名认证](https://volcengine.com/docs/6261/64934)、[实名认证文档](http://docs.volcengine.com/docs/6261/64935?lang=zh)。
- 方舟需在控制台开通模型、打开计费、接受《方舟平台专用条款》《豆包模型服务协议》等：[获取 Ark API Key](https://docs.volcengine.com/docs/mongodb/getting-ark-api-key?lang=zh)。
- 火山翻译需实名认证 + 控制台申请开通 + 销售签约 + 同意协议：[产品计费](https://docs.volcengine.com/docs/machine-translation/product-billing?lang=zh)。

**8）数据保留 / 训练**
- 《豆包大模型服务协议》4.1：**「除非您单独同意，本服务将不使用您提交给服务或使用服务输出的内容训练、重新训练或改进基础模型。」** 单独同意包括接受《数据授权使用协议》或参加协作奖励计划：[豆包模型服务协议](https://docs.volcengine.com/docs/ark/doubao-model-service-agreement)。
- 《火山方舟平台专用条款》3.7.7 同样规定未经单独同意不存储/不使用数据训练或优化模型，例外为合规审查、排障、异常告警等：[方舟专用条款](https://www.volcengine.cn/docs/82379/1104498?lang=zh)。
- 传统火山翻译的数据条款未在计费页明确；按火山引擎平台协议执行，采购前建议确认。

**小结**：Seed-Translation 便宜、专用、但上下文只有 1K 输入且无术语表/JSON，适合短句批处理；豆包 1.8 上下文大、JSON 可用，但无原生术语；火山翻译术语库覆盖中日，适合术语硬约束基线。

---

### 3.5 百度翻译开放平台

**1）是否明确支持日语→简体中文**
- 大模型文本翻译文档明确：`from: jp`、`to: zh` 为简体中文，`to: cht` 为繁体；支持 200 语言，`auto` 可自动检测源语言：[大模型文本翻译 API](https://cloud.baidu.com/doc/MT/s/4mqp10oqj)。
- 通用文本翻译：日语属 28 个常用语种，`jp → zh`；企业认证支持 200+ 语言：[通用翻译 API](https://fanyi-api.baidu.com/product/111)、[产品定价](https://api.fanyi.baidu.com/product/112)。
- 结论：**明确支持**。

**2）术语表 / 术语干预**
- 大模型文本翻译：`termIds` 可选，最多 **10 个术语库**；较早的库对重叠术语优先；术语库在控制台创建：[大模型文本翻译 API](https://cloud.baidu.com/doc/MT/s/4mqp10oqj)。
- 通用翻译：自定义术语库，`action=1` 启用；官方称模型会「比较术语」而不是直接替换，差异过大可能译乱；提交后约 10 分钟生效；仅个人/企业认证可用：[自定义术语库](https://baidufanyi.apifox.cn/doc-1006698)、[术语库文档](https://fanyi-api.baidu.com/doc_bd/21)。
- 对角色名/技能名统一，`termIds` 是**最接近硬约束**的传统 MT 方案之一；但仍不是 100% 替换。

**3）结构化输出（JSON）**
- 返回 `log_id` + `result.trans_result[]`（`src`/`dst`），是 JSON 响应，但**没有 LLM 式 JSON Schema/结构化生成**；`reference` 可给翻译风格/策略指令：[大模型文本翻译 API](https://cloud.baidu.com/doc/MT/s/4mqp10oqj)。
- 适合按行批处理；不适合要求 `{terms_used, new_terms}` 这类自定义结构。

**4）上下文长度与分批**
- 大模型文本翻译：单次最大 **6,000 字符**（文档另处写「6,000 字节」，存在不一致）；无 token 上下文，无跨请求记忆：[大模型文本翻译 API](https://cloud.baidu.com/doc/MT/s/4mqp10oqj)。
- 通用翻译：未认证 1,000 字符/请求；个人/企业 6,000 字符/请求：[产品定价](https://api.fanyi.baidu.com/product/112)。
- 3 万字符需要 5–7 个请求（6,000 字符/请求）；跨场景上下文只能通过 `reference` 和术语库间接传递，**不能真正结合上下文**。

**5）价格**
- 通用翻译：未认证 5 万字符/月免费、1 QPS；个人 100 万字符/月、10 QPS；企业 200 万字符/月、100 QPS；超出 **¥49/百万字符**：[产品定价](https://api.fanyi.baidu.com/product/112)。
- 大模型文本翻译：按量 **¥49/百万字符**；预付 1000 万字符 ¥450、5000 万 ¥2,100、1 亿 ¥4,000、10 亿 ¥38,000；个人试用 100 万、企业 200 万字符：[大模型文本翻译定价](https://ai.baidu.com/ai-doc/MT/kmqqaaxnh)。
- 3h 成本约 **¥1.0–1.5**（超出免费额度后）。

**6）质量证据**
- 官方产品页称「翻译精准地道」「告别传统机翻生硬偏差」，支持 200+ 语种、自定义术语库和翻译指令（学术/营销/意译）：[大模型文本翻译产品页](https://cloud.baidu.com/product/mt/llm_text_trans)、[新品公告](https://ai.baidu.com/support/news?action=detail&id=3278)。
- 没有找到官方或独立的**日中翻译**量化评测；百度智能云一篇 14B DPO Alpha 文章给的是日语理解类基准 85.7%，不是翻译质量：[百度云文章](https://cloud.baidu.com/article/5316123)。
- 结论：**没有可引用的日中翻译评测**。

**7）开通门槛**
- 未认证：5 万字符/月、1 QPS、1,000 字符/请求、无术语库。
- 个人认证：100 万字符/月、10 QPS、6,000 字符/请求、术语库。
- 企业认证：200 万字符/月、100 QPS、6,000 字符/请求、200+ 语言、术语库。
- 依据：[产品定价](https://api.fanyi.baidu.com/product/112)、[通用翻译 API](https://fanyi-api.baidu.com/product/111)。

**8）数据保留 / 训练**
- 服务协议「API/SDK 访问」第 4 条：**「百度可能会监控您对百度翻译 API 或者 SDK 的使用，以改善服务，并确保您遵守本条款。」** 未承诺不用于训练：[百度翻译开放平台服务协议](https://fanyi-api.baidu.com/doc/6)。
- 百度翻译用户服务协议第 26 条：用户形成的非个人信息（含匿名化记录）属百度专有财产，百度有权存储、使用、复制、修订、发布、分发、转授权及制作派生作品：[用户服务协议](https://fanyi.baidu.com/static/webpage/agreement.html)。
- 对本项目：**数据条款是主要风险**，尤其在处理未公开直播素材时。

**小结**：日中支持明确、术语库成熟、价格低；但句级上下文、风格控制弱，数据条款不友好。适合作为「术语硬约束」基线，不适合承担语气/上下文。

---

### 3.6 腾讯：腾讯云机器翻译 TMT / 混元翻译

> 说明：腾讯翻译君是面向消费者的 App/网页产品，不是本项目的 API 选型对象；国内可编程接入以腾讯云 TMT 和混元翻译 API 为准。

**1）是否明确支持日语→简体中文**
- TMT：官方列 18 个语种，含中文、日语、英语、韩语等，称支持互译；没有单独列 `ja → zh`：[TMT 简介](https://cloud.tencent.com/document/api/551/15611)。
- 混元翻译：`hunyuan-translation-lite` 明确「支持简体中文、繁体中文、粤语、日语」等互译；`hunyuan-translation` 列 33 语言，含日语和中文（繁体单列）：[混元翻译模型](https://cloud.tencent.com.cn/document/product/378/104753)。
- 结论：**语种级/模型级明确支持**；采购前用 `FetchRepoLangPair` 或小样确认 `ja → zh`。

**2）术语表 / 术语干预**
- TMT：`TermRepoID` 术语库；控制台创建时选源/目标语言，可设双向；批量导入 csv/xlsx（UTF-8，≤500KB）；请求时传术语库 ID：[管理术语库](https://cloud.tencent.com/document/api/1081/107926)。
- 官方术语库页面没有列全部支持语向；建议先用 `FetchRepoLangPair` 确认 ja→zh 在账号下受支持。
- 混元翻译：官方模型页**未列术语表参数**；腾讯混元开源的 Hy-MT 系列支持术语干预 Prompt，但托管 API 是否支持需确认：[Hy-MT2 研究页](https://hunyuan.tencent.com/research/100041?langVersion=zh)。

**3）结构化输出（JSON）**
- TMT：JSON 响应 `TargetText`/`Source`/`Target`/`RequestId`，无 schema：[TextTranslate PDF](https://main.qcloudimg.com/raw/document/intl/product/pdf/tencent-cloud_1161_50424_en.pdf)。
- 混元翻译：官方模型页未列 JSON/结构化输出；不要假定支持。

**4）上下文长度与分批**
- TMT：官方 PDF 明确单次最多 **2,000 字符**；社区 SDK 注释出现 6,000 字符，说明限额可能上调，但需以最新 API 文档为准：[TextTranslate PDF](https://main.qcloudimg.com/raw/document/intl/product/pdf/tencent-cloud_1161_50424_en.pdf)、[SDK 类型定义](https://app.unpkg.com/tencentcloud-sdk-nodejs@4.0.928/files/src/services/tmt/v20180321/tmt_models.ts)。
- 混元翻译：最大输入 **4K token**、最大输出 **4K token**；3 万字符要切多个请求：[混元翻译模型](https://cloud.tencent.com.cn/document/product/378/104753)。
- 两者都没有跨请求上下文；TMT 有术语库，混元没有文档化术语表。

**5）价格**
- TMT：文本翻译 **¥58/百万字符**（月量 <1 亿），≥1 亿 **¥50/百万字符**；无文本免费额度；预付 1000 万字符 ¥550、5000 万 ¥2,470、2 亿 ¥8,700、10 亿 ¥37,700；后付费默认关闭，需手动开通：[TMT 计费](https://cloud.tencent.com/document/product/551/35017)。
- 混元翻译：`hunyuan-translation` **¥1.2 / ¥3.6**，lite **¥1 / ¥3** 每百万 token；送 100 万 token（一年有效）；需实名认证并手动开启后付费：[混元生文计费](https://cloud.tencent.com.cn/document/product/598/97731)。
- 3h 成本：TMT 约 ¥1.2–1.8；混元约 ¥0.1–0.25。

**6）质量证据**
- TMT：未找到公开日中评测。
- 混元：腾讯官方 Hy-MT3（2026-11-24 开源，102 语种）称通用翻译得分超过 Qwen3.8-Max/Kimi-K3.1-Pro 非思考版，误译降 43%、漏译/增译降 74%、指令遵循错误降 40%，并与《王者荣耀》合作强化游戏本地化/技能名翻译；但**目前没有官方托管的 Hy-MT3 API**，TokenHub 上仍是 Hy-MT2 系列：[Hy-MT2 研究页](https://hunyuan.tencent.com/research/100041?langVersion=zh)、[Hy-MT3 报道](https://finance.sina.com.cn/tech/roll/2026-11-26/doc-inizzmzr3770509.shtml)、[腾讯云开发者社区](https://cloud.tencent.com/developer/article/2793335)。
- 没有公开的日中/日中游戏台词分项分数；游戏本地化宣传与本项目最接近，但属于厂商声称。

**7）开通门槛**
- 腾讯云实名认证（个人/企业）后开通服务；TMT 后付费需在控制台手动开启，否则免费额度/资源包耗尽会停服：[TMT 计费](https://cloud.tencent.com/document/product/551/35017)。
- 混元：完成腾讯云身份认证（个人或企业），激活服务；新模型服务迁移到 TokenHub：[混元生文计费](https://cloud.tencent.com.cn/document/product/598/97731)。

**8）数据保留 / 训练**
- 腾讯云 DPSA 模块 C（涵盖机器翻译）：对最终用户生成内容「只会根据您的指示收集、处理、存储或以其他方式访问」；保留「至实现相关目的所需的时间期限」，无固定期限；**没有明确承诺不用于训练**：[DPSA 模块 C](https://www.tencentcloud.com/zh/document/product/301/69464)。
- 数据条款不如阿里云/智谱/豆包清晰；如果处理敏感素材，需要商务确认。

**小结**：TMT 术语库成熟、价格透明、2000 字符/请求；混元翻译专用且便宜，但术语/JSON/日中质量证据都弱。两者都更适合做术语基线，而不是语气/上下文主链路。

---

### 3.7 讯飞：星火大模型 / 机器翻译 xftrans

**1）是否明确支持日语→简体中文**
- xftrans：产品页称 70+ 语种与中文互译，含日语；API 文档语言表列 `ja`，中文示例用 `cn`；官方称目前只支持各语言与中文互译，不支持其他语言间互译：[讯飞机器翻译](https://www.xfyun.cn/services/xftrans)、[xftrans API](https://xfyun.cn/doc/nlp/xftrans_new/API.html)。
- 星火 X2.6：官方文档未列语种，只说明文本输入/输出；通用 LLM 能力，不保证日中翻译：[Spark-X2.6 MaaS 文档](https://maas.xfyun.cn/doc/guide/2%E3%80%81%E6%A8%A1%E5%9E%8B%E4%BB%8B%E7%BB%8D/2.1.1%20Spark-X2.6.html)。
- 结论：**xftrans 语种级支持；星火未声明**。

**2）术语表 / 术语干预**
- xftrans：`header.res_id` 指定控制台创建的个性化术语资源；格式「原文本1\|目标文本1」，一个资源可定义多条，用换行分隔；无公开条数上限：[xftrans API](https://xfyun.cn/doc/nlp/xftrans_new/API.html)。
- 星火：只能 Prompt 注入，无原生术语表。

**3）结构化输出（JSON）**
- xftrans：返回 JSON（Base64 解码后含 `trans_result.src/dst/from/to`），无 schema：[xftrans API](https://xfyun.cn/doc/nlp/xftrans_new/API.html)。
- 星火：HTTP 文档支持 `response_format={"type":"json_object"}`，需在 system/user message 明确要求 JSON；未见 `json_schema`：[Spark HTTP 文档](https://www.xfyun.cn/doc/spark/HTTP%E8%B0%83%E7%94%A8%E6%96%87%E6%A1%A3.html)。X2.6 MaaS 文档未列结构化输出，需实测。

**4）上下文长度与分批**
- xftrans：单次 0–5,000 字符（文档对「是否含 5,000」有矛盾）；无跨请求上下文：[xftrans API](https://xfyun.cn/doc/nlp/xftrans_new/API.html)。
- 星火 X2.6：1M 上下文，适合整场/大场景；最大输出未公布：[Spark-X2.6 MaaS 文档](https://maas.xfyun.cn/doc/guide/2%E3%80%81%E6%A8%A1%E5%9E%8B%E4%BB%8B%E7%BB%8D/2.1.1%20Spark-X2.6.html)。
- 3 万字符：xftrans 需 6–7 个请求；星火可按场景分批。

**5）价格**
- xftrans：**¥0.45/万字符**（约 ¥45/百万字符）；新用户 200 万字符免费；套餐 5000 万字符 ¥2,250、2 亿字符 ¥8,400：[讯飞机器翻译](https://www.xfyun.cn/services/xftrans)。
- 星火 X2.6：限时 6 折 **¥0.9 输入 / ¥3.6 输出 / ¥0.08 缓存** 每百万 token；10 亿 token 免费（31 天）；标准价需以控制台为准：[星火 API 页](https://xinghuo.xfyun.cn/sparkapi)、[MaaS 文档](https://maas.xfyun.cn/doc/guide/2%E3%80%81%E6%A8%A1%E5%9E%8B%E4%BB%8B%E7%BB%8D/2.1.1%20Spark-X2.6.html)。
- 3h 成本：xftrans 约 ¥0.9–1.4（200 万字符内可能免费）；星火约 ¥0.1–0.25。

**6）质量证据**
- xftrans：官方只称「效果更优质」「已在讯飞翻译机应用并取得优异成绩」，无量化：[xftrans API](https://xfyun.cn/doc/nlp/xftrans_new/API.html)；产品页称中英互译达大学英语六级水平，但**没有日中评测**：[讯飞机器翻译](https://www.xfyun.cn/services/xftrans)。
- 星火 X2.6：官方未给翻译基准；没有公开日中分数。
- 结论：**没有可引用的日中质量证据**。

**7）开通门槛**
- 注册讯飞开放平台账号（中国大陆手机号）→ 完成实名认证（个人/企业）→ 创建应用获取 APPID/APIKey/APISecret；未实名/未创建应用调用会 401：[讯飞开放平台开发指南](https://www.xfyun.cn/doc/spark/Agent03-%E5%BC%80%E5%8F%91%E6%8C%87%E5%8D%97.html)、[xftrans API](https://xfyun.cn/doc/nlp/xftrans_new/API.html)。
- xftrans 新用户 200 万字符免费；星火有免费 token 包（活动页/控制台为准）。

**8）数据保留 / 训练**
- 《SparkDesk 用户协议》4.2：输入/输出权利归用户；4.3：讯飞及关联公司可在**加密、去标识化或匿名化**前提下，将收集的输入及对应输出用于「本协议下产品及服务的优化」；用户可按 7.2 条反馈拒绝（邮箱 cbg_open_complaint_ml@iflytek.com 或 App 设置-反馈）：[SparkDesk 用户协议](https://www.xfyun.cn/doc/spark/ExperienceRules.html)。
- 协议没有明确说「训练」，但「服务优化」的范围较宽；可拒绝，但不是自动开关。
- 未找到明确的保留期限。

**小结**：xftrans 便宜、术语资源可用、5000 字符/请求，适合做传统 MT 基线；星火 X2.6 有 1M 上下文和 JSON，但翻译质量无证据、数据条款一般。

---

## 4. 传统机器翻译 API vs 大模型翻译：差距与可引用证据

用户关心的三件事是「保留语气、术语一致、结合上下文」。现有证据可以分开看：

### 4.1 术语一致性

- **可引用证据**：2026 年一项岩石艺术文献翻译研究比较 DeepL NMT 与 Gemini（基础 Prompt vs 术语表增强 Prompt）：DeepL 术语精确匹配 **64.4%**，Gemini 基础 Prompt **69.1%**，Gemini + 术语表 **81.4%**；人工质量分 DeepL 80.3、Gemini 基础 85.2、Gemini + 术语表 85.3。术语表让 Gemini 相对 DeepL 提升 **17 个百分点**：[arXiv 2605.14679](https://arxiv.org/abs/2605.14679)。
- **解读**：LLM 的术语优势**不是自动的**，而是「LLM + 显式术语表/Prompt」才明显；传统 MT 的术语库可以强制替换，一致性可能更稳，但容易生硬。对角色名/技能名，二者都需要术语表，差别在「硬替换」还是「引导 + 校验」。

### 4.2 上下文 / 篇章

- **可引用证据 1**：EACL 2026 的一项研究用 LLM 翻译完整科学论文（28 种语言），用「原文生成选择题、只看译文作答」评测信息保留，平均 **95.9%**；15 位研究者审阅自己的论文译文，普遍认为内容准确，但 **1/3 认为技术词汇被过度翻译**，更希望保留熟悉的英文术语：[arXiv 2502.17882](https://arxiv.org/abs/2502.17882)。
- **可引用证据 2**：ICLR 2026 的 DiscoX 篇章级翻译基准（中英专家领域，200 篇文档、平均约 1,712 token）显示：传统 NMT 在篇章级明显落后；LLM 之间差异很大，GPT-5-high 76.66、Gemini-2.5-Pro 71.25、Qwen3-235B 59.66、人类专家 80.16；DeepSeek-V3 流畅度最高（16.20/20）但准确度只有 **22.8/60**；所有模型在**中文为目标语**时质量普遍下降：[DiscoX（ICLR 2026）](https://papernotes.org/ICLR2026/multilingual_mt/discox_benchmarking_discourse-level_translation_in_expert_domains)、[GitHub](https://github.com/ByteDance-Seed/DiscoX)。
- **解读**：LLM 在篇章级/长上下文上有结构性优势，但「长上下文」不等于「自动正确」；中文目标语是难点，必须用真实日中字幕验证。

### 4.3 语气 / 风格 / 情绪

- **可引用证据 1**：2025 年一项 MQM 研究比较 4 个 NMT（Niutrans、有道、Google、DeepL）与 4 个 LLM（DeepSeek、Ernie-4.5、ChatGPT-4.0、Gemini）在外交话语上的表现，结论是 **「LLMs outperform NMTs」**；LLM 更能处理文化引用和抽象含义，但样本只有两个习语、一个评估者，证据很窄：[MQM 研究](https://doi.org/10.11648/j.ijalt.20251104.12)。
- **可引用证据 2**：2026 年《日语学习与研究》的一项研究比较 5 个 NMT 与 5 个 LLM 的中译日，以党的二十大报告官方日译为人工基准；结论是两者都**难以达到专业翻译标准**，机器译文动词偏少、名词化明显、修辞与情感色彩传达弱；DeepSeek、Kimi、豆包在该政治题材上甚至没有产出可用译文：[中译日 NMT vs LLM](https://ryxy.cbpt.cnki.net/portal/journal/portal/client/paper/70439ff2a0f3e5321f388701e882c257)。
- **可引用证据 3**：2025 年北京大学王羽迪以 GPT-4o 为对象研究日译汉质量，用 BLEU 评估，结论是笔译/口译质量较高但仍不如人工译文；信息型文本（法律合同）优于表情型（诗歌），诗歌又优于感染型（广告）；作者主张人机协同、保留译后编辑：[GPT-4o 日译汉研究](https://journal.uibe.edu.cn/zxyd/ryxxyyjzx/2025nryxx/d2qryxx2025/eeee18292fe94b5eb8c3fab6b2765896.htm)。
- **解读**：LLM 在「文化引用、抽象含义」上可能更好，但**没有证据表明 LLM 自动解决语气/情绪**；中译日研究甚至显示 LLM 的修辞/情感传达弱。日译汉的 GPT-4o 研究也只说「较高、但仍不如人工」。因此本项目必须把「语气/情绪」作为独立评测维度，不能假设模型自带。

### 4.4 结论

- **术语一致**：LLM + 显式术语表 > 裸 LLM；传统 MT 术语库可硬约束但风格弱。差距可引用（64.4% → 81.4%），但不是日中专项。
- **上下文**：LLM 在篇章级有优势（DiscoX、EACL 2026），但中文目标语质量下降、长输出可能漂移；传统 MT 基本是句级，差距是结构性的。
- **语气/情绪**：证据最弱、最混合；LLM 不一定更好，传统 MT 更不擅长。必须人工评测 + 译后编辑。
- **没有公开的日中字幕 head-to-head 基准**；现有最接近的是 Alconost 英→日/英→中字幕基准（不含日中）和上述中译日/日译汉研究。

---

## 5. 推荐

### 5.1 首选：Qwen-MT Flash 主译 + GLM-5.3-Flash 审校（两遍）

**为什么这样组合：**

- **第一遍 Qwen-MT Flash**：专用翻译模型，官方明确支持日语与简体中文、原生 `terms` 术语干预、明确不用于训练；价格 ¥0.7/¥1.95 每百万 token，3h 成本 <¥0.2。官方称其适合实时字幕/直播翻译，WMT24 多语言评测和 10 语言人工盲测（合格率 92%）是现有厂商里最具体的翻译质量声明。
- **第二遍 GLM-5.3-Flash**：1M 上下文、`json_object`、翻译 Agent 支持 `ja → zh-CN` 与 glossary；可以带整场角色设定、前情摘要、术语表，对 Qwen-MT 的直译/语气弱做修正。官方隐私政策默认不训练。
- **成本**：两遍合计约 **¥0.2–0.5/3h**；即使加一轮术语校验，也不到 ¥1。
- **数据**：两家都明确「不训练」（阿里云「绝不会」；智谱「未经单独同意原则上不会」），对内容方最友好。

**推荐流程：**

1. **Pass A（上下文/术语提取，GLM-5.3-Flash）**：输入整场转写 + 角色列表，输出 JSON：`{characters, skills, glossary, style_notes, scene_summaries}`；术语表只保留高频、必须统一的角色名/技能名/组织名。
2. **Pass B（Qwen-MT Flash 初译）**：按场景 10–20 条分批，每批带 `terms`（高优先术语）、`tm_list`（前一批的 2–3 条原文/译文示例）、`domains`（英文领域提示，如「VTuber live stream, casual game commentary」）；每批不超过 8K 输入 token。
3. **Pass C（GLM-5.3-Flash 审校）**：输入「日文原文 + Qwen 译文 + 术语表 + 前后文摘要」，要求返回 JSON：`{revised_lines, term_violations, tone_notes}`；只改术语、语气、漏译/增译，不重写全文。
4. **自动 QA**：术语正则/别名表检查；行数/字符比例检查漏译；字幕 16 字/行、2 行、9 CPS 检查。

### 5.2 单供应商备选：GLM-5.3-Flash 全流程

- 适合「不想维护两家 API、且最看重语气/上下文」的场景。
- 1M 上下文可放整场转写 + 角色设定 + 术语表；`json_object` 输出便于流水线；翻译 Agent 的 glossary 可复用。
- 3h 成本约 **¥0.1–0.3**（直接用 GLM-5.3-Flash），Agent 约 **¥1–3**。
- 风险：日中翻译质量没有公开证据；Agent 最大输入/术语条数未文档化；JSON 只有 `json_object`，没有 schema 强约束。

### 5.3 最低成本备选：DeepSeek V4 Flash

- 1M 上下文、JSON、价格最低，3h 成本约 **¥0.1–0.6**（错峰/高峰）。
- 适合做 A/B 基线或非敏感内容。
- **不建议作为唯一生产链路**：官方未声明日语支持；术语只能 Prompt；隐私政策允许去标识化后用于训练，且无自助关闭。

### 5.4 传统 MT 的定位

- **百度大模型文本翻译**：200+ 语言、`termIds` 最多 10 个术语库、6,000 字符/请求、`reference` 可给风格指令；适合作为「术语强制一致」的基线，或验证 Qwen-MT 的术语漏检。
- **腾讯云 TMT / 讯飞 xftrans / 火山翻译**：同理，术语库成熟、按字符计费；但句级上下文、语气弱，不建议做主链路。
- **不建议**把传统 MT 与 LLM 的输出直接混用；如果混用，必须以术语表和人工抽检为准。

### 5.5 决策规则

| 约束 | 选择 |
|---|---|
| 最看重语气/上下文，且只选一家 | **GLM-5.3-Flash**（先用 200–300 条实测；不达标再换） |
| 最看重成本 + 术语 + 数据合规 | **Qwen-MT Flash + GLM 审校**（首选组合） |
| 最看重最低成本、内容不敏感 | **DeepSeek V4 Flash** |
| 需要术语硬约束基线 | **百度大模型文本翻译** 或 **腾讯云 TMT** |
| 需要长文本/游戏技能名专项 | **腾讯混元 Hy-MT3（若未来托管 API 上线）**，当前先用 Hy-MT2/TMT 过渡 |

---

## 6. 必须实测清单

### 6.1 测试集

- **素材**：至少 1 场 30–60 分钟真实日语 VTuber 游戏直播 VOD（不要只用朗读/新闻语料），覆盖：剧情对话、战斗喊话、闲聊、观众互动、笑声/惊讶/撒娇/吐槽。
- **规模**：200–300 条字幕（约 3,000–5,000 日文字符），含 3–5 个角色、10–20 个技能/组织/地名、5–10 个语气标记（敬语、关西腔、傲娇、吐槽、拟声词）。
- **金标**：人工翻译 + 术语表 + 语气标注；至少 2 名评估者。

### 6.2 评测维度

| 维度 | 指标 | 通过线（建议） |
|---|---|---|
| 术语一致性 | 术语精确匹配率、违规行数 | ≥95%；违规 0–2 行/300 条 |
| 语气/情绪 | 1–5 分人工评分（敬语、口语、情绪、拟声词） | 平均 ≥4；不得把吐槽译成严肃陈述 |
| 上下文 | 代词/省略/指代/场景连贯 1–5 分 | 平均 ≥4；跨批不得前后矛盾 |
| 语义 | 漏译/增译/错译行数 | 漏译 ≤1%；错译 ≤2% |
| 字幕 | 16 字/行、2 行、9 CPS | 100% 通过；超长必须拆分/改写 |
| 稳定性 | 同一样本 3 次运行方差 | 术语违规方差 ≤2 行 |

### 6.3 逐家必测项

- **Qwen-MT Flash**：
  - 8K 输入上限下，术语表 + tm_list + domain 挤占后还能放多少正文；按场景切分后跨批术语是否漂移。
  - `terms` 是否真的被遵守（统计违规率）；`tm_list` 是否能稳定语气；`domains` 英文提示对中文口语的效果。
  - 无 system message 时，如何注入「保留语气/情绪」的指令（只能放 user message 或 tm_list 示例）。
  - 对比 Plus：质量提升是否值得 2.5 倍价格。
- **GLM-5.3-Flash**：
  - `json_object` 输出成功率、字段完整性；长上下文（整场 3–5 万 token）下是否漂移。
  - 翻译 Agent 的 glossary file_id 上限、最大输入、延迟；Agent vs 直调模型的成本/质量。
  - 日中敬语/口语/情绪保真度；与 Qwen-MT 的盲测对比。
- **DeepSeek V4 Flash**：
  - 日语→中文的实际质量（官方未声明）；长输出是否改语体/切英文。
  - JSON 输出稳定性；术语表 20–50 条时的遵守率。
  - 数据条款：能否签书面不训练协议；不能则只测非敏感素材。
- **Doubao-Seed-Translation**：
  - 1K 输入 token 下每批能放多少日文字符；日中方向是否真的支持（官方只列 28 语言）。
  - 无术语表时角色名是否漂移；3K 输出是否够 10–20 条字幕。
  - 与豆包 1.8（256K + JSON + Prompt 术语）对比：专用模型是否值得牺牲上下文。
- **火山翻译 / 百度 / 腾讯 TMT / 讯飞 xftrans**：
  - 术语库对角色名/技能名的硬约束效果；`action=1` / `termIds` / `TermRepoID` / `res_id` 的实际生效时间。
  - 单请求字符上限（2,000 / 5,000 / 6,000）下的切分策略；跨请求术语是否一致。
  - 语气/口语/拟声词是否被「正式化」；是否值得作为第二基线。
- **通用项**：
  - 实名认证/企业认证/预充值/发票流程；数据保留与不训练条款（能否写入合同）。
  - API 限流（RPM/TPM/QPS）在 3h 批处理下是否够用；失败重试与幂等。
  - 价格复核：以 2026-12-01 官方页为准，采购前再查一次。

### 6.4 A/B 协议

1. 同一批 300 条字幕，分别用 Qwen-MT Flash、GLM-5.3-Flash、DeepSeek V4 Flash、百度大模型文本翻译、腾讯 TMT 生成。
2. 去掉厂商标识，随机打乱，2 名评估者独立按 1–5 分打分（术语、语气、上下文、可读性）。
3. 统计：平均分、术语违规率、漏译率、CPS 超标率、成本/小时。
4. 只把「术语违规 ≤2 行 + 语气 ≥4 + 上下文 ≥4」的方案进入下一轮；否则调整 Prompt/术语表再测。
5. 最终用 1 场完整 3h VOD 做端到端验收（含 ASR 错误传播）。

---

## 7. 主要来源

### DeepSeek
- 定价：https://api-docs.deepseek.com/quick_start/pricing
- 模型列表：https://api-docs.deepseek.com/api/list-models
- JSON 模式：https://api-docs.deepseek.com/guides/json_mode
- 开放平台隐私政策：https://cdn.deepseek.com/policies/zh-CN/deepseek-open-platform-privacy-policy.html
- FAQ（实名/充值）：https://api-docs.deepseek.com/zh-cn/faq ；镜像 https://deepseek.apifox.cn/%E5%B8%B8%E8%A7%81%E9%97%AE%E9%A2%98-5904006m0
- 模型卡：https://fe-static.deepseek.com/chat/transparency/deepseek-V4-model-card-EN.pdf
- 第三方语言指南：https://deepseek.wang/guides/deepseek-languages

### 阿里云 Qwen-MT
- 机器翻译文档（中文）：https://help.aliyun.com/zh/model-studio/machine-translation
- 机器翻译文档（英文，含 92 语言列表）：https://help.aliyun.com/en/model-studio/machine-translation
- qwen-mt-flash：https://help.aliyun.com/zh/model-studio/qwen-mt-flash
- qwen-mt-plus：https://help.aliyun.com/zh/model-studio/qwen-mt-plus
- Qwen-MT-Uni：https://help.aliyun.com/zh/model-studio/qwen-mt-uni-api
- 隐私说明：https://help.aliyun.com/zh/model-studio/privacy-notice
- 新人免费额度/实名：https://docs.bailian.console.aliyun.com/zh/model-studio/new-free-quota
- Qwen-MT 官方博客：https://qwenlm.github.io/blog/qwen-mt/
- 凤凰科技转述：https://tech.ifeng.com/c/8lH83QlXhm5
- 36 氪测评：https://www.36aidianping.com/note-detail/3568010593721709
- CSDN 实测：https://adg.csdn.net/6a311aa1662f9a54cb7fd89d.html

### 智谱 GLM
- 定价：https://docs.bigmodel.cn/cn/guide/start/pricing
- 结构化输出：https://docs.bigmodel.cn/cn/guide/capabilities/struct-output
- 通用翻译 Agent：https://docs.bigmodel.cn/cn/guide/agents/translation
- 隐私政策：https://docs.bigmodel.cn/cn/terms/privacy-policy
- 实名认证 FAQ：https://docs.bigmodel.cn/cn/faq/authentication-issues

### 火山引擎 / 豆包
- 豆包 1.8：https://docs.volcengine.com/docs/82379/2123228?lang=zh
- 模型列表（含 Seed-Translation 限额）：https://docs.volcengine.com/docs/82379/1593703
- 模型价格：https://ark.volcengine.com/docs/model-pricing
- 模型发布公告：https://console.volcengine.com/ark/region:cn-beijing/docs/ark/model-release-announcement-2025
- 豆包模型服务协议：https://docs.volcengine.com/docs/ark/doubao-model-service-agreement
- 方舟平台专用条款：https://www.volcengine.cn/docs/82379/1104498?lang=zh
- 机器翻译计费：https://docs.volcengine.com/docs/machine-translation/product-billing?lang=zh
- 机器翻译术语库：https://www.volcengine.com/docs/4640/44564
- 机器翻译语言支持：https://www.volcengine.com/docs/4640/35107
- 大模型机器翻译 API：https://docs.volcengine.com/docs/doubao-voice/machine-translation-large-model-api-access-documentation?lang=zh
- 实名认证：https://volcengine.com/docs/6261/64934 ；https://docs.volcengine.com/docs/6261/64935?lang=zh
- 获取 Ark API Key：https://docs.volcengine.com/docs/mongodb/getting-ark-api-key?lang=zh
- 凤凰科技（豆包翻译发布）：https://tech.ifeng.com/c/8mrGUly3YnT

### 百度翻译
- 大模型文本翻译 API：https://cloud.baidu.com/doc/MT/s/4mqp10oqj
- 大模型文本翻译产品页：https://cloud.baidu.com/product/mt/llm_text_trans
- 大模型文本翻译定价：https://ai.baidu.com/ai-doc/MT/kmqqaaxnh
- 通用翻译 API：https://fanyi-api.baidu.com/product/111
- 通用翻译定价：https://api.fanyi.baidu.com/product/112
- 通用翻译 FAQ：https://fanyi-api.baidu.com/doc/43
- 自定义术语库：https://fanyi-api.baidu.com/doc_bd/21 ；镜像 https://baidufanyi.apifox.cn/doc-1006698
- 服务协议：https://fanyi-api.baidu.com/doc/6
- 用户服务协议：https://fanyi.baidu.com/static/webpage/agreement.html
- 新品公告：https://ai.baidu.com/support/news?action=detail&id=3278

### 腾讯云 / 混元
- TMT 计费：https://cloud.tencent.com/document/product/551/35017
- TMT 简介/语种：https://cloud.tencent.com/document/api/551/15611
- TextTranslate 官方 PDF：https://main.qcloudimg.com/raw/document/intl/product/pdf/tencent-cloud_1161_50424_en.pdf
- 术语库管理：https://cloud.tencent.com/document/api/1081/107926
- 混元翻译模型：https://cloud.tencent.com.cn/document/product/378/104753
- 混元生文计费：https://cloud.tencent.com.cn/document/product/598/97731
- DPSA 模块 C：https://www.tencentcloud.com/zh/document/product/301/69464
- Hy-MT2 研究页：https://hunyuan.tencent.com/research/100041?langVersion=zh
- Hy-MT3 报道：https://finance.sina.com.cn/tech/roll/2026-11-26/doc-inizzmzr3770509.shtml
- 腾讯云开发者社区：https://cloud.tencent.com/developer/article/2793335

### 讯飞
- xftrans API：https://xfyun.cn/doc/nlp/xftrans_new/API.html
- xftrans 产品页：https://www.xfyun.cn/services/xftrans
- Spark HTTP 文档（JSON）：https://www.xfyun.cn/doc/spark/HTTP%E8%B0%83%E7%94%A8%E6%96%87%E6%A1%A3.html
- Spark-X2.6 MaaS 文档：https://maas.xfyun.cn/doc/guide/2%E3%80%81%E6%A8%A1%E5%9E%8B%E4%BB%8B%E7%BB%8D/2.1.1%20Spark-X2.6.html
- 星火 API/价格页：https://xinghuo.xfyun.cn/sparkapi
- SparkDesk 用户协议：https://www.xfyun.cn/doc/spark/ExperienceRules.html
- 开发指南（实名/APPID）：https://www.xfyun.cn/doc/spark/Agent03-%E5%BC%80%E5%8F%91%E6%8C%87%E5%8D%97.html

### 质量与评测证据
- Alconost 字幕基准：https://alconost.com/en/blog/ai-subtitle-translation-benchmark
- 术语表增强 LLM vs NMT（岩石艺术）：https://arxiv.org/abs/2605.14679
- 文档级 LLM 翻译（EACL 2026）：https://arxiv.org/abs/2502.17882
- MQM 外交话语 NMT vs LLM：https://doi.org/10.11648/j.ijalt.20251104.12
- DiscoX（ICLR 2026）：https://papernotes.org/ICLR2026/multilingual_mt/discox_benchmarking_discourse-level_translation_in_expert_domains ；https://github.com/ByteDance-Seed/DiscoX
- GPT-4o 日译汉质量评估（王羽迪，2025）：https://journal.uibe.edu.cn/zxyd/ryxxyyjzx/2025nryxx/d2qryxx2025/eeee18292fe94b5eb8c3fab6b2765896.htm
- 中译日 NMT vs LLM（白杨、金明哲，2026）：https://ryxy.cbpt.cnki.net/portal/journal/portal/client/paper/70439ff2a0f3e5321f388701e882c257

---

## 调研日期：2026-12-01

> 说明：本文所有价格/限额为 2026-12-01 官方页面或其可访问镜像的数字；部分页面为动态渲染，数字来自官方页面文本/搜索摘要，已在正文标注。未找到的证据明确写「未找到」，不代表厂商一定没有该能力，只代表本次调研未获得公开来源。正式采购前请用控制台/商务确认价格、语向、术语上限和数据条款。
