"""coding_agent.utils.serialization 的测试。"""

from coding_agent.utils.serialization import parse_frontmatter, strip_frontmatter


class TestFrontmatter:
    def test_parses_mapping_and_body(self) -> None:
        parsed = parse_frontmatter("---\nname: x\ndescription: 描述\n---\n正文")
        assert parsed.frontmatter == {"name": "x", "description": "描述"}
        assert parsed.body == "正文"

    def test_without_frontmatter_returns_whole_content(self) -> None:
        parsed = parse_frontmatter("# 标题\n")
        assert parsed.frontmatter == {}
        assert parsed.body == "# 标题\n"

    def test_unclosed_frontmatter_returns_whole_content(self) -> None:
        parsed = parse_frontmatter("---\nname: x\n")
        assert parsed.frontmatter == {}
        assert parsed.body == "---\nname: x\n"

    def test_broken_yaml_keeps_body(self) -> None:
        # 坏 YAML 只降级元数据：正文仍返回，资源不会因为一行坏 YAML 消失。
        parsed = parse_frontmatter("---\nname: [unclosed\n---\n正文")
        assert parsed.frontmatter == {}
        assert parsed.body == "正文"

    def test_non_mapping_document_degrades_to_empty(self) -> None:
        assert parse_frontmatter("---\n- a\n- b\n---\n").frontmatter == {}

    def test_strip_frontmatter(self) -> None:
        assert strip_frontmatter("---\nname: x\n---\n正文") == "正文"
