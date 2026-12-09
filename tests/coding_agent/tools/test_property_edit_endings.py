"""edit 只改命中行，未命中行的换行字节必须保持不变。"""

import asyncio
import tempfile
from pathlib import Path

from hypothesis import assume, given, settings
from hypothesis import strategies as st

from coding_agent.core.tools.edit import create_edit_tool

ENDINGS = ["\n", "\r\n", "\r"]
LINES = ["alpha", "TOKEN", "gamma", "delta"]


@settings(max_examples=30, deadline=None)
@given(
    first=st.sampled_from(ENDINGS),
    second=st.sampled_from(ENDINGS),
    trailing=st.booleans(),
)
def test_edit_preserves_each_untouched_line_ending(
    first: str, second: str, trailing: bool
) -> None:
    """混合换行文件中，只有命中行可以被重写。"""
    assume(first != second)
    endings = [first, second, first]
    body = "".join(
        line + (endings[index] if index < len(endings) else "")
        for index, line in enumerate(LINES)
    )
    if not trailing:
        body = body.removesuffix("\r\n").removesuffix("\n").removesuffix("\r")

    with tempfile.TemporaryDirectory() as root:
        target = Path(root) / "mixed.txt"
        target.write_bytes(body.encode())
        tool = create_edit_tool(root)
        asyncio.run(
            tool.execute(
                "call-1",
                {
                    "path": "mixed.txt",
                    "edits": [{"oldText": "TOKEN", "newText": "changed"}],
                },
            )
        )
        expected = body.replace("TOKEN", "changed")
        assert target.read_bytes() == expected.encode()
