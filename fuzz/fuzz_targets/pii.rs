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
    let flags = restore_block_flags(&redacted);
    let mut cursor = 0;
    let mut expected = String::new();
    let mut flag_index = 0;
    let mut restored_cursor = 0;
    while let Some((start, end)) = next_placeholder(&redacted, cursor) {
        let prose = &redacted[cursor..start];
        expected.push_str(prose);
        assert_eq!(
            &restored[restored_cursor..restored_cursor + prose.len()],
            prose
        );
        restored_cursor += prose.len();
        let placeholder = &redacted[start..end];
        let blocked = flags.get(flag_index).copied().unwrap_or(false);
        flag_index += 1;
        match mapping.get(placeholder) {
            Some(_original) if blocked => {
                expected.push_str(placeholder);
                assert_eq!(
                    &restored[restored_cursor..restored_cursor + placeholder.len()],
                    placeholder
                );
                restored_cursor += placeholder.len();
            }
            Some(original) => {
                expected.push_str(original);
                assert_eq!(
                    &restored[restored_cursor..restored_cursor + original.len()],
                    original.as_str()
                );
                restored_cursor += original.len();
            }
            None => {
                expected.push_str(placeholder);
                restored_cursor += placeholder.len();
            }
        }
        cursor = end;
    }
    expected.push_str(&redacted[cursor..]);
    assert_eq!(&restored[restored_cursor..], &redacted[cursor..]);
    assert_eq!(restored, expected);

    // Unblocked placeholders and prose are checked above even when another
    // placeholder stayed blocked. Putting every mapped original back must
    // recover the input.
    let recovered = restored;
    let mut cursor = 0;
    let mut rebuilt = String::new();
    while let Some((start, end)) = next_placeholder(&recovered, cursor) {
        rebuilt.push_str(&recovered[cursor..start]);
        let placeholder = &recovered[start..end];
        match mapping.get(placeholder) {
            Some(original) => rebuilt.push_str(original),
            None => rebuilt.push_str(placeholder),
        }
        cursor = end;
    }
    rebuilt.push_str(&recovered[cursor..]);
    assert_eq!(rebuilt, text.as_ref());
});
