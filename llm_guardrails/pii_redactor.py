"""PII / PHI redaction with reversible placeholder mapping.

Thin Python wrapper around the Rust ``_core`` implementation for
high-performance regex-based PII detection.
"""

from __future__ import annotations

from pathlib import Path

from llm_guardrails._core import (
    pii_redact,
    pii_redact_batch,
    pii_regex_spans,
    pii_restore,
    pii_restore_batch,
)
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
    is ``0000`` is left alone. A dashless nine-digit SSN is redacted only
    next to ``SSN`` or ``social security``. A name or date of birth is
    redacted only when a context word such as ``name``, ``born``, ``DOB``,
    ``Dr.``, or ``Ms.`` sits next to it. ``Jane Doe called`` is not
    redacted. Names may use Latin letters such as ``José García``. Phones
    include ``+353`` and ``+44``. Irish IBANs must pass the mod-97 check.
    IPv6 addresses are redacted. A bare 10-digit number that starts with
    ``0`` or ``1`` is not treated as a US phone. Repeated values reuse one
    placeholder. There is no switch that restores the old match of every
    title-case pair or every date.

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
        for ``restore``. The same value reuses one placeholder.
        """
        return self._redact(text, None)

    def _redact(
        self, text: str, existing_mapping: dict[str, str] | None
    ) -> tuple[str, dict[str, str]]:
        """Redact ``text``, reusing placeholders from ``existing_mapping``."""
        if self._stage is None:
            return pii_redact(text, self._allow_entities, self._deny_entities, existing_mapping)
        return _redact_with_names(
            text,
            self._allow_entities,
            self._deny_entities,
            self._stage,
            existing_mapping,
        )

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
        """Re-insert original PII values from *mapping* into *text*.

        Restoration is a single pass. A restored value is not scanned again.
        Placeholders inside URLs, scheme-less links, Markdown links or images,
        and HTML attributes stay unrestored. Plain prose placeholders restore.
        """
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


def _overlaps(start: int, end: int, spans: list[tuple[int, int, str, str]]) -> bool:
    return any(not (end <= left or start >= right) for left, right, _label, _text in spans)


def regex_spans(
    text: str,
    allow: tuple[str, ...] | None = None,
    deny: tuple[str, ...] | None = None,
) -> list[tuple[int, int, str, str]]:
    """Return accepted regex spans as ``(start, end, label, text)``.

    Indices are Python ``str`` character offsets. Detection stays in the
    Rust core so the regex-only and ONNX paths share one pattern set.
    """
    return pii_regex_spans(text, allow, deny)


def _placeholder_label_ok(label: str) -> bool:
    return (
        bool(label)
        and label.isascii()
        and not any(char in "<>" or char.isspace() for char in label)
    )


def _placeholder_index(placeholder: str) -> tuple[str, int] | None:
    if not (placeholder.startswith("<<") and placeholder.endswith(">>")):
        return None
    inner = placeholder[2:-2]
    label, separator, number = inner.rpartition("_")
    if not separator or not _placeholder_label_ok(label):
        return None
    if not number or not number.isascii() or not number.isdigit():
        return None
    return label, int(number)


def _seed_maps(
    existing: dict[str, str] | None,
) -> tuple[dict[str, str], dict[str, str], dict[str, int]]:
    mapping = dict(existing or {})
    reverse = {value: placeholder for placeholder, value in mapping.items()}
    counters: dict[str, int] = {}
    for placeholder in mapping:
        parsed = _placeholder_index(placeholder)
        if parsed is None:
            continue
        label, index = parsed
        counters[label] = max(counters.get(label, 0), index)
    return mapping, reverse, counters


def _placeholder_end_at(text: str, start: int) -> int | None:
    """Return the end of a ``<<LABEL_N>>`` token at ``start``, if one opens there."""
    if start + 1 >= len(text) or text[start] != "<" or text[start + 1] != "<":
        return None
    if start + 2 < len(text) and text[start + 2] == "<":
        return None
    cursor = start + 2
    while cursor < len(text):
        char = text[cursor]
        if char == ">":
            if cursor + 1 < len(text) and text[cursor + 1] == ">":
                end = cursor + 2
                if _placeholder_index(text[start:end]) is None:
                    return None
                return end
            return None
        if not char.isascii() or char in "<>" or char.isspace():
            return None
        cursor += 1
    return None


def _literal_placeholders(text: str) -> set[str]:
    """Return every ``<<LABEL_N>>`` token that restore would scan in ``text``."""
    reserved: set[str] = set()
    cursor = 0
    while True:
        start = text.find("<<", cursor)
        if start < 0:
            return reserved
        end = _placeholder_end_at(text, start)
        if end is None:
            cursor = start + 1
            continue
        reserved.add(text[start:end])
        cursor = end


def _placeholder_for(
    label: str,
    matched: str,
    reverse: dict[str, str],
    counters: dict[str, int],
    reserved: set[str],
) -> str:
    found = reverse.get(matched)
    if found is not None:
        return found
    while True:
        counters[label] = counters.get(label, 0) + 1
        placeholder = f"<<{label}_{counters[label]}>>"
        if placeholder not in reserved:
            reserved.add(placeholder)
            reverse[matched] = placeholder
            return placeholder


def _redact_with_names(
    text: str,
    allow: tuple[str, ...] | None,
    deny: tuple[str, ...] | None,
    stage: object,
    existing_mapping: dict[str, str] | None = None,
) -> tuple[str, dict[str, str]]:
    regex_only = regex_spans(text, allow, deny)
    spans = list(regex_only)
    if _label_enabled("NAME", allow, deny):
        person_spans = stage.person_spans(text)  # type: ignore[attr-defined]
        for start, end, matched in person_spans:
            if _overlaps(start, end, spans):
                continue
            spans.append((start, end, "NAME", matched))
    mapping, reverse, counters = _seed_maps(existing_mapping)
    reserved = _literal_placeholders(text)
    reserved.update(mapping)
    numbered: list[tuple[int, int, str]] = []
    for start, end, label, matched in regex_only:
        placeholder = _placeholder_for(label, matched, reverse, counters, reserved)
        mapping[placeholder] = matched
        numbered.append((start, end, placeholder))
    ner_names = [span for span in spans if span not in regex_only]
    ner_names.sort(key=lambda item: (item[0], item[1]))
    for start, end, _label, matched in ner_names:
        placeholder = _placeholder_for("NAME", matched, reverse, counters, reserved)
        mapping[placeholder] = matched
        numbered.append((start, end, placeholder))
    result = text
    for start, end, placeholder in sorted(numbered, key=lambda item: item[0], reverse=True):
        result = result[:start] + placeholder + result[end:]
    return result, mapping
