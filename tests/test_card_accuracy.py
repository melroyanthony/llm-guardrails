"""Card detection stays complete next to other numbers and rare on ordinary digits."""

from __future__ import annotations

import random

import pytest

from llm_guardrails.pii_redactor import PIIRedactor
from llm_guardrails.pipeline import GuardrailsPipeline

ROWS = 400
_SEED = 1002
_PHONE_AFTER_CARD = "Card 4111 1111 1111 1111 (555) 268-9390 are both on file now, thanks."
_LAYOUTS = (
    "4111  1111  1111  1111",
    "41111111 11111111",
    "411111 1111111111",
    "4111-1111-1111-1111",
    "3782 822463 10005",
    "6011 1111 1111 1117",
    "2223 0031 2200 3222",
    "6759 6498 2643 8453",
)
_MIXED = (
    "4111 1111-1111 1111",
    "4111 - 1111 - 1111 - 1111",
)
_ORDINARY_LIMITS = {
    "four-digit": 0.25,
    "two-digit": 0.01,
    "years": 0.01,
    "phones": 0.01,
}


def _check_digit(body: str) -> str:
    digits = [int(ch) for ch in body]
    checksum = 0
    parity = (len(digits) + 1) % 2
    for index, digit in enumerate(digits):
        if index % 2 == parity:
            digit *= 2
            if digit > 9:
                digit -= 9
        checksum += digit
    return str((10 - (checksum % 10)) % 10)


def _visa(rng: random.Random) -> str:
    body = "4" + "".join(str(rng.randrange(10)) for _ in range(14))
    digits = body + _check_digit(body)
    return " ".join(digits[index : index + 4] for index in range(0, 16, 4))


def _us_phone(rng: random.Random) -> str:
    area = rng.randint(200, 999)
    prefix = rng.randint(200, 999)
    line = rng.randint(0, 9999)
    return f"({area}) {prefix:03d}-{line:04d}"


def _beside(kind: str, card: str, rng: random.Random) -> str:
    if kind == "cvv":
        return f"CVV {rng.randint(100, 999)} {card}"
    if kind == "order":
        return f"order {rng.randint(10000, 99999)} {card}"
    if kind == "year":
        return f"{rng.randint(1990, 2026)} {card}"
    if kind == "date":
        month = rng.randint(1, 12)
        day = rng.randint(1, 28)
        year = rng.randint(24, 30)
        return f"{month:02d}/{day:02d}/{year:02d} {card}"
    return f"{_us_phone(rng)} {card}"


def _ordinary(kind: str, rng: random.Random) -> str:
    if kind == "four-digit":
        groups = [f"{rng.randrange(10000):04d}" for _ in range(4)]
        return "items " + " ".join(groups)
    if kind == "two-digit":
        groups = [f"{rng.randrange(100):02d}" for _ in range(8)]
        return "qty " + " ".join(groups)
    if kind == "years":
        years = [str(rng.randint(1990, 2026)) for _ in range(4)]
        return "years " + " ".join(years)
    return "call " + " or ".join(_us_phone(rng) for _ in range(2))


def _chunks(text: str, size: int) -> list[str]:
    return [text[index : index + size] for index in range(0, len(text), size)]


def _stream_fields(events: list) -> list[str]:
    fields: list[str] = []
    for event in events:
        fields.append(event.chunk)
        fields.append(event.text)
        for result in event.results:
            fields.append(result.text)
    return fields


@pytest.mark.parametrize("kind", ["cvv", "order", "year", "date", "phone"])
def test_no_card_group_survives_next_to_another_number(kind: str) -> None:
    rng = random.Random(_SEED)  # noqa: S311
    pipeline = GuardrailsPipeline()
    for _ in range(ROWS):
        card = _visa(rng)
        result = pipeline.pre_process(_beside(kind, card, rng))
        assert card in result.pii_mapping.values()


@pytest.mark.parametrize(("kind", "limit"), list(_ORDINARY_LIMITS.items()))
def test_ordinary_numbers_are_rarely_cards(kind: str, limit: float) -> None:
    rng = random.Random(_SEED)  # noqa: S311
    pipeline = GuardrailsPipeline()
    hits = 0
    for _ in range(ROWS):
        result = pipeline.pre_process(_ordinary(kind, rng))
        if any("CREDIT_CARD" in key for key in result.pii_mapping):
            hits += 1
    assert hits / ROWS <= limit


@pytest.mark.parametrize("mode", ["detect", "holdback"])
def test_phone_after_a_card_ending_in_one_is_redacted(mode: str) -> None:
    pipeline = GuardrailsPipeline(redact_output=True)
    expected = pipeline.post_process(_PHONE_AFTER_CARD).final_text
    events = list(pipeline.stream_output(_chunks(_PHONE_AFTER_CARD, 4), mode=mode))
    for field in _stream_fields(events):
        assert "268-9390" not in field
    streamed = "".join(event.chunk for event in events)
    assert streamed == expected
    assert events[-1].text == expected


@pytest.mark.parametrize("card", _LAYOUTS)
def test_common_layouts_and_issuers_are_redacted(card: str) -> None:
    redacted, mapping = PIIRedactor().redact(f"Card {card}.")
    assert card not in redacted
    assert card in mapping.values()


@pytest.mark.parametrize("card", _MIXED)
def test_mixed_separators_are_not_redacted_as_cards(card: str) -> None:
    redacted, mapping = PIIRedactor().redact(f"Card {card}.")
    assert card in redacted
    assert not any("CREDIT_CARD" in key for key in mapping)
