use once_cell::sync::Lazy;
#[cfg(feature = "python")]
use pyo3::prelude::*;
#[cfg(feature = "python")]
use pyo3::types::{PyDict, PyList};
use regex::Regex;

static HEDGING_PATTERNS: Lazy<Vec<Regex>> = Lazy::new(|| {
    let phrases = [
        "I think",
        "I believe",
        "I'm not sure",
        "I am not sure",
        "it is possible that",
        "it might be",
        "probably",
        "perhaps",
        "maybe",
        "as far as I know",
        "to the best of my knowledge",
        "I cannot confirm",
        "I don't have access",
        "I do not have access",
        "reportedly",
        "allegedly",
        "it seems",
        "it appears",
    ];
    phrases
        .iter()
        .map(|p| Regex::new(&format!("(?i){}", regex::escape(p))).unwrap())
        .collect()
});

fn hallucination_score(text: &str) -> f64 {
    if text.is_empty() {
        return 0.0;
    }
    let hits = HEDGING_PATTERNS.iter().filter(|p| p.is_match(text)).count();
    (hits as f64 / 5.0).min(1.0)
}

pub struct Issue {
    pub rule: String,
    pub message: String,
    pub severity: String,
}

fn check_json(text: &str, schema_str: &str) -> Vec<Issue> {
    let mut issues = Vec::new();

    let data: serde_json::Value = match serde_json::from_str(text) {
        Ok(v) => v,
        Err(e) => {
            issues.push(Issue {
                rule: "json_schema".into(),
                message: format!("Output is not valid JSON: {}", e),
                severity: "error".into(),
            });
            return issues;
        }
    };

    let schema: serde_json::Value = match serde_json::from_str(schema_str) {
        Ok(v) => v,
        Err(e) => {
            issues.push(Issue {
                rule: "json_schema".into(),
                message: format!("Invalid schema JSON: {}", e),
                severity: "error".into(),
            });
            return issues;
        }
    };

    // Check top-level type
    if let Some(expected_type) = schema.get("type").and_then(|v| v.as_str()) {
        match expected_type {
            "object" if !data.is_object() => {
                issues.push(Issue {
                    rule: "json_schema".into(),
                    message: "Expected a JSON object at top level".into(),
                    severity: "error".into(),
                });
            }
            "array" if !data.is_array() => {
                issues.push(Issue {
                    rule: "json_schema".into(),
                    message: "Expected a JSON array at top level".into(),
                    severity: "error".into(),
                });
            }
            _ => {}
        }
    }

    // Check required keys (one level deep)
    if let Some(obj) = data.as_object() {
        if let Some(required) = schema.get("required").and_then(|v| v.as_array()) {
            for key in required {
                if let Some(key_str) = key.as_str() {
                    if !obj.contains_key(key_str) {
                        issues.push(Issue {
                            rule: "json_schema".into(),
                            message: format!("Required key missing: '{}'", key_str),
                            severity: "error".into(),
                        });
                    }
                }
            }
        }
    }

    issues
}

/// Validate LLM output text against configurable rules.
///
/// Returns `(is_valid, issues, hallucination_score)`.
#[allow(clippy::too_many_arguments)]
pub fn validate_output(
    text: &str,
    json_schema: Option<&str>,
    max_length: Option<usize>,
    check_hallucination: bool,
    hallucination_threshold: f64,
    required_keywords: Option<&[String]>,
    blocked_keywords: Option<&[String]>,
) -> (bool, Vec<Issue>, f64) {
    let mut issues: Vec<Issue> = Vec::new();
    let mut h_score = 0.0f64;

    // 1. Max-length check
    if let Some(max_len) = max_length {
        if text.len() > max_len {
            issues.push(Issue {
                rule: "max_length".into(),
                message: format!(
                    "Output length ({}) exceeds maximum ({})",
                    text.len(),
                    max_len
                ),
                severity: "error".into(),
            });
        }
    }

    // 2. JSON-schema validation
    if let Some(schema_str) = json_schema {
        issues.extend(check_json(text, schema_str));
    }

    // 3. Hallucination scoring
    if check_hallucination {
        h_score = hallucination_score(text);
        if h_score >= hallucination_threshold {
            issues.push(Issue {
                rule: "hallucination".into(),
                message: format!(
                    "High hedging-language score ({:.2}), possible hallucination",
                    h_score
                ),
                severity: "warning".into(),
            });
        }
    }

    // 4. Required keywords
    if let Some(keywords) = required_keywords {
        let lower_text = text.to_lowercase();
        for kw in keywords {
            if !lower_text.contains(&kw.to_lowercase()) {
                issues.push(Issue {
                    rule: "required_keyword".into(),
                    message: format!("Required keyword missing: '{}'", kw),
                    severity: "error".into(),
                });
            }
        }
    }

    // 5. Blocked keywords
    if let Some(keywords) = blocked_keywords {
        let lower_text = text.to_lowercase();
        for kw in keywords {
            if lower_text.contains(&kw.to_lowercase()) {
                issues.push(Issue {
                    rule: "blocked_keyword".into(),
                    message: format!("Blocked keyword found: '{}'", kw),
                    severity: "error".into(),
                });
            }
        }
    }

    let has_errors = issues.iter().any(|i| i.severity == "error");
    let h_score = (h_score * 10_000.0).round() / 10_000.0;
    (!has_errors, issues, h_score)
}

#[allow(clippy::too_many_arguments)]
pub fn validate_output_batch(
    texts: &[String],
    json_schema: Option<&str>,
    max_length: Option<usize>,
    check_hallucination: bool,
    hallucination_threshold: f64,
    required_keywords: Option<&[String]>,
    blocked_keywords: Option<&[String]>,
) -> Vec<(bool, Vec<Issue>, f64)> {
    texts
        .iter()
        .map(|text| {
            validate_output(
                text,
                json_schema,
                max_length,
                check_hallucination,
                hallucination_threshold,
                required_keywords,
                blocked_keywords,
            )
        })
        .collect()
}

/// Validate LLM output text against configurable rules.
///
/// Returns (is_valid, issues_list, hallucination_score) where issues_list
/// is a Python list of dicts with keys: rule, message, severity.
#[cfg(feature = "python")]
#[pyfunction]
#[pyo3(signature = (text, json_schema=None, max_length=None, check_hallucination=true, hallucination_threshold=0.6, required_keywords=None, blocked_keywords=None))]
#[allow(clippy::too_many_arguments)] // signature mirrors the Python API
pub fn output_validate(
    py: Python<'_>,
    text: &str,
    json_schema: Option<&str>,
    max_length: Option<usize>,
    check_hallucination: bool,
    hallucination_threshold: f64,
    required_keywords: Option<Vec<String>>,
    blocked_keywords: Option<Vec<String>>,
) -> PyResult<(bool, Py<PyList>, f64)> {
    let text = text.to_owned();
    let schema = json_schema.map(str::to_owned);
    let (is_valid, issues, h_score) = py.detach(move || {
        validate_output(
            &text,
            schema.as_deref(),
            max_length,
            check_hallucination,
            hallucination_threshold,
            required_keywords.as_deref(),
            blocked_keywords.as_deref(),
        )
    });
    Ok((is_valid, issues_to_pylist(py, &issues)?, h_score))
}

#[cfg(feature = "python")]
#[pyfunction]
#[pyo3(signature = (texts, json_schema=None, max_length=None, check_hallucination=true, hallucination_threshold=0.6, required_keywords=None, blocked_keywords=None))]
#[allow(clippy::too_many_arguments)]
pub fn output_validate_batch(
    py: Python<'_>,
    texts: &Bound<'_, PyAny>,
    json_schema: Option<&str>,
    max_length: Option<usize>,
    check_hallucination: bool,
    hallucination_threshold: f64,
    required_keywords: Option<Vec<String>>,
    blocked_keywords: Option<Vec<String>>,
) -> PyResult<Vec<(bool, Py<PyList>, f64)>> {
    let texts = crate::pybatch::extract_text_batch(texts)?;
    let schema = json_schema.map(str::to_owned);
    let rows = py.detach(move || {
        validate_output_batch(
            &texts,
            schema.as_deref(),
            max_length,
            check_hallucination,
            hallucination_threshold,
            required_keywords.as_deref(),
            blocked_keywords.as_deref(),
        )
    });
    rows.into_iter()
        .map(|(is_valid, issues, h_score)| Ok((is_valid, issues_to_pylist(py, &issues)?, h_score)))
        .collect()
}

#[cfg(feature = "python")]
fn issues_to_pylist(py: Python<'_>, issues: &[Issue]) -> PyResult<Py<PyList>> {
    let py_issues = PyList::empty(py);
    for issue in issues {
        let dict = PyDict::new(py);
        dict.set_item("rule", &issue.rule)?;
        dict.set_item("message", &issue.message)?;
        dict.set_item("severity", &issue.severity)?;
        py_issues.append(&dict)?;
    }
    Ok(py_issues.unbind())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_hallucination_scoring() {
        let score = hallucination_score("I think this is probably maybe correct.");
        assert!(score > 0.0);
    }

    #[test]
    fn test_no_hedging() {
        let score = hallucination_score("Paris is the capital of France.");
        assert_eq!(score, 0.0);
    }

    #[test]
    fn test_empty_text() {
        let score = hallucination_score("");
        assert_eq!(score, 0.0);
    }

    #[test]
    fn test_batch_matches_single_calls() {
        let texts = vec!["Paris is the capital of France.".to_string(), String::new()];
        let keywords = vec!["capital".to_string()];
        assert!(validate_output_batch(&[], None, None, true, 0.6, None, None).is_empty());
        let batched =
            validate_output_batch(&texts, None, Some(8), true, 0.6, Some(&keywords), None);
        let single: Vec<_> = texts
            .iter()
            .map(|text| validate_output(text, None, Some(8), true, 0.6, Some(&keywords), None))
            .collect();
        assert_eq!(batched.len(), single.len());
        for (left, right) in batched.iter().zip(single.iter()) {
            assert_eq!(left.0, right.0);
            assert_eq!(left.2, right.2);
            assert_eq!(left.1.len(), right.1.len());
            for (issue, expected) in left.1.iter().zip(right.1.iter()) {
                assert_eq!(issue.rule, expected.rule);
                assert_eq!(issue.message, expected.message);
                assert_eq!(issue.severity, expected.severity);
            }
        }
    }
}

#[cfg(test)]
mod properties {
    use super::*;
    use proptest::prelude::*;

    fn short_text() -> impl Strategy<Value = String> {
        prop::collection::vec(any::<char>(), 0..=32).prop_map(|chars| chars.into_iter().collect())
    }

    proptest! {
        #![proptest_config(crate::property_config())]

        #[test]
        fn json_parse_matches_serde(text in short_text()) {
            let score = hallucination_score(&text);
            prop_assert!((0.0..=1.0).contains(&score));
            let issues = check_json(&text, r#"{"type":"object","required":["ok"]}"#);
            match serde_json::from_str::<serde_json::Value>(&text) {
                Err(_) => {
                    prop_assert!(issues.iter().any(|issue| issue.message.contains("not valid JSON")));
                }
                Ok(value) if value.is_object() => {
                    prop_assert!(!issues.iter().any(|issue| issue.message.contains("not valid JSON")));
                    let missing = !value.as_object().unwrap().contains_key("ok");
                    prop_assert_eq!(
                        issues.iter().any(|issue| issue.message.contains("Required key missing")),
                        missing
                    );
                }
                Ok(_) => {
                    prop_assert!(issues
                        .iter()
                        .any(|issue| issue.message.contains("Expected a JSON object")));
                }
            }
        }
    }
}
