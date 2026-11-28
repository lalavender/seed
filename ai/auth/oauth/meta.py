"""Meta OAuth 流程。"""

import math
from typing import Any, Required, TypedDict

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
from .trusted_url import trusted_http_url

# Muse Code CLI client id.
CLIENT_ID = "1031625952748946"
AUTH_HOST = "https://auth.meta.com"
DEVICE_AUTHORIZATION_URL = f"{AUTH_HOST}/oidc/device/authorization/"
DEVICE_TOKEN_URL = f"{AUTH_HOST}/oidc/device/token/"
API_KEY_MINT_URL = "https://api.meta.ai/muse-code/key"
API_KEY_LIFETIME_MS = 24 * 60 * 60 * 1000
REQUEST_TIMEOUT_MS = 30 * 1000


class DeviceAuthorization(TypedDict, total=False):
    deviceCode: Required[str]
    userCode: Required[str]
    verificationUri: Required[str]
    intervalSeconds: float
    expiresInSeconds: float


def _json(response: HttpResponse) -> dict[str, Any] | None:
    return response.body if isinstance(response.body, dict) else None


def error_detail(json: dict[str, Any] | None) -> str:
    for key in ("error_description", "detail", "message", "error"):
        value = (json or {}).get(key)
        if isinstance(value, str) and value.strip():
            return f": {value.strip()}"
    return ""


def positive_number(value: Any) -> float | None:
    return (
        value
        if isinstance(value, (int, float)) and math.isfinite(value) and value > 0
        else None
    )


async def start_device_authorization(signal: AbortSignal) -> DeviceAuthorization:
    response = await request(
        "POST",
        DEVICE_AUTHORIZATION_URL,
        form={"client_id": CLIENT_ID},
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        },
        signal=signal,
        timeout_ms=REQUEST_TIMEOUT_MS,
    )
    json = _json(response)
    if not response.ok:
        raise RuntimeError(
            f"Meta device authorization failed with status {response.status}{error_detail(json)}"
        )
    device_code = (json or {}).get("device_code")
    user_code = (json or {}).get("user_code")
    verification_uri = trusted_http_url(
        (json or {}).get("verification_uri_complete")
    ) or trusted_http_url((json or {}).get("verification_uri"))
    if (
        not isinstance(device_code, str)
        or not device_code
        or not isinstance(user_code, str)
        or not user_code
        or not verification_uri
    ):
        raise RuntimeError(f"Invalid Meta device authorization response: {json}")
    result: DeviceAuthorization = {
        "deviceCode": device_code,
        "userCode": user_code,
        "verificationUri": verification_uri,
    }
    interval = positive_number((json or {}).get("interval"))
    expires_in = positive_number((json or {}).get("expires_in"))
    if interval is not None:
        result["intervalSeconds"] = interval
    if expires_in is not None:
        result["expiresInSeconds"] = expires_in
    return result


async def poll_for_identity_token(
    device: DeviceAuthorization, signal: AbortSignal
) -> str:
    async def poll() -> Any:
        response = await request(
            "POST",
            DEVICE_TOKEN_URL,
            form={
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                "device_code": device["deviceCode"],
                "client_id": CLIENT_ID,
            },
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
            },
            signal=signal,
            timeout_ms=REQUEST_TIMEOUT_MS,
        )
        json = _json(response)
        access_token = (json or {}).get("access_token")
        if response.ok and isinstance(access_token, str) and access_token:
            return {"status": "complete", "value": access_token}
        error = (json or {}).get("error")
        if error == "authorization_pending":
            return {"status": "pending"}
        if error == "slow_down":
            interval = positive_number((json or {}).get("interval"))
            if interval is not None:
                return {"status": "slow_down", "intervalSeconds": interval}
            return {"status": "slow_down"}
        if error == "access_denied":
            return {"status": "failed", "message": "Meta login was denied."}
        if error == "expired_token":
            return {
                "status": "failed",
                "message": "Meta device authorization expired. Please restart login.",
            }
        return {
            "status": "failed",
            "message": (
                f"Meta device token request failed with status {response.status}{error_detail(json)}"
            ),
        }

    options: OAuthDeviceCodePollOptions[str] = {
        "waitBeforeFirstPoll": True,
        "signal": signal,
        "poll": poll,
    }
    if (interval_seconds_value := device.get("intervalSeconds")) is not None:
        options["intervalSeconds"] = interval_seconds_value
    if (expires_in_seconds_value := device.get("expiresInSeconds")) is not None:
        options["expiresInSeconds"] = expires_in_seconds_value
    return await poll_o_auth_device_code_flow(options)


async def mint_api_key(identity_token: str, signal: AbortSignal) -> OAuthCredential:
    """Exchange an identity token for a Model API key. Keys are valid for about a day."""
    response = await request(
        "POST",
        API_KEY_MINT_URL,
        json_body={},
        headers={
            "Accept": "application/json",
            "Authorization": f"Bearer {identity_token}",
            "Content-Type": "application/json",
            "x-api-version": "1.0.0",
        },
        signal=signal,
        timeout_ms=REQUEST_TIMEOUT_MS,
    )
    json = _json(response)
    if response.status in (401, 403):
        # The identity token is not renewable; only a fresh device flow helps.
        raise RuntimeError(
            f"Meta session expired (status {response.status}). Run `/login meta` to sign in "
            f"again.{error_detail(json)}"
        )
    if not response.ok:
        raise RuntimeError(
            f"Meta API key mint failed with status {response.status}{error_detail(json)}"
        )
    api_key = (json or {}).get("api_key")
    if not isinstance(api_key, str) or not api_key:
        action_url = trusted_http_url((json or {}).get("action_url"))
        raise RuntimeError(
            "Meta did not issue an API key."
            + (f" Complete setup at {action_url}" if action_url else "")
        )
    return {
        "type": "oauth",
        "refresh": identity_token,
        "access": api_key,
        "expires": now_ms() + API_KEY_LIFETIME_MS,
    }


async def login_meta(
    interaction: ProviderAuthInteraction, _options: LoginOptions | None = None
) -> OAuthCredential:
    try:
        device = await start_device_authorization(interaction.signal)
        event: AuthDeviceCodeEvent = {
            "type": "device_code",
            "userCode": device["userCode"],
            "verificationUri": device["verificationUri"],
        }
        if (interval_seconds_value := device.get("intervalSeconds")) is not None:
            event["intervalSeconds"] = interval_seconds_value
        if (expires_in_seconds_value := device.get("expiresInSeconds")) is not None:
            event["expiresInSeconds"] = expires_in_seconds_value
        interaction.notify(event)
        identity_token = await poll_for_identity_token(device, interaction.signal)
        interaction.notify(
            {"type": "progress", "message": "Enabling Meta Model API access..."}
        )
        return await mint_api_key(identity_token, interaction.signal)
    except Exception:
        # An in-flight request rejects on abort; the login UI matches on this message.
        if interaction.signal.aborted:
            raise RuntimeError("Login cancelled") from None
        raise


async def _refresh(credential: OAuthCredential, signal: AbortSignal) -> OAuthCredential:
    return await mint_api_key(credential["refresh"], signal)


async def _to_auth(credential: OAuthCredential) -> ModelAuth:
    return {"apiKey": credential["access"]}


meta_o_auth = OAuthAuth(
    name="Meta (Muse subscription)",
    is_subscription=True,
    login_label="Sign in with Meta",
    login=login_meta,
    refresh=_refresh,
    to_auth=_to_auth,
)
