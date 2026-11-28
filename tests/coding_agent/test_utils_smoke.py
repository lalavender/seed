"""Minimal checks for the already-ported coding_agent utilities."""

import json
import os
import tempfile

from coding_agent.utils.ansi import strip_ansi
from coding_agent.utils.changelog import compare_versions, parse_changelog
from coding_agent.utils.html import decode_html_entity_at
from coding_agent.utils.json import strip_json_comments
from coding_agent.utils.mime import detect_supported_image_mime_type
from coding_agent.utils.paths import get_cwd_relative_path, normalize_path, resolve_path
from coding_agent.utils.syntax_highlight import highlight, render_highlighted_html
from coding_agent.utils.version_check import compare_package_versions


def test_strip_ansi() -> None:
    assert strip_ansi("\x1b[31mred\x1b[0m") == "red"
    assert strip_ansi("plain") == "plain"


def test_strip_json_comments() -> None:
    stripped = strip_json_comments('{\n  // note\n  "a": [1, 2,],\n}')
    assert json.loads(stripped) == {"a": [1, 2]}


def test_paths_roundtrip() -> None:
    assert normalize_path("~/x").endswith("x")
    assert normalize_path(" @/tmp/x", {"stripAtPrefix": True, "trim": True}) == "/tmp/x"
    assert get_cwd_relative_path("/tmp/a/b", "/tmp/a") == os.path.join("b")
    assert get_cwd_relative_path("/tmp/other", "/tmp/a") is None
    assert resolve_path("b", "/tmp/a") == "/tmp/a/b"


def test_mime_sniff() -> None:
    assert (
        detect_supported_image_mime_type(b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR")
        == "image/png"
    )
    assert detect_supported_image_mime_type(b"GIF89a") == "image/gif"
    assert detect_supported_image_mime_type(b"not an image") is None


def test_html_entity() -> None:
    decoded = decode_html_entity_at("&amp; rest", 0)
    assert decoded is not None and decoded.text == "&" and decoded.length == 5


def test_version_compare() -> None:
    assert compare_package_versions("1.2.3", "1.2.0") == 1
    assert compare_package_versions("1.2.0", "1.2.0") == 0
    assert compare_package_versions("1.2.0-beta", "1.2.0") == -1
    assert compare_package_versions("nope", "1.2.0") is None


def test_syntax_highlight_theme() -> None:
    theme = {"keyword": lambda s: f"<K>{s}</K>", "string": lambda s: f"<S>{s}</S>"}
    assert "keyword" not in highlight(
        "const x = 1", {"language": "javascript", "theme": theme}
    )
    assert "<K>const</K>" in highlight(
        "const x = 1", {"language": "javascript", "theme": theme}
    )
    assert (
        render_highlighted_html('<span class="hljs-keyword">if</span>', theme)
        == "<K>if</K>"
    )


def test_changelog_parse() -> None:
    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as file:
        file.write("## [1.2.0] - now\n\n- thing\n\n## 1.1.0\n- old\n")
        path = file.name
    try:
        entries = parse_changelog(path)
    finally:
        os.unlink(path)
    assert len(entries) == 2
    assert compare_versions(entries[0], entries[1]) == 1
