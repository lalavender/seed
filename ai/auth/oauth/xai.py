"""xAI 的 OAuth 设备码流程。"""

import math
from typing import Any, Required, TypedDict
from urllib.parse import urlsplit

from ...utils.abort_signal import AbortSignal
from ...utils.clock import now_ms
from ..types import (
    AuthDeviceCodeEvent,
    LoginOptions,
    ModelAuth,
    OAuthAuth,
    OAuthCredential,
    ProviderAuthInteraction,
)
from .device_code import OAuthDeviceCodePollOptions, poll_o_auth_device_code_flow
from .oauth_http import HttpResponse, request

XAI_CLIENT_ID = "b1a00492-073a-47ea-816f-4c329264a828"
XAI_SCOPE = "openid profile email offline_access grok-cli:access api:access"
XAI_DEVICE_CODE_URL = "https://auth.x.ai/oauth2/device/code"
XAI_TOKEN_URL = "https://auth.x.ai/oauth2/token"
# Refresh slightly before the reported expiry to avoid using a token that dies mid-request.
REFRESH_SKEW_MS = 5 * 60 * 1000
DEFAULT_TOKEN_LIFETIME_SECONDS = 3600


class XaiDeviceCode(TypedDict, total=False):
    deviceCode: Required[str]
    userCode: Required[str]
    verificationUri: Required[str]
    verificationUriComplete: str
    intervalSeconds: float
    expiresInSeconds: float


def required_string(body: dict[str, Any], field: str) -> str:
    value = body.get(field)
    if not isinstance(value, str) or not value:
        raise RuntimeError(f"Invalid xAI OAuth response field: {field}")
    return value


def positive_number(body: dict[str, Any], field: str) -> float:
    value = body.get(field)
    if not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise RuntimeError(f"Invalid xAI OAuth response field: {field}")
    return value


def validate_verification_uri(raw: str) -> str:
    """Force the verification URI to be https so a malicious response cannot open something else."""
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
    # RFC 8628 allows interval 0 (no minimum wait); fall back to the poller's
    # default instead of failing on non-positive or malformed values.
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
    access = required_string(body, "access_token")
    # xAI may omit refresh_token on refresh when the token is not rotated.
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
    async def poll() -> Any:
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
    return await refresh_xai_token(credential["refresh"], signal)


async def _to_auth(credential: OAuthCredential) -> ModelAuth:
    return {"apiKey": credential["access"]}


xai_o_auth = OAuthAuth(
    name="xAI (Grok/X subscription)",
    is_subscription=True,
    login_label="Sign in with SuperGrok or X Premium",
    login=login_xai,
    refresh=_refresh,
    to_auth=_to_auth,
)
