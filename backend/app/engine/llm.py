"""In-process LiteLLM SDK adapter with token usage & USD cost tracking.

Security & Architecture rules:
- Runs strictly in-process via LiteLLM Python SDK (no separate proxy container).
- Accepts decrypted BYOK API keys in memory only; never logs keys or headers.
"""

from __future__ import annotations

import io
import json
from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True, slots=True)
class LLMToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True, slots=True)
class LLMCallResult:
    content: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    estimated_cost_usd: float
    tool_calls: tuple[LLMToolCall, ...] = ()


def _parse_tool_calls(raw_tool_calls: Any) -> tuple[LLMToolCall, ...]:
    """Normalize LiteLLM/OpenAI SDK tool call objects or dicts into LLMToolCall tuples."""
    if not raw_tool_calls:
        return ()

    parsed: list[LLMToolCall] = []
    for entry in raw_tool_calls:
        if isinstance(entry, dict):
            call_id = str(entry.get("id") or "")
            fn = entry.get("function") or {}
            if isinstance(fn, dict):
                name = str(fn.get("name") or "")
                raw_args = fn.get("arguments")
            else:
                name = str(getattr(fn, "name", "") or "")
                raw_args = getattr(fn, "arguments", None)
        else:
            call_id = str(getattr(entry, "id", "") or "")
            fn = getattr(entry, "function", None)
            if isinstance(fn, dict):
                name = str(fn.get("name") or "")
                raw_args = fn.get("arguments")
            else:
                name = str(getattr(fn, "name", "") or "")
                raw_args = getattr(fn, "arguments", None)

        if not name:
            continue

        if isinstance(raw_args, dict):
            arguments = raw_args
        elif raw_args is None or raw_args == "":
            arguments = {}
        elif isinstance(raw_args, str):
            try:
                decoded = json.loads(raw_args)
            except (json.JSONDecodeError, ValueError):
                arguments = {"_raw": raw_args}
            else:
                arguments = decoded if isinstance(decoded, dict) else {"_raw": raw_args}
        else:
            arguments = {"_raw": str(raw_args)}

        parsed.append(LLMToolCall(id=call_id, name=name, arguments=arguments))

    return tuple(parsed)


@dataclass(frozen=True, slots=True)
class ImageCallResult:
    data_url: str
    content_type: str
    model: str
    revised_prompt: str | None = None
    estimated_cost_usd: float = 0.0


class ImageClient(Protocol):
    async def aimage_generate(
        self,
        *,
        model: str,
        prompt: str,
        api_key: str | None = None,
        size: str = "1024x1024",
    ) -> ImageCallResult: ...

    async def aimage_edit(
        self,
        *,
        model: str,
        prompt: str,
        image_bytes: bytes,
        filename: str,
        content_type: str,
        api_key: str | None = None,
        size: str = "1024x1024",
    ) -> ImageCallResult: ...


def _estimate_image_cost(response: Any) -> float:
    try:
        import litellm

        return round(float(litellm.completion_cost(completion_response=response) or 0.0), 6)
    except Exception:  # noqa: BLE001 — unknown/custom models may lack LiteLLM pricing table
        return 0.0


def _normalize_image_response(response: Any, model: str) -> ImageCallResult:
    """Extract base64 data URL or remote URL from LiteLLM image response."""
    data = getattr(response, "data", None)
    if data is None and isinstance(response, dict):
        data = response.get("data")
    if not data:
        raise RuntimeError("Image generation returned no data.")

    first = data[0]
    if isinstance(first, dict):
        b64_json = first.get("b64_json")
        url = first.get("url")
        revised_prompt = first.get("revised_prompt")
    else:
        b64_json = getattr(first, "b64_json", None)
        url = getattr(first, "url", None)
        revised_prompt = getattr(first, "revised_prompt", None)

    estimated_cost_usd = _estimate_image_cost(response)

    if b64_json:
        return ImageCallResult(
            data_url=f"data:image/png;base64,{b64_json}",
            content_type="image/png",
            model=model,
            revised_prompt=str(revised_prompt) if revised_prompt else None,
            estimated_cost_usd=estimated_cost_usd,
        )
    if url:
        return ImageCallResult(
            data_url=str(url),
            content_type="image/png",
            model=model,
            revised_prompt=str(revised_prompt) if revised_prompt else None,
            estimated_cost_usd=estimated_cost_usd,
        )
    raise RuntimeError("Image generation response contained neither b64_json nor url.")


class LLMClient(Protocol):
    async def acomplete(
        self,
        *,
        provider: str,
        model: str,
        messages: list[dict[str, Any]],
        api_key: str | None = None,
        temperature: float = 0.2,
        max_tokens: int | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> LLMCallResult: ...


def format_litellm_model(provider: str, model: str) -> str:
    """Normalize provider + model into LiteLLM's expected model identifier."""
    if "/" in model or provider in ("openai", "custom"):
        return model
    provider_prefix = {
        "anthropic": "anthropic",
        "google": "gemini",
        "groq": "groq",
        "mistral": "mistral",
        "openrouter": "openrouter",
        "deepseek": "deepseek",
    }.get(provider, provider)
    return f"{provider_prefix}/{model}"


class LiteLLMClient:
    """Production in-process LiteLLM SDK client."""

    async def acomplete(
        self,
        *,
        provider: str,
        model: str,
        messages: list[dict[str, Any]],
        api_key: str | None = None,
        temperature: float = 0.2,
        max_tokens: int | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> LLMCallResult:
        import litellm

        model_name = format_litellm_model(provider, model)
        kwargs: dict[str, Any] = {
            "model": model_name,
            "messages": messages,
            "temperature": temperature,
        }
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens
        if tools is not None:
            kwargs["tools"] = tools
        if tool_choice is not None:
            kwargs["tool_choice"] = tool_choice
        if response_format is not None:
            kwargs["response_format"] = response_format
        resolved_key = api_key
        if not resolved_key and provider == "deepseek":
            from app.core.config import get_settings

            resolved_key = get_settings().deepseek_api_key
        elif not resolved_key and provider == "openai":
            from app.core.config import get_settings

            resolved_key = get_settings().openai_api_key
        if resolved_key:
            kwargs["api_key"] = resolved_key

        response = await litellm.acompletion(**kwargs)

        choice = response.choices[0]
        message = choice.message
        content = (message.content or "") if message else ""
        tool_calls = _parse_tool_calls(getattr(message, "tool_calls", None)) if message else ()

        usage = getattr(response, "usage", None)
        prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
        completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
        total_tokens = int(
            getattr(usage, "total_tokens", prompt_tokens + completion_tokens)
            or (prompt_tokens + completion_tokens)
        )

        try:
            cost = float(litellm.completion_cost(completion_response=response) or 0.0)
        except Exception:  # noqa: BLE001 — unknown/custom models may lack LiteLLM pricing table
            cost = 0.0

        return LLMCallResult(
            content=content,
            model=model_name,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            estimated_cost_usd=round(cost, 6),
            tool_calls=tool_calls,
        )

    async def aimage_generate(
        self,
        *,
        model: str,
        prompt: str,
        api_key: str | None = None,
        size: str = "1024x1024",
    ) -> ImageCallResult:
        import litellm

        kwargs: dict[str, Any] = {
            "model": model,
            "prompt": prompt,
            "size": size,
            "response_format": "b64_json",
        }
        resolved_key = api_key
        if not resolved_key:
            from app.core.config import get_settings

            resolved_key = get_settings().openai_api_key
        if resolved_key:
            kwargs["api_key"] = resolved_key

        try:
            response = await litellm.aimage_generation(**kwargs)
        except Exception as exc:
            err_name = type(exc).__name__.lower()
            err_msg = str(exc).lower()
            if (
                "badrequest" in err_name
                or "unsupportedparams" in err_name
                or isinstance(exc, TypeError)
                or "response_format" in err_msg
            ):
                kwargs.pop("response_format", None)
                response = await litellm.aimage_generation(**kwargs)
            else:
                raise
        return _normalize_image_response(response, model)

    async def aimage_edit(
        self,
        *,
        model: str,
        prompt: str,
        image_bytes: bytes,
        filename: str,
        content_type: str,
        api_key: str | None = None,
        size: str = "1024x1024",
    ) -> ImageCallResult:
        import litellm

        image_buffer = io.BytesIO(image_bytes)
        image_buffer.name = filename

        kwargs: dict[str, Any] = {
            "model": model,
            "prompt": prompt,
            "image": image_buffer,
            "size": size,
        }
        resolved_key = api_key
        if not resolved_key:
            from app.core.config import get_settings

            resolved_key = get_settings().openai_api_key
        if resolved_key:
            kwargs["api_key"] = resolved_key

        response = await litellm.aimage_edit(**kwargs)
        return _normalize_image_response(response, model)
