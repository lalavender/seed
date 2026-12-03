"""会话 ID：RFC 9562 UUIDv7。"""

import uuid


def uuidv7() -> str:
    """生成按时间单调递增的 UUIDv7 字符串。"""
    return str(uuid.uuid7())
