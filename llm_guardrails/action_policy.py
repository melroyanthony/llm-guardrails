"""Deterministic tool-call and MCP policy checks."""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from llm_guardrails._core import action_evaluate
from llm_guardrails._threads import run_blocking


class ActionPolicy(BaseModel):
    """Policy for ``guard_action``. Deny lists win over allow lists.

    ``allow_tools=None`` denies every tool unless ``mcp_tools`` lists that
    MCP server and tool. An unknown field is rejected.
    """

    model_config = ConfigDict(extra="forbid")

    allow_tools: list[str] | None = None
    deny_tools: list[str] = Field(default_factory=list)
    allow_hosts: list[str] | None = None
    deny_hosts: list[str] = Field(default_factory=list)
    mcp_tools: dict[str, list[str]] | None = None
    schemas: dict[str, dict[str, Any]] | None = None
    workspace_root: str | None = None
    arg_types: dict[str, dict[str, str]] | None = None


class ActionDecision(BaseModel):
    """Result of one action check. ``allowed`` is false when the call is denied."""

    allowed: bool
    reasons: list[str] = Field(default_factory=list)


def evaluate_call(call: object, policy: ActionPolicy) -> ActionDecision:
    """Check ``call`` against ``policy``. A malformed call is denied."""
    if not isinstance(call, dict):
        return ActionDecision(allowed=False, reasons=["tool call must be an object"])
    try:
        payload = json.dumps(call, allow_nan=False)
    except (TypeError, ValueError):
        return ActionDecision(allowed=False, reasons=["tool call is not valid JSON"])
    allowed, reasons = action_evaluate(payload, policy.model_dump_json())
    return ActionDecision(allowed=allowed, reasons=list(reasons))


async def evaluate_call_async(call: object, policy: ActionPolicy) -> ActionDecision:
    """Async ``evaluate_call``. The result matches the sync call."""
    return await run_blocking(evaluate_call, call, policy)
