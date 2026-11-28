"""为被放弃的会话分支生成摘要。"""

from typing import Any, TypedDict

from ...utils import maybe_await, now_ms
from ..messages import convert_to_llm
from ..types import (
    BranchSummaryError,
    GenerateBranchSummaryOptions,
    Result,
    SessionError,
    err,
    ok,
)
from .compaction import SUMMARIZATION_SYSTEM_PROMPT, estimate_tokens
from .messages import get_message_from_entry
from .utils import (
    FileOperations,
    compute_file_lists,
    create_file_ops,
    extract_file_ops_from_message,
    format_file_operations,
    serialize_conversation,
)


class BranchSummaryDetails(TypedDict, total=False):
    """保存在生成的分支摘要条目上的文件操作详情。"""

    readFiles: list[str]
    modifiedFiles: list[str]


class BranchPreparation(TypedDict):
    """为生成摘要而准备的 branch 内容。"""

    messages: list[Any]
    fileOps: FileOperations
    totalTokens: int


class CollectEntriesResult(TypedDict, total=False):
    """为分支摘要挑选出的条目。"""

    entries: list[Any]
    commonAncestorId: str | None


async def collect_entries_for_branch_summary(
    session: Any,
    old_leaf_id: str | None,
    target_id: str,
) -> CollectEntriesResult:
    """在跳转到另一个树条目之前，收集需要摘要的条目。"""
    if not old_leaf_id:
        return {"entries": [], "commonAncestorId": None}
    old_path = {
        entry["id"] for entry in await maybe_await(session.get_branch(old_leaf_id))
    }
    target_path = await maybe_await(session.get_branch(target_id))
    common_ancestor_id: str | None = None
    for index in range(len(target_path) - 1, -1, -1):
        if target_path[index]["id"] in old_path:
            common_ancestor_id = target_path[index]["id"]
            break
    entries: list[Any] = []
    current: str | None = old_leaf_id

    while current and current != common_ancestor_id:
        entry = await maybe_await(session.get_entry(current))
        if not entry:
            raise SessionError("invalid_session", f"Entry {current} not found")
        entries.append(entry)
        current = entry.get("parentId")
    entries.reverse()

    return {"entries": entries, "commonAncestorId": common_ancestor_id}


def prepare_branch_entries(
    entries: list[Any], token_budget: int = 0
) -> BranchPreparation:
    """在可选的 token 预算内准备用于摘要的分支条目。"""
    messages: list[Any] = []
    file_ops = create_file_ops()
    total_tokens = 0

    for entry in entries:
        if (
            entry["type"] == "branch_summary"
            and not entry.get("fromHook")
            and entry.get("details")
        ):
            details = entry["details"]
            if isinstance(details.get("readFiles"), list):
                for path in details["readFiles"]:
                    file_ops["read"].add(path)
            if isinstance(details.get("modifiedFiles"), list):
                for path in details["modifiedFiles"]:
                    file_ops["edited"].add(path)

    for index in range(len(entries) - 1, -1, -1):
        entry = entries[index]
        message = get_message_from_entry(entry)
        if not message or message.get("role") == "toolResult":
            continue
        extract_file_ops_from_message(message, file_ops)

        tokens = estimate_tokens(message)
        over_budget = token_budget > 0 and total_tokens + tokens > token_budget
        if over_budget:
            if (
                entry["type"] in ("compaction", "branch_summary")
                and total_tokens < token_budget * 0.9
            ):
                messages.insert(0, message)
                total_tokens += tokens
            break

        messages.insert(0, message)
        total_tokens += tokens

    return {"messages": messages, "fileOps": file_ops, "totalTokens": total_tokens}


BRANCH_SUMMARY_PREAMBLE = """The user explored a different conversation branch before returning here.
Summary of that exploration:

"""

BRANCH_SUMMARY_PROMPT = """Create a structured summary of this conversation branch for context when returning later.

Use this EXACT format:

## Goal
[What was the user trying to accomplish in this branch?]

## Constraints & Preferences
- [Any constraints, preferences, or requirements mentioned]
- [Or "(none)" if none were mentioned]

## Progress
### Done
- [x] [Completed tasks/changes]

### In Progress
- [ ] [Work that was started but not finished]

### Blocked
- [Issues preventing progress, if any]

## Key Decisions
- **[Decision]**: [Brief rationale]

## Next Steps
1. [What should happen next to continue this work]

Keep each section concise. Preserve exact file paths, function names, and error messages."""


async def generate_branch_summary(
    entries: list[Any],
    options: GenerateBranchSummaryOptions,
) -> Result:
    """为被放弃的分支条目生成摘要。"""
    models = options["models"]
    model = options["model"]
    signal = options.get("signal")
    custom_instructions = options.get("customInstructions")
    replace_instructions = options.get("replaceInstructions")
    reserve_tokens = options.get("reserveTokens", 16384)
    context_window = model.get("contextWindow") or 128000
    token_budget = context_window - reserve_tokens

    prepared = prepare_branch_entries(entries, token_budget)
    messages = prepared["messages"]
    file_ops = prepared["fileOps"]

    if not messages:
        return ok(
            {"summary": "No content to summarize", "readFiles": [], "modifiedFiles": []}
        )

    llm_messages = convert_to_llm(messages)
    conversation_text = serialize_conversation(llm_messages)
    if replace_instructions and custom_instructions:
        instructions = custom_instructions
    elif custom_instructions:
        instructions = (
            f"{BRANCH_SUMMARY_PROMPT}\n\nAdditional focus: {custom_instructions}"
        )
    else:
        instructions = BRANCH_SUMMARY_PROMPT
    prompt_text = (
        f"<conversation>\n{conversation_text}\n</conversation>\n\n{instructions}"
    )

    summarization_messages = [
        {
            "role": "user",
            "content": [{"type": "text", "text": prompt_text}],
            "timestamp": now_ms(),
        },
    ]
    response = await models.complete_simple(
        model,
        {
            "systemPrompt": SUMMARIZATION_SYSTEM_PROMPT,
            "messages": summarization_messages,
        },
        {"signal": signal, "maxTokens": 2048},
    )
    if response.get("stopReason") == "aborted":
        return err(
            BranchSummaryError(
                "aborted", response.get("errorMessage") or "Branch summary aborted"
            )
        )
    if response.get("stopReason") == "error":
        return err(
            BranchSummaryError(
                "summarization_failed",
                f"Branch summary failed: {response.get('errorMessage') or 'Unknown error'}",
            )
        )

    summary = "\n".join(
        block["text"]
        for block in response.get("content") or []
        if block.get("type") == "text"
    )
    summary = BRANCH_SUMMARY_PREAMBLE + summary
    file_lists = compute_file_lists(file_ops)
    read_files = file_lists["readFiles"]
    modified_files = file_lists["modifiedFiles"]
    summary += format_file_operations(read_files, modified_files)

    return ok(
        {
            "summary": summary or "No summary generated",
            "readFiles": read_files,
            "modifiedFiles": modified_files,
        }
    )
