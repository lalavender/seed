"""PKCE 生成辅助函数."""

import base64
import hashlib
import secrets
from typing import TypedDict


def base64url_encode(data: bytes) -> str:
    """把字节编码为无填充的 base64url 字符串."""
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


class PKCE(TypedDict):  # noqa: D101 - TypedDict 及子类，字段名即文档
    verifier: str
    challenge: str


def generate_pkce() -> PKCE:
    """生成 PKCE code verifier 及其 S256 challenge."""
    verifier = base64url_encode(secrets.token_bytes(32))
    challenge = base64url_encode(hashlib.sha256(verifier.encode("utf-8")).digest())
    return {"verifier": verifier, "challenge": challenge}
