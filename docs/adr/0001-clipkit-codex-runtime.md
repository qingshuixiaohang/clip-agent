# 用 Python 小工具包 + Codex 当大脑，不建 Agent 框架

## Status

superseded by [ADR-0004](0004-claude-code-cli-runtime.md)

## Context

第一版要验证：Agent 能否自己看懂一场直播、选出值得剪的片段。候选做法有三种：复用现成编程 Agent（Codex 或 Claude Code）加一套命令行工具；自建 Agent SDK 运行时；固定流水线加几个模型节点。

## Decision

做一个与运行时无关的 Python 命令行工具包（看视频信息、抽音频切片、语音识别、字幕索引、粗筛、抽帧、翻译、生成字幕与烧录、检查成片、记录进度），再写一份 `SKILL.md` 说明给 Agent 看。MVP 先用 Codex CLI 当大脑：它负责读字幕、查前后文、看画面、比较候选、定起止时间；工具只做确定性的活。第一条启动方式是 `clipkit run <视频>`，内部调 `codex exec`。不建 Agent 框架。

## Considered Options

- **Claude Agent SDK 自建运行时**：可编程性和成本字段更好，但本机 Claude 认证未就绪，且会引入一个第一版不需要的框架。
- **固定流水线 + 模型节点**：便宜可控，但选片的开放判断被写死，验证不了“Agent 自主探索”这个核心问题。

## Consequences

- 工具包是真正资产，换运行时只换薄适配层。
- 动手前要先用半天验证 Codex 在 `exec` 下能加载 skill、能在运行中看新抽的帧。
- 按用户选择，Codex 任务以全权限运行；任务记录里保留它执行过的命令，方便复查。
