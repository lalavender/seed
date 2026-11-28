"""OpenAI Codex OAuth 流程。"""

import base64
import binascii
import json
import math
import secrets
from typing import Any, TypedDict, cast
from urllib.parse import parse_qs, urlencode, urlsplit

from ...utils.abort_signal import AbortSignal
from ...utils.clock import now_ms
from ...utils.provider_env import get_provider_env_value
from ..types import (
    AuthDeviceCodeEvent,
    LoginOptions,
    ModelAuth,
    OAuthAuth,
    OAuthCredential,
    ProviderAuthInteraction,
)
from .callback_server import (
    OAuthCallbackServer,
    OAuthCallbackServerOptions,
    start_o_auth_callback_server,
    wait_for_callback_or_manual_input,
)
from .device_code import OAuthDeviceCodePollOptions, poll_o_auth_device_code_flow
from .oauth_http import request
from .pkce import generate_pkce

CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"
AUTH_BASE_URL = "https://auth.openai.com"
AUTHORIZE_URL = f"{AUTH_BASE_URL}/oauth/authorize"
TOKEN_URL = f"{AUTH_BASE_URL}/oauth/token"
REDIRECT_URI = "http://localhost:1455/auth/callback"
DEVICE_USER_CODE_URL = f"{AUTH_BASE_URL}/api/accounts/deviceauth/usercode"
DEVICE_TOKEN_URL = f"{AUTH_BASE_URL}/api/accounts/deviceauth/token"
DEVICE_VERIFICATION_URI = f"{AUTH_BASE_URL}/codex/device"
DEVICE_REDIRECT_URI = f"{AUTH_BASE_URL}/deviceauth/callback"
DEVICE_CODE_TIMEOUT_SECONDS = 15 * 60
OPENAI_CODEX_BROWSER_LOGIN_METHOD = "browser"
OPENAI_CODEX_DEVICE_CODE_LOGIN_METHOD = "device_code"
SCOPE = "openid profile email offline_access"
JWT_CLAIM_PATH = "https://api.openai.com/auth"


class OAuthToken(TypedDict):
    access: str
    refresh: str
    expires: float


class DeviceAuthInfo(TypedDict):
    deviceAuthId: str
    userCode: str
    intervalSeconds: float


class DeviceTokenSuccess(TypedDict):
    authorizationCode: str
    codeVerifier: str


class CodexCredential(OAuthCredential):
    accountId: str


def get_callback_host() -> str:
    return get_provider_env_value("SEED_OAUTH_CALLBACK_HOST") or "127.0.0.1"


def create_state() -> str:
    return secrets.token_bytes(16).hex()


def parse_authorization_input(input: str) -> dict[str, str]:
    value = input.strip()
    if not value:
        return {}

    try:
        parts = urlsplit(value)
    except ValueError:
        parts = None
    if parts is not None and (parts.scheme or parts.netloc) and parts.query:
        query = {key: values[0] for key, values in parse_qs(parts.query).items()}
        parsed: dict[str, str] = {}
        if code_value := query.get("code"):
            parsed["code"] = code_value
        if state_value := query.get("state"):
            parsed["state"] = state_value
        return parsed

    if "#" in value:
        code, _, state = value.partition("#")
        parsed = {"code": code}
        if state:
            parsed["state"] = state
        return parsed

    if "code=" in value:
        query = {key: values[0] for key, values in parse_qs(value.lstrip("?")).items()}
        parsed = {}
        if code_value := query.get("code"):
            parsed["code"] = code_value
        if state_value := query.get("state"):
            parsed["state"] = state_value
        return parsed

    return {"code": value}


def decode_jwt(token: str) -> dict[str, Any] | None:
    try:
        parts = token.split(".")
        if len(parts) != 3:
            return None
        payload = parts[1]
        padded = payload + "=" * (-len(payload) % 4)
        decoded = base64.urlsafe_b64decode(padded.encode("ascii"))
        parsed = json.loads(decoded)
        return parsed if isinstance(parsed, dict) else None
    except ValueError, binascii.Error, UnicodeDecodeError:
        return None


async def fetch_with_login_cancellation(
    method: str,
    url: str,
    *,
    json_body: Any = None,
    form: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
    signal: AbortSignal,
) -> Any:
    try:
        return await request(
            method,
            url,
            json_body=json_body,
            form=form,
            headers=headers,
            signal=signal,
        )
    except Exception:
        if signal.aborted:
            raise RuntimeError("Login cancelled") from None
        raise


async def read_token_response(response: Any, operation: str) -> OAuthToken:
    if not response.ok:
        raise RuntimeError(
            f"OpenAI Codex token {operation} failed ({response.status}): "
            f"{response.text or response.status_text}"
        )
    json_body = response.body if isinstance(response.body, dict) else None
    access = (json_body or {}).get("access_token")
    refresh = (json_body or {}).get("refresh_token")
    expires_in = (json_body or {}).get("expires_in")
    if not access or not refresh or not isinstance(expires_in, (int, float)):
        raise RuntimeError(
            f"OpenAI Codex token {operation} response missing fields: {json_body}"
        )
    return {
        "access": str(access),
        "refresh": str(refresh),
        "expires": now_ms() + expires_in * 1000,
    }


async def exchange_authorization_code(
    code: str, verifier: str, redirect_uri: str, signal: AbortSignal
) -> OAuthToken:
    response = await fetch_with_login_cancellation(
        "POST",
        TOKEN_URL,
        form={
            "grant_type": "authorization_code",
            "client_id": CLIENT_ID,
            "code": code,
            "code_verifier": verifier,
            "redirect_uri": redirect_uri,
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        signal=signal,
    )
    return await read_token_response(response, "exchange")


async def refresh_access_token(refresh_token: str, signal: AbortSignal) -> OAuthToken:
    try:
        response = await request(
            "POST",
            TOKEN_URL,
            form={
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": CLIENT_ID,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            signal=signal,
        )
    except Exception as error:
        raise RuntimeError(f"OpenAI Codex token refresh error: {error}") from error
    return await read_token_response(response, "refresh")


async def start_open_ai_codex_device_auth(signal: AbortSignal) -> DeviceAuthInfo:
    response = await fetch_with_login_cancellation(
        "POST",
        DEVICE_USER_CODE_URL,
        json_body={"client_id": CLIENT_ID},
        headers={"Content-Type": "application/json"},
        signal=signal,
    )

    if not response.ok:
        if response.status == 404:
            raise RuntimeError(
                "OpenAI Codex device code login is not enabled for this server. Use browser "
                "login or verify the server URL."
            )
        raise RuntimeError(
            f"OpenAI Codex device code request failed with status {response.status}"
            + (f": {response.text}" if response.text else "")
        )

    json_body = response.body if isinstance(response.body, dict) else None
    raw_interval = (json_body or {}).get("interval")
    if isinstance(raw_interval, str):
        try:
            interval_seconds: Any = float(raw_interval.strip())
        except ValueError:
            interval_seconds = None
    else:
        interval_seconds = raw_interval
    device_auth_id = (json_body or {}).get("device_auth_id")
    user_code = (json_body or {}).get("user_code")
    if (
        not device_auth_id
        or not user_code
        or not isinstance(interval_seconds, (int, float))
        or not math.isfinite(interval_seconds)
        or interval_seconds < 0
    ):
        raise RuntimeError(f"Invalid OpenAI Codex device code response: {json_body}")

    return {
        "deviceAuthId": str(device_auth_id),
        "userCode": str(user_code),
        "intervalSeconds": float(interval_seconds),
    }


async def poll_open_ai_codex_device_auth(
    device: DeviceAuthInfo, signal: AbortSignal
) -> DeviceTokenSuccess:
    async def poll() -> Any:
        response = await fetch_with_login_cancellation(
            "POST",
            DEVICE_TOKEN_URL,
            json_body={
                "device_auth_id": device["deviceAuthId"],
                "user_code": device["userCode"],
            },
            headers={"Content-Type": "application/json"},
            signal=signal,
        )

        if response.ok:
            json_body = response.body if isinstance(response.body, dict) else None
            authorization_code = (json_body or {}).get("authorization_code")
            code_verifier = (json_body or {}).get("code_verifier")
            if not authorization_code or not code_verifier:
                return {
                    "status": "failed",
                    "message": (
                        f"Invalid OpenAI Codex device auth token response: {json_body}"
                    ),
                }
            return {
                "status": "complete",
                "value": {
                    "authorizationCode": str(authorization_code),
                    "codeVerifier": str(code_verifier),
                },
            }

        if response.status in (403, 404):
            return {"status": "pending"}

        error_code: Any = None
        try:
            body = json.loads(response.text) if response.text else None
            error = body.get("error") if isinstance(body, dict) else None
            error_code = error.get("code") if isinstance(error, dict) else error
        except ValueError:
            error_code = None

        if error_code == "deviceauth_authorization_pending":
            return {"status": "pending"}
        if error_code == "slow_down":
            return {"status": "slow_down"}

        return {
            "status": "failed",
            "message": (
                f"OpenAI Codex device auth failed with status {response.status}"
                + (f": {response.text}" if response.text else "")
            ),
        }

    options: OAuthDeviceCodePollOptions[DeviceTokenSuccess] = {
        "intervalSeconds": device["intervalSeconds"],
        "expiresInSeconds": DEVICE_CODE_TIMEOUT_SECONDS,
        "signal": signal,
        "poll": poll,
    }
    return await poll_o_auth_device_code_flow(options)


async def create_authorization_flow(originator: str = "seed") -> dict[str, str]:
    pkce = generate_pkce()
    state = create_state()
    params = urlencode(
        {
            "response_type": "code",
            "client_id": CLIENT_ID,
            "redirect_uri": REDIRECT_URI,
            "scope": SCOPE,
            "code_challenge": pkce["challenge"],
            "code_challenge_method": "S256",
            "state": state,
            "id_token_add_organizations": "true",
            "codex_cli_simplified_flow": "true",
            "originator": originator,
        }
    )
    return {
        "verifier": pkce["verifier"],
        "state": state,
        "url": f"{AUTHORIZE_URL}?{params}",
    }


def get_account_id(access_token: str) -> str | None:
    payload = decode_jwt(access_token)
    auth = payload.get(JWT_CLAIM_PATH) if payload else None
    account_id = auth.get("chatgpt_account_id") if isinstance(auth, dict) else None
    return account_id if isinstance(account_id, str) and account_id else None


def credentials_from_token(token: OAuthToken) -> CodexCredential:
    account_id = get_account_id(token["access"])
    if not account_id:
        raise RuntimeError("Failed to extract accountId from token")
    return {
        "type": "oauth",
        "access": token["access"],
        "refresh": token["refresh"],
        "expires": token["expires"],
        "accountId": account_id,
    }


async def exchange_authorization_code_for_credentials(
    code: str, verifier: str, redirect_uri: str, signal: AbortSignal
) -> CodexCredential:
    return credentials_from_token(
        await exchange_authorization_code(code, verifier, redirect_uri, signal)
    )


async def login_open_ai_codex_device_code(
    interaction: ProviderAuthInteraction, _options: LoginOptions | None = None
) -> CodexCredential:
    device = await start_open_ai_codex_device_auth(interaction.signal)
    event: AuthDeviceCodeEvent = {
        "type": "device_code",
        "userCode": device["userCode"],
        "verificationUri": DEVICE_VERIFICATION_URI,
        "intervalSeconds": device["intervalSeconds"],
        "expiresInSeconds": DEVICE_CODE_TIMEOUT_SECONDS,
    }
    interaction.notify(event)
    authorization_code = await poll_open_ai_codex_device_auth(
        device, interaction.signal
    )
    return await exchange_authorization_code_for_credentials(
        authorization_code["authorizationCode"],
        authorization_code["codeVerifier"],
        DEVICE_REDIRECT_URI,
        interaction.signal,
    )


async def login_open_ai_codex(
    interaction: ProviderAuthInteraction, options: LoginOptions | None = None
) -> CodexCredential:
    flow = await create_authorization_flow((options or {}).get("agentName") or "seed")
    # Port 1455 is shared with the Codex CLI; when it is taken, fall back to the
    # pasted redirect URL.
    callback_options: OAuthCallbackServerOptions[str] = OAuthCallbackServerOptions(
        provider_name="OpenAI",
        host=get_callback_host(),
        port=1455,
        path="/auth/callback",
        state=flow["state"],
        complete=lambda code: _identity(code),
        signal=interaction.signal,
    )
    callback: OAuthCallbackServer[str] | None
    try:
        callback = await start_o_auth_callback_server(callback_options)
    except OSError:
        callback = None

    interaction.notify(
        {
            "type": "auth_url",
            "url": flow["url"],
            "instructions": "A browser window should open. Complete login to finish.",
        }
    )

    try:
        result = await wait_for_callback_or_manual_input(
            interaction,
            callback,
            {
                "message": (
                    "Complete login in your browser, or paste the authorization code / "
                    "redirect URL here:"
                ),
                "placeholder": REDIRECT_URI,
            },
        )
        code: str | None
        if result["type"] == "callback":
            code = cast("str", result["value"])
        else:
            parsed = parse_authorization_input(result["input"])
            if parsed.get("state") and parsed["state"] != flow["state"]:
                raise RuntimeError("State mismatch")
            code = parsed.get("code")

        if not code:
            raise RuntimeError("Missing authorization code")
        return await exchange_authorization_code_for_credentials(
            code, flow["verifier"], REDIRECT_URI, interaction.signal
        )
    finally:
        if callback is not None:
            callback.close()


async def refresh_open_ai_codex_token(
    refresh_token: str, signal: AbortSignal
) -> CodexCredential:
    return credentials_from_token(await refresh_access_token(refresh_token, signal))


async def _login(
    interaction: ProviderAuthInteraction, options: LoginOptions | None = None
) -> OAuthCredential:
    method = await interaction.prompt(
        {
            "type": "select",
            "message": "Select OpenAI Codex login method:",
            "options": [
                {
                    "id": OPENAI_CODEX_BROWSER_LOGIN_METHOD,
                    "label": "Browser login (default)",
                },
                {
                    "id": OPENAI_CODEX_DEVICE_CODE_LOGIN_METHOD,
                    "label": "Device code login (headless)",
                },
            ],
        }
    )
    if method == OPENAI_CODEX_DEVICE_CODE_LOGIN_METHOD:
        return await login_open_ai_codex_device_code(interaction, options)
    if method != OPENAI_CODEX_BROWSER_LOGIN_METHOD:
        raise RuntimeError(f"Unknown OpenAI Codex login method: {method}")
    return await login_open_ai_codex(interaction, options)


async def _refresh(credential: OAuthCredential, signal: AbortSignal) -> OAuthCredential:
    return await refresh_open_ai_codex_token(credential["refresh"], signal)


async def _to_auth(credential: OAuthCredential) -> ModelAuth:
    return {"apiKey": credential["access"]}


async def _identity(code: str) -> str:
    return code


openai_codex_o_auth = OAuthAuth(
    name="OpenAI (ChatGPT Plus/Pro)",
    is_subscription=True,
    login=_login,
    refresh=_refresh,
    to_auth=_to_auth,
)
