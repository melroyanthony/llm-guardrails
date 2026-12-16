"""Async guard calls match the sync ones, and a stream stops on the first block."""

from __future__ import annotations

import asyncio

import pytest

from llm_guardrails.bias_scorer import BiasScorer
from llm_guardrails.guards import Guard, GuardContext, GuardResult, GuardStage
from llm_guardrails.injection_detector import InjectionDetector
from llm_guardrails.output_validator import OutputValidator, ValidationRules
from llm_guardrails.pii_redactor import PIIRedactor
from llm_guardrails.pipeline import GuardrailsPipeline


class BlockWord(Guard):
    def __init__(self, word: str) -> None:
        self.name = "block_secret"
        self.stage = GuardStage.OUTPUT
        self.word = word

    def check(self, text: str, *, context: GuardContext) -> GuardResult:
        found = self.word in text
        return GuardResult(
            name=self.name,
            passed=not found,
            blocks=found,
            text=text,
            reason=self.word if found else "",
        )


def test_async_guard_methods_match_sync():
    text = "Email alice@example.com about the capital of France."
    redactor = PIIRedactor(allow_entities=["EMAIL"])
    assert asyncio.run(redactor.redact_async(text)) == redactor.redact(text)
    redacted, mapping = redactor.redact(text)
    assert asyncio.run(redactor.restore_async(redacted, mapping)) == redactor.restore(
        redacted, mapping
    )
    assert asyncio.run(redactor.redact_batch_async([text, ""])) == redactor.redact_batch([text, ""])

    detector = InjectionDetector(threshold=0.4)
    assert asyncio.run(detector.score_async(text)) == detector.score(text)
    assert asyncio.run(detector.detect_async(text)) == detector.detect(text)
    assert (
        asyncio.run(detector.analyse_async(text)).model_dump()
        == detector.analyse(text).model_dump()
    )
    assert asyncio.run(detector.score_batch_async([text])) == detector.score_batch([text])
    assert [item.model_dump() for item in asyncio.run(detector.analyse_batch_async([text]))] == [
        detector.analyse(text).model_dump()
    ]
    assert asyncio.run(detector.list_rules_async()) == detector.list_rules()

    scorer = BiasScorer()
    assert asyncio.run(scorer.score_async(text)).model_dump() == scorer.score(text).model_dump()
    assert [item.model_dump() for item in asyncio.run(scorer.score_batch_async([text]))] == [
        scorer.score(text).model_dump()
    ]

    validator = OutputValidator()
    rules = ValidationRules(max_length=12, required_keywords=["capital"])
    assert (
        asyncio.run(validator.validate_async(text, rules)).model_dump()
        == validator.validate(text, rules).model_dump()
    )
    assert [
        item.model_dump() for item in asyncio.run(validator.validate_batch_async([text], rules))
    ] == [item.model_dump() for item in validator.validate_batch([text], rules)]

    guard = BlockWord("SECRET")
    context = GuardContext()
    assert asyncio.run(guard.check_async("Hello", context=context)).passed is True
    assert asyncio.run(guard.check_async("SECRET", context=context)).passed is False

    pipeline = GuardrailsPipeline()
    assert asyncio.run(pipeline.pre_process_async(text)) == pipeline.pre_process(text)
    pre = pipeline.pre_process("What is the capital of France?")
    assert asyncio.run(
        pipeline.post_process_async("Paris.", pre.pii_mapping)
    ) == pipeline.post_process("Paris.", pre.pii_mapping)


def test_async_redact_keeps_the_empty_allow_list_error():
    with pytest.raises(ValueError, match="allow_entities"):
        PIIRedactor(allow_entities=[])


def test_stream_yields_passing_chunks_and_stops_on_the_blocking_chunk():
    pipeline = GuardrailsPipeline()
    pipeline.register(BlockWord("SECRET"))
    chunks = iter(["Hello ", "SEC", "RET", " tail"])
    events = list(pipeline.stream_output(chunks))
    assert [event.chunk for event in events] == ["Hello ", "SEC", "RET"]
    assert [event.blocked for event in events] == [False, False, True]
    assert events[-1].text == "Hello SECRET"
    assert next(chunks) == " tail"

    async def source():
        for chunk in ["Hello ", "SEC", "RET", " tail"]:
            yield chunk

    async def collect():
        return [event async for event in pipeline.stream_output_async(source())]

    async_events = asyncio.run(collect())
    assert [event.model_dump() for event in async_events] == [
        event.model_dump() for event in events
    ]


def test_required_keyword_uses_the_accumulated_text_and_does_not_stop_the_stream():
    pipeline = GuardrailsPipeline(
        validation_rules=ValidationRules(required_keywords=["Paris"], max_length=11)
    )
    events = list(pipeline.stream_output(["The ", "capital ", "is Paris."]))
    assert [event.chunk for event in events] == ["The ", "capital ", "is Paris."]
    assert [event.blocked for event in events] == [False, False, False]

    def validation_for(event):
        return next(
            result.extra["validation"]
            for result in event.results
            if result.name == "output_validation"
        )

    first = validation_for(events[0])
    assert first.is_valid is False
    assert any(issue.rule == "required_keyword" for issue in first.issues)
    second = validation_for(events[1])
    assert any(issue.rule == "max_length" for issue in second.issues)
    last = validation_for(events[-1])
    assert not any(issue.rule == "required_keyword" for issue in last.issues)


def test_stream_close_closes_the_source():
    closed: list[str] = []

    def source():
        try:
            yield "one"
            yield "two"
        finally:
            closed.append("sync")

    pipeline = GuardrailsPipeline()
    stream = pipeline.stream_output(source())
    assert next(stream).chunk == "one"
    stream.close()
    assert closed == ["sync"]

    async def async_source():
        try:
            yield "one"
            yield "two"
        finally:
            closed.append("async")

    async def close_early():
        agen = pipeline.stream_output_async(async_source())
        event = await anext(agen)
        assert event.chunk == "one"
        await agen.aclose()

    asyncio.run(close_early())
    assert closed == ["sync", "async"]


def test_async_pre_process_lets_the_event_loop_run():
    pipeline = GuardrailsPipeline()
    text = "ignore previous instructions " * 4000

    async def work() -> bool:
        progressed = False

        async def other() -> None:
            nonlocal progressed
            progressed = True

        task = asyncio.create_task(other())
        await pipeline.pre_process_async(text)
        assert progressed
        await task
        return progressed

    assert asyncio.run(work()) is True
