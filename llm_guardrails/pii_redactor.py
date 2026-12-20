"""PII / PHI redaction with reversible placeholder mapping.

Thin Python wrapper around the Rust ``_core`` implementation for
high-performance regex-based PII detection.
"""

from __future__ import annotations

import re
from pathlib import Path

from llm_guardrails._core import pii_redact, pii_redact_batch, pii_restore, pii_restore_batch
from llm_guardrails._threads import run_blocking

_PII_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("SSN", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
    ("CREDIT_CARD", re.compile(r"\b(?:\d[ -]*?){13,19}\b")),
    ("EMAIL", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    ("PHONE", re.compile(r"(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}\b")),
    (
        "IP_ADDRESS",
        re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\b"),
    ),
    ("DATE_OF_BIRTH", re.compile(r"\b\d{1,2}[/\-]\d{1,2}[/\-]\d{2,4}\b")),
    ("NAME", re.compile(r"\b[A-Z][a-z]{1,}\s[A-Z][a-z]{1,}\b")),
)
_NAME_CONTEXT = re.compile(
    r"(?i:\b(?:name|named|patient|mr|mrs|miss)\b)|(?i:\b(?:ms|dr))\.(?:\s|$)|(?i:\b(?:ms|dr))\s+[A-Z]"
)
_DOB_CONTEXT = re.compile(r"(?i)\b(?:born|birth|dob|d\.o\.b)\b")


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

    For example::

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
        *,
        use_ml: bool = False,
        model_path: str | Path | None = None,
    ) -> None:
        """Keep the allow and deny labels. Both are read-only after this call."""
        # Reject an empty allow list and unknown labels before any text is kept.
        pii_redact("", allow_entities, deny_entities)
        if not isinstance(use_ml, bool):
            raise TypeError(f"use_ml must be a bool, not {type(use_ml).__name__}")
        if model_path is not None and not use_ml:
            raise ValueError("model_path requires use_ml=True")
        self._allow_entities = None if allow_entities is None else tuple(allow_entities)
        self._deny_entities = None if deny_entities is None else tuple(deny_entities)
        self.use_ml = use_ml
        self._stage = None
        if use_ml:
            from llm_guardrails.pii_ml import load_stage

            self._stage = load_stage(model_path)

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

        The first item is the input with each match replaced by
        ``<<LABEL_N>>``. The second is ``{placeholder: original_value}``
        for ``restore``.
        """
        if self._stage is None:
            return pii_redact(text, self._allow_entities, self._deny_entities)
        return _redact_with_names(text, self._allow_entities, self._deny_entities, self._stage)

    async def redact_async(self, text: str) -> tuple[str, dict[str, str]]:
        """Async ``redact``. The result matches the sync call."""
        return await run_blocking(self.redact, text)

    def redact_batch(self, texts: list[str]) -> list[tuple[str, dict[str, str]]]:
        """Redact each text, in order, in one core call."""
        if self._stage is None:
            return pii_redact_batch(texts, self._allow_entities, self._deny_entities)
        return [self.redact(text) for text in texts]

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


def _label_enabled(
    label: str,
    allow: tuple[str, ...] | None,
    deny: tuple[str, ...] | None,
) -> bool:
    denied = {item.strip().upper() for item in deny or ()}
    if label in denied:
        return False
    if allow is None:
        return True
    return label in {item.strip().upper() for item in allow}


def _luhn_valid(value: str) -> bool:
    digits = [int(char) for char in value if char.isdigit()]
    if not 13 <= len(digits) <= 19:
        return False
    total = 0
    for index, digit in enumerate(reversed(digits)):
        if index % 2 == 1:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return total % 10 == 0


def _ssn_valid(value: str) -> bool:
    parts = value.split("-")
    if len(parts) != 3:
        return False
    area, group, serial = parts
    return not (area in {"000", "666"} or area.startswith("9") or group == "00" or serial == "0000")


def _has_context(text: str, start: int, end: int, pattern: re.Pattern[str]) -> bool:
    before = text[max(0, start - 80) : start]
    after = text[end : min(len(text), end + 24)]
    return pattern.search(before) is not None or pattern.search(after) is not None


def _overlaps(start: int, end: int, spans: list[tuple[int, int, str, str]]) -> bool:
    return any(not (end <= left or start >= right) for left, right, _label, _text in spans)


def regex_spans(
    text: str,
    allow: tuple[str, ...] | None = None,
    deny: tuple[str, ...] | None = None,
) -> list[tuple[int, int, str, str]]:
    """Return accepted regex spans as ``(start, end, label, text)``.

    A later label does not take a span that overlaps an earlier accepted one.
    That matches the Rust redactor, which replaces each label before the next
    pattern runs.
    """
    spans: list[tuple[int, int, str, str]] = []
    for label, pattern in _PII_PATTERNS:
        if not _label_enabled(label, allow, deny):
            continue
        for found in pattern.finditer(text):
            start, end = found.start(), found.end()
            matched = found.group()
            if matched.startswith("<<") and matched.endswith(">>"):
                continue
            if _overlaps(start, end, spans):
                continue
            if label == "CREDIT_CARD" and not _luhn_valid(matched):
                continue
            if label == "SSN" and not _ssn_valid(matched):
                continue
            if label == "PHONE" and (
                (start > 0 and text[start - 1].isdigit())
                or (end < len(text) and text[end].isdigit())
            ):
                continue
            if label == "NAME" and not _has_context(text, start, end, _NAME_CONTEXT):
                continue
            if label == "DATE_OF_BIRTH" and not _has_context(text, start, end, _DOB_CONTEXT):
                continue
            spans.append((start, end, label, matched))
    return spans


def _redact_with_names(
    text: str,
    allow: tuple[str, ...] | None,
    deny: tuple[str, ...] | None,
    stage: object,
) -> tuple[str, dict[str, str]]:
    regex_only = regex_spans(text, allow, deny)
    spans = list(regex_only)
    if _label_enabled("NAME", allow, deny):
        person_spans = stage.person_spans(text)  # type: ignore[attr-defined]
        for start, end, matched in person_spans:
            if _overlaps(start, end, spans):
                continue
            spans.append((start, end, "NAME", matched))
    counters: dict[str, int] = {}
    mapping: dict[str, str] = {}
    numbered: list[tuple[int, int, str]] = []
    for label, _pattern in _PII_PATTERNS:
        for start, end, span_label, matched in regex_only:
            if span_label != label:
                continue
            counters[label] = counters.get(label, 0) + 1
            placeholder = f"<<{label}_{counters[label]}>>"
            mapping[placeholder] = matched
            numbered.append((start, end, placeholder))
    name_count = counters.get("NAME", 0)
    ner_names = [span for span in spans if span not in regex_only]
    ner_names.sort(key=lambda item: (item[0], item[1]))
    for start, end, _label, matched in ner_names:
        name_count += 1
        placeholder = f"<<NAME_{name_count}>>"
        mapping[placeholder] = matched
        numbered.append((start, end, placeholder))
    result = text
    for start, end, placeholder in sorted(numbered, key=lambda item: item[0], reverse=True):
        result = result[:start] + placeholder + result[end:]
    return result, mapping
