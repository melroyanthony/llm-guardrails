"""PII / PHI redaction with reversible placeholder mapping.

Thin Python wrapper around the Rust ``_core`` implementation for
high-performance regex-based PII detection.
"""

from __future__ import annotations

from llm_guardrails._core import pii_redact, pii_redact_batch, pii_restore, pii_restore_batch
from llm_guardrails._threads import run_blocking


class PIIRedactor:
    """Detect and redact personally identifiable information from text.

    The redactor replaces each PII match with a deterministic placeholder
    such as ``<<EMAIL_1>>`` and returns a mapping that allows exact
    restoration later.

    ``allow_entities`` limits detection to those labels. An empty list
    raises ``ValueError`` because it would redact nothing. ``deny_entities``
    skips those labels. A denied label wins when it is also allowed.
    Both are read-only tuples after construction: assigning either one
    raises ``AttributeError``. Pass the labels to the constructor.
    A label outside the built-in set raises ``ValueError`` and names the
    unknown label. Card numbers must pass the Luhn check. An SSN whose area
    is ``000``, ``666``, or ``9xx``, whose group is ``00``, or whose serial
    is ``0000`` is left alone. A name or date of birth is redacted only when
    a context word such as ``name``, ``born``, ``DOB``, ``Dr.``, or ``Ms.``
    sits next to it. ``Jane Doe called`` is not redacted. There is no switch
    that restores the old match of every title-case pair or every date.

    Example
    -------
    >>> redactor = PIIRedactor()
    >>> redacted, mapping = redactor.redact("Call me at 555-123-4567")
    >>> redacted
    'Call me at <<PHONE_1>>'
    >>> redactor.restore(redacted, mapping)
    'Call me at 555-123-4567'
    """

    def __init__(
        self,
        allow_entities: list[str] | None = None,
        deny_entities: list[str] | None = None,
    ) -> None:
        # Reject an empty allow list and unknown labels before any text is kept.
        pii_redact("", allow_entities, deny_entities)
        self._allow_entities = None if allow_entities is None else tuple(allow_entities)
        self._deny_entities = None if deny_entities is None else tuple(deny_entities)

    @property
    def allow_entities(self) -> tuple[str, ...] | None:
        """Labels detected, or ``None`` for every built-in label.

        The tuple is fixed at construction. Assigning the property raises
        ``AttributeError``.
        """
        return self._allow_entities

    @property
    def deny_entities(self) -> tuple[str, ...] | None:
        """Labels skipped, or ``None`` when nothing is skipped.

        The tuple is fixed at construction. Assigning the property raises
        ``AttributeError``.
        """
        return self._deny_entities

    def redact(self, text: str) -> tuple[str, dict[str, str]]:
        """Replace PII tokens with placeholders.

        Returns
        -------
        redacted_text : str
            The input with all detected PII replaced by ``<<LABEL_N>>``
            placeholders.
        mapping : dict[str, str]
            ``{placeholder: original_value}`` -- pass this to ``restore``
            to recover the original text.
        """
        return pii_redact(text, self._allow_entities, self._deny_entities)

    async def redact_async(self, text: str) -> tuple[str, dict[str, str]]:
        """Async ``redact``. The result matches the sync call."""
        return await run_blocking(self.redact, text)

    def redact_batch(self, texts: list[str]) -> list[tuple[str, dict[str, str]]]:
        """Redact each text, in order, in one core call."""
        return pii_redact_batch(texts, self._allow_entities, self._deny_entities)

    async def redact_batch_async(self, texts: list[str]) -> list[tuple[str, dict[str, str]]]:
        """Async ``redact_batch``. The result matches the sync call."""
        return await run_blocking(self.redact_batch, texts)

    @staticmethod
    def restore(text: str, mapping: dict[str, str]) -> str:
        """Re-insert original PII values from *mapping* into *text*."""
        return pii_restore(text, mapping)

    @staticmethod
    async def restore_async(text: str, mapping: dict[str, str]) -> str:
        """Async ``restore``. The result matches the sync call."""
        return await run_blocking(PIIRedactor.restore, text, mapping)

    @staticmethod
    def restore_batch(texts: list[str], mappings: list[dict[str, str]]) -> list[str]:
        """Restore each text with the mapping at the same index."""
        return pii_restore_batch(texts, mappings)

    @staticmethod
    async def restore_batch_async(texts: list[str], mappings: list[dict[str, str]]) -> list[str]:
        """Async ``restore_batch``. The result matches the sync call."""
        return await run_blocking(PIIRedactor.restore_batch, texts, mappings)
