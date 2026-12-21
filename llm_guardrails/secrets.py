"""Secret scanning. Detection stays in the Rust core."""

from __future__ import annotations

from llm_guardrails._core import secrets_redact, secrets_scan
from llm_guardrails._threads import run_blocking


def scan_secrets(text: str) -> list[tuple[int, int, str, str]]:
    """Return secret spans as ``(start, end, label, text)``.

    Offsets are UTF-8 byte offsets from the Rust core.
    """
    return secrets_scan(text)


def redact_secrets(text: str) -> tuple[str, dict[str, str]]:
    """Replace each secret with ``<<LABEL_N>>`` and return the map."""
    return secrets_redact(text)


async def redact_secrets_async(text: str) -> tuple[str, dict[str, str]]:
    """Async ``redact_secrets``. The result matches the sync call."""
    return await run_blocking(redact_secrets, text)
