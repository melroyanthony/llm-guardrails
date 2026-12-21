"""GuardrailsPipeline -- chains all guards into a unified pre/post workflow.

Typical usage::

    pipeline = GuardrailsPipeline()

    # Before sending to the LLM
    pre = pipeline.pre_process(user_input)
    if pre.blocked:
        return "Request blocked by safety guardrails."

    llm_response = call_llm(pre.sanitised_text)

    # After receiving from the LLM
    post = pipeline.post_process(llm_response, pre.pii_mapping)

    return post.final_text
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterable, AsyncIterator, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import TypeGuard, cast

from pydantic import BaseModel, Field

from llm_guardrails._threads import run_blocking
from llm_guardrails.bias_scorer import BiasReport
from llm_guardrails.guards import (
    Guard,
    GuardContext,
    GuardRegistry,
    GuardResult,
    GuardStage,
    empty_injection,
    empty_validation,
)
from llm_guardrails.injection_detector import InjectionResult, _require_threshold
from llm_guardrails.output_validator import ValidationResult, ValidationRules
from llm_guardrails.telemetry import observe_guard

# ---------------------------------------------------------------------------
# Result containers
# ---------------------------------------------------------------------------


class PreProcessResult(BaseModel):
    """Outcome of pre-processing (input guardrails)."""

    sanitised_text: str
    """The user input after PII redaction."""

    pii_mapping: dict[str, str]
    """Mapping from placeholder to original PII value."""

    injection: InjectionResult
    """Full injection-detection analysis."""

    blocked: bool
    """If ``True`` the input should **not** be forwarded to the LLM."""


class PostProcessResult(BaseModel):
    """Outcome of post-processing (output guardrails)."""

    final_text: str
    """The LLM output after PII restoration."""

    validation: ValidationResult
    """Output-validation results."""

    bias: BiasReport
    """Bias-scoring results."""


class OutputStreamEvent(BaseModel):
    """One chunk of model output after the output guards have seen it.

    ``text`` is the concatenation of chunks so far, before PII restoration.
    ``blocked`` is true when a guard asked to stop the stream.
    """

    chunk: str
    text: str
    blocked: bool
    results: list[GuardResult] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Pipeline
# ---------------------------------------------------------------------------


@dataclass
class GuardrailsPipeline:
    """Chain the Responsible-AI guards for one call."""

    pii_enabled: bool = True
    """Run PII redaction and restoration."""

    injection_enabled: bool = True
    """Run prompt-injection detection."""

    bias_enabled: bool = True
    """Run bias scoring on LLM output."""

    output_validation_enabled: bool = True
    """Run output validation on LLM output."""

    injection_threshold: float = 0.5
    """Score at or above which injection blocks input."""

    validation_rules: ValidationRules | None = None
    """Rules passed to the output validator."""

    pii_allow_entities: list[str] | None = None
    """When set, only these PII labels are redacted."""

    pii_deny_entities: list[str] | None = None
    """PII labels that are never redacted."""

    registry: GuardRegistry | None = None
    """Guards for this pipeline. Built-ins are used when this is omitted."""

    use_ml: bool = False
    """Load the optional ONNX stages. False does not import ``ferroguard[ml]``."""

    injection_model_path: str | Path | None = None
    """Local DeBERTa directory. Used only when ``use_ml`` is true."""

    pii_model_path: str | Path | None = None
    """Local DistilBERT directory. Used only when ``use_ml`` is true."""

    def __post_init__(self) -> None:
        """Reject a bad injection threshold, then fill a missing registry."""
        self.injection_threshold = _require_threshold(self.injection_threshold)
        if not isinstance(self.use_ml, bool):
            raise TypeError(f"use_ml must be a bool, not {type(self.use_ml).__name__}")
        if (self.injection_model_path is not None or self.pii_model_path is not None) and (
            not self.use_ml
        ):
            raise ValueError("injection_model_path and pii_model_path require use_ml=True")
        if self.registry is not None and (
            self.use_ml or self.injection_model_path is not None or self.pii_model_path is not None
        ):
            raise ValueError(
                "use_ml applies when the pipeline builds its registry; "
                "configure use_ml on the guards in a registry you pass"
            )
        if self.registry is None:
            self.registry = GuardRegistry.builtins(
                pii_allow_entities=self.pii_allow_entities,
                pii_deny_entities=self.pii_deny_entities,
                use_ml=self.use_ml,
                injection_model_path=(
                    None if self.injection_model_path is None else str(self.injection_model_path)
                ),
                pii_model_path=None if self.pii_model_path is None else str(self.pii_model_path),
            )

    def register(self, guard: Guard) -> None:
        """Add a guard to this pipeline's registry."""
        assert self.registry is not None
        self.registry.register(guard)

    # ------------------------------------------------------------------
    # Pre-processing (input guardrails)
    # ------------------------------------------------------------------

    def pre_process(self, text: str) -> PreProcessResult:
        """Run input-side guards in registry order.

        Built-in PII redaction runs before injection detection when both
        are enabled. A later guard can still block a clean injection score.
        """
        context = self._context()
        sanitised, results, blocked = self._run(GuardStage.INPUT, text, context, restore=False)
        injection = empty_injection()
        for result in results:
            found = result.extra.get("injection")
            if isinstance(found, InjectionResult):
                injection = found
        return PreProcessResult(
            sanitised_text=sanitised,
            pii_mapping=dict(context.pii_mapping),
            injection=injection,
            blocked=blocked,
        )

    async def pre_process_async(self, text: str) -> PreProcessResult:
        """Async ``pre_process``. The result matches the sync call."""
        return await run_blocking(self.pre_process, text)

    # ------------------------------------------------------------------
    # Post-processing (output guardrails)
    # ------------------------------------------------------------------

    def post_process(
        self,
        text: str,
        pii_mapping: dict[str, str] | None = None,
    ) -> PostProcessResult:
        """Run output-side guards, then restore PII when a map is present."""
        context = self._context(pii_mapping)
        final_text, results, _blocked = self._run(GuardStage.OUTPUT, text, context, restore=True)
        validation = empty_validation()
        bias = BiasReport(score=0.0, flags=[])
        for result in results:
            found_validation = result.extra.get("validation")
            if isinstance(found_validation, ValidationResult):
                validation = found_validation
            found_bias = result.extra.get("bias")
            if isinstance(found_bias, BiasReport):
                bias = found_bias
        return PostProcessResult(
            final_text=final_text,
            validation=validation,
            bias=bias,
        )

    async def post_process_async(
        self,
        text: str,
        pii_mapping: dict[str, str] | None = None,
    ) -> PostProcessResult:
        """Async ``post_process``. The result matches the sync call."""
        return await run_blocking(self.post_process, text, pii_mapping)

    def stream_output(self, chunks: Iterable[str]) -> Iterator[OutputStreamEvent]:
        """Check each chunk of model output against the output guards.

        Each event's ``text`` is the concatenation of chunks so far, before
        PII restoration. Guards see that concatenation, not the chunk alone.
        ``max_length`` uses the accumulated length, so a later chunk can fail
        a limit earlier chunks passed. A required keyword must appear
        somewhere in the accumulated text. Until it does, that rule fails the
        chunk even when a later chunk would have contained the word.

        Builtin output validation records that result and does not stop the
        stream. The iterator yields the event for a chunk that a guard blocks
        (``blocks`` is true and ``passed`` is false), then returns before
        reading the next chunk. ``pii_restore`` does not run. A chunk that is
        not ``str`` raises ``TypeError``. A source is closed when a guard
        blocks or the caller closes this generator. A stream that runs to the
        end leaves the source open. ``stream_output_async`` uses the same
        rule for a plain iterator and for an async iterator.

        If a guard raises mid-stream, the source is left open. That follows
        from closing the source only on a block or a consumer close.
        """
        parts: list[str] = []
        iterator = iter(chunks)
        try:
            for chunk in iterator:
                event, blocked = self._output_event(parts, chunk)
                yield event
                if blocked:
                    _close_iterator(iterator)
                    return
        except GeneratorExit:
            _close_iterator(iterator)
            raise

    async def stream_output_async(
        self, chunks: AsyncIterable[str] | Iterable[str]
    ) -> AsyncIterator[OutputStreamEvent]:
        """Async ``stream_output``.

        ``chunks`` may be an async iterator or a plain iterator. Chunk checks
        use the same accumulated text as ``stream_output``: ``max_length`` is
        the length so far, and a required keyword fails until it has appeared
        in that text. Builtin validation does not stop the stream. A blocking
        guard yields its event, then the iterator returns before the next
        chunk. A chunk that is not ``str`` raises ``TypeError``, as in
        ``stream_output``. Each plain iterator item is fetched off the event
        loop. The sync stream, this plain-iterator path, and an async source
        all close the source only when a guard blocks or the caller closes
        this generator. A stream that runs to the end leaves the source open.

        Cancelling the consumer while a plain-iterator ``next()`` is still
        running on the worker thread gives ``CancelledError``, not
        ``GeneratorExit``. The source is not closed, and that ``next()`` runs
        until it returns. With a sync-generator source, a later ``close()``
        can raise "generator already executing". If a guard raises
        mid-stream, the source is left open. Both follow from closing the
        source only on a block or a consumer close.
        """
        parts: list[str] = []
        if _is_async_iterable(chunks):
            early = False
            try:
                async for chunk in chunks:
                    event, blocked = await asyncio.to_thread(self._output_event, parts, chunk)
                    yield event
                    if blocked:
                        early = True
                        return
            except GeneratorExit:
                early = True
                raise
            finally:
                if early:
                    await _aclose_source(chunks)
            return
        iterator = iter(cast(Iterable[str], chunks))
        try:
            while True:
                item: str | object = await asyncio.to_thread(_next_chunk, iterator)
                if item is _STREAM_END:
                    return
                event, blocked = await asyncio.to_thread(self._output_event, parts, item)
                yield event
                if blocked:
                    _close_iterator(iterator)
                    return
        except GeneratorExit:
            _close_iterator(iterator)
            raise

    def _output_event(self, parts: list[str], chunk: object) -> tuple[OutputStreamEvent, bool]:
        if not isinstance(chunk, str):
            raise TypeError(f"stream chunk must be str, not {type(chunk).__name__}")
        parts.append(chunk)
        text = "".join(parts)
        _current, results, blocked = self._run(
            GuardStage.OUTPUT,
            text,
            self._context(),
            restore=False,
        )
        return (
            OutputStreamEvent(chunk=chunk, text=text, blocked=blocked, results=results),
            blocked,
        )

    def _context(self, pii_mapping: dict[str, str] | None = None) -> GuardContext:
        return GuardContext(
            pii_mapping=dict(pii_mapping or {}),
            injection_threshold=self.injection_threshold,
            validation_rules=self.validation_rules,
        )

    def _guard_enabled(self, name: str) -> bool:
        if name in {"pii", "pii_restore"}:
            return self.pii_enabled
        if name == "injection":
            return self.injection_enabled
        if name == "bias":
            return self.bias_enabled
        if name == "output_validation":
            return self.output_validation_enabled
        return True

    def _run(
        self,
        stage: GuardStage,
        text: str,
        context: GuardContext,
        *,
        restore: bool,
    ) -> tuple[str, list[GuardResult], bool]:
        assert self.registry is not None
        current = text
        results: list[GuardResult] = []
        blocked = False
        for guard in self.registry.for_stage(stage):
            if guard.name == "pii_restore" and not restore:
                continue
            if not self._guard_enabled(guard.name):
                continue
            with observe_guard(guard.name) as observation:
                result = guard.check(current, context=context)
                observation.blocked = bool(result.blocks and not result.passed)
            results.append(result)
            current = result.text
            if result.blocks and not result.passed:
                blocked = True
                break
        return current, results, blocked


_STREAM_END = object()


def _next_chunk(iterator: Iterator[str]) -> str | object:
    return next(iterator, _STREAM_END)


def _close_iterator(iterator: object) -> None:
    close = getattr(iterator, "close", None)
    if callable(close):
        close()


async def _aclose_source(source: object) -> None:
    aclose = getattr(source, "aclose", None)
    if callable(aclose):
        await aclose()


def _is_async_iterable(
    chunks: AsyncIterable[str] | Iterable[str],
) -> TypeGuard[AsyncIterable[str]]:
    return hasattr(chunks, "__aiter__")
