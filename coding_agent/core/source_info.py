"""资源来源元数据。"""

from collections.abc import Mapping
from typing import Literal, TypedDict, cast

SourceScope = Literal["user", "project", "temporary"]
SourceOrigin = Literal["package", "top-level"]


class SourceInfo(TypedDict, total=False):
    """资源的路径与来源信息。"""

    path: str
    source: str
    scope: SourceScope
    origin: SourceOrigin
    baseDir: str


class SourceInfoOptions(TypedDict, total=False):
    """构造合成来源信息时的可选字段。"""

    source: str
    scope: SourceScope
    origin: SourceOrigin
    baseDir: str


def create_source_info(path: str, metadata: Mapping[str, object]) -> SourceInfo:
    """从路径元数据构造 :class:`SourceInfo`；只复制类型正确的字段。"""
    info: SourceInfo = {"path": path}
    source = metadata.get("source")
    if isinstance(source, str):
        info["source"] = source
    scope = metadata.get("scope")
    if scope in ("user", "project", "temporary"):
        info["scope"] = cast("SourceScope", scope)
    origin = metadata.get("origin")
    if origin in ("package", "top-level"):
        info["origin"] = cast("SourceOrigin", origin)
    base_dir = metadata.get("baseDir")
    if isinstance(base_dir, str):
        info["baseDir"] = base_dir
    return info


def create_synthetic_source_info(path: str, options: SourceInfoOptions) -> SourceInfo:
    """为内置或合成资源构造 :class:`SourceInfo`。"""
    info: SourceInfo = {"path": path}
    source = options.get("source")
    if source is not None:
        info["source"] = source
    info["scope"] = options.get("scope", "temporary")
    info["origin"] = options.get("origin", "top-level")
    base_dir = options.get("baseDir")
    if base_dir is not None:
        info["baseDir"] = base_dir
    return info
