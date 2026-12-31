"""Streaming output redaction matches a full reply and stays bounded."""

from __future__ import annotations

import asyncio
import random

import pytest

from llm_guardrails import _stream_scan
from llm_guardrails._stream_scan import MAX_PRIVATE_KEY_HOLD
from llm_guardrails.guards import Guard, GuardContext, GuardResult, GuardStage
from llm_guardrails.pipeline import GuardrailsPipeline
from llm_guardrails.secrets import scan_secrets

AWS_KEY = "AKIA" + "IOSFODNN7EXAMPLE"
GITHUB_TOKEN = "ghp_" + ("a" * 36)
BEARER = "abcdEFGH" + "1234abcd" + "EFGH1234"
EMAIL = "alice@example.com"
PHONE = "555-123-4567"
CARD = "4111111111111111"


def _reply() -> str:
    return (
        f"mail {EMAIL} call {PHONE} card {CARD} "
        f"key {AWS_KEY} token {GITHUB_TOKEN} Bearer {BEARER} done"
    )


def _needles() -> tuple[str, ...]:
    return (EMAIL, PHONE, CARD, AWS_KEY, GITHUB_TOKEN, BEARER)


def _expected(text: str) -> str:
    return GuardrailsPipeline(redact_output=True).post_process(text).final_text


def _assert_clean(events: list, expected: str) -> None:
    seen = ""
    for event in events:
        seen += event.chunk
        blob = event.chunk + event.text
        for result in event.results:
            blob += result.text
        for needle in _needles():
            assert needle not in blob
        assert event.text == seen or event.chunk == ""
    assert events[-1].text == expected
    assert seen == expected or events[-1].chunk == ""
    assert events[-1].text == expected
    joined = "".join(event.chunk for event in events)
    assert joined == expected


def _one_char(text: str) -> list[str]:
    return list(text)


def _random_chunks(text: str, seed: int) -> list[str]:
    rng = random.Random(seed)  # noqa: S311
    chunks: list[str] = []
    index = 0
    while index < len(text):
        width = rng.randint(1, 7)
        chunks.append(text[index : index + width])
        index += width
    return chunks


@pytest.mark.parametrize("mode", ["detect", "holdback"])
def test_one_char_chunks_match_post_process_redaction(mode: str) -> None:
    text = _reply()
    pipeline = GuardrailsPipeline(redact_output=True)
    events = list(pipeline.stream_output(_one_char(text), mode=mode))
    _assert_clean(events, _expected(text))


@pytest.mark.parametrize("mode", ["detect", "holdback"])
@pytest.mark.parametrize("seed", [1, 7, 19])
def test_random_splits_match_post_process_redaction(mode: str, seed: int) -> None:
    text = _reply()
    pipeline = GuardrailsPipeline(redact_output=True)
    events = list(pipeline.stream_output(_random_chunks(text, seed), mode=mode))
    _assert_clean(events, _expected(text))


@pytest.mark.parametrize("mode", ["detect", "holdback"])
def test_async_stream_matches_sync_redaction(mode: str) -> None:
    text = _reply()
    pipeline = GuardrailsPipeline(redact_output=True)
    sync_events = list(pipeline.stream_output(_one_char(text), mode=mode))

    async def source():
        for chunk in _one_char(text):
            yield chunk

    async def collect():
        return [event async for event in pipeline.stream_output_async(source(), mode=mode)]

    async_events = asyncio.run(collect())
    assert [event.model_dump() for event in async_events] == [
        event.model_dump() for event in sync_events
    ]


def test_redaction_scan_stays_bounded_until_the_final_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[int] = []
    original = scan_secrets

    def record(text: str):
        seen.append(len(text))
        return original(text)

    monkeypatch.setattr(_stream_scan, "scan_secrets", record)
    text = ("word " * 300) + EMAIL + " " + ("tail " * 300)
    pipeline = GuardrailsPipeline(redact_output=True)
    list(pipeline.stream_output(list(text)))
    assert seen
    # The completion check may scan the finished reply once.
    intermediate = seen[:-1]
    assert max(intermediate) < 200
    assert sum(intermediate) < len(text) * 400


def test_blocking_guard_stops_a_redacted_stream() -> None:
    class BlockDone(Guard):
        name = "block_done"
        stage = GuardStage.OUTPUT

        def check(self, text: str, *, context: GuardContext) -> GuardResult:
            found = "STOP" in text
            return GuardResult(
                name=self.name,
                passed=not found,
                blocks=found,
                text=text,
                reason="STOP" if found else "",
            )

    pipeline = GuardrailsPipeline(redact_output=True)
    pipeline.register(BlockDone())
    chunks = iter([EMAIL, " STOP", " tail"])
    events = list(pipeline.stream_output(chunks, mode="holdback"))
    assert events[-1].blocked is True
    assert EMAIL not in events[-1].text
    assert "tail" not in "".join(event.chunk for event in events)
    assert next(chunks) == " tail"


def test_private_key_split_across_chunks_is_redacted() -> None:
    text = "-----BEGIN PRIVATE KEY-----\n" + ("A" * 60) + "\n-----END PRIVATE KEY-----"
    pipeline = GuardrailsPipeline(redact_output=True)
    for mode in ("detect", "holdback"):
        events = list(pipeline.stream_output(list(text), mode=mode))
        blob = "".join(event.chunk + event.text for event in events)
        assert "BEGIN PRIVATE KEY" not in blob
        assert events[-1].text == _expected(text)


def _aws_keys(count: int) -> list[str]:
    return ["AKIA" + f"{index:02d}" + ("A" * 14) for index in range(count)]


@pytest.mark.parametrize("mode", ["detect", "holdback"])
def test_ten_repeated_secrets_keep_double_digit_placeholders(mode: str) -> None:
    keys = _aws_keys(12)
    text = " ".join(keys) + " done"
    pipeline = GuardrailsPipeline(redact_output=True)
    events = list(pipeline.stream_output(_one_char(text), mode=mode))
    expected = _expected(text)
    assert "<<OUTPUT_AWS_KEY_10>>" in expected
    assert events[-1].text == expected
    blob = "".join(event.chunk + event.text for event in events)
    for key in keys:
        assert key not in blob


@pytest.mark.parametrize("mode", ["detect", "holdback"])
def test_split_placeholder_matches_post_process(mode: str) -> None:
    text = "echo <<EMAIL_1>> done"
    pipeline = GuardrailsPipeline(redact_output=True)
    expected = _expected(text)
    for chunks in (_one_char(text), _random_chunks(text, 3)):
        events = list(pipeline.stream_output(chunks, mode=mode))
        assert events[-1].text == expected
        assert "<<EMAIL_1>>" in events[-1].text

        async def source(items: list[str] = chunks):
            for chunk in items:
                yield chunk

        async def collect(items: list[str] = chunks):
            return [event async for event in pipeline.stream_output_async(source(items), mode=mode)]

        async_events = asyncio.run(collect())
        assert async_events[-1].text == expected
        assert [event.model_dump() for event in async_events] == [
            event.model_dump() for event in events
        ]


def test_detect_blocking_guard_stops_without_releasing_held_tail() -> None:
    class BlockDone(Guard):
        name = "block_done"
        stage = GuardStage.OUTPUT

        def check(self, text: str, *, context: GuardContext) -> GuardResult:
            found = "STOP" in text
            return GuardResult(
                name=self.name,
                passed=not found,
                blocks=found,
                text=text,
                reason="STOP" if found else "",
            )

    pipeline = GuardrailsPipeline(redact_output=True)
    pipeline.register(BlockDone())
    chunks = iter([AWS_KEY, " STOP", " tail"])
    events = list(pipeline.stream_output(chunks, mode="detect"))
    assert events[-1].blocked is True
    assert AWS_KEY not in events[-1].text
    assert "tail" not in "".join(event.chunk for event in events)
    assert next(chunks) == " tail"


def _jwt() -> str:
    return ".".join(
        (
            "eyJ" + "hbGciOiJIUzI1NiJ9",
            "eyJ" + "zdWIiOiIxMjM0NTY3ODkwIn0",
            "signature",
        )
    )


@pytest.mark.parametrize("mode", ["detect", "holdback"])
def test_split_jwt_matches_post_process(mode: str) -> None:
    token = _jwt()
    text = f"token {token} done"
    pipeline = GuardrailsPipeline(redact_output=True)
    expected = _expected(text)
    assert token not in expected
    for chunks in (_one_char(text), _random_chunks(text, 11)):
        events = list(pipeline.stream_output(chunks, mode=mode))
        blob = "".join(event.chunk + event.text for event in events)
        assert token not in blob
        assert events[-1].text == expected

        async def source(items: list[str] = chunks):
            for chunk in items:
                yield chunk

        async def collect(items: list[str] = chunks):
            return [event async for event in pipeline.stream_output_async(source(items), mode=mode)]

        async_events = asyncio.run(collect())
        assert [event.model_dump() for event in async_events] == [
            event.model_dump() for event in events
        ]


def test_existing_placeholder_does_not_collide_without_a_mapping() -> None:
    text = "echo <<EMAIL_1>> and bob@y.com"
    pipeline = GuardrailsPipeline(redact_output=True)
    post = pipeline.post_process(text)
    assert "<<EMAIL_1>>" in post.final_text
    assert "bob@y.com" not in post.final_text
    assert "<<OUTPUT_EMAIL_1>>" in post.final_text
    for mode in ("detect", "holdback"):
        events = list(pipeline.stream_output(list(text), mode=mode))
        assert events[-1].text == post.final_text
        assert "<<EMAIL_1>>" in events[-1].text
        assert "bob@y.com" not in events[-1].text


def test_private_key_hold_cap_redacts_without_leaking() -> None:
    prefix = "-----BEGIN PRIVATE KEY-----\n"
    body = "A" * (MAX_PRIVATE_KEY_HOLD + 32)
    pipeline = GuardrailsPipeline(redact_output=True)
    events = list(pipeline.stream_output([prefix, *body]))
    blob = "".join(event.chunk + event.text for event in events)
    assert "BEGIN PRIVATE KEY" not in blob
    assert "A" * 32 not in blob
    assert "<<OUTPUT_PRIVATE_KEY_1>>" in events[-1].text
    assert len(events[-1].text) < MAX_PRIVATE_KEY_HOLD
    for event in events:
        for result in event.results:
            assert "BEGIN PRIVATE KEY" not in result.text
            assert "A" * 32 not in result.text


def test_unclosed_private_key_hold_scales_linearly(monkeypatch: pytest.MonkeyPatch) -> None:
    prefix = "-----BEGIN PRIVATE KEY-----\n"
    pipeline = GuardrailsPipeline(redact_output=True)
    original_secrets = _stream_scan.scan_secrets
    original_pii = _stream_scan.regex_spans
    work = [0]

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
    scanned: dict[int, int] = {}

    def measure(size: int) -> None:
        body = "A" * size
        work[0] = 0
        events = list(pipeline.stream_output([prefix, *body]))
        scanned[size] = work[0]
        blob = "".join(event.chunk + event.text for event in events[:-1])
        assert "BEGIN PRIVATE KEY" not in blob
        assert events[-1].text == prefix + body
        assert len(prefix + body) < MAX_PRIVATE_KEY_HOLD

    for size in (4000, 8000, 16000, 32000):
        measure(size)
    assert scanned[4000] > 0
    assert scanned[8000] <= 2.2 * scanned[4000]
    assert scanned[16000] <= 2.2 * scanned[8000]
    assert scanned[32000] <= 2.2 * scanned[16000]


def test_tenth_secret_and_email_release_together_without_leaking() -> None:
    keys = _aws_keys(10)
    email = "bob@example.com"
    text = " ".join(keys) + " " + email + " end"
    pipeline = GuardrailsPipeline(redact_output=True)
    events = list(pipeline.stream_output([text]))
    expected = _expected(text)
    assert "<<OUTPUT_AWS_KEY_10>>" in expected
    assert events[-1].text == expected
    blob = ""
    for event in events:
        blob += event.chunk + event.text
        for result in event.results:
            blob += result.text
    assert email not in blob
    for key in keys:
        assert key not in blob


def test_single_chunk_begin_holds_a_long_private_key_body() -> None:
    chunk = "-----BEGIN PRIVATE KEY-----\n" + ("A" * 120)
    pipeline = GuardrailsPipeline(redact_output=True)
    events = list(pipeline.stream_output([chunk, "\n-----END PRIVATE KEY-----"]))
    blob = "".join(event.chunk + event.text for event in events)
    assert "BEGIN PRIVATE KEY" not in blob
    assert "A" * 32 not in blob
    assert events[-1].text == _expected(chunk + "\n-----END PRIVATE KEY-----")


def test_single_chunk_end_releases_following_text() -> None:
    start = "-----BEGIN PRIVATE KEY-----\n" + ("B" * 40) + "\n"
    end = "-----END PRIVATE KEY-----\n" + ("C" * 120)
    pipeline = GuardrailsPipeline(redact_output=True)
    events = list(pipeline.stream_output([start, end, " tail"]))
    assert events[-1].text == _expected(start + end + " tail")
    assert "tail" in events[-1].text
    assert "BEGIN PRIVATE KEY" not in events[-1].text


def test_single_chunk_closed_private_key_keeps_trailing_text() -> None:
    text = (
        "-----BEGIN PRIVATE KEY-----\n"
        + ("D" * 40)
        + "\n-----END PRIVATE KEY-----\n"
        + "visible tail"
    )
    pipeline = GuardrailsPipeline(redact_output=True)
    events = list(pipeline.stream_output([text]))
    assert events[-1].text == _expected(text)
    assert "visible tail" in events[-1].text
    assert "BEGIN PRIVATE KEY" not in events[-1].text


def test_redact_output_false_keeps_detect_chunks() -> None:
    pipeline = GuardrailsPipeline()
    events = list(pipeline.stream_output(["SEC", "RET"]))
    assert [event.chunk for event in events] == ["SEC", "RET", ""]
    assert [event.text for event in events] == ["SEC", "SECRET", "SECRET"]


_LABEL_AFTER_VALUE = (
    ("123456789 is your SSN", "123456789"),
    ("123456789 as the social security number", "123456789"),
    ("On 01/02/1990 she was born", "01/02/1990"),
    ("Jane Doe as the name on file", "Jane Doe"),
    ("123456789 ssn", "123456789"),
    ("123456789 (SSN)", "123456789"),
    ("01/02/1990 (DOB)", "01/02/1990"),
)


def _chunks(text: str, size: int) -> list[str]:
    return [text[index : index + size] for index in range(0, len(text), size)]


def _stream_blob(events: list) -> str:
    parts: list[str] = []
    for event in events:
        parts.append(event.chunk)
        parts.append(event.text)
        for result in event.results:
            parts.append(result.text)
    return "".join(parts)


@pytest.mark.parametrize("mode", ["detect", "holdback"])
@pytest.mark.parametrize("size", [1, 2, 3, 4, 5, 6, 7])
@pytest.mark.parametrize(("text", "needle"), _LABEL_AFTER_VALUE)
def test_label_after_value_matches_post_process(
    mode: str, size: int, text: str, needle: str
) -> None:
    pipeline = GuardrailsPipeline(redact_output=True)
    expected = pipeline.post_process(text).final_text
    events = list(pipeline.stream_output(_chunks(text, size), mode=mode))
    blob = _stream_blob(events)
    assert needle not in expected
    assert needle not in blob
    assert events[-1].text == expected
    assert "".join(event.chunk for event in events) == expected


def test_audit_repro_four_char_chunks_redacts_trailing_ssn_label() -> None:
    text = "Sure, 123456789 is your SSN on file, thanks."
    pipeline = GuardrailsPipeline(redact_output=True)
    expected = pipeline.post_process(text).final_text
    events = list(pipeline.stream_output(_chunks(text, 4)))
    blob = _stream_blob(events)
    assert "123456789" not in expected
    assert "123456789" not in blob
    assert events[-1].text == expected
    assert "".join(event.chunk for event in events) == expected


@pytest.mark.parametrize("mode", ["detect", "holdback"])
@pytest.mark.parametrize(
    ("text", "needle", "placeholder"),
    [
        (
            "mail alice@example.com then alice@example.com done",
            "alice@example.com",
            "<<OUTPUT_EMAIL_1>>",
        ),
        (
            "host 192.0.2.1 then 192.0.2.1 up",
            "192.0.2.1",
            "<<OUTPUT_IP_ADDRESS_1>>",
        ),
        (
            "SSN 078-05-1120 then 078-05-1120 done",
            "078-05-1120",
            "<<OUTPUT_SSN_1>>",
        ),
    ],
)
def test_repeated_values_reuse_post_process_placeholders(
    mode: str, text: str, needle: str, placeholder: str
) -> None:
    pipeline = GuardrailsPipeline(redact_output=True)
    expected = pipeline.post_process(text).final_text
    events = list(pipeline.stream_output(_chunks(text, 3), mode=mode))
    blob = _stream_blob(events)
    assert needle not in blob
    assert expected.count(placeholder) == 2
    assert events[-1].text == expected
    assert "<<OUTPUT_EMAIL_2>>" not in events[-1].text
    assert "<<OUTPUT_IP_ADDRESS_2>>" not in events[-1].text
    assert "<<OUTPUT_SSN_2>>" not in events[-1].text


@pytest.mark.parametrize("mode", ["detect", "holdback"])
@pytest.mark.parametrize(
    ("chunks", "text", "placeholder"),
    [
        (
            ["hello world alice@example.co", "m done"],
            "hello world alice@example.com done",
            "<<OUTPUT_EMAIL_1>>",
        ),
        (
            ["host 192.0.2.1", "2 done"],
            "host 192.0.2.12 done",
            "<<OUTPUT_IP_ADDRESS_1>>",
        ),
        (
            ["born 01/02/19", "90 done"],
            "born 01/02/1990 done",
            "<<OUTPUT_DATE_OF_BIRTH_1>>",
        ),
        (
            ["My name is Jane Do", "e."],
            "My name is Jane Doe.",
            "<<OUTPUT_NAME_1>>",
        ),
    ],
)
def test_valid_prefix_chunk_split_keeps_first_placeholder(
    mode: str, chunks: list[str], text: str, placeholder: str
) -> None:
    pipeline = GuardrailsPipeline(redact_output=True)
    expected = pipeline.post_process(text).final_text
    events = list(pipeline.stream_output(chunks, mode=mode))
    blob = _stream_blob(events)
    assert placeholder in expected
    assert events[-1].text == expected
    assert "".join(event.chunk for event in events) == expected
    assert placeholder.replace("_1>>", "_2>>") not in blob


def test_ordinary_prose_detect_hold_stays_bounded() -> None:
    prose = "the quick brown fox jumps over the lazy dog. " * 12
    redactor = _stream_scan.StreamRedactor()
    held = 0
    for index in range(0, len(prose), 4):
        redactor.feed(prose[index : index + 4])
        held = max(held, redactor.length - redactor.released)
    holdback = _stream_scan.StreamRedactor()
    held_holdback = 0
    for index in range(0, len(prose), 4):
        holdback.feed(prose[index : index + 4], hold=_stream_scan.STREAM_OVERLAP)
        held_holdback = max(held_holdback, holdback.length - holdback.released)
    assert held <= 46
    assert held_holdback >= 200
    assert held < held_holdback
