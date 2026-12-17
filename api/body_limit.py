"""Reject oversized HTTP bodies before the application reads them.

This is plain ASGI. It does not write Starlette's private request body.
Replay state is the body bytes, capped at ``max_bytes``. Empty chunks are
not stored, so they cannot grow memory on their own.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]


class LimitRequestBody:
    """Stop reading once ``max_bytes`` of request body has arrived."""

    def __init__(self, app: Callable, max_bytes: int) -> None:
        """Store the wrapped app and the body cap."""
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Reject a body over the cap, then call the wrapped app."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        declared = _content_length(scope)
        if declared is not None and declared > self.max_bytes:
            await _send_too_large(send, self.max_bytes)
            return
        buffered, too_large = await _buffer_body(receive, self.max_bytes)
        if too_large:
            await _send_too_large(send, self.max_bytes)
            return
        await self.app(scope, _replay(buffered, receive), send)


def _content_length(scope: Scope) -> int | None:
    for name, value in scope.get("headers", []):
        if name.lower() != b"content-length":
            continue
        try:
            return int(value)
        except ValueError:
            return None
    return None


async def _buffer_body(receive: Receive, max_bytes: int) -> tuple[list[Message], bool]:
    """Collect body bytes. The returned list has at most two messages."""
    received = 0
    payload = bytearray()
    while True:
        message = await receive()
        if message["type"] != "http.request":
            return [_request_message(payload), message], False
        piece = message.get("body") or b""
        received += len(piece)
        if received > max_bytes:
            return [], True
        if piece:
            payload.extend(piece)
        if not message.get("more_body", False):
            return [_request_message(payload)], False


def _request_message(payload: bytearray) -> Message:
    return {"type": "http.request", "body": bytes(payload), "more_body": False}


def _replay(buffered: list[Message], receive: Receive) -> Receive:
    index = 0

    async def replay() -> Message:
        nonlocal index
        if index < len(buffered):
            message = buffered[index]
            index += 1
            return message
        return await receive()

    return replay


async def _send_too_large(send: Send, max_bytes: int) -> None:
    payload = json.dumps({"detail": f"Request body exceeds {max_bytes} bytes."}).encode()
    await send(
        {
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(payload)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": payload, "more_body": False})
