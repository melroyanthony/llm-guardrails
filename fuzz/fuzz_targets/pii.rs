#![no_main]

use _core::{next_placeholder, pii_restore, redact_text, restore_block_flags};
use libfuzzer_sys::fuzz_target;

fuzz_target!(|data: &[u8]| {
    let text = String::from_utf8_lossy(data);
    let (redacted, mapping) = redact_text(&text, None, None);
    let restored = pii_restore(&redacted, &mapping);
    // Placeholders are `<<LABEL_N>>`. An input that already contains `<<`
    // can collide with one, so the restore contract is only required when
    // the input has none.
    if text.contains("<<") {
        return;
    }

    // Same invariant as the `pii_redactor` property test: a blocked
    // placeholder stays redacted, and an unblocked placeholder restores.
    // `#149` leaves placeholders unrestored inside URLs, Markdown, and
    // HTML attributes. Unblocked prose, including `<::` and
    // `<alice@example.com`, still has to round-trip exactly.
    // `expected` is the full oracle: prose stays, unblocked placeholders
    // restore, and blocked placeholders stay. `assert_eq!(restored, expected)`
    // checks that output without slicing `restored` at byte offsets.
    let flags = restore_block_flags(&redacted);
    let mut cursor = 0;
    let mut expected = String::new();
    let mut flag_index = 0;
    let mut blocked_any = false;
    while let Some((start, end)) = next_placeholder(&redacted, cursor) {
        expected.push_str(&redacted[cursor..start]);
        let placeholder = &redacted[start..end];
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
    expected.push_str(&redacted[cursor..]);
    assert_eq!(restored, expected);
    // When every mapped placeholder was free to restore, the reply must
    // match the input. A blocked placeholder is the only allowed difference.
    if !blocked_any {
        assert_eq!(restored, text.as_ref());
    }
});
