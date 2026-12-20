#![no_main]

use _core::validate_output;
use libfuzzer_sys::fuzz_target;

fuzz_target!(|data: &[u8]| {
    let text = String::from_utf8_lossy(data);
    let (is_valid, issues, score) = validate_output(&text, None, None, true, 0.6, None, None);
    assert!((0.0..=1.0).contains(&score));
    let has_error = issues.iter().any(|issue| issue.severity == "error");
    assert_eq!(is_valid, !has_error);
});
