"""xAI 的 OAuth 设备码流程."""

import math
from typing import Any, Required, TypedDict
from urllib.parse import urlsplit

from ...utils.abort import AbortSignal
from ...utils.async_utils import now_ms
from ..types import (
    AuthDeviceCodeEvent,
    LoginOptions,
    ModelAuth,
    OAuthAuth,
    OAuthCredential,
    ProviderAuthInteraction,
)
from .device_code import OAuthDeviceCodePollOptions, poll_o_auth_device_code_flow
from .http.oauth_http import HttpResponse, request

XAI_CLIENT_ID = "b1a00492-073a-47ea-816f-4c329264a828"
XAI_SCOPE = "openid profile email offline_access grok-cli:access api:access"
XAI_DEVICE_CODE_URL = "https://auth.x.ai/oauth2/device/code"
XAI_TOKEN_URL = "https://auth.x.ai/oauth2/token"
# 在报告过期前稍作提前刷新，避免使用会在请求中途失效的 token。
REFRESH_SKEW_MS = 5 * 60 * 1000
DEFAULT_TOKEN_LIFETIME_SECONDS = 3600


class XaiDeviceCode(TypedDict, total=False):  # noqa: D101 - TypedDict 及子类，字段名即文档
    deviceCode: Required[str]
    userCode: Required[str]
    verificationUri: Required[str]
    verificationUriComplete: str
    intervalSeconds: float
    expiresInSeconds: float


def required_string(body: dict[str, Any], field: str) -> str:
    """取必需的字符串字段；缺失或类型不对时抛错，而不是用空值继续."""
    value = body.get(field)
    if not isinstance(value, str) or not value:
        raise RuntimeError(f"Invalid xAI OAuth response field: {field}")
    return value


def positive_number(body: dict[str, Any], field: str) -> float:
    """取必需的数值字段；非有限或非负数一律抛错."""
    value = body.get(field)
    if not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise RuntimeError(f"Invalid xAI OAuth response field: {field}")
    return value


def validate_verification_uri(raw: str) -> str:
    """强制验证 URI 使用 https，使恶意响应无法打开其他内容."""
    try:
        parts = urlsplit(raw)
    except ValueError:
        raise RuntimeError("Untrusted verification URI in xAI OAuth response") from None
    if parts.scheme != "https" or not parts.netloc:
        raise RuntimeError("Untrusted verification URI in xAI OAuth response")
    return raw


async def post_form(
    url: str, fields: dict[str, str], signal: AbortSignal
) -> HttpResponse:
    """以表单形式发请求并返回响应；网络错误一并抛出."""
    try:
        return await request(
            "POST",
            url,
            form=fields,
            headers={
                "Accept": "application/json",
                "Content-Type": "application/x-www-form-urlencoded",
            },
            signal=signal,
        )
    except Exception:
        if signal.aborted:
            raise RuntimeError("Login cancelled") from None
        raise


def request_failure(action: str, response: HttpResponse) -> RuntimeError:
    """把失败响应整理成带描述的异常，供上层展示."""
    body = response.body if isinstance(response.body, dict) else {}
    error = body.get("error") if isinstance(body.get("error"), str) else None
    description = (
        body.get("error_description")
        if isinstance(body.get("error_description"), str)
        else None
    )
    detail = ": ".join(part for part in (error, description) if part)
    return RuntimeError(
        f"xAI OAuth {action} failed (HTTP {response.status})"
        + (f": {detail}" if detail else "")
    )


def parse_device_code(body: dict[str, Any]) -> XaiDeviceCode:
    # RFC 8628 允许 interval 0（无最小等待）；对非正数或格式错误的值，
    """解析设备码响应；缺 interval 时回退到轮询器的默认值."""
    # 回退到轮询器的默认值而不是失败。
    interval = body.get("interval")
    interval_seconds = (
        interval
        if isinstance(interval, (int, float))
        and math.isfinite(interval)
        and interval > 0
        else None
    )
    raw_complete = body.get("verification_uri_complete")
    verification_uri_complete = (
        validate_verification_uri(raw_complete)
        if isinstance(raw_complete, str) and raw_complete
        else None
    )
    result: XaiDeviceCode = {
        "deviceCode": required_string(body, "device_code"),
        "userCode": required_string(body, "user_code"),
        "verificationUri": validate_verification_uri(
            required_string(body, "verification_uri")
        ),
        "expiresInSeconds": positive_number(body, "expires_in"),
    }
    if interval_seconds is not None:
        result["intervalSeconds"] = interval_seconds
    if verification_uri_complete is not None:
        result["verificationUriComplete"] = verification_uri_complete
    return result


def credentials_from_token_response(
    body: dict[str, Any], previous_refresh_token: str | None = None
) -> OAuthCredential:
    """把 token 响应整理成凭据；refresh_token 未轮换时沿用旧值."""
    access = required_string(body, "access_token")
    # xAI 在 token 未轮换时刷新可能省略 refresh_token。
    refresh = (
        previous_refresh_token
        if body.get("refresh_token") is None and previous_refresh_token
        else required_string(body, "refresh_token")
    )
    expires_in_seconds = (
        DEFAULT_TOKEN_LIFETIME_SECONDS
        if body.get("expires_in") is None
        else positive_number(body, "expires_in")
    )
    return {
        "type": "oauth",
        "access": access,
        "refresh": refresh,
        "expires": now_ms() + expires_in_seconds * 1000 - REFRESH_SKEW_MS,
    }


async def request_device_code(signal: AbortSignal) -> XaiDeviceCode:
    """发起设备码请求并返回设备码信息."""
    response = await post_form(
        XAI_DEVICE_CODE_URL,
        {"client_id": XAI_CLIENT_ID, "scope": XAI_SCOPE, "referrer": "seed"},
        signal,
    )
    if not response.ok:
        raise request_failure("device authorization", response)
    return parse_device_code(response.body if isinstance(response.body, dict) else {})


async def poll_for_tokens(
    device: XaiDeviceCode, signal: AbortSignal
) -> OAuthCredential:
    """轮询直到拿到 token，慢速与失败分支都处理."""

    async def poll() -> Any:
        """执行一次设备码轮询请求."""
        response = await post_form(
            XAI_TOKEN_URL,
            {
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                "client_id": XAI_CLIENT_ID,
                "device_code": device["deviceCode"],
            },
            signal,
        )
        body = response.body if isinstance(response.body, dict) else {}
        if response.ok:
            return {
                "status": "complete",
                "value": credentials_from_token_response(body),
            }

        error = body.get("error")
        if error == "authorization_pending":
            return {"status": "pending"}
        if error == "slow_down":
            interval = body.get("interval")
            if isinstance(interval, (int, float)):
                return {"status": "slow_down", "intervalSeconds": interval}
            return {"status": "slow_down"}
        if error in ("access_denied", "authorization_denied"):
            return {
                "status": "failed",
                "message": "xAI device authorization was denied",
            }
        if error == "expired_token":
            return {"status": "failed", "message": "xAI device code expired"}
        return {
            "status": "failed",
            "message": str(request_failure("device token polling", response)),
        }

    options: OAuthDeviceCodePollOptions[OAuthCredential] = {
        "waitBeforeFirstPoll": True,
        "signal": signal,
        "poll": poll,
    }
    if (interval_seconds_value := device.get("intervalSeconds")) is not None:
        options["intervalSeconds"] = interval_seconds_value
    if (expires_in_seconds_value := device.get("expiresInSeconds")) is not None:
        options["expiresInSeconds"] = expires_in_seconds_value
    return await poll_o_auth_device_code_flow(options)


async def login_xai(
    interaction: ProviderAuthInteraction, _options: LoginOptions | None = None
) -> OAuthCredential:
    """走完整的设备码登录并把设备码事件推给界面."""
    device = await request_device_code(interaction.signal)
    event: AuthDeviceCodeEvent = {
        "type": "device_code",
        "userCode": device["userCode"],
        "verificationUri": device.get("verificationUriComplete")
        or device["verificationUri"],
    }
    if (interval_seconds_value := device.get("intervalSeconds")) is not None:
        event["intervalSeconds"] = interval_seconds_value
    if (expires_in_seconds_value := device.get("expiresInSeconds")) is not None:
        event["expiresInSeconds"] = expires_in_seconds_value
    interaction.notify(event)
    return await poll_for_tokens(device, interaction.signal)


async def refresh_xai_token(refresh_token: str, signal: AbortSignal) -> OAuthCredential:
    """用 refresh token 换新 token."""
    response = await post_form(
        XAI_TOKEN_URL,
        {
            "grant_type": "refresh_token",
            "client_id": XAI_CLIENT_ID,
            "refresh_token": refresh_token,
        },
        signal,
    )
    if not response.ok:
        raise request_failure("token refresh", response)
    return credentials_from_token_response(
        response.body if isinstance(response.body, dict) else {}, refresh_token
    )


async def _refresh(credential: OAuthCredential, signal: AbortSignal) -> OAuthCredential:
    """刷新凭据，供上层统一入口复用."""
    return await refresh_xai_token(credential["refresh"], signal)


async def _to_auth(credential: OAuthCredential) -> ModelAuth:
    """把凭据转成模型鉴权信息."""
    return {"apiKey": credential["access"]}


xai_o_auth = OAuthAuth(
    name="xAI (Grok/X subscription)",
    is_subscription=True,
    login_label="Sign in with SuperGrok or X Premium",
    login=login_xai,
    refresh=_refresh,
    to_auth=_to_auth,
)
