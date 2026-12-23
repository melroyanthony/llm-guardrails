use std::collections::{HashMap, HashSet};

use once_cell::sync::Lazy;
#[cfg(feature = "python")]
use pyo3::prelude::*;
use regex::Regex;

struct PiiPattern {
    label: &'static str,
    regex: Regex,
}

static PII_PATTERNS: Lazy<Vec<PiiPattern>> = Lazy::new(|| {
    vec![
        PiiPattern {
            label: "SSN",
            regex: Regex::new(r"\b\d{3}-\d{2}-\d{4}\b").unwrap(),
        },
        PiiPattern {
            label: "CREDIT_CARD",
            regex: Regex::new(r"\b(?:\d[ -]*?){13,19}\b").unwrap(),
        },
        PiiPattern {
            label: "EMAIL",
            regex: Regex::new(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b").unwrap(),
        },
        PiiPattern {
            label: "PHONE",
            regex: Regex::new(r"(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}\b").unwrap(),
        },
        PiiPattern {
            label: "IP_ADDRESS",
            regex: Regex::new(
                r"\b(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\b",
            )
            .unwrap(),
        },
        PiiPattern {
            label: "DATE_OF_BIRTH",
            regex: Regex::new(r"\b\d{1,2}[/\-]\d{1,2}[/\-]\d{2,4}\b").unwrap(),
        },
        PiiPattern {
            label: "NAME",
            // Conservative heuristic: two+ capitalised words (min 2 chars each).
            // The Python version uses lookbehind which the Rust regex crate does not support.
            regex: Regex::new(r"\b[A-Z][a-z]{1,}\s[A-Z][a-z]{1,}\b").unwrap(),
        },
    ]
});

static NAME_CONTEXT: Lazy<Regex> = Lazy::new(|| {
    // `ms` and `dr` are units as well as honorifics. They count only as
    // `Ms.`/`Dr.` or when the next word is capitalised (`Dr Smith`).
    Regex::new(
        r"(?i:\b(?:name|named|patient|mr|mrs|miss)\b)|(?i:\b(?:ms|dr))\.(?:\s|$)|(?i:\b(?:ms|dr))\s+[A-Z]",
    )
    .unwrap()
});

static DOB_CONTEXT: Lazy<Regex> =
    Lazy::new(|| Regex::new(r"(?i)\b(?:born|birth|dob|d\.o\.b)\b").unwrap());

fn normalised_labels(labels: Option<&[String]>) -> Option<HashSet<String>> {
    labels.map(|items| {
        items
            .iter()
            .map(|label| label.trim().to_ascii_uppercase())
            .filter(|label| !label.is_empty())
            .collect()
    })
}

fn entity_enabled(
    label: &str,
    allow: &Option<HashSet<String>>,
    deny: &Option<HashSet<String>>,
) -> bool {
    if deny.as_ref().is_some_and(|set| set.contains(label)) {
        return false;
    }
    match allow {
        Some(set) => set.contains(label),
        None => true,
    }
}

fn digits_of(value: &str) -> Vec<u8> {
    value
        .chars()
        .filter(|ch| ch.is_ascii_digit())
        .map(|ch| ch as u8 - b'0')
        .collect()
}

fn luhn_valid(value: &str) -> bool {
    let digits = digits_of(value);
    if !(13..=19).contains(&digits.len()) {
        return false;
    }
    let mut sum = 0;
    for (index, digit) in digits.iter().rev().enumerate() {
        let mut value = *digit;
        if index % 2 == 1 {
            value *= 2;
            if value > 9 {
                value -= 9;
            }
        }
        sum += value;
    }
    sum % 10 == 0
}

fn ssn_valid(value: &str) -> bool {
    let mut parts = value.split('-');
    let Some(area) = parts.next() else {
        return false;
    };
    let Some(group) = parts.next() else {
        return false;
    };
    let Some(serial) = parts.next() else {
        return false;
    };
    if parts.next().is_some() {
        return false;
    }
    if area == "000" || area == "666" || area.starts_with('9') || group == "00" || serial == "0000"
    {
        return false;
    }
    true
}

fn slice_window(text: &str, start: usize, end: usize) -> &str {
    let mut from = start;
    while from < end && !text.is_char_boundary(from) {
        from += 1;
    }
    let mut to = end.min(text.len());
    while to > from && !text.is_char_boundary(to) {
        to -= 1;
    }
    &text[from..to]
}

fn has_context(text: &str, start: usize, end: usize, pattern: &Regex) -> bool {
    let before = slice_window(text, start.saturating_sub(80), start);
    let after = slice_window(text, end, end.saturating_add(24));
    pattern.is_match(before) || pattern.is_match(after)
}

fn touches_ascii_digit(text: &str, start: usize, end: usize) -> bool {
    let bytes = text.as_bytes();
    let before = start > 0 && bytes[start - 1].is_ascii_digit();
    let after = end < bytes.len() && bytes[end].is_ascii_digit();
    before || after
}

fn match_accepted(label: &str, matched: &str, text: &str, start: usize, end: usize) -> bool {
    match label {
        "CREDIT_CARD" => luhn_valid(matched),
        "SSN" => ssn_valid(matched),
        "PHONE" => !touches_ascii_digit(text, start, end),
        "NAME" => has_context(text, start, end, &NAME_CONTEXT),
        "DATE_OF_BIRTH" => has_context(text, start, end, &DOB_CONTEXT),
        _ => true,
    }
}

#[cfg(any(test, feature = "python"))]
fn spans_overlap(start: usize, end: usize, spans: &[(usize, usize, &'static str, String)]) -> bool {
    spans
        .iter()
        .any(|(left, right, _, _)| !(end <= *left || start >= *right))
}

/// Accepted regex spans on the original text, as UTF-8 byte offsets.
///
/// A later label does not take a span that overlaps an earlier accepted one.
/// That matches `redact_text`, which replaces each label before the next
/// pattern runs.
#[cfg(any(test, feature = "python"))]
pub fn regex_spans(
    text: &str,
    allow_entities: Option<&[String]>,
    deny_entities: Option<&[String]>,
) -> Vec<(usize, usize, &'static str, String)> {
    let allow = normalised_labels(allow_entities);
    let deny = normalised_labels(deny_entities);
    let mut spans = Vec::new();
    for pattern in PII_PATTERNS.iter() {
        if !entity_enabled(pattern.label, &allow, &deny) {
            continue;
        }
        for found in pattern.regex.find_iter(text) {
            let matched = found.as_str();
            if matched.starts_with("<<") && matched.ends_with(">>") {
                continue;
            }
            if spans_overlap(found.start(), found.end(), &spans) {
                continue;
            }
            if !match_accepted(pattern.label, matched, text, found.start(), found.end()) {
                continue;
            }
            spans.push((
                found.start(),
                found.end(),
                pattern.label,
                matched.to_string(),
            ));
        }
    }
    spans
}

/// Convert UTF-8 byte offsets to character indices in one forward scan.
///
/// Offsets are sorted, then ``text.char_indices()`` advances once. Each
/// offset must be a char boundary. Cost is O(N + K log K) for N bytes and
/// K offsets, not O(K·N).
#[cfg(any(test, feature = "python"))]
fn char_indices_for_byte_offsets(text: &str, byte_offsets: &[usize]) -> Vec<usize> {
    let mut order: Vec<usize> = (0..byte_offsets.len()).collect();
    order.sort_by_key(|&index| byte_offsets[index]);
    let mut converted = vec![0usize; byte_offsets.len()];
    let mut chars = text.char_indices();
    let mut next = chars.next();
    let mut char_index = 0usize;
    for index in order {
        let target = byte_offsets[index];
        assert!(
            target <= text.len() && text.is_char_boundary(target),
            "byte offset {target} is not a char boundary"
        );
        while let Some((byte, ch)) = next {
            if byte >= target {
                break;
            }
            let end = byte + ch.len_utf8();
            assert!(end <= target, "byte offset {target} is not a char boundary");
            char_index += 1;
            next = chars.next();
        }
        converted[index] = char_index;
    }
    converted
}

#[cfg(feature = "python")]
pub(crate) fn spans_to_char_indices(
    text: &str,
    spans: Vec<(usize, usize, &'static str, String)>,
) -> Vec<(usize, usize, String, String)> {
    let mut offsets = Vec::with_capacity(spans.len() * 2);
    for (start, end, _, _) in &spans {
        offsets.push(*start);
        offsets.push(*end);
    }
    let chars = char_indices_for_byte_offsets(text, &offsets);
    spans
        .into_iter()
        .enumerate()
        .map(|(index, (_, _, label, matched))| {
            (
                chars[index * 2],
                chars[index * 2 + 1],
                label.to_string(),
                matched,
            )
        })
        .collect()
}

fn unknown_labels(labels: &[String]) -> Vec<String> {
    labels
        .iter()
        .filter(|label| {
            let normalised = label.trim().to_ascii_uppercase();
            normalised.is_empty()
                || !PII_PATTERNS
                    .iter()
                    .any(|pattern| pattern.label == normalised)
        })
        .map(|label| label.trim().to_string())
        .collect()
}

fn allow_list_error(allow: Option<&[String]>) -> Option<String> {
    match allow {
        Some([]) => {
            Some("allow_entities must not be empty; an empty list would redact nothing".to_string())
        }
        _ => None,
    }
}

#[cfg_attr(not(feature = "python"), allow(dead_code))]
fn validate_entity_lists(allow: Option<&[String]>, deny: Option<&[String]>) -> Result<(), String> {
    if let Some(message) = allow_list_error(allow) {
        return Err(message);
    }
    let mut unknown = Vec::new();
    if let Some(labels) = allow {
        unknown.extend(unknown_labels(labels));
    }
    if let Some(labels) = deny {
        unknown.extend(unknown_labels(labels));
    }
    if !unknown.is_empty() {
        return Err(format!("unknown PII label(s): {}", unknown.join(", ")));
    }
    Ok(())
}

pub fn redact_text(
    text: &str,
    allow_entities: Option<&[String]>,
    deny_entities: Option<&[String]>,
) -> (String, HashMap<String, String>) {
    let allow = normalised_labels(allow_entities);
    let deny = normalised_labels(deny_entities);
    let mut result = text.to_string();
    let mut mapping = HashMap::new();
    let mut counters: HashMap<&str, usize> = HashMap::new();

    for pattern in PII_PATTERNS.iter() {
        if !entity_enabled(pattern.label, &allow, &deny) {
            continue;
        }
        // Collect all matches in the current (already-modified) text.
        let current = result.clone();
        let matches: Vec<_> = pattern
            .regex
            .find_iter(&current)
            .filter(|found| {
                let matched = found.as_str();
                if matched.starts_with("<<") && matched.ends_with(">>") {
                    return false;
                }
                match_accepted(pattern.label, matched, &current, found.start(), found.end())
            })
            .map(|found| (found.start(), found.end(), found.as_str().to_string()))
            .collect();

        // Assign counter values in forward (left-to-right) order.
        let mut replacements: Vec<(usize, usize, String, String)> = Vec::new();
        for (start, end, original) in &matches {
            let count = counters.entry(pattern.label).or_insert(0);
            *count += 1;
            let placeholder = format!("<<{}_{}>>", pattern.label, count);
            replacements.push((*start, *end, placeholder, original.clone()));
        }

        // Apply replacements in reverse order so that earlier offsets stay valid.
        for (start, end, placeholder, original) in replacements.into_iter().rev() {
            mapping.insert(placeholder.clone(), original);
            result = format!("{}{}{}", &result[..start], placeholder, &result[end..]);
        }
    }

    (result, mapping)
}

/// Redact PII from text, returning (redacted_text, {placeholder: original}).
///
/// `allow_entities`, when set, limits detection to those labels. An empty list
/// is rejected: it would redact nothing. `deny_entities` skips those labels.
/// A label that is not one of the built-in PII labels is rejected. Names and
/// dates of birth also need a nearby context word, and card numbers must pass
/// the Luhn check.
#[cfg(feature = "python")]
#[pyfunction]
#[pyo3(signature = (text, allow_entities=None, deny_entities=None))]
pub fn pii_redact(
    py: Python<'_>,
    text: &str,
    allow_entities: Option<Vec<String>>,
    deny_entities: Option<Vec<String>>,
) -> PyResult<(String, HashMap<String, String>)> {
    validate_entity_lists(allow_entities.as_deref(), deny_entities.as_deref())
        .map_err(pyo3::exceptions::PyValueError::new_err)?;
    let text = text.to_owned();
    Ok(py.detach(move || redact_text(&text, allow_entities.as_deref(), deny_entities.as_deref())))
}

/// Regex spans as Python ``str`` character indices.
///
/// The regex crate reports UTF-8 byte offsets. The ONNX name stage reports
/// character indices, so this converts before the two lists are merged.
#[cfg(feature = "python")]
#[pyfunction]
#[pyo3(signature = (text, allow_entities=None, deny_entities=None))]
pub fn pii_regex_spans(
    py: Python<'_>,
    text: &str,
    allow_entities: Option<Vec<String>>,
    deny_entities: Option<Vec<String>>,
) -> PyResult<Vec<(usize, usize, String, String)>> {
    validate_entity_lists(allow_entities.as_deref(), deny_entities.as_deref())
        .map_err(pyo3::exceptions::PyValueError::new_err)?;
    let text = text.to_owned();
    Ok(py.detach(move || {
        let spans = regex_spans(&text, allow_entities.as_deref(), deny_entities.as_deref());
        spans_to_char_indices(&text, spans)
    }))
}

#[cfg(feature = "python")]
#[pyfunction]
#[pyo3(signature = (texts, allow_entities=None, deny_entities=None))]
pub fn pii_redact_batch(
    py: Python<'_>,
    texts: &Bound<'_, PyAny>,
    allow_entities: Option<Vec<String>>,
    deny_entities: Option<Vec<String>>,
) -> PyResult<Vec<(String, HashMap<String, String>)>> {
    validate_entity_lists(allow_entities.as_deref(), deny_entities.as_deref())
        .map_err(pyo3::exceptions::PyValueError::new_err)?;
    let texts = crate::pybatch::extract_text_batch(texts)?;
    Ok(py.detach(move || {
        redact_text_batch(&texts, allow_entities.as_deref(), deny_entities.as_deref())
    }))
}

/// Restore original PII values from a mapping produced by `pii_redact`.
///
/// The scan is single-pass: a restored value is not scanned again, so a
/// value that contains another placeholder token is left as written.
/// Placeholders inside URLs, scheme-less links, Markdown links or images,
/// and HTML attributes stay unrestored.
pub fn pii_restore(text: &str, mapping: &HashMap<String, String>) -> String {
    let mut result = String::with_capacity(text.len());
    let mut cursor = 0;
    while let Some(relative) = text[cursor..].find("<<") {
        let start = cursor + relative;
        result.push_str(&text[cursor..start]);
        let Some(close) = text[start + 2..].find(">>") else {
            result.push_str(&text[start..]);
            return result;
        };
        let end = start + 2 + close + 2;
        let placeholder = &text[start..end];
        match mapping.get(placeholder) {
            Some(original) if !restore_blocked(text, start) => result.push_str(original),
            _ => result.push_str(placeholder),
        }
        cursor = end;
    }
    result.push_str(&text[cursor..]);
    result
}

fn restore_blocked(text: &str, start: usize) -> bool {
    html_attribute_context(text, start)
        || markdown_destination_context(text, start)
        || url_context(text, start)
}

fn token_bounds(text: &str, start: usize) -> (usize, usize) {
    let bytes = text.as_bytes();
    let mut left = start;
    while left > 0 && !is_token_break(bytes[left - 1]) {
        left -= 1;
    }
    let mut right = start;
    while right < bytes.len() && !is_token_break(bytes[right]) {
        right += 1;
    }
    (left, right)
}

fn is_token_break(byte: u8) -> bool {
    byte.is_ascii_whitespace() || matches!(byte, b'<' | b'>' | b'"' | b'\'' | b')' | b']')
}

fn url_context(text: &str, start: usize) -> bool {
    let (left, right) = token_bounds(text, start);
    let token = &text[left..right];
    let lower = token.to_ascii_lowercase();
    if lower.contains("://") || lower.contains("%3a%2f%2f") {
        return true;
    }
    if lower.starts_with("mailto:")
        || lower.starts_with("data:")
        || lower.starts_with("ftp:")
        || lower.contains("mailto:")
    {
        return true;
    }
    scheme_less_link(&lower)
}

fn scheme_less_link(token: &str) -> bool {
    let host = token.split(['/', '?', '#']).next().unwrap_or(token);
    let has_separator = token.contains('/') || token.contains('?') || token.contains('#');
    if !has_separator {
        return false;
    }
    let host = host.strip_prefix("www.").unwrap_or(host);
    host.contains('.')
        && host
            .chars()
            .all(|ch| ch.is_ascii_alphanumeric() || ch == '.' || ch == '-')
}

fn markdown_destination_context(text: &str, start: usize) -> bool {
    let before = &text[..start];
    if let Some(open) = before.rfind("](") {
        let between = &before[open + 2..];
        if !between.contains(')') {
            return true;
        }
    }
    let line_start = before.rfind('\n').map(|index| index + 1).unwrap_or(0);
    let line = text[line_start..].split('\n').next().unwrap_or("");
    let trimmed = line.trim_start();
    if let Some(rest) = trimmed.strip_prefix('[') {
        if let Some(close) = rest.find("]:") {
            let dest = rest[close + 2..].trim_start();
            let dest_at = line.len() - dest.len();
            if start >= line_start + dest_at {
                return true;
            }
        }
    }
    false
}

fn html_attribute_context(text: &str, start: usize) -> bool {
    let before = &text[..start];
    let bytes = before.as_bytes();
    let mut index = bytes.len();
    while index > 0 && bytes[index - 1].is_ascii_whitespace() {
        index -= 1;
    }
    if index == 0 {
        return false;
    }
    let quote = bytes[index - 1];
    if quote == b'"' || quote == b'\'' {
        return attribute_assignment(&before[..index - 1]);
    }
    attribute_assignment(before)
}

fn attribute_assignment(before: &str) -> bool {
    let trimmed = before.trim_end();
    let Some(eq) = trimmed.rfind('=') else {
        return false;
    };
    if eq + 1 != trimmed.len() {
        return false;
    }
    let name = trimmed[..eq].trim_end();
    let name = name
        .rsplit(|ch: char| ch.is_ascii_whitespace() || matches!(ch, '<' | '"' | '\''))
        .next()
        .unwrap_or("");
    !name.is_empty()
        && name
            .chars()
            .all(|ch| ch.is_ascii_alphanumeric() || matches!(ch, '-' | '_' | ':'))
}

pub fn redact_text_batch(
    texts: &[String],
    allow_entities: Option<&[String]>,
    deny_entities: Option<&[String]>,
) -> Vec<(String, HashMap<String, String>)> {
    texts
        .iter()
        .map(|text| redact_text(text, allow_entities, deny_entities))
        .collect()
}

pub fn pii_restore_batch(texts: &[String], mappings: &[HashMap<String, String>]) -> Vec<String> {
    texts
        .iter()
        .zip(mappings.iter())
        .map(|(text, mapping)| pii_restore(text, mapping))
        .collect()
}

#[cfg(feature = "python")]
#[pyfunction]
#[pyo3(name = "pii_restore")]
pub fn pii_restore_py(py: Python<'_>, text: &str, mapping: HashMap<String, String>) -> String {
    let text = text.to_owned();
    py.detach(move || pii_restore(&text, &mapping))
}

#[cfg(feature = "python")]
#[pyfunction]
#[pyo3(name = "pii_restore_batch")]
pub fn pii_restore_batch_py(
    py: Python<'_>,
    texts: &Bound<'_, PyAny>,
    mappings: &Bound<'_, PyAny>,
) -> PyResult<Vec<String>> {
    let texts = crate::pybatch::extract_text_batch(texts)?;
    let mappings = crate::pybatch::extract_mapping_batch(mappings)?;
    if texts.len() != mappings.len() {
        return Err(pyo3::exceptions::PyValueError::new_err(
            "texts and mappings must have the same length",
        ));
    }
    Ok(py.detach(move || pii_restore_batch(&texts, &mappings)))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn redact(text: &str) -> (String, HashMap<String, String>) {
        redact_text(text, None, None)
    }

    #[test]
    fn test_email_redaction() {
        let (redacted, mapping) = redact("Contact alice@example.com for info.");
        assert!(!redacted.contains("alice@example.com"));
        assert!(redacted.contains("<<EMAIL_1>>"));
        assert_eq!(mapping["<<EMAIL_1>>"], "alice@example.com");
    }

    #[test]
    fn test_ssn_redaction() {
        let (redacted, mapping) = redact("SSN: 123-45-6789.");
        assert!(!redacted.contains("123-45-6789"));
        assert!(mapping.values().any(|v| v == "123-45-6789"));
    }

    fn sample_map() -> HashMap<String, String> {
        HashMap::from([
            ("<<EMAIL_1>>".to_string(), "alice@example.com".to_string()),
            (
                "<<EMAIL_2>>".to_string(),
                "see <<EMAIL_1>> later".to_string(),
            ),
        ])
    }

    #[test]
    fn restore_does_not_chain_a_placeholder_inside_a_value() {
        let mapping = sample_map();
        assert_eq!(
            pii_restore("note <<EMAIL_2>>", &mapping),
            "note see <<EMAIL_1>> later"
        );
    }

    #[test]
    fn restore_leaves_placeholders_in_urls_and_markup() {
        let mapping = sample_map();
        let blocked = [
            "https://example.com/u/<<EMAIL_1>>",
            "mailto:<<EMAIL_1>>",
            "https%3A%2F%2Fexample.com%2F<<EMAIL_1>>",
            "example.com/path?x=<<EMAIL_1>>",
            "www.example.com/<<EMAIL_1>>",
            "[mail](<<EMAIL_1>>)",
            "![alt](https://cdn.example/<<EMAIL_1>>)",
            "[ref]: https://example.com/<<EMAIL_1>>",
            "<a href=\"<<EMAIL_1>>\">",
            "<img src='<<EMAIL_1>>'>",
            "<a href=<<EMAIL_1>>>",
            "<img onerror=<<EMAIL_1>>>",
        ];
        for text in blocked {
            assert_eq!(pii_restore(text, &mapping), text, "{text}");
        }
    }

    #[test]
    fn restore_still_fills_plain_prose_placeholders() {
        let mapping = sample_map();
        assert_eq!(
            pii_restore("Mail <<EMAIL_1>>, please (<<EMAIL_1>>).", &mapping),
            "Mail alice@example.com, please (alice@example.com)."
        );
        assert_eq!(
            pii_restore("She said \"<<EMAIL_1>>\".", &mapping),
            "She said \"alice@example.com\"."
        );
    }

    #[test]
    fn restore_many_placeholders_in_one_pass() {
        let mut mapping = HashMap::new();
        let mut text = String::new();
        for index in 1..=200 {
            let placeholder = format!("<<EMAIL_{index}>>");
            mapping.insert(placeholder.clone(), format!("user{index}@example.com"));
            text.push_str(&placeholder);
            text.push(' ');
        }
        let restored = pii_restore(&text, &mapping);
        assert!(restored.contains("user1@example.com"));
        assert!(restored.contains("user200@example.com"));
        assert!(!restored.contains("<<EMAIL_"));
    }

    #[test]
    fn test_round_trip() {
        let original = "Email alice@example.com, call 555-123-4567, SSN 123-45-6789.";
        let (redacted, mapping) = redact(original);
        let restored = pii_restore(&redacted, &mapping);
        assert_eq!(restored, original);
    }

    #[test]
    fn test_no_pii() {
        let (redacted, mapping) = redact("Hello, world!");
        assert_eq!(redacted, "Hello, world!");
        assert!(mapping.is_empty());
    }

    #[test]
    fn test_credit_card_rejects_failed_luhn() {
        let text = "Order 1234-5678-9012-3456 is ready.";
        let (redacted, mapping) = redact(text);
        assert_eq!(redacted, text);
        assert!(!mapping.keys().any(|key| key.contains("CREDIT_CARD")));

        let plain = "Ref 1234567890123456.";
        let (redacted, mapping) = redact(plain);
        assert_eq!(redacted, plain);
        assert!(!mapping.keys().any(|key| key.contains("CREDIT_CARD")));
        assert!(!redacted.contains("<<PHONE_"));
    }

    #[test]
    fn test_phone_rejects_digit_run_on_the_right() {
        let text = "Call 55512345671234.";
        let (redacted, mapping) = redact(text);
        assert_eq!(redacted, text);
        assert!(mapping.is_empty());
        let embedded = "55512345671234";
        assert!(!match_accepted("PHONE", "5551234567", embedded, 0, 10));
    }

    #[test]
    fn test_ssn_rejects_invalid_ranges() {
        for text in [
            "SSN 000-12-3456",
            "SSN 666-12-3456",
            "SSN 900-12-3456",
            "SSN 123-00-6789",
            "SSN 123-45-0000",
        ] {
            let (redacted, mapping) = redact(text);
            assert_eq!(redacted, text, "{text}");
            assert!(!mapping.keys().any(|key| key.contains("SSN")), "{text}");
        }
    }

    #[test]
    fn test_name_ignores_place_and_greeting() {
        for text in ["I live in New York.", "Hello World is a sample."] {
            let (redacted, mapping) = redact(text);
            assert_eq!(redacted, text, "{text}");
            assert!(!mapping.keys().any(|key| key.contains("NAME")), "{text}");
        }
    }

    #[test]
    fn test_honorific_with_period_is_name_context() {
        let (redacted, mapping) = redact("Signed by Dr. Jane Doe.");
        assert!(!redacted.contains("Jane Doe"));
        assert_eq!(mapping["<<NAME_1>>"], "Jane Doe");
    }

    #[test]
    fn test_milliseconds_are_not_name_context() {
        let text = "The benchmark took 40 ms in New York.";
        let (redacted, mapping) = redact(text);
        assert_eq!(redacted, text);
        assert!(!mapping.keys().any(|key| key.contains("NAME")));
    }

    #[test]
    fn test_jane_doe_called_is_not_redacted() {
        let text = "Jane Doe called.";
        let (redacted, _) = redact(text);
        assert_eq!(redacted, text);
    }

    #[test]
    fn test_name_with_context_is_redacted() {
        let (redacted, mapping) = redact("My name is Jane Doe.");
        assert!(!redacted.contains("Jane Doe"));
        assert_eq!(mapping["<<NAME_1>>"], "Jane Doe");
    }

    #[test]
    fn test_dob_without_context_is_kept() {
        let text = "The meeting is on 04/15/1990.";
        let (redacted, mapping) = redact(text);
        assert_eq!(redacted, text);
        assert!(!mapping.keys().any(|key| key.contains("DATE_OF_BIRTH")));
    }

    #[test]
    fn test_dob_with_context_is_redacted() {
        let (redacted, mapping) = redact("DOB: 04/15/1990.");
        assert!(!redacted.contains("04/15/1990"));
        assert_eq!(mapping["<<DATE_OF_BIRTH_1>>"], "04/15/1990");
    }

    #[test]
    fn test_allow_entities_limits_detection() {
        let allow = vec!["EMAIL".to_string()];
        let (redacted, mapping) = redact_text(
            "Email alice@example.com, SSN 123-45-6789.",
            Some(&allow),
            None,
        );
        assert!(!redacted.contains("alice@example.com"));
        assert!(redacted.contains("123-45-6789"));
        assert_eq!(mapping["<<EMAIL_1>>"], "alice@example.com");
        assert!(!mapping.keys().any(|key| key.contains("SSN")));
    }

    #[test]
    fn test_deny_entities_skips_a_label() {
        let deny = vec!["email".to_string()];
        let text = "Email alice@example.com today.";
        let (redacted, mapping) = redact_text(text, None, Some(&deny));
        assert_eq!(redacted, text);
        assert!(mapping.is_empty());
    }

    #[test]
    fn test_unknown_labels_are_named() {
        let labels = vec![
            "EMAIL".to_string(),
            "NOPE".to_string(),
            "ALSO_BAD".to_string(),
        ];
        let unknown = unknown_labels(&labels);
        assert_eq!(unknown, vec!["NOPE".to_string(), "ALSO_BAD".to_string()]);
    }

    #[test]
    fn test_empty_allow_entities_is_rejected() {
        let error = allow_list_error(Some(&[])).expect("empty allow list");
        assert!(error.contains("allow_entities"));
    }

    #[test]
    fn test_regex_spans_convert_multibyte_offsets_to_char_indices() {
        let text = "🙂 café 患者 alice@example.com ΟΚ";
        let spans = regex_spans(text, None, None);
        assert_eq!(spans.len(), 1);
        let (start, end, label, matched) = &spans[0];
        assert_eq!(*label, "EMAIL");
        assert_eq!(matched, "alice@example.com");
        assert_eq!(&text[*start..*end], "alice@example.com");
        assert_ne!(*start, text[..*start].chars().count());
        let converted = char_indices_for_byte_offsets(text, &[*start, *end]);
        assert_eq!(converted[0], text[..*start].chars().count());
        assert_eq!(converted[1], text[..*end].chars().count());
        assert_eq!(
            &text
                .chars()
                .skip(converted[0])
                .take(matched.chars().count())
                .collect::<String>(),
            matched
        );
    }

    #[test]
    fn test_char_indices_match_a_naive_count_for_several_offsets() {
        let text = "🙂 café 患者 alice@example.com and bob@example.org ΟΚ";
        let spans = regex_spans(text, None, None);
        assert!(spans.len() >= 2);
        let mut offsets = Vec::new();
        for (start, end, _, _) in &spans {
            offsets.push(*start);
            offsets.push(*end);
        }
        let converted = char_indices_for_byte_offsets(text, &offsets);
        for (offset, char_at) in offsets.iter().zip(converted.iter()) {
            assert_eq!(*char_at, text[..*offset].chars().count());
        }
        let first = &spans[0];
        let start = text[..first.0].chars().count();
        let end = text[..first.1].chars().count();
        let chars: String = text.chars().skip(start).take(end - start).collect();
        assert_eq!(chars, first.3);
    }

    #[test]
    fn test_batches_match_single_calls() {
        let texts = vec![
            "Email alice@example.com today.".to_string(),
            "No secrets here.".to_string(),
            String::new(),
        ];
        assert!(redact_text_batch(&[], None, None).is_empty());
        let redacted = redact_text_batch(&texts, None, None);
        assert_eq!(
            redacted,
            texts
                .iter()
                .map(|text| redact_text(text, None, None))
                .collect::<Vec<_>>()
        );
        let restored_texts: Vec<String> = redacted.iter().map(|(text, _)| text.clone()).collect();
        let mappings: Vec<_> = redacted
            .iter()
            .map(|(_, mapping)| mapping.clone())
            .collect();
        assert_eq!(
            pii_restore_batch(&restored_texts, &mappings),
            restored_texts
                .iter()
                .zip(mappings.iter())
                .map(|(text, mapping)| pii_restore(text, mapping))
                .collect::<Vec<_>>()
        );
    }
}

#[cfg(test)]
mod properties {
    use super::*;
    use proptest::prelude::*;

    fn plain_text() -> impl Strategy<Value = String> {
        prop::collection::vec(
            any::<char>().prop_filter("placeholder marker", |ch| *ch != '<'),
            0..=24,
        )
        .prop_map(|chars| chars.into_iter().collect())
    }

    proptest! {
        #![proptest_config(crate::property_config())]

        #[test]
        fn redact_restores_text_without_placeholder_markers(text in plain_text()) {
            let (redacted, mapping) = redact_text(&text, None, None);
            for (placeholder, original) in &mapping {
                prop_assert!(placeholder.starts_with("<<") && placeholder.ends_with(">>"));
                prop_assert!(text.contains(original.as_str()));
                prop_assert!(redacted.contains(placeholder.as_str()));
            }
            let restored = pii_restore(&redacted, &mapping);
            if restored != text {
                for placeholder in mapping.keys() {
                    prop_assert!(restored.contains(placeholder.as_str()));
                }
            } else {
                prop_assert_eq!(restored, text);
            }
        }
    }
}
