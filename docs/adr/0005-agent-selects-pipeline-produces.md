# 选片归 Agent，生产归确定性命令

## Status

accepted

## Context

运行时确定后，接下来的问题是把多少活交给模型。让 Claude Code 从转写一路做到渲染，灵活但不可复现：它可能跳过自检、改坏字幕文件、或在失败时报告成功。反过来把选片也写死成规则，就验证不了「Agent 自主判断」这个 MVP 的核心问题。

## Decision

拆成两段，中间用一份经过校验的**选片记录**连接：

- `clipkit prepare`：确定性备料（任务、音频、转写、粗筛）。
- Agent 只做选片：读候选和前后文、抽帧看画面、用 `clipkit select` 写下起止时间、标题、理由、证据。`select` 校验时间范围、证据非空、候选编号存在，并写入 `artifacts/selection.json`。
- `clipkit produce`：确定性生产（翻译、术语表、三种字幕、烧录、自检），写 `artifacts/report.json` 和 `report.md`。
- `clipkit agent`：`prepare` → `claude -p` 选片 → 外层验证 `selection.json` 存在 → `produce`。外层不解析模型的自然语言结论，只认校验过的产物。
- 整场确实没有可剪片段时，Agent 用 `select --none` 留下理由和证据；外层如实报告「整场不剪」，不硬凑成片。
- 成片自检不合格时，自动带失败项给 Agent 一次重选机会；重选仍失败就停，不无限重试。
- 测试用假 `claude` 可执行文件跑通整条链路，付费调用为 0。

## Considered Options

- **一个 Agent 跑完全部步骤**：实现快，但模型可以绕过自检，失败不可归因，成本难控制。
- **完全固定流水线**：可复现，但把「哪一段值得剪」写死，偏离 MVP 要验证的东西。
- **让 Agent 直接写 selection.json**：少一个命令，但缺少范围、证据、候选编号的机器校验。

## Consequences

- 选片决定可审计：理由、证据、候选编号、置信度都在一个 JSON 里；放弃也有理由和证据。
- 生产失败可以单独重跑；每一步都有输入指纹和产物缓存。一次重选上限把 Agent 成本封顶。
- Agent 只拿到「选片」这一件开放任务，提示词和技能可以写得更窄。
- 无人值守用 `--allowedTools "Bash,Read,Skill,Glob,Grep"` 放行最小工具集；Bash 仍能跑任意命令，理论上可改任务目录外文件，目前靠提示词和人工复查约束，后续可加沙箱。
- 报告由确定性代码生成，模型不能在报告里编造自检结果。
