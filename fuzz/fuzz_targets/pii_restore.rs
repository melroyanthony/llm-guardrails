#![no_main]

use std::collections::HashMap;

use _core::pii_restore;
use libfuzzer_sys::fuzz_target;

fuzz_target!(|data: &[u8]| {
    let text = String::from_utf8_lossy(data);
    let unchanged = pii_restore(&text, &HashMap::new());
    assert_eq!(unchanged, text.as_ref());
});
