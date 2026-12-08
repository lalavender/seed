"""系统提示里的 seed 文档与示例路径必须真实存在。"""

import os

from coding_agent.app_config import get_docs_path, get_examples_path, get_readme_path
from coding_agent.core.prompting import build_system_prompt


class TestSystemPromptPaths:
    def test_documented_paths_exist(self) -> None:
        prompt = build_system_prompt({"cwd": os.getcwd()})

        # GitHub 发布快照按约定不含 docs/；完整仓库仍检查 docs 路径。
        paths = [get_readme_path(), get_examples_path()]
        docs_path = get_docs_path()
        if os.path.isdir(docs_path):
            paths.append(docs_path)
        for path in paths:
            assert path in prompt
            assert os.path.exists(path), path

    def test_examples_directory_matches_repository_layout(self) -> None:
        assert os.path.basename(get_examples_path()) == "example"

    def test_prompt_does_not_name_missing_docs(self) -> None:
        prompt = build_system_prompt({"cwd": os.getcwd()})

        assert "docs/extensions.md" not in prompt
        assert "docs/sdk.md" not in prompt
        assert "docs/packages.md" not in prompt
