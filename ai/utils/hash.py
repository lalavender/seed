"""哈希辅助函数。"""

_DIGITS = "0123456789abcdefghijklmnopqrstuvwxyz"


def _to_int32(value: int) -> int:
    """JS ``|0`` / ``ToInt32``."""
    value &= 0xFFFFFFFF
    return value - 0x100000000 if value & 0x80000000 else value


def _imul(a: int, b: int) -> int:
    """JS ``Math.imul``: 32-bit wrapping signed multiplication."""
    return _to_int32(((a & 0xFFFFFFFF) * (b & 0xFFFFFFFF)) & 0xFFFFFFFF)


def _unsigned(value: int) -> int:
    """JS ``>>> 0``."""
    return value & 0xFFFFFFFF


def _to_base36(value: int) -> str:
    """JS ``Number.prototype.toString(36)`` for a non-negative integer."""
    if value == 0:
        return "0"
    digits: list[str] = []
    while value > 0:
        value, remainder = divmod(value, 36)
        digits.append(_DIGITS[remainder])
    return "".join(reversed(digits))


def short_hash(string: str) -> str:
    """Fast deterministic hash to shorten long strings."""
    h1 = _to_int32(0xDEADBEEF)
    h2 = _to_int32(0x41C6CE57)
    for char in string:
        ch = ord(char)
        # JS reads UTF-16 code units; astral characters count as their surrogate pair.
        for unit in (
            [ch]
            if ch <= 0xFFFF
            else [0xD800 + ((ch - 0x10000) >> 10), 0xDC00 + ((ch - 0x10000) & 0x3FF)]
        ):
            h1 = _imul(h1 ^ unit, 2654435761)
            h2 = _imul(h2 ^ unit, 1597334677)
    h1 = _imul(h1 ^ _unsigned_shift(h1, 16), 2246822507) ^ _imul(
        h2 ^ _unsigned_shift(h2, 13), 3266489909
    )
    h2 = _imul(h2 ^ _unsigned_shift(h2, 16), 2246822507) ^ _imul(
        h1 ^ _unsigned_shift(h1, 13), 3266489909
    )
    return _to_base36(_unsigned(h2)) + _to_base36(_unsigned(h1))


def _unsigned_shift(value: int, shift: int) -> int:
    return _unsigned(value) >> shift
