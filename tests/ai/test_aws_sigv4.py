"""Checks for the AWS SigV4 signer and credentials resolution."""

import asyncio
import json
import zlib
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from ai.utils import aws_credentials, aws_eventstream
from ai.utils.aws_sigv4 import sign_aws_request

DOCS_CREDENTIALS: Any = {
    "accessKeyId": "AKIDEXAMPLE",
    "secretAccessKey": "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY",
}


def test_sigv4_matches_the_aws_documented_vector() -> None:
    signed = sign_aws_request(
        method="GET",
        url="https://iam.amazonaws.com/?Action=ListUsers&Version=2010-05-08",
        headers={"content-type": "application/x-www-form-urlencoded; charset=utf-8"},
        payload=b"",
        region="us-east-1",
        service="iam",
        credentials=DOCS_CREDENTIALS,
        now=datetime(2015, 8, 30, 12, 36, 0, tzinfo=UTC),
    )

    assert signed["x-amz-date"] == "20150830T123600Z"
    assert signed["authorization"].endswith(
        "SignedHeaders=content-type;host;x-amz-date, "
        "Signature=5d672d79c15b13162d9279b0855cfba6789a8edb4c82c400e06b5924a6f2b5d7"
    )


def test_sigv4_signs_the_session_token_and_payload() -> None:
    signed = sign_aws_request(
        method="POST",
        url="https://bedrock-runtime.us-east-1.amazonaws.com/model/m/converse-stream",
        headers={"content-type": "application/json"},
        payload=b'{"x":1}',
        region="us-east-1",
        service="bedrock",
        credentials={**DOCS_CREDENTIALS, "sessionToken": "session-token"},
        now=datetime(2024, 1, 1, tzinfo=UTC),
    )

    assert signed["x-amz-security-token"] == "session-token"
    assert "x-amz-security-token" in signed["authorization"]
    assert "/20240101/us-east-1/bedrock/aws4_request" in signed["authorization"]


def test_env_credentials_are_read_from_the_provider_env() -> None:
    credentials = aws_credentials.resolve_env_credentials(
        {
            "AWS_ACCESS_KEY_ID": "AKIA",
            "AWS_SECRET_ACCESS_KEY": "secret",
            "AWS_SESSION_TOKEN": "token",
        }
    )
    assert credentials == {
        "accessKeyId": "AKIA",
        "secretAccessKey": "secret",
        "sessionToken": "token",
    }
    assert (
        aws_credentials.resolve_env_credentials({"AWS_ACCESS_KEY_ID": "AKIA"}) is None
    )


def test_profile_credentials_come_from_shared_files(tmp_path: Any) -> None:
    credentialsFile = tmp_path / "credentials"
    credentialsFile.write_text(
        "[work]\naws_access_key_id = PROFILEKEY\n"
        "aws_secret_access_key = profilesecret\naws_session_token = profiletoken\n",
        encoding="utf-8",
    )
    configFile = tmp_path / "config"
    configFile.write_text("[profile other]\nregion = eu-west-1\n", encoding="utf-8")
    env = {
        "AWS_SHARED_CREDENTIALS_FILE": str(credentialsFile),
        "AWS_CONFIG_FILE": str(configFile),
    }

    assert aws_credentials.resolve_profile_credentials("work", env) == {
        "accessKeyId": "PROFILEKEY",
        "secretAccessKey": "profilesecret",
        "sessionToken": "profiletoken",
    }
    assert aws_credentials.resolve_profile_region("other", env) == "eu-west-1"
    with pytest.raises(RuntimeError, match="Unable to load AWS credentials"):
        aws_credentials.resolve_profile_credentials("missing", env)


def test_profile_wins_over_env_keys(tmp_path: Any) -> None:
    credentialsFile = tmp_path / "credentials"
    credentialsFile.write_text(
        "[work]\naws_access_key_id = PROFILEKEY\naws_secret_access_key = profilesecret\n",
        encoding="utf-8",
    )
    env = {
        "AWS_SHARED_CREDENTIALS_FILE": str(credentialsFile),
        "AWS_CONFIG_FILE": str(tmp_path / "missing-config"),
        "AWS_ACCESS_KEY_ID": "ENVKEY",
        "AWS_SECRET_ACCESS_KEY": "envsecret",
    }

    credentials = asyncio.run(aws_credentials.resolve_aws_credentials("work", env))
    assert credentials["accessKeyId"] == "PROFILEKEY"

    async def withoutProfile() -> Any:
        return await aws_credentials.resolve_aws_credentials(None, env)

    assert asyncio.run(withoutProfile())["accessKeyId"] == "ENVKEY"


def test_container_credentials_are_fetched_and_cached(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            200,
            json={
                "AccessKeyId": "ECSKEY",
                "SecretAccessKey": "ecssecret",
                "Token": "ecstoken",
                "Expiration": "2099-01-01T00:00:00Z",
            },
        )

    originalClient = httpx.AsyncClient

    def factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = httpx.MockTransport(handler)
        return originalClient(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)
    monkeypatch.setattr(aws_credentials, "_cache", {})
    env = {
        "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI": "/v2/credentials/abc",
        "AWS_CONTAINER_AUTHORIZATION_TOKEN": "authorization-token",
    }

    async def run() -> Any:
        first = await aws_credentials.resolve_aws_credentials(None, env)
        second = await aws_credentials.resolve_aws_credentials(None, env)
        return first, second

    first, second = asyncio.run(run())

    assert first == {
        "accessKeyId": "ECSKEY",
        "secretAccessKey": "ecssecret",
        "sessionToken": "ecstoken",
        "expiration": first["expiration"],
    }
    assert first is second
    assert len(calls) == 1
    assert str(calls[0].url) == "http://169.254.170.2/v2/credentials/abc"
    assert calls[0].headers["authorization"] == "authorization-token"


def _frame(payload: dict[str, Any]) -> bytes:
    payload_bytes = json.dumps(payload).encode()
    headers_length = 0
    total_length = 12 + headers_length + len(payload_bytes) + 4
    prelude = total_length.to_bytes(4, "big") + headers_length.to_bytes(4, "big")
    prelude += zlib.crc32(prelude).to_bytes(4, "big")
    message = prelude + payload_bytes
    return message + zlib.crc32(message).to_bytes(4, "big")


def test_event_stream_decoder_handles_split_chunks() -> None:
    first = _frame({"messageStart": {"role": "assistant"}})
    second = _frame({"messageStop": {"stopReason": "end_turn"}})
    stream = first + second

    async def chunks() -> Any:
        # Split mid-prelude and mid-payload to exercise incremental buffering.
        yield stream[:3]
        yield stream[3:20]
        yield stream[20:]

    async def collect() -> list[dict[str, Any]]:
        return [
            payload async for payload in aws_eventstream.decode_event_stream(chunks())
        ]

    assert asyncio.run(collect()) == [
        {"messageStart": {"role": "assistant"}},
        {"messageStop": {"stopReason": "end_turn"}},
    ]


def test_event_stream_decoder_rejects_bad_checksum() -> None:
    message = bytearray(_frame({"messageStart": {"role": "assistant"}}))
    message[5] ^= 0xFF
    decoder = aws_eventstream.EventStreamDecoder()
    with pytest.raises(ValueError, match="Invalid event stream"):
        decoder.feed(bytes(message))


def test_web_identity_credentials_are_parsed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    token_file = tmp_path / "token"
    token_file.write_text("web-token", encoding="utf-8")
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(aws_credentials, "_cache", {})

    forms: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        forms.append(dict(httpx.QueryParams(request.content.decode())))
        return httpx.Response(
            200,
            text=(
                "<AssumeRoleWithWebIdentityResponse><Credentials>"
                "<AccessKeyId>WEBKEY</AccessKeyId>"
                "<SecretAccessKey>websecret</SecretAccessKey>"
                "<SessionToken>webtoken</SessionToken>"
                "<Expiration>2099-01-01T00:00:00Z</Expiration>"
                "</Credentials></AssumeRoleWithWebIdentityResponse>"
            ),
        )

    originalClient = httpx.AsyncClient

    def factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = httpx.MockTransport(handler)
        return originalClient(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)
    env = {
        "AWS_WEB_IDENTITY_TOKEN_FILE": str(token_file),
        "AWS_ROLE_ARN": "arn:aws:iam::123:role/seed",
        "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI": "",
    }

    credentials = asyncio.run(
        aws_credentials.resolve_aws_credentials(None, env, "eu-west-1")
    )

    assert credentials == {
        "accessKeyId": "WEBKEY",
        "secretAccessKey": "websecret",
        "sessionToken": "webtoken",
        "expiration": credentials["expiration"],
    }
    assert forms[0]["Action"] == "AssumeRoleWithWebIdentity"
    assert forms[0]["RoleArn"] == "arn:aws:iam::123:role/seed"
    assert forms[0]["WebIdentityToken"] == "web-token"


def test_instance_metadata_credentials_use_imdsv2(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in (
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_PROFILE",
        "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI",
        "AWS_CONTAINER_CREDENTIALS_FULL_URI",
        "AWS_WEB_IDENTITY_TOKEN_FILE",
        "AWS_ROLE_ARN",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(aws_credentials, "_cache", {})

    seen: list[tuple[str, str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(
            (
                request.method,
                request.url.path,
                request.headers.get("x-aws-ec2-metadata-token", ""),
            )
        )
        if request.url.path == "/latest/api/token":
            return httpx.Response(200, text="imds-token")
        if request.url.path.endswith("/security-credentials/"):
            return httpx.Response(200, text="role-name\n")
        return httpx.Response(
            200,
            json={
                "AccessKeyId": "IMDSKEY",
                "SecretAccessKey": "imdssecret",
                "Token": "imdstoken",
            },
        )

    originalClient = httpx.AsyncClient

    def factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = httpx.MockTransport(handler)
        return originalClient(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)

    credentials = asyncio.run(aws_credentials.resolve_aws_credentials(None, {}))

    assert credentials == {
        "accessKeyId": "IMDSKEY",
        "secretAccessKey": "imdssecret",
        "sessionToken": "imdstoken",
    }
    assert seen[0][:2] == ("PUT", "/latest/api/token")
    assert seen[1][2] == "imds-token"
    assert seen[2][1].endswith("/role-name")
