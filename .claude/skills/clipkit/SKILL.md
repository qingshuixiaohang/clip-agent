---
name: clipkit
description: 从一场日语 VTuber 直播录播里选出一个值得剪的时刻，并产出带日语/简体中文双语字幕的成片。用户给出视频、要求自动切片，或让你在 clipkit 任务里选片时使用。
---

# ClipKit 选片流程

这个项目把「选片」交给 Agent，把转写、翻译、字幕、渲染和自检交给确定性命令。你的唯一创作决定是：**选哪一段，以及为什么**。所有命令都在项目根目录运行，前面加 `uv run clipkit`。

## 铁律

- 只能用任务目录里的真实转写和真实画面作证据，不能编造台词、画面或时间。
- 不要用「音量变大」「喊了一声」当唯一理由。要看前后文是否完整、能不能独立看懂。
- 不要手动改 `transcript.json`、`candidates.json`、`selection.json`；要改选择就重新运行 `select`。
- 不要删除任务目录里的中间产物；它们是验收证据。
- 选完片段后，除非用户明确要求继续，否则只运行到 `select` 为止，不要自己跑翻译和渲染。

## 第一步：看材料

```bash
uv run clipkit state "<任务目录>"
uv run clipkit index "<任务目录>" --start 0 --end 600 --json
```

`state.json` 里每个步骤都有状态、产物和花费。候选窗口在 `<任务目录>/artifacts/candidates.json`：

```bash
uv run clipkit index "<任务目录>" --keyword "关键词" --context 30 --json
```

粗筛分数只是参考，不是结论。重点读候选窗口前后的转写，确认前因后果。

## 第二步：看画面

对每个有兴趣的区间抽 6-12 帧：

```bash
uv run clipkit frames "<任务目录>" --start 120 --end 210 --count 8 --width 640 --json
```

命令会返回 JPEG 的绝对/相对路径。用 Read 工具逐张打开看：人物在不在画面里、有没有关键演出、字幕/UI 是否遮挡。选择的证据里至少要有一条画面描述。

## 第三步：记录选择

格式：

```bash
uv run clipkit select "<任务目录>" \
  --start 123.4 --end 201.0 \
  --title "一句话标题" \
  --reason "为什么这一段能独立看懂、为什么值得剪" \
  --evidence "00:02:03 主播说了『……』" \
  --evidence "00:02:50 画面出现……" \
  --candidate c003 \
  --confidence 0.8
```

规则：

- `--start` / `--end` 用秒，可以带小数；片段建议 20-90 秒，最短 10 秒，不设硬上限。超过 15 分钟必须加 `--long-reason` 说明为什么不能剪短。
- `--evidence` 可以写多条，必须是真实转写原句（带时间）或真实画面描述。
- `--candidate` 可选；填了就必须是 `candidates.json` 里存在的编号。
- 如果切点正好落在一句台词中间，工具会自动向外让 0.2 秒，并在记录里标记 `boundaries_adjusted`。
- `--title` 和 `--reason` 用简体中文，写给没看过直播的人看。
- 如果命令报错，按提示修正；不要绕过校验直接写 JSON。
- 只有整场确实没有任何能独立看懂的时刻，才用 `select --none --reason "..." --evidence "..."` 明确记录放弃；拿不准时必须选一段。放弃也要给真实转写或画面证据。

## 第四步：交回结果

记录成功后，用中文简短回复：

1. 选了什么（标题、起止时间、时长）。
2. 为什么（2-4 句）。
3. 证据（转写原句和/或画面描述）。
4. 产物路径：`artifacts/selection.json`。

如果是用户手动让你继续产出成片，再运行：

```bash
uv run clipkit produce "<任务目录>" --json
```

`produce` 会自动翻译、做字幕、渲染、自检，并写 `artifacts/report.md` 和 `artifacts/report.json`。自检不合格时不要谎报成功，把失败项告诉用户。全自动 `agent` 在自检不合格后会自动给 Agent 一次重选机会；手动流程没有这个重试，需要自己重新 `select`。

## 全自动入口

用户想一条命令跑完时：

```bash
uv run clipkit agent "<视频文件>" --json
```

它会先备料（建任务、抽音频、转写、粗筛），再启动 Claude Code 做上面的选片流程，最后自动 `produce`。模型接口用环境变量配置，见 `docs/acceptance.md`。

## 常见问题

- **没有转写**：先运行 `uv run clipkit prepare "<视频>"`。
- **没有候选**：粗筛是可选的；直接看 `transcript.json` 或用 `index` 查。
- **时间对不上**：所有命令都用整场视频的秒数，不是片段的相对时间。
- **字幕太长**：`produce` 会按每行 16 字、每屏 2 行、每秒 9 字切分并自检；不要手动改 SRT 绕过。
- **花费**：`state.json` 的 `budget.spent_usd` 是累计花费；`artifacts/report.json` 里有完整账目。
