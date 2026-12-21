"""Tail-window state for streaming output checks.

Each chunk scans a bounded tail: the new chunk plus ``STREAM_OVERLAP``
characters already seen. A pattern that straddles the chunk boundary is
inside that window when it is no longer than the overlap. The overlap
grows to the longest configured keyword. When the source ends, the
pipeline runs the ordinary full-text output checks once.

``detect`` yields every chunk as it arrives. ``holdback`` keeps the
overlap tail unreleased until the next chunk or the end of the stream,
and it scans that tail before releasing it.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from llm_guardrails.output_validator import ValidationIssue, ValidationResult, ValidationRules

STREAM_OVERLAP = 256
STREAM_MODES = frozenset({"detect", "holdback"})

# Same phrases as the Rust hallucination scorer. A stream test checks the
# final score against ``OutputValidator`` so the two lists cannot drift.
HEDGE_PHRASES = (
    "I think",
    "I believe",
    "I'm not sure",
    "I am not sure",
    "it is possible that",
    "it might be",
    "probably",
    "perhaps",
    "maybe",
    "as far as I know",
    "to the best of my knowledge",
    "I cannot confirm",
    "I don't have access",
    "I do not have access",
    "reportedly",
    "allegedly",
    "it seems",
    "it appears",
)


@dataclass
class StreamMemory:
    """Keyword and hedge hits already seen in a tail window."""

    required: set[str] = field(default_factory=set)
    blocked: set[str] = field(default_factory=set)
    hedges: set[str] = field(default_factory=set)
    byte_length: int = 0


def require_stream_mode(mode: str) -> str:
    """Return ``mode`` when it is ``detect`` or ``holdback``."""
    if mode not in STREAM_MODES:
        raise ValueError(f"stream mode must be 'detect' or 'holdback', not {mode!r}")
    return mode


def overlap_for(rules: ValidationRules | None) -> int:
    """Overlap wide enough for the builtin phrases and the configured keywords."""
    longest = STREAM_OVERLAP
    if rules is None:
        return longest
    for keywords in (rules.required_keywords, rules.blocked_keywords):
        if keywords:
            longest = max(longest, max(len(keyword) for keyword in keywords))
    return longest


def tail_window(text: str, chunk: str, overlap: int) -> str:
    """Return the new chunk plus up to ``overlap`` characters before it."""
    keep = overlap + len(chunk)
    if len(text) <= keep:
        return text
    return text[-keep:]


def note_window(memory: StreamMemory, window: str, rules: ValidationRules | None) -> None:
    """Record keyword and hedge hits that appear in ``window``."""
    lowered = window.lower()
    active = rules if rules is not None else ValidationRules()
    if active.check_hallucination:
        for phrase in HEDGE_PHRASES:
            if phrase.lower() in lowered:
                memory.hedges.add(phrase)
    for keyword in active.required_keywords or []:
        if keyword.lower() in lowered:
            memory.required.add(keyword)
    for keyword in active.blocked_keywords or []:
        if keyword.lower() in lowered:
            memory.blocked.add(keyword)


def window_validation(memory: StreamMemory, rules: ValidationRules | None) -> ValidationResult:
    """Build validation for the text so far from hits remembered in tail windows.

    ``max_length`` uses ``memory.byte_length``, the UTF-8 length accumulated
    one chunk at a time. JSON schema is left to the end-of-stream full check.
    """
    active = rules if rules is not None else ValidationRules()
    issues: list[ValidationIssue] = []
    byte_length = memory.byte_length
    if active.max_length is not None and byte_length > active.max_length:
        issues.append(
            ValidationIssue(
                rule="max_length",
                message=(f"Output length ({byte_length}) exceeds maximum ({active.max_length})"),
            )
        )
    score = 0.0
    if active.check_hallucination:
        score = min(len(memory.hedges) / 5.0, 1.0)
        score = round(score, 4)
        if score >= active.hallucination_threshold:
            issues.append(
                ValidationIssue(
                    rule="hallucination",
                    message=(f"High hedging-language score ({score:.2f}), possible hallucination"),
                    severity="warning",
                )
            )
    for keyword in active.required_keywords or []:
        if keyword not in memory.required:
            issues.append(
                ValidationIssue(
                    rule="required_keyword",
                    message=f"Required keyword missing: '{keyword}'",
                )
            )
    for keyword in active.blocked_keywords or []:
        if keyword in memory.blocked:
            issues.append(
                ValidationIssue(
                    rule="blocked_keyword",
                    message=f"Blocked keyword found: '{keyword}'",
                )
            )
    valid = not any(issue.severity == "error" for issue in issues)
    return ValidationResult(is_valid=valid, issues=issues, hallucination_score=score)
