"""Unicode 清理辅助函数。"""

import re

_UNPAIRED_SURROGATE = re.compile(
    "[\ud800-\udbff](?![\udc00-\udfff])|(?<![\ud800-\udbff])[\udc00-\udfff]"
)


def sanitize_surrogates(text: str) -> str:
    """移除未配对的 Unicode surrogate。

    未配对的 surrogate 会让许多 provider API 的 JSON 序列化失败。正确配对的 surrogate（emoji 和其他基本多文种平面之外的字符）会保留。
    """
    return _UNPAIRED_SURROGATE.sub("", text)
