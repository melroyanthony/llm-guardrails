"""Streaming output scans a tail window, then checks the finished text."""

from __future__ import annotations

from llm_guardrails._core import pii_regex_spans
from llm_guardrails._stream_scan import STREAM_OVERLAP
from llm_guardrails.guards import GuardContext, OutputValidationGuard
from llm_guardrails.output_validator import OutputValidator, ValidationRules
from llm_guardrails.pipeline import GuardrailsPipeline


def _validation(event):
    return next(
        result.extra["validation"] for result in event.results if result.name == "output_validation"
    )


def test_blocked_keyword_split_across_chunks_is_reported():
    pipeline = GuardrailsPipeline(
        validation_rules=ValidationRules(blocked_keywords=["SECRET"], check_hallucination=False)
    )
    events = list(pipeline.stream_output(["hello SEC", "RET world"]))
    assert "SECRET" not in events[0].text
    issues = _validation(events[-1]).issues
    assert any(issue.rule == "blocked_keyword" for issue in issues)


def test_required_keyword_split_across_chunks_is_found_at_the_end():
    pipeline = GuardrailsPipeline(
        validation_rules=ValidationRules(required_keywords=["Paris"], check_hallucination=False)
    )
    events = list(pipeline.stream_output(["The capital is Par", "is."]))
    assert any(issue.rule == "required_keyword" for issue in _validation(events[0]).issues)
    assert not any(issue.rule == "required_keyword" for issue in _validation(events[-1]).issues)


def test_detect_mode_yields_each_chunk_immediately():
    pipeline = GuardrailsPipeline()
    events = list(pipeline.stream_output(["SEC", "RET"]))
    assert [event.chunk for event in events] == ["SEC", "RET", ""]
    assert [event.text for event in events] == ["SEC", "SECRET", "SECRET"]


def test_holdback_releases_the_tail_only_when_the_stream_ends():
    pipeline = GuardrailsPipeline(
        validation_rules=ValidationRules(blocked_keywords=["SECRET"], check_hallucination=False)
    )
    events = list(pipeline.stream_output(["SEC", "RET"], mode="holdback"))
    assert len(events) == 1
    assert events[0].text == "SECRET"
    assert any(issue.rule == "blocked_keyword" for issue in _validation(events[0]).issues)


def test_holdback_does_not_release_a_blocking_tail():
    from llm_guardrails.guards import Guard, GuardResult, GuardStage

    class BlockSecret(Guard):
        name = "block_secret"
        stage = GuardStage.OUTPUT

        def check(self, text: str, *, context: GuardContext) -> GuardResult:
            found = "SECRET" in text
            return GuardResult(
                name=self.name,
                passed=not found,
                blocks=found,
                text=text,
                reason="SECRET" if found else "",
            )

    pipeline = GuardrailsPipeline()
    pipeline.register(BlockSecret())
    events = list(pipeline.stream_output(["Hello ", "SEC", "RET", " tail"], mode="holdback"))
    assert events[-1].blocked is True
    assert "SECRET" not in events[-1].text
    assert "tail" not in "".join(event.chunk for event in events)


def test_stream_window_stays_bounded_until_the_final_check(monkeypatch):
    pipeline = GuardrailsPipeline(validation_rules=ValidationRules(check_hallucination=False))
    seen: list[int] = []
    original = OutputValidationGuard.check

    def record(self, text: str, *, context: GuardContext):
        if context.stream_window is not None:
            seen.append(len(context.stream_window))
        else:
            seen.append(len(text))
        return original(self, text, context=context)

    monkeypatch.setattr(OutputValidationGuard, "check", record)
    chunk = "word "
    list(pipeline.stream_output([chunk] * 40))
    assert seen
    assert max(seen[:-1]) <= STREAM_OVERLAP + len(chunk)
    assert seen[-1] == len(chunk) * 40


def test_incremental_consumer_sees_the_completion_check():
    pipeline = GuardrailsPipeline(
        validation_rules=ValidationRules(
            json_schema={"type": "object", "required": ["ok"]},
            check_hallucination=False,
        )
    )
    seen = []
    for event in pipeline.stream_output(['{"ok":', " true}"]):
        seen.append((event.chunk, event.model_dump()))
    assert [chunk for chunk, _dump in seen] == ['{"ok":', " true}", ""]
    final = seen[-1][1]
    validation = next(
        result["extra"]["validation"]
        for result in final["results"]
        if result["name"] == "output_validation"
    )
    assert validation["is_valid"] is True


def test_holdback_withholds_a_tail_that_blocks_only_on_the_final_flush():
    from llm_guardrails.guards import Guard, GuardResult, GuardStage

    class BlockOnComplete(Guard):
        name = "block_complete"
        stage = GuardStage.OUTPUT

        def check(self, text: str, *, context: GuardContext) -> GuardResult:
            found = context.stream_complete
            return GuardResult(
                name=self.name,
                passed=not found,
                blocks=found,
                text=text,
                reason="complete" if found else "",
            )

    pipeline = GuardrailsPipeline()
    pipeline.register(BlockOnComplete())
    events = list(pipeline.stream_output(["held tail"], mode="holdback"))
    assert events[-1].blocked is True
    assert events[-1].chunk == ""
    assert events[-1].text == ""
    assert "held tail" not in events[-1].text


def test_finished_stream_hallucination_matches_the_full_validator():
    text = "I think this is probably maybe correct."
    pipeline = GuardrailsPipeline()
    events = list(pipeline.stream_output(["I think this is ", "probably maybe correct."]))
    expected = OutputValidator().validate(text)
    assert _validation(events[-1]).hallucination_score == expected.hallucination_score


def test_regex_spans_use_character_indices_after_multibyte_text():
    text = "🙂 café 患者 alice@example.com and bob@example.org"
    spans = pii_regex_spans(text)
    assert len(spans) >= 2
    for start, end, _label, matched in spans:
        assert text[start:end] == matched
