"""Placeholder restore stays single-pass and skips URLs and markup."""

from llm_guardrails.pii_redactor import PIIRedactor

MAPPING = {
    "<<EMAIL_1>>": "alice@example.com",
    "<<EMAIL_2>>": "see <<EMAIL_1>> later",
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
        '<a href="<<EMAIL_1>>">',
        "<a href=<<EMAIL_1>>>",
    ]
    for text in blocked:
        assert PIIRedactor.restore(text, MAPPING) == text


def test_restore_fills_plain_prose_placeholders() -> None:
    restored = PIIRedactor.restore("Mail <<EMAIL_1>>, please.", MAPPING)
    assert restored == "Mail alice@example.com, please."
