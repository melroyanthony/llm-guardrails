//! High-precision secret patterns. No extra crates.

use std::collections::HashMap;

use once_cell::sync::Lazy;
#[cfg(feature = "python")]
use pyo3::prelude::*;
use regex::Regex;

struct SecretPattern {
    label: &'static str,
    regex: Regex,
    /// When set, only this capture group is the secret. The assignment stays.
    value_group: Option<usize>,
    min_entropy: Option<f64>,
    /// Label-anchored values may be 40-character hex. Bare digests stay ignored.
    allow_digest: bool,
    /// Password-style values must not be short prose.
    reject_prose: bool,
}

static SECRET_PATTERNS: Lazy<Vec<SecretPattern>> = Lazy::new(|| {
    vec![
        pattern_ex(
            "PRIVATE_KEY",
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----",
            None,
            None,
            false,
            false,
        ),
        pattern("GOOGLE_KEY", r"\bAIza[0-9A-Za-z_-]{35}", None, None),
        pattern("GITLAB_TOKEN", r"\bglpat-[0-9A-Za-z_-]{20,}", None, None),
        pattern("HUGGINGFACE_TOKEN", r"\bhf_[A-Za-z0-9]{34,}\b", None, None),
        pattern("NPM_TOKEN", r"\bnpm_[A-Za-z0-9]{36}", None, None),
        pattern(
            "JWT",
            r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b",
            None,
            None,
        ),
        pattern("AWS_KEY", r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b", None, None),
        pattern(
            "GITHUB_TOKEN",
            r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36,}\b",
            None,
            None,
        ),
        pattern(
            "GITHUB_TOKEN",
            r"\bgithub_pat_[A-Za-z0-9_]{22,}\b",
            None,
            None,
        ),
        pattern(
            "ANTHROPIC_KEY",
            r"\bsk-ant-[A-Za-z0-9_-]{20,}\b",
            None,
            None,
        ),
        pattern(
            "OPENAI_KEY",
            r"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}\b",
            None,
            None,
        ),
        pattern("XAI_KEY", r"\bxai-[A-Za-z0-9]{20,}\b", None, None),
        pattern(
            "STRIPE_KEY",
            r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}\b",
            None,
            None,
        ),
        pattern(
            "SLACK_TOKEN",
            r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b",
            None,
            None,
        ),
        pattern(
            "BEARER",
            r"(?i)\b(?:authorization\s*:\s*)?bearer\s+([A-Za-z0-9_\-.=]{20,})",
            Some(1),
            Some(3.5),
        ),
        pattern(
            "SECRET",
            r#"(?i)\b(?:api[_-]?key|secret(?:_key)?|access[_-]?token)["']?\s*[:=]\s*["']?([A-Za-z0-9_\-+/=]{20,})"#,
            Some(1),
            Some(3.5),
        ),
        pattern_ex(
            "SECRET",
            r#"(?i)\b(?:password|passwd|pwd|secret)["']?\s*([:=])\s*(?:(["'])([^"']+)["']|([^\s"']+))"#,
            Some(1),
            None,
            false,
            true,
        ),
        pattern_ex(
            "AWS_SECRET",
            r#"(?i)\b(?:aws_secret_access_key|SecretAccessKey)["']?\s*[:=]\s*["']?([A-Za-z0-9/+=]{40})"#,
            Some(1),
            None,
            true,
            false,
        ),
        pattern(
            "AZURE_KEY",
            r"(?i)AccountKey=([A-Za-z0-9+/]{86}==)",
            Some(1),
            None,
        ),
    ]
});

fn pattern(
    label: &'static str,
    source: &str,
    value_group: Option<usize>,
    min_entropy: Option<f64>,
) -> SecretPattern {
    pattern_ex(label, source, value_group, min_entropy, false, false)
}

fn pattern_ex(
    label: &'static str,
    source: &str,
    value_group: Option<usize>,
    min_entropy: Option<f64>,
    allow_digest: bool,
    reject_prose: bool,
) -> SecretPattern {
    SecretPattern {
        label,
        regex: Regex::new(source).unwrap(),
        value_group,
        min_entropy,
        allow_digest,
        reject_prose,
    }
}

/// Return non-overlapping secret spans as byte offsets.
pub fn scan_secrets(text: &str) -> Vec<(usize, usize, &'static str, String)> {
    let mut spans: Vec<(usize, usize, &'static str, String)> = Vec::new();
    for pattern in SECRET_PATTERNS.iter() {
        for found in pattern.regex.captures_iter(text) {
            let value = if pattern.reject_prose {
                password_capture(text, &found)
            } else {
                match pattern.value_group {
                    Some(group) => found.get(group),
                    None => found.get(0),
                }
            };
            let Some(value) = value else {
                continue;
            };
            if !accepted(value.as_str(), pattern.min_entropy, pattern.allow_digest) {
                continue;
            }
            if alphabet_continues(text, value.end(), pattern.label) {
                continue;
            }
            if overlaps(value.start(), value.end(), &spans) {
                continue;
            }
            spans.push((
                value.start(),
                value.end(),
                pattern.label,
                value.as_str().to_string(),
            ));
        }
    }
    spans.sort_by_key(|span| span.0);
    spans
}

fn accepted(value: &str, min_entropy: Option<f64>, allow_digest: bool) -> bool {
    if looks_like_uuid(value) || (!allow_digest && looks_like_digest(value)) {
        return false;
    }
    match min_entropy {
        Some(minimum) => shannon_entropy(value) >= minimum,
        None => true,
    }
}

fn password_capture<'a>(text: &'a str, found: &regex::Captures<'a>) -> Option<regex::Match<'a>> {
    if let Some(quoted) = found.get(3) {
        return (!quoted.as_str().is_empty()).then_some(quoted);
    }
    let value = found.get(4)?;
    if value.as_str().is_empty() {
        return None;
    }
    let delimiter = found.get(1)?.as_str();
    if delimiter == ":" && prose_follows_on_line(text, value.end()) {
        return None;
    }
    Some(value)
}

/// An unquoted `:` value is prose only when a space or tab and more text
/// stay on the same line. A value that ends at `\n`, `\r`, EOF, or a `#`
/// comment is kept.
fn prose_follows_on_line(text: &str, end: usize) -> bool {
    let bytes = text.as_bytes();
    let Some(&next) = bytes.get(end) else {
        return false;
    };
    if next != b' ' && next != b'\t' {
        return false;
    }
    bytes[end + 1..]
        .iter()
        .copied()
        .find(|byte| *byte != b' ' && *byte != b'\t')
        .is_some_and(|byte| byte != b'\n' && byte != b'\r' && byte != b'#')
}

fn alphabet_continues(text: &str, end: usize, label: &str) -> bool {
    let Some(&next) = text.as_bytes().get(end) else {
        return false;
    };
    match label {
        "GOOGLE_KEY" | "GITLAB_TOKEN" => {
            next.is_ascii_alphanumeric() || next == b'_' || next == b'-'
        }
        "NPM_TOKEN" => next.is_ascii_alphanumeric(),
        "AWS_SECRET" => {
            next.is_ascii_alphanumeric() || next == b'/' || next == b'+' || next == b'='
        }
        _ => false,
    }
}

fn looks_like_uuid(value: &str) -> bool {
    let bytes = value.as_bytes();
    bytes.len() == 36
        && bytes[8] == b'-'
        && bytes[13] == b'-'
        && bytes[18] == b'-'
        && bytes[23] == b'-'
        && value.chars().all(|ch| ch.is_ascii_hexdigit() || ch == '-')
}

fn looks_like_digest(value: &str) -> bool {
    matches!(value.len(), 40 | 64) && value.chars().all(|ch| ch.is_ascii_hexdigit())
}

fn shannon_entropy(value: &str) -> f64 {
    if value.is_empty() {
        return 0.0;
    }
    let mut counts = [0usize; 256];
    for byte in value.bytes() {
        counts[byte as usize] += 1;
    }
    let length = value.len() as f64;
    counts
        .iter()
        .filter(|count| **count > 0)
        .map(|count| {
            let probability = *count as f64 / length;
            -probability * probability.log2()
        })
        .sum()
}

fn overlaps(start: usize, end: usize, spans: &[(usize, usize, &'static str, String)]) -> bool {
    spans
        .iter()
        .any(|(left, right, _, _)| start < *right && end > *left)
}

/// Replace each secret with ``<<LABEL_N>>`` and return the restore map.
pub fn redact_secrets(text: &str) -> (String, HashMap<String, String>) {
    let spans = scan_secrets(text);
    let mut mapping = HashMap::new();
    let mut counters: HashMap<&str, usize> = HashMap::new();
    let mut numbered = Vec::new();
    for (start, end, label, matched) in spans {
        let count = counters.entry(label).or_insert(0);
        *count += 1;
        let placeholder = format!("<<{label}_{count}>>");
        mapping.insert(placeholder.clone(), matched);
        numbered.push((start, end, placeholder));
    }
    let mut result = text.to_string();
    for (start, end, placeholder) in numbered.into_iter().rev() {
        result.replace_range(start..end, &placeholder);
    }
    (result, mapping)
}

#[cfg(feature = "python")]
#[pyfunction]
pub fn secrets_scan(py: Python<'_>, text: &str) -> Vec<(usize, usize, String, String)> {
    let text = text.to_owned();
    py.detach(move || crate::pii_redactor::spans_to_char_indices(&text, scan_secrets(&text)))
}

#[cfg(feature = "python")]
#[pyfunction]
pub fn secrets_redact(py: Python<'_>, text: &str) -> (String, HashMap<String, String>) {
    let text = text.to_owned();
    py.detach(move || redact_secrets(&text))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn labels(text: &str) -> Vec<&'static str> {
        scan_secrets(text)
            .into_iter()
            .map(|(_, _, label, _)| label)
            .collect()
    }

    #[test]
    fn structured_secrets_are_found() {
        let pem = format!(
            "-----BEGIN {}-----\nabc\n-----END {}-----",
            "PRIVATE KEY", "PRIVATE KEY"
        );
        assert_eq!(labels(&pem), vec!["PRIVATE_KEY"]);
        let jwt = [
            format!("{}{}", "eyJ", "hbGciOiJIUzI1NiJ9"),
            format!("{}{}", "eyJ", "zdWIiOiIxMjM0NTY3ODkwIn0"),
            "signature".to_string(),
        ]
        .join(".");
        assert_eq!(labels(&jwt), vec!["JWT"]);
        assert_eq!(
            labels(&format!("{}{}", "AKIA", "IOSFODNN7EXAMPLE")),
            vec!["AWS_KEY"]
        );
        assert_eq!(
            labels(&format!("{}{}", "ASIA", "IOSFODNN7EXAMPLE")),
            vec!["AWS_KEY"]
        );
        let github = format!("{}{}", "ghp_", "a".repeat(36));
        assert_eq!(labels(&github), vec!["GITHUB_TOKEN"]);
        assert_eq!(
            labels(&format!(
                "{}{}",
                "github_pat_", "11AAAAAA_abcdefghijklmnopqrstuv"
            )),
            vec!["GITHUB_TOKEN"]
        );
        assert_eq!(
            labels(&format!("{}{}", "sk-", "abcdefghijklmnopqrstuvwxyz")),
            vec!["OPENAI_KEY"]
        );
        assert_eq!(
            labels(&format!("{}{}", "sk-ant-", "abcdefghijklmnopqrstuvwxyz")),
            vec!["ANTHROPIC_KEY"]
        );
        assert_eq!(
            labels(&format!("{}{}", "xai-", "abcdefghijklmnopqrstuvwxyz")),
            vec!["XAI_KEY"]
        );
        assert_eq!(
            labels(&format!("{}{}", "sk_live_", "abcdefghijklmnopqrstuv")),
            vec!["STRIPE_KEY"]
        );
        assert_eq!(
            labels(&format!("{}{}", "xoxb-", "1234567890-abcdef")),
            vec!["SLACK_TOKEN"]
        );
        assert_eq!(
            labels(&format!("{}{}", "AIza", "A".repeat(35))),
            vec!["GOOGLE_KEY"]
        );
        assert_eq!(
            labels(&format!("{}{}", "glpat-", "b".repeat(20))),
            vec!["GITLAB_TOKEN"]
        );
        assert_eq!(
            labels(&format!("{}{}", "hf_", "c".repeat(34))),
            vec!["HUGGINGFACE_TOKEN"]
        );
        assert_eq!(
            labels(&format!("{}{}", "npm_", "d".repeat(36))),
            vec!["NPM_TOKEN"]
        );
        let pgp = format!(
            "-----BEGIN {}-----\nabc\n-----END {}-----",
            "PGP PRIVATE KEY BLOCK", "PGP PRIVATE KEY BLOCK"
        );
        assert_eq!(labels(&pgp), vec!["PRIVATE_KEY"]);
        let password = format!("{}{}", "password=", "hunter2!");
        assert_eq!(labels(&password), vec!["SECRET"]);
        assert_eq!(
            labels(&format!("{}{}", "password=", "abc123")),
            vec!["SECRET"]
        );
        assert_eq!(labels(&format!("{}{}", "pwd=", "hunter2")), vec!["SECRET"]);
        assert_eq!(
            labels(&format!("{}{}{}", "\"password\": \"", "x1", "\"")),
            vec!["SECRET"]
        );
        let line_password = "hunt".to_string() + "er2";
        assert_eq!(
            labels(&format!(
                "{}{}{}",
                "db:\n  password: ", line_password, "\n  user: app"
            )),
            vec!["SECRET"]
        );
        assert_eq!(
            labels(&format!("{}{}{}", "password: ", line_password, "\r\n")),
            vec!["SECRET"]
        );
        let comment_colon = format!("{}{}{}", "password: ", line_password, "  # prod");
        assert_eq!(labels(&comment_colon), vec!["SECRET"]);
        let (redacted_comment, _) = redact_secrets(&comment_colon);
        assert_eq!(redacted_comment, "password: <<SECRET_1>>  # prod");
        let comment_eq = format!("{}{}{}", "pwd=", line_password, " # x");
        assert_eq!(labels(&comment_eq), vec!["SECRET"]);
        let (redacted_eq, _) = redact_secrets(&comment_eq);
        assert_eq!(redacted_eq, "pwd=<<SECRET_1>> # x");
        let quoted_hash = "ab # cd";
        let quoted = format!("{}{}{}", "password: \"", quoted_hash, "\"");
        assert_eq!(labels(&quoted), vec!["SECRET"]);
        let (redacted_quoted, mapping) = redact_secrets(&quoted);
        assert_eq!(redacted_quoted, "password: \"<<SECRET_1>>\"");
        assert_eq!(
            mapping.get("<<SECRET_1>>").map(String::as_str),
            Some(quoted_hash)
        );
        let google_dash = format!("{}{}{}", "AIza", "A".repeat(34), "-");
        assert_eq!(labels(&format!("{google_dash} ")), vec!["GOOGLE_KEY"]);
        let gitlab_dash = format!("{}{}{}", "glpat-", "b".repeat(19), "-");
        assert_eq!(labels(&gitlab_dash), vec!["GITLAB_TOKEN"]);
        let aws_slash = format!("{}{}", "A".repeat(39), "/");
        assert_eq!(
            labels(&format!("{}{}", "aws_secret_access_key=", aws_slash)),
            vec!["AWS_SECRET"]
        );
        let aws_plus = format!("{}{}", "A".repeat(39), "+");
        assert_eq!(
            labels(&format!(
                "{}{}{}",
                "\"SecretAccessKey\": \"", aws_plus, "\""
            )),
            vec!["AWS_SECRET"]
        );
        assert_eq!(
            labels(&format!(
                "{}{}{}",
                "'aws_secret_access_key': '",
                "A".repeat(40),
                "'"
            )),
            vec!["AWS_SECRET"]
        );
        let aws_secret = format!("{}{}", "aws_secret_access_key=", "A".repeat(40));
        assert_eq!(labels(&aws_secret), vec!["AWS_SECRET"]);
        let azure = format!("{}{}{}", "AccountKey=", "A".repeat(86), "==");
        assert_eq!(labels(&azure), vec!["AZURE_KEY"]);
    }

    #[test]
    fn false_positive_traps_are_left_alone() {
        assert!(labels("550e8400-e29b-41d4-a716-446655440000").is_empty());
        assert!(labels("356a192b7913b04c54574d18c28d46e6395428ab").is_empty());
        assert!(labels("Please summarise the quarterly report.").is_empty());
        assert!(labels("aGVsbG8gd29ybGQhISEh").is_empty());
        assert!(labels("api_key = \"aaaaaaaaaaaaaaaaaaaa\"").is_empty());
        assert!(labels("token = \"short\"").is_empty());
        assert!(labels("reset your password").is_empty());
        assert!(labels("password: please choose one").is_empty());
        assert!(labels(&"A".repeat(40)).is_empty());
        assert!(labels(&format!("{}{}", "A".repeat(86), "==")).is_empty());
        assert!(labels(&format!("{}{}", "AIza", "A".repeat(34))).is_empty());
    }

    #[test]
    fn structured_assignment_needs_entropy() {
        let text = "api_key = \"k7Qm2pLx9vNw4sTb8cHd\"";
        assert_eq!(labels(text), vec!["SECRET"]);
        let (redacted, mapping) = redact_secrets(text);
        assert!(redacted.contains("<<SECRET_1>>"));
        assert_eq!(
            mapping.get("<<SECRET_1>>").map(String::as_str),
            Some("k7Qm2pLx9vNw4sTb8cHd")
        );
    }

    #[test]
    fn looks_like_uuid_requires_canonical_hex_groups() {
        assert!(looks_like_uuid("550e8400-e29b-41d4-a716-446655440000"));
        assert!(looks_like_uuid("550E8400-E29B-41D4-A716-446655440000"));
        assert!(!looks_like_uuid("550e8400-e29b-41d4-a716-44665544000"));
        assert!(!looks_like_uuid("550e8400e29b41d4a716446655440000"));
        assert!(!looks_like_uuid("550e8400-e29b-41d4-a716-44665544000g"));
        assert!(!looks_like_uuid("550e8400+e29b-41d4-a716-446655440000"));
        assert!(!looks_like_uuid("k7Qm2pLx9vNw4sTb8cHdXXXXYYYYZZZZ1234"));
        let uuid = "550e8400-e29b-41d4-a716-446655440000";
        assert!(labels(uuid).is_empty());
        assert!(labels(&format!("api_key = \"{uuid}\"")).is_empty());
        let lookalike = "k7Qm2pLx9vNw4sTb8cHdXXXXYYYYZZZZ1234";
        assert_eq!(lookalike.len(), 36);
        assert_eq!(
            labels(&format!("api_key = \"{lookalike}\"")),
            vec!["SECRET"]
        );
    }

    #[test]
    fn looks_like_digest_matches_sha1_and_sha256_hex_only() {
        let sha1 = "356a192b7913b04c54574d18c28d46e6395428ab";
        let sha256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855";
        assert_eq!(sha1.len(), 40);
        assert_eq!(sha256.len(), 64);
        assert!(looks_like_digest(sha1));
        assert!(looks_like_digest(sha256));
        assert!(!looks_like_digest(&sha1[..39]));
        assert!(!looks_like_digest(&format!("{sha1}a")));
        assert!(!looks_like_digest(
            "g56a192b7913b04c54574d18c28d46e6395428ab"
        ));
        assert!(!looks_like_digest(
            "k7Qm2pLx9vNw4sTb8cHdXXXXYYYYZZZZ12345678"
        ));
        assert!(labels(sha1).is_empty());
        assert!(labels(&format!("api_key = \"{sha1}\"")).is_empty());
        assert!(labels(&format!("api_key = \"{sha256}\"")).is_empty());
        let forty = "k7Qm2pLx9vNw4sTb8cHdXXXXYYYYZZZZ12345678";
        assert_eq!(forty.len(), 40);
        assert_eq!(labels(&format!("api_key = \"{forty}\"")), vec!["SECRET"]);
        let aws = format!("{}{}", "aws_secret_access_key=", sha1);
        assert_eq!(labels(&aws), vec!["AWS_SECRET"]);
    }

    #[test]
    fn alphabet_continues_covers_google_gitlab_npm_and_aws_arms() {
        assert!(alphabet_continues("AIzax-", 5, "GOOGLE_KEY"));
        assert!(alphabet_continues("AIzax_", 5, "GOOGLE_KEY"));
        assert!(alphabet_continues("AIzaxZ", 5, "GOOGLE_KEY"));
        assert!(!alphabet_continues("AIzax ", 5, "GOOGLE_KEY"));
        assert!(!alphabet_continues("AIzax", 5, "GOOGLE_KEY"));
        assert!(alphabet_continues("glpat-x-", 7, "GITLAB_TOKEN"));
        assert!(alphabet_continues("npm_xZ", 5, "NPM_TOKEN"));
        assert!(!alphabet_continues("npm_x-", 5, "NPM_TOKEN"));
        assert!(!alphabet_continues("npm_x_", 5, "NPM_TOKEN"));
        assert!(alphabet_continues("secret/", 6, "AWS_SECRET"));
        assert!(alphabet_continues("secret+", 6, "AWS_SECRET"));
        assert!(alphabet_continues("secret=", 6, "AWS_SECRET"));
        assert!(alphabet_continues("secretZ", 6, "AWS_SECRET"));
        assert!(!alphabet_continues("secret-", 6, "AWS_SECRET"));
        assert!(!alphabet_continues("secret/", 6, "OPENAI_KEY"));
        let google = format!("{}{}{}", "AIza", "A".repeat(35), "-tail");
        assert!(labels(&google).is_empty());
        let google_ok = format!("{}{}", "AIza", "A".repeat(35));
        assert_eq!(labels(&google_ok), vec!["GOOGLE_KEY"]);
        let npm = format!("{}{}{}", "npm_", "d".repeat(36), "e");
        assert!(labels(&npm).is_empty());
        let aws = format!("{}{}{}", "aws_secret_access_key=", "A".repeat(40), "/");
        assert!(labels(&aws).is_empty());
    }

    #[test]
    fn overlaps_detects_shared_spans_and_allows_adjacent_spans() {
        let spans = [(0, 5, "SECRET", "aaaaa".to_string())];
        assert!(overlaps(0, 5, &spans));
        assert!(overlaps(4, 8, &spans));
        assert!(overlaps(2, 4, &spans));
        assert!(!overlaps(5, 10, &spans));
        assert!(!overlaps(6, 10, &spans));
        assert!(!overlaps(0, 5, &[]));
        let later = [(10, 15, "SECRET", "bbbbb".to_string())];
        assert!(!overlaps(0, 5, &later));
        assert!(!overlaps(5, 10, &later));
        let google = format!("{}{}", "AIza", "A".repeat(35));
        let aws = format!("{}{}", "AKIA", "IOSFODNN7EXAMPLE");
        let text = format!("{google} {aws}");
        let found = scan_secrets(&text);
        assert_eq!(found.len(), 2);
        assert_eq!(found[0].2, "GOOGLE_KEY");
        assert_eq!(found[1].2, "AWS_KEY");
        assert!(found[0].1 <= found[1].0);
    }
}
