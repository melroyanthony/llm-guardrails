"""Deterministic tool-call and MCP policy checks."""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from llm_guardrails._core import action_evaluate
from llm_guardrails._threads import run_blocking


def _names_equal(left: str, right: str) -> bool:
    """Match tool names the same way the Rust policy does: ASCII case only."""
    if len(left) != len(right):
        return False
    return all(
        a.lower() == b.lower() if a.isascii() and b.isascii() else a == b
        for a, b in zip(left, right, strict=True)
    )


class ActionPolicy(BaseModel):
    """Policy for ``guard_action``. Deny lists win over allow lists.

    ``allow_tools=None`` denies every tool unless ``mcp_tools`` lists that
    MCP server and tool. An unknown field is rejected. Every string argument
    needs an ``arg_types`` entry; ``text`` is the explicit opt-out. An
    ``arg_types`` tool that is not in ``allow_tools`` or ``mcp_tools`` is
    rejected.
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

    @model_validator(mode="after")
    def _arg_types_tools_are_declared(self) -> ActionPolicy:
        """Reject ``arg_types`` keys that name a tool the policy does not list."""
        if not self.arg_types:
            return self
        declared = list(self.allow_tools or [])
        if self.mcp_tools:
            for tools in self.mcp_tools.values():
                declared.extend(tools)
        for tool in self.arg_types:
            if not any(_names_equal(tool, name) for name in declared):
                raise ValueError(f"arg_types tool '{tool}' is not in allow_tools or mcp_tools")
        return self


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
