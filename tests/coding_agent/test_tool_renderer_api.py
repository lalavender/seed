"""扩展注册工具渲染器的加载。"""

import asyncio
from pathlib import Path

from coding_agent.core.resources import DefaultResourceLoader

SOURCE = """
def extension(api):
    api.registerToolRenderer("read", lambda *args, **kwargs: None)
"""


def test_extension_registers_tool_renderer(tmp_path: Path) -> None:
    extension = tmp_path / "renderer_extension.py"
    extension.write_text(SOURCE, encoding="utf-8")

    async def load():
        loader = DefaultResourceLoader(
            {
                "cwd": str(tmp_path),
                "agentDir": str(tmp_path / "agent"),
                "noExtensions": True,
                "additionalExtensionPaths": [str(extension)],
                "noSkills": True,
                "noPromptTemplates": True,
                "noThemes": True,
                "noContextFiles": True,
            }
        )
        await loader.reload()
        return loader.get_extensions()

    loaded = asyncio.run(load())

    assert loaded["errors"] == []
    assert "read" in loaded["extensions"][0]["toolRenderers"]
