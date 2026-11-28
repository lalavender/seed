"""GitHub device flow, Copilot token exchange, and per-account model policy
handling. The Copilot token's ``proxy-ep`` selects the account-specific API
host, which the provider uses as ``baseUrl``.
"""

import base64
import math
import re
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import Any, Required, TypedDict, cast
from urllib.parse import urlsplit

from ...providers.github_copilot import GITHUB_COPILOT_MODELS
from ...utils.abort_signal import AbortSignal
from ...utils.clock import now_ms
from ...utils.sleep import sleep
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

CLIENT_ID = base64.b64decode("SXYxLmI1MDdhMDhjODdlY2ZlOTg=").decode("ascii")

COPILOT_HEADERS = {
    "User-Agent": "GitHubCopilotChat/0.35.0",
    "Editor-Version": "vscode/1.107.0",
    "Editor-Plugin-Version": "copilot-chat/0.35.0",
    "Copilot-Integration-Id": "vscode-chat",
}
COPILOT_API_VERSION = "2026-06-01"

_PROXY_EP = re.compile(r"proxy-ep=([^;]+)")


class DeviceCodeResponse(TypedDict, total=False):
    device_code: Required[str]
    user_code: Required[str]
    verification_uri: Required[str]
    interval: float
    expires_in: float


class CopilotCredential(OAuthCredential, total=False):
    """GitHub Copilot stores its enterprise host and the account's model list."""

    enterpriseUrl: str
    availableModelIds: list[str]


class ModelCatalogResult(TypedDict):
    availableModelIds: list[str]
    policyModelIds: list[str]


@dataclass
class RetryPolicy:
    max_retries: int
    max_elapsed_ms: float


def normalize_domain(input: str) -> str | None:
    trimmed = input.strip()
    if not trimmed:
        return None
    try:
        parts = urlsplit(trimmed if "://" in trimmed else f"https://{trimmed}")
    except ValueError:
        return None
    hostname = parts.hostname
    if not hostname or any(char.isspace() for char in hostname):
        # Python's urlsplit accepts hosts JavaScript's URL rejects.
        return None
    try:
        hostname.encode("idna")
    except UnicodeError:
        return None
    return hostname


def get_urls(domain: str) -> dict[str, str]:
    return {
        "deviceCodeUrl": f"https://{domain}/login/device/code",
        "accessTokenUrl": f"https://{domain}/login/oauth/access_token",
        "copilotTokenUrl": f"https://api.{domain}/copilot_internal/v2/token",
    }


def get_base_url_from_token(token: str) -> str | None:
    """Parse the ``proxy-ep`` from a Copilot token and convert it to an API base URL.

    Token format: ``tid=...;exp=...;proxy-ep=proxy.individual.githubcopilot.com;...``
    """
    match = _PROXY_EP.search(token)
    if not match:
        return None
    proxy_host = match.group(1)
    api_host = re.sub(r"^proxy\.", "api.", proxy_host)
    return f"https://{api_host}"


def get_git_hub_copilot_base_url(
    token: str | None = None, enterprise_domain: str | None = None
) -> str:
    if token:
        url_from_token = get_base_url_from_token(token)
        if url_from_token:
            return url_from_token
    if enterprise_domain:
        return f"https://copilot-api.{enterprise_domain}"
    return "https://api.individual.githubcopilot.com"


def as_record(value: Any) -> dict[str, Any] | None:
    return value if isinstance(value, dict) else None


def parse_git_hub_copilot_model_catalog(
    raw: Any, allow_policy_fallback: bool
) -> ModelCatalogResult:
    data = (as_record(raw) or {}).get("data")
    if not isinstance(data, list):
        raise RuntimeError("Invalid Copilot models response")  # noqa: TRY004 - response validation, not a Python type error

    account_models: list[dict[str, Any]] = []
    for raw_item in data:
        item = as_record(raw_item)
        if item is None:
            continue
        id = item.get("id")
        if not isinstance(id, str):
            continue
        capabilities = as_record(item.get("capabilities"))
        supports = as_record((capabilities or {}).get("supports"))
        if (supports or {}).get("tool_calls") is False:
            continue
        account_models.append(
            {
                "id": id,
                "pickerEnabled": item.get("model_picker_enabled") is True,
                "policyState": (as_record(item.get("policy")) or {}).get("state"),
            }
        )

    picker_model_ids = [
        model["id"]
        for model in account_models
        if model["pickerEnabled"] and model["policyState"] != "disabled"
    ]
    use_policy_fallback = allow_policy_fallback and not picker_model_ids
    if picker_model_ids or not allow_policy_fallback:
        available_model_ids = picker_model_ids
    else:
        available_model_ids = [
            model["id"] for model in account_models if model["policyState"] == "enabled"
        ]
    policy_model_ids = [
        model["id"]
        for model in account_models
        if model["policyState"] == "unconfigured"
        and model["id"] in GITHUB_COPILOT_MODELS
        and (model["pickerEnabled"] or use_policy_fallback)
    ]
    return {
        "availableModelIds": available_model_ids,
        "policyModelIds": policy_model_ids,
    }


async def fetch_with_rate_limit_retry(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    json_body: Any = None,
    signal: AbortSignal,
    retry_policy: RetryPolicy,
) -> HttpResponse:
    retry_deadline = (
        now_ms() + retry_policy.max_elapsed_ms
        if retry_policy.max_retries > 0 and retry_policy.max_elapsed_ms > 0
        else None
    )
    attempt = 0
    while True:
        response = await request(
            method,
            url,
            headers=headers,
            json_body=json_body,
            signal=signal,
            timeout_ms=5000,
        )
        if response.status != 429 or attempt == retry_policy.max_retries:
            return response

        retry_after = (response.headers or {}).get("retry-after")
        delay_ms = 500 * 2**attempt
        if retry_after:
            try:
                seconds = float(retry_after)
            except ValueError:
                seconds = math.nan
            if math.isnan(seconds):
                delay_ms = _parse_http_date_ms(retry_after) - now_ms()
            else:
                delay_ms = seconds * 1000
            if not math.isfinite(delay_ms):
                return response
        delay_ms = max(0.0, delay_ms)
        if retry_deadline is not None and delay_ms >= retry_deadline - now_ms():
            return response
        await sleep(delay_ms, signal)
        attempt += 1


async def fetch_git_hub_copilot_models(
    copilot_token: str,
    enterprise_domain: str | None,
    signal: AbortSignal,
    retry_policy: RetryPolicy,
) -> ModelCatalogResult:
    base_url = get_git_hub_copilot_base_url(copilot_token, enterprise_domain)
    # Some Individual accounts return false for every picker flag despite explicit
    # enabled policies. Limit the fallback to that endpoint.
    allow_policy_fallback = base_url == "https://api.individual.githubcopilot.com"
    response = await fetch_with_rate_limit_retry(
        f"{base_url}/models",
        headers={
            "Accept": "application/json",
            "Authorization": f"Bearer {copilot_token}",
            **COPILOT_HEADERS,
            "X-GitHub-Api-Version": COPILOT_API_VERSION,
        },
        signal=signal,
        retry_policy=retry_policy,
    )
    if not response.ok:
        raise RuntimeError(f"{response.status} {response.status_text}: {response.text}")
    return parse_git_hub_copilot_model_catalog(response.body, allow_policy_fallback)


async def fetch_json(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    form: dict[str, str] | None = None,
    signal: AbortSignal,
) -> Any:
    response = await request(
        method, url, headers=headers, form=form, signal=signal, timeout_ms=30_000
    )
    if not response.ok:
        raise RuntimeError(f"{response.status} {response.status_text}: {response.text}")
    return response.body


async def start_device_flow(domain: str, signal: AbortSignal) -> DeviceCodeResponse:
    urls = get_urls(domain)
    data = await fetch_json(
        urls["deviceCodeUrl"],
        method="POST",
        headers={
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": "GitHubCopilotChat/0.35.0",
        },
        form={"client_id": CLIENT_ID, "scope": "read:user"},
        signal=signal,
    )

    if not isinstance(data, dict):
        raise RuntimeError("Invalid device code response")  # noqa: TRY004 - response validation, not a Python type error

    device_code = data.get("device_code")
    user_code = data.get("user_code")
    verification_uri = data.get("verification_uri")
    interval = data.get("interval")
    expires_in = data.get("expires_in")

    if (
        not isinstance(device_code, str)
        or not isinstance(user_code, str)
        or not isinstance(verification_uri, str)
        or (interval is not None and not isinstance(interval, (int, float)))
        or not isinstance(expires_in, (int, float))
    ):
        raise RuntimeError("Invalid device code response fields")

    trusted_verification_uri = trusted_http_url(verification_uri)
    if not trusted_verification_uri:
        raise RuntimeError("Untrusted verification_uri in device code response")

    result: DeviceCodeResponse = {
        "device_code": device_code,
        "user_code": user_code,
        "verification_uri": trusted_verification_uri,
        "expires_in": expires_in,
    }
    if isinstance(interval, (int, float)):
        result["interval"] = interval
    return result


async def poll_for_git_hub_access_token(
    domain: str, device: DeviceCodeResponse, signal: AbortSignal
) -> str:
    urls = get_urls(domain)

    async def poll() -> Any:
        raw = await fetch_json(
            urls["accessTokenUrl"],
            method="POST",
            headers={
                "Accept": "application/json",
                "Content-Type": "application/x-www-form-urlencoded",
                "User-Agent": "GitHubCopilotChat/0.35.0",
            },
            form={
                "client_id": CLIENT_ID,
                "device_code": device["device_code"],
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            },
            signal=signal,
        )

        if isinstance(raw, dict) and isinstance(raw.get("access_token"), str):
            return {"status": "complete", "value": raw["access_token"]}

        if isinstance(raw, dict) and isinstance(raw.get("error"), str):
            error = raw["error"]
            description = raw.get("error_description")
            interval = raw.get("interval")
            if error == "authorization_pending":
                return {"status": "pending"}
            if error == "slow_down":
                if isinstance(interval, (int, float)):
                    return {"status": "slow_down", "intervalSeconds": interval}
                return {"status": "slow_down"}
            suffix = f": {description}" if description else ""
            return {
                "status": "failed",
                "message": f"Device flow failed: {error}{suffix}",
            }

        return {"status": "failed", "message": "Invalid device token response"}

    options: OAuthDeviceCodePollOptions[str] = {
        "waitBeforeFirstPoll": True,
        "signal": signal,
        "poll": poll,
    }
    if (interval_value := device.get("interval")) is not None:
        options["intervalSeconds"] = interval_value
    if (expires_in_value := device.get("expires_in")) is not None:
        options["expiresInSeconds"] = expires_in_value
    return await poll_o_auth_device_code_flow(options)


async def refresh_git_hub_copilot_access_token(
    refresh_token: str, enterprise_domain: str | None, signal: AbortSignal
) -> CopilotCredential:
    domain = enterprise_domain or "github.com"
    urls = get_urls(domain)

    raw = await fetch_json(
        urls["copilotTokenUrl"],
        headers={
            "Accept": "application/json",
            "Authorization": f"Bearer {refresh_token}",
            **COPILOT_HEADERS,
        },
        signal=signal,
    )

    if not isinstance(raw, dict):
        raise RuntimeError("Invalid Copilot token response")  # noqa: TRY004 - response validation, not a Python type error

    token = raw.get("token")
    expires_at = raw.get("expires_at")

    if not isinstance(token, str) or not isinstance(expires_at, (int, float)):
        raise RuntimeError("Invalid Copilot token response fields")  # noqa: TRY004 - response validation, not a Python type error

    credential: CopilotCredential = {
        "type": "oauth",
        "refresh": refresh_token,
        "access": token,
        "expires": expires_at * 1000 - 5 * 60 * 1000,
    }
    if enterprise_domain is not None:
        credential["enterpriseUrl"] = enterprise_domain
    return credential


async def refresh_git_hub_copilot_token(
    refresh_token: str, enterprise_domain: str | None, signal: AbortSignal
) -> CopilotCredential:
    credentials = await refresh_git_hub_copilot_access_token(
        refresh_token, enterprise_domain, signal
    )
    models = await fetch_git_hub_copilot_models(
        credentials["access"],
        enterprise_domain,
        signal,
        RetryPolicy(max_retries=0, max_elapsed_ms=0),
    )
    credentials["availableModelIds"] = models["availableModelIds"]
    return credentials


async def enable_git_hub_copilot_model(
    token: str, model_id: str, enterprise_domain: str | None, signal: AbortSignal
) -> bool:
    """Enable a model for the user's GitHub Copilot account.

    Required for some models (like Claude, Grok) before they can be used.
    """
    base_url = get_git_hub_copilot_base_url(token, enterprise_domain)
    url = f"{base_url}/models/{model_id}/policy"

    try:
        response = await fetch_with_rate_limit_retry(
            url,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {token}",
                **COPILOT_HEADERS,
                "openai-intent": "chat-policy",
                "x-interaction-type": "chat-policy",
            },
            json_body={"state": "enabled"},
            signal=signal,
            retry_policy=RetryPolicy(max_retries=2, max_elapsed_ms=5000),
        )
    except Exception:
        if signal.aborted:
            raise
        return False
    if response.status == 429:
        raise RuntimeError(f"{response.status} {response.status_text}: {response.text}")
    return response.ok


async def enable_git_hub_copilot_models(
    token: str, model_ids: list[str], enterprise_domain: str | None, signal: AbortSignal
) -> list[str]:
    """Enable the requested models; policy updates are best effort.

    Exhausted rate limiting stops the batch.
    """
    enabled_model_ids: list[str] = []
    for model_id in model_ids:
        try:
            if await enable_git_hub_copilot_model(
                token, model_id, enterprise_domain, signal
            ):
                enabled_model_ids.append(model_id)
        except Exception:
            if signal.aborted:
                raise
            break
    return enabled_model_ids


async def login_git_hub_copilot(
    interaction: ProviderAuthInteraction, _options: LoginOptions | None = None
) -> CopilotCredential:
    input = await interaction.prompt(
        {
            "type": "text",
            "message": "GitHub Enterprise URL/domain (blank for github.com)",
            "placeholder": "company.ghe.com",
        }
    )
    if interaction.signal.aborted:
        raise RuntimeError("Login cancelled")

    trimmed = input.strip()
    enterprise_domain = normalize_domain(input)
    if trimmed and not enterprise_domain:
        raise RuntimeError("Invalid GitHub Enterprise URL/domain")
    domain = enterprise_domain or "github.com"

    device = await start_device_flow(domain, interaction.signal)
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

    github_access_token = await poll_for_git_hub_access_token(
        domain, device, interaction.signal
    )
    credentials = await refresh_git_hub_copilot_access_token(
        github_access_token, enterprise_domain, interaction.signal
    )
    models = await fetch_git_hub_copilot_models(
        credentials["access"],
        enterprise_domain,
        interaction.signal,
        RetryPolicy(max_retries=2, max_elapsed_ms=5000),
    )
    enabled_model_ids: list[str] = []
    if models["policyModelIds"]:
        interaction.notify({"type": "progress", "message": "Enabling models..."})
        enabled_model_ids = await enable_git_hub_copilot_models(
            credentials["access"],
            models["policyModelIds"],
            enterprise_domain,
            interaction.signal,
        )
    credentials["availableModelIds"] = list(
        dict.fromkeys([*models["availableModelIds"], *enabled_model_ids])
    )
    return credentials


def copilot_enterprise_domain(credential: OAuthCredential) -> str | None:
    enterprise_url = cast("CopilotCredential", credential).get("enterpriseUrl")
    if not isinstance(enterprise_url, str) or not enterprise_url:
        return None
    return normalize_domain(enterprise_url)


async def _refresh(credential: OAuthCredential, signal: AbortSignal) -> OAuthCredential:
    return await refresh_git_hub_copilot_token(
        credential["refresh"], copilot_enterprise_domain(credential), signal
    )


async def _to_auth(credential: OAuthCredential) -> ModelAuth:
    """Derive the credential-specific proxy endpoint for each request."""
    return {
        "apiKey": credential["access"],
        "baseUrl": get_git_hub_copilot_base_url(
            credential["access"], copilot_enterprise_domain(credential)
        ),
    }


github_copilot_o_auth = OAuthAuth(
    name="GitHub Copilot",
    is_subscription=True,
    login=login_git_hub_copilot,
    refresh=_refresh,
    to_auth=_to_auth,
)


def _parse_http_date_ms(value: str) -> float:
    try:
        return parsedate_to_datetime(value).timestamp() * 1000
    except TypeError, ValueError, IndexError:
        return math.nan


__all__ = [
    "CLIENT_ID",
    "COPILOT_API_VERSION",
    "COPILOT_HEADERS",
    "CopilotCredential",
    "DeviceCodeResponse",
    "ModelCatalogResult",
    "RetryPolicy",
    "as_record",
    "copilot_enterprise_domain",
    "enable_git_hub_copilot_model",
    "enable_git_hub_copilot_models",
    "fetch_git_hub_copilot_models",
    "fetch_json",
    "fetch_with_rate_limit_retry",
    "get_base_url_from_token",
    "get_git_hub_copilot_base_url",
    "get_urls",
    "github_copilot_o_auth",
    "login_git_hub_copilot",
    "normalize_domain",
    "parse_git_hub_copilot_model_catalog",
    "poll_for_git_hub_access_token",
    "refresh_git_hub_copilot_access_token",
    "refresh_git_hub_copilot_token",
    "start_device_flow",
]
