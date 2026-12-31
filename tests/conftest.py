"""Property-test budget. CI derandomizes Hypothesis."""

from __future__ import annotations

import os
from datetime import timedelta

import pytest
from hypothesis import settings

from llm_guardrails import _stream_scan

settings.register_profile(
    "bounded",
    max_examples=20,
    deadline=timedelta(milliseconds=500),
    derandomize=bool(os.environ.get("CI")),
)
settings.load_profile("bounded")


class _CountPattern:
    """Count characters a compiled pattern searches, then delegate."""

    def __init__(self, pattern: object, work: list[int]) -> None:
        self._pattern = pattern
        self._work = work

    def search(self, string: str, pos: int = 0, endpos: int | None = None):
        stop = len(string) if endpos is None else endpos
        self._work[0] += stop - pos
        if endpos is None:
            return self._pattern.search(string, pos)
        return self._pattern.search(string, pos, endpos)

    def finditer(self, string: str, pos: int = 0, endpos: int | None = None):
        stop = len(string) if endpos is None else endpos
        self._work[0] += stop - pos
        if endpos is None:
            return self._pattern.finditer(string, pos)
        return self._pattern.finditer(string, pos, endpos)

    def __getattr__(self, name: str):
        return getattr(self._pattern, name)


@pytest.fixture
def scan_work(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Count stream scan characters, including private-key hold searches."""
    work = [0]
    original_secrets = _stream_scan.scan_secrets
    original_pii = _stream_scan.regex_spans

    def record_secrets(window: str) -> list[tuple[int, int, str, str]]:
        work[0] += len(window)
        return original_secrets(window)

    def record_pii(
        window: str,
        allow: tuple[str, ...] | None = None,
        deny: tuple[str, ...] | None = None,
    ) -> list[tuple[int, int, str, str]]:
        work[0] += len(window)
        return original_pii(window, allow, deny)

    monkeypatch.setattr(_stream_scan, "scan_secrets", record_secrets)
    monkeypatch.setattr(_stream_scan, "regex_spans", record_pii)
    monkeypatch.setattr(
        _stream_scan, "_PRIVATE_BEGIN", _CountPattern(_stream_scan._PRIVATE_BEGIN, work)
    )
    monkeypatch.setattr(
        _stream_scan, "_PRIVATE_END", _CountPattern(_stream_scan._PRIVATE_END, work)
    )
    return work
