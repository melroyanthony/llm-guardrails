"""Optional OpenTelemetry spans and metrics for one guard call.

``opentelemetry-api`` is the ``otel`` extra. Without that package, recording
is a no-op. With the API and no SDK provider, the API tracer records nothing,
so a process with no collector stays quiet.

None of the well-known ``gen_ai.operation.name`` values describe a local
check, so the value is the guard's registry name. Prompt text, reply text,
and placeholder maps are not attributes.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

# Tests set this false to prove the no-op path without uninstalling the API.
_API = True


class GuardObservation:
    """Set ``blocked`` before the ``observe_guard`` block exits."""

    def __init__(self) -> None:
        """Start with the call not blocked."""
        self.blocked = False


def _otel() -> tuple[Any, Any, Any, Any, Any] | None:
    try:
        from opentelemetry import metrics, trace
        from opentelemetry.trace import SpanKind, Status, StatusCode
    except ImportError:
        return None
    return metrics, trace, SpanKind, Status, StatusCode


def api_installed() -> bool:
    """Whether ``opentelemetry-api`` imported."""
    return _otel() is not None


@contextmanager
def observe_guard(name: str) -> Iterator[GuardObservation]:
    """Time one guard call. A missing API or provider does not raise."""
    observation = GuardObservation()
    loaded = _otel() if _API else None
    if loaded is None:
        yield observation
        return
    metrics, trace, span_kind, status_cls, status_code = loaded
    attributes = {"gen_ai.operation.name": name}
    tracer = trace.get_tracer("llm_guardrails")
    meter = metrics.get_meter("llm_guardrails")
    duration = meter.create_histogram(
        "llm_guardrails.guard.duration",
        unit="s",
        description="Time spent in one guard call.",
    )
    blocks = meter.create_counter(
        "llm_guardrails.guard.blocks",
        description="Guard calls that blocked.",
    )
    started = time.perf_counter()
    with tracer.start_as_current_span(
        f"guard {name}",
        kind=span_kind.INTERNAL,
        attributes=attributes,
    ) as span:
        try:
            yield observation
        except Exception as exc:
            error_type = type(exc).__name__
            span.set_attribute("error.type", error_type)
            span.set_status(status_cls(status_code.ERROR))
            duration.record(
                time.perf_counter() - started,
                {**attributes, "error.type": error_type},
            )
            raise
        duration.record(time.perf_counter() - started, attributes)
        if observation.blocked:
            blocks.add(1, attributes)
