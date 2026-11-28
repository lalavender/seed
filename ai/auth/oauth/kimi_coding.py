"""Kimi Code 的 OAuth 设备码与刷新流程。"""

import math
from typing import Any, TypedDict
from urllib.parse import urlencode

from ...utils.abort_signal import AbortSignal
from ...utils.clock import now_ms
from ...utils.provider_env import get_provider_env_value
from ...utils.sleep import sleep
from ..types import (
    LoginOptions,
    ModelAuth,
    OAuthAuth,
    OAuthCredential,
    ProviderAuthInteraction,
)
from .device_code import OAuthDeviceCodePollResult, poll_o_auth_device_code_flow
from .oauth_http import HttpResponse, request
from .trusted_url import trusted_http_url

CLIENT_ID = "17e5f671-d194-4dfb-9706-5516cb48c098"
DEFAULT_OAUTH_HOST = "https://auth.kimi.com"
DEVICE_CODE_TIMEOUT_SECONDS = 15 * 60
DEFAULT_POLL_INTERVAL_SECONDS = 5
REQUEST_TIMEOUT_MS = 30 * 1000
REFRESH_MAX_RETRIES = 3


class DeviceAuthorization(TypedDict):
    deviceCode: str
    userCode: str
    verificationUri: str
    verificationUriComplete: str
    intervalSeconds: float
    expiresInSeconds: float


class TokenResponse(TypedDict):
    access: str
    refresh: str
    expires: float


def get_oauth_host() -> str:
    override = get_provider_env_value("KIMI_CODE_OAUTH_HOST") or get_provider_env_value(
        "KIMI_OAUTH_HOST"
    )
    return (override or DEFAULT_OAUTH_HOST).rstrip("/")


def form_url_encode(fields: dict[str, str]) -> str:
    return urlencode(fields)


def _read_json(response: HttpResponse) -> dict[str, Any] | None:
    return response.body if isinstance(response.body, dict) else None


async def start_device_authorization(
    oauth_host: str, signal: AbortSignal
) -> DeviceAuthorization:
    response = await request(
        "POST",
        f"{oauth_host}/api/oauth/device_authorization",
        form={"client_id": CLIENT_ID},
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        },
        signal=signal,
        timeout_ms=REQUEST_TIMEOUT_MS,
    )

    if not response.ok:
        text = response.text or ""
        raise RuntimeError(
            f"Kimi Code device authorization failed with status {response.status}"
            + (f": {text}" if text else "")
        )

    json = _read_json(response)
    device_code = json.get("device_code") if json else None
    user_code = json.get("user_code") if json else None
    verification_uri = trusted_http_url(json.get("verification_uri") if json else None)
    verification_uri_complete = trusted_http_url(
        json.get("verification_uri_complete") if json else None
    )
    if (
        not isinstance(device_code, str)
        or not isinstance(user_code, str)
        or not verification_uri
        or not verification_uri_complete
    ):
        raise RuntimeError(f"Invalid Kimi Code device authorization response: {json}")

    interval = json.get("interval") if json else None
    expires_in = json.get("expires_in") if json else None
    return {
        "deviceCode": device_code,
        "userCode": user_code,
        "verificationUri": verification_uri,
        "verificationUriComplete": verification_uri_complete,
        "intervalSeconds": (
            interval
            if isinstance(interval, (int, float))
            and math.isfinite(interval)
            and interval > 0
            else DEFAULT_POLL_INTERVAL_SECONDS
        ),
        "expiresInSeconds": (
            expires_in
            if isinstance(expires_in, (int, float))
            and math.isfinite(expires_in)
            and expires_in > 0
            else DEVICE_CODE_TIMEOUT_SECONDS
        ),
    }


def parse_token_response(json: dict[str, Any] | None, operation: str) -> TokenResponse:
    access_token = json.get("access_token") if json else None
    refresh_token = json.get("refresh_token") if json else None
    expires_in = json.get("expires_in") if json else None
    if (
        not isinstance(access_token, str)
        or not access_token
        or not isinstance(refresh_token, str)
        or not refresh_token
        or not isinstance(expires_in, (int, float))
        or not math.isfinite(expires_in)
        or expires_in <= 0
    ):
        raise RuntimeError(
            f"Kimi Code token {operation} response missing fields: {json}"
        )
    return {
        "access": access_token,
        "refresh": refresh_token,
        "expires": now_ms() + expires_in * 1000,
    }


async def poll_for_token(
    oauth_host: str, device: DeviceAuthorization, signal: AbortSignal
) -> TokenResponse:
    async def poll() -> OAuthDeviceCodePollResult[TokenResponse]:
        response = await request(
            "POST",
            f"{oauth_host}/api/oauth/token",
            form={
                "client_id": CLIENT_ID,
                "device_code": device["deviceCode"],
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            },
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
            },
            signal=signal,
            timeout_ms=REQUEST_TIMEOUT_MS,
        )

        if response.status >= 500:
            text = response.text or ""
            return {
                "status": "failed",
                "message": (
                    f"Kimi Code device token request failed with status {response.status}"
                    + (f": {text}" if text else "")
                ),
            }

        json = _read_json(response)
        if response.ok and isinstance(json and json.get("access_token"), str):
            try:
                return {
                    "status": "complete",
                    "value": parse_token_response(json, "poll"),
                }
            except RuntimeError as error:
                return {"status": "failed", "message": str(error)}

        error_code = json.get("error") if json else None
        description = (
            f": {json['error_description']}"
            if json and isinstance(json.get("error_description"), str)
            else ""
        )
        if error_code == "authorization_pending":
            return {"status": "pending"}
        if error_code == "slow_down":
            interval = json.get("interval") if json else None
            if isinstance(interval, (int, float)) and interval > 0:
                return {"status": "slow_down", "intervalSeconds": interval}
            return {"status": "slow_down"}
        if error_code == "expired_token":
            return {
                "status": "failed",
                "message": "Kimi Code device authorization expired. Please restart login.",
            }
        if error_code == "access_denied":
            return {"status": "failed", "message": "Kimi Code login was denied."}
        return {
            "status": "failed",
            "message": (
                f"Kimi Code device token request failed (status {response.status})"
                + (
                    f": {error_code}{description}"
                    if isinstance(error_code, str)
                    else ""
                )
            ),
        }

    return await poll_o_auth_device_code_flow(
        {
            "intervalSeconds": device["intervalSeconds"],
            "expiresInSeconds": device["expiresInSeconds"],
            "waitBeforeFirstPoll": True,
            "signal": signal,
            "poll": poll,
        }
    )


def is_retryable_refresh_failure(response: HttpResponse) -> bool:
    return response.status == 429 or response.status >= 500


async def refresh_token(
    oauth_host: str, refresh_token_value: str, signal: AbortSignal
) -> TokenResponse:
    last_error: RuntimeError | None = None
    for attempt in range(REFRESH_MAX_RETRIES + 1):
        if attempt > 0:
            await sleep(1000 * 2 ** (attempt - 1), signal)
        if signal.aborted:
            raise RuntimeError("Kimi Code token refresh aborted")

        try:
            response = await request(
                "POST",
                f"{oauth_host}/api/oauth/token",
                form={
                    "client_id": CLIENT_ID,
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token_value,
                },
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Accept": "application/json",
                },
                signal=signal,
                timeout_ms=REQUEST_TIMEOUT_MS,
            )
        except Exception as error:  # noqa: BLE001 - retried below
            last_error = (
                error if isinstance(error, RuntimeError) else RuntimeError(str(error))
            )
            continue

        json = _read_json(response)
        if response.ok:
            return parse_token_response(json, "refresh")

        # Unauthorized: the stored credential is dead; Models clears it and prompts re-login.
        if response.status in (401, 403) or (
            json is not None and json.get("error") == "invalid_grant"
        ):
            description = (
                f": {json['error_description']}"
                if json and isinstance(json.get("error_description"), str)
                else ""
            )
            raise RuntimeError(
                f"Kimi Code token refresh unauthorized (status {response.status}){description}"
            )

        if is_retryable_refresh_failure(response) and attempt < REFRESH_MAX_RETRIES:
            last_error = RuntimeError(
                f"Kimi Code token refresh failed with status {response.status}"
            )
            continue

        raise RuntimeError(
            f"Kimi Code token refresh failed with status {response.status}: {json}"
        )

    raise last_error or RuntimeError("Kimi Code token refresh failed")


async def login_kimi_coding(
    interaction: ProviderAuthInteraction, _options: LoginOptions | None = None
) -> OAuthCredential:
    oauth_host = get_oauth_host()
    device = await start_device_authorization(oauth_host, interaction.signal)
    interaction.notify(
        {
            "type": "device_code",
            "userCode": device["userCode"],
            "verificationUri": device["verificationUriComplete"],
            "intervalSeconds": device["intervalSeconds"],
            "expiresInSeconds": device["expiresInSeconds"],
        }
    )
    token = await poll_for_token(oauth_host, device, interaction.signal)
    return {
        "type": "oauth",
        "access": token["access"],
        "refresh": token["refresh"],
        "expires": token["expires"],
    }


async def _refresh(credential: OAuthCredential, signal: AbortSignal) -> OAuthCredential:
    token = await refresh_token(get_oauth_host(), credential["refresh"], signal)
    return {
        "type": "oauth",
        "access": token["access"],
        "refresh": token["refresh"],
        "expires": token["expires"],
    }


async def _to_auth(credential: OAuthCredential) -> ModelAuth:
    return {"headers": {"Authorization": f"Bearer {credential['access']}"}}


kimi_coding_o_auth = OAuthAuth(
    name="Kimi Code (subscription)",
    is_subscription=True,
    login_label="Sign in with Kimi Code",
    login=login_kimi_coding,
    refresh=_refresh,
    to_auth=_to_auth,
)
