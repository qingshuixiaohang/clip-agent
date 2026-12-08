# Clip Agent 运行时调研：Codex CLI vs Claude Code / Claude Agent SDK

- 调研日期：2026-12-01
- 本机基线：Windows 11（10.0.26300）；codex-cli 0.171.0；Claude Code 2.1.332；Node 24.14.1；Python 3.12.10
- 方法：以 2026-12-01 可访问的官方文档为主，辅以本机 CLI 的 `--help`、`codex debug prompt-input`、`codex debug models`、`codex doctor`、`claude doctor`。
- 标记约定：
  - 【文档】官方文档明确写明；
  - 【本机】在本机安装版本上直接观察或验证；
  - 【推断】文档未明说，根据 CLI 行为、配置或架构推断；
  - 【厂商】厂商的营销或经验性说法，未必有独立基准。

## 0. 结论先行

1. **两者都足够做 MVP，不存在“Codex 只能交互、Claude 才能 headless”这种旧结论。** Codex 0.171.0 已具备 `codex exec`、JSONL、JSON Schema、resume、profiles、MCP、AGENTS.md、SKILL.md、`view_image`、subagents 和原生 Windows 沙箱；Claude Code 2.1.332 的 `claude -p` 则具备 JSON/stream-json、`--json-schema`、resume、hooks、skills、子代理、图片读取和完整成本字段。
2. **Claude Code 的强项是“文档化程度 + 可编程性”，不是独占能力。** 尤其是运行中读图（Read 工具）、`-p` 下 skills/hooks/subagents 的明确支持、1M 上下文、Agent SDK 的 session/cost API，这些对 Clip Agent 的“看帧、判断、迭代”最直接。
3. **Codex 的强项是“原生 Windows 隔离 + 订阅直接跑 + CLI 简单”。** MXC/elevated 沙箱、`codex exec --json`、`--output-schema`、`exec resume` 和 `view_image` 组合起来，已经能覆盖大部分 Clip Agent 工作流；本机又已配置 ChatGPT 认证，低边际成本路径更短。
4. **真正的 MVP 瓶颈不是 agent 运行时，而是媒体工具链和状态机。** 转写、索引、候选检测、抽帧、字幕渲染、翻译都必须由确定性的 Python CLI 完成；agent 只负责编排和看帧判断。两家的 harness 都不提供这些能力。
5. **推荐做法：做一个 runtime-agnostic 的 `clipkit` CLI + 一份 `SKILL.md`，先用 20 分钟 VOD 片段对 Codex 与 Claude 各跑一遍。** 默认用哪家，取决于本机 Claude 订阅登录是否恢复、以及 Codex 的 `view_image` 在 `exec` 中是否稳定；不要先写 agent 框架。

## 1. 能力对比表

> 表中为“截至 2026-12-01 的文档 + 本机 0.171.0 / 2.1.332 验证”的摘要；每项来源见后续小节。价格均为美元。

| 能力 | Codex CLI 0.171.0 | Claude Code 2.1.332 / Agent SDK |
|---|---|---|
| 非交互入口 | `codex exec`；默认只读，最终消息到 stdout、进度到 stderr；`--sandbox workspace-write` 可写，`danger-full-access` 放宽 | `claude -p`；Agent SDK 的 CLI 形态；`-p` 默认 Manual 权限模式，无人审批会被拒，需 `--allowedTools` / `--permission-mode` |
| 结构化输出 | `--json` JSONL；`--output-schema` 严格 JSON Schema；`-o` 落盘 | `--output-format json/stream-json`；`--json-schema` 输出 `structured_output`；JSON 含 `session_id`、`total_cost_usd` |
| 会话恢复 | `codex exec resume <id>` / `--last`；恢复 cwd、workspace roots、sandbox 权限 | `--continue` / `--resume <id>`；Agent SDK `resume` / `forkSession`；会话 JSONL 持久化 |
| 配置档案 | `--profile <name>`，`$CODEX_HOME/<name>.config.toml`；多层 config 优先级 | 无同名“profile”概念；user/project/local/managed settings + `--settings`；`--agents` 管 agent 定义 |
| 审批 / 沙箱 | `read-only` / `workspace-write` / `danger-full-access`；approval `on-request` / `never`；`--approve-for-me`；exec 不弹审批 | `acceptEdits` / `auto` / `manual` / `dontAsk` / `bypassPermissions` / `plan`；`--allowedTools`；`--permission-prompts none`；Bash sandbox 默认关 |
| Windows 沙箱 | 原生 MXC（推荐）/ elevated（需管理员 provision）/ unelevated；网络与文件受 permission profile 限制 | 原生 Windows 不支持沙箱；WSL2 支持；原生用 Git Bash / PowerShell 直接跑 |
| MCP | `codex mcp add/list/login`；`[mcp_servers.*]`；stdio / HTTP；exec JSONL 有 `mcp_tool_call` | `--mcp-config` / `.mcp.json`；tool search 默认；OAuth 需先交互登录；`-p` 没有 `/mcp` 面板 |
| 项目指令 | `AGENTS.md`，全局 + 项目链，默认 32 KiB 上限 | `CLAUDE.md` / `AGENTS.md`，user/project/enterprise；auto memory |
| Skills | `SKILL.md`；`.agents/skills`、`$HOME/.agents/skills`（本机 0.171 也识别 `.codex/skills`）；catalog 进 prompt；`$name` / `/skills` | `SKILL.md`；`.claude/skills`、`~/.claude/skills`、plugin skills；`claude -p` 明确支持；一次只加载第一个 skill |
| 图片输入 | `-i/--image` 初始附加；模型 prompt 含 `view_image` 工具，运行中可读本地图（exec 下需实测） | `Read` 工具直接读 PNG/JPEG/GIF/WebP，运行中可读；大图缩放/重编码，128 MB 上限 |
| 上下文窗口 | GPT-6.2 Sol / 6.1 Sol 默认 500K；6.2 Astra 272K；本机 catalog `max_context_window=872K`；官方文档称可配到 1M | Opus 4.7+ / Sonnet 5+ / Haiku 5.5 / Fable 默认 1M；可切 200K |
| 自动压缩 | `model_auto_compact_token_limit`、`model_context_window`、`compact_prompt`、`PreCompact` / `PostCompact` hooks | 自动压缩；`/compact`、`/autocompact`、`--autocompact`；压缩后保留 CLAUDE.md、技能、最近文件等 |
| 子代理 | 默认启用；显式要求或 AGENTS.md / skill 触发；独立线程、并行、汇总；额外 token | 子代理独立 context；可并行（默认上限 20）；`-p` 支持；可指定模型 |
| Hooks | `features.hooks` 默认 true；PreCompact / PostCompact 等 | 完整生命周期 hooks；`-p` 下运行；Windows 有 shell/exec 两种形式 |
| 模型 | GPT-6.2 Astra/Sol、6.1 Sol/Terra、6 Luna | Opus 5.5、Sonnet 5.5、Haiku 5.5、Fable 5.2 |
| 订阅 / API 计费 | ChatGPT Free/Go/Plus $20/Pro $100+；Codex 含在计划内；API key 单独计费 | Claude Pro $20/Max $100/Ultra $200；订阅含额度；Agent SDK 第三方产品需 API key |
| 成本可见性 | JSONL `turn.completed` 含 token usage；无统一美元字段 | JSON 含 `total_cost_usd` / 按模型 breakdown；`--max-budget-usd` |
| 本机认证现状 | 已配置 ChatGPT 认证（`codex doctor`） | 检测到自定义 `ANTHROPIC_BASE_URL`，未登录 claude.ai；订阅路径未激活 |

## 2. Codex CLI：文档与本机验证

### 2.1 非交互执行、JSONL 与结构化输出

【文档】`codex exec` 用于脚本、CI、预合并检查、定时任务等场景。默认把 agent 的进度写到 stderr，只把最终消息写到 stdout，因此可以直接 `| tee` 或接到下一个工具；默认沙箱是只读的，不能改文件或运行需要网络的命令。要允许改文件用 `--sandbox workspace-write`；要同时允许编辑和联网用 `--sandbox danger-full-access`，文档建议放在隔离 runner 或容器里。文档还明确说 `--full-auto` 已不再支持，替代方案是显式可写沙箱或 `--approve-for-me`（自动审批审查 + workspace-write）。来源：[Non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode)。

【文档】`--json` 把 stdout 变成 JSONL 事件流，事件类型包括 `thread.started`、`turn.started`、`turn.completed`、`turn.failed`、`item.started/updated/completed`、`error`；item 类型包括 `agent_message`、`reasoning`、`command_execution`、`file_change`、`mcp_tool_call`、`web_search`、`todo_list`。`--output-schema` 接受严格 JSON Schema，用来约束最终回答；`-o/--output-last-message` 把最终消息写到文件，同时也打印到 stdout。示例：`codex exec --json "summarize the repo structure" | jq`。来源同上。

【本机】0.171.0 的 `codex exec --help` 确认上述 `--json`、`--output-schema`、`-o`、`-i/--image`、`--ephemeral`、`--skip-git-repo-check` 均存在；`codex exec resume` 和 `codex exec fork` 是 exec 的子命令。`codex doctor` 显示本机为 `codex-cli 0.171.0 · windows-x86_64`，并提示 0.172.0 可更新。

【本机 / 注意】`codex exec` 默认要求当前目录是 Git 仓库；`G:\clip agent` 当前不是 Git 仓库，直接跑会被拒。要么先 `git init`，要么每轮加 `--skip-git-repo-check`。项目配置和项目 MCP 只有在该项目被信任时才加载，`--trust` 可保存信任；`--ignore-user-config` 可跳过用户配置。来源：[Non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode)、本机 `codex exec --help`。

### 2.2 会话恢复与配置档案

【文档】`codex exec resume <SESSION_ID>` 或 `codex exec resume --last` 可以继续上一次非交互会话；恢复会带回保存的工作目录、workspace roots 和沙箱权限。要覆盖这些设置，`-C` 或沙箱选项必须放在 `resume` 子命令之前；`--add-dir` 放在前面可以扩展 workspace roots。`--ephemeral` 不持久化 session rollout 文件。来源：[Non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode)。

【文档】Codex 支持命名 profile：`--profile <name>` 会叠加 `$CODEX_HOME/<name>.config.toml`。配置优先级从高到低为：命令行 / `--config` 覆盖、可信项目配置（最近目录优先）、所选 profile、个人配置、云端下发的 workspace 默认、系统配置、应用默认。来源：[Config basics](https://learn.chatgpt.com/docs/config-file/config-basic)。本机 `codex --help` 也确认 `-p/--profile` 与 `-c/--config`。

### 2.3 审批、沙箱与 Windows 行为

【文档】Codex 的沙箱模式是 `read-only`、`workspace-write`、`danger-full-access`；审批策略是 `on-request` 或 `never`。这是两个独立控制：沙箱决定“能做什么”，审批决定“什么时候向用户要更多权限”。非交互模式不会弹审批；`approval_policy = "never"` 只是不再请求升级，沙箱限制仍然存在；`danger-full-access` 才会移除项目目录限制。`--approve-for-me` 用自动审查来路由审批请求，并使用 workspace-write 沙箱。来源：[Non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode)、[Config basics](https://learn.chatgpt.com/docs/config-file/config-basic)、[Windows sandbox](https://learn.chatgpt.com/docs/windows/windows-sandbox)。

【文档】Windows 原生沙箱有三种实现：

- `mxc`：推荐，使用 Microsoft Execution Containers 做进程隔离；不需要管理员、额外 Windows 账户或本地防火墙规则。消费级桌面会在兼容设备上自动优先选择；其他部署可用 `features.prefer_mxc = true`。MXC 需要 Windows 11 24H2 build 26100.9278+ 或 25H2 build 26200.9278+，并且 build 号满足不等于实际可用。
- `elevated`：首选的 legacy 方案；首次 provision 需要管理员批准，之后沙箱命令以低权限账户运行；靠独立低权限账户、文件 ACL、防火墙和本地安全策略隔离；IT 可以代无管理员权限的员工 provision。
- `unelevated`：次级 legacy 方案；用当前账户的 restricted token + ACL；网络隔离较弱，不支持按路径拒绝读取；是否可用取决于组织策略。

文档建议 Windows 11 作为基线，Windows 10 1809+ 为尽力支持；需要 `winget`；原生沙箱优先于 WSL，只有在需要 Linux 工具链或原生沙箱不满足时才用 WSL。MXC 会在前台命令结束后终止残留子进程，可能影响 detached server。来源：[Windows sandbox](https://learn.chatgpt.com/docs/windows/windows-sandbox)。

【本机】`codex doctor` 在本机报告：`sandbox backend elevated`、文件系统受限、网络受限、approval `OnRequest`；并警告 Microsoft Defender 可能干扰 Codex，建议为 Codex 及其 helper 添加排除项。也就是说，本机当前走的是 elevated legacy 沙箱，不是 MXC。对 Clip Agent 来说，这意味着 ffmpeg/ffprobe、Python 子进程、临时文件目录和网络访问都要在这个沙箱策略下逐项验证。

【推断】`codex exec` 是前台同步进程，没有文档化的“后台继续跑”模式；长任务应拆成阶段化调用，用 `exec resume` 或外部进程管理器恢复。Codex 还有 `queue`、`app-server`、`cloud` 等命令，但它们不是 `codex exec` 的轻量后台替代，MVP 不必引入。

### 2.4 MCP、AGENTS.md 与 Skills

【文档】MCP 用 `codex mcp add/list/get/remove/login/logout` 管理；配置写在 `~/.codex/config.toml` 的 `[mcp_servers.<name>]`，可信项目也可用 `.codex/config.toml`。支持 STDIO 子进程和 Streamable HTTP，支持 bearer、header、OAuth（CIMD/DCR/预注册客户端）等认证。工具可按 server 或单个工具做 allow/deny；启动和工具调用默认超时分别为 10 秒和 60 秒。来源：[Model Context Protocol](https://learn.chatgpt.com/docs/extend/mcp)。

【文档 / 推断】MCP 页面本身没有明说 `codex exec`；但非交互页面的 JSONL item 类型明确包含 `mcp_tool_call`，说明 exec 会话可以产生 MCP 工具调用。保守结论：MCP 在 exec 中“有文档依据但非专页明说”，spike 要实测一次。

【文档】`AGENTS.md` 是 Codex 的项目/全局指令机制。启动时从 `CODEX_HOME`（默认 `~/.codex`）读 `AGENTS.override.md` 或 `AGENTS.md`，然后从项目根（通常是 Git root）向当前目录逐层查找；每个目录最多取一个文件，优先 `AGENTS.override.md`，其次 `AGENTS.md`，再其次 `project_doc_fallback_filenames`。全局在前、项目在后，越靠近 cwd 的越优先；合并预算默认 32 KiB（`project_doc_max_bytes`）。`codex exec` 也走同一套发现逻辑（文档用 `codex exec` + 自定义 `CODEX_HOME` 演示过）。来源：[Custom instructions with AGENTS.md](https://learn.chatgpt.com/docs/agent-configuration/agents-md)。

【文档】Codex 的 Skills 是“一个含 `SKILL.md` 的目录 + 可选 scripts/references/assets/agents”。`SKILL.md` frontmatter 至少要有 `name` 和 `description`。发现路径：

- 仓库：工作目录及其祖先到 Git root 的 `.agents/skills`；
- 用户：`$HOME/.agents/skills`；
- 管理员：`/etc/codex/skills`；
- 系统：Codex 自带技能。

Codex 先把每个 skill 的 name/description/path 作为 catalog 放进上下文（默认不超过上下文 2%，上下文未知时 8,000 字符 fallback，`skills.max_context_tokens` 可调到 10,000），选中后再读完整 `SKILL.md`。显式调用用 `/skills` 或 `$skill-name`；默认也可按 description 隐式匹配；`agents/openai.yaml` 里的 `policy.allow_implicit_invocation: false` 可关闭隐式调用。来源：[Build skills](https://learn.chatgpt.com/docs/build-skills)。

【本机】0.171.0 的二进制同时包含 `.agents/skills` 和 `.codex/skills` 字符串；本机 `~/.codex/skills` 实际存在，里面是插件 symlink 和内置 `.system`。`codex debug prompt-input "Reply with OK"` 的模型可见 prompt 里确实有 `### Available skills` 段，并出现了内置 `documents` 技能；这说明当前安装会加载 skills catalog，而不是只有文档支持。

【文档 / 推断】Codex 的 skills 文档没有明确写“`codex exec` 支持 skill 调用”。不过 exec 与交互模式共用同一套模型 prompt 和技能加载栈，本机 debug 渲染也看到了 catalog。建议在 spike 中用 `codex exec` 显式 `$skill-name` 跑一次，确认 exec 下能读取并执行 `SKILL.md`，不要把这个当成已完全文档化的事实。

### 2.5 图片输入与“看帧”

【文档】Codex 支持 `-i` / `--image` 附加本地图片，支持 PNG/JPEG；多张图用逗号分隔路径或重复 `--image`。官方 image inputs 页演示了 `codex -i screenshot.png "Explain this error..."` 和 `codex --image before.png,after.png "Compare these states"`，但没有点名 `view_image` 工具。来源：[Image inputs](https://learn.chatgpt.com/docs/image-inputs)。

【本机】`codex debug prompt-input` 的模型可见工具定义里明确有：

```text
### `view_image`
View a local image file from the filesystem when visual inspection is needed.
Use this for images already available on disk.

declare const tools: { view_image(args: {
  // Local filesystem path to an image file.
  path: string;
}): Promise<{ image_url: string }>; };
```

`codex features list` 中 `view_image` 为 `stable true`。这意味着模型在运行中可以让工具读取 ffmpeg 抽出的帧，而不只是把图片塞进初始 prompt；`codex exec` 的 `-i` 只是初始附加，`view_image` 才是“迭代看帧”的关键。官方页没有点名这个工具，但本机模型 prompt 是直接证据。需要说明：本机验证的是共享的 prompt 构建路径；`codex exec` 是否同样暴露 `view_image`，仍应在 spike 中用 exec 实测，不能只凭交互式 debug 下结论。

### 2.6 模型、上下文与价格

【文档】Codex 当前推荐模型与上下文：

| 模型 | 模型 ID | Codex 默认上下文 | 文档说明 |
|---|---|---:|---|
| GPT-6.2 Astra | `gpt-6.2-astra` | 272,000 | 可配置到 1M |
| GPT-6.2 Sol | `gpt-6.2-sol` | 500,000 | 可配置到 1M |
| GPT-6.1 Sol | `gpt-6.1-sol` | 500,000 | Codex/Work 默认 500K |
| GPT-6.1 Terra | `gpt-6.1-terra` | 文档未给 | CLI 需 0.159.0+ |
| GPT-6 Luna | `gpt-6-luna` | 文档未给 | 轻量/低成本 |

来源：[Models](https://learn.chatgpt.com/docs/models)。

【本机】`codex debug models` 的本机 catalog 给出：`gpt-6.2-sol`、`gpt-6.1-terra`、`gpt-6.1-sol` 的 `context_window` 为 500,000；`gpt-6.2-astra`、`gpt-6-astra`、`gpt-6-sol`、`gpt-6-luna` 为 272,000；所有模型的 `max_context_window` 都是 872,000，`effective_context_window_percent` 为 95%。官方文档说“可配置到 1M”，本机 catalog 的 872K 上限与之口径不同；这可能是输出预留/压缩余量，也可能是本机版本与文档版本差异。**不要按 1M 做预算，spike 要实测 500K/872K 下的行为。**

【文档】API 侧 GPT-6.1 Sol 是 1,050,000 总上下文、922,000 输入上限、128,000 输出；输入 $2/MTok、缓存输入 $0.10/MTok、输出 $10/MTok。输入超过 272K 时，整个请求按输入 2x、输出 1.5x 计费。GPT-6 Luna 是 $0.10/$0.50，1,050,000 上下文，128K 输出，同样有 272K 阈值。来源：[GPT-6.1 Sol](https://developers.openai.com/api/docs/models/gpt-6.1-sol)、[GPT-6 Luna](https://developers.openai.com/api/docs/models/gpt-6-luna)。

【文档 / 厂商】Codex 包含在 ChatGPT 计划里：Free $0、Go $8/月、Plus $20/月、Pro $100/$200/$500 每月、Business $20/用户/月（年付，最少 2 人）、Enterprise 议价。Plus/Standard Business 的估算消息数（每 5 小时）例如 GPT-6.1 Sol 为 15–160 条、GPT-6.2 Sol 为 17–180 条、GPT-6 Luna 为 350–3,000 条；页面明确说这些是估算而非硬上限。Pro “当前没有 5 小时限制”，但仍有每周限制。购买 credits 的标准速度费率另列（GPT-6.1 Sol：输入 50 / 缓存 2.5 / 输出 250 credits/MTok）；API-key 会话按 API 价格单独计费，不占 ChatGPT 额度。来源：[Codex pricing](https://learn.chatgpt.com/codex/pricing)。

【文档】`codex exec` 默认复用已保存的 CLI 登录；单次调用可用 `CODEX_API_KEY=<api-key> codex exec ...` 覆盖。CI 场景推荐 `openai/codex-action` 和 API proxy，不要把 API key 暴露给仓库代码。来源：[Non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode)。

## 3. Claude Code / Claude Agent SDK：文档与本机验证

### 3.1 Headless 与结构化输出

【文档】`claude -p` 是非交互入口；`--output-format` 支持 `text`（默认）、`json`（单结果）、`stream-json`（NDJSON 流）。`json` 结果包含 `result`、`session_id`、`total_cost_usd` 和按模型成本；`--json-schema` 可以要求符合 JSON Schema 的 `structured_output`。脚本可以按退出码分支，失败会以非零退出；stdin 管道上限 10 MB，超过要改成文件路径。来源：[Run Claude Code programmatically](https://code.claude.com/docs/en/headless)。

【文档】`--bare` 是推荐的脚本/SDK 启动模式，会跳过 hooks、skills、plugins、MCP、CLAUDE.md 等自动发现，启动更快；但 **`--bare` 不读订阅 OAuth/keychain，必须用 `ANTHROPIC_API_KEY` 或 `apiKeyHelper`**。如果目标是“用 Claude 订阅跑、把边际成本压到 0”，不要加 `--bare`。来源同上。

【本机】2.1.332 的 `claude --help` 确认 `-p`、`--output-format`、`--json-schema`、`--max-budget-usd`、`--autocompact`、`--permission-mode`、`--permission-prompts`、`--resume`、`--continue`、`--bare` 等均存在。`claude doctor` 报告版本 2.1.332、平台 win32-x64、搜索正常；但检测到自定义 `ANTHROPIC_BASE_URL`，且“未登录 claude.ai / claude.ai subscription auth not active”。这意味着本机 Claude Code 当前走的是 API/代理路径，不是订阅路径；要用订阅价格跑 headless，需要先恢复官方登录并去掉自定义 base URL。

### 3.2 会话恢复与配置

【文档】headless 下可以用 `--continue` 继续当前目录最近一次会话，或从 JSON 输出里取 `session_id`，再用 `--resume <id>` 继续；也可以跨目录按 session ID 查找，但会话文件必须在本机。Agent SDK 提供 `resume`、`forkSession`、`continue` 等选项；会话默认写到 `~/.claude/projects/<encoded-cwd>/*.jsonl`，跨机器可用 `SessionStore` 或手动搬 transcript。来源：[Headless](https://code.claude.com/docs/en/headless)、[Work with sessions](https://code.claude.com/docs/en/agent-sdk/sessions)。

【文档】Claude Code 没有 Codex 那种“命名 profile”概念，而是分层 settings：managed > 命令行 `--settings` > project local > shared project > user。`--settings` 可以传 JSON 或文件，只影响当前会话；`--setting-sources` 可选择加载哪些层。来源：[Settings files and precedence](https://code.claude.com/docs/en/settings)。

### 3.3 权限、Hooks 与无人值守

【文档】`claude -p` 在 2.1.302+ 默认进入 Manual 权限模式；需要审批但无人可问的调用会被拒绝，除非你用 `--allowedTools` 预先允许、用 `--permission-mode acceptEdits/auto/dontAsk/bypassPermissions` 设基线，或用 `PermissionRequest` hook / `--permission-prompt-tool` 处理。`--permission-prompts none` 适合完全无人值守：任何需要人工的请求都直接拒绝，不再等待。来源：[Headless](https://code.claude.com/docs/en/headless)。

【文档】Hooks 在 `-p` 下会运行；事件包括 `SessionStart/SessionEnd`、`PreToolUse/PostToolUse`、`PermissionRequest`、`SubagentStart/Stop`、`PreCompact/PostCompact`、`ConfigChange` 等。Windows 上 command hook 有两种形式：设置 `args` 时走 exec form，不设置 `args` 时走 shell form；shell form 默认 Git Bash，找不到 Git Bash 则 PowerShell；`.cmd`/`.bat` shim 不能被无 shell 地 spawn，建议用真实 `node` + script 路径。来源：[Hooks reference](https://code.claude.com/docs/en/hooks)。

### 3.4 MCP 与 Skills

【文档】MCP 可用 `--mcp-config` 传 JSON 文件/字符串，项目也可用 `.mcp.json`；`--strict-mcp-config` 只加载命令行指定的 server。`-p` 下不能显示项目 server 审批提示，会直接加载项目级 server；OAuth 需要先在交互环境 `claude mcp login`，因为 `-p` 没有 `/mcp` 面板。工具搜索默认开启，MCP 工具定义是延迟加载的；一次性 `claude -p` 不会获得 server-side MCP task。来源：[MCP](https://code.claude.com/docs/en/mcp)。

【文档】Skills 是含 `SKILL.md` 的目录，可放 reference/scripts；发现路径包括 `~/.claude/skills`、`.claude/skills`、enterprise managed、嵌套目录、`--add-dir` 目录、plugin skills。**`claude -p` 和 Agent SDK 明确支持 skills**；`claude -p "/review-changes error handling"` 会加载 skill。注意：在 `-p` / SDK 中，一行只加载第一个 skill，其余作为参数；forked skill 在非交互模式下会等待完成。压缩后每个 skill 最多保留 5,000 tokens，总预算 25,000 tokens，优先最近调用的。来源：[Agent Skills](https://code.claude.com/docs/en/skills)。

### 3.5 图片与上下文

【文档】Read 工具会把 PNG、JPEG、GIF、WebP 作为视觉内容返回，而不是原始字节；Claude Code 会对大图做缩放/重编码以适配模型限制，Read 拒绝超过 128 MB 的图片，并提示先缩小。也就是说，agent 在 `claude -p` 运行中可以直接 `Read` ffmpeg 抽出的帧，看到画面后再决定下一帧/下一个候选。来源：[Tools reference](https://code.claude.com/docs/en/tools-reference)。

【文档】Fable、Sonnet 5+、Haiku 5.5、Opus 4.7+ 默认 1M 上下文；Opus 4.6/Sonnet 4.6 需要 `[1m]` variant。Claude Code 会自动压缩，`/compact` 可带 focus，`/autocompact 500k` 可提前触发；压缩后系统提示、项目根 CLAUDE.md、auto memory、skill 描述、plan、最近最多 5 个文件等会重新注入，skill body 有 5k/token 上限和 25k 总预算。来源：[Context window](https://code.claude.com/docs/en/context-window)、[Model config](https://code.claude.com/docs/en/model-config)。

【文档】子代理有独立 context window，默认看不到主会话历史；可以并行，默认并发上限 20（`CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS`），`claude -p` 下也能用；子代理默认继承主会话模型，可按 agent 定义或环境变量指定更便宜的模型。来源：[Subagents](https://code.claude.com/docs/en/sub-agents)。

### 3.6 模型、价格与本机认证

【文档】当前 Claude 模型与 API 价格（每百万 token）：

| 模型 | 上下文 | 输入 | 输出 | 备注 |
|---|---:|---:|---:|---|
| Claude Opus 5.5 | 1M | $4 | $20 | 1M 全窗口标准价 |
| Claude Sonnet 5.5 | 1M | $2 | $10 | 性价比档 |
| Claude Haiku 5.5 | 1M | $0.10（≤100K 输入）/ $0.50（>100K） | $0.50 / $2.50 | 超 100K 输入涨价 |
| Claude Fable 5.2 | 1M | $8 | $40 | 旗舰 |

来源：[Claude pricing](https://platform.claude.com/docs/en/about-claude/pricing)。4.6 及以后（Haiku 5.5 除外）的 1M 上下文按标准价计费，不额外收长上下文费。

【文档 / 厂商】订阅：Pro $20/月（年付折合 $17/月）、Max $100/月、Ultra $200/月；Team Standard $25/席/月（年付 $20）、Premium $125/月（年付 $100）；Enterprise $20/席/月 + API 费率用量。Pro 有 5 小时和每周 caps；Max 是 Pro 的 5 倍；Ultra 是 Pro 每周的 10 倍，验证账户无 5 小时 cap。Claude Code 订阅内含 usage；API/Console 按 token 计费。来源：[Claude pricing](https://claude.com/pricing)、[Manage costs](https://code.claude.com/docs/en/costs)。

【文档】Agent SDK 文档明确：**未经 Anthropic 事先批准，第三方开发者不得在自己的产品中提供 claude.ai 登录或 rate limits；应使用 API key**。这是“用 Agent SDK 做成对外产品”的限制；个人自用 CLI `claude -p` 走订阅是另一条路径。来源：[Agent SDK overview](https://code.claude.com/docs/en/agent-sdk/overview)。

【文档】成本可见性：`--output-format json` 的 `total_cost_usd` 是客户端按 list price 估算，续接会话会带上之前的总花费；`--max-budget-usd` 可以在 API 调用达到预算时停止。注意 `--bare` 下订阅 OAuth 不生效，必须 API key。来源：[Headless](https://code.claude.com/docs/en/headless)、[Manage costs](https://code.claude.com/docs/en/costs)。

## 4. 多小时任务的上下文管理

### 4.1 为什么上下文不是首要瓶颈

2–4 小时日语直播的转写文本，粗估 5 万–15 万 token 量级；如果只看转写，500K/1M 窗口都放得下。真正吃 context 的是：抽出的帧（每张图约 1–2K token）、agent 的推理/工具输出、反复试错、以及把整段转写一次性塞进去。正确做法不是“买更大窗口”，而是：

- 用 Python 先把 VOD 切成固定长度窗口，建可检索的 transcript index；
- agent 只读候选窗口附近的转写和少量帧；
- 把候选、分数、帧路径、翻译、渲染状态写进文件，不依赖对话记忆；
- 每个阶段可重入，失败只重跑该阶段。

### 4.2 两家 harness 免费给什么

【文档】Codex：

- `model_context_window` 可覆盖上下文窗口；`model_auto_compact_token_limit` 控制自动压缩阈值；`compact_prompt` / `experimental_compact_prompt_file` 可改压缩提示；`PreCompact` / `PostCompact` hooks 可在压缩前后做事。来源：[Config reference](https://learn.chatgpt.com/docs/config-file/config-reference)。
- 子代理默认启用，独立线程、并行、汇总，适合把“读大量转写/日志”的噪声放到子线程。来源：[Subagents](https://learn.chatgpt.com/docs/agent-configuration/subagents)。
- `codex exec resume` 保留会话上下文；`AGENTS.md`/skills 提供跨轮的稳定指令。来源：[Non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode)、[AGENTS.md](https://learn.chatgpt.com/docs/agent-configuration/agents-md)。

【文档】Claude Code：

- 自动压缩 + `/compact` + `/autocompact`；压缩后保留系统提示、CLAUDE.md、auto memory、skill 描述、plan 和最近文件。来源：[Context window](https://code.claude.com/docs/en/context-window)。
- 子代理独立 context、并行、`-p` 可用；适合把抽帧检查、长日志分析拆出去。来源：[Subagents](https://code.claude.com/docs/en/sub-agents)。
- 会话持久化 + `--resume` + Agent SDK `resume/fork`；CLAUDE.md/auto memory 跨会话。来源：[Sessions](https://code.claude.com/docs/en/agent-sdk/sessions)、[Memory](https://code.claude.com/docs/en/memory)。

### 4.3 必须自己建的东西

| 能力 | harness 是否免费给 | Clip Agent 要做什么 |
|---|---|---|
| 媒体探测/转码 | 否 | `ffprobe`/`ffmpeg` 封装；统一 16k mono wav、帧率、时长 |
| 日语 ASR | 否 | faster-whisper / Whisper API / 其他；输出带时间戳的 segment |
| 转写索引 | 否 | 固定窗口 + 关键词/向量索引；让 agent 按时间或语义检索 |
| 候选检测 | 否 | 规则（音量、弹幕密度、笑声、关键词）+ LLM 复核；输出候选 JSON |
| 抽帧/拼图 | 否 | 按候选时间抽 3–10 帧，必要时做 contact sheet |
| 看帧判断 | 是（Claude Read / Codex view_image） | 让 agent 对帧做“是否可剪、字幕安全区、画面信息”判断 |
| 翻译 | 否 | 日语→简体中文；术语表/人名表；时间轴对齐 |
| 字幕渲染 | 否 | ASS 字幕 + ffmpeg burn-in；字体/换行/描边 |
| 状态与重试 | 部分（session/compaction） | `manifest.json` 或 SQLite；内容 hash、阶段状态、幂等 |
| 成本控制 | 部分（Claude cost 字段 / Codex token usage） | 每阶段 token 预算、帧数上限、模型分级 |
| 进程管理 | 否 | 超时、日志、崩溃恢复、Windows 进程树清理 |

### 4.4 Anthropic 对长任务的经验

【厂商】Anthropic 的 “Effective harnesses for long-running agents” 明确说：**compaction 不足以解决跨 session 连续性**；失败模式包括一次性做太多、context 中途耗尽、把部分完成误认为完成、没验证就宣称成功。它建议 initializer agent 先建环境/验收标准，后续 coding agent 每次只做一个 feature、验证、记录；持久化工件包括 JSON checklist、`claude-progress.txt`、Git commit、`init.sh`。文章自己也说这主要验证于 Web 开发，其他领域是否适用仍待验证。来源：[Effective harnesses for long-running agents](https://www.anthropic.com/engineering/effective-harnesses-for-long-running-agents)。

【厂商】“Building agents with the Claude Agent SDK” 把工作流概括为 gather context → take action → verify work → repeat；强调文件系统/agentic search 比 embedding 检索更可控，子代理用于并行和 context 隔离；但这篇文章没有给出受控基准或成本对比。来源：[Building agents with the Claude Agent SDK](https://claude.com/blog/building-agents-with-the-claude-agent-sdk)。

对 Clip Agent 的直接翻译：不要试图让 agent 一次性“看完 4 小时”。让 initializer 建 `manifest` 和候选 schema，worker 每次只处理一个候选窗口，写回状态；下一次 resume 从 manifest 继续。Anthropic 的这套经验与具体运行时无关，Codex/Claude 都适用。

## 5. Windows 实战坑

### 5.1 Codex

- **默认只读。** `codex exec` 默认不能写文件；抽帧、渲染、写 manifest 必须 `--sandbox workspace-write`。要联网（翻译 API、下载模型）通常需要 `danger-full-access` 或配置网络权限；文档建议把 full-access 放在隔离 runner/容器里，不建议在主力机直接全开。来源：[Non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode)。
- **Git 仓库要求。** `G:\clip agent` 目前不是 Git 仓库；`codex exec` 会要求 Git，除非 `--skip-git-repo-check`。先 `git init` 更稳，也能让 `apply`/diff 类功能可用。
- **项目信任。** 项目级 `config.toml`/MCP 只有在项目被信任时才加载；`--trust` 会持久化信任，`--ignore-user-config` 不能和 trust 同用。来源：[Non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode)。
- **沙箱后端。** 本机 `codex doctor` 报 `elevated`；MXC 需要特定 Win11 build，elevated 首次需要管理员 provision。若 ffmpeg/ffprobe 在沙箱子进程里找不到或写不了临时目录，先查 permission profile、`/status`、`/debug-config` 和 sandbox log。来源：[Windows sandbox](https://learn.chatgpt.com/docs/windows/windows-sandbox)。
- **Defender。** `codex doctor` 警告 Microsoft Defender 可能干扰 Codex，建议为 Codex 及 helper 添加证书/路径排除；这不是代码问题，是部署问题。
- **长任务。** `codex exec` 是前台同步调用；没有文档化的后台模式。4 小时 VOD 不要塞进一个 exec 调用，按阶段拆，失败用 `exec resume` 或重新跑该阶段；`--ephemeral` 会放弃会话持久化，不适合要恢复的长任务。来源：[Non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode)。

### 5.2 Claude Code

- **原生 Windows 无沙箱。** 官方明确：Bash sandbox 只在 macOS/Linux/WSL2 支持；“On native Windows, Claude Code runs commands unsandboxed. To use the sandbox on a Windows machine, run Claude Code inside a WSL2 distribution.” 如果 Clip Agent 要跑不可信命令，WSL2 更稳；如果只跑自己的 ffmpeg 脚本，原生 Windows 可以接受，但要靠权限规则和目录隔离。来源：[Sandboxing](https://code.claude.com/docs/en/sandboxing)、[Setup](https://code.claude.com/docs/en/setup)。
- **Git Bash 可选但 Bash 工具需要它。** 官方说 Git for Windows 是可选的；没有它时 Claude Code 用 PowerShell 工具，有它时用 Git Bash。若 Bash 工具找不到 Git Bash，可在 settings 里设 `CLAUDE_CODE_GIT_BASH_PATH`。来源：[Setup](https://code.claude.com/docs/en/setup)。
- **Hooks 的 Windows 细节。** command hook 设 `args` 走 exec form，不设走 shell form；shell form 默认 Git Bash，找不到则 PowerShell；`.cmd`/`.bat` shim 不能无 shell spawn；PowerShell 里用 `&` 调用脚本，不要只写带引号的路径。来源：[Hooks](https://code.claude.com/docs/en/hooks)。
- **`-p` 没有信任提示。** 非交互运行不会显示 workspace trust 对话框，项目 `.claude/settings.json` 的 hooks 和 `.mcp.json` 的 server 会加载；这在跑陌生仓库时有风险。来源：[Headless](https://code.claude.com/docs/en/headless)、[MCP](https://code.claude.com/docs/en/mcp)。
- **默认 Manual 模式。** 无人值守必须显式允许工具或设 permission mode，否则需要审批的调用会被拒；不要假设 `-p` 会自动批准。来源：[Headless](https://code.claude.com/docs/en/headless)。
- **后台等待。** `claude -p` 会等待它启动的后台命令/子代理，默认空闲 10 分钟后停止并丢弃部分结果；可用 `CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS` 调整，`--max-budget-usd` 达到预算会停掉剩余后台工作。`--bg` 不能和 `-p` 同用。来源：[Headless](https://code.claude.com/docs/en/headless)。
- **本机认证现状。** `claude doctor` 显示自定义 `ANTHROPIC_BASE_URL`、未登录 claude.ai；这意味着当前是 API/代理计费，不是订阅计费。要用 Claude 订阅跑 MVP，先恢复官方登录并确认 `claude.ai subscription auth active`。

### 5.3 两者共通

- **路径带空格。** 工作目录 `G:\clip agent` 本身带空格；所有 subprocess 参数用列表传递，不要拼 shell 字符串；在 Git Bash 里用 `/g/clip agent/...`，在 PowerShell 里用 `& "G:\clip agent\..."`。这是【推断/工程实践】，不是文档承诺。
- **长路径/Unicode。** ffmpeg、ASS 字幕、Python 临时文件都容易在中文路径/空格上出问题；统一用短英文临时目录（如 `G:\clip agent\work\`）和绝对路径，输出清单里存绝对路径。
- **进程树。** 两个 CLI 都会 spawn 子进程；Windows 上取消任务要 `taskkill /T` 或 Job Object，避免 ffmpeg 残留。这是【推断】，文档只给了 Unix 的 SIGTERM 行为。
- **日志。** Codex 用 `--json` JSONL；Claude 用 `--output-format stream-json`；两者都可以把事件流落盘，便于失败重放和成本统计。
- **不要用 MCP 包核心媒体工具。** Claude 成本文档明确建议优先用 CLI 工具而不是 MCP，因为 MCP 的 tool 定义会占 context；Clip Agent 的 ffmpeg/ffprobe/ASR 用 Python CLI 即可，MCP 只留给外部服务（如 Notion、云存储）。来源：[Manage costs](https://code.claude.com/docs/en/costs)。

## 6. 对 Clip Agent MVP 的含义

### 6.1 三个维度上的取舍

**(a) “读转写 → 决定抽帧 → 看图 → 迭代”**

- **Claude Code 更直接。** Read 工具在运行中读本地图片是官方文档明确写的，`-p` 下 skills 也明确支持；你可以写一个 `clip-review` skill，让 agent 对候选窗口抽 5 帧、逐帧 Read、给出“可剪/不可剪 + 理由 + 时间码”。这是三者中最短的路径。来源：[Tools reference](https://code.claude.com/docs/en/tools-reference)、[Skills](https://code.claude.com/docs/en/skills)。
- **Codex 也成立，但要 spike 一次。** `view_image` 已在模型 prompt 中（本机 debug 证据），`-i` 可附加初始图，skills catalog 也在 prompt 中；`codex exec` 的 skills 支持没有专页明说，需要用显式 `$skill` 验证。若这一点通过，Codex 的“看帧迭代”与 Claude 基本同档，且多了原生 Windows 沙箱。
- **结论：** 若把“看帧”作为第一优先级，Claude 的文档确定性更高；若你愿意花半天验证 Codex，Codex 也能做。

**(b) 可恢复的长任务**

- **Codex 更简单。** `codex exec resume --last` 一条命令就能继续，恢复 cwd/workspace roots/sandbox 权限；JSONL 事件流适合脚本消费。缺点是没有 Claude 那种 SDK 级的 session/fork/cost API。来源：[Non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode)。
- **Claude 更可编程。** Agent SDK 的 `resume`/`forkSession`、session JSONL、`total_cost_usd`、`--max-budget-usd`、hooks 都适合做成一个 Python 调度器；`claude -p` 也能直接 resume。缺点是原生 Windows 无沙箱、默认 Manual 模式要显式授权。来源：[Sessions](https://code.claude.com/docs/en/agent-sdk/sessions)、[Headless](https://code.claude.com/docs/en/headless)。
- **共同点：** 两家都只保存“对话”，不保存“业务状态”。Clip Agent 必须自己维护 manifest/候选/帧/翻译/渲染状态；否则 resume 回来仍不知道哪些片段已处理。Anthropic 的 harness 文章也明确说 compaction 不够，要有 progress artifacts。来源：[Effective harnesses](https://www.anthropic.com/engineering/effective-harnesses-for-long-running-agents)。

**(c) 低边际成本**

- **订阅档：** Codex Plus $20/月、Claude Pro $20/月，都是最便宜的入口。Codex Plus 的 GPT-6.1 Sol 估算 15–160 条/5 小时；Claude Pro 有 5 小时/每周 caps，但没有公开固定消息数。Codex Pro $100/月“无 5 小时限制”（仍有周限制）；Claude Max $100/月是 Pro 的 5 倍。对“偶尔跑一个 4 小时 VOD”的个人项目，$20 档通常够；如果要连续跑很多 VOD，Codex Pro 的“无 5 小时限制”更直观，Claude Max 的倍数则取决于实际 token 消耗。来源：[Codex pricing](https://learn.chatgpt.com/codex/pricing)、[Claude pricing](https://claude.com/pricing)。
- **API 档：** GPT-6.1 Sol $2/$10、Claude Sonnet 5.5 $2/$10，单价同量级；Opus 5.5 $4/$20 更贵；GPT-6 Luna $0.10/$0.50、Haiku 5.5 $0.10/$0.50 适合做便宜的预筛/分类。真正的成本驱动是“送进去多少转写 + 多少帧 + 多少轮工具调用”，不是单 token 单价。来源：[GPT-6.1 Sol](https://developers.openai.com/api/docs/models/gpt-6.1-sol)、[Claude pricing](https://platform.claude.com/docs/en/about-claude/pricing)。
- **本机现实：** Codex 已配置 ChatGPT 认证，`codex exec` 默认复用登录；Claude Code 当前是自定义 endpoint、未登录 claude.ai。因此“今天就能用订阅跑”的只有 Codex；Claude 要先修认证。来源：本机 `codex doctor`、`claude doctor`。

### 6.2 建议的 MVP 架构

1. **一个 Python CLI `clipkit`**，子命令固定、可测试：
   - `probe`：ffprobe 元数据；
   - `transcribe`：日语 ASR，输出带时间戳的 JSON；
   - `index`：切窗口、建关键词/向量索引；
   - `candidates`：规则 + LLM 预筛，输出候选 JSON；
   - `frames`：按时间抽帧/拼图；
   - `translate`：日语→简体中文，带术语表；
   - `render`：ASS 字幕 + ffmpeg burn-in；
   - `state`：读写 manifest/SQLite，幂等。
2. **一份 `SKILL.md`**（或 CLAUDE.md/AGENTS.md 中的 workflow 段），写清楚：
   - 输入：VOD 路径、输出目录、预算/帧数上限；
   - 步骤：probe → transcribe（缓存）→ candidates → frames → 看帧 → 选定 → translate → render；
   - 输出：符合 JSON Schema 的 clip 列表；
   - 禁止：一次性读完整转写、跳过 state、重复转写。
3. **一个薄运行时适配层**：`run_agent(prompt, cwd, schema, resume_id)`，内部可以调 `codex exec` 或 `claude -p`；业务代码不依赖具体 harness。
4. **默认运行时：**
   - 如果恢复 Claude 订阅登录：优先 Claude Code `claude -p`，因为看帧/技能/子代理/成本字段的文档最完整；
   - 如果不想动 Claude 认证、或需要原生 Windows 沙箱：优先 Codex `codex exec`，先验证 `view_image` + skills in exec；
   - 两者都可以用同一个 `clipkit`，切换成本很低。

### 6.3 快速 spike 必须验证的清单

| # | 验证项 | 通过标准 |
|---|---|---|
| 1 | Codex `exec` 加载项目/用户 skill | 显式 `$clip-review` 能读到 `SKILL.md` 并执行其中步骤 |
| 2 | Codex `view_image` 在 exec 中可用 | agent 对 ffmpeg 新抽出的帧调用 `view_image`，不是只看初始 `-i` |
| 3 | Codex JSONL + schema | `--json` 事件可解析；`--output-schema` 输出通过校验；`turn.completed` 有 token usage |
| 4 | Codex resume | kill 后 `codex exec resume --last` 能继续，且不重复已完成的 ASR/渲染 |
| 5 | Claude `-p` 订阅路径 | 去掉自定义 base URL、登录 claude.ai 后，`claude -p` 不吃 API key；`--output-format json` 有 `total_cost_usd` |
| 6 | Claude skills/images | `claude -p "/clip-review ..."` 能加载 skill；Read 能看帧；`--json-schema` 输出 `structured_output` |
| 7 | Claude resume | `--resume <session_id>` 继续；kill 后不重复已完成阶段 |
| 8 | Windows 沙箱/路径 | Codex MXC/elevated 下 ffmpeg/ffprobe 可执行、可写工作目录；Claude 原生/WSL2 下同样通过；路径含空格/中文不出错 |
| 9 | 成本 | 20 分钟片段实际 token/费用；按 4 小时外推；对比 $20 档限额 |
| 10 | 输出质量 | 5–10 个候选，时间码准确，字幕不乱码/不溢出，翻译可读 |

**决策规则：** 先看硬门槛（1–8 是否全过），再看成本（9）和输出质量（10）。如果两边都过，选“本机认证更顺 + Windows 沙箱更稳”的那边；不要把运行时选择拖成架构决策，`clipkit` 才是资产。

## 7. 来源

**OpenAI / Codex**

- [Codex README](https://github.com/openai/codex)
- [Codex CLI](https://learn.chatgpt.com/docs/codex/cli)
- [Non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode)
- [Build skills](https://learn.chatgpt.com/docs/build-skills)
- [Models](https://learn.chatgpt.com/docs/models)
- [Config basics](https://learn.chatgpt.com/docs/config-file/config-basic)
- [Config reference](https://learn.chatgpt.com/docs/config-file/config-reference)
- [Windows sandbox](https://learn.chatgpt.com/docs/windows/windows-sandbox)
- [AGENTS.md](https://learn.chatgpt.com/docs/agent-configuration/agents-md)
- [MCP](https://learn.chatgpt.com/docs/extend/mcp)
- [Subagents](https://learn.chatgpt.com/docs/agent-configuration/subagents)
- [Image inputs](https://learn.chatgpt.com/docs/image-inputs)
- [Codex pricing](https://learn.chatgpt.com/codex/pricing)
- [GPT-6.1 Sol API](https://developers.openai.com/api/docs/models/gpt-6.1-sol)
- [GPT-6 Luna API](https://developers.openai.com/api/docs/models/gpt-6-luna)

**Anthropic / Claude**

- [Claude Code headless](https://code.claude.com/docs/en/headless)
- [Agent SDK overview](https://code.claude.com/docs/en/agent-sdk/overview)
- [Agent SDK sessions](https://code.claude.com/docs/en/agent-sdk/sessions)
- [Agent Skills](https://code.claude.com/docs/en/skills)
- [Hooks reference](https://code.claude.com/docs/en/hooks)
- [MCP](https://code.claude.com/docs/en/mcp)
- [Subagents](https://code.claude.com/docs/en/sub-agents)
- [Context window](https://code.claude.com/docs/en/context-window)
- [Model config](https://code.claude.com/docs/en/model-config)
- [Tools reference](https://code.claude.com/docs/en/tools-reference)
- [Settings](https://code.claude.com/docs/en/settings)
- [Setup](https://code.claude.com/docs/en/setup)
- [Sandboxing](https://code.claude.com/docs/en/sandboxing)
- [Manage costs](https://code.claude.com/docs/en/costs)
- [Claude pricing](https://claude.com/pricing)
- [Anthropic API pricing](https://platform.claude.com/docs/en/about-claude/pricing)

**Anthropic 工程文章**

- [Building agents with the Claude Agent SDK](https://claude.com/blog/building-agents-with-the-claude-agent-sdk)
- [Effective harnesses for long-running agents](https://www.anthropic.com/engineering/effective-harnesses-for-long-running-agents)

**本机验证**

- `codex --version` / `codex --help` / `codex exec --help` / `codex exec resume --help`
- `codex features list`（`view_image`、`hooks` 等）
- `codex debug prompt-input "Reply with OK"`（`view_image` 工具与 `### Available skills` catalog）
- `codex debug models`（context_window / max_context_window）
- `codex doctor`（ChatGPT 认证、elevated sandbox、Defender 提示）
- `claude --version` / `claude --help`
- `claude doctor`（2.1.332、自定义 ANTHROPIC_BASE_URL、未登录 claude.ai）

调研日期：2026-12-01
