"""OpenAI Codex OAuth 流程."""

import base64
import binascii
import json
import math
import secrets
from typing import Any, TypedDict, cast
from urllib.parse import urlencode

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
from .http.callback_server import (
    OAuthCallbackServer,
    OAuthCallbackServerOptions,
    start_o_auth_callback_server,
    wait_for_callback_or_manual_input,
)
from .http.oauth_http import request
from .pkce import generate_pkce
from .shared import get_callback_host, parse_authorization_input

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


class OAuthToken(TypedDict):  # noqa: D101 - TypedDict 及子类，字段名即文档
    access: str
    refresh: str
    expires: float


class DeviceAuthInfo(TypedDict):  # noqa: D101 - TypedDict 及子类，字段名即文档
    deviceAuthId: str
    userCode: str
    intervalSeconds: float


class DeviceTokenSuccess(TypedDict):  # noqa: D101 - TypedDict 及子类，字段名即文档
    authorizationCode: str
    codeVerifier: str


class CodexCredential(OAuthCredential):  # noqa: D101 - TypedDict 及子类，字段名即文档
    accountId: str


def create_state() -> str:
    """生成一次授权用的随机 state，用于回调时校验请求来源."""
    return secrets.token_bytes(16).hex()


def decode_jwt(token: str) -> dict[str, Any] | None:
    """解出 JWT 载荷；结构不合法或是空值时返回 None，不抛错."""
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
    """发请求并允许登录流程被中止；中止时抛错而不是静默返回."""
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
    """读取 token 响应；失败时抛错并带上状态码与响应文本."""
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
    """用授权码换取 token；失败时抛错而不是返回空凭据."""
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
    """用 refresh token 换新的访问 token；可被中止."""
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
    """发起设备码流程并返回设备码与轮询所需信息."""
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
    """按设备码轮询直到拿到 token；complete/failed/slow_down 三种结果都处理."""

    async def poll() -> Any:
        """执行一次设备码轮询请求."""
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
    """构造授权链接与 state；各字段按 provider 要求编码."""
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
    """从访问 token 取账号 ID；取不到返回 None，由调用方决定是否失败."""
    payload = decode_jwt(access_token)
    auth = payload.get(JWT_CLAIM_PATH) if payload else None
    account_id = auth.get("chatgpt_account_id") if isinstance(auth, dict) else None
    return account_id if isinstance(account_id, str) and account_id else None


def credentials_from_token(token: OAuthToken) -> CodexCredential:
    """把 token 转成凭据；缺账号 ID 时抛错，避免带着坏凭据继续."""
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
    """换取授权码并直接整理成凭据."""
    return credentials_from_token(
        await exchange_authorization_code(code, verifier, redirect_uri, signal)
    )


async def login_open_ai_codex_device_code(
    interaction: ProviderAuthInteraction, _options: LoginOptions | None = None
) -> CodexCredential:
    """走完整的设备码登录，并把中间的设备码事件推给界面."""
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
    """走浏览器回调式登录；回调端口被占用时回退到备选方案."""
    flow = await create_authorization_flow((options or {}).get("agentName") or "seed")
    # 端口 1455 与 Codex CLI 共享；被占用时回退到
    # 粘贴重定向 URL。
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
    """刷新 token 并整理成凭据."""
    return credentials_from_token(await refresh_access_token(refresh_token, signal))


async def _login(
    interaction: ProviderAuthInteraction, options: LoginOptions | None = None
) -> OAuthCredential:
    """按调用方选择的方式执行登录，供上层统一入口复用."""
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
    """刷新凭据；失败时抛错而不是返回旧凭据."""
    return await refresh_open_ai_codex_token(credential["refresh"], signal)


async def _to_auth(credential: OAuthCredential) -> ModelAuth:
    """把凭据转成模型鉴权信息，供后续请求使用."""
    return {"apiKey": credential["access"]}


async def _identity(code: str) -> str:
    """用授权码换取该账号的标识，用于区分多个登录账号."""
    return code


openai_codex_o_auth = OAuthAuth(
    name="OpenAI (ChatGPT Plus/Pro)",
    is_subscription=True,
    login=_login,
    refresh=_refresh,
    to_auth=_to_auth,
)
