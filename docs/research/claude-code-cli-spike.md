# Claude Code CLI 运行时验证（第 1 块）

日期：2026-12-02

环境：Claude Code 2.1.332；模型 `workbuddy/deepseek-v4.1-flash`；代理 `127.0.0.1:3425`；Windows 11。

## 1. 项目技能加载

在 `.claude/skills/clipkit-smoke/SKILL.md` 放一个临时技能，技能内容要求运行 `echo CLIPKIT_SMOKE_OK` 并报告输出。

命令：

```bash
claude -p "运行 clipkit 冒烟测试" \
  --model "workbuddy/deepseek-v4.1-flash" \
  --allowedTools "Bash" \
  --output-format stream-json --verbose
```

结果：模型调用 `Skill({"skill":"clipkit-smoke"})`，随后执行 `echo CLIPKIT_SMOKE_OK`，回答里报告了命令输出。花费 $0.0335。

插曲：第一版技能只让模型输出一个暗号（不做任何实际任务），模型判定为提示注入并拒绝执行。改成正常命令后通过。结论：技能内容要像正经任务；正式 `clipkit` 技能不要写“输出秘密口令”这类指令。

**结论：`claude -p` 能发现并加载项目 `.claude/skills/` 下的技能，模型会按描述触发。**

## 2. 杀掉后续跑

会话：`a6a751ec-d548-459f-9615-511ac420c7e7`

任务：追加 STEP1 → 运行 `sleep 90` → 追加 STEP2 → 回复 DONE。

在 STEP1 写入后、`sleep 90` 进行中，用 `taskkill /F /T` 杀掉整个进程树。随后执行：

```bash
claude --resume <session-id> -p "继续完成剩下的步骤。" \
  --model "workbuddy/deepseek-v4.1-flash" \
  --allowedTools "Bash"
```

结果：最终文件内容为 `STEP1\nSTEP2\n`，没有重复 STEP1；回复 `DONE`；花费 $0.0574。

**结论：硬杀进程后可以用 `--resume` 续跑；模型保留已完成步骤的记忆，不重复干活。**

## 3. 辅助模型不残留 GPT

不设环境变量时，`modelUsage` 除主模型外还有 `codex/gpt-6.1-sol`（用于自动生成会话标题），单次约 $0.005。

设置以下环境变量后，`modelUsage` 只剩 `workbuddy/deepseek-v4.1-flash`，文本测试花费 $0.0079：

```bash
ANTHROPIC_SMALL_FAST_MODEL=workbuddy/deepseek-v4.1-flash
ANTHROPIC_DEFAULT_HAIKU_MODEL=workbuddy/deepseek-v4.1-flash
```

**结论：适配层启动 `claude -p` 时必须显式传 `--model`，并设置这两个环境变量。**

## 4. 花费

- 本轮验证总计约 $0.28（含一次失败的第一版技能测试 $0.1725）。
- 单次成功运行 $0.03–0.06；正式任务的成本要在真实素材上另测。
- 在 $0.5 的 spike 预算内。

## 结论

运行时可用：技能加载、硬杀续跑、辅助模型切换三项都通过。第 2 块（空架子）可以开始。

## 备注

临时技能 `clipkit-smoke` 验证后已删除；正式 `clipkit` 技能在第 10 块写。测试脚本与日志留在 `.scratch/spike/`。
