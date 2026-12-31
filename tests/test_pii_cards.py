"""Cards stay redacted when an earlier number shares the digit run."""

from __future__ import annotations

import time

import pytest

from llm_guardrails._core import pii_card_scan_reset, pii_card_scan_work
from llm_guardrails.pii_redactor import PIIRedactor
from llm_guardrails.pipeline import GuardrailsPipeline


def _card(groups: tuple[str, str, str, str] = ("4111", "1111", "1111", "1111")) -> str:
    return " ".join(groups)


def _phone() -> str:
    return "-".join(("555", "234", "5678"))


def _ssn() -> str:
    return "467" + "585359"


def _audit_rows() -> list[tuple[str, str, tuple[str, ...]]]:
    card = _card()
    phone = _phone()
    return [
        ("order", "order 12345 " + card, (card,)),
        ("cvv", "CVV 123 " + card, (card,)),
        ("expiry", "exp 12/27 " + card, (card,)),
        ("pay", "Pay 2 " + card, (card,)),
        ("phone", "call " + phone + " " + card, (phone, card)),
        ("card", "card " + card, (card,)),
        ("card-expiry", "card: " + card + " 12/27", (card,)),
        ("list", "1. " + card, (card,)),
    ]


def _stream_blob(events: list) -> str:
    parts: list[str] = []
    for event in events:
        parts.append(event.chunk)
        parts.append(event.text)
        for result in event.results:
            parts.append(result.text)
    return "".join(parts)


def _assert_redacted(text: str, needles: tuple[str, ...], redacted: str) -> None:
    for needle in needles:
        assert needle not in redacted
        assert needle not in text or needle not in redacted


@pytest.mark.parametrize(
    ("label", "text", "needles"),
    _audit_rows(),
    ids=[row[0] for row in _audit_rows()],
)
def test_pre_process_redacts_audit_card_rows(
    label: str, text: str, needles: tuple[str, ...]
) -> None:
    del label
    result = GuardrailsPipeline().pre_process(text)
    _assert_redacted(text, needles, result.sanitised_text)


@pytest.mark.parametrize(
    ("label", "text", "needles"),
    _audit_rows(),
    ids=[row[0] for row in _audit_rows()],
)
def test_post_process_redacts_audit_card_rows(
    label: str, text: str, needles: tuple[str, ...]
) -> None:
    del label
    result = GuardrailsPipeline(redact_output=True).post_process(text)
    _assert_redacted(text, needles, result.final_text)


@pytest.mark.parametrize("mode", ["detect", "holdback"])
@pytest.mark.parametrize(
    ("label", "text", "needles"),
    _audit_rows(),
    ids=[row[0] for row in _audit_rows()],
)
def test_stream_redacts_audit_card_rows(
    mode: str, label: str, text: str, needles: tuple[str, ...]
) -> None:
    del label
    pipeline = GuardrailsPipeline(redact_output=True)
    events = list(pipeline.stream_output(list(text), mode=mode))
    blob = _stream_blob(events)
    for needle in needles:
        assert needle not in blob
    _assert_redacted(text, needles, events[-1].text)


@pytest.mark.parametrize("mode", ["detect", "holdback"])
def test_ssn_then_card_redacts_both_on_output_paths(mode: str) -> None:
    card = _card()
    ssn = _ssn()
    text = "ssn " + ssn + " " + card
    pipeline = GuardrailsPipeline(redact_output=True)
    post = pipeline.post_process(text)
    assert ssn not in post.final_text
    assert card not in post.final_text
    events = list(pipeline.stream_output(list(text), mode=mode))
    blob = _stream_blob(events)
    assert ssn not in blob
    assert card not in blob
    assert ssn not in events[-1].text
    assert card not in events[-1].text


def test_two_valid_cards_in_a_row_are_both_redacted() -> None:
    first = _card()
    second = _card(("5555", "5555", "5555", "4444"))
    text = first + " " + second
    redacted, mapping = PIIRedactor().redact(text)
    assert first not in redacted
    assert second not in redacted
    assert sum(1 for key in mapping if "CREDIT_CARD" in key) == 2


def test_ordinary_digit_lists_are_not_cards() -> None:
    redactor = PIIRedactor()
    for text in ("1 2 3 4 5 6 7 8 9 10", "items 12 24 36 48", "qty 2 4 6 8"):
        redacted, mapping = redactor.redact(text)
        assert redacted == text
        assert mapping == {}


def test_long_digit_run_stays_bounded() -> None:
    redactor = PIIRedactor()
    scanned: dict[int, int] = {}
    timings: dict[int, float] = {}
    for size in (4000, 8000, 16000):
        text = "9" * size
        pii_card_scan_reset()
        started = time.perf_counter()
        redacted, mapping = redactor.redact(text)
        timings[size] = time.perf_counter() - started
        scanned[size] = pii_card_scan_work()
        assert redacted == text
        assert mapping == {}
    assert timings[16000] < 2.5
    assert scanned[4000] > 0
    assert scanned[8000] <= 2.2 * scanned[4000]
    assert scanned[16000] <= 2.2 * scanned[8000]
