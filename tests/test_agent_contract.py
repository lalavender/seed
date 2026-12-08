"""面向智能体的文本必须与仓库事实一致。

失效引用（指向已删除文件的路径、已经不存在的命令）会让读取指令的智能体走空，
而且不会触发任何代码报错。这类腐化只能靠检查发现：这里把「文本声明的仓库路径必须存在」
和「技能的 name 必须等于其目录名」变成断言。
"""

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# 常驻或半常驻智能体上下文的文本：根指令、入口 README、项目技能。
AGENT_FACING_TEXT = sorted(
    {
        REPO_ROOT / "AGENTS.md",
        REPO_ROOT / "README.md",
        *REPO_ROOT.glob(".seed/skills/*/SKILL.md"),
        *REPO_ROOT.glob(".agents/skills/*/SKILL.md"),
    }
)

_INLINE_CODE = re.compile(r"`([^`\n]+)`")
_MARKDOWN_LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
_LINK_SUFFIXES = (
    ".md",
    ".py",
    ".json",
    ".toml",
    ".yml",
    ".sh",
    ".html",
    ".png",
    ".svg",
    ".txt",
)
# 构建产物与依赖目录里的 markdown 不参与检查。
_SKIP_PARTS = {".venv", "node_modules", ".git", "build", "resources", ".uv-cache"}
# 只检查仓库内的一级目录前缀，跳过 URL、绝对路径和构建产物路径。
_REPO_PATH = re.compile(
    r"^(?:ai|agent|coding_agent|ui|tests|example|scripts|docs|plugins|tools|\.seed|\.agents)/"
    r"[A-Za-z0-9_./-]+$"
)
# 占位符、通配符和省略号不是可验证路径。
_NOT_A_PATH = re.compile(r"[<>{}$*?…]")


def referenced_repo_paths(text: str) -> set[str]:
    """返回文本中用行内代码写出的仓库相对路径。"""
    paths: set[str] = set()
    for token in _INLINE_CODE.findall(text):
        token = token.rstrip(".,;:、，。")
        if _NOT_A_PATH.search(token) or not _REPO_PATH.match(token):
            continue
        paths.add(token)
    return paths


def test_referenced_repo_paths_exist() -> None:
    """指令里写出的每个仓库路径都必须存在，否则智能体会照着失效路径行动。"""
    # GitHub 发布快照按约定不含 docs/，此时跳过 docs 路径；完整仓库仍严格检查。
    docs_absent = not (REPO_ROOT / "docs").is_dir()
    missing: list[str] = []
    for document in AGENT_FACING_TEXT:
        if not document.is_file():
            continue
        relative = document.relative_to(REPO_ROOT)
        for token in sorted(
            referenced_repo_paths(document.read_text(encoding="utf-8"))
        ):
            if docs_absent and token.startswith("docs/"):
                continue
            if not (REPO_ROOT / token).exists():
                missing.append(f"{relative}: {token}")
    assert not missing, "指令引用了不存在的路径：\n" + "\n".join(missing)


def test_skill_name_matches_directory() -> None:
    """技能的注册名来自 SKILL.md 的 frontmatter，必须与目录名一致。"""
    problems: list[str] = []
    for skill in REPO_ROOT.glob(".seed/skills/*/SKILL.md"):
        text = skill.read_text(encoding="utf-8")
        header = text.split("---", 2)[1] if text.startswith("---") else ""
        match = re.search(r"^name:\s*(\S+)\s*$", header, re.MULTILINE)
        description = re.search(r"^description:\s*(\S.*)$", header, re.MULTILINE)
        if match is None or match.group(1) != skill.parent.name:
            problems.append(
                f"{skill.relative_to(REPO_ROOT)}: name 缺失或与目录名不一致"
            )
        if description is None:
            problems.append(f"{skill.relative_to(REPO_ROOT)}: description 缺失")
    assert not problems, "\n".join(problems)


def test_markdown_relative_links_resolve() -> None:
    """文档里的相对链接必须能打开：行号会漂移，但指向不存在的文件是硬错误。"""
    broken: list[str] = []
    for document in sorted(REPO_ROOT.rglob("*.md")):
        if _SKIP_PARTS & set(document.parts):
            continue
        text = document.read_text(encoding="utf-8", errors="replace")
        for target in _MARKDOWN_LINK.findall(text):
            if target.startswith(("http", "#", "mailto:")):
                continue
            path = target.split("#")[0]
            if not path.endswith(_LINK_SUFFIXES):
                continue
            if not (document.parent / path).exists():
                broken.append(f"{document.relative_to(REPO_ROOT)}: {target}")
    assert not broken, "文档链接指向不存在的文件：\n" + "\n".join(broken)
