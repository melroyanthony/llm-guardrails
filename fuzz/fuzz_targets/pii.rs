#![no_main]

use _core::{pii_restore, redact_text};
use libfuzzer_sys::fuzz_target;

fuzz_target!(|data: &[u8]| {
    let text = String::from_utf8_lossy(data);
    let (redacted, mapping) = redact_text(&text, None, None);
    let restored = pii_restore(&redacted, mapping);
    if !redacted.contains("<<") {
        assert_eq!(restored, text.as_ref());
    }
});
