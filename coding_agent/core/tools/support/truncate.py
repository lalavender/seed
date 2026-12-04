"""按行数或字节数截断工具输出。

实现只有一份，在 ``agent.harness.utils.truncate``；本模块是 coding_agent
对外保留的导入路径，只重导出工具层实际使用的名字。
"""

from agent.harness.utils.truncate import DEFAULT_MAX_BYTES as DEFAULT_MAX_BYTES
from agent.harness.utils.truncate import DEFAULT_MAX_LINES as DEFAULT_MAX_LINES
from agent.harness.utils.truncate import GREP_MAX_LINE_LENGTH as GREP_MAX_LINE_LENGTH
from agent.harness.utils.truncate import TruncationOptions as TruncationOptions
from agent.harness.utils.truncate import TruncationResult as TruncationResult
from agent.harness.utils.truncate import format_size as format_size
from agent.harness.utils.truncate import truncate_head as truncate_head
from agent.harness.utils.truncate import truncate_line as truncate_line
from agent.harness.utils.truncate import truncate_tail as truncate_tail
