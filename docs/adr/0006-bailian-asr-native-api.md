# ASR 改用百炼 Qwen-Audio-ASR 原生接口

## Status

accepted

## Context

原实现假设 ASR 是 OpenAI 兼容的 `/audio/transcriptions` + `verbose_json`。实测百炼 compatible-mode 没有这个路由（404）；`qwen3-asr-flash` 的 OpenAI 兼容接口走 `chat/completions`，且**不返回时间戳**。字幕生产必须依赖分段时间戳，所以按 OpenAI 形状对接百炼走不通。

## Decision

新增 `CLIPKIT_ASR_PROVIDER`（`http` | `bailian`），默认 `http` 保持通用：

- `bailian`：调用 `qwen-audio-3.1-asr-flash` 的原生 `multimodal-generation` 接口，本地音频以 base64 data URI 提交；解析 `output.sentence` / `output.sentences` 的 `begin_time` / `end_time`（毫秒），归一化成 `{start, end, text}`（秒）。百炼真实响应会把结果再包一层 `output.output`，适配器会先摊平。
- 百炼对长音频常常只返回一个覆盖整段的 `sentence`，但 `words` 里每个词都有毫秒时间戳和 `punctuation`。适配器按标点把词序列切成字幕级分段，避免整段 4 分钟音频压成一个事件。
- 音频达到 1 分钟时百炼会改用 SSE 返回，适配器同时解析普通 JSON 和 SSE。
- 百炼对纯音乐/静场切片返回 `400 ASR_RESPONSE_HAVE_NO_WORDS`，适配器视为空结果继续，不中断整场。
- base64 后超过接口大小上限时，用 ffmpeg 转成 48kbps 单声道 MP3 再提交。
- 其余 OpenAI 兼容 ASR 仍走 `http` 模式，接口契约不变。

## Consequences

- 百炼账号必须有付费额度；仅免费额度模式用完会报 `AllocationQuota.FreeTierOnly`。
- 缓存按 `provider.name` 区分，切换 `http` / `bailian` 会重新转写，不会误用旧缓存。
- 测试用假服务器覆盖 JSON 与 SSE 两种响应，不产生付费调用。
