"""AWS 凭据、SigV4 签名与 eventstream 解码."""

import configparser
import hashlib
import hmac
import json
import re
import time
import zlib
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NotRequired, Required, TypedDict
from urllib.parse import parse_qsl, quote, urlsplit
from xml.etree import ElementTree

from ..types import ProviderEnv
from .abort import AbortSignal
from .http import request as http_request
from .model_support import get_provider_env_value

ECS_RELATIVE_URI_ENV = "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI"
ECS_FULL_URI_ENV = "AWS_CONTAINER_CREDENTIALS_FULL_URI"
IMDS_ENDPOINT = "http://169.254.169.254"
IMDS_TOKEN_TTL_SECONDS = "21600"
WEB_IDENTITY_ROLE_SESSION_NAME = "seed-bedrock"

ECS_REQUEST_TIMEOUT_MS = 5_000
STS_REQUEST_TIMEOUT_MS = 10_000
IMDS_REQUEST_TIMEOUT_MS = 2_000
# 在 provider 过期前提前这么久刷新。
EXPIRY_MARGIN_MS = 60_000
# 对不报告过期时间的凭据来源假定的生命周期。
ASSUMED_LIFETIME_MS = 300_000


class AwsCredentials(TypedDict, total=False):  # noqa: D101 - TypedDict 及子类，字段名即文档
    accessKeyId: Required[str]
    secretAccessKey: Required[str]
    sessionToken: str
    # 自 epoch 起的毫秒数；来源不报告时缺失。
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
    """读取共享凭据/配置文件；缺失或格式错误时返回空映射."""
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    # 保留键的原始大小写，与读取行为一致。
    parser.optionxform = lambda optionstr: optionstr
    try:
        parser.read(path, encoding="utf-8")
    except configparser.Error, OSError:
        return {}
    return {section: dict(parser[section]) for section in parser.sections()}


def _profile_section(
    profile: str, env: ProviderEnv | None = None
) -> dict[str, str] | None:
    """从凭据文件读取 profile 设置，然后从配置文件读取."""
    credentials_sections = _read_ini_sections(_credentials_file_path(env))
    if profile in credentials_sections:
        return credentials_sections[profile]
    config_section = "default" if profile == "default" else f"profile {profile}"
    return _read_ini_sections(_config_file_path(env)).get(config_section)


def resolve_profile_credentials(
    profile: str, env: ProviderEnv | None = None
) -> AwsCredentials | None:
    """从共享 profile 读取凭据；profile 没有 key 时返回 None."""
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
    """AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY 对，当两者都设置时."""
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
    """像 SDK 凭据链一样解析凭据，但不依赖 SDK."""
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


_PRELUDE_LENGTH = 12
_TRAILER_LENGTH = 4
_MIN_MESSAGE_LENGTH = _PRELUDE_LENGTH + _TRAILER_LENGTH

_HEADER_TYPE_BOOL_TRUE = 0
_HEADER_TYPE_BOOL_FALSE = 1
_HEADER_TYPE_BYTE = 2
_HEADER_TYPE_SHORT = 3
_HEADER_TYPE_INTEGER = 4
_HEADER_TYPE_LONG = 5
_HEADER_TYPE_BYTE_ARRAY = 6
_HEADER_TYPE_STRING = 7
_HEADER_TYPE_TIMESTAMP = 8
_HEADER_TYPE_UUID = 9


class EventStreamMessage(TypedDict):  # noqa: D101 - TypedDict 及子类，字段名即文档
    headers: dict[str, Any]
    payload: dict[str, Any]


def _read_headers(data: bytes) -> dict[str, Any]:
    headers: dict[str, Any] = {}
    offset = 0
    while offset < len(data):
        name_length = data[offset]
        offset += 1
        name = data[offset : offset + name_length].decode("utf-8")
        offset += name_length
        value_type = data[offset]
        offset += 1
        if value_type == _HEADER_TYPE_BOOL_TRUE:
            headers[name] = True
        elif value_type == _HEADER_TYPE_BOOL_FALSE:
            headers[name] = False
        elif value_type == _HEADER_TYPE_BYTE:
            headers[name] = int.from_bytes(
                data[offset : offset + 1], "big", signed=True
            )
            offset += 1
        elif value_type == _HEADER_TYPE_SHORT:
            headers[name] = int.from_bytes(
                data[offset : offset + 2], "big", signed=True
            )
            offset += 2
        elif value_type == _HEADER_TYPE_INTEGER:
            headers[name] = int.from_bytes(
                data[offset : offset + 4], "big", signed=True
            )
            offset += 4
        elif value_type == _HEADER_TYPE_LONG:
            headers[name] = int.from_bytes(
                data[offset : offset + 8], "big", signed=True
            )
            offset += 8
        elif value_type == _HEADER_TYPE_BYTE_ARRAY:
            length = int.from_bytes(data[offset : offset + 2], "big")
            offset += 2
            headers[name] = data[offset : offset + length]
            offset += length
        elif value_type == _HEADER_TYPE_STRING:
            length = int.from_bytes(data[offset : offset + 2], "big")
            offset += 2
            headers[name] = data[offset : offset + length].decode("utf-8")
            offset += length
        elif value_type == _HEADER_TYPE_TIMESTAMP:
            headers[name] = int.from_bytes(
                data[offset : offset + 8], "big", signed=True
            )
            offset += 8
        elif value_type == _HEADER_TYPE_UUID:
            headers[name] = data[offset : offset + 16].hex()
            offset += 16
        else:
            raise ValueError(f"Unsupported event stream header type: {value_type}")
    return headers


class EventStreamDecoder:
    """从任意字节块增量解码 event-stream 帧."""

    def __init__(self) -> None:
        self._buffer = bytearray()

    def feed(self, data: bytes) -> list[EventStreamMessage]:
        self._buffer.extend(data)
        messages: list[EventStreamMessage] = []
        while (message := self._next_message()) is not None:
            messages.append(message)
        return messages

    def _next_message(self) -> EventStreamMessage | None:
        if len(self._buffer) < 4:
            return None
        total_length = int.from_bytes(self._buffer[0:4], "big")
        if total_length < _MIN_MESSAGE_LENGTH:
            raise ValueError(f"Invalid event stream message length: {total_length}")
        if len(self._buffer) < total_length:
            return None

        message = bytes(self._buffer[:total_length])
        del self._buffer[:total_length]

        headers_length = int.from_bytes(message[4:8], "big")
        prelude_crc = int.from_bytes(message[8:_PRELUDE_LENGTH], "big")
        if zlib.crc32(message[0:8]) != prelude_crc:
            raise ValueError("Invalid event stream prelude checksum")
        message_crc = int.from_bytes(message[-_TRAILER_LENGTH:], "big")
        if zlib.crc32(message[:-_TRAILER_LENGTH]) != message_crc:
            raise ValueError("Invalid event stream message checksum")

        headers_start = _PRELUDE_LENGTH
        headers_end = headers_start + headers_length
        if headers_end > len(message) - _TRAILER_LENGTH:
            raise ValueError("Invalid event stream headers length")
        headers = _read_headers(message[headers_start:headers_end])
        payload_bytes = message[headers_end:-_TRAILER_LENGTH]
        payload = json.loads(payload_bytes) if payload_bytes else {}
        if not isinstance(payload, dict):
            raise TypeError("Invalid event stream payload")
        return EventStreamMessage(headers=headers, payload=payload)


async def decode_event_stream(
    chunks: AsyncIterator[bytes],
) -> AsyncIterator[dict[str, Any]]:
    """产出 ``chunks`` 中每一条 event-stream 消息的 JSON 载荷."""
    decoder = EventStreamDecoder()
    async for chunk in chunks:
        for message in decoder.feed(chunk):
            yield message["payload"]


_ALGORITHM = "AWS4-HMAC-SHA256"
_UNRESERVED_EXTRA = "-_.~"
_SEQUENTIAL_WHITESPACE = re.compile(r"\s+")


class AwsSigningCredentials(TypedDict):
    """SigV4 需要的凭据字段."""

    accessKeyId: str
    secretAccessKey: str
    sessionToken: NotRequired[str]


def _uri_encode(value: str, *, encode_slash: bool = True) -> str:
    safe = "" if encode_slash else "/"
    return quote(value, safe=_UNRESERVED_EXTRA + safe)


def _canonical_query_string(query: str) -> str:
    pairs = parse_qsl(query, keep_blank_values=True)
    encoded = sorted((_uri_encode(key), _uri_encode(value)) for key, value in pairs)
    return "&".join(f"{key}={value}" for key, value in encoded)


def _canonical_headers(headers: dict[str, str]) -> tuple[str, str]:
    normalized: dict[str, str] = {}
    for name, value in headers.items():
        lowered = name.lower()
        normalized[lowered] = _SEQUENTIAL_WHITESPACE.sub(" ", value.strip())
    names = sorted(normalized)
    canonical = "".join(f"{name}:{normalized[name]}\n" for name in names)
    return canonical, ";".join(names)


def _host_header(url: str) -> str:
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.port is not None and parts.port not in (80, 443):
        return f"{host}:{parts.port}"
    return host


def _signing_key(
    secret_access_key: str, date_stamp: str, region: str, service: str
) -> bytes:
    key = f"AWS4{secret_access_key}".encode()
    for part in (date_stamp, region, service, "aws4_request"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    return key


def sign_aws_request(
    *,
    method: str,
    url: str,
    headers: dict[str, str],
    payload: bytes,
    region: str,
    service: str,
    credentials: AwsSigningCredentials,
    now: datetime | None = None,
) -> dict[str, str]:
    """返回 ``headers`` 加上 ``x-amz-date``、session token 和 ``authorization``.

    ``headers`` 必须是实际将要发送的请求头：除 ``user-agent`` 风格的客户端请求头外，每个条目都会被签名。
    """
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    amz_date = moment.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = moment.strftime("%Y%m%d")

    signed: dict[str, str] = {"host": _host_header(url), **headers}
    signed["x-amz-date"] = amz_date
    if session_token_value := credentials.get("sessionToken"):
        signed["x-amz-security-token"] = session_token_value

    parts = urlsplit(url)
    canonical_request = "\n".join(
        [
            method.upper(),
            parts.path or "/",
            _canonical_query_string(parts.query),
            *(_canonical_headers(signed)),
            hashlib.sha256(payload).hexdigest(),
        ]
    )

    credential_scope = f"{date_stamp}/{region}/{service}/aws4_request"
    string_to_sign = "\n".join(
        [
            _ALGORITHM,
            amz_date,
            credential_scope,
            hashlib.sha256(canonical_request.encode()).hexdigest(),
        ]
    )
    signature = hmac.new(
        _signing_key(credentials["secretAccessKey"], date_stamp, region, service),
        string_to_sign.encode(),
        hashlib.sha256,
    ).hexdigest()

    _canonical, signed_headers = _canonical_headers(signed)
    signed["authorization"] = (
        f"{_ALGORITHM} Credential={credentials['accessKeyId']}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    return signed
