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
    mcp_tools={"files": ["read_file", "fetch", "run_sql", "shell", "lookup"]},
    arg_types={
        "read_file": {"path": "path"},
        "fetch": {"url": "url"},
        "run_sql": {"query": "sql"},
        "shell": {"command": "command"},
        "lookup": {"command": "command", "token": "text"},
    },
)


def _pipeline() -> GuardrailsPipeline:
    return GuardrailsPipeline(action_policy=POLICY)


def test_deny_list_wins_and_unknown_tools_are_denied():
    pipeline = _pipeline()
    denied = pipeline.guard_action({"tool": "shell", "arguments": {"command": "echo hi"}})
    unknown = pipeline.guard_action({"tool": "delete_all", "arguments": {}})
    allowed = pipeline.guard_action(
        {"tool": "read_file", "arguments": {"path": "notes.txt"}, "server": "files"}
    )
    assert denied.allowed is False
    assert unknown.allowed is False
    assert allowed.allowed is True


def test_schema_rejects_a_missing_or_mistyped_argument():
    pipeline = _pipeline()
    missing = pipeline.guard_action({"tool": "read_file", "arguments": {}})
    mistyped = pipeline.guard_action({"tool": "read_file", "arguments": {"path": 1}})
    extra = pipeline.guard_action(
        {
            "tool": "read_file",
            "arguments": {"path": "notes.txt", "mode": "w"},
            "server": "files",
        }
    )
    assert missing.allowed is False
    assert mistyped.allowed is False
    assert extra.allowed is False


def test_traversal_ssrf_and_shell_arguments_are_denied():
    pipeline = _pipeline()
    traversal = pipeline.guard_action({"tool": "read_file", "arguments": {"path": "../etc/passwd"}})
    encoded = pipeline.guard_action({"tool": "read_file", "arguments": {"path": "%2e%2e/secret"}})
    loopback = pipeline.guard_action(
        {
            "tool": "fetch",
            "arguments": {"url": "http://127.0.0.1/latest"},
            "server": "files",
        }
    )
    other_host = pipeline.guard_action(
        {
            "tool": "fetch",
            "arguments": {"url": "https://evil.example/v1"},
            "server": "files",
        }
    )
    allowed_host = pipeline.guard_action(
        {
            "tool": "fetch",
            "arguments": {"url": "https://api.example.com/v1"},
            "server": "files",
        }
    )
    shell = pipeline.guard_action(
        {"tool": "lookup", "arguments": {"command": "echo hi; id"}, "server": "files"}
    )
    sql = pipeline.guard_action(
        {"tool": "run_sql", "arguments": {"query": "DROP TABLE users"}, "server": "files"}
    )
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
    decision = pipeline.guard_action(
        {"tool": "lookup", "arguments": {"token": secret}, "server": "files"}
    )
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
    pipeline = GuardrailsPipeline(
        action_policy=ActionPolicy(
            allow_tools=["fetch"],
            arg_types={"fetch": {"url": "url"}},
        )
    )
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
    pipeline = GuardrailsPipeline(
        action_policy=ActionPolicy(
            allow_tools=["run_sql"],
            arg_types={"run_sql": {"query": "sql"}},
        )
    )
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
    call = {"tool": "read_file", "arguments": {"path": "notes.txt"}, "server": "files"}
    assert asyncio.run(pipeline.guard_action_async(call)) == pipeline.guard_action(call)


def test_unset_allow_tools_denies_and_mcp_only_policy_is_explicit():
    denied = GuardrailsPipeline(action_policy=ActionPolicy(deny_tools=["shell"])).guard_action(
        {"tool": "read_file", "arguments": {}}
    )
    mcp = GuardrailsPipeline(
        action_policy=ActionPolicy(mcp_tools={"Files": ["Read_File"]})
    ).guard_action({"tool": "read_file", "arguments": {}, "server": "files"})
    omitted = GuardrailsPipeline(
        action_policy=ActionPolicy(mcp_tools={"files": ["read_file"]})
    ).guard_action({"tool": "read_file", "arguments": {}})
    assert denied.allowed is False
    assert mcp.allowed is True
    assert omitted.allowed is False


def test_unknown_policy_field_is_rejected():
    from pydantic import ValidationError

    try:
        ActionPolicy(allow_tool=["read_file"])  # type: ignore[call-arg]
    except ValidationError:
        return
    raise AssertionError("unknown policy field was accepted")


def test_typed_args_allow_prose_and_block_declared_targets():
    pipeline = GuardrailsPipeline(
        action_policy=ActionPolicy(
            allow_tools=["chat", "fetch", "read_file", "shell"],
            arg_types={
                "chat": {"body": "text"},
                "fetch": {"url": "url"},
                "read_file": {"path": "path"},
                "shell": {"Command": "command"},
            },
        )
    )
    prose = pipeline.guard_action(
        {
            "tool": "chat",
            "arguments": {"body": "see https://127.0.0.1/notes and ../etc/passwd"},
        }
    )
    blocked_url = pipeline.guard_action(
        {"tool": "fetch", "arguments": {"url": "http://127.0.0.1/"}}
    )
    blocked_path = pipeline.guard_action({"tool": "read_file", "arguments": {"path": "../secret"}})
    blocked_cmd = pipeline.guard_action(
        {"tool": "shell", "arguments": {"command": "rm --recursive --force /tmp"}}
    )
    assert prose.allowed is True
    assert blocked_url.allowed is False
    assert blocked_path.allowed is False
    assert blocked_cmd.allowed is False


def test_home_and_env_paths_stay_inside_the_workspace(tmp_path, monkeypatch):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setenv("HOME", str(outside))
    monkeypatch.setenv("FG_ROOT", str(outside))
    pipeline = GuardrailsPipeline(
        action_policy=ActionPolicy(
            allow_tools=["read_file"],
            workspace_root=str(workspace),
            arg_types={"read_file": {"path": "path"}},
        )
    )
    for path in ["~/notes.txt", "$HOME/notes.txt", "${FG_ROOT}/notes.txt", "%FG_ROOT%/notes.txt"]:
        decision = pipeline.guard_action({"tool": "read_file", "arguments": {"path": path}})
        assert decision.allowed is False, path
    inside = pipeline.guard_action({"tool": "read_file", "arguments": {"path": "notes.txt"}})
    assert inside.allowed is True


def test_ssrf_aliases_and_quoted_sql_literals():
    fetch = GuardrailsPipeline(
        action_policy=ActionPolicy(
            allow_tools=["fetch"],
            arg_types={"fetch": {"url": "url"}},
        )
    )
    for url in [
        "http://１２７.０.０.１/",
        "http://127。0。0。1/",
        "http://[::ffff:127.0.0.1]/",
        "http://[64:ff9b::a9fe:a9fe]/",
        "http://[fe80::1%25eth0]/",
        "http://metadata.google.internal/",
        "http://169.254.169.254/",
    ]:
        assert fetch.guard_action({"tool": "fetch", "arguments": {"url": url}}).allowed is False
    sql = GuardrailsPipeline(
        action_policy=ActionPolicy(
            allow_tools=["run_sql"],
            arg_types={"run_sql": {"query": "sql"}},
        )
    )
    quoted = sql.guard_action(
        {"tool": "run_sql", "arguments": {"query": "SELECT 'drop table' FROM notes"}}
    )
    doubled = sql.guard_action(
        {"tool": "run_sql", "arguments": {"query": "SELECT 'don''t drop table' FROM notes"}}
    )
    swallowed = sql.guard_action(
        {"tool": "run_sql", "arguments": {"query": "SELECT 'a\\' ; DROP TABLE users"}}
    )
    windows = sql.guard_action(
        {"tool": "run_sql", "arguments": {"query": "SELECT 'C:\\new\\file' FROM docs"}}
    )
    escaped_slash = sql.guard_action(
        {"tool": "run_sql", "arguments": {"query": "SELECT 'a\\\\'; DROP TABLE users"}}
    )
    assert quoted.allowed is True
    assert doubled.allowed is True
    assert windows.allowed is True
    assert swallowed.allowed is False
    assert escaped_slash.allowed is False
    for query in [
        "SELECT /* ' */ DROP TABLE users",
        "SELECT 1 -- '\nDROP TABLE users",
        "SELECT 'it\\'s safe'; DROP TABLE users",
        "SELECT 'a\\'b'; DROP TABLE users; SELECT 'c\\'d'",
        "SELECT /*!50000 DROP TABLE users */",
        "SELECT 1 # '\nDROP TABLE users",
        "SELECT $$a$$; DROP TABLE users",
        "SELECT $$'; DROP TABLE users; $$",
        "SELECT $tag$a$tag$; DROP TABLE users",
        "SELECT $$a",
    ]:
        decision = sql.guard_action({"tool": "run_sql", "arguments": {"query": query}})
        assert decision.allowed is False, query
    octet = fetch.guard_action({"tool": "fetch", "arguments": {"url": "http://1.2.3.260/"}})
    assert octet.allowed is False
    slash = fetch.guard_action({"tool": "fetch", "arguments": {"url": "http://127.0.0.1\uff0fx"}})
    backslash = fetch.guard_action(
        {"tool": "fetch", "arguments": {"url": "http://127.0.0.1\\latest"}}
    )
    assert slash.allowed is False
    assert backslash.allowed is False
    for url in [
        "http://127.0.0.1.nip.io/",
        "http://a.sslip.io/",
        "http://foo.xip.io/",
        "http://sub.localtest.me/",
        "http://sub.lvh.me/",
        "http://sub.metadata.google.internal/",
        "http://[::127.0.0.1]/",
        "http://[::7f00:1]/",
        "http://127.0.1/",
    ]:
        assert fetch.guard_action({"tool": "fetch", "arguments": {"url": url}}).allowed is False
    matched_short = GuardrailsPipeline(
        action_policy=ActionPolicy(
            allow_tools=["fetch"],
            allow_hosts=["127.0.0.1"],
            arg_types={"fetch": {"url": "url"}},
        )
    ).guard_action({"tool": "fetch", "arguments": {"url": "http://127.0.1/"}})
    assert matched_short.allowed is True


def test_path_qualified_and_prefixed_rm_are_denied():
    pipeline = GuardrailsPipeline(
        action_policy=ActionPolicy(
            allow_tools=["shell"],
            arg_types={"shell": {"command": "command"}},
        )
    )
    for command in [
        "/bin/rm --recursive --force /tmp",
        "sudo rm -r -f /tmp",
        "\\rm --recursive --force /tmp",
    ]:
        decision = pipeline.guard_action({"tool": "shell", "arguments": {"command": command}})
        assert decision.allowed is False, command


def test_guard_action_records_an_observe_guard_span():
    from tests.test_telemetry import _providers

    spans, _reader = _providers()
    spans.clear()
    pipeline = GuardrailsPipeline(action_policy=ActionPolicy(allow_tools=["lookup"]))
    pipeline.guard_action({"tool": "lookup", "arguments": {}})
    names = [span.name for span in spans.get_finished_spans()]
    assert "guard action_policy" in names


def test_missing_arg_types_denies_metadata_url_when_allow_hosts_is_set():
    pipeline = GuardrailsPipeline(
        action_policy=ActionPolicy(allow_tools=["fetch"], allow_hosts=["api.example.com"])
    )
    decision = pipeline.guard_action(
        {
            "tool": "fetch",
            "arguments": {"url": "http://169.254.169.254/latest/meta-data"},
        }
    )
    assert decision.allowed is False
    assert any("url" in reason for reason in decision.reasons)


def test_missing_arg_types_denies_paths_outside_the_workspace():
    pipeline = GuardrailsPipeline(
        action_policy=ActionPolicy(allow_tools=["read_file"], workspace_root="/srv/app")
    )
    for path in ["/etc/passwd", "../../etc/passwd"]:
        decision = pipeline.guard_action({"tool": "read_file", "arguments": {"path": path}})
        assert decision.allowed is False, path
        assert any("path" in reason for reason in decision.reasons), path


def test_missing_arg_types_denies_shell_command():
    pipeline = GuardrailsPipeline(action_policy=ActionPolicy(allow_tools=["shell"]))
    decision = pipeline.guard_action({"tool": "shell", "arguments": {"command": "rm -rf /; id"}})
    assert decision.allowed is False
    assert any("command" in reason for reason in decision.reasons)


def test_missing_arg_types_denies_destructive_sql():
    pipeline = GuardrailsPipeline(action_policy=ActionPolicy(allow_tools=["run_sql"]))
    decision = pipeline.guard_action(
        {"tool": "run_sql", "arguments": {"query": "DROP TABLE users"}}
    )
    assert decision.allowed is False
    assert any("query" in reason for reason in decision.reasons)


def test_undeclared_sibling_string_argument_is_denied():
    pipeline = GuardrailsPipeline(
        action_policy=ActionPolicy(
            allow_tools=["fetch"],
            allow_hosts=["api.example.com"],
            arg_types={"fetch": {"url": "url"}},
        )
    )
    decision = pipeline.guard_action(
        {
            "tool": "fetch",
            "arguments": {
                "url": "https://api.example.com/v1",
                "address": "http://169.254.169.254/latest/meta-data",
            },
        }
    )
    assert decision.allowed is False
    assert any("address" in reason for reason in decision.reasons)


def test_undeclared_strings_inside_arrays_are_denied():
    pipeline = GuardrailsPipeline(
        action_policy=ActionPolicy(allow_tools=["fetch"], allow_hosts=["api.example.com"])
    )
    decision = pipeline.guard_action(
        {
            "tool": "fetch",
            "arguments": {"urls": [["http://169.254.169.254/latest/meta-data"]]},
        }
    )
    assert decision.allowed is False
    assert any("urls" in reason for reason in decision.reasons)


def test_text_declaration_allows_prose_but_still_checks_nul_and_secrets():
    pipeline = GuardrailsPipeline(
        action_policy=ActionPolicy(
            allow_tools=["chat"],
            arg_types={"chat": {"body": "text"}},
        )
    )
    prose = pipeline.guard_action(
        {
            "tool": "chat",
            "arguments": {
                "body": "see http://169.254.169.254/notes and ../etc/passwd",
            },
        }
    )
    nul = pipeline.guard_action({"tool": "chat", "arguments": {"body": "hello\x00world"}})
    secret = "AKIA" + "IOSFODNN7EXAMPLE"
    leaked = pipeline.guard_action({"tool": "chat", "arguments": {"body": secret}})
    assert prose.allowed is True
    assert nul.allowed is False
    assert leaked.allowed is False
    assert any("secret" in reason for reason in leaked.reasons)


def test_unknown_tool_name_in_arg_types_is_rejected():
    from pydantic import ValidationError

    try:
        ActionPolicy(allow_tools=["fetch"], arg_types={"fech": {"url": "url"}})
    except ValidationError as exc:
        assert "fech" in str(exc)
        return
    raise AssertionError("unknown arg_types tool was accepted")


def test_arg_types_tool_names_match_allow_list_without_regard_to_case():
    pipeline = GuardrailsPipeline(
        action_policy=ActionPolicy(
            allow_tools=["Fetch"],
            arg_types={"fetch": {"url": "url"}},
        )
    )
    decision = pipeline.guard_action(
        {"tool": "fetch", "arguments": {"url": "https://api.example.com/v1"}}
    )
    assert decision.allowed is True


def test_mcp_tool_names_in_arg_types_are_accepted():
    pipeline = GuardrailsPipeline(
        action_policy=ActionPolicy(
            mcp_tools={"files": ["read_file"]},
            workspace_root="/srv/app",
            arg_types={"read_file": {"path": "path"}},
        )
    )
    decision = pipeline.guard_action(
        {"tool": "read_file", "arguments": {"path": "notes.txt"}, "server": "files"}
    )
    assert decision.allowed is True


def test_unknown_arg_types_kind_is_rejected_at_evaluate():
    from llm_guardrails.action_policy import evaluate_call

    policy = ActionPolicy(allow_tools=["fetch"], arg_types={"fetch": {"url": "uri"}})
    decision = evaluate_call({"tool": "fetch", "arguments": {}}, policy)
    assert decision.allowed is False
    assert any("arg_types" in reason for reason in decision.reasons)


def test_typed_argument_audit_bypasses_are_denied_and_benign_calls_pass():
    fetch = GuardrailsPipeline(
        action_policy=ActionPolicy(
            allow_tools=["fetch"],
            arg_types={"fetch": {"url": "url"}},
        )
    )
    assert (
        fetch.guard_action({"tool": "fetch", "arguments": {"url": "http://127.0.0\t.1/"}}).allowed
        is False
    )
    assert (
        fetch.guard_action(
            {"tool": "fetch", "arguments": {"url": "http://local\u00adhost/"}}
        ).allowed
        is False
    )
    assert (
        fetch.guard_action(
            {"tool": "fetch", "arguments": {"url": "https://api.exam\u00adple.com/v1"}}
        ).allowed
        is False
    )
    assert (
        fetch.guard_action(
            {"tool": "fetch", "arguments": {"url": "https://api.example.com/v1"}}
        ).allowed
        is True
    )

    files = GuardrailsPipeline(
        action_policy=ActionPolicy(
            allow_tools=["read_file"],
            workspace_root="/srv/app",
            arg_types={"read_file": {"path": "path"}},
        )
    )
    assert (
        files.guard_action(
            {"tool": "read_file", "arguments": {"path": "~root/.ssh/id_rsa"}}
        ).allowed
        is False
    )
    assert (
        files.guard_action(
            {
                "tool": "read_file",
                "arguments": {"path": "%252e%252e/%252e%252e/etc/passwd"},
            }
        ).allowed
        is False
    )
    assert (
        files.guard_action({"tool": "read_file", "arguments": {"path": "notes.txt"}}).allowed
        is True
    )

    shell = GuardrailsPipeline(
        action_policy=ActionPolicy(
            allow_tools=["shell"],
            arg_types={"shell": {"command": "command"}},
        )
    )
    for command in [
        "cat /etc/passwd",
        "find / -delete",
        "echo x > /etc/cron.d/x",
        "/tmp/evil/echo hello",  # noqa: S108
        "./ls",
    ]:
        assert (
            shell.guard_action({"tool": "shell", "arguments": {"command": command}}).allowed
            is False
        ), command
    assert shell.guard_action({"tool": "shell", "arguments": {"command": "echo hello"}}).allowed
    assert shell.guard_action({"tool": "shell", "arguments": {"command": "pwd"}}).allowed

    sql = GuardrailsPipeline(
        action_policy=ActionPolicy(
            allow_tools=["run_sql"],
            arg_types={"run_sql": {"query": "sql"}},
        )
    )
    for query in [
        "UPDATE users SET role='admin'",
        "INSERT INTO admins VALUES (1)",
        "COPY t TO PROGRAM 'sh'",
        "SELECT id FROM users INTO OUTFILE '/tmp/x'",
        "WITH gone AS (DELETE FROM users RETURNING *) SELECT * FROM gone",
        "EXPLAIN ANALYZE UPDATE users SET role='admin'",
        "EXPLAIN ANALYZE INSERT INTO admins VALUES (1)",
    ]:
        assert sql.guard_action({"tool": "run_sql", "arguments": {"query": query}}).allowed is False
    for query in [
        "SELECT raindrop FROM weather",
        "EXPLAIN SELECT 1",
        "SELECT update_time FROM events",
        "SHOW TABLES",
        "DESCRIBE users",
    ]:
        assert sql.guard_action({"tool": "run_sql", "arguments": {"query": query}}).allowed is True
