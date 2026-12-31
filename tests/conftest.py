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


@pytest.fixture
def scan_work(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Count characters passed to the stream secret and PII scanners."""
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
    return work
