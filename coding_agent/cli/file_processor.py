"""把 ``@file`` 参数转换为文本与图片附件。"""

import base64
import os
import sys
from pathlib import Path
from typing import TypedDict

from ai import ImageContent
from coding_agent.core.tools.path_utils import resolve_read_path
from coding_agent.utils.ansi import chalk
from coding_agent.utils.image_resize import format_dimension_note, resize_image
from coding_agent.utils.mime import detect_supported_image_mime_type_from_file
from coding_agent.utils.paths import resolve_path


class ProcessedFiles(TypedDict):
    """``@file`` 处理结果：文本引用与图片附件。"""

    text: str
    images: list[ImageContent]


class ProcessFileOptions(TypedDict, total=False):
    """``process_file_arguments`` 的可选行为。"""

    autoResizeImages: bool
    """是否把图片自动缩放到 2000x2000 以内（默认 ``True``）。"""


async def process_file_arguments(
    file_args: list[str], options: ProcessFileOptions | None = None
) -> ProcessedFiles:
    """把 ``@file`` 参数处理为文本内容和图片附件。"""
    auto_resize_images = (options or {}).get("autoResizeImages", True)
    text = ""
    images: list[ImageContent] = []

    for file_arg in file_args:
        # 展开并解析路径，同时处理 macOS 截图文件名中的 Unicode 空格。
        absolute_path = resolve_path(resolve_read_path(file_arg, os.getcwd()))

        if not os.access(absolute_path, os.F_OK):
            print(chalk.red(f"Error: File not found: {absolute_path}"), file=sys.stderr)
            sys.exit(1)

        # 空文件直接跳过
        if os.stat(absolute_path).st_size == 0:
            continue

        mime_type = await detect_supported_image_mime_type_from_file(absolute_path)

        if mime_type:
            # 图片文件
            content = Path(absolute_path).read_bytes()

            attachment: ImageContent
            dimension_note: str | None = None

            if auto_resize_images:
                resized = await resize_image(content, mime_type)
                if resized is None:
                    text += (
                        f'<file name="{absolute_path}">[Image omitted: could not be resized below '
                        f"the inline image size limit.]</file>\n"
                    )
                    continue
                dimension_note = format_dimension_note(resized)
                attachment = {
                    "type": "image",
                    "mimeType": resized["mimeType"],
                    "data": resized["data"],
                }
            else:
                attachment = {
                    "type": "image",
                    "mimeType": mime_type,
                    "data": base64.b64encode(content).decode("ascii"),
                }

            images.append(attachment)

            # 在文本中保留图片引用，并按需附加坐标映射说明
            if dimension_note:
                text += f'<file name="{absolute_path}">{dimension_note}</file>\n'
            else:
                text += f'<file name="{absolute_path}"></file>\n'
        else:
            # 文本文件
            try:
                content = Path(absolute_path).read_text(encoding="utf-8")
                text += f'<file name="{absolute_path}">\n{content}\n</file>\n'
            except Exception as error:  # noqa: BLE001 - 与源码一致地捕获所有读取错误
                message = str(error)
                print(
                    chalk.red(f"Error: Could not read file {absolute_path}: {message}"),
                    file=sys.stderr,
                )
                sys.exit(1)

    return {"text": text, "images": images}
