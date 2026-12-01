"""测试用的本地文件系统：只实现 session 层需要的 fs 方法。

替代已删除的 ``agent/harness/env/``。session 存储只需要 10 个方法，
不需要 ``LocalExecutionEnv`` 里的 shell 执行、临时文件等 22 个能力。
返回值沿用 ``Result`` 形状（``{"ok": ..., "value"/"error": ...}``）。
"""

import os
from typing import Any

from agent.harness.types import err, ok


class FileError(Exception):
    """测试用的文件系统错误。"""

    def __init__(self, code: str, message: str, path: str) -> None:
        super().__init__(message)
        self.code = code
        self.path = path


def _to_file_error(error: BaseException, path: str) -> FileError:
    """把 OSError 映射为 FileError。"""
    code = "not_found" if isinstance(error, FileNotFoundError) else "invalid"
    return FileError(code, str(error), path)


class LocalFileSystem:
    """直连本地磁盘的 fs 实现；只覆盖 session 层调用到的方法。"""

    def __init__(self, cwd: str) -> None:
        self.cwd = cwd

    def _resolve(self, path: str) -> str:
        return path if os.path.isabs(path) else os.path.join(self.cwd, path)

    async def absolute_path(self, path: str, abort_signal: Any = None) -> Any:
        return ok(self._resolve(path))

    async def join_path(self, parts: list[str], abort_signal: Any = None) -> Any:
        return ok(os.path.join(*parts))

    async def exists(self, path: str, abort_signal: Any = None) -> Any:
        return ok(os.path.exists(self._resolve(path)))

    async def create_dir(self, path: str, options: dict[str, Any] | None = None) -> Any:
        try:
            os.makedirs(self._resolve(path), exist_ok=True)
            return ok(None)
        except OSError as error:
            return err(_to_file_error(error, self._resolve(path)))

    async def remove(self, path: str, options: dict[str, Any] | None = None) -> Any:
        from contextlib import suppress

        with suppress(FileNotFoundError):
            os.remove(self._resolve(path))
        return ok(None)

    async def list_dir(self, path: str, abort_signal: Any = None) -> Any:
        resolved = self._resolve(path)
        try:
            infos = []
            with os.scandir(resolved) as entries:
                for entry in entries:
                    kind = (
                        "directory"
                        if entry.is_dir(follow_symlinks=False)
                        else "symlink"
                        if entry.is_symlink()
                        else "file"
                    )
                    entry_path = os.path.join(resolved, entry.name)
                    infos.append(
                        {
                            "name": entry.name,
                            "path": entry_path,
                            "kind": kind,
                            "size": entry.stat(follow_symlinks=False).st_size,
                        }
                    )
            return ok(infos)
        except OSError as error:
            return err(_to_file_error(error, resolved))

    async def read_text_file(self, path: str, abort_signal: Any = None) -> Any:
        try:
            with open(self._resolve(path), encoding="utf-8") as file:
                return ok(file.read())
        except OSError as error:
            return err(_to_file_error(error, self._resolve(path)))

    async def read_text_lines(
        self, path: str, options: dict[str, Any] | None = None
    ) -> Any:
        try:
            with open(self._resolve(path), encoding="utf-8") as file:
                lines = file.read().split("\n")
        except OSError as error:
            return err(_to_file_error(error, self._resolve(path)))
        max_lines = (options or {}).get("maxLines")
        return ok(lines[:max_lines] if max_lines is not None else lines)

    async def write_file(
        self, path: str, content: Any, abort_signal: Any = None
    ) -> Any:
        resolved = self._resolve(path)
        try:
            os.makedirs(os.path.dirname(resolved), exist_ok=True)
            with open(resolved, "w", encoding="utf-8") as file:
                file.write(str(content))
            return ok(None)
        except OSError as error:
            return err(_to_file_error(error, resolved))

    async def append_file(
        self, path: str, content: Any, abort_signal: Any = None
    ) -> Any:
        resolved = self._resolve(path)
        try:
            os.makedirs(os.path.dirname(resolved), exist_ok=True)
            with open(resolved, "a", encoding="utf-8") as file:
                file.write(str(content))
            return ok(None)
        except OSError as error:
            return err(_to_file_error(error, resolved))
