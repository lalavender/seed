"""解析文件系统条目类型，并记录无法读取真实类型时的诊断。"""

from typing import TypedDict

from .types import ExecutionEnv, FileInfo


class ResourceDiagnostic(TypedDict, total=False):
    """资源加载过程中产生的警告。"""

    type: str  # "warning"
    code: str
    message: str
    path: str


async def resolve_file_kind(
    env: ExecutionEnv,
    info: FileInfo,
    diagnostics: list[ResourceDiagnostic],
) -> str | None:
    """把符号链接解析为 ``file`` / ``directory``；其他类型返回 ``None``。"""
    if info["kind"] == "file" or info["kind"] == "directory":
        return info["kind"]
    canonical_path = await env.canonical_path(info["path"])
    if canonical_path["ok"] is not True:
        if canonical_path["error"].code != "not_found":
            diagnostics.append(
                {
                    "type": "warning",
                    "code": "file_info_failed",
                    "message": str(canonical_path["error"]),
                    "path": info["path"],
                }
            )
        return None
    target = await env.file_info(canonical_path["value"])
    if target["ok"] is not True:
        if target["error"].code != "not_found":
            diagnostics.append(
                {
                    "type": "warning",
                    "code": "file_info_failed",
                    "message": str(target["error"]),
                    "path": info["path"],
                }
            )
        return None
    return (
        target["value"]["kind"]
        if target["value"]["kind"] in ("file", "directory")
        else None
    )
