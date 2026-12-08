# 剪辑台整体验收（#12）

验收对象是[同一个本机剪辑台](../README.md#本机剪辑台)，不是几套演示。参考 [#3 首版规格](https://github.com/qingshuixiaohang/clip-agent/issues/3) 和 [#12 交付要求](https://github.com/qingshuixiaohang/clip-agent/issues/12)。以下步骤不请求真实 B 站或付费模型；需要已有的 `uv` 依赖、FFmpeg/ffprobe 和中日字体。

## 启动验收用剪辑台

在仓库目录的 Bash 终端运行（每次使用一个新的目录）：

```sh
wb="${ORCA_CHAT_SCRATCH_DIR:-${TMPDIR:-/tmp}}/clipkit-acceptance-$$"
uv run --offline --no-env-file python -X utf8 tests/workbench_acceptance.py --scratch "$wb" --port 18765
```

这用 `clipkit workbench` 的同一命令入口和正式配置分支启动，**没有传 `--fixture`**，也没有加任何正式运行时的测试开关。替身只接管 B 站的匿名字节传输、配置到回环 HTTP 的百炼 ASR 和聊天接口，以及配置的选片子进程。实际运行来源解析、下载写入和合流、计费和缓存、`clipkit select`、FFmpeg 生产、自检和同一浏览器页面。终端应打印「公开录播」；`/api/run` 的 `fixture_link` 应为 `null`；页面不应有「填入测试链接」。启动器不用真实配置；下面使用的录播链接只应在这个验收进程中输入。

## 在 Orca 中操作 `http://127.0.0.1:18765/`

用另一个终端查看 `$wb/calls.jsonl`。遇到 `waiting` 记录，脚本让一个已启动的选片子进程等待（最多 240 秒）；完成相应观察后，在同目录创建记录里 `gate` 指定的空文件，例如 `touch "$wb/release-early"`。不要提前释放。五个来源只换链接中 `BV1` 后的字母：

| 链接 / 操作 | 应观察到 |
| --- | --- |
| `https://www.bilibili.com/video/BV1RC4P1K7iT/?p=3`，点「一键剪」 | 分 P 无效。不建立任务，不下载，不发模型请求。 |
| `https://www.bilibili.com/video/BV1AC4P1K7iT/`，先点「从原片开剪」 | 单 P 直接打开。未调用 ASR、LLM 或 Agent；手动导出才补字幕，不选片。按下文检查手动剪辑，然后用同一个链接一键剪 1 条，预览并保存。 |
| `https://www.bilibili.com/video/BV1RC4P1K7iT/`，指定 5 条并显式选 P2 | 未选 P 时出现列表且不下载；选 P2 再点「一键剪」。在 `release-early` 停点，已交付 `1 / 5` 且仍在处理。确认第一条标为自检通过，能播放和保存。发起按钮不可用；刷新、关闭该应用标签再打开同一地址（不退出终端），仍是同一任务及第一条成片。 |
| 创建 `release-early`，等待失败，然后点「补齐」 | 重复时刻只触发重选，不增加计数。第 4 次选片子进程返回带用量的模拟 504，显示「未完成 · 3/5」和超时；等待期间不会自行续跑。补齐后是同一任务、分 P、原片和指定数；原 3 个成片 ID 和文件内容不变，只有第 4、5 条新增。对比前后的 `run.json`、备料和花费，调用日志只增加 2 次选片和 2 次翻译，不重复下载、转写、粗筛或生成术语表。用 P2 的第一条成片进入手动时间线并检查下述行为。 |
| `https://www.bilibili.com/video/BV1SC4P1K7iT/?p=2`，指定 5 条 | 第 4 次选片已启动、已写 `agent_turn_settled` 和 `waiting` 时停在 `3 / 5`。**不要先建 `release-stop`。** 点「停止」，不释放也应很快显示「未完成 · 3/5」。显示「已计花费」和「选片用量未完整返回」：本次已收到的那一轮计入，未返回的不算作已知花费，已发出的请求仍可能计费。原 3 条仍可播可保存，不提供补齐。此后创建 `release-stop`，日志不应出现 `agent_later_turn`、新的选片或翻译。 |
| `https://www.bilibili.com/video/BV1BC4P1K7iT/?p=2`，指定 5 条 | 第 4 次选片已启动时停在 `3 / 5`。建 `release-budget`，模拟这一次返回的用量触发 80% 预算保护。仍只有 3 条，自此无新付费请求；未完成原因显示预算，不提供补齐。 |
| `https://www.bilibili.com/video/BV1NC4P1K7iT/?p=2`，指定 5 条 | Agent 无更多时刻，只交 1 条，显示「未完成 · 1/5」，不提供补齐。然后用「最近任务」打开先前的 5 条任务，预览并保存一条旧成片；返回当前，仍是 `1 / 5`。 |

### 同页手动剪辑，两条路径

P1 点「从原片开剪」；P2 点第一条成片旁的「从 AI 区间开剪」，应关联 P2 原录播，初始范围与成片标注的原片秒数一致（台词边界对齐后约 `0.3–15` 秒）。用鼠标拖起点看下方数值变化，再输入 `2–14` 秒。分别在轨道 `5`、`11` 秒附近点击并切开，选择中间一段删除，再从第一段播放：预览在约 `5` 秒直接跳到约 `11` 秒，不该看到中间绿色。点「生成双语 MP4」，从「手动成片」预览和保存。两条路径都应输出新的 ID；原片和此前成片保持原字节、AI 计数不变。

- 源视频每 16 秒依次红 A（0–6）、绿 B（6–10）、蓝 C（10–16），各有不同标记。P1 对应 `330 / 550 / 770 Hz`；P2 多一条白色短标记，对应 `440 / 660 / 880 Hz`。
- 新 MP4 应只有红、蓝两段；拼接点前后应分别为 A、C 的音调。`edits/<ID>/translation.json` 的两行「**あさ / 清晨**」「**よる / 夜晚**」应在保留段内，C 的时间在输出中前移到约第 3 秒，B（**ひる / 中午**）不出现；实际画面也应烧录日语和简体中文两行。用 `ffprobe` 核对 H.264、AAC、时长为保留区间之和，用 FFmpeg 解码并检查拼接前后的帧、PCM 和字幕。
- 指针回归：打开 P1 原片、保留默认区间，再执行 `uv run --offline --no-env-file python tests/workbench_timeline_pointer.py <Orca-browserPageId>`。实际指针点在保留区间约 5 秒处，播放点应移动且「在播放点切开」可用。修复前点击被选中段的装饰层挡住，播放点仍是 0 秒。

## 回归与记录

```sh
uv run --offline --no-env-file pytest -q --durations=5
for js in src/clipkit/workbench_ui/*.js; do node --check "$js" || exit; done
git diff --check
```

全套测试包含原本地 CLI；给它至少 600 秒的执行窗口。记录测试提交 SHA、命令、用时和通过数，区分浏览器操作、HTTP 断言与 CLI/文件检查。将截图、日志与合成媒体放在仓库外；截图只需包含合成画面。真实 B 站来源、付费 ASR/LLM、真实 Agent/模型表现和费用未在此验收，需用户另行授权实跑。
