"""系统提示只列出真实存在的文档路径。"""

import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from hypothesis import given, settings
from hypothesis import strategies as st

from coding_agent.core import prompting
from coding_agent.core.prompting import build_system_prompt


@settings(max_examples=12, deadline=None)
@given(
    readme=st.booleans(),
    docs=st.booleans(),
    examples=st.booleans(),
)
def test_prompt_lists_only_existing_documentation_paths(
    readme: bool, docs: bool, examples: bool
) -> None:
    """任意存在组合下，缺失路径都不能出现在提示里。"""
    with tempfile.TemporaryDirectory() as root:
        base = Path(root)
        readme_path = base / "README.md"
        docs_path = base / "docs"
        examples_path = base / "example"
        if readme:
            readme_path.write_text("seed", encoding="utf-8")
        if docs:
            docs_path.mkdir()
        if examples:
            examples_path.mkdir()

        with (
            patch.object(prompting, "get_readme_path", lambda: str(readme_path)),
            patch.object(prompting, "get_docs_path", lambda: str(docs_path)),
            patch.object(prompting, "get_examples_path", lambda: str(examples_path)),
        ):
            prompt = build_system_prompt({"cwd": os.getcwd()})

    for exists, path in (
        (readme, readme_path),
        (docs, docs_path),
        (examples, examples_path),
    ):
        if exists:
            assert str(path) in prompt
        else:
            assert str(path) not in prompt
    if not any((readme, docs, examples)):
        assert "not bundled with this installation" in prompt
