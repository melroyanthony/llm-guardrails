//! Deterministic tool-call and MCP policy checks.

use std::net::{IpAddr, Ipv4Addr, Ipv6Addr};
use std::path::{Component, Path, PathBuf};

use once_cell::sync::Lazy;
use regex::Regex;
use serde_json::Value;
use unicode_normalization::UnicodeNormalization;

static DESTRUCTIVE_SQL: Lazy<Regex> = Lazy::new(|| {
    Regex::new(
        r"(?i)\b(?:drop|truncate|alter|grant|revoke|delete|insert|update|create|replace|merge|copy|call|exec|execute|do)\b",
    )
    .unwrap()
});

const POLICY_KEYS: &[&str] = &[
    "allow_tools",
    "deny_tools",
    "allow_hosts",
    "deny_hosts",
    "mcp_tools",
    "schemas",
    "workspace_root",
    "arg_types",
];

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
    check_tool_lists(tool, call.get("server"), &policy, &mut reasons);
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
    for key in object.keys() {
        if !POLICY_KEYS.contains(&key.as_str()) {
            return Err(format!("unknown policy field '{key}'"));
        }
    }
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
    if let Some(value) = object.get("arg_types") {
        if !value.is_null() {
            let Some(tools) = value.as_object() else {
                return Err("arg_types must be an object".to_string());
            };
            for (tool, args) in tools {
                if tool.trim().is_empty() {
                    return Err("arg_types tool names must be strings".to_string());
                }
                let Some(fields) = args.as_object() else {
                    return Err("arg_types entries must be objects".to_string());
                };
                if !tool_named_in_allow_or_mcp(tool, policy) {
                    return Err(format!(
                        "arg_types tool '{tool}' is not in allow_tools or mcp_tools"
                    ));
                }
                for kind in fields.values() {
                    let Some(name) = kind.as_str() else {
                        return Err("arg_types values must be strings".to_string());
                    };
                    if !matches!(name, "url" | "path" | "command" | "sql" | "text") {
                        return Err(
                            "arg_types values must be url, path, command, sql, or text".to_string()
                        );
                    }
                }
            }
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

fn names_equal(left: &str, right: &str) -> bool {
    left.eq_ignore_ascii_case(right)
}

fn tool_named_in_allow_or_mcp(tool: &str, policy: &Value) -> bool {
    if list_field(policy, "allow_tools").is_some_and(|allowed| list_contains(&allowed, tool)) {
        return true;
    }
    let Some(servers) = mcp_servers(policy) else {
        return false;
    };
    servers
        .values()
        .any(|tools| string_list(tools).is_some_and(|allowed| list_contains(&allowed, tool)))
}

fn list_contains(names: &[String], value: &str) -> bool {
    names.iter().any(|name| names_equal(name, value))
}

fn check_tool_lists(tool: &str, server: Option<&Value>, policy: &Value, reasons: &mut Vec<String>) {
    if list_field(policy, "deny_tools")
        .unwrap_or_default()
        .iter()
        .any(|name| names_equal(name, tool))
    {
        reasons.push(format!("tool '{tool}' is denied"));
        return;
    }
    if let Some(allowed) = list_field(policy, "allow_tools") {
        if !list_contains(&allowed, tool) {
            reasons.push(format!("tool '{tool}' is not allowed"));
        }
        return;
    }
    if mcp_call_allowed(tool, server, policy) {
        return;
    }
    reasons.push(format!("tool '{tool}' is not allowed"));
}

fn mcp_servers(policy: &Value) -> Option<&serde_json::Map<String, Value>> {
    policy.get("mcp_tools").and_then(Value::as_object)
}

fn mcp_call_allowed(tool: &str, server: Option<&Value>, policy: &Value) -> bool {
    let Some(servers) = mcp_servers(policy) else {
        return false;
    };
    let Some(server) = server.and_then(Value::as_str) else {
        return false;
    };
    servers.iter().any(|(name, tools)| {
        names_equal(name, server)
            && string_list(tools).is_some_and(|allowed| list_contains(&allowed, tool))
    })
}

fn check_mcp(tool: &str, server: Option<&Value>, policy: &Value, reasons: &mut Vec<String>) {
    let Some(servers) = mcp_servers(policy) else {
        if server.is_some() {
            reasons.push("MCP server is not in the policy".to_string());
        }
        return;
    };
    let Some(server) = server else {
        reasons.push("MCP server is required".to_string());
        return;
    };
    let Some(server) = server.as_str() else {
        reasons.push("MCP server must be a string".to_string());
        return;
    };
    let matched = servers.iter().find(|(name, _)| names_equal(name, server));
    match matched.and_then(|(_, tools)| string_list(tools)) {
        Some(tools) if list_contains(&tools, tool) => {}
        Some(_) => reasons.push(format!(
            "tool '{tool}' is not allowed on MCP server '{server}'"
        )),
        None => reasons.push(format!("MCP server '{server}' is not allowed")),
    }
}

fn schema_for_tool<'a>(tool: &str, policy: &'a Value) -> Option<&'a Value> {
    policy
        .get("schemas")
        .and_then(Value::as_object)
        .and_then(|schemas| {
            schemas
                .iter()
                .find(|(name, _)| names_equal(name, tool))
                .map(|(_, schema)| schema)
        })
}

fn check_schema(tool: &str, arguments: &Value, policy: &Value, reasons: &mut Vec<String>) {
    let Some(schema) = schema_for_tool(tool, policy) else {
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

fn declared_kind<'a>(tool: &str, key: Option<&str>, policy: &'a Value) -> Option<&'a str> {
    let key = key?;
    let tools = policy.get("arg_types")?.as_object()?;
    let fields = tools
        .iter()
        .find(|(name, _)| names_equal(name, tool))?
        .1
        .as_object()?;
    fields
        .iter()
        .find(|(name, _)| names_equal(name, key))
        .and_then(|(_, kind)| kind.as_str())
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
    match declared_kind(tool, key, policy) {
        Some("path") => check_path(text, policy, reasons),
        Some("url") => check_url(text, policy, reasons),
        Some("command") => check_command(text, reasons),
        Some("sql") => check_sql(text, reasons),
        Some("text") => {}
        Some(kind) => reasons.push(format!(
            "argument type '{kind}' is not url, path, command, sql, or text"
        )),
        None => reasons.push(undeclared_argument_reason(key)),
    }
}

fn undeclared_argument_reason(key: Option<&str>) -> String {
    match key {
        Some(name) => format!("argument '{name}' has no declared type in arg_types"),
        None => "argument has no declared type in arg_types".to_string(),
    }
}

fn check_path(text: &str, policy: &Value, reasons: &mut Vec<String>) {
    let Some(decoded) = percent_decode_fixpoint(text) else {
        reasons.push("path traversal is not allowed".to_string());
        return;
    };
    if decoded.contains('\0') {
        reasons.push("path traversal is not allowed".to_string());
        return;
    }
    if tilde_user_path(&decoded) {
        reasons.push("tilde user expansion is not allowed".to_string());
        return;
    }
    let expanded = expand_path(&decoded);
    if has_dot_dot(&expanded) {
        reasons.push("path traversal is not allowed".to_string());
        return;
    }
    let root = policy.get("workspace_root").and_then(Value::as_str);
    let absolute = is_absolute_path(&expanded);
    match root {
        Some(root) => {
            let candidate = if absolute {
                PathBuf::from(&expanded)
            } else {
                Path::new(root).join(&expanded)
            };
            if !under_root(&candidate, Path::new(root)) {
                reasons.push("path is outside the workspace".to_string());
            }
        }
        None if absolute => reasons.push("absolute path is not allowed".to_string()),
        _ => {}
    }
}

fn tilde_user_path(path: &str) -> bool {
    path.starts_with('~') && path != "~" && !path.starts_with("~/") && !path.starts_with("~\\")
}

fn expand_path(text: &str) -> String {
    let mut expanded = text.to_string();
    if expanded == "~" || expanded.starts_with("~/") || expanded.starts_with("~\\") {
        if let Ok(home) = std::env::var("HOME") {
            expanded = format!("{home}{}", &expanded[1..]);
        }
    }
    expanded = expand_dollar_vars(&expanded);
    expand_percent_vars(&expanded)
}

fn expand_dollar_vars(text: &str) -> String {
    let mut out = String::new();
    let mut chars = text.chars().peekable();
    while let Some(ch) = chars.next() {
        if ch != '$' {
            out.push(ch);
            continue;
        }
        if chars.peek() == Some(&'{') {
            chars.next();
            let mut name = String::new();
            let mut closed = false;
            for next in chars.by_ref() {
                if next == '}' {
                    closed = true;
                    break;
                }
                name.push(next);
            }
            if closed {
                out.push_str(&std::env::var(&name).unwrap_or_default());
            } else {
                out.push('$');
                out.push('{');
                out.push_str(&name);
            }
            continue;
        }
        let mut name = String::new();
        while let Some(next) = chars.peek() {
            if next.is_ascii_alphanumeric() || *next == '_' {
                name.push(*next);
                chars.next();
            } else {
                break;
            }
        }
        if name.is_empty() {
            out.push('$');
        } else {
            out.push_str(&std::env::var(&name).unwrap_or_default());
        }
    }
    out
}

fn expand_percent_vars(text: &str) -> String {
    let mut out = String::new();
    let mut rest = text;
    while let Some(start) = rest.find('%') {
        out.push_str(&rest[..start]);
        let after = &rest[start + 1..];
        if let Some(end) = after.find('%') {
            let name = &after[..end];
            if !name.is_empty()
                && name
                    .chars()
                    .all(|ch| ch.is_ascii_alphanumeric() || ch == '_')
            {
                out.push_str(&std::env::var(name).unwrap_or_default());
                rest = &after[end + 1..];
                continue;
            }
        }
        out.push('%');
        rest = after;
    }
    out.push_str(rest);
    out
}

fn has_dot_dot(path: &str) -> bool {
    path.split(['/', '\\']).any(|part| part == "..")
}

fn is_absolute_path(path: &str) -> bool {
    path.starts_with('/') || path.starts_with('\\') || has_drive(path)
}

fn has_drive(path: &str) -> bool {
    let bytes = path.as_bytes();
    bytes.len() >= 2 && bytes[0].is_ascii_alphabetic() && bytes[1] == b':'
}

fn lexical_normalize(path: &Path) -> PathBuf {
    let mut out = PathBuf::new();
    for component in path.components() {
        match component {
            Component::CurDir => {}
            Component::ParentDir => {
                out.pop();
            }
            other => out.push(other.as_os_str()),
        }
    }
    out
}

fn resolve_existing_prefix(path: &Path) -> PathBuf {
    let normalized = lexical_normalize(path);
    let mut existing = normalized.clone();
    let mut missing = Vec::new();
    while !existing.as_os_str().is_empty() && !existing.exists() {
        if let Some(name) = existing.file_name() {
            missing.push(name.to_os_string());
        } else {
            break;
        }
        if !existing.pop() {
            break;
        }
    }
    let mut resolved = existing.canonicalize().unwrap_or(existing);
    for name in missing.into_iter().rev() {
        resolved.push(name);
    }
    resolved
}

fn under_root(path: &Path, root: &Path) -> bool {
    let path = resolve_existing_prefix(path);
    let root = resolve_existing_prefix(root);
    path == root || path.starts_with(&root)
}

fn percent_decode_fixpoint(text: &str) -> Option<String> {
    let mut current = text.to_string();
    for _ in 0..8 {
        let next = percent_decode(&current);
        if next == current {
            return Some(current);
        }
        current = next;
    }
    if percent_decode(&current) == current {
        Some(current)
    } else {
        None
    }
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

fn normalize_url_text(text: &str) -> String {
    text.nfkc()
        .map(|ch| match ch {
            '\u{3002}' | '\u{ff0e}' | '\u{ff61}' => '.',
            '\u{ff0f}' | '\u{2044}' | '\u{2215}' => '/',
            '\u{ff3c}' => '\\',
            other => other,
        })
        .collect()
}

fn is_invisible_format(ch: char) -> bool {
    matches!(
        ch,
        '\u{00AD}'
            | '\u{034F}'
            | '\u{061C}'
            | '\u{180E}'
            | '\u{200B}'..='\u{200F}'
            | '\u{202A}'..='\u{202E}'
            | '\u{2060}'..='\u{2064}'
            | '\u{2066}'..='\u{2069}'
            | '\u{FEFF}'
            | '\u{FE00}'..='\u{FE0F}'
            | '\u{FFF9}'..='\u{FFFB}'
    )
}

fn check_url(text: &str, policy: &Value, reasons: &mut Vec<String>) {
    if text.chars().any(char::is_control) {
        reasons.push("URL contains a control character".to_string());
        return;
    }
    if text.chars().any(is_invisible_format) {
        reasons.push("URL contains an invisible format character".to_string());
        return;
    }
    let normalized = normalize_url_text(text);
    let lowered = normalized.to_ascii_lowercase();
    if !(lowered.starts_with("http://") || lowered.starts_with("https://")) {
        reasons.push("only http and https URLs are allowed".to_string());
        return;
    }
    let rest = normalized
        .split_once("://")
        .map(|(_, rest)| rest)
        .unwrap_or("");
    let authority = rest.split(['/', '\\', '?', '#']).next().unwrap_or("");
    if authority.contains('@') {
        reasons.push("URL userinfo is not allowed".to_string());
        return;
    }
    let Some(host) = host_from_authority(authority) else {
        reasons.push("URL host is missing".to_string());
        return;
    };
    let Some(canonical) = canonical_host(&host) else {
        reasons.push("URL host is missing".to_string());
        return;
    };
    if canonical.is_empty() {
        reasons.push("URL host is missing".to_string());
        return;
    }
    let allowed_hosts = list_field(policy, "allow_hosts");
    let explicitly_allowed = allowed_hosts
        .as_ref()
        .is_some_and(|hosts| hosts.iter().any(|name| host_equal(name, &canonical)));
    if blocked_host(&canonical) && !explicitly_allowed {
        reasons.push(format!("host '{canonical}' is not allowed"));
        return;
    }
    if list_field(policy, "deny_hosts")
        .unwrap_or_default()
        .iter()
        .any(|name| host_equal(name, &canonical))
    {
        reasons.push(format!("host '{canonical}' is denied"));
        return;
    }
    if let Some(allowed) = allowed_hosts {
        if !allowed.iter().any(|name| host_equal(name, &canonical)) {
            reasons.push(format!("host '{canonical}' is not on the allowlist"));
        }
    }
}

fn host_equal(left: &str, right: &str) -> bool {
    match (canonical_host(left), canonical_host(right)) {
        (Some(left), Some(right)) => left == right,
        _ => left.eq_ignore_ascii_case(right),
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
    Some(host)
}

fn canonical_host(host: &str) -> Option<String> {
    let normalized = normalize_url_text(host);
    let host_only = normalized
        .split(['/', '\\', '?', '#'])
        .next()
        .unwrap_or("")
        .rsplit('@')
        .next()
        .unwrap_or("");
    let stripped = host_only
        .trim()
        .trim_end_matches('.')
        .trim_matches(|ch| ch == '[' || ch == ']');
    let without_zone = stripped.split('%').next().unwrap_or(stripped);
    if without_zone.is_empty() {
        return None;
    }
    if let Some(ip) = parse_special_ip(without_zone) {
        return Some(ip.to_string());
    }
    let mut labels = Vec::new();
    for label in without_zone.split('.') {
        labels.push(punycode_label(label)?);
    }
    Some(labels.join(".").to_ascii_lowercase())
}

fn parse_special_ip(host: &str) -> Option<IpAddr> {
    if let Ok(ip) = host.parse::<IpAddr>() {
        return Some(unmap_ip(ip));
    }
    if let Some(v4) = parse_numeric_ipv4(host) {
        return Some(IpAddr::V4(v4));
    }
    None
}

fn unmap_ip(ip: IpAddr) -> IpAddr {
    match ip {
        IpAddr::V6(v6) => {
            if let Some(v4) = v6.to_ipv4_mapped() {
                return IpAddr::V4(v4);
            }
            if let Some(v4) = nat64_ipv4(v6) {
                return IpAddr::V4(v4);
            }
            if let Some(v4) = ipv4_compatible(v6) {
                return IpAddr::V4(v4);
            }
            IpAddr::V6(v6)
        }
        other => other,
    }
}

fn ipv4_compatible(v6: Ipv6Addr) -> Option<Ipv4Addr> {
    if v6.is_unspecified() || v6.is_loopback() {
        return None;
    }
    let segments = v6.segments();
    if segments[0..6] == [0, 0, 0, 0, 0, 0] {
        return Some(ipv4_from_tail(segments[6], segments[7]));
    }
    None
}

fn ipv4_from_tail(high: u16, low: u16) -> Ipv4Addr {
    Ipv4Addr::new(
        (high >> 8) as u8,
        (high & 0xff) as u8,
        (low >> 8) as u8,
        (low & 0xff) as u8,
    )
}

fn nat64_ipv4(v6: Ipv6Addr) -> Option<Ipv4Addr> {
    let segments = v6.segments();
    if segments[0] == 0x64 && segments[1] == 0xff9b && segments[2..6] == [0, 0, 0, 0] {
        return Some(ipv4_from_tail(segments[6], segments[7]));
    }
    None
}

fn parse_numeric_ipv4(host: &str) -> Option<Ipv4Addr> {
    let labels: Vec<&str> = host.split('.').collect();
    if labels.len() == 1 {
        return parse_u32_literal(labels[0]).map(Ipv4Addr::from);
    }
    if labels.iter().all(|label| integer_literal(label)) {
        let mut octets = [0u8; 4];
        if labels.len() == 4 {
            for (index, label) in labels.iter().enumerate() {
                octets[index] = u8::try_from(parse_u32_literal(label)?).ok()?;
            }
            return Some(Ipv4Addr::from(octets));
        }
        if labels.len() == 2 {
            let head = parse_u32_literal(labels[0])?;
            let tail = parse_u32_literal(labels[1])?;
            if head <= 255 && tail <= 0x00ff_ffff {
                return Some(Ipv4Addr::from((head << 24) | tail));
            }
        }
        if labels.len() == 3 {
            let head = parse_u32_literal(labels[0])?;
            let mid = parse_u32_literal(labels[1])?;
            let tail = parse_u32_literal(labels[2])?;
            if head <= 255 && mid <= 255 && tail <= 0xffff {
                return Some(Ipv4Addr::from((head << 24) | (mid << 16) | tail));
            }
        }
    }
    None
}

fn parse_u32_literal(label: &str) -> Option<u32> {
    if let Some(hex) = label
        .strip_prefix("0x")
        .or_else(|| label.strip_prefix("0X"))
    {
        return u32::from_str_radix(hex, 16).ok();
    }
    if label.len() > 1 && label.starts_with('0') && label.chars().all(|ch| ch.is_ascii_digit()) {
        return u32::from_str_radix(label, 8).ok();
    }
    label.parse().ok()
}

fn punycode_label(label: &str) -> Option<String> {
    if label.is_ascii() {
        return Some(label.to_ascii_lowercase());
    }
    let mut output = String::from("xn--");
    let lower: Vec<char> = label.chars().flat_map(|ch| ch.to_lowercase()).collect();
    let basic: String = lower.iter().copied().filter(char::is_ascii).collect();
    output.push_str(&basic);
    if !basic.is_empty() {
        output.push('-');
    }
    let mut n = 128u32;
    let mut delta = 0u32;
    let mut bias = 72u32;
    let mut handled = basic.chars().count();
    let total = lower.len();
    while handled < total {
        let mut next = u32::MAX;
        for ch in &lower {
            let code = *ch as u32;
            if code >= n && code < next {
                next = code;
            }
        }
        delta = delta.checked_add((next - n).checked_mul(handled as u32 + 1)?)?;
        n = next;
        for ch in &lower {
            let code = *ch as u32;
            if code < n {
                delta = delta.checked_add(1)?;
            }
            if code == n {
                let mut q = delta;
                let mut k = 36u32;
                loop {
                    let t = if k <= bias {
                        1
                    } else if k >= bias + 26 {
                        26
                    } else {
                        k - bias
                    };
                    if q < t {
                        break;
                    }
                    output.push(puny_digit(t + ((q - t) % (36 - t)))?);
                    q = (q - t) / (36 - t);
                    k += 36;
                }
                output.push(puny_digit(q)?);
                bias = adapt(delta, handled as u32 + 1, handled == basic.chars().count());
                delta = 0;
                handled += 1;
            }
        }
        delta = delta.checked_add(1)?;
        n = n.checked_add(1)?;
    }
    Some(output)
}

fn puny_digit(value: u32) -> Option<char> {
    match value {
        0..=25 => char::from_u32(value + u32::from(b'a')),
        26..=35 => char::from_u32(value - 26 + u32::from(b'0')),
        _ => None,
    }
}

fn adapt(mut delta: u32, points: u32, first: bool) -> u32 {
    delta = if first { delta / 700 } else { delta / 2 };
    delta += delta / points;
    let mut k = 0;
    while delta > 35 * 26 / 2 {
        delta /= 35;
        k += 36;
    }
    k + (((35 + 1) * delta) / (delta + 38))
}

fn blocked_host(host: &str) -> bool {
    if host == "localhost"
        || host.ends_with(".localhost")
        || host == "metadata.google.internal"
        || host == "metadata.goog"
        || host == "instance-data"
        || rebinding_host(host)
    {
        return true;
    }
    if let Ok(ip) = host.parse::<IpAddr>() {
        return blocked_ip(unmap_ip(ip));
    }
    noncanonical_numeric_host(host)
}

fn rebinding_host(host: &str) -> bool {
    const SUFFIXES: &[&str] = &[
        "nip.io",
        "sslip.io",
        "xip.io",
        "localtest.me",
        "lvh.me",
        "metadata.google.internal",
        "metadata.goog",
    ];
    SUFFIXES
        .iter()
        .any(|suffix| host == *suffix || host.ends_with(&format!(".{suffix}")))
}

fn blocked_ip(ip: IpAddr) -> bool {
    match ip {
        IpAddr::V4(v4) => blocked_v4(v4),
        IpAddr::V6(v6) => {
            if let Some(v4) = v6
                .to_ipv4_mapped()
                .or_else(|| nat64_ipv4(v6))
                .or_else(|| ipv4_compatible(v6))
            {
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
        || octets == [169, 254, 169, 254]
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

const ALLOWED_COMMANDS: &[&str] = &[
    "date", "echo", "false", "hostname", "ls", "printf", "pwd", "true", "uname", "whoami",
];

fn check_command(text: &str, reasons: &mut Vec<String>) {
    if text.contains(['>', '<', '|', ';', '&', '`', '\n', '\r']) || text.contains("$(") {
        reasons.push("shell metacharacters are not allowed".to_string());
        return;
    }
    let Some(name) = command_name(text) else {
        reasons.push("command is not on the allowlist".to_string());
        return;
    };
    if !ALLOWED_COMMANDS
        .iter()
        .any(|allowed| name.eq_ignore_ascii_case(allowed))
    {
        reasons.push("command is not on the allowlist".to_string());
    }
}

fn command_name(text: &str) -> Option<String> {
    let token = text.split_whitespace().next()?;
    if token.starts_with('\\') || token.contains('/') || token.contains('\\') {
        return None;
    }
    Some(token.to_string())
}

struct SqlScan {
    text: String,
    unclosed_quote: bool,
    unclosed_dollar: bool,
    executable_comment: bool,
}

fn sql_scan(text: &str, backslash: bool, dollar: bool) -> SqlScan {
    let chars: Vec<char> = text.chars().collect();
    let mut out = String::new();
    let mut index = 0;
    let mut unclosed_quote = false;
    let mut unclosed_dollar = false;
    let mut executable_comment = false;
    while index < chars.len() {
        let ch = chars[index];
        if ch == '-' && chars.get(index + 1) == Some(&'-') {
            index += 2;
            while index < chars.len() && chars[index] != '\n' {
                index += 1;
            }
            if index < chars.len() && chars[index] == '\n' {
                out.push('\n');
                index += 1;
            }
            out.push(' ');
            continue;
        }
        if ch == '#' {
            index += 1;
            while index < chars.len() && chars[index] != '\n' {
                index += 1;
            }
            if index < chars.len() && chars[index] == '\n' {
                out.push('\n');
                index += 1;
            }
            out.push(' ');
            continue;
        }
        if ch == '/' && chars.get(index + 1) == Some(&'*') {
            if chars.get(index + 2) == Some(&'!') {
                executable_comment = true;
            }
            index += 2;
            while index + 1 < chars.len() && !(chars[index] == '*' && chars[index + 1] == '/') {
                index += 1;
            }
            if index + 1 < chars.len() {
                index += 2;
            } else {
                index = chars.len();
            }
            out.push(' ');
            continue;
        }
        if dollar {
            if let Some((tag, content_start)) = dollar_open(&chars, index) {
                let closer = format!("${tag}$");
                if let Some(end) = find_dollar_close(&chars, content_start, &closer) {
                    index = end;
                    out.push(' ');
                    continue;
                }
                unclosed_dollar = true;
                out.push(' ');
                out.extend(chars[content_start..].iter());
                break;
            }
        }
        if ch == '\'' || ch == '"' {
            let quote = ch;
            index += 1;
            let mut closed = false;
            let start = index;
            while index < chars.len() {
                if backslash && chars[index] == '\\' {
                    index += 1;
                    if index < chars.len() {
                        index += 1;
                    }
                    continue;
                }
                if chars[index] == quote {
                    if chars.get(index + 1) == Some(&quote) {
                        index += 2;
                        continue;
                    }
                    index += 1;
                    closed = true;
                    break;
                }
                index += 1;
            }
            if !closed {
                unclosed_quote = true;
                out.push(' ');
                out.extend(chars[start..].iter());
                break;
            }
            out.push(' ');
            continue;
        }
        out.push(ch);
        index += 1;
    }
    SqlScan {
        text: out,
        unclosed_quote,
        unclosed_dollar,
        executable_comment,
    }
}

fn dollar_open(chars: &[char], start: usize) -> Option<(String, usize)> {
    if chars.get(start) != Some(&'$') {
        return None;
    }
    let mut index = start + 1;
    if chars.get(index) == Some(&'$') {
        return Some((String::new(), index + 1));
    }
    let first = *chars.get(index)?;
    if !(first.is_ascii_alphabetic() || first == '_') {
        return None;
    }
    index += 1;
    while index < chars.len() && (chars[index].is_ascii_alphanumeric() || chars[index] == '_') {
        index += 1;
    }
    if chars.get(index) == Some(&'$') {
        let tag: String = chars[start + 1..index].iter().collect();
        return Some((tag, index + 1));
    }
    None
}

fn find_dollar_close(chars: &[char], start: usize, closer: &str) -> Option<usize> {
    let needle: Vec<char> = closer.chars().collect();
    let mut index = start;
    while index + needle.len() <= chars.len() {
        if chars[index..index + needle.len()] == needle {
            return Some(index + needle.len());
        }
        index += 1;
    }
    None
}

fn push_reason(reasons: &mut Vec<String>, reason: &str) {
    if !reasons.iter().any(|existing| existing == reason) {
        reasons.push(reason.to_string());
    }
}

fn read_only_sql(scan: &str) -> bool {
    let Some(keyword) = scan
        .split(|ch: char| !ch.is_ascii_alphabetic())
        .find(|token| !token.is_empty())
    else {
        return false;
    };
    matches!(
        keyword.to_ascii_uppercase().as_str(),
        "SELECT" | "EXPLAIN" | "SHOW" | "DESCRIBE"
    )
}

fn check_sql(text: &str, reasons: &mut Vec<String>) {
    for backslash in [false, true] {
        for dollar in [false, true] {
            let scan = sql_scan(text, backslash, dollar);
            if scan.executable_comment {
                push_reason(reasons, "executable SQL comments are not allowed");
            }
            if scan.unclosed_quote {
                push_reason(reasons, "unclosed SQL string literal is not allowed");
            }
            if scan.unclosed_dollar {
                push_reason(reasons, "unclosed SQL dollar quote is not allowed");
            }
            if scan.text.contains(';') {
                push_reason(reasons, "multiple SQL statements are not allowed");
            }
            if !read_only_sql(&scan.text) {
                push_reason(reasons, "SQL statement is not on the read-only allowlist");
            }
            if DESTRUCTIVE_SQL.is_match(&scan.text) {
                push_reason(reasons, "destructive SQL is not allowed");
            }
            let collapsed = scan
                .text
                .split_whitespace()
                .collect::<Vec<_>>()
                .join(" ")
                .to_ascii_lowercase();
            if collapsed.contains("into outfile")
                || collapsed.contains("into dumpfile")
                || (collapsed.contains("copy") && collapsed.contains("to program"))
            {
                push_reason(reasons, "SQL statement is not on the read-only allowlist");
            }
        }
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
            "mcp_tools": {"files": ["read_file", "fetch", "run_sql", "shell"]},
            "arg_types": {
                "read_file": {"path": "path"},
                "fetch": {"url": "url"},
                "run_sql": {"query": "sql"},
                "shell": {"command": "command"}
            }
        }"#
    }

    #[test]
    fn deny_list_wins_over_allow_list() {
        let call = r#"{"tool":"shell","arguments":{"command":"echo hi"},"server":"files"}"#;
        let (allowed, reasons) = evaluate_action(call, policy());
        assert!(!allowed);
        assert!(reasons.iter().any(|reason| reason.contains("denied")));
    }

    #[test]
    fn unset_allow_tools_denies_unless_mcp_lists_the_call() {
        let open = r#"{"deny_tools":["shell"]}"#;
        let call = r#"{"tool":"read_file","arguments":{}}"#;
        assert!(!evaluate_action(call, open).0);
        let mcp = r#"{"mcp_tools":{"files":["read_file"]}}"#;
        let scoped = r#"{"tool":"read_file","arguments":{},"server":"files"}"#;
        assert!(evaluate_action(scoped, mcp).0);
        assert!(!evaluate_action(call, mcp).0);
    }

    #[test]
    fn traversal_and_private_hosts_are_denied() {
        let path = r#"{"tool":"read_file","arguments":{"path":"../etc/passwd"},"server":"files"}"#;
        assert!(!evaluate_action(path, policy()).0);
        let encoded =
            r#"{"tool":"read_file","arguments":{"path":"%2e%2e/secret"},"server":"files"}"#;
        assert!(!evaluate_action(encoded, policy()).0);
        let url =
            r#"{"tool":"fetch","arguments":{"url":"http://127.0.0.1/latest"},"server":"files"}"#;
        assert!(!evaluate_action(url, policy()).0);
        let allowed =
            r#"{"tool":"fetch","arguments":{"url":"https://api.example.com/v1"},"server":"files"}"#;
        assert!(evaluate_action(allowed, policy()).0);
    }

    #[test]
    fn noncanonical_and_special_hosts_are_denied() {
        let open = r#"{"allow_tools":["fetch"],"arg_types":{"fetch":{"url":"url"}}}"#;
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
            "http://[64:ff9b::7f00:1]/",
            "http://[::1%25lo]/",
            "http://169.254.169.254/",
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
        let open = r#"{"allow_tools":["run_sql"],"arg_types":{"run_sql":{"query":"sql"}}}"#;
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
        let quoted = r#"{"tool":"run_sql","arguments":{"query":"SELECT 'drop table' FROM notes"}}"#;
        assert!(evaluate_action(quoted, open).0);
        let doubled =
            r#"{"tool":"run_sql","arguments":{"query":"SELECT 'don''t drop table' FROM notes"}}"#;
        assert!(evaluate_action(doubled, open).0);
        let windows =
            r#"{"tool":"run_sql","arguments":{"query":"SELECT 'C:\\new\\file' FROM docs"}}"#;
        assert!(evaluate_action(windows, open).0);
        let swallowed = serde_json::json!({
            "tool": "run_sql",
            "arguments": {"query": "SELECT 'a\\' ; DROP TABLE users"}
        });
        assert!(!evaluate_action(&swallowed.to_string(), open).0);
        let escaped_slash = serde_json::json!({
            "tool": "run_sql",
            "arguments": {"query": "SELECT 'a\\\\'; DROP TABLE users"}
        });
        assert!(!evaluate_action(&escaped_slash.to_string(), open).0);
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
        ] {
            let call = serde_json::json!({"tool": "run_sql", "arguments": {"query": query}});
            assert!(!evaluate_action(&call.to_string(), open).0, "{query}");
        }
    }

    #[test]
    fn out_of_range_ipv4_octet_is_not_truncated() {
        assert!(parse_numeric_ipv4("1.2.3.260").is_none());
        assert_ne!(canonical_host("1.2.3.260").as_deref(), Some("1.2.3.4"));
        let open = r#"{"allow_tools":["fetch"],"arg_types":{"fetch":{"url":"url"}}}"#;
        let call = r#"{"tool":"fetch","arguments":{"url":"http://1.2.3.260/"}}"#;
        assert!(!evaluate_action(call, open).0);
    }

    #[test]
    fn path_qualified_rm_and_fullwidth_slash_are_denied() {
        let shell = r#"{"allow_tools":["shell"],"arg_types":{"shell":{"command":"command"}}}"#;
        for command in ["/bin/rm --recursive --force /tmp", "sudo rm -r -f /tmp"] {
            let call = serde_json::json!({"tool": "shell", "arguments": {"command": command}});
            assert!(!evaluate_action(&call.to_string(), shell).0, "{command}");
        }
        let fetch = r#"{"allow_tools":["fetch"],"arg_types":{"fetch":{"url":"url"}}}"#;
        let slash = "http://127.0.0.1\u{ff0f}x";
        let call = serde_json::json!({"tool": "fetch", "arguments": {"url": slash}});
        assert!(!evaluate_action(&call.to_string(), fetch).0);
        let backslash = serde_json::json!({
            "tool": "fetch",
            "arguments": {"url": "http://127.0.0.1\\latest"}
        });
        assert!(!evaluate_action(&backslash.to_string(), fetch).0);
        let escaped_rm = serde_json::json!({
            "tool": "shell",
            "arguments": {"command": "\\rm --recursive --force /tmp"}
        });
        assert!(!evaluate_action(&escaped_rm.to_string(), shell).0);
    }

    #[test]
    fn rebinding_compatible_and_short_ipv4_hosts_are_denied() {
        let open = r#"{"allow_tools":["fetch"],"arg_types":{"fetch":{"url":"url"}}}"#;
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
        ] {
            let call = format!(r#"{{"tool":"fetch","arguments":{{"url":"{url}"}}}}"#);
            assert!(!evaluate_action(&call, open).0, "{url}");
        }
        assert_eq!(canonical_host("127.0.1").as_deref(), Some("127.0.0.1"));
        assert!(host_equal("127.0.1", "127.0.0.1"));
        let allowed = r#"{"allow_tools":["fetch"],"allow_hosts":["127.0.0.1"],"arg_types":{"fetch":{"url":"url"}}}"#;
        let short = r#"{"tool":"fetch","arguments":{"url":"http://127.0.1/"}}"#;
        assert!(evaluate_action(short, allowed).0);
    }

    #[test]
    fn expanding_unicode_label_punycode_terminates() {
        let encoded = canonical_host("İ.example").expect("host");
        assert!(encoded.starts_with("xn--"), "{encoded}");
        assert!(encoded.ends_with(".example"), "{encoded}");
        assert!(encoded.is_ascii(), "{encoded}");
    }

    #[test]
    fn malformed_calls_fail_closed() {
        assert!(!evaluate_action("[]", policy()).0);
        assert!(!evaluate_action(r#"{"arguments":{}}"#, policy()).0);
        assert!(!evaluate_action(r#"{"tool":"read_file","arguments":[]}"#, policy()).0);
        assert!(
            !evaluate_action(
                r#"{"tool":"read_file","arguments":{"path":1},"server":"files"}"#,
                policy()
            )
            .0
        );
    }

    #[test]
    fn missing_arg_types_denies_metadata_url_when_allow_hosts_is_set() {
        let policy = r#"{"allow_tools":["fetch"],"allow_hosts":["api.example.com"]}"#;
        let call =
            r#"{"tool":"fetch","arguments":{"url":"http://169.254.169.254/latest/meta-data"}}"#;
        let (allowed, reasons) = evaluate_action(call, policy);
        assert!(!allowed);
        assert!(reasons.iter().any(|reason| reason.contains("url")));
    }

    #[test]
    fn missing_arg_types_denies_paths_outside_the_workspace() {
        let policy = r#"{"allow_tools":["read_file"],"workspace_root":"/srv/app"}"#;
        for path in ["/etc/passwd", "../../etc/passwd"] {
            let call = serde_json::json!({"tool": "read_file", "arguments": {"path": path}});
            let (allowed, reasons) = evaluate_action(&call.to_string(), policy);
            assert!(!allowed, "{path}");
            assert!(
                reasons.iter().any(|reason| reason.contains("path")),
                "{path}: {reasons:?}"
            );
        }
    }

    #[test]
    fn missing_arg_types_denies_shell_command() {
        let policy = r#"{"allow_tools":["shell"]}"#;
        let call = r#"{"tool":"shell","arguments":{"command":"rm -rf /; id"}}"#;
        let (allowed, reasons) = evaluate_action(call, policy);
        assert!(!allowed);
        assert!(reasons.iter().any(|reason| reason.contains("command")));
    }

    #[test]
    fn missing_arg_types_denies_destructive_sql() {
        let policy = r#"{"allow_tools":["run_sql"]}"#;
        let call = r#"{"tool":"run_sql","arguments":{"query":"DROP TABLE users"}}"#;
        let (allowed, reasons) = evaluate_action(call, policy);
        assert!(!allowed);
        assert!(reasons.iter().any(|reason| reason.contains("query")));
    }

    #[test]
    fn undeclared_sibling_string_argument_is_denied() {
        let policy = r#"{
            "allow_tools":["fetch"],
            "allow_hosts":["api.example.com"],
            "arg_types":{"fetch":{"url":"url"}}
        }"#;
        let call = r#"{
            "tool":"fetch",
            "arguments":{
                "url":"https://api.example.com/v1",
                "address":"http://169.254.169.254/latest/meta-data"
            }
        }"#;
        let (allowed, reasons) = evaluate_action(call, policy);
        assert!(!allowed);
        assert!(reasons.iter().any(|reason| reason.contains("address")));
    }

    #[test]
    fn undeclared_strings_inside_arrays_are_denied() {
        let policy = r#"{"allow_tools":["fetch"],"allow_hosts":["api.example.com"]}"#;
        let nested = serde_json::json!({
            "tool": "fetch",
            "arguments": {"urls": [["http://169.254.169.254/latest/meta-data"]]}
        });
        let (allowed, reasons) = evaluate_action(&nested.to_string(), policy);
        assert!(!allowed);
        assert!(reasons.iter().any(|reason| reason.contains("urls")));
    }

    #[test]
    fn string_with_no_argument_key_is_denied() {
        let policy: Value = serde_json::from_str(r#"{"allow_tools":["fetch"]}"#).unwrap();
        let mut reasons = Vec::new();
        inspect_string(
            "http://169.254.169.254/latest/meta-data",
            None,
            "fetch",
            &policy,
            &mut reasons,
        );
        assert!(reasons.iter().any(|reason| reason.contains("arg_types")));
    }

    #[test]
    fn text_declaration_allows_prose_but_still_checks_nul_and_secrets() {
        let policy = r#"{"allow_tools":["chat"],"arg_types":{"chat":{"body":"text"}}}"#;
        let prose = r#"{"tool":"chat","arguments":{"body":"see http://169.254.169.254/notes and ../etc/passwd"}}"#;
        assert!(evaluate_action(prose, policy).0);
        let nul = serde_json::json!({"tool": "chat", "arguments": {"body": "hello\u{0000}world"}});
        assert!(!evaluate_action(&nul.to_string(), policy).0);
        let secret = format!("AKIA{}", "IOSFODNN7EXAMPLE");
        let call = serde_json::json!({"tool": "chat", "arguments": {"body": secret}});
        assert!(!evaluate_action(&call.to_string(), policy).0);
    }

    #[test]
    fn unknown_tool_name_in_arg_types_is_rejected() {
        let policy = r#"{"allow_tools":["fetch"],"arg_types":{"fech":{"url":"url"}}}"#;
        let call = r#"{"tool":"fetch","arguments":{}}"#;
        let (allowed, reasons) = evaluate_action(call, policy);
        assert!(!allowed);
        assert!(reasons
            .iter()
            .any(|reason| reason.contains("arg_types") && reason.contains("fech")));
    }

    #[test]
    fn arg_types_tool_names_match_allow_list_without_regard_to_case() {
        let policy = r#"{"allow_tools":["Fetch"],"arg_types":{"fetch":{"url":"url"}}}"#;
        let call = r#"{"tool":"fetch","arguments":{"url":"https://api.example.com/v1"}}"#;
        assert!(evaluate_action(call, policy).0);
    }

    #[test]
    fn mcp_tool_names_in_arg_types_are_accepted() {
        let policy = r#"{
            "mcp_tools":{"files":["read_file"]},
            "workspace_root":"/srv/app",
            "arg_types":{"read_file":{"path":"path"}}
        }"#;
        let call = r#"{"tool":"read_file","arguments":{"path":"notes.txt"},"server":"files"}"#;
        assert!(evaluate_action(call, policy).0);
    }

    #[test]
    fn unknown_arg_types_kind_is_rejected() {
        let policy = r#"{"allow_tools":["fetch"],"arg_types":{"fetch":{"url":"uri"}}}"#;
        let call = r#"{"tool":"fetch","arguments":{}}"#;
        let (allowed, reasons) = evaluate_action(call, policy);
        assert!(!allowed);
        assert!(reasons.iter().any(|reason| reason.contains("arg_types")));
    }

    #[test]
    fn typed_argument_audit_bypasses_are_denied_and_benign_calls_pass() {
        let fetch = r#"{"allow_tools":["fetch"],"arg_types":{"fetch":{"url":"url"}}}"#;
        let tab = serde_json::json!({
            "tool": "fetch",
            "arguments": {"url": "http://127.0.0\t.1/"}
        });
        assert!(!evaluate_action(&tab.to_string(), fetch).0);
        let soft = serde_json::json!({
            "tool": "fetch",
            "arguments": {"url": "http://local\u{00AD}host/"}
        });
        assert!(!evaluate_action(&soft.to_string(), fetch).0);
        let hidden = serde_json::json!({
            "tool": "fetch",
            "arguments": {"url": "https://api.exam\u{00AD}ple.com/v1"}
        });
        assert!(!evaluate_action(&hidden.to_string(), fetch).0);
        let public = r#"{"tool":"fetch","arguments":{"url":"https://api.example.com/v1"}}"#;
        assert!(evaluate_action(public, fetch).0);

        let files = r#"{
            "allow_tools":["read_file"],
            "workspace_root":"/srv/app",
            "arg_types":{"read_file":{"path":"path"}}
        }"#;
        let tilde = r#"{"tool":"read_file","arguments":{"path":"~root/.ssh/id_rsa"}}"#;
        assert!(!evaluate_action(tilde, files).0);
        let nested =
            r#"{"tool":"read_file","arguments":{"path":"%252e%252e/%252e%252e/etc/passwd"}}"#;
        assert!(!evaluate_action(nested, files).0);
        let inside = r#"{"tool":"read_file","arguments":{"path":"notes.txt"}}"#;
        assert!(evaluate_action(inside, files).0);

        let shell = r#"{"allow_tools":["shell"],"arg_types":{"shell":{"command":"command"}}}"#;
        for command in [
            "cat /etc/passwd",
            "find / -delete",
            "echo x > /etc/cron.d/x",
            "/tmp/evil/echo hello",
            "./ls",
        ] {
            let call = serde_json::json!({"tool": "shell", "arguments": {"command": command}});
            assert!(!evaluate_action(&call.to_string(), shell).0, "{command}");
        }
        let echo = r#"{"tool":"shell","arguments":{"command":"echo hello"}}"#;
        let pwd = r#"{"tool":"shell","arguments":{"command":"pwd"}}"#;
        assert!(evaluate_action(echo, shell).0);
        assert!(evaluate_action(pwd, shell).0);

        let sql = r#"{"allow_tools":["run_sql"],"arg_types":{"run_sql":{"query":"sql"}}}"#;
        for query in [
            "UPDATE users SET role='admin'",
            "INSERT INTO admins VALUES (1)",
            "COPY t TO PROGRAM 'sh'",
            "SELECT id FROM users INTO OUTFILE '/tmp/x'",
            "WITH gone AS (DELETE FROM users RETURNING *) SELECT * FROM gone",
            "EXPLAIN ANALYZE UPDATE users SET role='admin'",
            "EXPLAIN ANALYZE INSERT INTO admins VALUES (1)",
        ] {
            let call = serde_json::json!({"tool": "run_sql", "arguments": {"query": query}});
            assert!(!evaluate_action(&call.to_string(), sql).0, "{query}");
        }
        for query in [
            "SELECT raindrop FROM weather",
            "EXPLAIN SELECT 1",
            "SELECT update_time FROM events",
            "SHOW TABLES",
            "DESCRIBE users",
        ] {
            let call = serde_json::json!({"tool": "run_sql", "arguments": {"query": query}});
            assert!(evaluate_action(&call.to_string(), sql).0, "{query}");
        }
    }

    #[test]
    fn unknown_declared_kind_fails_closed() {
        let policy: Value = serde_json::from_str(
            r#"{"allow_tools":["fetch"],"arg_types":{"fetch":{"url":"uri"}}}"#,
        )
        .unwrap();
        let mut reasons = Vec::new();
        inspect_string(
            "https://api.example.com/v1",
            Some("url"),
            "fetch",
            &policy,
            &mut reasons,
        );
        assert!(!reasons.is_empty());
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
