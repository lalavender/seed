"""GitHub Copilot 请求头辅助函数。"""

from collections.abc import Sequence
from typing import Any, Literal


def infer_copilot_initiator(messages: Sequence[Any]) -> Literal["user", "agent"]:
    """Copilot's ``X-Initiator``: user-initiated, or agent-initiated after assistant/tool turns."""
    last = messages[-1] if messages else None
    return "agent" if last is not None and last["role"] != "user" else "user"


def has_copilot_vision_input(messages: Sequence[Any]) -> bool:
    """Copilot requires the ``Copilot-Vision-Request`` header when sending images."""
    for msg in messages:
        if msg["role"] not in ("user", "toolResult") or not isinstance(
            msg.get("content"), list
        ):
            continue
        if any(block["type"] == "image" for block in msg["content"]):
            return True
    return False


def build_copilot_dynamic_headers(params: dict[str, Any]) -> dict[str, str]:
    headers: dict[str, str] = {
        "X-Initiator": infer_copilot_initiator(params["messages"]),
        "Openai-Intent": "conversation-edits",
    }
    if params["hasImages"]:
        headers["Copilot-Vision-Request"] = "true"
    return headers
