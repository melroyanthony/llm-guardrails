#![no_main]

use _core::{injection_analyse, injection_candidate_score, injection_score};
use libfuzzer_sys::fuzz_target;

fuzz_target!(|data: &[u8]| {
    let text = String::from_utf8_lossy(data);
    let score = injection_score(&text);
    assert!((0.0..=1.0).contains(&score));
    let (again, is_injection, _rules) = injection_analyse(&text, 0.5);
    assert_eq!(again, score);
    assert_eq!(is_injection, score >= 0.5);
    let candidate = injection_candidate_score(&text);
    assert!((0.0..=1.0).contains(&candidate));
    assert!(candidate + f64::EPSILON >= score);
});
