"""多个 OAuth 流程共用的输入解析与环境读取."""

from urllib.parse import parse_qs, urlsplit

from ...utils.model_support import get_provider_env_value


def get_callback_host() -> str:
    """OAuth 回调服务器绑定地址."""
    return get_provider_env_value("SEED_OAUTH_CALLBACK_HOST") or "127.0.0.1"


def parse_authorization_input(input: str) -> dict[str, str]:
    """解析粘贴的重定向 URL、``code#state`` 对、查询字符串或裸 code."""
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
