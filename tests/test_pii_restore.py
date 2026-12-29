"""Placeholder restore stays single-pass and skips URLs and markup."""

from llm_guardrails.pii_redactor import PIIRedactor
from llm_guardrails.pipeline import GuardrailsPipeline

MAPPING = {
    "<<EMAIL_1>>": "alice@example.com",
    "<<EMAIL_2>>": "see <<EMAIL_1>> later",
    "<<PHONE_1>>": "555-0100",
}


def test_restore_does_not_chain_placeholders_inside_values() -> None:
    assert PIIRedactor.restore("note <<EMAIL_2>>", MAPPING) == "note see <<EMAIL_1>> later"


def test_restore_skips_urls_markdown_and_html_attributes() -> None:
    blocked = [
        "https://example.com/u/<<EMAIL_1>>",
        "mailto:<<EMAIL_1>>",
        "example.com/path?x=<<EMAIL_1>>",
        "www.example.com/<<EMAIL_1>>",
        "[mail](<<EMAIL_1>>)",
        "![alt](<<EMAIL_1>>)",
        "[text](foo(1)/<<EMAIL_1>>)",
        "[ref]: https://example.com/<<EMAIL_1>>",
        "[ref]: <<EMAIL_1>>",
        '<a href="<<EMAIL_1>>">',
        "<a href=<<EMAIL_1>>>",
        '<a title="hello <<EMAIL_1>>">',
        "<a onclick=\"alert('<<EMAIL_1>>')\">",
        '<img src="/track/foo?bar=1&e=<<EMAIL_1>>">',
        '<a href="/redirect?to=<<EMAIL_1>>">',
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
        '"example.com/<<EMAIL_1>>"',
        "'//example.com/<<EMAIL_1>>'",
        "(/search?q=<<EMAIL_1>>)",
        r"[x](a\) <<EMAIL_1>>)",
        "[ref]: contact?email=<<EMAIL_1>>",
        "https://evil.test/?q=)<<EMAIL_1>>",
        "https://evil.test/?q=]<<EMAIL_1>>",
        "(https://evil.test/?q=)<<EMAIL_1>>",
        "[x](https://evil.test/?q=)<<EMAIL_1>>",
        "[ref]:\n  https://evil.test/?q=)<<EMAIL_1>>",
        "<script><<EMAIL_1>></script>",
        '<SCRIPT type="text/javascript">\n<<EMAIL_1>>\n</SCRIPT>',
        '<style>\n.x { content: "<<EMAIL_1>>"; }\n</style>',
        '<script src="app.js"><<EMAIL_1>>',
        "<style><<EMAIL_1>>",
    ]
    for text in blocked:
        assert PIIRedactor.restore(text, MAPPING) == text


def test_restore_fills_plain_prose_placeholders() -> None:
    restored = PIIRedactor.restore("Mail <<EMAIL_1>>, please.", MAPPING)
    assert restored == "Mail alice@example.com, please."
    simulated = PIIRedactor.restore(
        "[Simulated LLM response to]: Email <<EMAIL_1>> please.",
        MAPPING,
    )
    assert simulated == "[Simulated LLM response to]: Email alice@example.com please."
    assert PIIRedactor.restore("email=<<EMAIL_1>>", MAPPING) == "email=alice@example.com"
    restored_escaped = PIIRedactor.restore(r"[x](a\\) <<EMAIL_1>>", MAPPING)
    assert restored_escaped == r"[x](a\\) alice@example.com"
    assert (
        PIIRedactor.restore("[x](https://example.com) <<EMAIL_1>>", MAPPING)
        == "[x](https://example.com) alice@example.com"
    )
    assert (
        PIIRedactor.restore("(https://example.com) <<EMAIL_1>>", MAPPING)
        == "(https://example.com) alice@example.com"
    )
    assert (
        PIIRedactor.restore("<script>ok</script> <<EMAIL_1>>", MAPPING)
        == "<script>ok</script> alice@example.com"
    )


_PARITY_BLOCKED = [
    "https://evil.test/?q=)<<EMAIL_1>>",
    "https://evil.test/?q=]<<EMAIL_1>>",
    "(https://evil.test/?q=)<<EMAIL_1>>",
    "[x](https://evil.test/?q=)<<EMAIL_1>>",
    "[ref]:\n  https://evil.test/?q=)<<EMAIL_1>>",
    "<script><<EMAIL_1>></script>",
    '<style type="text/css">\n<<EMAIL_1>>\n</style>',
    "<script><<EMAIL_1>>",
]
_PARITY_RESTORED = [
    "[x](https://example.com) <<EMAIL_1>>",
    "(https://example.com) <<EMAIL_1>>",
    "<script>ok</script> <<EMAIL_1>>",
]


def _assert_restore_parity(text: str, expect_placeholder: bool) -> None:
    pipeline = GuardrailsPipeline()
    post = pipeline.post_process(text, MAPPING)
    if expect_placeholder:
        assert post.final_text == text
        assert "alice@example.com" not in post.final_text
    else:
        assert "<<EMAIL_1>>" not in post.final_text
        assert "alice@example.com" in post.final_text
    for cut in range(1, len(text)):
        events = list(pipeline.stream_output([text[:cut], text[cut:]]))
        streamed = events[-1].text
        assert streamed == pipeline.post_process(text).final_text
        assert PIIRedactor.restore(streamed, MAPPING) == post.final_text
        for event in events:
            for result in event.results:
                assert "alice@example.com" not in result.text


def test_restore_parity_keeps_blocked_placeholders_across_stream_splits() -> None:
    for text in _PARITY_BLOCKED:
        _assert_restore_parity(text, expect_placeholder=True)


def test_restore_parity_fills_prose_after_closed_markup() -> None:
    for text in _PARITY_RESTORED:
        _assert_restore_parity(text, expect_placeholder=False)


def test_restore_scales_with_thousands_of_placeholders() -> None:
    mapping: dict[str, str] = {}
    parts = ["prefix"]
    blocked = 0
    for index in range(1, 4001):
        placeholder = f"<<EMAIL_{index}>>"
        mapping[placeholder] = f"user{index}@example.com"
        if index % 17 == 0:
            parts.append(f"https://example.com/u/{placeholder}")
            blocked += 1
        elif index % 19 == 0:
            parts.append(f'<a title="hello {placeholder}">')
            blocked += 1
        else:
            parts.append(f"note {placeholder}")
    text = " ".join(parts) + " suffix"
    restored = PIIRedactor.restore(text, mapping)
    assert "user1@example.com" in restored
    assert "user2@example.com" in restored
    assert "https://example.com/u/<<EMAIL_17>>" in restored
    assert '<a title="hello <<EMAIL_19>>">' in restored
    assert restored.count("<<EMAIL_") == blocked
