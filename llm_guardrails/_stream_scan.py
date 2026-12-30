"""Tail-window state for streaming output checks.

Each chunk scans a bounded tail: the new chunk plus ``STREAM_OVERLAP``
characters already seen. A pattern that straddles the chunk boundary is
inside that window when it is no longer than the overlap. The overlap
grows to the longest configured keyword. When the source ends, the
pipeline runs the ordinary full-text output checks once.

``detect`` yields every chunk as it arrives. ``holdback`` keeps the
overlap tail unreleased until the next chunk or the end of the stream,
and it scans that tail before releasing it.

When output redaction is on, both modes hold an unstable tail so a
secret or PII match split across chunks is not emitted raw. The scanner
reads a bounded window: released lookbehind plus the unreleased tail.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from llm_guardrails.output_validator import ValidationIssue, ValidationResult, ValidationRules
from llm_guardrails.pii_redactor import regex_spans
from llm_guardrails.secrets import scan_secrets

STREAM_OVERLAP = 256
STREAM_MODES = frozenset({"detect", "holdback"})

# Same phrases as the Rust hedging scorer. A stream test checks the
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
    redacted_text: str = ""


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
    if active.check_hedging:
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
    if active.check_hedging:
        score = min(len(memory.hedges) / 5.0, 1.0)
        score = round(score, 4)
        if score >= active.hedging_threshold:
            issues.append(
                ValidationIssue(
                    rule="hedging",
                    message=f"High hedging-language score ({score:.2f})",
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
    return ValidationResult(is_valid=valid, issues=issues, hedging_score=score)


# Lookbehind covers NAME and DATE_OF_BIRTH context. Right context is 32 chars
# so a trailing SSN, DOB, or name label can still attach.
_REDACT_LOOKBEHIND = 80
_REDACT_RIGHT_CONTEXT = 32
_TRAILING_SCAN = 80
_BARE_SSN = re.compile(r"\b\d{9}\b")
_DATE_VALUE = re.compile(r"\b\d{1,2}[/\-]\d{1,2}[/\-]\d{2,4}\b")
MAX_PRIVATE_KEY_HOLD = 65_536

# A suffix that can still grow into a match, or still change a word boundary.
_EMAIL_WORD_OPEN = re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+(?:@[A-Za-z0-9.-]*)?$")
_EMAIL_AT_OPEN = re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]*$")
_COMMON_OPEN_SUFFIXES = (
    re.compile(r"\+?[\d(][\d ().+-]*$"),
    re.compile(r"\d{1,2}(?:[/-]\d{0,2}(?:[/-]\d{0,4})?)?$"),
    re.compile(r"(?i)(?:authorization\s*:?\s*)?bearer(?:\s+[A-Za-z0-9_\-.=]*)?$"),
    re.compile(
        r"(?i)(?:api[_-]?key|secret(?:_key)?|access[_-]?token)"
        r"(?:[\"']?\s*[:=]\s*[\"']?[A-Za-z0-9_\-+/=]*)?$"
    ),
    re.compile(r"(?:AKIA|ASIA)[0-9A-Z]*$"),
    re.compile(r"(?:ghp|gho|ghu|ghs|ghr)(?:_[A-Za-z0-9]*)?$"),
    re.compile(r"github_pat_[A-Za-z0-9_]*$"),
    re.compile(r"sk-(?:ant-|proj-|svcacct-)?[A-Za-z0-9_-]*$"),
    re.compile(r"xai-[A-Za-z0-9]*$"),
    re.compile(r"(?:sk|rk)_(?:live|test)?_?[A-Za-z0-9]*$"),
    re.compile(r"xox[baprs]-?[A-Za-z0-9-]*$"),
    re.compile(r"eyJ[A-Za-z0-9_.-]*$"),
    re.compile(r"AIza[0-9A-Za-z_-]*$"),
    re.compile(r"glpat-[0-9A-Za-z_-]*$"),
    re.compile(r"hf_[A-Za-z0-9]*$"),
    re.compile(r"npm_[A-Za-z0-9]*$"),
    re.compile(r"(?i)\b(?:password|passwd|pwd|secret)[\"']?\s*[:=]\s*[\"']?[^\s\"']*$"),
    re.compile(r"""(?i)\b(?:password|passwd|pwd|secret)["']?\s*[:=]\s*(["'])(?:(?!\1).)*$"""),
    re.compile(
        r"(?i)\b(?:aws_secret_access_key|SecretAccessKey)[\"']?\s*[:=]\s*[\"']?[A-Za-z0-9/+=]*$"
    ),
    re.compile(r"(?i)AccountKey=[A-Za-z0-9+/=]*$"),
    re.compile(r"-----BEGIN [A-Z0-9 -]*$"),
    re.compile(r"-----[A-Z ]*$"),
    re.compile(r"(?i)\bauthorization\s*:?\s*$"),
    re.compile(r"<<[A-Z0-9_]*>{0,2}$"),
    re.compile(r"(?i)\bIE(?:\d{0,2}(?: ?[A-Z]{0,4}(?: ?\d{0,4}){0,4})?)?$"),
)
_OPEN_SUFFIXES = (_EMAIL_WORD_OPEN, *_COMMON_OPEN_SUFFIXES)
# Preview requires '@' so a capitalized word such as STOP stays visible to a blocking stream guard.
_SECRET_OPEN_SUFFIXES = (_EMAIL_AT_OPEN, *_COMMON_OPEN_SUFFIXES)
_PRIVATE_BEGIN = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----")
_PRIVATE_END = re.compile(r"-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----")
_OPEN_CONTINUE = re.compile(r"^[\w._%+\-@=:/'\"\\<>()]*$", re.UNICODE)
_SPACE_CONTINUE = re.compile(r"^[\w\s._%+\-@=:/'\"\\<>()]*$", re.UNICODE)
_SPACE_OPEN = (
    re.compile(r"\+?[\d(][\d ().+-]*$"),
    re.compile(r"(?i)\bIE(?:\d{0,2}(?: ?[A-Z]{0,4}(?: ?\d{0,4}){0,4})?)?$"),
    re.compile(r"(?i)(?:authorization\s*:?\s*)?bearer(?:\s+[A-Za-z0-9_\-.=]*)?$"),
    re.compile(r"-----BEGIN [A-Z0-9 -]*$"),
)
_LONG_HOLD = 32
_NAME_CONTEXT = re.compile(r"(?i)(?:\b(?:name|named|patient|mr|mrs|miss)\b|\b(?:ms|dr)\.)")


def _open_continues(held: str, chunk: str) -> bool:
    """Return whether ``chunk`` can only extend the current held suffix."""
    if not chunk:
        return True
    if "-----BEGIN" in held and "-----END" not in held:
        return "-----END" not in chunk
    if _OPEN_CONTINUE.fullmatch(chunk) is not None:
        return True
    if _SPACE_CONTINUE.fullmatch(chunk) is None:
        return False
    if _name_open_start(held) is not None or _ipv6_open_start(held) is not None:
        return True
    return any(pattern.search(held) for pattern in _SPACE_OPEN)


def _name_word_start(text: str, end: int, *, require_lower: bool) -> int | None:
    """Return the start of a ``Lu Ll+`` word ending at ``end``, or ``None``."""
    if end <= 0:
        return None
    index = end
    while index > 0 and text[index - 1].islower():
        index -= 1
    if require_lower and index == end:
        return None
    if index == 0 or not text[index - 1].isupper():
        return None
    start = index - 1
    if start > 0 and (text[start - 1].isalnum() or text[start - 1] == "_"):
        return None
    return start


def _name_open_start(text: str) -> int | None:
    """Return the start of a trailing partial name, including non-Latin-1 letters."""
    end = len(text)
    while end > 0 and text[end - 1].isspace():
        end -= 1
    if end == 0:
        return None
    second = _name_word_start(text, end, require_lower=False)
    if second is None:
        return None
    first_end = second
    while first_end > 0 and text[first_end - 1].isspace():
        first_end -= 1
    if first_end < second:
        first = _name_word_start(text, first_end, require_lower=True)
        if first is not None:
            return first
    return second


def _ipv6_open_start(text: str) -> int | None:
    """Return the start of a trailing partial IPv6 or IPv4-mapped prefix."""
    if not text or ":" not in text:
        return None
    end = len(text)
    index = end
    dots = 0
    saw_digit = False
    while index > 0 and (text[index - 1].isdigit() or text[index - 1] == "."):
        if text[index - 1] == ".":
            dots += 1
        else:
            saw_digit = True
        index -= 1
    v4_prefix = index < end and dots <= 3 and (saw_digit or text.endswith("."))
    if v4_prefix:
        if index == 0 or text[index - 1] != ":":
            v4_prefix = False
        else:
            end = index
    start = end
    groups = 0
    hex_run = 0
    while start > 0 and (text[start - 1] in "0123456789abcdefABCDEF:"):
        if text[start - 1] == ":":
            if hex_run > 4:
                return None
            groups += 1
            hex_run = 0
        else:
            hex_run += 1
        start -= 1
    if hex_run > 4 or groups > 8:
        return None
    if start > 0 and text[start - 1].isalnum():
        return None
    body = text[start:]
    if ":" not in body:
        return None
    return start


def _apply_spans(
    text: str,
    spans: list[tuple[int, int, str]],
    counts: dict[str, int],
) -> str:
    numbered: list[tuple[int, int, str]] = []
    for start, end, label in spans:
        counts[label] = counts.get(label, 0) + 1
        numbered.append((start, end, f"<<OUTPUT_{label}_{counts[label]}>>"))
    redacted = text
    for start, end, placeholder in sorted(numbered, key=lambda item: item[0], reverse=True):
        redacted = redacted[:start] + placeholder + redacted[end:]
    return redacted


def _apply_pii_spans(
    text: str,
    spans: list[tuple[int, int, str, str]],
    counts: dict[str, int],
    values: dict[str, str],
) -> str:
    """Replace PII spans, reusing the placeholder already given to the same value."""
    numbered: list[tuple[int, int, str]] = []
    for start, end, label, matched in spans:
        placeholder = values.get(matched)
        if placeholder is None:
            counts[label] = counts.get(label, 0) + 1
            placeholder = f"<<OUTPUT_{label}_{counts[label]}>>"
            values[matched] = placeholder
        numbered.append((start, end, placeholder))
    redacted = text
    for start, end, placeholder in sorted(numbered, key=lambda item: item[0], reverse=True):
        redacted = redacted[:start] + placeholder + redacted[end:]
    return redacted


def _name_pair_end(text: str, start: int) -> int | None:
    """Return the end of a ``Lu Ll+ Lu Ll+`` pair starting at ``start``."""
    if start > 0 and (text[start - 1].isalnum() or text[start - 1] == "_"):
        return None
    if start >= len(text) or not text[start].isupper():
        return None
    index = start + 1
    if index >= len(text) or not text[index].islower():
        return None
    while index < len(text) and text[index].islower():
        index += 1
    space = index
    while index < len(text) and text[index].isspace():
        index += 1
    if index == space or index >= len(text) or not text[index].isupper():
        return None
    index += 1
    if index >= len(text) or not text[index].islower():
        return None
    while index < len(text) and text[index].islower():
        index += 1
    if index < len(text) and (text[index].isalnum() or text[index] == "_"):
        return None
    return index


def _trailing_label_hold(text: str) -> int | None:
    """Hold a completed value while a trailing label can still attach."""
    offset = max(0, len(text) - _TRAILING_SCAN)
    window = text[offset:]
    hold: int | None = None
    for pattern in (_BARE_SSN, _DATE_VALUE):
        for match in pattern.finditer(window):
            if len(window) - match.end() < _REDACT_RIGHT_CONTEXT:
                start = offset + match.start()
                hold = start if hold is None else min(hold, start)
    index = 0
    while index < len(window):
        end = _name_pair_end(window, index)
        if end is None:
            index += 1
            continue
        if len(window) - end < _REDACT_RIGHT_CONTEXT:
            start = offset + index
            hold = start if hold is None else min(hold, start)
        index = end
    return hold


def _pii_spans(
    text: str,
    allow: tuple[str, ...] | None,
    deny: tuple[str, ...] | None,
    stage: object | None,
) -> list[tuple[int, int, str, str]]:
    spans = list(regex_spans(text, allow, deny))
    if stage is None:
        return spans
    occupied = [(start, end, label, matched) for start, end, label, matched in spans]
    person_spans = stage.person_spans(text)  # type: ignore[attr-defined]
    for start, end, matched in person_spans:
        if any(not (end <= left or start >= right) for left, right, _label, _text in occupied):
            continue
        spans.append((start, end, "NAME", matched))
    return spans


def _retreat_cut_before_matches(
    text: str,
    cut: int,
    allow: tuple[str, ...] | None,
    deny: tuple[str, ...] | None,
    stage: object | None,
) -> int:
    """Move ``cut`` back so it does not land inside a secret or PII match."""
    secrets = list(scan_secrets(text))
    for start, end, _label, _matched in secrets:
        if start < cut < end:
            cut = start
    for start, end, _label, _matched in _pii_spans(text, allow, deny, stage):
        if any(not (end <= left or start >= right) for left, right, _lab, _txt in secrets):
            continue
        if start < cut < end:
            cut = start
    return cut


def unstable_redact_start(
    text: str,
    allow: tuple[str, ...] | None = None,
    deny: tuple[str, ...] | None = None,
    stage: object | None = None,
) -> int:
    """Return the first index that is not yet safe to release."""
    hold = len(text)
    for pattern in _OPEN_SUFFIXES:
        match = pattern.search(text)
        if match:
            hold = min(hold, match.start())
    name_start = _name_open_start(text)
    if name_start is not None:
        hold = min(hold, name_start)
    ipv6_start = _ipv6_open_start(text)
    if ipv6_start is not None:
        hold = min(hold, ipv6_start)
    begin = None
    for match in _PRIVATE_BEGIN.finditer(text):
        begin = match.start()
    if begin is not None and _PRIVATE_END.search(text, begin) is None:
        hold = min(hold, begin)
    secrets = list(scan_secrets(text))
    for start, end, _label, _matched in secrets:
        if end >= len(text) or end > hold:
            hold = min(hold, start)
    for start, end, label, _matched in _pii_spans(text, allow, deny, stage):
        if any(not (end <= left or start >= right) for left, right, _lab, _txt in secrets):
            continue
        needs_right_context = (
            label in {"NAME", "DATE_OF_BIRTH", "SSN"} and len(text) - end < _REDACT_RIGHT_CONTEXT
        )
        if end >= len(text) or end > hold or needs_right_context:
            hold = min(hold, start)
    candidate = _trailing_label_hold(text)
    if candidate is not None:
        hold = min(hold, candidate)
    return hold


class StreamRedactor:
    """Release redacted output while holding an unstable raw tail."""

    def __init__(
        self,
        allow: tuple[str, ...] | None = None,
        deny: tuple[str, ...] | None = None,
        stage: object | None = None,
    ) -> None:
        """Keep the same PII label filters as the output redactor."""
        self.allow = allow
        self.deny = deny
        self.stage = stage
        self.parts: list[str] = []
        self.base = 0
        self.length = 0
        self.released = 0
        self.emitted = ""
        self.hold_from: int | None = None
        self.private_from: int | None = None
        self.private_swallow = False
        self.swallow_buf = ""
        self.secret_counts: dict[str, int] = {}
        self.pii_counts: dict[str, int] = {}
        self.pii_values: dict[str, str] = {}

    def feed(self, chunk: str, *, hold: int = 0) -> str:
        """Append ``chunk`` and return the newly releasable redacted text."""
        if self.private_swallow:
            return self._swallow_private(chunk, hold=hold)
        self.parts.append(chunk)
        self.length += len(chunk)
        self._compact()
        self._note_private_key(chunk)
        released = self._release(hold=hold, final=False, chunk=chunk)
        return released + self._cap_private_key()

    def finish(self) -> str:
        """Redact and release the held tail."""
        if self.private_swallow:
            self.swallow_buf = ""
            return ""
        capped = self._cap_private_key()
        if self.private_swallow:
            return capped
        return capped + self._release(hold=0, final=True)

    def preview(self, *, complete: bool = False) -> str:
        """Return redacted text for guards, without raw held secrets or PII.

        Mid-stream previews omit the held tail. A completion preview redacts
        that tail so the final check still sees the finished reply.
        """
        if self.private_from is not None or self.private_swallow:
            return self.emitted
        if self.released >= self.length:
            return self.emitted
        end = self.length
        if not complete:
            if self.hold_from is not None and self.length - self.hold_from >= _LONG_HOLD:
                end = self.hold_from
            else:
                end = self._preview_safe_end()
            if end <= self.released:
                return self.emitted
        pending = self._redact_range(
            self.released,
            end,
            dict(self.secret_counts),
            dict(self.pii_counts),
            dict(self.pii_values),
        )
        return self.emitted + pending

    def _preview_safe_end(self) -> int:
        """Keep ordinary held words visible, and hide a trailing secret or PII prefix."""
        window_start = max(0, self.released - _REDACT_LOOKBEHIND)
        # Short ordinary tails stay visible. A long held token is handled
        # by the caller through hold_from, so this scan stays bounded.
        scan_floor = max(window_start, self.length - (_REDACT_LOOKBEHIND * 2))
        window = self._slice(scan_floor, self.length)
        hold = len(window)
        for pattern in _SECRET_OPEN_SUFFIXES:
            match = pattern.search(window)
            if match:
                hold = min(hold, match.start())
        ipv6_start = _ipv6_open_start(window)
        if ipv6_start is not None:
            hold = min(hold, ipv6_start)
        name_start = _name_open_start(window)
        if name_start is not None and _NAME_CONTEXT.search(window[:name_start]):
            hold = min(hold, name_start)
        candidate = _trailing_label_hold(window)
        if candidate is not None:
            hold = min(hold, candidate)
        for start, end, _label, _matched in scan_secrets(window):
            if end >= len(window):
                hold = min(hold, start)
        for start, end, _label, _matched in _pii_spans(window, self.allow, self.deny, self.stage):
            if end >= len(window):
                hold = min(hold, start)
        return scan_floor + hold

    def _release(self, *, hold: int, final: bool, chunk: str = "") -> str:
        cut = self.length if final else self._safe_cut(hold, chunk)
        if cut <= self.released:
            return ""
        piece = self._redact_range(
            self.released, cut, self.secret_counts, self.pii_counts, self.pii_values
        )
        self.released = cut
        self.emitted += piece
        if self.released >= self.length:
            self.hold_from = None
        self._trim()
        return piece

    def _cap_private_key(self) -> str:
        """Replace an unclosed private key that exceeds the hold cap."""
        if self.private_from is None:
            return ""
        if self.length - self.private_from <= MAX_PRIVATE_KEY_HOLD:
            return ""
        prefix = ""
        if self.released < self.private_from:
            prefix = self._redact_range(
                self.released,
                self.private_from,
                self.secret_counts,
                self.pii_counts,
                self.pii_values,
            )
        self.secret_counts["PRIVATE_KEY"] = self.secret_counts.get("PRIVATE_KEY", 0) + 1
        placeholder = f"<<OUTPUT_PRIVATE_KEY_{self.secret_counts['PRIVATE_KEY']}>>"
        piece = prefix + placeholder
        self.emitted += piece
        self.parts = []
        self.base = self.length
        self.released = self.length
        self.private_from = None
        self.hold_from = None
        self.private_swallow = True
        self.swallow_buf = ""
        return piece

    def _swallow_private(self, chunk: str, *, hold: int) -> str:
        """Drop unclosed key bytes after the cap, and resume after an END marker."""
        self.swallow_buf += chunk
        match = _PRIVATE_END.search(self.swallow_buf)
        if match is None:
            self.swallow_buf = self.swallow_buf[-64:]
            return ""
        after = self.swallow_buf[match.end() :]
        self.swallow_buf = ""
        self.private_swallow = False
        if not after:
            return ""
        return self.feed(after, hold=hold)

    def _note_private_key(self, chunk: str) -> None:
        recent = self._tail(max(80, len(chunk) + 80))
        base = self.length - len(recent)
        search_from = 0
        if self.private_from is not None:
            end = _PRIVATE_END.search(recent)
            if end is None:
                return
            self.private_from = None
            search_from = end.end()
        open_at: int | None = None
        while True:
            begin = _PRIVATE_BEGIN.search(recent, search_from)
            if begin is None:
                break
            end = _PRIVATE_END.search(recent, begin.end())
            if end is None:
                open_at = base + begin.start()
                break
            search_from = end.end()
        self.private_from = open_at

    def _safe_cut(self, hold: int, chunk: str) -> int:
        if self.private_from is not None:
            safe = max(self.private_from, self.released)
            if self.hold_from is not None:
                safe = min(safe, max(self.hold_from, self.released))
        else:
            held_tail = self._tail(48)
            if self.hold_from is not None and _open_continues(held_tail, chunk):
                safe = self.hold_from
            else:
                window_start = max(0, self.released - _REDACT_LOOKBEHIND)
                if self.hold_from is not None:
                    window_start = min(window_start, max(0, self.hold_from - _REDACT_LOOKBEHIND))
                window = self._slice(window_start, self.length)
                relative = unstable_redact_start(window, self.allow, self.deny, self.stage)
                safe = window_start + relative
                if self.hold_from is not None and safe > self.hold_from and relative == 0:
                    safe = self.hold_from
                self.hold_from = safe if safe < self.length else None
            safe = max(safe, self.released)
        if hold:
            limit = max(self.released, self.length - hold)
            safe = min(safe, limit, self.length)
        else:
            safe = min(safe, self.length)
        if safe <= self.released:
            return self.released
        window_start = max(0, self.released - _REDACT_LOOKBEHIND)
        window = self._slice(window_start, self.length)
        relative = _retreat_cut_before_matches(
            window, safe - window_start, self.allow, self.deny, self.stage
        )
        return max(self.released, window_start + relative)

    def _compact(self) -> None:
        if len(self.parts) > 32:
            self.parts = ["".join(self.parts)]

    def _slice(self, start: int, end: int) -> str:
        if start >= end:
            return ""
        pieces: list[str] = []
        offset = self.base
        for part in self.parts:
            nxt = offset + len(part)
            if nxt > start and offset < end:
                pieces.append(part[max(start, offset) - offset : min(end, nxt) - offset])
            if offset >= end:
                break
            offset = nxt
        return "".join(pieces)

    def _tail(self, count: int) -> str:
        if count <= 0 or not self.parts:
            return ""
        pieces: list[str] = []
        size = 0
        for part in reversed(self.parts):
            pieces.append(part)
            size += len(part)
            if size >= count:
                break
        text = "".join(reversed(pieces))
        if len(text) <= count:
            return text
        return text[-count:]

    def _trim(self) -> None:
        keep_from = max(0, self.released - _REDACT_LOOKBEHIND)
        if self.hold_from is not None:
            keep_from = min(keep_from, self.hold_from)
        if self.private_from is not None:
            keep_from = min(keep_from, self.private_from)
        drop = keep_from - self.base
        if drop <= 0:
            return
        kept: list[str] = []
        offset = self.base
        for part in self.parts:
            nxt = offset + len(part)
            if nxt > keep_from:
                kept.append(part[max(keep_from, offset) - offset :])
            offset = nxt
        self.parts = kept
        self.base = keep_from

    def _redact_range(
        self,
        start: int,
        end: int,
        secret_counts: dict[str, int],
        pii_counts: dict[str, int],
        pii_values: dict[str, str],
    ) -> str:
        if start >= end:
            return ""
        window_start = max(0, start - _REDACT_LOOKBEHIND)
        scan = self._slice(window_start, self.length)
        secret_spans = [
            (span_start + window_start, span_end + window_start, label)
            for span_start, span_end, label, _matched in scan_secrets(scan)
            if span_start + window_start >= start and span_end + window_start <= end
        ]
        release = self._slice(start, end)
        local_secrets = [
            (span_start - start, span_end - start, label)
            for span_start, span_end, label in secret_spans
        ]
        prior_counts = dict(secret_counts)
        secret_release = _apply_spans(release, local_secrets, secret_counts)
        scan_secret_spans = [
            (span_start, span_end, label)
            for span_start, span_end, label, _matched in scan_secrets(scan)
        ]
        lookbehind = [span for span in scan_secret_spans if span[1] + window_start <= start]
        lookbehind_counts: dict[str, int] = {}
        for _start, _end, label in lookbehind:
            lookbehind_counts[label] = lookbehind_counts.get(label, 0) + 1
        scan_numbers: dict[str, int] = {
            label: prior_counts.get(label, 0) - lookbehind_counts.get(label, 0)
            for label in {span[2] for span in scan_secret_spans}
        }
        numbered_scan: list[tuple[int, int, str]] = []
        shift = 0
        for span_start, span_end, label in scan_secret_spans:
            scan_numbers[label] = scan_numbers.get(label, 0) + 1
            placeholder = f"<<OUTPUT_{label}_{scan_numbers[label]}>>"
            numbered_scan.append((span_start, span_end, placeholder))
            if span_end + window_start <= start:
                shift += len(placeholder) - (span_end - span_start)
        secret_scan = scan
        for span_start, span_end, placeholder in sorted(
            numbered_scan, key=lambda item: item[0], reverse=True
        ):
            secret_scan = secret_scan[:span_start] + placeholder + secret_scan[span_end:]
        release_start = (start - window_start) + shift
        release_end = release_start + len(secret_release)
        pii_spans: list[tuple[int, int, str, str]] = []
        for span_start, span_end, label, matched in _pii_spans(
            secret_scan, self.allow, self.deny, self.stage
        ):
            if span_start >= release_start and span_end <= release_end:
                pii_spans.append(
                    (span_start - release_start, span_end - release_start, label, matched)
                )
        return _apply_pii_spans(secret_release, pii_spans, pii_counts, pii_values)
