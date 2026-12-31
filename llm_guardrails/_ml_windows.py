"""Token windows for the optional ONNX stages.

``tokenizers`` 1.0 ``Truncation`` has no ``stride`` and ``Encoding`` has no
``overflowing`` list. Windows are cut from the tokenizer's own untruncated
token ids, then each window is wrapped again with ``[CLS]`` and ``[SEP]``.
The cut is in token space, so original-string character offsets from
``align_tokens`` stay attached to the same tokens. Callers batch at most
``WINDOW_BATCH`` windows and refuse more than ``MAX_WINDOWS``.
"""

from __future__ import annotations

from typing import TypeVar

MAX_LENGTH = 512
WINDOW_STRIDE = 128
WINDOW_BATCH = 4
MAX_WINDOWS = 32


def content_windows(
    count: int,
    *,
    max_length: int = MAX_LENGTH,
    stride: int = WINDOW_STRIDE,
    max_windows: int = MAX_WINDOWS,
) -> list[tuple[int, int]]:
    """Return ``[start, end)`` content-token windows, overlapping by ``stride``.

    ``max_length`` includes the two special tokens added around each window.
    """
    if count < 0:
        raise ValueError("token count must be >= 0")
    room = max_length - 2
    if room <= 0:
        raise ValueError("max_length must leave room for [CLS] and [SEP]")
    if stride < 0 or stride >= room:
        raise ValueError("stride must be smaller than the content window")
    if count <= room:
        return [(0, count)]
    step = room - stride
    windows: list[tuple[int, int]] = []
    start = 0
    while start < count:
        if len(windows) >= max_windows:
            raise RuntimeError(
                f"input needs more than {max_windows} ONNX windows of {max_length} tokens"
            )
        end = min(start + room, count)
        windows.append((start, end))
        if end == count:
            break
        start += step
    return windows


T = TypeVar("T")


def batched(items: list[T], size: int) -> list[list[T]]:
    """Split ``items`` into groups of at most ``size``."""
    if size < 1:
        raise ValueError("batch size must be >= 1")
    return [items[index : index + size] for index in range(0, len(items), size)]
