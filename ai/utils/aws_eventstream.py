"""AWS EventStream 解码。"""

import json
import zlib
from collections.abc import AsyncIterator
from typing import Any, TypedDict

_PRELUDE_LENGTH = 12
_TRAILER_LENGTH = 4
_MIN_MESSAGE_LENGTH = _PRELUDE_LENGTH + _TRAILER_LENGTH

_HEADER_TYPE_BOOL_TRUE = 0
_HEADER_TYPE_BOOL_FALSE = 1
_HEADER_TYPE_BYTE = 2
_HEADER_TYPE_SHORT = 3
_HEADER_TYPE_INTEGER = 4
_HEADER_TYPE_LONG = 5
_HEADER_TYPE_BYTE_ARRAY = 6
_HEADER_TYPE_STRING = 7
_HEADER_TYPE_TIMESTAMP = 8
_HEADER_TYPE_UUID = 9


class EventStreamMessage(TypedDict):
    headers: dict[str, Any]
    payload: dict[str, Any]


def _read_headers(data: bytes) -> dict[str, Any]:
    headers: dict[str, Any] = {}
    offset = 0
    while offset < len(data):
        name_length = data[offset]
        offset += 1
        name = data[offset : offset + name_length].decode("utf-8")
        offset += name_length
        value_type = data[offset]
        offset += 1
        if value_type == _HEADER_TYPE_BOOL_TRUE:
            headers[name] = True
        elif value_type == _HEADER_TYPE_BOOL_FALSE:
            headers[name] = False
        elif value_type == _HEADER_TYPE_BYTE:
            headers[name] = int.from_bytes(
                data[offset : offset + 1], "big", signed=True
            )
            offset += 1
        elif value_type == _HEADER_TYPE_SHORT:
            headers[name] = int.from_bytes(
                data[offset : offset + 2], "big", signed=True
            )
            offset += 2
        elif value_type == _HEADER_TYPE_INTEGER:
            headers[name] = int.from_bytes(
                data[offset : offset + 4], "big", signed=True
            )
            offset += 4
        elif value_type == _HEADER_TYPE_LONG:
            headers[name] = int.from_bytes(
                data[offset : offset + 8], "big", signed=True
            )
            offset += 8
        elif value_type == _HEADER_TYPE_BYTE_ARRAY:
            length = int.from_bytes(data[offset : offset + 2], "big")
            offset += 2
            headers[name] = data[offset : offset + length]
            offset += length
        elif value_type == _HEADER_TYPE_STRING:
            length = int.from_bytes(data[offset : offset + 2], "big")
            offset += 2
            headers[name] = data[offset : offset + length].decode("utf-8")
            offset += length
        elif value_type == _HEADER_TYPE_TIMESTAMP:
            headers[name] = int.from_bytes(
                data[offset : offset + 8], "big", signed=True
            )
            offset += 8
        elif value_type == _HEADER_TYPE_UUID:
            headers[name] = data[offset : offset + 16].hex()
            offset += 16
        else:
            raise ValueError(f"Unsupported event stream header type: {value_type}")
    return headers


class EventStreamDecoder:
    """Incrementally decodes event-stream frames from arbitrary byte chunks."""

    def __init__(self) -> None:
        self._buffer = bytearray()

    def feed(self, data: bytes) -> list[EventStreamMessage]:
        self._buffer.extend(data)
        messages: list[EventStreamMessage] = []
        while (message := self._next_message()) is not None:
            messages.append(message)
        return messages

    def _next_message(self) -> EventStreamMessage | None:
        if len(self._buffer) < 4:
            return None
        total_length = int.from_bytes(self._buffer[0:4], "big")
        if total_length < _MIN_MESSAGE_LENGTH:
            raise ValueError(f"Invalid event stream message length: {total_length}")
        if len(self._buffer) < total_length:
            return None

        message = bytes(self._buffer[:total_length])
        del self._buffer[:total_length]

        headers_length = int.from_bytes(message[4:8], "big")
        prelude_crc = int.from_bytes(message[8:_PRELUDE_LENGTH], "big")
        if zlib.crc32(message[0:8]) != prelude_crc:
            raise ValueError("Invalid event stream prelude checksum")
        message_crc = int.from_bytes(message[-_TRAILER_LENGTH:], "big")
        if zlib.crc32(message[:-_TRAILER_LENGTH]) != message_crc:
            raise ValueError("Invalid event stream message checksum")

        headers_start = _PRELUDE_LENGTH
        headers_end = headers_start + headers_length
        if headers_end > len(message) - _TRAILER_LENGTH:
            raise ValueError("Invalid event stream headers length")
        headers = _read_headers(message[headers_start:headers_end])
        payload_bytes = message[headers_end:-_TRAILER_LENGTH]
        payload = json.loads(payload_bytes) if payload_bytes else {}
        if not isinstance(payload, dict):
            raise TypeError("Invalid event stream payload")
        return EventStreamMessage(headers=headers, payload=payload)


async def decode_event_stream(
    chunks: AsyncIterator[bytes],
) -> AsyncIterator[dict[str, Any]]:
    """Yield the JSON payload of every event-stream message in ``chunks``."""
    decoder = EventStreamDecoder()
    async for chunk in chunks:
        for message in decoder.feed(chunk):
            yield message["payload"]
