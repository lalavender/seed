"""PKCE 生成辅助函数。"""

import base64
import hashlib
import secrets
from typing import TypedDict


def base64url_encode(data: bytes) -> str:
    """Encode bytes as an unpadded base64url string."""
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


class PKCE(TypedDict):
    verifier: str
    challenge: str


def generate_pkce() -> PKCE:
    """Generate a PKCE code verifier and its S256 challenge."""
    verifier = base64url_encode(secrets.token_bytes(32))
    challenge = base64url_encode(hashlib.sha256(verifier.encode("utf-8")).digest())
    return {"verifier": verifier, "challenge": challenge}
