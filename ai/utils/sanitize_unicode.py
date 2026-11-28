"""Unicode 清理辅助函数。"""

import re

_UNPAIRED_SURROGATE = re.compile(
    "[\ud800-\udbff](?![\udc00-\udfff])|(?<![\ud800-\udbff])[\udc00-\udfff]"
)


def sanitize_surrogates(text: str) -> str:
    """Remove unpaired Unicode surrogates.

    Unpaired surrogates make JSON serialization fail in many provider APIs.
    Properly paired surrogates (emoji and other characters outside the Basic
    Multilingual Plane) are preserved.
    """
    return _UNPAIRED_SURROGATE.sub("", text)
