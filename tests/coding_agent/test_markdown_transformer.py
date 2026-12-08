"""扩展 Markdown 变换的注册与应用。"""

import asyncio
from pathlib import Path

from coding_agent.core.resources import DefaultResourceLoader
from coding_agent.modes.interactive.components.messages.transforms import (
    apply_markdown_transforms,
    set_markdown_transformer,
)

SOURCE = """
def extension(api):
    api.registerMarkdownTransformer(lambda text, options: text.upper())
    api.registerEntryRenderer("note", lambda entry: entry)
"""


def test_extension_registers_transformer(tmp_path: Path) -> None:
    extension = tmp_path / "md_extension.py"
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
    assert len(loaded["extensions"][0]["markdownTransformers"]) == 1
    assert "note" in loaded["extensions"][0]["entryRenderers"]


def test_apply_markdown_transform() -> None:
    set_markdown_transformer(lambda text, _surface: f"<{text}>")
    try:
        assert apply_markdown_transforms("x", "assistant") == "<x>"
    finally:
        set_markdown_transformer(None)


def test_entry_renderer_registry() -> None:
    from coding_agent.modes.interactive.components.messages.entry_renderers import (
        get_entry_renderer,
        set_entry_renderers,
    )

    set_entry_renderers({"note": lambda entry: "rendered"})

    renderer = get_entry_renderer("note")
    assert renderer is not None
    assert renderer({"type": "custom"}) == "rendered"
