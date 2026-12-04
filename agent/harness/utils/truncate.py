"""工具输出共用的截断工具。

截断基于两个互相独立的限制——先触达的那个生效：
- 行数限制（默认 2000 行）
- 字节限制（默认 50KB）

永不返回不完整的行（bash 尾部截断的边界情况除外）。
"""

from typing import Literal, TypedDict

DEFAULT_MAX_LINES = 2000
DEFAULT_MAX_BYTES = 50 * 1024  # 50KB
GREP_MAX_LINE_LENGTH = 500  # grep 每个匹配行的最大字符数


class TruncationResult(TypedDict):
    content: str
    truncated: bool
    truncatedBy: Literal["lines", "bytes"] | None
    totalLines: int
    totalBytes: int
    outputLines: int
    outputBytes: int
    lastLinePartial: bool
    firstLineExceedsLimit: bool
    maxLines: int
    maxBytes: int


class TruncationOptions(TypedDict, total=False):
    maxLines: int
    maxBytes: int


def utf16_len(content: str) -> int:
    """等价于 JavaScript 的 ``string.length``（UTF-16 码元数）。"""
    try:
        return len(content.encode("utf-16-le", "surrogatepass")) // 2
    except UnicodeEncodeError:
        return len(content)


def utf16_slice(content: str, start: int, end: int | None = None) -> str:
    """等价于 JavaScript 的 ``string.slice(start, end)``。"""
    encoded = content.encode("utf-16-le", "surrogatepass")
    start_byte = max(0, start) * 2
    end_byte = len(encoded) if end is None else max(0, end) * 2
    return encoded[start_byte:end_byte].decode("utf-16-le", "surrogatepass")


def utf8_byte_length(content: str) -> int:
    """对应 ``Buffer.byteLength(content, "utf8")`` 的 UTF-8 字节长度。"""
    try:
        return len(content.encode("utf-8"))
    except UnicodeEncodeError:
        # 孤立代理项按 3 字节编码，与 JS 的回退路径一致。
        return len(content.encode("utf-8", "surrogatepass"))


def replace_unpaired_surrogates(content: str) -> str:
    """把孤立的 UTF-16 代理项替换为 U+FFFD。"""
    return "".join("�" if 0xD800 <= ord(char) <= 0xDFFF else char for char in content)


def format_size(bytes: int) -> str:
    """把字节数格式化为人类可读的大小。"""
    if bytes < 1024:
        return f"{bytes}B"
    if bytes < 1024 * 1024:
        return f"{bytes / 1024:.1f}KB"
    return f"{bytes / (1024 * 1024):.1f}MB"


def truncate_head(
    content: str, options: TruncationOptions | None = None
) -> TruncationResult:
    """从头部截断内容（保留前 N 行/字节）。

    适用于需要查看文件开头的读取场景。

    永不返回不完整的行。如果第一行就超过字节限制，则返回空内容并置
    ``firstLineExceedsLimit=True``。
    """
    options = options or {}
    max_lines = options.get("maxLines", DEFAULT_MAX_LINES)
    max_bytes = options.get("maxBytes", DEFAULT_MAX_BYTES)

    total_bytes = utf8_byte_length(content)
    lines = content.split("\n") if content else []
    # 末尾换行不构成额外空行，否则 totalLines 会多算 1 并误报 truncated。
    if len(lines) > 1 and lines[-1] == "":
        lines.pop()
    total_lines = len(lines)

    # 检查是否无需截断
    if total_lines <= max_lines and total_bytes <= max_bytes:
        return TruncationResult(
            content=content,
            truncated=False,
            truncatedBy=None,
            totalLines=total_lines,
            totalBytes=total_bytes,
            outputLines=total_lines,
            outputBytes=total_bytes,
            lastLinePartial=False,
            firstLineExceedsLimit=False,
            maxLines=max_lines,
            maxBytes=max_bytes,
        )

    # 检查第一行单独是否已超过字节限制
    first_line_bytes = utf8_byte_length(lines[0])
    if first_line_bytes > max_bytes:
        return TruncationResult(
            content="",
            truncated=True,
            truncatedBy="bytes",
            totalLines=total_lines,
            totalBytes=total_bytes,
            outputLines=0,
            outputBytes=0,
            lastLinePartial=False,
            firstLineExceedsLimit=True,
            maxLines=max_lines,
            maxBytes=max_bytes,
        )

    # 收集能完整放入的整行
    output_lines_arr: list[str] = []
    output_bytes_count = 0
    truncated_by: Literal["lines", "bytes"] = "lines"

    for i in range(min(len(lines), max_lines)):
        line = lines[i]
        line_bytes = utf8_byte_length(line) + (1 if i > 0 else 0)  # 换行符额外占 1 字节

        if output_bytes_count + line_bytes > max_bytes:
            truncated_by = "bytes"
            break

        output_lines_arr.append(line)
        output_bytes_count += line_bytes

    # 如果是因为触及行数限制而结束
    if len(output_lines_arr) >= max_lines and output_bytes_count <= max_bytes:
        truncated_by = "lines"

    output_content = "\n".join(output_lines_arr)
    final_output_bytes = utf8_byte_length(output_content)

    return TruncationResult(
        content=output_content,
        truncated=True,
        truncatedBy=truncated_by,
        totalLines=total_lines,
        totalBytes=total_bytes,
        outputLines=len(output_lines_arr),
        outputBytes=final_output_bytes,
        lastLinePartial=False,
        firstLineExceedsLimit=False,
        maxLines=max_lines,
        maxBytes=max_bytes,
    )


def truncate_tail(
    content: str, options: TruncationOptions | None = None
) -> TruncationResult:
    """从尾部截断内容（保留后 N 行/字节）。

    适用于需要查看结尾（错误、最终结果）的 bash 输出。

    如果原始内容的最后一行超过字节限制，可能返回不完整的第一行。
    """
    options = options or {}
    max_lines = options.get("maxLines", DEFAULT_MAX_LINES)
    max_bytes = options.get("maxBytes", DEFAULT_MAX_BYTES)

    total_bytes = utf8_byte_length(content)
    lines = content.split("\n") if content else []
    # 末尾换行不构成额外空行，否则 totalLines 会多算 1 并误报 truncated。
    if len(lines) > 1 and lines[-1] == "":
        lines.pop()
    total_lines = len(lines)

    # 检查是否无需截断
    if total_lines <= max_lines and total_bytes <= max_bytes:
        return TruncationResult(
            content=content,
            truncated=False,
            truncatedBy=None,
            totalLines=total_lines,
            totalBytes=total_bytes,
            outputLines=total_lines,
            outputBytes=total_bytes,
            lastLinePartial=False,
            firstLineExceedsLimit=False,
            maxLines=max_lines,
            maxBytes=max_bytes,
        )

    # 从末尾向前收集，最后再反转，避免每行都做一次 O(n) 的头部插入。
    collected_lines: list[str] = []
    output_bytes_count = 0
    truncated_by: Literal["lines", "bytes"] = "lines"
    last_line_partial = False

    i = len(lines) - 1
    while i >= 0 and len(collected_lines) < max_lines:
        line = lines[i]
        line_bytes = utf8_byte_length(line) + (
            1 if collected_lines else 0
        )  # 换行符额外占 1 字节

        if output_bytes_count + line_bytes > max_bytes:
            truncated_by = "bytes"
            # 边界情况：如果一行都还没加入，而这一行本身就超出了
            # 字节上限 maxBytes，则取该行的末尾（不完整）
            if not collected_lines:
                truncated_line = truncate_string_to_bytes_from_end(line, max_bytes)
                collected_lines.append(truncated_line)
                output_bytes_count = utf8_byte_length(truncated_line)
                last_line_partial = True
            break

        collected_lines.append(line)
        output_bytes_count += line_bytes
        i -= 1

    output_lines_arr = list(reversed(collected_lines))

    # 如果是因为触及行数限制而结束；分片行已按字节截断，不能改报为 lines。
    if (
        not last_line_partial
        and len(output_lines_arr) >= max_lines
        and output_bytes_count <= max_bytes
    ):
        truncated_by = "lines"

    output_content = "\n".join(output_lines_arr)
    final_output_bytes = utf8_byte_length(output_content)

    return TruncationResult(
        content=output_content,
        truncated=True,
        truncatedBy=truncated_by,
        totalLines=total_lines,
        totalBytes=total_bytes,
        outputLines=len(output_lines_arr),
        outputBytes=final_output_bytes,
        lastLinePartial=last_line_partial,
        firstLineExceedsLimit=False,
        maxLines=max_lines,
        maxBytes=max_bytes,
    )


def truncate_string_to_bytes_from_end(text: str, max_bytes: int) -> str:
    """把字符串从末尾起截断，使其不超过字节限制。

    能正确处理多字节 UTF-8 字符。
    """
    if max_bytes <= 0:
        return ""

    output_bytes = 0
    start = len(text)
    needs_replacement = False

    for index in range(len(text), 0, -1):
        char = text[index - 1]
        code = ord(char)
        if 0xD800 <= code <= 0xDFFF:
            # 孤立代理项（Python 把 astral 字符保持为单个码点）。
            character_bytes = 3
            unpaired_surrogate = True
        else:
            character_bytes = (
                1
                if code <= 0x7F
                else 2
                if code <= 0x7FF
                else 3
                if code <= 0xFFFF
                else 4
            )
            unpaired_surrogate = False
        if output_bytes + character_bytes > max_bytes:
            break
        output_bytes += character_bytes
        start = index - 1
        needs_replacement = needs_replacement or unpaired_surrogate

    output = text[start:]
    return replace_unpaired_surrogates(output) if needs_replacement else output


def truncate_line(
    line: str, max_chars: int = GREP_MAX_LINE_LENGTH
) -> dict[str, object]:
    """把单行截断到最大字符数，并追加 ``... [truncated]``。

    用于 grep 的匹配行。
    """
    if utf16_len(line) <= max_chars:
        return {"text": line, "wasTruncated": False}
    return {
        "text": f"{utf16_slice(line, 0, max_chars)}... [truncated]",
        "wasTruncated": True,
    }
