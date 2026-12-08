"""转录区输出边距。"""

_output_pad = 1


def get_output_pad() -> int:
    return _output_pad


def set_output_pad(pad: int) -> None:
    global _output_pad
    _output_pad = min(2, max(0, int(pad)))
