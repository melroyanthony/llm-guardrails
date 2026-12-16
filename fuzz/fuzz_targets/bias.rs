#![no_main]

use _core::bias_score;
use libfuzzer_sys::fuzz_target;

fuzz_target!(|data: &[u8]| {
    let text = String::from_utf8_lossy(data);
    let (score, _flags) = bias_score(&text);
    assert!((0.0..=1.0).contains(&score));
});
