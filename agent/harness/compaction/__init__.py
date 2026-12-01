"""压缩（compaction）与分支摘要（branch summarization）辅助函数。"""

from .branch_summarization import (
    collect_entries_for_branch_summary,
    generate_branch_summary,
)
from .compaction import (
    CompactionPreparation,
    CompactionResult,
    CompactionSettings,
    calculate_context_tokens,
    compact,
    estimate_context_tokens,
    estimate_tokens,
    prepare_compaction,
    should_compact,
)

__all__ = [
    "CompactionPreparation",
    "CompactionResult",
    "CompactionSettings",
    "calculate_context_tokens",
    "collect_entries_for_branch_summary",
    "compact",
    "estimate_context_tokens",
    "estimate_tokens",
    "generate_branch_summary",
    "prepare_compaction",
    "should_compact",
]
