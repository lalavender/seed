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
    if not isinstance(message, dict) or message.get("role") != "assistant":
        return
    if not isinstance(message.get("content"), list):
        return

    for block in message["content"]:
        if not isinstance(block, dict):
            continue
        if block.get("type") != "toolCall":
            continue
        name = block.get("name")
        if not isinstance(name, str):
            continue

        args = block.get("arguments")
        if not isinstance(args, dict):
            continue

        path = args.get("path")
        if not isinstance(path, str) or not path:
            continue

        if name == "read":
            file_ops["read"].add(path)
        elif name == "write":
            file_ops["written"].add(path)
        elif name == "edit":
            file_ops["edited"].add(path)


def extract_file_ops_from_details(details: object, file_ops: FileOperations) -> None:
    """把摘要条目 details 中记录的读写文件加入累加器。"""
    if not isinstance(details, dict):
        return
    if isinstance(details.get("readFiles"), list):
        for path in details["readFiles"]:
            if isinstance(path, str):
                file_ops["read"].add(path)
    if isinstance(details.get("modifiedFiles"), list):
        for path in details["modifiedFiles"]:
            if isinstance(path, str):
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


def text_from_content(content: object) -> str:
    """从消息 content（字符串或 block 列表）提取纯文本。"""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "".join(
        block.get("text")
        for block in content
        if isinstance(block, dict)
        and block.get("type") == "text"
        and isinstance(block.get("text"), str)
    )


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
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")

        if role == "user":
            text = text_from_content(msg.get("content"))
            if text:
                parts.append(f"[User]: {text}")

        elif role == "assistant":
            text_parts: list[str] = []
            thinking_parts: list[str] = []
            tool_calls: list[str] = []

            content = msg.get("content")
            for block in content if isinstance(content, list) else []:
                if not isinstance(block, dict):
                    continue
                block_type = block.get("type")
                if block_type == "text":
                    text = block.get("text")
                    if isinstance(text, str):
                        text_parts.append(text)
                elif block_type == "thinking":
                    thinking = block.get("thinking")
                    if isinstance(thinking, str):
                        thinking_parts.append(thinking)
                elif block_type == "toolCall":
                    name = block.get("name")
                    if not isinstance(name, str):
                        continue
                    args = block.get("arguments")
                    args_str = (
                        ", ".join(
                            f"{key}={safe_json_stringify(value)}"
                            for key, value in args.items()
                        )
                        if isinstance(args, dict)
                        else ""
                    )
                    tool_calls.append(f"{name}({args_str})")

            if thinking_parts:
                parts.append("[Assistant thinking]: " + "\n".join(thinking_parts))
            if text_parts:
                parts.append("[Assistant]: " + "\n".join(text_parts))
            if tool_calls:
                parts.append("[Assistant tool calls]: " + "; ".join(tool_calls))

        elif role == "toolResult":
            text = text_from_content(msg.get("content"))
            if text:
                parts.append(
                    f"[Tool result]: {truncate_for_summary(text, TOOL_RESULT_MAX_CHARS)}"
                )

    return "\n\n".join(parts)
