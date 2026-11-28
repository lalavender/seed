"""AWS 凭据解析。"""

import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NotRequired, Required, TypedDict
from xml.etree import ElementTree

from ..types import ProviderEnv
from .abort_signal import AbortSignal
from .http import request as http_request
from .provider_env import get_provider_env_value

ECS_RELATIVE_URI_ENV = "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI"
ECS_FULL_URI_ENV = "AWS_CONTAINER_CREDENTIALS_FULL_URI"
IMDS_ENDPOINT = "http://169.254.169.254"
IMDS_TOKEN_TTL_SECONDS = "21600"
WEB_IDENTITY_ROLE_SESSION_NAME = "seed-bedrock"

ECS_REQUEST_TIMEOUT_MS = 5_000
STS_REQUEST_TIMEOUT_MS = 10_000
IMDS_REQUEST_TIMEOUT_MS = 2_000
# Refresh this long before the provider expiry.
EXPIRY_MARGIN_MS = 60_000
# Lifetime assumed for a credential source that does not report an expiry.
ASSUMED_LIFETIME_MS = 300_000


class AwsCredentials(TypedDict, total=False):
    accessKeyId: Required[str]
    secretAccessKey: Required[str]
    sessionToken: str
    # ms since epoch; absent when the source does not report one.
    expiration: NotRequired[float]


_cache: dict[str, tuple[AwsCredentials, float]] = {}


def _credentials_file_path(env: ProviderEnv | None = None) -> Path:
    override = get_provider_env_value("AWS_SHARED_CREDENTIALS_FILE", env)
    return (
        Path(override).expanduser()
        if override
        else Path.home() / ".aws" / "credentials"
    )


def _config_file_path(env: ProviderEnv | None = None) -> Path:
    override = get_provider_env_value("AWS_CONFIG_FILE", env)
    return Path(override).expanduser() if override else Path.home() / ".aws" / "config"


def _read_ini_sections(path: Path) -> dict[str, dict[str, str]]:
    sections: dict[str, dict[str, str]] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return sections
    current: dict[str, str] | None = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line[0] in "#;":
            continue
        if line.startswith("[") and line.endswith("]"):
            current = sections.setdefault(line[1:-1].strip(), {})
            continue
        if current is None or "=" not in line:
            continue
        key, _, value = line.partition("=")
        current[key.strip()] = value.strip()
    return sections


def _profile_section(
    profile: str, env: ProviderEnv | None = None
) -> dict[str, str] | None:
    """The profile's settings from the credentials file, then the config file."""
    credentials_sections = _read_ini_sections(_credentials_file_path(env))
    if profile in credentials_sections:
        return credentials_sections[profile]
    config_section = "default" if profile == "default" else f"profile {profile}"
    return _read_ini_sections(_config_file_path(env)).get(config_section)


def resolve_profile_credentials(
    profile: str, env: ProviderEnv | None = None
) -> AwsCredentials | None:
    """Credentials from a shared profile, or None when the profile has no keys."""
    section = _profile_section(profile, env)
    if section is None:
        raise RuntimeError(f"Unable to load AWS credentials from profile: {profile}")
    access_key_id = section.get("aws_access_key_id")
    secret_access_key = section.get("aws_secret_access_key")
    if not access_key_id or not secret_access_key:
        raise RuntimeError(f"AWS profile {profile!r} does not contain access keys")
    session_token = section.get("aws_session_token")
    credentials = AwsCredentials(
        accessKeyId=access_key_id, secretAccessKey=secret_access_key
    )
    if session_token:
        credentials["sessionToken"] = session_token
    return credentials


def resolve_profile_region(profile: str, env: ProviderEnv | None = None) -> str | None:
    section = _profile_section(profile, env)
    region = section.get("region") if section is not None else None
    return region or None


def resolve_env_credentials(env: ProviderEnv | None = None) -> AwsCredentials | None:
    """The AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY pair, when both are set."""
    access_key_id = get_provider_env_value("AWS_ACCESS_KEY_ID", env)
    secret_access_key = get_provider_env_value("AWS_SECRET_ACCESS_KEY", env)
    if not access_key_id or not secret_access_key:
        return None
    credentials = AwsCredentials(
        accessKeyId=access_key_id, secretAccessKey=secret_access_key
    )
    session_token = get_provider_env_value("AWS_SESSION_TOKEN", env)
    if session_token:
        credentials["sessionToken"] = session_token
    return credentials


async def resolve_aws_credentials(
    profile: str | None = None,
    env: ProviderEnv | None = None,
    region: str | None = None,
    signal: AbortSignal | None = None,
) -> AwsCredentials | None:
    """Resolve credentials the way the SDK chain does, without an SDK."""
    if profile:
        return resolve_profile_credentials(profile, env)

    env_credentials = resolve_env_credentials(env)
    if env_credentials is not None:
        return env_credentials

    ambient_profile = get_provider_env_value("AWS_PROFILE", env)
    if ambient_profile:
        return resolve_profile_credentials(ambient_profile, env)

    return (
        await _cached_credentials(
            "container", lambda: _container_credentials(env, signal)
        )
        or await _cached_credentials(
            "web-identity", lambda: _web_identity_credentials(env, region, signal)
        )
        or await _cached_credentials(
            "imds", lambda: _instance_metadata_credentials(signal)
        )
    )


async def _cached_credentials(
    key: str, load: Callable[[], Awaitable[AwsCredentials | None]]
) -> AwsCredentials | None:
    cached = _cache.get(key)
    now_ms = time.time() * 1000
    if cached is not None and cached[1] > now_ms:
        return cached[0]
    credentials = await load()
    if credentials is not None:
        expiration = credentials.get("expiration")
        expiry = (
            expiration - EXPIRY_MARGIN_MS
            if isinstance(expiration, (int, float)) and expiration
            else now_ms + ASSUMED_LIFETIME_MS
        )
        _cache[key] = (credentials, expiry)
    return credentials


async def _container_credentials(
    env: ProviderEnv | None, signal: AbortSignal | None
) -> AwsCredentials | None:
    relative_uri = get_provider_env_value(ECS_RELATIVE_URI_ENV, env)
    full_uri = get_provider_env_value(ECS_FULL_URI_ENV, env)
    if relative_uri:
        url = f"http://169.254.170.2{relative_uri}"
    elif full_uri:
        url = full_uri
    else:
        return None

    headers: dict[str, str] = {}
    token = get_provider_env_value("AWS_CONTAINER_AUTHORIZATION_TOKEN", env)
    token_file = get_provider_env_value("AWS_CONTAINER_AUTHORIZATION_TOKEN_FILE", env)
    if not token and token_file:
        try:
            token = Path(token_file).expanduser().read_text(encoding="utf-8").strip()
        except OSError:
            token = None
    if token:
        headers["Authorization"] = token

    response = await http_request(
        "GET", url, headers=headers, timeout_ms=ECS_REQUEST_TIMEOUT_MS, signal=signal
    )
    return _credentials_from_json(response.body) if response.ok else None


async def _web_identity_credentials(
    env: ProviderEnv | None, region: str | None, signal: AbortSignal | None
) -> AwsCredentials | None:
    token_file = get_provider_env_value("AWS_WEB_IDENTITY_TOKEN_FILE", env)
    role_arn = get_provider_env_value("AWS_ROLE_ARN", env)
    if not token_file or not role_arn:
        return None
    try:
        token = Path(token_file).expanduser().read_text(encoding="utf-8").strip()
    except OSError:
        return None
    session_name = (
        get_provider_env_value("AWS_ROLE_SESSION_NAME", env)
        or WEB_IDENTITY_ROLE_SESSION_NAME
    )
    response = await http_request(
        "POST",
        f"https://sts.{region or 'us-east-1'}.amazonaws.com/",
        form={
            "Action": "AssumeRoleWithWebIdentity",
            "Version": "2011-06-15",
            "RoleArn": role_arn,
            "RoleSessionName": session_name,
            "WebIdentityToken": token,
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout_ms=STS_REQUEST_TIMEOUT_MS,
        signal=signal,
    )
    return _credentials_from_xml(response.text) if response.ok else None


async def _instance_metadata_credentials(
    signal: AbortSignal | None,
) -> AwsCredentials | None:
    token_response = await http_request(
        "PUT",
        f"{IMDS_ENDPOINT}/latest/api/token",
        headers={"X-aws-ec2-metadata-token-ttl-seconds": IMDS_TOKEN_TTL_SECONDS},
        timeout_ms=IMDS_REQUEST_TIMEOUT_MS,
        signal=signal,
    )
    token = token_response.text.strip() if token_response.ok else ""
    headers = {"X-aws-ec2-metadata-token": token} if token else {}

    roles_response = await http_request(
        "GET",
        f"{IMDS_ENDPOINT}/latest/meta-data/iam/security-credentials/",
        headers=headers,
        timeout_ms=IMDS_REQUEST_TIMEOUT_MS,
        signal=signal,
    )
    if not roles_response.ok:
        return None
    role = (
        roles_response.text.strip().splitlines()[0]
        if roles_response.text.strip()
        else ""
    )
    if not role:
        return None

    response = await http_request(
        "GET",
        f"{IMDS_ENDPOINT}/latest/meta-data/iam/security-credentials/{role}",
        headers=headers,
        timeout_ms=IMDS_REQUEST_TIMEOUT_MS,
        signal=signal,
    )
    return _credentials_from_json(response.body) if response.ok else None


def _credentials_from_json(body: Any) -> AwsCredentials | None:
    if not isinstance(body, dict):
        return None
    access_key_id = body.get("AccessKeyId")
    secret_access_key = body.get("SecretAccessKey")
    if not isinstance(access_key_id, str) or not isinstance(secret_access_key, str):
        return None
    if not access_key_id or not secret_access_key:
        return None
    credentials = AwsCredentials(
        accessKeyId=access_key_id, secretAccessKey=secret_access_key
    )
    session_token = body.get("Token") or body.get("SessionToken")
    if isinstance(session_token, str) and session_token:
        credentials["sessionToken"] = session_token
    expiration = _parse_expiration(body.get("Expiration"))
    if expiration is not None:
        credentials["expiration"] = expiration
    return credentials


def _credentials_from_xml(xml_text: str) -> AwsCredentials | None:
    try:
        root = ElementTree.fromstring(xml_text)
    except ElementTree.ParseError:
        return None
    for element in root.iter():
        if not element.tag.endswith("Credentials"):
            continue
        values = {
            child.tag.rsplit("}", 1)[-1]: (child.text or "").strip()
            for child in element
        }
        access_key_id = values.get("AccessKeyId")
        secret_access_key = values.get("SecretAccessKey")
        if not access_key_id or not secret_access_key:
            return None
        credentials = AwsCredentials(
            accessKeyId=access_key_id, secretAccessKey=secret_access_key
        )
        if session_token_value := values.get("SessionToken"):
            credentials["sessionToken"] = session_token_value
        expiration = _parse_expiration(values.get("Expiration"))
        if expiration is not None:
            credentials["expiration"] = expiration
        return credentials
    return None


def _parse_expiration(value: Any) -> float | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.timestamp() * 1000
