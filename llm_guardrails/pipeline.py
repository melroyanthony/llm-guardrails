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
import json
from collections.abc import AsyncIterable, AsyncIterator, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import TypeGuard, cast

from pydantic import BaseModel, Field

from llm_guardrails._stream_scan import (
    StreamMemory,
    StreamRedactor,
    overlap_for,
    require_stream_mode,
    tail_window,
)
from llm_guardrails._threads import run_blocking
from llm_guardrails.action_policy import ActionDecision, ActionPolicy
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

    blocked: bool = False
    """If ``True`` an output guard stopped the call. PII stays unrestored."""


class OutputStreamEvent(BaseModel):
    """One chunk of model output after the output guards have seen it.

    ``text`` is the concatenation of chunks so far, before PII restoration.
    When ``redact_output`` is on, ``chunk`` and ``text`` are redacted.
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

    output_validation_enabled: bool = True
    """Run output validation on LLM output."""

    injection_threshold: float = 0.5
    """Score at or above which injection is classified as an injection."""

    injection_blocking: bool = False
    """Block input when the injection score reaches the threshold. Off by default."""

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

    redact_output: bool = False
    """Redact PII and secrets in model output. Off leaves restore unchanged."""

    action_policy: ActionPolicy | None = None
    """Tool-call policy. ``guard_action`` denies every call when this is omitted."""

    def __post_init__(self) -> None:
        """Reject a bad injection threshold, then fill a missing registry."""
        self.injection_threshold = _require_threshold(self.injection_threshold)
        if not isinstance(self.use_ml, bool):
            raise TypeError(f"use_ml must be a bool, not {type(self.use_ml).__name__}")
        if not isinstance(self.redact_output, bool):
            raise TypeError(
                f"redact_output must be a bool, not {type(self.redact_output).__name__}"
            )
        if not isinstance(self.injection_blocking, bool):
            raise TypeError(
                f"injection_blocking must be a bool, not {type(self.injection_blocking).__name__}"
            )
        if (self.injection_model_path is not None or self.pii_model_path is not None) and (
            not self.use_ml
        ):
            raise ValueError("injection_model_path and pii_model_path require use_ml=True")
        if self.registry is not None and (
            self.use_ml
            or self.redact_output
            or self.injection_model_path is not None
            or self.pii_model_path is not None
            or self.action_policy is not None
            or self.injection_blocking
        ):
            raise ValueError(
                "use_ml, redact_output, injection_blocking, and action_policy apply "
                "when the pipeline builds its registry; configure those guards in a "
                "registry you pass"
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
                redact_output=self.redact_output,
                injection_blocking=self.injection_blocking,
            )
            if self.action_policy is not None:
                from llm_guardrails.guards import ActionPolicyGuard

                self.registry.register(ActionPolicyGuard(self.action_policy))

    def guard_action(self, call: object) -> ActionDecision:
        """Check one tool or MCP call. A missing policy denies the call."""
        with observe_guard("action_policy") as observation:
            decision = self._guard_action(call)
            observation.blocked = not decision.allowed
            return decision

    def _guard_action(self, call: object) -> ActionDecision:
        assert self.registry is not None
        guards = self.registry.for_stage(GuardStage.ACTION)
        if not guards:
            return ActionDecision(allowed=False, reasons=["no action policy is configured"])
        if not isinstance(call, dict):
            return ActionDecision(allowed=False, reasons=["tool call must be an object"])
        try:
            text = json.dumps(call, allow_nan=False)
        except (TypeError, ValueError):
            return ActionDecision(allowed=False, reasons=["tool call is not valid JSON"])
        reasons: list[str] = []
        allowed = True
        context = self._context()
        for guard in guards:
            result = guard.check(text, context=context)
            if not result.passed:
                allowed = False
                if result.reason:
                    reasons.append(result.reason)
                if result.blocks:
                    break
            text = result.text
        return ActionDecision(allowed=allowed, reasons=reasons)

    async def guard_action_async(self, call: object) -> ActionDecision:
        """Async ``guard_action``. The result matches the sync call."""
        return await run_blocking(self.guard_action, call)

    def register(self, guard: Guard) -> None:
        """Add a guard to this pipeline's registry."""
        assert self.registry is not None
        self.registry.register(guard)

    # ------------------------------------------------------------------
    # Pre-processing (input guardrails)
    # ------------------------------------------------------------------

    def pre_process(
        self,
        text: str,
        pii_mapping: dict[str, str] | None = None,
    ) -> PreProcessResult:
        """Run input-side guards in registry order.

        Built-in PII redaction runs before injection detection when both
        are enabled. Injection scores the raw input, not the redacted
        placeholders. ``sanitised_text`` stays redacted even when a later
        guard blocks. A later guard can still block a clean injection
        score. Pass ``pii_mapping`` from an earlier turn to keep
        placeholders stable across a conversation.
        """
        context = self._context(pii_mapping)
        context.raw_text = text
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

    async def pre_process_async(
        self,
        text: str,
        pii_mapping: dict[str, str] | None = None,
    ) -> PreProcessResult:
        """Async ``pre_process``. The result matches the sync call."""
        return await run_blocking(self.pre_process, text, pii_mapping)

    # ------------------------------------------------------------------
    # Post-processing (output guardrails)
    # ------------------------------------------------------------------

    def post_process(
        self,
        text: str,
        pii_mapping: dict[str, str] | None = None,
    ) -> PostProcessResult:
        """Run output-side guards, then restore PII when a map is present.

        Custom output guards run before restore. A block skips restore and
        sets ``blocked``.
        """
        context = self._context(pii_mapping)
        final_text, results, blocked = self._run(GuardStage.OUTPUT, text, context, restore=True)
        validation = empty_validation()
        for result in results:
            found_validation = result.extra.get("validation")
            if isinstance(found_validation, ValidationResult):
                validation = found_validation
        return PostProcessResult(
            final_text=final_text,
            validation=validation,
            blocked=blocked,
        )

    async def post_process_async(
        self,
        text: str,
        pii_mapping: dict[str, str] | None = None,
    ) -> PostProcessResult:
        """Async ``post_process``. The result matches the sync call."""
        return await run_blocking(self.post_process, text, pii_mapping)

    def stream_output(
        self, chunks: Iterable[str], *, mode: str = "detect"
    ) -> Iterator[OutputStreamEvent]:
        """Check each chunk of model output against the output guards.

        ``mode`` is ``detect`` or ``holdback``. Detect yields each chunk as it
        arrives. Holdback keeps an overlap tail unreleased until the next
        chunk or the end of the stream, and scans that tail before release.
        When ``redact_output`` is on, both modes hold an unstable tail and
        emit redacted text. The held tail is flushed when the stream ends.

        Each chunk scans a tail window: the new chunk plus an overlap of
        earlier characters. The overlap is wide enough for the builtin
        phrases and the configured keywords, so a pattern split across the
        chunk boundary is still inside the window. ``max_length`` uses the
        accumulated byte length. A required keyword fails until a tail window
        has contained it. Builtin validation does not stop the stream.

        When the source ends, detect yields one more event with the
        full-text results. With redaction off, that completion chunk is
        empty. With redaction on, it carries any held redacted tail.
        A chunk event is not rewritten after it is yielded. The iterator
        yields the event for a chunk that a guard
        blocks, then returns before reading the next chunk. ``pii_restore``
        does not run. A chunk that is not ``str`` raises ``TypeError``. A
        source is closed when a guard blocks or the caller closes this
        generator. A stream that runs to the end leaves the source open.

        If a guard raises mid-stream, the source is left open. That follows
        from closing the source only on a block or a consumer close.
        """
        scan = _OutputStream(self, mode)
        iterator = iter(chunks)
        try:
            for chunk in iterator:
                event = scan.push(chunk)
                if event is None:
                    continue
                yield event
                if event.blocked:
                    _close_iterator(iterator)
                    return
            final = scan.finish()
            if final is not None:
                yield final
        except GeneratorExit:
            _close_iterator(iterator)
            raise

    async def stream_output_async(
        self, chunks: AsyncIterable[str] | Iterable[str], *, mode: str = "detect"
    ) -> AsyncIterator[OutputStreamEvent]:
        """Async ``stream_output``.

        ``chunks`` may be an async iterator or a plain iterator. ``mode`` is
        the same ``detect`` or ``holdback`` choice as ``stream_output``.
        Chunk checks use the same tail window, and the end of the stream runs
        the full-text output checks. Builtin validation does not stop the
        stream. A blocking guard yields its event, then the iterator returns
        before the next chunk. A chunk that is not ``str`` raises
        ``TypeError``. Each plain iterator item is fetched off the event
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
        scan = _OutputStream(self, mode)
        if _is_async_iterable(chunks):
            early = False
            try:
                async for chunk in chunks:
                    event = await asyncio.to_thread(scan.push, chunk)
                    if event is None:
                        continue
                    yield event
                    if event.blocked:
                        early = True
                        return
                final = await asyncio.to_thread(scan.finish)
                if final is not None:
                    yield final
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
                    final = await asyncio.to_thread(scan.finish)
                    if final is not None:
                        yield final
                    return
                event = await asyncio.to_thread(scan.push, item)
                if event is None:
                    continue
                yield event
                if event.blocked:
                    _close_iterator(iterator)
                    return
        except GeneratorExit:
            _close_iterator(iterator)
            raise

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


class _OutputStream:
    """One streaming output scan. Detect yields every chunk. Holdback does not."""

    def __init__(self, pipeline: GuardrailsPipeline, mode: str) -> None:
        self.pipeline = pipeline
        self.mode = require_stream_mode(mode)
        self.overlap = overlap_for(pipeline.validation_rules)
        self.parts: list[str] = []
        self.received = ""
        self.released = ""
        self.held = ""
        self.memory = StreamMemory()
        self.last: OutputStreamEvent | None = None
        self.redactor = _stream_redactor(pipeline)

    def push(self, chunk: object) -> OutputStreamEvent | None:
        if not isinstance(chunk, str):
            raise TypeError(f"stream chunk must be str, not {type(chunk).__name__}")
        self.parts.append(chunk)
        self.memory.byte_length += len(chunk.encode("utf-8"))
        if self.redactor is not None:
            window = tail_window(
                _tail_text(self.parts, self.overlap + len(chunk)), chunk, self.overlap
            )
            return self._push_redacted(chunk, window)
        self.received += chunk
        received = self.received
        window = tail_window(received, chunk, self.overlap)
        if self.mode == "detect":
            event = self._check(chunk, received, received, window)
            self.last = event
            return event
        self.held += chunk
        event = self._check("", self.released, received, window)
        if event.blocked:
            self.last = event
            return event
        if len(self.held) <= self.overlap:
            return None
        release = self.held[: len(self.held) - self.overlap]
        self.held = self.held[len(self.held) - self.overlap :]
        self.released += release
        released = OutputStreamEvent(
            chunk=release,
            text=self.released,
            blocked=False,
            results=event.results,
        )
        self.last = released
        return released

    def finish(self) -> OutputStreamEvent | None:
        if not self.parts:
            return None
        if self.redactor is not None:
            return self._finish_redacted("".join(self.parts))
        received = self.received
        if self.mode == "holdback":
            event = self._check("", self.released, received, received, complete=True)
            if event.blocked:
                self.last = event
                return event
            chunk = self.held
            self.released += self.held
            self.held = ""
            released = OutputStreamEvent(
                chunk=chunk,
                text=self.released,
                blocked=False,
                results=event.results,
            )
            self.last = released
            return released
        if self.last is None or self.last.blocked:
            return None
        event = self._check("", received, received, received, complete=True)
        self.last = event
        return event

    def _push_redacted(self, chunk: str, window: str) -> OutputStreamEvent | None:
        assert self.redactor is not None
        hold = self.overlap if self.mode == "holdback" else 0
        piece = self.redactor.feed(chunk, hold=hold)
        preview = self.redactor.preview()
        self.memory.redacted_text = preview
        shown = self.redactor.emitted
        event = self._check(piece, shown, preview, window)
        if event.blocked:
            self.last = event
            return event
        if not piece:
            return None
        self.last = event
        return event

    def _finish_redacted(self, received: str) -> OutputStreamEvent | None:
        assert self.redactor is not None
        if self.mode == "detect" and self.last is not None and self.last.blocked:
            return None
        preview = self.redactor.preview(complete=True)
        self.memory.redacted_text = preview
        probe = self._check(
            "",
            preview,
            preview,
            received,
            complete=True,
        )
        if probe.blocked:
            self.last = probe
            return probe
        piece = self.redactor.finish()
        self.memory.redacted_text = self.redactor.emitted
        event = self._check(
            piece if self.mode == "holdback" or piece else "",
            self.redactor.emitted,
            self.redactor.emitted,
            received,
            complete=True,
        )
        self.last = event
        return event

    def _check(
        self,
        chunk: str,
        shown: str,
        received: str,
        window: str,
        *,
        complete: bool = False,
    ) -> OutputStreamEvent:
        context = self.pipeline._context()
        context.stream_window = None if complete else window
        context.stream_complete = complete
        context.stream_scan = self.memory
        _current, results, blocked = self.pipeline._run(
            GuardStage.OUTPUT,
            received,
            context,
            restore=False,
        )
        return OutputStreamEvent(chunk=chunk, text=shown, blocked=blocked, results=results)


def _tail_text(parts: list[str], keep: int) -> str:
    """Join only the suffix needed for a tail window."""
    if keep <= 0:
        return ""
    pieces: list[str] = []
    size = 0
    for part in reversed(parts):
        pieces.append(part)
        size += len(part)
        if size >= keep:
            break
    text = "".join(reversed(pieces))
    if len(text) <= keep:
        return text
    return text[-keep:]


def _stream_redactor(pipeline: GuardrailsPipeline) -> StreamRedactor | None:
    assert pipeline.registry is not None
    for guard in pipeline.registry.for_stage(GuardStage.OUTPUT):
        if guard.name != "output_redact":
            continue
        redactor = guard._redactor  # type: ignore[attr-defined]
        return StreamRedactor(redactor.allow_entities, redactor.deny_entities, redactor._stage)
    return None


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
