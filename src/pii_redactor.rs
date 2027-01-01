use std::collections::{HashMap, HashSet};
use std::net::Ipv6Addr;
use std::str::FromStr;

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
            label: "SSN",
            regex: Regex::new(r"\b\d{9}\b").unwrap(),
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
            regex: Regex::new(
                r"(?:\+353[-.\s]?(?:\(0\)\s?)?(?:\d[-.\s]?){7,9}\d|\+44[-.\s]?(?:\(0\)\s?)?(?:\d[-.\s]?){8,10}\d|(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4})\b",
            )
            .unwrap(),
        },
        PiiPattern {
            label: "IP_ADDRESS",
            regex: Regex::new(
                r"(?i)(?:[0-9a-f]{0,4}:){2,7}(?:(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d\d?)|[0-9a-f]{0,4})",
            )
            .unwrap(),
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
            // Conservative heuristic: two capitalised words, including Latin letters
            // such as José García. Context gating still applies.
            regex: Regex::new(r"\b\p{Lu}\p{Ll}+\s\p{Lu}\p{Ll}+\b").unwrap(),
        },
        PiiPattern {
            label: "IBAN",
            regex: Regex::new(r"(?i)\bIE\d{2} ?[A-Z]{4}(?: ?\d{4}){3} ?\d{2}\b").unwrap(),
        },
    ]
});

static NAME_CONTEXT: Lazy<Regex> = Lazy::new(|| {
    // `ms` and `dr` are units as well as honorifics. They count only as
    // `Ms.`/`Dr.` or when the next word is capitalised (`Dr Smith`).
    Regex::new(
        r"(?i:\b(?:name|named|patient|mr|mrs|miss)\b)|(?i:\b(?:ms|dr))\.(?:\s|$)|(?i:\b(?:ms|dr))\s+\p{Lu}",
    )
    .unwrap()
});

static DOB_CONTEXT: Lazy<Regex> =
    Lazy::new(|| Regex::new(r"(?i)\b(?:born|birth|dob|d\.o\.b)\b").unwrap());

static SSN_CONTEXT: Lazy<Regex> =
    Lazy::new(|| Regex::new(r"(?i)\b(?:ssn|social security)\b").unwrap());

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

const CARD_SHAPES: [&[usize]; 7] = [
    &[4, 4, 4, 4],
    &[4, 6, 5],
    &[4, 6, 4],
    &[4, 4, 4, 4, 3],
    &[4, 4, 4, 1],
    &[8, 8],
    &[6, 10],
];

fn prefix_number(digits: &str, width: usize) -> Option<u32> {
    digits.get(..width)?.parse().ok()
}

fn issuer_accepts(digits: &str) -> bool {
    let two = prefix_number(digits, 2);
    let three = prefix_number(digits, 3);
    let four = prefix_number(digits, 4);
    match digits.len() {
        13 => digits.starts_with('4'),
        14 => matches!(two, Some(36 | 38 | 39)) || matches!(three, Some(300..=305)),
        15 => matches!(two, Some(34 | 37)),
        16 => {
            digits.starts_with('4')
                || matches!(two, Some(51..=55))
                || matches!(four, Some(2221..=2720))
                || four == Some(6011)
                || matches!(two, Some(50 | 56..=58 | 62 | 63 | 65 | 67))
                || matches!(three, Some(644..=649))
                || matches!(four, Some(3528..=3589))
        }
        19 => digits.starts_with('4') || four == Some(6011) || matches!(two, Some(62 | 65)),
        _ => false,
    }
}

fn is_word_char(ch: Option<char>) -> bool {
    ch.is_some_and(|ch| ch.is_alphanumeric() || ch == '_')
}

fn digit_groups(text: &str) -> Vec<(usize, usize)> {
    let bytes = text.as_bytes();
    let mut groups = Vec::new();
    let mut index = 0;
    while index < bytes.len() {
        if bytes[index].is_ascii_digit() {
            let start = index;
            index += 1;
            while index < bytes.len() && bytes[index].is_ascii_digit() {
                index += 1;
            }
            groups.push((start, index));
        } else {
            index += 1;
        }
    }
    groups
}

fn card_end(text: &str, groups: &[(usize, usize)]) -> Option<usize> {
    let &(start, first_end) = groups.first()?;
    if is_word_char(text[..start].chars().next_back()) {
        return None;
    }
    let accepts = |digits: &str, end: usize| {
        issuer_accepts(digits) && luhn_valid(digits) && !is_word_char(text[end..].chars().next())
    };
    if (13..=19).contains(&(first_end - start)) {
        return accepts(&text[start..first_end], first_end).then_some(first_end);
    }
    for shape in CARD_SHAPES {
        let Some(parts) = groups.get(..shape.len()) else {
            continue;
        };
        if parts
            .iter()
            .zip(shape.iter())
            .any(|(&(group_start, group_end), width)| group_end - group_start != *width)
        {
            continue;
        }
        let separator = &text[parts[0].1..parts[1].0];
        let spaces = separator.bytes().all(|byte| byte == b' ');
        let dashes = separator.bytes().all(|byte| byte == b'-');
        if separator.is_empty() || !(spaces || dashes) {
            continue;
        }
        if parts
            .windows(2)
            .any(|pair| &text[pair[0].1..pair[1].0] != separator)
        {
            continue;
        }
        if separator.starts_with(' ') {
            let before = text.as_bytes().get(..start).unwrap_or(&[]);
            if before.len() >= 2
                && before[before.len() - 1] == b'-'
                && before[before.len() - 2].is_ascii_digit()
            {
                continue;
            }
        }
        let digits: String = parts
            .iter()
            .map(|&(group_start, group_end)| &text[group_start..group_end])
            .collect();
        let end = parts[parts.len() - 1].1;
        if accepts(&digits, end) {
            return Some(end);
        }
    }
    None
}

fn credit_card_matches(text: &str) -> Vec<(usize, usize, String)> {
    let groups = digit_groups(text);
    let mut matches = Vec::new();
    let mut index = 0;
    while index < groups.len() {
        if let Some(end) = card_end(text, &groups[index..]) {
            let start = groups[index].0;
            matches.push((start, end, text[start..end].to_string()));
            index += 1;
            while index < groups.len() && groups[index].0 < end {
                index += 1;
            }
        } else {
            index += 1;
        }
    }
    matches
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
    if value.len() == 9 && value.bytes().all(|byte| byte.is_ascii_digit()) {
        return ssn_parts_valid(&value[0..3], &value[3..5], &value[5..9]);
    }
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
    ssn_parts_valid(area, group, serial)
}

fn ssn_parts_valid(area: &str, group: &str, serial: &str) -> bool {
    !(area == "000" || area == "666" || area.starts_with('9') || group == "00" || serial == "0000")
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

fn has_name_context(text: &str, start: usize, end: usize) -> bool {
    has_context(text, start, end, &NAME_CONTEXT) || NAME_CONTEXT.is_match(&text[start..end])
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
        "SSN" => ssn_accepted(matched, text, start, end),
        "PHONE" => phone_accepted(matched, text, start, end),
        "NAME" => has_name_context(text, start, end),
        "DATE_OF_BIRTH" => has_context(text, start, end, &DOB_CONTEXT),
        "IP_ADDRESS" => ip_accepted(matched, text, start, end),
        "IBAN" => iban_mod97_valid(matched),
        _ => true,
    }
}

fn ssn_accepted(matched: &str, text: &str, start: usize, end: usize) -> bool {
    if !ssn_valid(matched) {
        return false;
    }
    if matched.len() == 9 {
        return has_context(text, start, end, &SSN_CONTEXT);
    }
    true
}

fn phone_accepted(matched: &str, text: &str, start: usize, end: usize) -> bool {
    if touches_ascii_digit(text, start, end) {
        return false;
    }
    let digits: String = matched.chars().filter(|ch| ch.is_ascii_digit()).collect();
    !(digits.len() == 10 && (digits.starts_with('0') || digits.starts_with('1')))
}

fn ip_accepted(matched: &str, text: &str, start: usize, end: usize) -> bool {
    if matched.contains(':') {
        if !matched.bytes().any(|byte| byte.is_ascii_hexdigit()) {
            return false;
        }
        return ipv6_bounded(text, start, end) && Ipv6Addr::from_str(matched).is_ok();
    }
    // IPv6, including `::ffff:192.0.2.1`, is accepted first. A leftover IPv4
    // after `:` such as `host:192.0.2.1` is still an address.
    true
}

fn ipv6_bounded(text: &str, start: usize, end: usize) -> bool {
    let bytes = text.as_bytes();
    let blocked = |byte: u8| byte.is_ascii_alphanumeric() || byte == b':';
    let before = start > 0 && blocked(bytes[start - 1]);
    let after = end < bytes.len() && blocked(bytes[end]);
    !(before || after)
}

fn iban_mod97_valid(matched: &str) -> bool {
    let compact: String = matched
        .chars()
        .filter(|ch| !ch.is_whitespace())
        .map(|ch| ch.to_ascii_uppercase())
        .collect();
    if compact.len() != 22 || !compact.starts_with("IE") {
        return false;
    }
    let rearranged = format!("{}{}", &compact[4..], &compact[..4]);
    let mut remainder = 0u32;
    for ch in rearranged.chars() {
        if let Some(digit) = ch.to_digit(10) {
            remainder = (remainder * 10 + digit) % 97;
        } else if ch.is_ascii_alphabetic() {
            let value = u32::from(ch) - u32::from(b'A') + 10;
            remainder = (remainder * 100 + value) % 97;
        } else {
            return false;
        }
    }
    remainder == 1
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
        if pattern.label == "CREDIT_CARD" {
            for (start, end, matched) in credit_card_matches(text) {
                if spans_overlap(start, end, &spans) {
                    continue;
                }
                spans.push((start, end, pattern.label, matched));
            }
            continue;
        }
        let mut from = 0;
        while let Some(found) = pattern.regex.find_at(text, from) {
            let matched = found.as_str();
            if matched.starts_with("<<") && matched.ends_with(">>") {
                from = found.end();
                continue;
            }
            if spans_overlap(found.start(), found.end(), &spans) {
                let taken = spans
                    .iter()
                    .filter(|span| found.start() < span.1 && span.0 < found.end())
                    .map(|span| span.1)
                    .max()
                    .unwrap_or(found.end());
                from = taken;
                continue;
            }
            if !match_accepted(pattern.label, matched, text, found.start(), found.end()) {
                from = found.end();
                continue;
            }
            spans.push((
                found.start(),
                found.end(),
                pattern.label,
                matched.to_string(),
            ));
            from = found.end();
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
    redact_text_from(text, allow_entities, deny_entities, None)
}

pub fn redact_text_from(
    text: &str,
    allow_entities: Option<&[String]>,
    deny_entities: Option<&[String]>,
    existing: Option<&HashMap<String, String>>,
) -> (String, HashMap<String, String>) {
    let allow = normalised_labels(allow_entities);
    let deny = normalised_labels(deny_entities);
    let mut result = text.to_string();
    let mut mapping = HashMap::new();
    let mut reverse = HashMap::new();
    let mut counters: HashMap<String, usize> = HashMap::new();
    let mut reserved = reserved_placeholder_tokens(text, existing);
    if let Some(prior) = existing {
        seed_conversation_maps(prior, &mut mapping, &mut reverse, &mut counters);
    }

    for pattern in PII_PATTERNS.iter() {
        if !entity_enabled(pattern.label, &allow, &deny) {
            continue;
        }
        // Collect all matches in the current (already-modified) text.
        let current = result.clone();
        let matches: Vec<_> = if pattern.label == "CREDIT_CARD" {
            credit_card_matches(&current)
        } else {
            pattern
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
                .collect()
        };

        // Reuse a placeholder when the same value is already mapped.
        let mut replacements: Vec<(usize, usize, String, String)> = Vec::new();
        for (start, end, original) in &matches {
            let placeholder = placeholder_for(
                pattern.label,
                original,
                &mut reverse,
                &mut counters,
                &mut reserved,
            );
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

fn seed_conversation_maps(
    prior: &HashMap<String, String>,
    mapping: &mut HashMap<String, String>,
    reverse: &mut HashMap<String, String>,
    counters: &mut HashMap<String, usize>,
) {
    for (placeholder, value) in prior {
        mapping.insert(placeholder.clone(), value.clone());
        reverse
            .entry(value.clone())
            .or_insert_with(|| placeholder.clone());
        if let Some((label, index)) = placeholder_label_index(placeholder) {
            let slot = counters.entry(label).or_insert(0);
            *slot = (*slot).max(index);
        }
    }
}

fn reserved_placeholder_tokens(
    text: &str,
    existing: Option<&HashMap<String, String>>,
) -> HashSet<String> {
    let mut reserved = HashSet::new();
    let mut cursor = 0;
    while let Some((start, end)) = next_placeholder(text, cursor) {
        reserved.insert(text[start..end].to_string());
        cursor = end;
    }
    if let Some(prior) = existing {
        reserved.extend(prior.keys().cloned());
    }
    reserved
}

fn placeholder_for(
    label: &str,
    original: &str,
    reverse: &mut HashMap<String, String>,
    counters: &mut HashMap<String, usize>,
    reserved: &mut HashSet<String>,
) -> String {
    if let Some(existing) = reverse.get(original) {
        return existing.clone();
    }
    let count = counters.entry(label.to_string()).or_insert(0);
    loop {
        *count += 1;
        let placeholder = format!("<<{label}_{count}>>");
        if reserved.insert(placeholder.clone()) {
            reverse.insert(original.to_string(), placeholder.clone());
            return placeholder;
        }
    }
}

fn placeholder_label_byte_ok(byte: u8) -> bool {
    byte.is_ascii() && byte != b'<' && byte != b'>' && !byte.is_ascii_whitespace()
}

fn placeholder_number_ok(number: &str) -> bool {
    !number.is_empty() && number.bytes().all(|byte| byte.is_ascii_digit())
}

fn placeholder_label_index(placeholder: &str) -> Option<(String, usize)> {
    let inner = placeholder.strip_prefix("<<")?.strip_suffix(">>")?;
    let (label, number) = inner.rsplit_once('_')?;
    if label.is_empty() || !label.bytes().all(placeholder_label_byte_ok) {
        return None;
    }
    // `usize` parsing accepts a leading `+`. Placeholder numbers are ASCII digits only.
    if !placeholder_number_ok(number) {
        return None;
    }
    let index = number.parse().ok()?;
    Some((label.to_string(), index))
}

/// True when `text[start..end]` is a `<<LABEL_N>>` token.
fn placeholder_span_is_token(text: &str, start: usize, end: usize) -> bool {
    placeholder_label_index(&text[start..end]).is_some()
}

/// End of a `<<LABEL_N>>` token that opens at `index`, if one is present.
///
/// The scan stops at the first byte that cannot belong to the token, so a
/// stray `<<` does not search the rest of the text for `>>`.
fn placeholder_end_at(text: &str, index: usize) -> Option<usize> {
    let bytes = text.as_bytes();
    if !placeholder_opens_at(bytes, index) {
        return None;
    }
    let mut cursor = index + 2;
    while cursor < bytes.len() {
        let byte = bytes[cursor];
        if byte == b'>' {
            if cursor + 1 < bytes.len() && bytes[cursor + 1] == b'>' {
                let end = cursor + 2;
                return placeholder_span_is_token(text, index, end).then_some(end);
            }
            return None;
        }
        if !placeholder_label_byte_ok(byte) {
            return None;
        }
        cursor += 1;
    }
    None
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
#[pyo3(signature = (text, allow_entities=None, deny_entities=None, existing_mapping=None))]
pub fn pii_redact(
    py: Python<'_>,
    text: &str,
    allow_entities: Option<Vec<String>>,
    deny_entities: Option<Vec<String>>,
    existing_mapping: Option<HashMap<String, String>>,
) -> PyResult<(String, HashMap<String, String>)> {
    validate_entity_lists(allow_entities.as_deref(), deny_entities.as_deref())
        .map_err(pyo3::exceptions::PyValueError::new_err)?;
    let text = text.to_owned();
    Ok(py.detach(move || {
        redact_text_from(
            &text,
            allow_entities.as_deref(),
            deny_entities.as_deref(),
            existing_mapping.as_ref(),
        )
    }))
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
/// Placeholders inside URLs, scheme-less links, relative query paths,
/// Markdown links or images, Markdown reference definitions, HTML
/// attribute values, and `<script>` or `<style>` bodies stay unrestored.
pub fn pii_restore(text: &str, mapping: &HashMap<String, String>) -> String {
    let flags = placeholder_block_flags(text);
    let mut flag_index = 0;
    let mut result = String::with_capacity(text.len());
    let mut cursor = 0;
    while let Some((start, end)) = next_placeholder(text, cursor) {
        result.push_str(&text[cursor..start]);
        let placeholder = &text[start..end];
        let blocked = flags.get(flag_index).copied().unwrap_or(false);
        flag_index += 1;
        match mapping.get(placeholder) {
            Some(original) if !blocked => result.push_str(original),
            _ => result.push_str(placeholder),
        }
        cursor = end;
    }
    result.push_str(&text[cursor..]);
    result
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum HtmlScan {
    Outside,
    InTag,
    AfterEq,
    Quoted(u8),
    Unquoted,
}

impl HtmlScan {
    fn blocks_restore(self) -> bool {
        matches!(self, Self::AfterEq | Self::Quoted(_) | Self::Unquoted)
    }
}

fn placeholder_opens_at(bytes: &[u8], index: usize) -> bool {
    index + 1 < bytes.len()
        && bytes[index] == b'<'
        && bytes[index + 1] == b'<'
        && (index + 2 >= bytes.len() || bytes[index + 2] != b'<')
}

/// Next `<<LABEL_N>>` span at or after `cursor`.
///
/// A run of `<` opens on the last `<<` before the label, so `<<<EMAIL_1>>`
/// is `"<"` plus the placeholder. Only a real `<<LABEL_N>>` token counts:
/// an ASCII label, `_`, and non-empty ASCII digits. A stray `<<` or a
/// malformed span such as `<<2@//1::` does not swallow a later `>>`.
/// Hidden from the public docs; the fuzz target uses the same scan as restore.
#[doc(hidden)]
pub fn next_placeholder(text: &str, cursor: usize) -> Option<(usize, usize)> {
    let bytes = text.as_bytes();
    let mut index = cursor;
    while index + 1 < bytes.len() {
        if let Some(end) = placeholder_end_at(text, index) {
            return Some((index, end));
        }
        index += 1;
    }
    None
}

fn placeholder_block_flags(text: &str) -> Vec<bool> {
    let bytes = text.as_bytes();
    let ref_ranges = reference_definition_block_ranges(text);
    let raw_ranges = raw_element_block_ranges(text);
    let mut range_index = 0;
    let mut raw_index = 0;
    let mut flags = Vec::new();
    let mut html = HtmlScan::Outside;
    let mut md_depth = 0i32;
    let mut token_start = 0usize;
    let mut token_blocked = false;
    let mut slash_run = 0usize;
    let mut index = 0usize;

    while index < bytes.len() {
        if let Some(end) = placeholder_end_at(text, index) {
            while range_index < ref_ranges.len() && ref_ranges[range_index].1 <= index {
                range_index += 1;
            }
            while raw_index < raw_ranges.len() && raw_ranges[raw_index].1 <= index {
                raw_index += 1;
            }
            let in_ref = range_index < ref_ranges.len()
                && index >= ref_ranges[range_index].0
                && index < ref_ranges[range_index].1;
            let in_raw = raw_index < raw_ranges.len()
                && index >= raw_ranges[raw_index].0
                && index < raw_ranges[raw_index].1;
            let prefix = &text[token_start..index];
            if !token_blocked && url_prefix_blocks(prefix) {
                token_blocked = true;
            }
            flags.push(html.blocks_restore() || md_depth > 0 || in_ref || in_raw || token_blocked);
            index = end;
            slash_run = 0;
            continue;
        }

        let byte = bytes[index];
        let escaped = slash_run % 2 == 1;
        html = next_html_state(html, bytes, index);
        let md_before = md_depth;
        md_depth = next_markdown_depth(md_depth, bytes, index, escaped);
        if is_token_break(byte) && !(escaped && byte == b')') {
            let markdown_closer = byte == b')' && md_before > 0 && md_depth < md_before;
            let url_token =
                matches!(byte, b')' | b']') && url_prefix_blocks(&text[token_start..index]);
            let wrapper_closed =
                url_token && closes_url_wrapper(text, token_start, index, byte, markdown_closer);
            let glued_placeholder =
                bytes.get(index + 1) == Some(&b'<') && bytes.get(index + 2) == Some(&b'<');
            let keep_url = url_token && (!wrapper_closed || glued_placeholder);
            if !keep_url {
                token_start = index + 1;
                token_blocked = false;
            }
        }
        if byte == b'\\' {
            slash_run += 1;
        } else {
            slash_run = 0;
        }
        index += 1;
    }
    flags
}

fn next_html_state(state: HtmlScan, bytes: &[u8], index: usize) -> HtmlScan {
    let byte = bytes[index];
    match state {
        HtmlScan::Outside => {
            if byte == b'<' && index + 1 < bytes.len() {
                let next = bytes[index + 1];
                if next != b'<' && (next.is_ascii_alphabetic() || next == b'/' || next == b'!') {
                    return HtmlScan::InTag;
                }
            }
            HtmlScan::Outside
        }
        HtmlScan::InTag => {
            if byte == b'>' {
                HtmlScan::Outside
            } else if byte == b'=' {
                HtmlScan::AfterEq
            } else if byte == b'"' || byte == b'\'' {
                HtmlScan::Quoted(byte)
            } else {
                HtmlScan::InTag
            }
        }
        HtmlScan::AfterEq => {
            if byte.is_ascii_whitespace() {
                HtmlScan::AfterEq
            } else if byte == b'"' || byte == b'\'' {
                HtmlScan::Quoted(byte)
            } else if byte == b'>' {
                HtmlScan::Outside
            } else {
                HtmlScan::Unquoted
            }
        }
        HtmlScan::Quoted(quote) => {
            if byte == quote {
                HtmlScan::InTag
            } else {
                HtmlScan::Quoted(quote)
            }
        }
        HtmlScan::Unquoted => {
            if byte == b'>' {
                HtmlScan::Outside
            } else if byte.is_ascii_whitespace() {
                HtmlScan::InTag
            } else {
                HtmlScan::Unquoted
            }
        }
    }
}

fn next_markdown_depth(depth: i32, bytes: &[u8], index: usize, escaped: bool) -> i32 {
    if escaped && (bytes[index] == b'(' || bytes[index] == b')') {
        return depth;
    }
    if depth > 0 {
        if bytes[index] == b'(' {
            depth + 1
        } else if bytes[index] == b')' {
            depth - 1
        } else {
            depth
        }
    } else if bytes[index] == b'(' && index > 0 && bytes[index - 1] == b']' {
        1
    } else {
        0
    }
}

fn is_token_break(byte: u8) -> bool {
    byte.is_ascii_whitespace() || matches!(byte, b'<' | b'>' | b')' | b']')
}

fn closes_url_wrapper(
    text: &str,
    token_start: usize,
    index: usize,
    closer: u8,
    markdown_closer: bool,
) -> bool {
    if markdown_closer {
        return true;
    }
    let opener = if closer == b')' { b'(' } else { b'[' };
    let token = &text[token_start..index];
    let stripped = strip_leading_delimiters(token);
    let url_at = token_start + (token.len() - stripped.len());
    if url_at == 0 || text.as_bytes()[url_at - 1] != opener {
        return false;
    }
    let mut depth = 0i32;
    for &byte in &text.as_bytes()[url_at..index] {
        if byte == opener {
            depth += 1;
        } else if byte == closer {
            depth -= 1;
        }
    }
    depth == 0
}

fn url_prefix_blocks(prefix: &str) -> bool {
    if prefix.is_empty() {
        return false;
    }
    let lower = prefix.to_ascii_lowercase();
    if lower.contains("://") || lower.contains("%3a%2f%2f") {
        return true;
    }
    if has_blocked_scheme(&lower) {
        return true;
    }
    if protocol_relative_link(&lower) || relative_query_path(&lower) {
        return true;
    }
    scheme_less_link(&lower)
}

fn has_blocked_scheme(lower: &str) -> bool {
    const SCHEMES: [&str; 12] = [
        "mailto:",
        "data:",
        "ftp:",
        "javascript:",
        "vbscript:",
        "tel:",
        "sms:",
        "blob:",
        "about:",
        "file:",
        "http:",
        "https:",
    ];
    SCHEMES.iter().any(|scheme| scheme_appears(lower, scheme))
}

fn scheme_appears(lower: &str, scheme: &str) -> bool {
    let mut search = lower;
    let mut offset = 0;
    while let Some(found) = search.find(scheme) {
        let at = offset + found;
        if at == 0 || !lower.as_bytes()[at - 1].is_ascii_alphanumeric() {
            return true;
        }
        let next = found + scheme.len();
        offset += next;
        search = &search[next..];
    }
    false
}

fn strip_leading_delimiters(token: &str) -> &str {
    token.trim_start_matches(['"', '\'', '(', '['])
}

fn protocol_relative_link(token: &str) -> bool {
    let token = strip_leading_delimiters(token);
    let Some(rest) = token.strip_prefix("//") else {
        return false;
    };
    let host = rest.split(['/', '?', '#']).next().unwrap_or(rest);
    host_with_optional_port(host)
}

fn relative_query_path(token: &str) -> bool {
    let token = strip_leading_delimiters(token);
    token.starts_with('/') && !token.starts_with("//") && token.contains('?')
}

fn scheme_less_link(token: &str) -> bool {
    let token = strip_leading_delimiters(token);
    let hostport = token.split(['/', '?', '#']).next().unwrap_or(token);
    let has_separator = token.contains('/') || token.contains('?') || token.contains('#');
    has_separator && host_with_optional_port(hostport)
}

fn host_with_optional_port(hostport: &str) -> bool {
    let host = if let Some((name, port)) = hostport.rsplit_once(':') {
        if port.is_empty() || !port.bytes().all(|byte| byte.is_ascii_digit()) {
            return false;
        }
        name
    } else {
        hostport
    };
    let host = host.strip_prefix("www.").unwrap_or(host);
    host.contains('.')
        && host
            .chars()
            .all(|ch| ch.is_ascii_alphanumeric() || ch == '.' || ch == '-')
}

fn reference_definition_block_ranges(text: &str) -> Vec<(usize, usize)> {
    let mut ranges = Vec::new();
    let bytes = text.as_bytes();
    let mut start = 0usize;
    while start <= bytes.len() {
        let mut end = start;
        while end < bytes.len() && bytes[end] != b'\n' {
            end += 1;
        }
        let mut line_end = end;
        if line_end > start && bytes[line_end - 1] == b'\r' {
            line_end -= 1;
        }
        if let Some(dest_at) = link_reference_destination_offset(&text[start..line_end]) {
            ranges.push((start + dest_at, line_end));
        } else if reference_destination_continues(&text[start..line_end]) && end < bytes.len() {
            let next_start = end + 1;
            let mut next_end = next_start;
            while next_end < bytes.len() && bytes[next_end] != b'\n' {
                next_end += 1;
            }
            let mut next_line_end = next_end;
            if next_line_end > next_start && bytes[next_line_end - 1] == b'\r' {
                next_line_end -= 1;
            }
            if let Some(range) = continued_destination_range(text, next_start, next_line_end) {
                ranges.push(range);
            }
        }
        if end >= bytes.len() {
            break;
        }
        start = end + 1;
    }
    ranges
}

fn reference_destination_continues(line: &str) -> bool {
    let bytes = line.as_bytes();
    let mut index = 0usize;
    let mut indent = 0usize;
    while index < bytes.len() && bytes[index] == b' ' && indent < 3 {
        index += 1;
        indent += 1;
    }
    if index < bytes.len() && bytes[index] == b' ' {
        return false;
    }
    if index >= bytes.len() || bytes[index] != b'[' {
        return false;
    }
    index += 1;
    let label_start = index;
    while index < bytes.len() && bytes[index] != b']' {
        index += 1;
    }
    if index >= bytes.len() || index == label_start {
        return false;
    }
    index += 1;
    if index >= bytes.len() || bytes[index] != b':' {
        return false;
    }
    index += 1;
    bytes[index..]
        .iter()
        .all(|byte| *byte == b' ' || *byte == b'\t')
}

fn continued_destination_range(
    text: &str,
    line_start: usize,
    line_end: usize,
) -> Option<(usize, usize)> {
    let line = &text[line_start..line_end];
    let bytes = line.as_bytes();
    let mut index = 0usize;
    let mut indent = 0usize;
    while index < bytes.len() && bytes[index] == b' ' && indent < 3 {
        index += 1;
        indent += 1;
    }
    parse_link_destination(line, index)?;
    Some((line_start + index, line_end))
}

fn raw_element_block_ranges(text: &str) -> Vec<(usize, usize)> {
    let lower = text.to_ascii_lowercase();
    let bytes = lower.as_bytes();
    let mut ranges = Vec::new();
    let mut index = 0usize;
    while index < bytes.len() {
        if bytes[index] == b'<' {
            if let Some((name, after_name)) = raw_open_tag(bytes, index) {
                let Some(tag_end) = find_raw_tag_end(bytes, after_name) else {
                    ranges.push((index, bytes.len()));
                    break;
                };
                let body_start = tag_end + 1;
                if let Some(close_at) = find_raw_close(bytes, body_start, name) {
                    ranges.push((body_start, close_at));
                    index = close_at;
                    continue;
                }
                ranges.push((body_start, bytes.len()));
                break;
            }
        }
        index += 1;
    }
    ranges
}

fn raw_open_tag(bytes: &[u8], index: usize) -> Option<(&'static str, usize)> {
    let rest = bytes.get(index + 1..)?;
    for name in ["script", "style"] {
        let name_bytes = name.as_bytes();
        if rest.len() >= name_bytes.len() && rest[..name_bytes.len()] == *name_bytes {
            let after = index + 1 + name_bytes.len();
            if after == bytes.len()
                || matches!(bytes[after], b'>' | b'/' | b' ' | b'\t' | b'\n' | b'\r')
            {
                return Some((name, after));
            }
        }
    }
    None
}

fn find_raw_tag_end(bytes: &[u8], start: usize) -> Option<usize> {
    let mut index = start;
    let mut quote = None;
    while index < bytes.len() {
        let byte = bytes[index];
        if let Some(active) = quote {
            if byte == active {
                quote = None;
            }
        } else if byte == b'"' || byte == b'\'' {
            quote = Some(byte);
        } else if byte == b'>' {
            return Some(index);
        }
        index += 1;
    }
    None
}

fn find_raw_close(bytes: &[u8], start: usize, name: &str) -> Option<usize> {
    let needle = format!("</{name}");
    let needle = needle.as_bytes();
    let mut index = start;
    while index + needle.len() <= bytes.len() {
        if bytes[index..index + needle.len()] == *needle {
            let after = index + needle.len();
            if after == bytes.len()
                || matches!(bytes[after], b'>' | b'/' | b' ' | b'\t' | b'\n' | b'\r')
            {
                return Some(index);
            }
        }
        index += 1;
    }
    None
}

fn link_reference_destination_offset(line: &str) -> Option<usize> {
    let bytes = line.as_bytes();
    let mut index = 0usize;
    let mut indent = 0usize;
    while index < bytes.len() && bytes[index] == b' ' && indent < 3 {
        index += 1;
        indent += 1;
    }
    if index < bytes.len() && bytes[index] == b' ' {
        return None;
    }
    if index >= bytes.len() || bytes[index] != b'[' {
        return None;
    }
    index += 1;
    let label_start = index;
    while index < bytes.len() && bytes[index] != b']' {
        index += 1;
    }
    if index >= bytes.len() || index == label_start {
        return None;
    }
    index += 1;
    if index >= bytes.len() || bytes[index] != b':' {
        return None;
    }
    index += 1;
    while index < bytes.len() && (bytes[index] == b' ' || bytes[index] == b'\t') {
        index += 1;
    }
    let dest_at = index;
    let dest_end = parse_link_destination(line, dest_at)?;
    index = dest_end;
    while index < bytes.len() && (bytes[index] == b' ' || bytes[index] == b'\t') {
        index += 1;
    }
    if index >= bytes.len() {
        return Some(dest_at);
    }
    let title_end = parse_link_title(line, index)?;
    index = title_end;
    while index < bytes.len() && (bytes[index] == b' ' || bytes[index] == b'\t') {
        index += 1;
    }
    if index == bytes.len() {
        Some(dest_at)
    } else {
        None
    }
}

fn parse_link_destination(line: &str, start: usize) -> Option<usize> {
    let bytes = line.as_bytes();
    if start >= bytes.len() {
        return None;
    }
    if line[start..].starts_with("<<") {
        let close = line[start + 2..].find(">>")?;
        let end = start + 2 + close + 2;
        if end == bytes.len() || bytes[end].is_ascii_whitespace() {
            return Some(end);
        }
        return None;
    }
    if bytes[start] == b'<' {
        let close = line[start + 1..].find('>')?;
        return Some(start + 1 + close + 1);
    }
    let mut end = start;
    while end < bytes.len() && !bytes[end].is_ascii_whitespace() {
        end += 1;
    }
    if end == start {
        return None;
    }
    if looks_like_link_destination(&line[start..end]) {
        Some(end)
    } else {
        None
    }
}

fn looks_like_link_destination(dest: &str) -> bool {
    dest.starts_with('/')
        || dest.starts_with('<')
        || dest.starts_with("<<")
        || url_prefix_blocks(dest)
        || scheme_less_link(&dest.to_ascii_lowercase())
        || relative_reference_destination(dest)
}

fn relative_reference_destination(dest: &str) -> bool {
    let dest = strip_leading_delimiters(dest);
    dest.contains('/') || dest.contains('?') || dest.contains('#')
}

fn parse_link_title(line: &str, start: usize) -> Option<usize> {
    let bytes = line.as_bytes();
    if start >= bytes.len() {
        return None;
    }
    let opener = bytes[start];
    let closer = match opener {
        b'"' => b'"',
        b'\'' => b'\'',
        b'(' => b')',
        _ => return None,
    };
    let mut index = start + 1;
    while index < bytes.len() {
        if bytes[index] == closer {
            return Some(index + 1);
        }
        index += 1;
    }
    None
}

/// Block flag for each placeholder, in scan order.
///
/// Hidden from the public docs; the fuzz target uses the same `#149` guard
/// as `pii_restore`. One call replaces a per-placeholder rescan.
#[doc(hidden)]
pub fn restore_block_flags(text: &str) -> Vec<bool> {
    placeholder_block_flags(text)
}

/// Whether restore leaves the placeholder that opens at `start`.
///
/// Hidden from the public docs; the fuzz target uses the same `#149` guard
/// as `pii_restore`.
#[doc(hidden)]
pub fn restore_blocked_at(text: &str, start: usize) -> bool {
    let flags = restore_block_flags(text);
    let mut cursor = 0;
    let mut flag_index = 0;
    while let Some((found, end)) = next_placeholder(text, cursor) {
        if found == start {
            return flags.get(flag_index).copied().unwrap_or(false);
        }
        flag_index += 1;
        cursor = end;
    }
    false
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
    fn repeated_values_reuse_one_placeholder() {
        let (redacted, mapping) = redact("Mail alice@example.com then alice@example.com.");
        assert_eq!(redacted, "Mail <<EMAIL_1>> then <<EMAIL_1>>.");
        assert_eq!(mapping.len(), 1);
        assert_eq!(mapping["<<EMAIL_1>>"], "alice@example.com");
    }

    #[test]
    fn conversation_mapping_continues_counters() {
        let first = redact("Mail alice@example.com.");
        let (redacted, mapping) = redact_text_from(
            "Mail bob@example.org and alice@example.com.",
            None,
            None,
            Some(&first.1),
        );
        assert_eq!(redacted, "Mail <<EMAIL_2>> and <<EMAIL_1>>.");
        assert_eq!(mapping["<<EMAIL_1>>"], "alice@example.com");
        assert_eq!(mapping["<<EMAIL_2>>"], "bob@example.org");
    }

    #[test]
    fn literal_placeholder_does_not_collide_with_a_new_value() {
        let text = "alice@example.com <<EMAIL_1>>";
        let (redacted, mapping) = redact(text);
        assert_eq!(redacted, "<<EMAIL_2>> <<EMAIL_1>>");
        assert_eq!(mapping["<<EMAIL_2>>"], "alice@example.com");
        assert!(!mapping.contains_key("<<EMAIL_1>>"));
        assert_eq!(pii_restore(&redacted, &mapping), text);
    }

    #[test]
    fn literal_placeholder_gaps_and_repeats_stay_reserved() {
        let text = "<<EMAIL_1>> alice@example.com <<EMAIL_1>> <<EMAIL_3>> bob@example.org";
        let (redacted, mapping) = redact(text);
        assert_eq!(
            redacted,
            "<<EMAIL_1>> <<EMAIL_2>> <<EMAIL_1>> <<EMAIL_3>> <<EMAIL_4>>"
        );
        assert_eq!(mapping["<<EMAIL_2>>"], "alice@example.com");
        assert_eq!(mapping["<<EMAIL_4>>"], "bob@example.org");
        assert!(!mapping.contains_key("<<EMAIL_1>>"));
        assert!(!mapping.contains_key("<<EMAIL_3>>"));
        assert_eq!(pii_restore(&redacted, &mapping), text);
    }

    #[test]
    fn cross_turn_literal_placeholder_avoids_prior_and_literal_keys() {
        let first = redact("<<EMAIL_1>> alice@example.com");
        assert_eq!(first.0, "<<EMAIL_1>> <<EMAIL_2>>");
        assert_eq!(first.1["<<EMAIL_2>>"], "alice@example.com");
        let (redacted, mapping) =
            redact_text_from("<<EMAIL_1>> bob@example.org", None, None, Some(&first.1));
        assert_eq!(redacted, "<<EMAIL_1>> <<EMAIL_3>>");
        assert_eq!(mapping["<<EMAIL_2>>"], "alice@example.com");
        assert_eq!(mapping["<<EMAIL_3>>"], "bob@example.org");
        assert!(!mapping.contains_key("<<EMAIL_1>>"));
        assert_eq!(
            pii_restore(&redacted, &mapping),
            "<<EMAIL_1>> bob@example.org"
        );
    }

    #[test]
    fn adjacent_brackets_reserve_the_recognized_placeholder() {
        let text = "alice@example.com <<<EMAIL_1>>";
        let (redacted, mapping) = redact(text);
        assert_eq!(redacted, "<<EMAIL_2>> <<<EMAIL_1>>");
        assert_eq!(mapping["<<EMAIL_2>>"], "alice@example.com");
        assert_eq!(pii_restore(&redacted, &mapping), text);
    }

    #[test]
    fn malformed_angle_prose_still_round_trips() {
        for text in [
            "<::",
            "<<not_a_token",
            "keep <<not_a_token>> and alice@example.com",
        ] {
            let (redacted, mapping) = redact(text);
            assert_eq!(
                pii_restore(&redacted, &mapping),
                text,
                "{text} -> {redacted}"
            );
        }
        let (redacted, mapping) = redact("keep <<not_a_token>> and alice@example.com");
        assert_eq!(redacted, "keep <<not_a_token>> and <<EMAIL_1>>");
        assert_eq!(mapping["<<EMAIL_1>>"], "alice@example.com");
    }

    #[test]
    fn malformed_opener_does_not_swallow_a_later_placeholder() {
        let text = "<<2@\u{fffd}//1::";
        let (redacted, mapping) = redact(text);
        assert!(
            redacted.contains("<<IP_ADDRESS_1>>"),
            "{text} -> {redacted}"
        );
        assert_eq!(pii_restore(&redacted, &mapping), text);

        let nested = "<<foo <<EMAIL_1>> alice@example.com";
        let (nested_redacted, nested_mapping) = redact(nested);
        assert_eq!(nested_redacted, "<<foo <<EMAIL_1>> <<EMAIL_2>>");
        assert_eq!(nested_mapping["<<EMAIL_2>>"], "alice@example.com");
        assert!(!nested_mapping.contains_key("<<EMAIL_1>>"));
        assert_eq!(pii_restore(&nested_redacted, &nested_mapping), nested);
        assert_eq!(
            next_placeholder(&nested_redacted, 0),
            Some((6, 17)),
            "the inner <<EMAIL_1>> is the first real placeholder"
        );

        let stray = "<<hello world>> <<EMAIL_1>>";
        assert_eq!(next_placeholder(stray, 0), Some((16, 27)));
        assert_eq!(next_placeholder("<<EMAIL_+1>>", 0), None);
        assert!(placeholder_label_index("<<EMAIL_+1>>").is_none());
        assert_eq!(next_placeholder("keep <<EMAIL_1", 0), None);

        for text in [
            "<<<EMAIL_1>>",
            "<<EMAIL_1>>",
            "<<EMAIL_+1>>",
            "<<2@//1::",
            "<<a=<<EMAIL_1>>",
        ] {
            let mut spans = Vec::new();
            let mut cursor = 0;
            while let Some((start, end)) = next_placeholder(text, cursor) {
                spans.push((start, end));
                cursor = end;
            }
            assert_eq!(
                restore_block_flags(text).len(),
                spans.len(),
                "flags and next_placeholder drifted on {text}"
            );
        }
        assert_eq!(next_placeholder("<<<EMAIL_1>>", 0), Some((1, 12)));
        assert_eq!(next_placeholder("<<EMAIL_1>>", 0), Some((0, 11)));
        assert_eq!(placeholder_end_at("<<a <<EMAIL_1>>", 0), None);
    }

    #[test]
    fn stray_double_bracket_keeps_html_attribute_blocking() {
        let mapping = sample_map();
        for text in [
            "<<a href=\"<<EMAIL_1>>\">",
            "<<<img src=\"<<EMAIL_1>>\">",
            "<<a=<<EMAIL_1>>",
        ] {
            let flags = restore_block_flags(text);
            assert_eq!(flags, vec![true], "{text}");
            assert_eq!(pii_restore(text, &mapping), text, "{text}");
        }

        let text = "<<a=<<EMAIL_1>>";
        assert_eq!(next_placeholder(text, 0), Some((4, 15)));
        let flags = restore_block_flags(text);
        let restored = pii_restore(text, &mapping);

        // Same oracle as `fuzz/fuzz_targets/pii.rs`.
        let mut cursor = 0;
        let mut expected = String::new();
        let mut flag_index = 0;
        let mut blocked_any = false;
        while let Some((start, end)) = next_placeholder(text, cursor) {
            expected.push_str(&text[cursor..start]);
            let placeholder = &text[start..end];
            let blocked = flags.get(flag_index).copied().unwrap_or(false);
            flag_index += 1;
            match mapping.get(placeholder) {
                Some(_) if blocked => {
                    blocked_any = true;
                    expected.push_str(placeholder);
                }
                Some(original) => expected.push_str(original),
                None => expected.push_str(placeholder),
            }
            cursor = end;
        }
        expected.push_str(&text[cursor..]);
        assert_eq!(restored, expected);
        assert!(blocked_any);
        assert_eq!(
            pii_restore("<a href=<<EMAIL_1>>>", &mapping),
            "<a href=<<EMAIL_1>>>"
        );
        assert_eq!(pii_restore("keep <<EMAIL_1", &mapping), "keep <<EMAIL_1");
    }

    #[test]
    fn unix_timestamp_is_not_a_phone() {
        let stamp = format!("1{:09}", 710_000_000);
        let text = format!("Seen at {stamp}.");
        let (redacted, mapping) = redact(&text);
        assert_eq!(redacted, text);
        assert!(mapping.is_empty());
    }

    fn assert_round_trip(text: &str) {
        let (redacted, mapping) = redact(text);
        assert_eq!(
            pii_restore(&redacted, &mapping),
            text,
            "{text} -> {redacted}"
        );
    }

    #[test]
    fn fuzz_angle_colon_round_trips() {
        assert_round_trip("<::");
        assert_round_trip("::");
        assert_round_trip("foo::bar");
        assert_round_trip("<alice@example.com");
        assert_round_trip("<555-123-4567");
    }

    #[test]
    fn ipv4_mapped_ipv6_is_one_address() {
        let address = format!("::ffff:192.0.2.{}", 1);
        let text = format!("Host {address} is up.");
        let (redacted, mapping) = redact(&text);
        assert_eq!(redacted, "Host <<IP_ADDRESS_1>> is up.");
        assert_eq!(mapping["<<IP_ADDRESS_1>>"], address);
        assert_eq!(pii_restore(&redacted, &mapping), text);

        let compatible = format!("::192.0.2.{}", 1);
        let compatible_text = format!("Host {compatible} is up.");
        let (compatible_redacted, compatible_mapping) = redact(&compatible_text);
        assert_eq!(compatible_redacted, "Host <<IP_ADDRESS_1>> is up.");
        assert_eq!(compatible_mapping["<<IP_ADDRESS_1>>"], compatible);
        assert_eq!(
            pii_restore(&compatible_redacted, &compatible_mapping),
            compatible_text
        );
    }

    #[test]
    fn ipv4_after_a_label_colon_is_redacted() {
        for prefix in ["host", "ip"] {
            let address = format!("192.0.2.{}", 1);
            let text = format!("{prefix}:{address}");
            let (redacted, mapping) = redact(&text);
            assert!(!redacted.contains(&address), "{text} -> {redacted}");
            assert_eq!(mapping["<<IP_ADDRESS_1>>"], address);
            assert_eq!(pii_restore(&redacted, &mapping), text);
        }
    }

    fn irish_iban() -> String {
        let bban = format!("AIBK{:06}{:08}", 931_152, 12_345_678);
        let rearranged = format!("{bban}IE00");
        let numeric: String = rearranged
            .chars()
            .map(|ch| {
                if ch.is_ascii_alphabetic() {
                    (u32::from(ch) - u32::from(b'A') + 10).to_string()
                } else {
                    ch.to_string()
                }
            })
            .collect();
        let check = 98 - (numeric.parse::<u128>().expect("iban digits") % 97);
        format!("IE{check:02}{bban}")
    }

    #[test]
    fn lowercase_irish_iban_is_redacted() {
        let compact = irish_iban();
        assert!(iban_mod97_valid(&compact));
        let lower = compact.to_ascii_lowercase();
        let text = format!("Account {lower}.");
        let (redacted, mapping) = redact(&text);
        assert!(!redacted.contains(&lower));
        assert_eq!(mapping["<<IBAN_1>>"], lower);
        assert_eq!(pii_restore(&redacted, &mapping), text);
    }

    #[test]
    fn irish_phone_accepts_optional_trunk_zero() {
        let phone = format!("+353 (0)85 {}", "1234567");
        let text = format!("Call {phone} please.");
        let (redacted, mapping) = redact(&text);
        assert!(!redacted.contains(&phone));
        assert!(mapping.values().any(|value| value == &phone));
        assert_eq!(pii_restore(&redacted, &mapping), text);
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
            ("<<PHONE_1>>".to_string(), "555-0100".to_string()),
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
            "[ref]: <<EMAIL_1>>",
            "[ref]: example.com/<<EMAIL_1>>",
            "[ref]: /path?e=<<EMAIL_1>>",
            "[ref]: https://example.com \"<<EMAIL_1>>\"",
            "[text](foo(1)/<<EMAIL_1>>)",
            "[text](https://example.com/a_(b)/<<EMAIL_1>>)",
            "<a href=\"<<EMAIL_1>>\">",
            "<img src='<<EMAIL_1>>'>",
            "<a href=<<EMAIL_1>>>",
            "<img onerror=<<EMAIL_1>>>",
            "<a title=\"hello <<EMAIL_1>>\">",
            "<a onclick=\"alert('<<EMAIL_1>>')\">",
            "<img src=\"/track/foo?bar=1&e=<<EMAIL_1>>\">",
            "<a href=\"/redirect?to=<<EMAIL_1>>\">",
            "//example.com/<<EMAIL_1>>",
            "example.com:8080/path/<<EMAIL_1>>",
            "tel:<<PHONE_1>>",
            "javascript:alert('<<EMAIL_1>>')",
            "/search?q=<<EMAIL_1>>",
            "/redirect?to=<<EMAIL_1>>",
            "https://example.com/<<EMAIL_1>>/<<EMAIL_2>>",
            "https://example.com/?a=<<EMAIL_1>>&b=<<EMAIL_2>>",
            "example.com/search?a=<<EMAIL_1>>&b=<<EMAIL_2>>",
            "/redirect?a=<<EMAIL_1>>&b=<<EMAIL_2>>",
            "//example.com/?a=<<EMAIL_1>>&b=<<EMAIL_2>>",
            "javascript:f('<<EMAIL_1>>','<<EMAIL_2>>')",
            "\"example.com/<<EMAIL_1>>\"",
            "'//example.com/<<EMAIL_1>>'",
            "(/search?q=<<EMAIL_1>>)",
            "[x](a\\) <<EMAIL_1>>)",
            "[ref]: contact?email=<<EMAIL_1>>",
            "https://evil.test/?q=)<<EMAIL_1>>",
            "https://evil.test/?q=]<<EMAIL_1>>",
            "(https://evil.test/?q=)<<EMAIL_1>>",
            "[x](https://evil.test/?q=)<<EMAIL_1>>",
            "[ref]:\n  https://evil.test/?q=)<<EMAIL_1>>",
            "<script><<EMAIL_1>></script>",
            "<SCRIPT type=\"text/javascript\">\n<<EMAIL_1>>\n</SCRIPT>",
            "<style>\n.x { content: \"<<EMAIL_1>>\"; }\n</style>",
            "<script src=\"app.js\"><<EMAIL_1>>",
            "<style><<EMAIL_1>>",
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
        assert_eq!(
            pii_restore(
                "[Simulated LLM response to]: Email <<EMAIL_1>> please.",
                &mapping
            ),
            "[Simulated LLM response to]: Email alice@example.com please."
        );
        assert_eq!(
            pii_restore("email=<<EMAIL_1>>", &mapping),
            "email=alice@example.com"
        );
        assert_eq!(
            pii_restore("[foo] bar]: <<EMAIL_1>>", &mapping),
            "[foo] bar]: alice@example.com"
        );
        assert_eq!(
            pii_restore("[x](a\\\\) <<EMAIL_1>>", &mapping),
            "[x](a\\\\) alice@example.com"
        );
        assert_eq!(
            pii_restore("[x](https://example.com) <<EMAIL_1>>", &mapping),
            "[x](https://example.com) alice@example.com"
        );
        assert_eq!(
            pii_restore("(https://example.com) <<EMAIL_1>>", &mapping),
            "(https://example.com) alice@example.com"
        );
        assert_eq!(
            pii_restore("<script>ok</script> <<EMAIL_1>>", &mapping),
            "<script>ok</script> alice@example.com"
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
    fn restore_scales_with_thousands_of_placeholders() {
        let mut mapping = HashMap::new();
        let mut text = String::from("prefix ");
        for index in 1..=4000 {
            let placeholder = format!("<<EMAIL_{index}>>");
            mapping.insert(placeholder.clone(), format!("user{index}@example.com"));
            if index % 17 == 0 {
                text.push_str("https://example.com/u/");
                text.push_str(&placeholder);
                text.push(' ');
            } else if index % 19 == 0 {
                text.push_str("<a title=\"hello ");
                text.push_str(&placeholder);
                text.push_str("\"> ");
            } else {
                text.push_str("note ");
                text.push_str(&placeholder);
                text.push(' ');
            }
        }
        text.push_str("suffix");
        let restored = pii_restore(&text, &mapping);
        assert!(restored.contains("user1@example.com"));
        assert!(restored.contains("user2@example.com"));
        assert!(restored.contains("https://example.com/u/<<EMAIL_17>>"));
        assert!(restored.contains("<a title=\"hello <<EMAIL_19>>\">"));
        assert!(!restored.contains("note <<EMAIL_1>>"));
        let blocked = (1..=4000)
            .filter(|index| index % 17 == 0 || index % 19 == 0)
            .count();
        assert_eq!(restored.matches("<<EMAIL_").count(), blocked);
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
    fn test_credit_card_retries_after_a_leading_number() {
        let card = ["4111", "1111", "1111", "1111"].join(" ");
        let text = format!("order 12345 {card}");
        let (redacted, mapping) = redact(&text);
        assert!(!redacted.contains(&card));
        assert!(mapping.values().any(|value| value == &card));
        assert!(redacted.contains("12345"));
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

    fn card_is_redacted(number: &str) -> bool {
        let text = format!("Card {number}.");
        let (redacted, mapping) = redact(&text);
        !redacted.contains(number) && mapping.values().any(|value| value == number)
    }

    #[test]
    fn luhn_accepts_valid_cards_and_rejects_one_digit_off() {
        assert!(luhn_valid("4111111111111111"));
        assert!(!luhn_valid("4111111111111112"));
        assert!(luhn_valid("5555555555554444"));
        assert!(!luhn_valid("5555555555554445"));
        assert!(luhn_valid("378282246310005"));
        assert!(!luhn_valid("378282246310006"));
        assert!(luhn_valid("4222222222222"));
        assert!(!luhn_valid("4222222222223"));
        assert!(!luhn_valid("411111111111"));
        assert!(!luhn_valid("41111111111111111111"));
        assert!(luhn_valid("4111 1111 1111 1111"));
    }

    #[test]
    fn issuer_accepts_known_card_prefixes_and_lengths() {
        for digits in [
            "4222222222222",
            "30569309025904",
            "36111111111111",
            "38111111111119",
            "39111111111118",
            "30011111111119",
            "378282246310005",
            "341111111111111",
            "4111111111111111",
            "5555555555554444",
            "2223000048400011",
            "2221111111111112",
            "2720111111111118",
            "6011111111111117",
            "5011111111111119",
            "5611111111111113",
            "5811111111111111",
            "6211111111111115",
            "6311111111111114",
            "6511111111111112",
            "6711111111111110",
            "6441111111111117",
            "6491111111111116",
            "3530111333300000",
            "3528111111111110",
            "3589111111111116",
            "4444444444444444442",
            "6011111111111111110",
            "6211111111111111116",
            "6511111111111111119",
        ] {
            assert!(issuer_accepts(digits), "{digits}");
            assert!(luhn_valid(digits), "{digits}");
            assert!(card_is_redacted(digits), "{digits}");
        }
    }

    #[test]
    fn issuer_rejects_luhn_valid_numbers_with_unknown_prefixes() {
        for digits in [
            "1111111111111117",
            "5555555555554",
            "41111111111114",
            "411111111111116",
            "6411111111111113",
            "2220111111111113",
            "2721111111111117",
            "3527111111111111",
            "3590111111111113",
            "44444444444444444",
            "444444444444444446",
        ] {
            assert!(luhn_valid(digits), "{digits}");
            assert!(!issuer_accepts(digits), "{digits}");
            assert!(!card_is_redacted(digits), "{digits}");
        }
        assert!(!card_is_redacted("4111111111111112"));
        assert!(card_is_redacted("4111111111111111"));
    }

    #[test]
    fn iban_mod97_accepts_valid_irish_ibans_and_rejects_bad_checksums() {
        let valid = irish_iban();
        assert_eq!(valid, "IE29AIBK93115212345678");
        assert!(iban_mod97_valid(&valid));
        assert!(iban_mod97_valid(&valid.to_ascii_lowercase()));
        assert!(iban_mod97_valid("IE29 AIBK 9311 5212 3456 78"));
        assert!(!iban_mod97_valid("IE00AIBK93115212345678"));
        assert!(!iban_mod97_valid("IE29AIBK93115212345679"));
        assert!(!iban_mod97_valid("IE29AIBK9311521234567"));
        assert!(!iban_mod97_valid("GB29AIBK93115212345678"));
        assert!(!iban_mod97_valid("GB56AIBK93115212345678"));
        assert!(iban_mod97_valid("IE7C100B0C1D5706331AAS"));
        assert!(!iban_mod97_valid("IE29AIBK9311521234567A"));
        let (kept, kept_map) = redact("Account IE00AIBK93115212345678.");
        assert_eq!(kept, "Account IE00AIBK93115212345678.");
        assert!(kept_map.is_empty());
        let (redacted, mapping) = redact(&format!("Account {valid}."));
        assert!(!redacted.contains(&valid));
        assert_eq!(mapping["<<IBAN_1>>"], valid);
    }

    #[test]
    fn ssn_valid_rejects_reserved_ranges_and_accepts_ordinary_values() {
        assert!(ssn_valid("123-45-6789"));
        assert!(ssn_valid("123456789"));
        assert!(!ssn_valid("000-12-3456"));
        assert!(!ssn_valid("666-12-3456"));
        assert!(!ssn_valid("900-12-3456"));
        assert!(!ssn_valid("999-12-3456"));
        assert!(!ssn_valid("123-00-6789"));
        assert!(!ssn_valid("123-45-0000"));
        assert!(!ssn_valid("12345678901"));
        assert!(!ssn_valid("123-45-6789-0"));
        let (redacted, mapping) = redact("SSN: 123-45-6789.");
        assert!(!redacted.contains("123-45-6789"));
        assert!(mapping.values().any(|value| value == "123-45-6789"));
    }

    #[test]
    fn ssn_accepted_requires_context_for_dashless_values() {
        assert!(ssn_accepted("123-45-6789", "123-45-6789", 0, 11));
        assert!(!ssn_accepted("000-12-3456", "SSN 000-12-3456", 4, 15));
        assert!(!ssn_accepted(
            "123456789",
            "Order 123456789 shipped.",
            6,
            15
        ));
        assert!(ssn_accepted("123456789", "SSN 123456789 on file.", 4, 13));
        assert!(!ssn_accepted("000123456", "SSN 000123456 on file.", 4, 13));
        let (bare, bare_map) = redact("Order 123456789 shipped.");
        assert_eq!(bare, "Order 123456789 shipped.");
        assert!(bare_map.is_empty());
        let (kept, kept_map) = redact("SSN 000123456 on file.");
        assert_eq!(kept, "SSN 000123456 on file.");
        assert!(kept_map.is_empty());
    }

    #[test]
    fn ip_accepted_keeps_ipv4_and_checks_ipv6_parse_and_bounds() {
        assert!(ip_accepted("192.0.2.1", "Host 192.0.2.1 is up.", 5, 14));
        assert!(ip_accepted("0.0.0.0", "Bind 0.0.0.0 now.", 5, 12));
        assert!(ip_accepted(
            "255.255.255.255",
            "Mask 255.255.255.255.",
            5,
            20
        ));
        assert!(ip_accepted("2001:db8::1", "Host 2001:db8::1 is up.", 5, 16));
        assert!(ip_accepted("::1", "Host ::1 is up.", 5, 8));
        assert!(!ip_accepted("::1", "x::1", 1, 4));
        assert!(!ip_accepted("::1", "::1x", 0, 3));
        assert!(!ip_accepted("12345::1", "Host 12345::1 is up.", 5, 13));
        assert!(!ip_accepted("::::", "Token :::: stays.", 6, 10));
        let (redacted, mapping) = redact("Host 192.0.2.1 and 2001:db8::1.");
        assert!(!redacted.contains("192.0.2.1"));
        assert!(!redacted.contains("2001:db8::1"));
        assert_eq!(mapping.len(), 2);
        let (kept, kept_map) = redact("Token foo::1bar stays.");
        assert_eq!(kept, "Token foo::1bar stays.");
        assert!(kept_map.is_empty());
        let (clock, clock_map) = redact("Meet at 12:34:56.");
        assert_eq!(clock, "Meet at 12:34:56.");
        assert!(clock_map.is_empty());
    }

    #[test]
    fn ipv6_bounded_rejects_adjacent_word_characters_and_colons() {
        assert!(ipv6_bounded("::1", 0, 3));
        assert!(ipv6_bounded("Host ::1 is up.", 5, 8));
        assert!(ipv6_bounded("(::1)", 1, 4));
        assert!(!ipv6_bounded("x::1", 1, 4));
        assert!(!ipv6_bounded("::1x", 0, 3));
        assert!(!ipv6_bounded("::1:", 0, 3));
        assert!(!ipv6_bounded("a2001:db8::1", 1, 12));
        assert!(!ipv6_bounded("2001:db8::1b", 0, 11));
    }

    #[test]
    fn match_accepted_pins_card_ip_and_iban_arms() {
        assert!(match_accepted(
            "CREDIT_CARD",
            "4111111111111111",
            "4111111111111111",
            0,
            16
        ));
        assert!(!match_accepted(
            "CREDIT_CARD",
            "4111111111111112",
            "4111111111111112",
            0,
            16
        ));
        assert!(match_accepted(
            "IP_ADDRESS",
            "192.0.2.1",
            "Host 192.0.2.1",
            5,
            14
        ));
        assert!(match_accepted("IP_ADDRESS", "::1", "Host ::1", 5, 8));
        assert!(!match_accepted("IP_ADDRESS", "::1", "x::1", 1, 4));
        let iban = irish_iban();
        assert!(match_accepted("IBAN", &iban, &iban, 0, iban.len()));
        assert!(!match_accepted(
            "IBAN",
            "IE00AIBK93115212345678",
            "IE00AIBK93115212345678",
            0,
            22
        ));
        assert!(match_accepted("EMAIL", "a@b.co", "a@b.co", 0, 6));
    }
}

#[cfg(test)]
mod properties {
    use super::*;
    use proptest::prelude::*;

    fn plain_text() -> impl Strategy<Value = String> {
        prop::collection::vec(
            any::<char>().prop_filter("plain prose", |ch| {
                *ch != '<'
                    && *ch != '/'
                    && *ch != '['
                    && *ch != ']'
                    && *ch != ':'
                    && *ch != '='
                    && *ch != '?'
                    && *ch != '#'
                    && *ch != '"'
                    && *ch != '\''
                    && *ch != '\\'
            }),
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
            let mut cursor = 0;
            while let Some((start, end)) = next_placeholder(&redacted, cursor) {
                let placeholder = &redacted[start..end];
                if let Some(original) = mapping.get(placeholder) {
                    if restore_blocked_at(&redacted, start) {
                        prop_assert!(restored.contains(placeholder));
                    } else {
                        prop_assert!(restored.contains(original.as_str()));
                    }
                }
                cursor = end;
            }
            prop_assert_eq!(restored, text);
        }
    }
}
