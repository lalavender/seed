"""用于 skills 与 prompt template 的 YAML frontmatter 解析。

PyYAML 是项目依赖。解析失败或顶层不是映射时元数据降级为空映射、正文照常
返回，因此一行坏 YAML 不会让整个 skill 或模板被丢弃。
"""

from dataclasses import dataclass
from typing import Any

import yaml


@dataclass(frozen=True, slots=True)
class ParsedFrontmatter:
    """拆分结果：``frontmatter`` 是 YAML 映射，``body`` 是剩余正文。"""

    frontmatter: dict[str, Any]
    body: str


def parse_frontmatter(content: str) -> ParsedFrontmatter:
    """拆分 YAML frontmatter 与正文；换行统一为 ``\n`` 后再定位分隔符。"""
    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    if not normalized.startswith("---"):
        return ParsedFrontmatter({}, normalized)
    end_index = normalized.find("\n---", 3)
    if end_index == -1:
        return ParsedFrontmatter({}, normalized)
    try:
        loaded = yaml.safe_load(normalized[4:end_index])
    except yaml.YAMLError:
        # 信任边界：文件内容由用户编写，坏 YAML 只降级元数据，不丢弃正文。
        loaded = None
    body = normalized[end_index + 4 :].strip()
    return ParsedFrontmatter(loaded if isinstance(loaded, dict) else {}, body)


def strip_frontmatter(content: str) -> str:
    """只返回正文部分。"""
    return parse_frontmatter(content).body
