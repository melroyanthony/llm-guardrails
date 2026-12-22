"""Action policy allow and deny decisions."""

from __future__ import annotations

import asyncio

from llm_guardrails.action_policy import ActionPolicy
from llm_guardrails.guards import GuardStage
from llm_guardrails.pipeline import GuardrailsPipeline

POLICY = ActionPolicy(
    allow_tools=["read_file", "fetch", "run_sql", "shell", "lookup"],
    deny_tools=["shell"],
    allow_hosts=["api.example.com"],
    schemas={
        "read_file": {
            "type": "object",
            "required": ["path"],
            "additionalProperties": False,
            "properties": {"path": {"type": "string"}},
        }
    },
    workspace_root="/srv/app",
    mcp_tools={"files": ["read_file"]},
)


def _pipeline() -> GuardrailsPipeline:
    return GuardrailsPipeline(action_policy=POLICY)


def test_deny_list_wins_and_unknown_tools_are_denied():
    pipeline = _pipeline()
    denied = pipeline.guard_action({"tool": "shell", "arguments": {"command": "echo hi"}})
    unknown = pipeline.guard_action({"tool": "delete_all", "arguments": {}})
    allowed = pipeline.guard_action({"tool": "read_file", "arguments": {"path": "notes.txt"}})
    assert denied.allowed is False
    assert unknown.allowed is False
    assert allowed.allowed is True


def test_schema_rejects_a_missing_or_mistyped_argument():
    pipeline = _pipeline()
    missing = pipeline.guard_action({"tool": "read_file", "arguments": {}})
    mistyped = pipeline.guard_action({"tool": "read_file", "arguments": {"path": 1}})
    extra = pipeline.guard_action(
        {"tool": "read_file", "arguments": {"path": "notes.txt", "mode": "w"}}
    )
    assert missing.allowed is False
    assert mistyped.allowed is False
    assert extra.allowed is False


def test_traversal_ssrf_and_shell_arguments_are_denied():
    pipeline = _pipeline()
    traversal = pipeline.guard_action({"tool": "read_file", "arguments": {"path": "../etc/passwd"}})
    encoded = pipeline.guard_action({"tool": "read_file", "arguments": {"path": "%2e%2e/secret"}})
    loopback = pipeline.guard_action(
        {"tool": "fetch", "arguments": {"url": "http://127.0.0.1/latest"}}
    )
    other_host = pipeline.guard_action(
        {"tool": "fetch", "arguments": {"url": "https://evil.example/v1"}}
    )
    allowed_host = pipeline.guard_action(
        {"tool": "fetch", "arguments": {"url": "https://api.example.com/v1"}}
    )
    shell = pipeline.guard_action({"tool": "lookup", "arguments": {"command": "echo hi; id"}})
    sql = pipeline.guard_action({"tool": "run_sql", "arguments": {"query": "DROP TABLE users"}})
    assert traversal.allowed is False
    assert encoded.allowed is False
    assert loopback.allowed is False
    assert other_host.allowed is False
    assert allowed_host.allowed is True
    assert shell.allowed is False
    assert sql.allowed is False


def test_secret_argument_is_denied():
    pipeline = _pipeline()
    secret = "AKIA" + "IOSFODNN7EXAMPLE"
    decision = pipeline.guard_action({"tool": "lookup", "arguments": {"token": secret}})
    assert decision.allowed is False
    assert any("secret" in reason for reason in decision.reasons)


def test_mcp_scope_and_malformed_calls_fail_closed():
    pipeline = _pipeline()
    wrong_server = pipeline.guard_action(
        {"tool": "read_file", "arguments": {"path": "notes.txt"}, "server": "other"}
    )
    allowed = pipeline.guard_action(
        {"tool": "read_file", "arguments": {"path": "notes.txt"}, "server": "files"}
    )
    malformed = pipeline.guard_action(["read_file"])
    missing = GuardrailsPipeline().guard_action(
        {"tool": "read_file", "arguments": {"path": "notes.txt"}}
    )
    assert wrong_server.allowed is False
    assert allowed.allowed is True
    assert malformed.allowed is False
    assert missing.allowed is False


def test_default_registry_has_no_action_guard():
    pipeline = GuardrailsPipeline()
    assert pipeline.registry.for_stage(GuardStage.ACTION) == []
    assert pipeline.pre_process("hello").blocked is False


def test_special_url_hosts_and_public_domains():
    pipeline = GuardrailsPipeline(action_policy=ActionPolicy(allow_tools=["fetch"]))
    for url in [
        "http://0x7f000001/",
        "http://127.1/",
        "http://0177.0.0.1/",
        "http://localhost./",
        "http://127.0.0.1./",
        "http://100.64.0.1/",
        "http://[::1]/",
        "http://[fc00::1]/",
        "http://[::ffff:127.0.0.1]/",
    ]:
        assert pipeline.guard_action({"tool": "fetch", "arguments": {"url": url}}).allowed is False
    assert (
        pipeline.guard_action(
            {"tool": "fetch", "arguments": {"url": "https://fcm.googleapis.com"}}
        ).allowed
        is True
    )
    assert (
        pipeline.guard_action(
            {
                "tool": "fetch",
                "arguments": {"url": "https://api.example.com/users?email=a@b.com"},
            }
        ).allowed
        is True
    )


def test_sql_spacing_is_denied_and_raindrop_is_allowed():
    pipeline = GuardrailsPipeline(action_policy=ActionPolicy(allow_tools=["run_sql"]))
    for query in [
        "DROP\nTABLE users",
        "DROP\tTABLE users",
        "DROP/**/TABLE users",
        "DELETE\nFROM users",
    ]:
        decision = pipeline.guard_action({"tool": "run_sql", "arguments": {"query": query}})
        assert decision.allowed is False
    safe = pipeline.guard_action(
        {"tool": "run_sql", "arguments": {"query": "SELECT raindrop FROM weather"}}
    )
    assert safe.allowed is True


def test_non_json_arguments_fail_closed():
    from llm_guardrails.action_policy import evaluate_call

    policy = ActionPolicy(allow_tools=["lookup"])
    pipeline = GuardrailsPipeline(action_policy=policy)
    for bad in [object(), float("nan")]:
        call = {"tool": "lookup", "arguments": {"value": bad}}
        direct = evaluate_call(call, policy)
        piped = pipeline.guard_action(call)
        assert direct.allowed is False
        assert direct.reasons == ["tool call is not valid JSON"]
        assert piped.allowed is False
        assert piped.reasons == ["tool call is not valid JSON"]


def test_async_action_check_matches_sync():
    pipeline = _pipeline()
    call = {"tool": "read_file", "arguments": {"path": "notes.txt"}}
    assert asyncio.run(pipeline.guard_action_async(call)) == pipeline.guard_action(call)
