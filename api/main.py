"""FastAPI demo service for the LLM Guardrails library.

Run with::

    uvicorn api.main:app --reload

Endpoints
---------
POST /guard/input   -- Run input guardrails (PII redaction + injection detection)
POST /guard/output  -- Run output guardrails (validation + bias scoring + PII restore)
POST /guard/context -- Scan documents, tool results, and MCP payloads
POST /guard/full    -- Full pipeline: input guards -> simulated LLM -> output guards
GET  /health        -- Health check

``/guard/input`` returns an opaque ``pii_mapping_id`` when the map fits:
at most 1024 maps, 262144 UTF-8 bytes in total, 65536 bytes for one map,
and 64 maps for one caller. Expired maps are dropped first. A caller over
the per-caller cap loses that caller's oldest map. Other callers stay put.
If the map still does not fit, the response is HTTP 503 and this call
stores nothing. A stored id stays in this process for
``MAPPING_TTL_SECONDS`` and is popped on the first ``/guard/output`` call.
A missing or evicted id is HTTP 404. It is not shared across workers.

This demo has no authentication. Do not expose it as a public service.
Per-caller limits use the direct socket client IP. ``X-Forwarded-For`` is
ignored unless the socket peer is in ``TRUSTED_PROXY_HOSTS``.
"""

from __future__ import annotations

import math
from importlib.metadata import PackageNotFoundError, version

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from api.body_limit import LimitRequestBody
from api.pii_store import (
    DEFAULT_MAX_BYTES,
    DEFAULT_MAX_ENTRIES,
    DEFAULT_MAX_ENTRY_BYTES,
    DEFAULT_MAX_PER_KEY,
    MappingStore,
    mapping_nbytes,
)
from llm_guardrails.injection_detector import ContextGuardResult, ContextItem, guard_context_async
from llm_guardrails.pipeline import GuardrailsPipeline, PostProcessResult

MAX_TEXT_LENGTH = 8_000
# One request is one retrieval batch. Typical top-k is under 20. 64 is above
# that, and it still stops a client from sending a long list of short strings
# that fits under the 32 KiB body cap.
MAX_CONTEXT_ITEMS = 64
MAX_BODY_BYTES = 32 * 1024
MAPPING_TTL_SECONDS = 15 * 60
MAX_MAPPING_ENTRIES = DEFAULT_MAX_ENTRIES
MAX_MAPPING_BYTES = DEFAULT_MAX_BYTES
MAX_MAPPING_ENTRY_BYTES = DEFAULT_MAX_ENTRY_BYTES
MAX_MAPPING_PER_KEY = DEFAULT_MAX_PER_KEY
# Empty by default. A peer in this set may supply X-Forwarded-For.
TRUSTED_PROXY_HOSTS: frozenset[str] = frozenset()

_pipeline: GuardrailsPipeline | None = None
_store = MappingStore(
    max_entries=MAX_MAPPING_ENTRIES,
    max_bytes=MAX_MAPPING_BYTES,
    max_entry_bytes=MAX_MAPPING_ENTRY_BYTES,
    max_per_key=MAX_MAPPING_PER_KEY,
)


def package_version() -> str:
    """Installed distribution version. Maturin reads it from Cargo.toml."""
    try:
        return version("ferroguard")
    except PackageNotFoundError:
        return "0.0.0"


def get_pipeline() -> GuardrailsPipeline:
    """Build the pipeline on first use, not at import."""
    global _pipeline
    if _pipeline is None:
        _pipeline = GuardrailsPipeline()
    return _pipeline


def reset_for_tests() -> None:
    """Drop the cached pipeline and any stored mappings."""
    global _pipeline, TRUSTED_PROXY_HOSTS
    _pipeline = None
    TRUSTED_PROXY_HOSTS = frozenset()
    _store.clear()


app = FastAPI(
    title="LLM Guardrails API",
    description=(
        "Demo API with no authentication. Do not expose it as a public service. "
        "PII redaction, injection detection, bias scoring, output validation. "
        "PII mappings stay on the server."
    ),
    version=package_version(),
)
app.add_middleware(LimitRequestBody, max_bytes=MAX_BODY_BYTES)


def _json_safe(value: object) -> object:
    """Drop non-finite floats so a 422 body can be serialised."""
    if isinstance(value, float) and not math.isfinite(value):
        if math.isnan(value):
            return "NaN"
        return "Infinity" if value > 0 else "-Infinity"
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_safe(item) for item in value]
    return value


@app.exception_handler(RequestValidationError)
async def validation_errors_are_json(request: object, exc: RequestValidationError) -> JSONResponse:
    """Return a 422 list, with non-finite floats replaced by strings."""
    # Encode first: a validator's ctx holds the exception object. Then scrub
    # non-finite floats, which the encoder leaves in place.
    detail = _json_safe(jsonable_encoder(exc.errors()))
    return JSONResponse(status_code=422, content={"detail": detail})


class _RequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class InputRequest(_RequestModel):
    """User prompt for ``/guard/input``."""

    text: str = Field(..., max_length=MAX_TEXT_LENGTH, description="User prompt to guard.")


class OutputRequest(_RequestModel):
    """Model text, and an optional mapping id, for ``/guard/output``."""

    text: str = Field(
        ...,
        max_length=MAX_TEXT_LENGTH,
        description="LLM-generated output to validate.",
    )
    pii_mapping_id: str | None = Field(
        None,
        description=(
            "Opaque id returned by /guard/input. The placeholder map stays in this "
            f"process for {MAPPING_TTL_SECONDS} seconds. The id works once. "
            "Omit it when /guard/input stored nothing."
        ),
    )


class FullRequest(_RequestModel):
    """User prompt, and an optional canned model reply, for ``/guard/full``."""

    text: str = Field(
        ...,
        max_length=MAX_TEXT_LENGTH,
        description="User prompt to run through the full pipeline.",
    )
    simulated_llm_response: str | None = Field(
        None,
        max_length=MAX_TEXT_LENGTH,
        description=(
            "Optional canned LLM response. If omitted the API returns "
            "a stub response for demonstration purposes."
        ),
    )


class InputResponse(BaseModel):
    """Input-guard result. The placeholder map stays on the server."""

    sanitised_text: str
    pii_mapping_id: str | None
    injection_score: float
    is_injection: bool
    matched_rules: list[str]
    blocked: bool


class OutputResponse(BaseModel):
    """Output-guard result after validation, bias scoring, and PII restore."""

    final_text: str
    is_valid: bool
    validation_issues: list[dict[str, str]]
    hallucination_score: float
    bias_score: float
    bias_flags: list[str]


class FullResponse(BaseModel):
    """Input-guard result, and the output guard when the input was not blocked."""

    input_guard: InputResponse
    output_guard: OutputResponse | None = None
    blocked: bool


class ContextItemIn(ContextItem):
    """Route item: the library source labels, with the demo text cap."""

    text: str = Field(..., max_length=MAX_TEXT_LENGTH)


class ContextGuardRequest(_RequestModel):
    """Documents, tool results, or MCP payloads to scan, plus a threshold."""

    items: list[ContextItemIn] = Field(max_length=MAX_CONTEXT_ITEMS)
    # strict so JSON true is not coerced to 1.0. ge/le reject NaN and infinities.
    threshold: float = Field(0.5, ge=0.0, le=1.0, strict=True)


class HealthResponse(BaseModel):
    """Process status and the installed distribution version."""

    status: str
    version: str


def _capacity_detail() -> str:
    return (
        "PII mapping store cannot keep this map "
        f"({_store.max_entries} maps, {_store.max_bytes} bytes total, "
        f"{_store.max_entry_bytes} bytes for one map, "
        f"{_store.max_per_key} maps for one caller)."
    )


def caller_key(request: Request) -> str:
    """Return the per-caller store key.

    The direct socket client IP is the key. ``X-Forwarded-For`` is used only
    when that socket peer is in ``TRUSTED_PROXY_HOSTS``. The header is walked
    right to left, and the first hop that is not a trusted proxy is the key.
    """
    peer = request.client.host if request.client is not None else "unknown"
    if peer not in TRUSTED_PROXY_HOSTS:
        return peer
    forwarded = request.headers.get("x-forwarded-for", "")
    for entry in reversed(forwarded.split(",")):
        candidate = entry.strip()
        if candidate and candidate not in TRUSTED_PROXY_HOSTS:
            return candidate
    return peer


def _remember_mapping(mapping: dict[str, str], caller: str) -> str | None:
    """Store a map. An empty map returns None. A map that does not fit is 503."""
    if not mapping:
        return None
    size = mapping_nbytes(mapping)
    if size > _store.max_entry_bytes or size > _store.max_bytes:
        raise HTTPException(status_code=503, detail=_capacity_detail())
    stored = _store.put(mapping, MAPPING_TTL_SECONDS, caller)
    if stored is None:
        raise HTTPException(status_code=503, detail=_capacity_detail())
    return stored


async def _input_response(
    text: str, *, remember: bool, caller: str = "local"
) -> tuple[InputResponse, dict[str, str], bool]:
    pre = await get_pipeline().pre_process_async(text)
    mapping_id = _remember_mapping(pre.pii_mapping, caller) if remember else None
    response = InputResponse(
        sanitised_text=pre.sanitised_text,
        pii_mapping_id=mapping_id,
        injection_score=pre.injection.score,
        is_injection=pre.injection.is_injection,
        matched_rules=pre.injection.matched_rules,
        blocked=pre.blocked,
    )
    return response, pre.pii_mapping, pre.blocked


def _output_from_post(post: PostProcessResult) -> OutputResponse:
    return OutputResponse(
        final_text=post.final_text,
        is_valid=post.validation.is_valid,
        validation_issues=[
            {"rule": issue.rule, "message": issue.message, "severity": issue.severity}
            for issue in post.validation.issues
        ],
        hallucination_score=post.validation.hallucination_score,
        bias_score=post.bias.score,
        bias_flags=post.bias.flags,
    )


async def _output_response(text: str, mapping: dict[str, str]) -> OutputResponse:
    post = await get_pipeline().post_process_async(text, mapping or None)
    return _output_from_post(post)


def _load_mapping(mapping_id: str | None) -> dict[str, str]:
    if not mapping_id:
        return {}
    mapping = _store.pop(mapping_id, MAPPING_TTL_SECONDS)
    if mapping is None:
        raise HTTPException(status_code=404, detail="Unknown or expired PII mapping id.")
    return mapping


@app.get("/health", response_model=HealthResponse, tags=["system"])
async def health():
    """Health check. ``version`` is the installed package version."""
    return HealthResponse(status="ok", version=package_version())


@app.post(
    "/guard/input",
    response_model=InputResponse,
    tags=["guardrails"],
    description=(
        "Run input-side guardrails. A non-empty placeholder map is stored only "
        f"when it fits: {MAX_MAPPING_ENTRIES} maps, {MAX_MAPPING_BYTES} UTF-8 bytes "
        f"in total, {MAX_MAPPING_ENTRY_BYTES} bytes for one map, and "
        f"{MAX_MAPPING_PER_KEY} maps for one caller. Expired maps are dropped first. "
        "A caller over that per-caller cap loses that caller's oldest map. "
        "If it still does not fit, the response is 503 and this call stores nothing. "
        "This demo has no authentication."
    ),
)
async def guard_input(req: InputRequest, request: Request):
    """Run input-side guardrails on user text."""
    response, _mapping, _blocked = await _input_response(
        req.text, remember=True, caller=caller_key(request)
    )
    return response


@app.post("/guard/output", response_model=OutputResponse, tags=["guardrails"])
async def guard_output(req: OutputRequest):
    """Run output-side guardrails on LLM-generated text."""
    mapping = _load_mapping(req.pii_mapping_id)
    return await _output_response(req.text, mapping)


@app.post("/guard/context", response_model=ContextGuardResult, tags=["guardrails"])
async def guard_context_route(req: ContextGuardRequest):
    """Scan retrieved documents, tool results, and MCP payloads for injection."""
    try:
        return await guard_context_async(req.items, threshold=req.threshold)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/guard/full", response_model=FullResponse, tags=["guardrails"])
async def guard_full(req: FullRequest):
    """Full pipeline: input guardrails -> (simulated) LLM -> output guardrails."""
    input_result, mapping, blocked = await _input_response(req.text, remember=False)
    if blocked:
        return FullResponse(input_guard=input_result, blocked=True)

    llm_output = req.simulated_llm_response or (
        f"[Simulated LLM response to]: {input_result.sanitised_text}"
    )
    post = await get_pipeline().post_process_async(llm_output, mapping or None)
    return FullResponse(
        input_guard=input_result,
        output_guard=_output_from_post(post),
        blocked=post.blocked,
    )
