"""合并 stdin、``@file`` 与首条消息输入。

- 参数对象的键名保持上游契约（``parsed``、``fileText``、``fileImages``、
  ``stdinContent``）；首条 CLI 消息会像上游一样从 ``parsed["messages"]``
  原地移出。
"""

from typing import NotRequired, TypedDict

from ai import ImageContent

from .args import Args


class InitialMessageInput(TypedDict):
    """``build_initial_message`` 的输入。"""

    parsed: Args
    fileText: NotRequired[str]
    fileImages: NotRequired[list[ImageContent]]
    stdinContent: NotRequired[str | None]


class InitialMessageResult(TypedDict, total=False):
    """``build_initial_message`` 的结果。"""

    initialMessage: str | None
    initialImages: list[ImageContent] | None


def build_initial_message(options: InitialMessageInput) -> InitialMessageResult:
    """把 stdin、``@file`` 文本与首条 CLI 消息合并为初始提示词。"""
    parsed = options["parsed"]
    file_text = options.get("fileText")
    file_images = options.get("fileImages")
    stdin_content = options.get("stdinContent")

    parts: list[str] = []
    if stdin_content is not None:
        parts.append(stdin_content)
    if file_text:
        parts.append(file_text)

    if len(parsed["messages"]) > 0:
        parts.append(parsed["messages"][0])
        parsed["messages"].pop(0)

    return {
        "initialMessage": "".join(parts) if len(parts) > 0 else None,
        "initialImages": file_images if file_images and len(file_images) > 0 else None,
    }
