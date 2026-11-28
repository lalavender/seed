"""Image generation over OpenRouter's chat completions endpoint. Upstream calls the
OpenAI SDK; this port posts the same JSON body with ``httpx``.
"""

import re
import time
from collections.abc import Awaitable
from typing import Any

from ..types import (
    AssistantImages,
    ImageApi,
    ImageContent,
    ImageModel,
    ImagesContext,
    ImagesOptions,
    ProviderHeaders,
    TextContent,
    Usage,
)
from ..utils.error_body import format_provider_error, normalize_provider_error
from ..utils.headers import headers_to_record, provider_headers_to_record
from ..utils.http import HttpResponse
from ..utils.http import request as http_request
from ..utils.identity import get_identity_headers
from ..utils.provider_retry import ProviderRetryOptions, retry_provider_request
from ..utils.sanitize_unicode import sanitize_surrogates
from .core.transport import HttpStatusError

_DATA_URL = re.compile(r"^data:([^;]+);base64,(.+)$", re.DOTALL)


async def _maybe_await(value: Any) -> Any:
    if isinstance(value, Awaitable):
        return await value
    return value


async def generate_images(
    model: ImageModel[ImageApi],
    context: ImagesContext,
    options: ImagesOptions | None = None,
) -> AssistantImages:
    options = options or {}
    output: AssistantImages = {
        "api": model["api"],
        "provider": model["provider"],
        "model": model["id"],
        "output": [],
        "stopReason": "stop",
        "timestamp": int(time.time() * 1000),
    }

    try:
        api_key = options.get("apiKey")
        if not api_key:
            raise RuntimeError(f"No API key for provider: {model['provider']}")
        headers = build_headers(
            model, api_key, options.get("headers"), options.get("identity")
        )
        params = build_params(model, context)
        on_payload = options.get("onPayload")
        if on_payload is not None:
            next_params = await _maybe_await(on_payload(params, model))
            if next_params is not None:
                params = next_params

        url = model["baseUrl"].rstrip("/") + "/chat/completions"

        async def send() -> HttpResponse:
            return await http_request(
                "POST",
                url,
                json_body=params,
                headers=headers,
                signal=options.get("signal"),
                timeout_ms=float(options.get("timeoutMs") or 10 * 60 * 1000),
            )

        async def send_checked() -> HttpResponse:
            response = await send()
            if not response.ok:
                raise HttpStatusError(
                    response.status,
                    response.text,
                    response.headers,
                    url,
                    response.status_text,
                )
            return response

        retry_options: ProviderRetryOptions = {}
        if (max_retries_value := options.get("maxRetries")) is not None:
            retry_options["maxRetries"] = max_retries_value
        if (max_retry_delay_ms_value := options.get("maxRetryDelayMs")) is not None:
            retry_options["maxRetryDelayMs"] = max_retry_delay_ms_value
        if (signal_value := options.get("signal")) is not None:
            retry_options["signal"] = signal_value
        response = await retry_provider_request(send_checked, retry_options)

        on_response = options.get("onResponse")
        if on_response is not None:
            await _maybe_await(
                on_response(
                    {
                        "status": response.status,
                        "headers": headers_to_record(response.headers or {}),
                    },
                    model,
                )
            )

        body: dict[str, Any] = response.body if isinstance(response.body, dict) else {}
        if isinstance(body.get("id"), str):
            output["responseId"] = body["id"]
        if isinstance(body.get("usage"), dict):
            output["usage"] = parse_usage(body["usage"], model)

        choices = body.get("choices")
        choice = choices[0] if isinstance(choices, list) and choices else None
        if isinstance(choice, dict):
            message = choice.get("message")
            if isinstance(message, dict):
                content = message.get("content")
                if isinstance(content, str) and content:
                    text: TextContent = {"type": "text", "text": content}
                    output["output"].append(text)

                images = message.get("images")
                for image in images if isinstance(images, list) else []:
                    if not isinstance(image, dict):
                        continue
                    raw = image.get("image_url")
                    image_url = (
                        raw
                        if isinstance(raw, str)
                        else (raw or {}).get("url")
                        if isinstance(raw, dict)
                        else None
                    )
                    if not isinstance(image_url, str) or not image_url.startswith(
                        "data:"
                    ):
                        continue
                    matches = _DATA_URL.match(image_url)
                    if not matches:
                        continue
                    image_content: ImageContent = {
                        "type": "image",
                        "mimeType": matches.group(1),
                        "data": matches.group(2),
                    }
                    output["output"].append(image_content)

        return output
    except Exception as error:  # noqa: BLE001 - encoded in the result, like the TS version
        signal = options.get("signal")
        output["stopReason"] = (
            "aborted" if signal is not None and signal.aborted else "error"
        )
        output["errorMessage"] = format_provider_error(normalize_provider_error(error))
        return output


def build_headers(
    model: ImageModel[ImageApi],
    api_key: str,
    options_headers: ProviderHeaders | None = None,
    identity: Any = None,
) -> dict[str, str]:
    """OpenAI client default headers: identity, model, then request headers (None suppresses)."""
    merged = provider_headers_to_record(
        get_identity_headers(model, identity), model.get("headers"), options_headers
    )
    headers = dict(merged or {})
    headers["Authorization"] = f"Bearer {api_key}"
    headers.setdefault("Content-Type", "application/json")
    return headers


def build_params(model: ImageModel[ImageApi], context: ImagesContext) -> dict[str, Any]:
    content: list[dict[str, Any]] = []
    for item in context["input"]:
        if item["type"] == "text":
            content.append({"type": "text", "text": sanitize_surrogates(item["text"])})
        else:
            content.append(
                {
                    "type": "image_url",
                    "image_url": {
                        "url": f"data:{item['mimeType']};base64,{item['data']}"
                    },
                }
            )

    return {
        "model": model["id"],
        "messages": [{"role": "user", "content": content}],
        "stream": False,
        "modalities": ["image", "text"] if "text" in model["output"] else ["image"],
    }


def parse_usage(raw_usage: dict[str, Any], model: ImageModel[ImageApi]) -> Usage:
    prompt_tokens = raw_usage.get("prompt_tokens") or 0
    details = raw_usage.get("prompt_tokens_details") or {}
    reported_cached_tokens = details.get("cached_tokens") or 0
    cache_write_tokens = details.get("cache_write_tokens") or 0
    cache_read_tokens = (
        max(0, reported_cached_tokens - cache_write_tokens)
        if cache_write_tokens > 0
        else reported_cached_tokens
    )
    input_ = max(0, prompt_tokens - cache_read_tokens - cache_write_tokens)
    output_ = raw_usage.get("completion_tokens") or 0

    cost = model["cost"]
    usage: Usage = {
        "input": input_,
        "output": output_,
        "cacheRead": cache_read_tokens,
        "cacheWrite": cache_write_tokens,
        "totalTokens": input_ + output_ + cache_read_tokens + cache_write_tokens,
        "cost": {
            "input": (cost["input"] / 1_000_000) * input_,
            "output": (cost["output"] / 1_000_000) * output_,
            "cacheRead": (cost["cacheRead"] / 1_000_000) * cache_read_tokens,
            "cacheWrite": (cost["cacheWrite"] / 1_000_000) * cache_write_tokens,
            "total": 0,
            "totalFromProvider": False,
        },
    }
    cost_block = usage["cost"]
    cost_block["total"] = (
        cost_block["input"]
        + cost_block["output"]
        + cost_block["cacheRead"]
        + cost_block["cacheWrite"]
    )
    return usage


__all__ = ["build_headers", "build_params", "generate_images", "parse_usage"]
