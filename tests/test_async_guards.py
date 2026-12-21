"""Async guard calls match the sync ones, and a stream stops on the first block."""

from __future__ import annotations

import asyncio
import threading
import time

import pytest

from llm_guardrails.bias_scorer import BiasScorer
from llm_guardrails.guards import Guard, GuardContext, GuardRegistry, GuardResult, GuardStage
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
    assert [event.chunk for event in events] == ["The ", "capital ", "is Paris.", ""]
    assert [event.blocked for event in events] == [False, False, False, False]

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


class _OpenSource:
    """Iterator with ``close``, like a file the caller still owns."""

    def __init__(self, chunks: list[str]) -> None:
        self._chunks = list(chunks)
        self.closed = False

    def __iter__(self) -> _OpenSource:
        return self

    def __next__(self) -> str:
        if self.closed:
            raise RuntimeError("closed")
        if not self._chunks:
            raise StopIteration
        return self._chunks.pop(0)

    def close(self) -> None:
        self.closed = True

    def read_more(self) -> str:
        if self.closed:
            raise RuntimeError("closed")
        return "usable"


class _BlockingSource:
    """``next`` sleeps so a caller on the event loop would stall."""

    def __init__(self) -> None:
        self._chunks = ["one", "two"]
        self.in_next = False
        self.saw_loop_during_next = False

    def __iter__(self) -> _BlockingSource:
        return self

    def __next__(self) -> str:
        self.in_next = True
        try:
            time.sleep(0.05)
            if not self._chunks:
                raise StopIteration
            return self._chunks.pop(0)
        finally:
            self.in_next = False


def test_block_closes_a_file_like_source():
    pipeline = GuardrailsPipeline()
    pipeline.register(BlockWord("SECRET"))
    source = _OpenSource(["Hello ", "SECRET", " tail"])
    events = list(pipeline.stream_output(source))
    assert events[-1].blocked is True
    assert source.closed is True

    async def collect() -> None:
        again = _OpenSource(["Hello ", "SECRET", " tail"])
        found = [event async for event in pipeline.stream_output_async(again)]
        assert found[-1].blocked is True
        assert again.closed is True

    asyncio.run(collect())


def test_non_str_chunk_raises_type_error():
    pipeline = GuardrailsPipeline(registry=GuardRegistry())
    with pytest.raises(TypeError, match="must be str, not bytes"):
        list(pipeline.stream_output(["ok", b"bytes"]))
    with pytest.raises(TypeError, match="must be str, not NoneType"):
        list(pipeline.stream_output([None]))

    async def collect(chunks: object) -> list[str]:
        return [event.chunk async for event in pipeline.stream_output_async(chunks)]  # type: ignore[arg-type]

    async def async_none():
        yield "ok"
        yield None

    with pytest.raises(TypeError, match="must be str, not NoneType"):
        asyncio.run(collect(["ok", None]))
    with pytest.raises(TypeError, match="must be str, not NoneType"):
        asyncio.run(collect(async_none()))


class _AsyncSource:
    """Async iterator that records ``aclose`` separately from exhaustion."""

    def __init__(self, chunks: list[str]) -> None:
        self._chunks = list(chunks)
        self.aclose_calls = 0

    def __aiter__(self) -> _AsyncSource:
        return self

    async def __anext__(self) -> str:
        if not self._chunks:
            raise StopAsyncIteration
        return self._chunks.pop(0)

    async def aclose(self) -> None:
        self.aclose_calls += 1


def test_async_source_closes_only_on_early_exit():
    pipeline = GuardrailsPipeline()

    async def finished() -> _AsyncSource:
        source = _AsyncSource(["one", "two"])
        found = [event.chunk async for event in pipeline.stream_output_async(source)]
        assert found == ["one", "two", ""]
        return source

    done = asyncio.run(finished())
    assert done.aclose_calls == 0

    pipeline.register(BlockWord("SECRET"))

    async def blocked() -> _AsyncSource:
        source = _AsyncSource(["Hello ", "SECRET", " tail"])
        found = [event async for event in pipeline.stream_output_async(source)]
        assert found[-1].blocked is True
        assert found[-1].text == "Hello SECRET"
        return source

    stopped = asyncio.run(blocked())
    assert stopped.aclose_calls == 1

    async def closed_by_consumer() -> _AsyncSource:
        source = _AsyncSource(["one", "two"])
        agen = pipeline.stream_output_async(source)
        event = await anext(agen)
        assert event.chunk == "one"
        await agen.aclose()
        return source

    closed = asyncio.run(closed_by_consumer())
    assert closed.aclose_calls == 1


def test_finished_stream_leaves_a_file_like_source_open():
    pipeline = GuardrailsPipeline()
    source = _OpenSource(["Hello ", "there"])
    events = list(pipeline.stream_output(source))
    assert [event.chunk for event in events] == ["Hello ", "there", ""]
    assert source.closed is False
    assert source.read_more() == "usable"

    async def collect() -> None:
        again = _OpenSource(["Hello ", "there"])
        found = [event.chunk async for event in pipeline.stream_output_async(again)]
        assert found == ["Hello ", "there", ""]
        assert again.closed is False
        assert again.read_more() == "usable"

    asyncio.run(collect())


def test_blocking_iterator_does_not_stall_the_event_loop():
    pipeline = GuardrailsPipeline(registry=GuardRegistry())
    source = _BlockingSource()

    async def watch() -> None:
        while True:
            if source.in_next:
                source.saw_loop_during_next = True
                return
            await asyncio.sleep(0)

    async def collect() -> list[str]:
        watcher = asyncio.create_task(watch())
        await asyncio.sleep(0)
        chunks = [event.chunk async for event in pipeline.stream_output_async(source)]
        watcher.cancel()
        return chunks

    assert asyncio.run(collect()) == ["one", "two", ""]
    assert source.saw_loop_during_next is True


def test_async_pre_process_runs_off_the_loop_thread():
    class Probe(Guard):
        def __init__(self) -> None:
            self.name = "probe"
            self.stage = GuardStage.INPUT
            self.ident: int | None = None

        def check(self, text: str, *, context: GuardContext) -> GuardResult:
            self.ident = threading.get_ident()
            return GuardResult(name=self.name, passed=True, blocks=False, text=text)

    pipeline = GuardrailsPipeline(registry=GuardRegistry())
    probe = Probe()
    pipeline.register(probe)

    async def work() -> int:
        await pipeline.pre_process_async("hello")
        return threading.get_ident()

    loop_ident = asyncio.run(work())
    assert probe.ident is not None
    assert probe.ident != loop_ident
