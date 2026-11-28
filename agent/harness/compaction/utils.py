"""压缩摘要共用的文件操作与对话序列化工具。"""

from typing import Any, TypedDict

from ...utils import safe_json_stringify

TOOL_RESULT_MAX_CHARS = 2000


class FileOperations(TypedDict):
    """会话分支或压缩区间所触及的文件路径。"""

    read: set[str]
    written: set[str]
    edited: set[str]


def create_file_ops() -> FileOperations:
    """创建一个空的文件操作累加器。"""
    return {"read": set(), "written": set(), "edited": set()}


def extract_file_ops_from_message(message: Any, file_ops: FileOperations) -> None:
    """把 assistant 的工具调用中的文件操作加入累加器。"""
    if message.get("role") != "assistant":
        return
    if not isinstance(message.get("content"), list):
        return

    for block in message["content"]:
        if not isinstance(block, dict):
            continue
        if block.get("type") != "toolCall":
            continue
        if "arguments" not in block or "name" not in block:
            continue

        args = block["arguments"]
        if not isinstance(args, dict):
            continue

        path = args["path"] if isinstance(args.get("path"), str) else None
        if not path:
            continue

        name = block["name"]
        if name == "read":
            file_ops["read"].add(path)
        elif name == "write":
            file_ops["written"].add(path)
        elif name == "edit":
            file_ops["edited"].add(path)


def compute_file_lists(file_ops: FileOperations) -> dict[str, list[str]]:
    """根据文件操作计算排序后的只读文件列表与修改文件列表。"""
    modified = {*file_ops["edited"], *file_ops["written"]}
    read_only = sorted(path for path in file_ops["read"] if path not in modified)
    modified_files = sorted(modified)
    return {"readFiles": read_only, "modifiedFiles": modified_files}


def format_file_operations(read_files: list[str], modified_files: list[str]) -> str:
    """把文件列表格式化为摘要用的元数据标签。"""
    sections: list[str] = []
    if read_files:
        sections.append("<read-files>\n" + "\n".join(read_files) + "\n</read-files>")
    if modified_files:
        sections.append(
            "<modified-files>\n" + "\n".join(modified_files) + "\n</modified-files>"
        )
    if not sections:
        return ""
    return "\n\n" + "\n\n".join(sections)


def truncate_for_summary(text: str, max_chars: int) -> str:
    """截断过长文本并标注省略的字符数。"""
    if len(text) <= max_chars:
        return text
    truncated_chars = len(text) - max_chars
    return f"{text[:max_chars]}\n\n[... {truncated_chars} more characters truncated]"


def serialize_conversation(messages: list[Any]) -> str:
    """把 LLM 消息序列化为纯文本，供摘要 prompt 使用。"""
    parts: list[str] = []

    for msg in messages:
        role = msg.get("role")

        if role == "user":
            content = msg.get("content")
            if isinstance(content, str):
                text = content
            else:
                text = "".join(
                    block["text"]
                    for block in content or []
                    if block.get("type") == "text"
                )
            if text:
                parts.append(f"[User]: {text}")

        elif role == "assistant":
            text_parts: list[str] = []
            thinking_parts: list[str] = []
            tool_calls: list[str] = []

            for block in msg.get("content") or []:
                block_type = block.get("type")
                if block_type == "text":
                    text_parts.append(block["text"])
                elif block_type == "thinking":
                    thinking_parts.append(block["thinking"])
                elif block_type == "toolCall":
                    args = block.get("arguments") or {}
                    args_str = ", ".join(
                        f"{key}={safe_json_stringify(value)}"
                        for key, value in args.items()
                    )
                    tool_calls.append(f"{block['name']}({args_str})")

            if thinking_parts:
                parts.append("[Assistant thinking]: " + "\n".join(thinking_parts))
            if text_parts:
                parts.append("[Assistant]: " + "\n".join(text_parts))
            if tool_calls:
                parts.append("[Assistant tool calls]: " + "; ".join(tool_calls))

        elif role == "toolResult":
            content = "".join(
                block["text"]
                for block in msg.get("content") or []
                if block.get("type") == "text"
            )
            if content:
                parts.append(
                    f"[Tool result]: {truncate_for_summary(content, TOOL_RESULT_MAX_CHARS)}"
                )

    return "\n\n".join(parts)
