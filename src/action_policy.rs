//! Deterministic tool-call and MCP policy checks.

use std::net::{IpAddr, Ipv4Addr, Ipv6Addr};

use once_cell::sync::Lazy;
use regex::Regex;
use serde_json::Value;

static DESTRUCTIVE_SQL: Lazy<Regex> =
    Lazy::new(|| Regex::new(r"(?i)\b(?:drop|truncate|alter|grant|revoke|delete)\b").unwrap());

/// Evaluate one tool call against a policy. Both inputs are JSON objects.
///
/// Returns whether the call is allowed and the reasons it was denied.
/// A malformed call or policy is denied.
pub fn evaluate_action(call_json: &str, policy_json: &str) -> (bool, Vec<String>) {
    let policy: Value = match serde_json::from_str(policy_json) {
        Ok(value) => value,
        Err(_) => return deny("policy is not valid JSON"),
    };
    if let Err(reason) = validate_policy(&policy) {
        return deny(&reason);
    }
    let call: Value = match serde_json::from_str(call_json) {
        Ok(value) => value,
        Err(_) => return deny("tool call is not valid JSON"),
    };
    let Some(call) = call.as_object() else {
        return deny("tool call must be an object");
    };
    let Some(tool) = call.get("tool").and_then(Value::as_str) else {
        return deny("tool call is missing a tool name");
    };
    if tool.trim().is_empty() {
        return deny("tool call is missing a tool name");
    }
    let arguments = match call.get("arguments") {
        None => Value::Object(serde_json::Map::new()),
        Some(value) if value.is_object() => value.clone(),
        Some(_) => return deny("tool arguments must be an object"),
    };

    let mut reasons = Vec::new();
    check_tool_lists(tool, &policy, &mut reasons);
    check_mcp(tool, call.get("server"), &policy, &mut reasons);
    check_schema(tool, &arguments, &policy, &mut reasons);
    inspect_value(&arguments, None, tool, &policy, &mut reasons);
    (reasons.is_empty(), reasons)
}

fn deny(reason: &str) -> (bool, Vec<String>) {
    (false, vec![reason.to_string()])
}

fn validate_policy(policy: &Value) -> Result<(), String> {
    let Some(object) = policy.as_object() else {
        return Err("policy must be an object".to_string());
    };
    for key in ["allow_tools", "deny_tools", "allow_hosts", "deny_hosts"] {
        if let Some(value) = object.get(key) {
            if !value.is_null() && string_list(value).is_none() {
                return Err(format!("{key} must be a list of strings"));
            }
        }
    }
    if let Some(value) = object.get("mcp_tools") {
        if !value.is_null() {
            let Some(servers) = value.as_object() else {
                return Err("mcp_tools must be an object".to_string());
            };
            for (server, tools) in servers {
                if server.trim().is_empty() || string_list(tools).is_none() {
                    return Err("mcp_tools entries must be lists of strings".to_string());
                }
            }
        }
    }
    if let Some(value) = object.get("schemas") {
        if !value.is_null() && !value.is_object() {
            return Err("schemas must be an object".to_string());
        }
    }
    if let Some(value) = object.get("workspace_root") {
        if !value.is_null() && value.as_str().is_none() {
            return Err("workspace_root must be a string".to_string());
        }
    }
    Ok(())
}

fn string_list(value: &Value) -> Option<Vec<String>> {
    let items = value.as_array()?;
    let mut out = Vec::new();
    for item in items {
        out.push(item.as_str()?.to_string());
    }
    Some(out)
}

fn list_field(policy: &Value, key: &str) -> Option<Vec<String>> {
    policy.get(key).and_then(string_list)
}

fn check_tool_lists(tool: &str, policy: &Value, reasons: &mut Vec<String>) {
    if list_field(policy, "deny_tools")
        .unwrap_or_default()
        .iter()
        .any(|name| name == tool)
    {
        reasons.push(format!("tool '{tool}' is denied"));
        return;
    }
    if let Some(allowed) = list_field(policy, "allow_tools") {
        if !allowed.iter().any(|name| name == tool) {
            reasons.push(format!("tool '{tool}' is not allowed"));
        }
    }
}

fn check_mcp(tool: &str, server: Option<&Value>, policy: &Value, reasons: &mut Vec<String>) {
    let Some(server) = server else {
        return;
    };
    let Some(server) = server.as_str() else {
        reasons.push("MCP server must be a string".to_string());
        return;
    };
    let Some(servers) = policy.get("mcp_tools").and_then(Value::as_object) else {
        reasons.push("MCP server is not in the policy".to_string());
        return;
    };
    match servers.get(server).and_then(string_list) {
        Some(tools) if tools.iter().any(|name| name == tool) => {}
        Some(_) => reasons.push(format!(
            "tool '{tool}' is not allowed on MCP server '{server}'"
        )),
        None => reasons.push(format!("MCP server '{server}' is not allowed")),
    }
}

fn check_schema(tool: &str, arguments: &Value, policy: &Value, reasons: &mut Vec<String>) {
    let Some(schema) = policy
        .get("schemas")
        .and_then(Value::as_object)
        .and_then(|schemas| schemas.get(tool))
    else {
        return;
    };
    let Some(object) = arguments.as_object() else {
        reasons.push("tool arguments must be an object".to_string());
        return;
    };
    if let Some(required) = schema.get("required").and_then(Value::as_array) {
        for key in required {
            if let Some(name) = key.as_str() {
                if !object.contains_key(name) {
                    reasons.push(format!("missing argument '{name}'"));
                }
            }
        }
    }
    let properties = schema.get("properties").and_then(Value::as_object);
    if schema.get("additionalProperties") == Some(&Value::Bool(false)) {
        for key in object.keys() {
            if properties.is_none_or(|props| !props.contains_key(key)) {
                reasons.push(format!("unexpected argument '{key}'"));
            }
        }
    }
    if let Some(properties) = properties {
        for (key, value) in object {
            if let Some(expected) = properties
                .get(key)
                .and_then(|prop| prop.get("type"))
                .and_then(Value::as_str)
            {
                if !type_matches(value, expected) {
                    reasons.push(format!("argument '{key}' must be {expected}"));
                }
            }
        }
    }
}

fn type_matches(value: &Value, expected: &str) -> bool {
    match expected {
        "string" => value.is_string(),
        "integer" => value.as_i64().is_some() || value.as_u64().is_some(),
        "number" => value.is_number(),
        "boolean" => value.is_boolean(),
        "object" => value.is_object(),
        "array" => value.is_array(),
        "null" => value.is_null(),
        _ => false,
    }
}

fn inspect_value(
    value: &Value,
    key: Option<&str>,
    tool: &str,
    policy: &Value,
    reasons: &mut Vec<String>,
) {
    match value {
        Value::String(text) => inspect_string(text, key, tool, policy, reasons),
        Value::Array(items) => {
            for item in items {
                inspect_value(item, key, tool, policy, reasons);
            }
        }
        Value::Object(map) => {
            for (child, item) in map {
                inspect_value(item, Some(child), tool, policy, reasons);
            }
        }
        _ => {}
    }
}

fn inspect_string(
    text: &str,
    key: Option<&str>,
    tool: &str,
    policy: &Value,
    reasons: &mut Vec<String>,
) {
    if text.contains('\0') {
        reasons.push("argument contains a NUL byte".to_string());
    }
    if !crate::secrets::scan_secrets(text).is_empty() {
        reasons.push("argument contains a secret".to_string());
    }
    if looks_like_path(text, key) {
        check_path(text, policy, reasons);
    }
    if looks_like_url(text, key) {
        check_url(text, policy, reasons);
    }
    if is_command_context(tool, key) {
        check_command(text, reasons);
    }
    if is_sql_context(tool, key) {
        check_sql(text, reasons);
    }
}

fn looks_like_path(text: &str, key: Option<&str>) -> bool {
    let named = matches!(
        key,
        Some("path" | "file" | "filename" | "dir" | "directory" | "target")
    );
    named || text.contains('/') || text.contains('\\') || text.contains("..")
}

fn looks_like_url(text: &str, key: Option<&str>) -> bool {
    let named = matches!(key, Some("url" | "uri" | "endpoint" | "host" | "href"));
    named || text.contains("://")
}

fn is_command_context(tool: &str, key: Option<&str>) -> bool {
    let tool = tool.to_ascii_lowercase();
    let named = matches!(key, Some("command" | "cmd" | "shell" | "script"));
    named
        || tool.contains("shell")
        || tool.contains("exec")
        || tool.contains("bash")
        || tool.contains("command")
}

fn is_sql_context(tool: &str, key: Option<&str>) -> bool {
    let tool = tool.to_ascii_lowercase();
    matches!(key, Some("query" | "sql")) || tool.contains("sql")
}

fn check_path(text: &str, policy: &Value, reasons: &mut Vec<String>) {
    let decoded = percent_decode(text);
    if decoded.contains('\0') || has_dot_dot(&decoded) {
        reasons.push("path traversal is not allowed".to_string());
        return;
    }
    let absolute = decoded.starts_with('/') || decoded.starts_with('\\') || has_drive(&decoded);
    let root = policy.get("workspace_root").and_then(Value::as_str);
    match root {
        Some(root) if absolute && !under_root(&decoded, root) => {
            reasons.push("path is outside the workspace".to_string());
        }
        None if absolute => reasons.push("absolute path is not allowed".to_string()),
        _ => {}
    }
}

fn has_dot_dot(path: &str) -> bool {
    path.split(['/', '\\']).any(|part| part == "..")
}

fn has_drive(path: &str) -> bool {
    let bytes = path.as_bytes();
    bytes.len() >= 2 && bytes[0].is_ascii_alphabetic() && bytes[1] == b':'
}

fn under_root(path: &str, root: &str) -> bool {
    let path = path.replace('\\', "/");
    let root = root.replace('\\', "/");
    path == root || path.starts_with(&(root.trim_end_matches('/').to_string() + "/"))
}

fn percent_decode(text: &str) -> String {
    let bytes = text.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut index = 0;
    while index < bytes.len() {
        if bytes[index] == b'%' && index + 2 < bytes.len() {
            if let (Some(high), Some(low)) = (hex(bytes[index + 1]), hex(bytes[index + 2])) {
                out.push((high << 4) | low);
                index += 3;
                continue;
            }
        }
        out.push(bytes[index]);
        index += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

fn hex(byte: u8) -> Option<u8> {
    match byte {
        b'0'..=b'9' => Some(byte - b'0'),
        b'a'..=b'f' => Some(byte - b'a' + 10),
        b'A'..=b'F' => Some(byte - b'A' + 10),
        _ => None,
    }
}

fn check_url(text: &str, policy: &Value, reasons: &mut Vec<String>) {
    let lowered = text.to_ascii_lowercase();
    if !(lowered.starts_with("http://") || lowered.starts_with("https://")) {
        reasons.push("only http and https URLs are allowed".to_string());
        return;
    }
    let rest = text.split_once("://").map(|(_, rest)| rest).unwrap_or("");
    let authority = rest.split(['/', '?', '#']).next().unwrap_or("");
    if authority.contains('@') {
        reasons.push("URL userinfo is not allowed".to_string());
        return;
    }
    let Some(host) = host_from_authority(authority) else {
        reasons.push("URL host is missing".to_string());
        return;
    };
    if host.is_empty() {
        reasons.push("URL host is missing".to_string());
        return;
    }
    if blocked_host(&host) {
        reasons.push(format!("host '{host}' is not allowed"));
        return;
    }
    if list_field(policy, "deny_hosts")
        .unwrap_or_default()
        .iter()
        .any(|name| name.eq_ignore_ascii_case(&host))
    {
        reasons.push(format!("host '{host}' is denied"));
        return;
    }
    if let Some(allowed) = list_field(policy, "allow_hosts") {
        if !allowed.iter().any(|name| name.eq_ignore_ascii_case(&host)) {
            reasons.push(format!("host '{host}' is not on the allowlist"));
        }
    }
}

fn host_from_authority(authority: &str) -> Option<String> {
    let host = if let Some(rest) = authority.strip_prefix('[') {
        let end = rest.find(']')?;
        rest[..end].to_string()
    } else if let Some((host, port)) = authority.rsplit_once(':') {
        if !host.contains(':') && port.chars().all(|ch| ch.is_ascii_digit()) {
            host.to_string()
        } else {
            authority.to_string()
        }
    } else {
        authority.to_string()
    };
    Some(host.trim_end_matches('.').to_ascii_lowercase())
}

fn blocked_host(host: &str) -> bool {
    if host == "localhost" || host.ends_with(".localhost") {
        return true;
    }
    if let Ok(ip) = host.parse::<IpAddr>() {
        return blocked_ip(ip);
    }
    noncanonical_numeric_host(host)
}

fn blocked_ip(ip: IpAddr) -> bool {
    match ip {
        IpAddr::V4(v4) => blocked_v4(v4),
        IpAddr::V6(v6) => {
            if let Some(v4) = v6.to_ipv4_mapped() {
                return blocked_v4(v4);
            }
            v6.is_loopback()
                || v6.is_unspecified()
                || v6.is_multicast()
                || v6.is_unicast_link_local()
                || unique_local(v6)
        }
    }
}

fn blocked_v4(v4: Ipv4Addr) -> bool {
    let octets = v4.octets();
    v4.is_loopback()
        || v4.is_private()
        || v4.is_link_local()
        || v4.is_unspecified()
        || v4.is_multicast()
        || v4.is_broadcast()
        || (octets[0] == 100 && (64..=127).contains(&octets[1]))
}

fn unique_local(v6: Ipv6Addr) -> bool {
    (v6.segments()[0] & 0xfe00) == 0xfc00
}

fn noncanonical_numeric_host(host: &str) -> bool {
    let labels: Vec<&str> = host.split('.').collect();
    if labels.len() == 1 {
        return integer_literal(labels[0]);
    }
    labels.iter().all(|label| integer_literal(label))
}

fn integer_literal(label: &str) -> bool {
    if label.is_empty() {
        return false;
    }
    if let Some(hex) = label
        .strip_prefix("0x")
        .or_else(|| label.strip_prefix("0X"))
    {
        return !hex.is_empty() && hex.chars().all(|ch| ch.is_ascii_hexdigit());
    }
    label.chars().all(|ch| ch.is_ascii_digit())
}

fn check_command(text: &str, reasons: &mut Vec<String>) {
    if text.contains([';', '|', '&', '`', '\n', '\r']) || text.contains("$(") {
        reasons.push("shell metacharacters are not allowed".to_string());
    }
    let lowered = text.to_ascii_lowercase();
    if lowered.contains("rm -rf") || lowered.contains("mkfs") || lowered.contains("dd if=") {
        reasons.push("destructive command is not allowed".to_string());
    }
}

fn check_sql(text: &str, reasons: &mut Vec<String>) {
    if text.contains(';') {
        reasons.push("multiple SQL statements are not allowed".to_string());
    }
    if DESTRUCTIVE_SQL.is_match(text) {
        reasons.push("destructive SQL is not allowed".to_string());
    }
}

#[cfg(feature = "python")]
use pyo3::prelude::*;

#[cfg(feature = "python")]
#[pyfunction]
pub fn action_evaluate(py: Python<'_>, call_json: &str, policy_json: &str) -> (bool, Vec<String>) {
    let call_json = call_json.to_owned();
    let policy_json = policy_json.to_owned();
    py.detach(move || evaluate_action(&call_json, &policy_json))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn policy() -> &'static str {
        r#"{
            "allow_tools": ["read_file", "fetch", "run_sql", "shell"],
            "deny_tools": ["shell"],
            "allow_hosts": ["api.example.com"],
            "schemas": {
                "read_file": {
                    "type": "object",
                    "required": ["path"],
                    "additionalProperties": false,
                    "properties": {"path": {"type": "string"}}
                }
            },
            "workspace_root": "/srv/app",
            "mcp_tools": {"files": ["read_file"]}
        }"#
    }

    #[test]
    fn deny_list_wins_over_allow_list() {
        let call = r#"{"tool":"shell","arguments":{"command":"echo hi"}}"#;
        let (allowed, reasons) = evaluate_action(call, policy());
        assert!(!allowed);
        assert!(reasons.iter().any(|reason| reason.contains("denied")));
    }

    #[test]
    fn traversal_and_private_hosts_are_denied() {
        let path = r#"{"tool":"read_file","arguments":{"path":"../etc/passwd"}}"#;
        assert!(!evaluate_action(path, policy()).0);
        let encoded = r#"{"tool":"read_file","arguments":{"path":"%2e%2e/secret"}}"#;
        assert!(!evaluate_action(encoded, policy()).0);
        let url = r#"{"tool":"fetch","arguments":{"url":"http://127.0.0.1/latest"}}"#;
        assert!(!evaluate_action(url, policy()).0);
        let allowed = r#"{"tool":"fetch","arguments":{"url":"https://api.example.com/v1"}}"#;
        assert!(evaluate_action(allowed, policy()).0);
    }

    #[test]
    fn noncanonical_and_special_hosts_are_denied() {
        let open = r#"{"allow_tools":["fetch"]}"#;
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
        ] {
            let call = format!(r#"{{"tool":"fetch","arguments":{{"url":"{url}"}}}}"#);
            assert!(!evaluate_action(&call, open).0, "{url}");
        }
        let fcm = r#"{"tool":"fetch","arguments":{"url":"https://fcm.googleapis.com"}}"#;
        let query =
            r#"{"tool":"fetch","arguments":{"url":"https://api.example.com/users?email=a@b.com"}}"#;
        assert!(evaluate_action(fcm, open).0);
        assert!(evaluate_action(query, open).0);
    }

    #[test]
    fn destructive_sql_words_ignore_spacing_and_substrings() {
        let open = r#"{"allow_tools":["run_sql"]}"#;
        for query in [
            "DROP\nTABLE users",
            "DROP\tTABLE users",
            "DROP/**/TABLE users",
            "DELETE\nFROM users",
        ] {
            let call = serde_json::json!({"tool": "run_sql", "arguments": {"query": query}});
            assert!(!evaluate_action(&call.to_string(), open).0, "{query}");
        }
        let safe = r#"{"tool":"run_sql","arguments":{"query":"SELECT raindrop FROM weather"}}"#;
        assert!(evaluate_action(safe, open).0);
    }

    #[test]
    fn malformed_calls_fail_closed() {
        assert!(!evaluate_action("[]", policy()).0);
        assert!(!evaluate_action(r#"{"arguments":{}}"#, policy()).0);
        assert!(!evaluate_action(r#"{"tool":"read_file","arguments":[]}"#, policy()).0);
        assert!(!evaluate_action(r#"{"tool":"read_file","arguments":{"path":1}}"#, policy()).0);
    }
}

#[cfg(test)]
mod properties {
    use super::*;
    use proptest::prelude::*;

    proptest! {
        #![proptest_config(crate::property_config())]

        #[test]
        fn unknown_tools_are_denied(name in "[a-z]{1,12}") {
            prop_assume!(name != "read_file");
            let call = format!(r#"{{"tool":"{name}","arguments":{{}}}}"#);
            let policy = r#"{"allow_tools":["read_file"]}"#;
            prop_assert!(!evaluate_action(&call, policy).0);
        }
    }
}
