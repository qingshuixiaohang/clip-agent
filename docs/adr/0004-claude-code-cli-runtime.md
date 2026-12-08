# 运行时改为 Claude Code CLI

## Status

accepted

## Context

ADR-0001 选 Codex CLI 当第一版大脑，前提是 Codex 在 `exec` 下能稳定加载技能、能在运行中看新抽的帧；这两点尚未验证。用户提出可以在本机用 Claude Code（经现有代理）跑，随后做了一次冒烟测试。

## Decision

第一版运行时改用 Claude Code CLI：`clipkit agent` 内部用 `claude -p` 无人值守跑，模型显式指定为 `workbuddy/deepseek-v4.1-flash`（经本机代理 `127.0.0.1:3425`）。`clipkit run` 只负责建任务，不再启动模型。工具包保持与运行时无关，Codex CLI 留作备选。

冒烟测试（2026-12-02）已验证：`claude -p` 能无人值守执行、能用 Read 读取本地图片并正确描述底色与形状、`--output-format json` 返回会话与 `total_cost_usd`。技能加载与断点续跑已于同日验证通过（见 [claude-code-cli-spike.md](../research/claude-code-cli-spike.md)）：项目 `.claude/skills/` 下的技能能被自动触发；STEP1 写入后硬杀进程，`--resume` 能接着做完且不重复；设置 `ANTHROPIC_SMALL_FAST_MODEL` / `ANTHROPIC_DEFAULT_HAIKU_MODEL` 后辅助调用不再走 GPT。

注意：Claude Code 会自动用一个小模型生成会话标题，默认仍是 `codex/gpt-6.1-sol`（单次约 $0.005）。跑正式任务时适配层应同时把 `ANTHROPIC_SMALL_FAST_MODEL` 指到 workbuddy，避免残留 GPT 调用。

实现补充（2026-12-02）：`clipkit agent` 无人值守运行，用 `--allowedTools "Bash,Read,Skill,Glob,Grep"` 只放行选片需要的工具，不整权限全开；写操作通过 `clipkit select` 命令完成，提示词再约束只碰任务目录。Windows 上 npm 安装的 `claude.CMD` 会被解析到同目录下真正的 `claude.exe` 再启动，避免多行中文提示词经过 `cmd.exe` 被拆坏。适配层会给子进程补上 `ANTHROPIC_SMALL_FAST_MODEL` 和 `ANTHROPIC_DEFAULT_HAIKU_MODEL`（用户已设置时不覆盖），辅助调用跟随主模型。测试里用假的 `claude` 脚本验证整条链路，不产生付费调用。

成本记账补充（2026-12-08）：Claude Code 对代理模型返回的 `total_cost_usd` 使用未知价格（实测 `costBasis: unknown`，一次选片报 $1.45，按代理的真实单价约 $0.21）。`clipkit agent` 现在优先用 `usage` 里的 token 数 × `CLIPKIT_AGENT_PRICE_INPUT_PER_1M_USD` / `CLIPKIT_AGENT_PRICE_OUTPUT_PER_1M_USD`（未配置时跟随 LLM 单价）计算花费，只有单价未配置时才退回 `total_cost_usd`。Claude Code 的 `--max-budget-usd` 仍按它自己的计价执行，因此单次运行会比任务预算更早停；任务预算按真实花费累计，重试可以继续。

## Considered Options

- **Codex CLI**：已登录 ChatGPT 订阅、Windows 原生沙箱；但 `exec` 下的技能加载与新帧查看未验证，需要半天探路。
- **Claude Code + Claude 官方订阅**：本机未登录，需要额外认证。

## Consequences

- 第一块已完成：技能加载、硬杀续跑、辅助模型切换均通过（约半小时，花费约 $0.28）。
- 大脑换成 DeepSeek workbuddy 模型；视觉能力经实测可用（能读帧并描述画面），变的是外壳和启动参数，GPT 不再参与正式任务。
- 冒烟测试单次花费约 $0.08–0.14（含固定系统提示开销），正式任务必须记账；$3 预算需按实测复核。
