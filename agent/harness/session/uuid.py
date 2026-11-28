"""RFC 9562 UUIDv7 生成器。"""

import os

from ...utils import now_ms

last_timestamp: float = float("-inf")
sequence = 0


class Crypto:
    """随机字节来源；测试可替换它来固定 UUID。"""

    def get_random_values(self, bytes_: bytearray) -> bytearray:
        """用系统随机源填充字节数组。"""
        bytes_[:] = os.urandom(len(bytes_))
        return bytes_


crypto = Crypto()


def _random_bytes(length: int) -> bytearray:
    bytes_ = bytearray(length)
    crypto.get_random_values(bytes_)
    return bytes_


def uuidv7() -> str:
    """生成按时间单调递增的 UUIDv7。"""
    global last_timestamp, sequence

    random = _random_bytes(16)
    timestamp = now_ms()

    if timestamp > last_timestamp:
        sequence = (
            random[6] * 0x1000000 + random[7] * 0x10000 + random[8] * 0x100 + random[9]
        )
        last_timestamp = timestamp
    else:
        sequence = (sequence + 1) & 0xFFFFFFFF
        if sequence == 0:
            last_timestamp += 1

    bytes_ = bytearray(16)
    bytes_[0] = int(last_timestamp / 0x10000000000) & 0xFF
    bytes_[1] = int(last_timestamp / 0x100000000) & 0xFF
    bytes_[2] = int(last_timestamp / 0x1000000) & 0xFF
    bytes_[3] = int(last_timestamp / 0x10000) & 0xFF
    bytes_[4] = int(last_timestamp / 0x100) & 0xFF
    bytes_[5] = int(last_timestamp) & 0xFF
    bytes_[6] = 0x70 | ((sequence >> 28) & 0x0F)
    bytes_[7] = (sequence >> 20) & 0xFF
    bytes_[8] = 0x80 | ((sequence >> 14) & 0x3F)
    bytes_[9] = (sequence >> 6) & 0xFF
    bytes_[10] = ((sequence & 0x3F) << 2) | (random[10] & 0x03)
    bytes_[11] = random[11]
    bytes_[12] = random[12]
    bytes_[13] = random[13]
    bytes_[14] = random[14]
    bytes_[15] = random[15]

    return _format_uuid(bytes_)


def _format_uuid(bytes_: bytearray) -> str:
    hex_parts = [f"{byte:02x}" for byte in bytes_]
    return (
        "".join(hex_parts[0:4])
        + "-"
        + "".join(hex_parts[4:6])
        + "-"
        + "".join(hex_parts[6:8])
        + "-"
        + "".join(hex_parts[8:10])
        + "-"
        + "".join(hex_parts[10:16])
    )
