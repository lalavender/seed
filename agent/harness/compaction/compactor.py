"""会话压缩：切点选择、上下文估算与摘要生成。"""

import asyncio
import math
from bisect import bisect_left
from typing import Any, NotRequired, TypedDict

from ai.types import Model

from ...utils import now_ms, safe_json_stringify
from ..messages import convert_to_llm
from ..session.manager import build_session_context
from ..types import CompactionError, Result, err, ok
from ..utils.truncate import utf16_len
from .messages import get_message_from_entry_for_compaction
from .utils import (
    FileOperations,
    compute_file_lists,
    create_file_ops,
    extract_file_ops_from_details,
    extract_file_ops_from_message,
    format_file_operations,
    serialize_conversation,
)


def extract_file_operations(
    messages: list[Any],
    entries: list[Any],
    prev_compaction_index: int,
) -> FileOperations:
    """从历史与工具调用中收集文件操作。"""
    file_ops = create_file_ops()
    if prev_compaction_index >= 0:
        prev_compaction = entries[prev_compaction_index]
        if not prev_compaction.get("fromHook"):
            extract_file_ops_from_details(prev_compaction.get("details"), file_ops)
    for msg in messages:
        extract_file_ops_from_message(msg, file_ops)

    return file_ops


class CompactionResult(TypedDict, total=False):
    """已生成、可直接持久化为 compaction 条目的压缩数据。"""

    summary: str
    firstKeptEntryId: str
    tokensBefore: int
    estimatedTokensAfter: int
    details: Any


class CompactionSettings(TypedDict):
    """压缩阈值与保留策略设置。"""

    enabled: bool
    reserveTokens: int
    keepRecentTokens: int


def calculate_context_tokens(usage: object) -> int:
    """根据 provider 的 usage 计算上下文总 token 数；非法形状按 0 处理。"""
    if not isinstance(usage, dict):
        return 0
    total = usage.get("totalTokens")
    if isinstance(total, (int, float)) and total:
        return int(total)
    values = (usage.get(key) for key in ("input", "output", "cacheRead", "cacheWrite"))
    return sum(int(value) for value in values if isinstance(value, (int, float)))


class ContextUsageEstimate(TypedDict):
    """消息列表的上下文 token 用量估算。"""

    tokens: int
    usageTokens: int
    trailingTokens: int
    lastUsageIndex: int | None


def estimate_context_tokens(messages: list[Any]) -> ContextUsageEstimate:
    """在有 provider usage 可用时，用它来估算消息占用的上下文 token。"""
    last_usage_index: int | None = None
    usage_tokens = 0
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if not isinstance(message, dict):
            continue
        usage = message.get("usage")
        if (
            message.get("role") == "assistant"
            and "usage" in message
            and message.get("stopReason") not in ("aborted", "error")
            and usage
        ):
            tokens = calculate_context_tokens(usage)
            if tokens > 0:
                last_usage_index = index
                usage_tokens = tokens
                break

    if last_usage_index is None:
        estimated = 0
        for message in messages:
            estimated += estimate_tokens(message)
        return {
            "tokens": estimated,
            "usageTokens": 0,
            "trailingTokens": estimated,
            "lastUsageIndex": None,
        }

    trailing_tokens = 0
    for index in range(last_usage_index + 1, len(messages)):
        trailing_tokens += estimate_tokens(messages[index])

    return {
        "tokens": usage_tokens + trailing_tokens,
        "usageTokens": usage_tokens,
        "trailingTokens": trailing_tokens,
        "lastUsageIndex": last_usage_index,
    }


def should_compact(
    context_tokens: int, context_window: int, settings: CompactionSettings
) -> bool:
    """返回上下文用量是否已超过配置的压缩阈值。"""
    if not settings.get("enabled"):
        return False
    return context_tokens > context_window - settings["reserveTokens"]


ESTIMATED_IMAGE_CHARS = 4800


def estimate_text_and_image_content_chars(content: object) -> int:
    """估算文本与图片块的字符数；非法形状按 0 处理。

    ``content`` 来自会话 JSONL 线路数据，形状不受类型系统保证。
    """
    if isinstance(content, str):
        return utf16_len(content)
    if not isinstance(content, list):
        return 0

    chars = 0
    for block in content:
        if not isinstance(block, dict):
            continue
        block_type = block.get("type")
        if block_type == "text":
            text = block.get("text")
            if isinstance(text, str):
                chars += utf16_len(text)
        elif block_type == "image":
            chars += ESTIMATED_IMAGE_CHARS
    return chars


def estimate_tokens(message: object) -> int:
    """用保守的字符启发式估算单条消息的 token 数。"""
    if not isinstance(message, dict):
        return 0
    role = message.get("role")

    if role == "user":
        chars = estimate_text_and_image_content_chars(message.get("content"))
        return math.ceil(chars / 4)

    if role == "assistant":
        content = message.get("content")
        if isinstance(content, str):
            chars = utf16_len(content)
        else:
            chars = 0
            for block in content if isinstance(content, list) else []:
                if not isinstance(block, dict):
                    continue
                block_type = block.get("type")
                if block_type == "text":
                    text = block.get("text")
                    if isinstance(text, str):
                        chars += utf16_len(text)
                elif block_type == "thinking":
                    thinking = block.get("thinking")
                    if isinstance(thinking, str):
                        chars += utf16_len(thinking)
                elif block_type == "toolCall":
                    name = block.get("name")
                    if isinstance(name, str):
                        chars += utf16_len(name)
                    chars += utf16_len(safe_json_stringify(block.get("arguments")))
        return math.ceil(chars / 4)

    if role in ("custom", "toolResult"):
        chars = estimate_text_and_image_content_chars(message.get("content"))
        return math.ceil(chars / 4)

    if role == "bashExecution":
        if message.get("excludeFromContext"):
            return 0
        command = message.get("command")
        output = message.get("output")
        chars = utf16_len(command) if isinstance(command, str) else 0
        chars += utf16_len(output) if isinstance(output, str) else 0
        return math.ceil(chars / 4)

    if role in ("branchSummary", "compactionSummary"):
        summary = message.get("summary")
        chars = utf16_len(summary) if isinstance(summary, str) else 0
        return math.ceil(chars / 4)

    return 0


def find_valid_cut_points(
    entries: list[Any], start_index: int, end_index: int
) -> list[int]:
    """列出可作为压缩边界的条目索引。"""
    cut_points: list[int] = []
    for index in range(start_index, end_index):
        entry = entries[index]
        entry_type = entry.get("type")
        if entry_type == "message":
            message = entry.get("message")
            if not isinstance(message, dict):
                continue
            role = message.get("role")
            if role in (
                "bashExecution",
                "custom",
                "branchSummary",
                "compactionSummary",
                "user",
                "assistant",
            ):
                cut_points.append(index)
        elif entry_type in ("branch_summary", "custom_message"):
            cut_points.append(index)
    return cut_points


def find_turn_start_index(
    entries: list[Any], entry_index: int, start_index: int
) -> int:
    """查找开始某个条目所在轮次的用户可见消息。"""
    for index in range(entry_index, start_index - 1, -1):
        entry = entries[index]
        entry_type = entry.get("type")
        if entry_type in ("branch_summary", "custom_message"):
            return index
        if entry_type == "message":
            message = entry.get("message")
            role = message.get("role") if isinstance(message, dict) else None
            if role in ("user", "bashExecution"):
                return index
    return -1


class CutPointResult(TypedDict):
    """为压缩选定的切点（cut point）。"""

    firstKeptEntryIndex: int
    turnStartIndex: int
    isSplitTurn: bool


def find_cut_point(
    entries: list[Any],
    start_index: int,
    end_index: int,
    keep_recent_tokens: int,
) -> CutPointResult:
    """查找压缩切点，使保留量大致符合请求的预算。"""
    cut_points = find_valid_cut_points(entries, start_index, end_index)

    if not cut_points:
        return {
            "firstKeptEntryIndex": start_index,
            "turnStartIndex": -1,
            "isSplitTurn": False,
        }
    accumulated_tokens = 0
    cut_index = cut_points[0]

    for index in range(end_index - 1, start_index - 1, -1):
        entry = entries[index]
        if entry.get("type") != "message":
            continue
        message_tokens = estimate_tokens(entry.get("message"))
        accumulated_tokens += message_tokens
        if accumulated_tokens >= keep_recent_tokens:
            position = bisect_left(cut_points, index)
            if position < len(cut_points):
                cut_index = cut_points[position]
            break
    while cut_index > start_index:
        prev_entry = entries[cut_index - 1]
        if prev_entry.get("type") in ("compaction", "message"):
            break
        cut_index -= 1
    cut_entry = entries[cut_index]
    cut_message = cut_entry.get("message")
    is_user_message = (
        cut_entry.get("type") == "message"
        and isinstance(cut_message, dict)
        and cut_message.get("role") == "user"
    )
    turn_start_index = (
        -1
        if is_user_message
        else find_turn_start_index(entries, cut_index, start_index)
    )

    return {
        "firstKeptEntryIndex": cut_index,
        "turnStartIndex": turn_start_index,
        "isSplitTurn": (not is_user_message) and turn_start_index != -1,
    }


SUMMARIZATION_SYSTEM_PROMPT = """You are a context summarization assistant. Your task is to read a conversation between a user and an AI assistant, then produce a structured summary following the exact format specified.

Do NOT continue the conversation. Do NOT respond to any questions in the conversation. ONLY output the structured summary."""

SUMMARIZATION_PROMPT = """The messages above are a conversation to summarize. Create a structured context checkpoint summary that another LLM will use to continue the work.

Use this EXACT format:

## Goal
[What is the user trying to accomplish? Can be multiple items if the session covers different tasks.]

## Constraints & Preferences
- [Any constraints, preferences, or requirements mentioned by user]
- [Or "(none)" if none were mentioned]

## Progress
### Done
- [x] [Completed tasks/changes]

### In Progress
- [ ] [Current work]

### Blocked
- [Issues preventing progress, if any]

## Key Decisions
- **[Decision]**: [Brief rationale]

## Next Steps
1. [Ordered list of what should happen next]

## Critical Context
- [Any data, examples, or references needed to continue]
- [Or "(none)" if not applicable]

Keep each section concise. Preserve exact file paths, function names, and error messages."""

UPDATE_SUMMARIZATION_PROMPT = """The messages above are NEW conversation messages to incorporate into the existing summary provided in <previous-summary> tags.

Update the existing structured summary with new information. RULES:
- PRESERVE all existing information from the previous summary
- ADD new progress, decisions, and context from the new messages
- UPDATE the Progress section: move items from "In Progress" to "Done" when completed
- UPDATE "Next Steps" based on what was accomplished
- PRESERVE exact file paths, function names, and error messages
- If something is no longer relevant, you may remove it

Use this EXACT format:

## Goal
[Preserve existing goals, add new ones if the task expanded]

## Constraints & Preferences
- [Preserve existing, add new ones discovered]

## Progress
### Done
- [x] [Include previously done items AND newly completed items]

### In Progress
- [ ] [Current work - update based on progress]

### Blocked
- [Current blockers - remove if resolved]

## Key Decisions
- **[Decision]**: [Brief rationale] (preserve all previous, add new)

## Next Steps
1. [Update based on current state]

## Critical Context
- [Preserve important context, add new if needed]

Keep each section concise. Preserve exact file paths, function names, and error messages."""


_USAGE_TOKEN_FIELDS = ("input", "output", "cacheRead", "cacheWrite")
_USAGE_COST_FIELDS = ("input", "output", "cacheRead", "cacheWrite", "total")


def sum_usage(usages: list[Any]) -> dict[str, Any] | None:
    """合并多次摘要调用的用量；全部缺失时返回 ``None``。"""
    total: dict[str, Any] = {
        "input": 0,
        "output": 0,
        "cacheRead": 0,
        "cacheWrite": 0,
        "totalTokens": 0,
        "cost": dict.fromkeys(_USAGE_COST_FIELDS, 0),
    }
    found = False
    for usage in usages:
        if not isinstance(usage, dict):
            continue
        found = True
        for field in _USAGE_TOKEN_FIELDS:
            total[field] += usage.get(field) or 0
        cost = usage.get("cost") or {}
        for field in _USAGE_COST_FIELDS:
            total["cost"][field] += cost.get(field) or 0
    if not found:
        return None
    total["totalTokens"] = sum(total[field] for field in _USAGE_TOKEN_FIELDS)
    return total


async def generate_summary_with_usage(
    current_messages: list[Any],
    models: Any,
    model: Model,
    reserve_tokens: int,
    signal: Any = None,
    custom_instructions: str | None = None,
    previous_summary: str | None = None,
    thinking_level: str | None = None,
) -> Result:
    """为压缩生成或更新会话摘要。"""
    base_prompt = (
        UPDATE_SUMMARIZATION_PROMPT if previous_summary else SUMMARIZATION_PROMPT
    )
    if custom_instructions:
        base_prompt = f"{base_prompt}\n\nAdditional focus: {custom_instructions}"
    llm_messages = convert_to_llm(current_messages)
    conversation_text = serialize_conversation(llm_messages)
    prompt_text = f"<conversation>\n{conversation_text}\n</conversation>\n\n"
    if previous_summary:
        prompt_text += (
            f"<previous-summary>\n{previous_summary}\n</previous-summary>\n\n"
        )
    prompt_text += base_prompt

    return await _complete_summarization(
        models,
        model,
        prompt_text,
        signal,
        thinking_level,
        "Summarization",
    )


async def generate_summary(
    current_messages: list[Any],
    models: Any,
    model: Model,
    reserve_tokens: int,
    signal: Any = None,
    custom_instructions: str | None = None,
    previous_summary: str | None = None,
    thinking_level: str | None = None,
) -> Result:
    """返回摘要文本；需要用量时用 :func:`generate_summary_with_usage`。"""
    result = await generate_summary_with_usage(
        current_messages,
        models,
        model,
        reserve_tokens,
        signal,
        custom_instructions,
        previous_summary,
        thinking_level,
    )
    if not result["ok"]:
        return result
    return ok(result["value"]["text"])


class CompactionPreparation(TypedDict):
    """供压缩运行使用的已准备输入。"""

    firstKeptEntryId: NotRequired[str]
    messagesToSummarize: list[Any]
    turnPrefixMessages: list[Any]
    isSplitTurn: bool
    tokensBefore: int
    previousSummary: NotRequired[str]
    fileOps: FileOperations
    settings: CompactionSettings


def prepare_compaction(path_entries: list[Any], settings: CompactionSettings) -> Result:
    """为压缩准备会话条目；不适用时返回 ``ok(None)``。"""
    if not path_entries or path_entries[-1]["type"] == "compaction":
        return ok(None)

    prev_compaction_index = -1
    for index in range(len(path_entries) - 1, -1, -1):
        if path_entries[index]["type"] == "compaction":
            prev_compaction_index = index
            break

    previous_summary: str | None = None
    boundary_start = 0
    if prev_compaction_index >= 0:
        prev_compaction = path_entries[prev_compaction_index]
        previous_summary = prev_compaction["summary"]
        first_kept_entry_index = next(
            (
                index
                for index, entry in enumerate(path_entries)
                if entry["id"] == prev_compaction["firstKeptEntryId"]
            ),
            -1,
        )
        boundary_start = (
            first_kept_entry_index
            if first_kept_entry_index >= 0
            else prev_compaction_index + 1
        )
    boundary_end = len(path_entries)

    tokens_before = estimate_context_tokens(
        build_session_context(path_entries, entries_are_path=True)["messages"]
    )["tokens"]

    cut_point = find_cut_point(
        path_entries, boundary_start, boundary_end, settings["keepRecentTokens"]
    )
    first_kept_entry = path_entries[cut_point["firstKeptEntryIndex"]]
    if not first_kept_entry.get("id"):
        return err(
            CompactionError(
                "invalid_session",
                "First kept entry has no UUID - session may need migration",
            )
        )
    first_kept_entry_id = first_kept_entry["id"]

    history_end = (
        cut_point["turnStartIndex"]
        if cut_point["isSplitTurn"]
        else cut_point["firstKeptEntryIndex"]
    )
    messages_to_summarize: list[Any] = []
    for index in range(boundary_start, history_end):
        msg = get_message_from_entry_for_compaction(path_entries[index])
        if msg:
            messages_to_summarize.append(msg)
    turn_prefix_messages: list[Any] = []
    if cut_point["isSplitTurn"]:
        for index in range(
            cut_point["turnStartIndex"], cut_point["firstKeptEntryIndex"]
        ):
            msg = get_message_from_entry_for_compaction(path_entries[index])
            if msg:
                turn_prefix_messages.append(msg)
    file_ops = extract_file_operations(
        messages_to_summarize, path_entries, prev_compaction_index
    )
    if cut_point["isSplitTurn"]:
        for msg in turn_prefix_messages:
            extract_file_ops_from_message(msg, file_ops)

    return ok(
        {
            "firstKeptEntryId": first_kept_entry_id,
            "messagesToSummarize": messages_to_summarize,
            "turnPrefixMessages": turn_prefix_messages,
            "isSplitTurn": cut_point["isSplitTurn"],
            "tokensBefore": tokens_before,
            "previousSummary": previous_summary,
            "fileOps": file_ops,
            "settings": settings,
        }
    )


TURN_PREFIX_SUMMARIZATION_PROMPT = """This is the PREFIX of a turn that was too large to keep. The SUFFIX (recent work) is retained.

Summarize the prefix to provide context for the retained suffix:

## Original Request
[What did the user ask for in this turn?]

## Early Progress
- [Key decisions and work done in the prefix]

## Context for Suffix
- [Information needed to understand the retained recent work]

Be concise. Focus on what's needed to understand the kept suffix."""


async def compact(
    preparation: CompactionPreparation,
    models: Any,
    model: Model,
    custom_instructions: str | None = None,
    signal: Any = None,
    thinking_level: str | None = None,
) -> Result:
    """根据已准备的会话历史生成压缩摘要数据。"""
    first_kept_entry_id = preparation.get("firstKeptEntryId")
    messages_to_summarize = preparation["messagesToSummarize"]
    turn_prefix_messages = preparation["turnPrefixMessages"]
    is_split_turn = preparation["isSplitTurn"]
    tokens_before = preparation["tokensBefore"]
    previous_summary = preparation.get("previousSummary")
    file_ops = preparation["fileOps"]
    settings = preparation["settings"]

    if not first_kept_entry_id:
        return err(
            CompactionError(
                "invalid_session",
                "First kept entry has no UUID - session may need migration",
            )
        )

    if is_split_turn and turn_prefix_messages:
        history_result, turn_prefix_result = await asyncio.gather(
            generate_summary_with_usage(
                messages_to_summarize,
                models,
                model,
                settings["reserveTokens"],
                signal,
                custom_instructions,
                previous_summary,
                thinking_level,
            )
            if messages_to_summarize
            else asyncio.sleep(
                0, result=ok({"text": "No prior history.", "usage": None})
            ),
            generate_turn_prefix_summary(
                turn_prefix_messages,
                models,
                model,
                settings["reserveTokens"],
                signal,
                thinking_level,
            ),
        )
        if not history_result["ok"]:
            return err(history_result["error"])
        if not turn_prefix_result["ok"]:
            return err(turn_prefix_result["error"])
        summary = (
            f"{history_result['value']['text']}\n\n---\n\n"
            f"**Turn Context (split turn):**\n\n{turn_prefix_result['value']['text']}"
        )
        usage = sum_usage(
            [
                history_result["value"].get("usage"),
                turn_prefix_result["value"].get("usage"),
            ]
        )
    else:
        summary_result = await generate_summary_with_usage(
            messages_to_summarize,
            models,
            model,
            settings["reserveTokens"],
            signal,
            custom_instructions,
            previous_summary,
            thinking_level,
        )
        if not summary_result["ok"]:
            return err(summary_result["error"])
        summary = summary_result["value"]["text"]
        usage = summary_result["value"].get("usage")

    file_lists = compute_file_lists(file_ops)
    read_files = file_lists["readFiles"]
    modified_files = file_lists["modifiedFiles"]
    summary += format_file_operations(read_files, modified_files)

    return ok(
        {
            "summary": summary,
            "firstKeptEntryId": first_kept_entry_id,
            "tokensBefore": tokens_before,
            "details": {"readFiles": read_files, "modifiedFiles": modified_files},
            "usage": usage,
        }
    )


async def generate_turn_prefix_summary(
    messages: list[Any],
    models: Any,
    model: Model,
    reserve_tokens: int,
    signal: Any = None,
    thinking_level: str | None = None,
) -> Result:
    """为被截断回合的前半部分生成摘要。"""
    llm_messages = convert_to_llm(messages)
    conversation_text = serialize_conversation(llm_messages)
    prompt_text = f"<conversation>\n{conversation_text}\n</conversation>\n\n{TURN_PREFIX_SUMMARIZATION_PROMPT}"
    return await _complete_summarization(
        models,
        model,
        prompt_text,
        signal,
        thinking_level,
        "Turn prefix summarization",
    )


async def _complete_summarization(
    models: Any,
    model: Model,
    prompt_text: str,
    signal: Any,
    thinking_level: str | None,
    description: str,
) -> Result:
    """调用模型生成摘要；把中止与失败统一编码为 :class:`CompactionError`。"""
    summarization_messages = [
        {
            "role": "user",
            "content": [{"type": "text", "text": prompt_text}],
            "timestamp": now_ms(),
        },
    ]
    completion_options: dict[str, Any] = {"signal": signal}
    if model.get("reasoning") and thinking_level and thinking_level != "off":
        completion_options["reasoning"] = thinking_level

    response = await models.complete_simple(
        model,
        {
            "systemPrompt": SUMMARIZATION_SYSTEM_PROMPT,
            "messages": summarization_messages,
        },
        completion_options,
    )
    if response.get("stopReason") == "aborted":
        return err(
            CompactionError(
                "aborted", response.get("errorMessage") or f"{description} aborted"
            )
        )
    if response.get("stopReason") == "error":
        return err(
            CompactionError(
                "summarization_failed",
                f"{description} failed: {response.get('errorMessage') or 'Unknown error'}",
            )
        )

    text = "\n".join(
        block["text"]
        for block in response.get("content") or []
        if block.get("type") == "text"
    )
    return ok({"text": text, "usage": response.get("usage")})
