import json
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from .errors import ProviderError
from .net import opener_for, temporary_service_failure
from .paid_requests import PaidRequests


class LlmError(ProviderError):
    def __init__(self, message: str, *, usage: dict | None = None, temporary: bool = False):
        super().__init__(message, temporary=temporary)
        self.usage = usage or {}


class JsonChatProvider(Protocol):
    name: str
    model: str

    def complete_json(self, system: str, user: str) -> tuple[dict, dict]: ...


class ChatProvider:
    """通用的聊天模型适配器，接口形状参考 OpenAI /chat/completions。"""

    name = "http"

    def __init__(
        self,
        base_url: str,
        model: str,
        *,
        api_key: str | None = None,
        timeout: float = 300.0,
    ):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.timeout = timeout

    def complete_json(
        self, system: str, user: str, *, before_submit: Callable[[], None] | None = None,
    ) -> tuple[dict, dict]:
        request_body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": 0,
            "response_format": {"type": "json_object"},
        }
        request = urllib.request.Request(
            self.base_url + "/chat/completions",
            data=json.dumps(request_body, ensure_ascii=False).encode("utf-8"),
            method="POST",
        )
        request.add_header("Content-Type", "application/json")
        if self.api_key:
            request.add_header("Authorization", f"Bearer {self.api_key}")

        opener = opener_for(request.full_url)
        try:
            if before_submit:
                before_submit()
            with opener.open(request, timeout=self.timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace").strip()
            try:
                error_payload = json.loads(detail)
            except ValueError:
                error_payload = None
            raise LlmError(
                f"聊天模型接口返回 {exc.code}：{detail or exc.reason}",
                usage=error_payload.get("usage") if isinstance(error_payload, dict) else None,
                temporary=temporary_service_failure(exc),
            ) from exc
        except (TimeoutError, urllib.error.URLError) as exc:
            raise LlmError(f"连接聊天模型接口失败：{exc}", temporary=temporary_service_failure(exc)) from exc

        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise LlmError(f"聊天模型接口返回的不是合法 JSON：{exc}") from exc

        if not isinstance(payload, dict):
            raise LlmError("聊天模型响应不是对象")
        usage = payload.get("usage") or {}
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise LlmError("聊天模型响应缺少 choices", usage=usage)
        message = choices[0].get("message") or {}
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            raise LlmError("聊天模型响应缺少文本内容", usage=usage)

        try:
            return _parse_json_content(content), usage
        except LlmError as exc:
            raise LlmError(str(exc), usage=usage) from exc


def billed_chat(
    provider: JsonChatProvider, paid: PaidRequests, job_dir: Path, state: dict, step: str,
    note: str, price_in: float, price_out: float,
) -> Callable[[str, str], tuple[dict, dict]]:
    def admit() -> None:
        paid.admit(state, note)

    def bill(usage: dict) -> None:
        paid.bill(job_dir, state, step, cost_from_usage(usage, price_in, price_out))

    def request(system: str, user: str) -> tuple[dict, dict]:
        admit()
        try:
            if isinstance(provider, ChatProvider):
                raw, usage = provider.complete_json(system, user, before_submit=admit)
            else:
                raw, usage = provider.complete_json(system, user)
        except LlmError as exc:
            bill(exc.usage)
            raise
        except TimeoutError as exc:
            raise LlmError("聊天模型接口超时", temporary=True) from exc
        bill(usage)
        return raw, usage

    return request


def cost_from_usage(
    usage: dict, price_per_1m_input_usd: float, price_per_1m_output_usd: float
) -> float:
    prompt_tokens = float(usage.get("prompt_tokens") or 0)
    completion_tokens = float(usage.get("completion_tokens") or 0)
    cost = (
        prompt_tokens * price_per_1m_input_usd
        + completion_tokens * price_per_1m_output_usd
    ) / 1_000_000
    return round(cost, 6)


def _parse_json_content(content: str) -> dict:
    text = content.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end <= start:
            raise LlmError("聊天模型返回的内容不是 JSON")
        try:
            parsed = json.loads(text[start : end + 1])
        except json.JSONDecodeError as exc:
            raise LlmError(f"聊天模型返回的 JSON 解析失败：{exc}") from exc

    if not isinstance(parsed, dict):
        raise LlmError("聊天模型返回的 JSON 不是对象")
    return parsed
