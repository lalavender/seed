"""Radius 网关的 OAuth 浏览器与设备码流程."""

import json
import uuid
from typing import Any, Required, TypedDict, cast
from urllib.parse import urlencode, urlsplit

from ...utils.abort import AbortSignal
from ...utils.async_utils import now_ms
from ...utils.url import normalize_http_url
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
)
from .http.oauth_http import HttpResponse, request
from .http.trusted_url import trusted_http_url
from .pkce import generate_pkce

CALLBACK_HOST = "127.0.0.1"
CALLBACK_PORT = 1456
CALLBACK_PATH = "/oauth/callback"
REDIRECT_URI = f"http://{CALLBACK_HOST}:{CALLBACK_PORT}{CALLBACK_PATH}"
TOKEN_EXPIRY_SKEW_MS = 60_000
LOGIN_METHOD_BROWSER = "browser"
LOGIN_METHOD_DEVICE_CODE = "device-code"
OAUTH_CLIENT_ID = "pi-gateway"
OAUTH_SCOPE = "gateway offline_access"
OAUTH_DEVICE_CODE_GRANT_TYPE = "urn:ietf:params:oauth:grant-type:device_code"


class RadiusOAuthDiscovery(TypedDict):  # noqa: D101 - TypedDict 及子类，字段名即文档
    authorizationEndpoint: str


class DeviceAuthorizationResponse(TypedDict, total=False):  # noqa: D101 - TypedDict 及子类，字段名即文档
    device_code: Required[str]
    user_code: Required[str]
    verification_uri: Required[str]
    expires_in: float
    interval: float


class RadiusOAuthOptions(TypedDict):  # noqa: D101 - TypedDict 及子类，字段名即文档
    name: str
    gateway: str


class OAuthResponseError(Exception):
    """带 OAuth 错误码（如有）的非 2xx 网关响应."""

    def __init__(
        self,
        status: int,
        oauth_error: str | None,
        description: str | None,
        message: str,
    ) -> None:
        if oauth_error:
            detail = f"{oauth_error}: {description}" if description else oauth_error
        else:
            detail = description or str(status)
        super().__init__(f"{message}: {detail}")
        self.status = status
        self.oauth_error = oauth_error


def _url(gateway: str, path: str) -> str:
    base = urlsplit(gateway)
    prefix = base.path.rstrip("/")
    return f"{base.scheme}://{base.netloc}{prefix}{path}"


async def load_radius_o_auth_discovery(
    gateway: str, signal: AbortSignal
) -> RadiusOAuthDiscovery:
    response = await request(
        "GET",
        _url(gateway, "/v1/oauth"),
        headers={"accept": "application/json"},
        signal=signal,
    )
    if not response.ok:
        raise RuntimeError(
            f"Could not load Radius OAuth config from {gateway}: {response.status} {response.text}"
        )
    discovery = response.body if isinstance(response.body, dict) else {}
    authorization_endpoint = trusted_http_url(discovery.get("authorizationEndpoint"))
    if not authorization_endpoint:
        raise RuntimeError(f"Invalid Radius OAuth config from {gateway}")
    return {"authorizationEndpoint": authorization_endpoint}


async def read_o_auth_response_error(
    response: HttpResponse, message: str
) -> OAuthResponseError:
    text = response.text or ""
    oauth_error: str | None = None
    description: str | None = None

    if text:
        try:
            data = json.loads(text)
            if isinstance(data, dict):
                oauth_error = (
                    data.get("error") if isinstance(data.get("error"), str) else None
                )
                description = (
                    data.get("error_description")
                    if isinstance(data.get("error_description"), str)
                    else None
                )
        except ValueError:
            description = text

    return OAuthResponseError(response.status, oauth_error, description, message)


async def request_o_auth_token(
    gateway: str, form: dict[str, str], signal: AbortSignal
) -> OAuthCredential:
    try:
        response = await request(
            "POST",
            _url(gateway, "/v1/oauth/token"),
            form=form,
            headers={
                "accept": "application/json",
                "content-type": "application/x-www-form-urlencoded",
            },
            signal=signal,
        )
    except Exception:
        if signal.aborted:
            raise RuntimeError("Login cancelled") from None
        raise

    if not response.ok:
        raise await read_o_auth_response_error(
            response, "Radius OAuth token request failed"
        )

    data = response.body if isinstance(response.body, dict) else {}
    credential: OAuthCredential = {
        "type": "oauth",
        "access": str(data.get("access_token") or ""),
        "refresh": str(data.get("refresh_token") or ""),
        "expires": now_ms()
        + float(data.get("expires_in") or 0) * 1000
        - TOKEN_EXPIRY_SKEW_MS,
    }
    if isinstance(data.get("scope"), str):
        cast("dict[str, Any]", credential)["scope"] = data["scope"]
    return credential


async def login_with_browser(
    gateway: str, authorization_endpoint: str, interaction: ProviderAuthInteraction
) -> OAuthCredential:
    pkce = generate_pkce()
    state = str(uuid.uuid4())
    authorize_url = (
        authorization_endpoint
        + "?"
        + urlencode(
            {
                "response_type": "code",
                "client_id": OAUTH_CLIENT_ID,
                "redirect_uri": REDIRECT_URI,
                "scope": OAUTH_SCOPE,
                "code_challenge": pkce["challenge"],
                "code_challenge_method": "S256",
                "handoff": "url",
                "state": state,
            }
        )
    )

    callback_options: OAuthCallbackServerOptions[OAuthCredential] = (
        OAuthCallbackServerOptions(
            provider_name="Radius",
            host=CALLBACK_HOST,
            port=CALLBACK_PORT,
            path=CALLBACK_PATH,
            state=state,
            complete=lambda code: request_o_auth_token(
                gateway,
                {
                    "grant_type": "authorization_code",
                    "client_id": OAUTH_CLIENT_ID,
                    "redirect_uri": REDIRECT_URI,
                    "code": code,
                    "code_verifier": pkce["verifier"],
                },
                interaction.signal,
            ),
            signal=interaction.signal,
        )
    )
    callback: OAuthCallbackServer[OAuthCredential] = await start_o_auth_callback_server(
        callback_options
    )
    interaction.notify(
        {
            "type": "progress",
            "message": f"Listening for OAuth callback on {REDIRECT_URI}",
        }
    )
    interaction.notify(
        {
            "type": "auth_url",
            "url": authorize_url,
            "instructions": "Continue in your browser.",
        }
    )

    try:
        credential = await callback.wait()
        if credential is None:
            raise RuntimeError("OAuth callback did not complete.")
        return credential
    finally:
        callback.close()


async def request_device_authorization(
    gateway: str, signal: AbortSignal
) -> DeviceAuthorizationResponse:
    try:
        response = await request(
            "POST",
            _url(gateway, "/v1/oauth/device"),
            form={"client_id": OAUTH_CLIENT_ID, "scope": OAUTH_SCOPE},
            headers={
                "accept": "application/json",
                "content-type": "application/x-www-form-urlencoded",
            },
            signal=signal,
        )
    except Exception:
        if signal.aborted:
            raise RuntimeError("Login cancelled") from None
        raise

    if not response.ok:
        raise await read_o_auth_response_error(
            response, "Radius OAuth device authorization failed"
        )

    data = response.body if isinstance(response.body, dict) else {}
    if not (
        data.get("device_code")
        and data.get("user_code")
        and data.get("verification_uri")
        and data.get("expires_in")
    ):
        raise RuntimeError(
            "Radius OAuth device authorization response is missing required fields"
        )
    verification_uri = trusted_http_url(data["verification_uri"])
    if not verification_uri:
        raise RuntimeError(
            "Untrusted verification_uri in Radius OAuth device authorization response"
        )

    result: DeviceAuthorizationResponse = {
        "device_code": str(data["device_code"]),
        "user_code": str(data["user_code"]),
        "verification_uri": verification_uri,
        "expires_in": float(data["expires_in"]),
    }
    if isinstance(data.get("interval"), (int, float)):
        result["interval"] = float(data["interval"])
    return result


async def login_with_device_code(
    gateway: str, interaction: ProviderAuthInteraction
) -> OAuthCredential:
    device = await request_device_authorization(gateway, interaction.signal)
    event: AuthDeviceCodeEvent = {
        "type": "device_code",
        "userCode": device["user_code"],
        "verificationUri": device["verification_uri"],
    }
    if (interval_value := device.get("interval")) is not None:
        event["intervalSeconds"] = interval_value
    if (expires_in_value := device.get("expires_in")) is not None:
        event["expiresInSeconds"] = expires_in_value
    interaction.notify(event)

    async def poll() -> Any:
        try:
            credentials = await request_o_auth_token(
                gateway,
                {
                    "grant_type": OAUTH_DEVICE_CODE_GRANT_TYPE,
                    "client_id": OAUTH_CLIENT_ID,
                    "device_code": device["device_code"],
                },
                interaction.signal,
            )
            return {"status": "complete", "value": credentials}
        except OAuthResponseError as error:
            if error.oauth_error == "authorization_pending":
                return {"status": "pending"}
            if error.oauth_error == "slow_down":
                return {"status": "slow_down"}
            if error.oauth_error == "expired_token":
                return {"status": "failed", "message": "Device authorization expired."}
            if error.oauth_error == "access_denied":
                return {
                    "status": "failed",
                    "message": "Device authorization was denied.",
                }
            raise

    options: OAuthDeviceCodePollOptions[OAuthCredential] = {
        "signal": interaction.signal,
        "poll": poll,
    }
    if (expires_in_value := device.get("expires_in")) is not None:
        options["expiresInSeconds"] = expires_in_value
    if (interval_value := device.get("interval")) is not None:
        options["intervalSeconds"] = interval_value
    return await poll_o_auth_device_code_flow(options)


def create_radius_o_auth(options: RadiusOAuthOptions) -> OAuthAuth:
    gateway = normalize_http_url(options["gateway"])
    name = options["name"]

    async def login(
        interaction: ProviderAuthInteraction, _options: LoginOptions | None = None
    ) -> OAuthCredential:
        login_method = await interaction.prompt(
            {
                "type": "select",
                "message": f"Sign in to {name}:",
                "options": [
                    {
                        "id": LOGIN_METHOD_BROWSER,
                        "label": "Sign in with browser (recommended)",
                    },
                    {
                        "id": LOGIN_METHOD_DEVICE_CODE,
                        "label": "Sign in with device code (when signing in from another device)",
                    },
                ],
            }
        )
        if login_method == LOGIN_METHOD_DEVICE_CODE:
            return await login_with_device_code(gateway, interaction)
        if login_method == LOGIN_METHOD_BROWSER:
            discovery = await load_radius_o_auth_discovery(gateway, interaction.signal)
            return await login_with_browser(
                gateway, discovery["authorizationEndpoint"], interaction
            )
        raise RuntimeError(f"Unknown {name} sign-in method: {login_method}")

    async def refresh(
        credential: OAuthCredential, signal: AbortSignal
    ) -> OAuthCredential:
        return await request_o_auth_token(
            gateway,
            {
                "grant_type": "refresh_token",
                "client_id": OAUTH_CLIENT_ID,
                "refresh_token": credential["refresh"],
            },
            signal,
        )

    async def to_auth(credential: OAuthCredential) -> ModelAuth:
        return {"apiKey": credential["access"]}

    return OAuthAuth(
        name=name, login=login, refresh=refresh, to_auth=to_auth, is_subscription=False
    )
