"""Deduped placeholders, conversation scope, and extra PII coverage."""

import pytest

from llm_guardrails.guards import GuardContext, PiiGuard
from llm_guardrails.pii_redactor import PIIRedactor


def _digits(seed: int, width: int) -> str:
    return f"{seed:0{width}d}"[-width:]


def _irish_iban() -> str:
    bank = "AIBK"
    sort = _digits(93_1152, 6)
    account = _digits(12_345_678, 8)
    bban = f"{bank}{sort}{account}"
    rearranged = f"{bban}IE00"
    numeric = "".join(str(ord(ch) - 55) if ch.isalpha() else ch for ch in rearranged)
    check = 98 - (int(numeric) % 97)
    return f"IE{check:02d}{bban}"


def test_repeated_email_reuses_one_placeholder() -> None:
    email = "alice@example.com"
    redacted, mapping = PIIRedactor().redact(f"Mail {email} then {email}.")
    assert redacted == "Mail <<EMAIL_1>> then <<EMAIL_1>>."
    assert mapping == {"<<EMAIL_1>>": email}


def test_conversation_reuses_placeholder_across_turns() -> None:
    email = "alice@example.com"
    guard = PiiGuard()
    context = GuardContext()
    first = guard.check(f"Mail {email}.", context=context)
    second = guard.check(f"Again {email}.", context=context)
    assert first.text == "Mail <<EMAIL_1>>."
    assert second.text == "Again <<EMAIL_1>>."
    assert context.pii_mapping == {"<<EMAIL_1>>": email}


def test_new_value_continues_conversation_counter() -> None:
    guard = PiiGuard()
    context = GuardContext()
    guard.check("Mail alice@example.com.", context=context)
    second = guard.check("Mail bob@example.org.", context=context)
    assert second.text == "Mail <<EMAIL_2>>."
    assert context.pii_mapping["<<EMAIL_1>>"] == "alice@example.com"
    assert context.pii_mapping["<<EMAIL_2>>"] == "bob@example.org"


def test_separate_contexts_do_not_share_placeholders() -> None:
    email = "alice@example.com"
    guard = PiiGuard()
    left = GuardContext()
    right = GuardContext()
    guard.check(f"Mail {email}.", context=left)
    other = guard.check("Mail bob@example.org.", context=right)
    again = guard.check(f"Mail {email}.", context=right)
    assert other.text == "Mail <<EMAIL_1>>."
    assert again.text == "Mail <<EMAIL_2>>."
    assert left.pii_mapping == {"<<EMAIL_1>>": email}
    assert right.pii_mapping["<<EMAIL_1>>"] == "bob@example.org"


def test_ml_path_reuses_placeholder_across_turns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("llm_guardrails.pii_ml.load_stage", lambda path: _EmptyStage())
    guard = PiiGuard(use_ml=True, model_path="preseeded")
    context = GuardContext()
    email = "alice@example.com"
    first = guard.check(f"Mail {email}.", context=context)
    second = guard.check(f"Again {email} and {email}.", context=context)
    assert first.text == "Mail <<EMAIL_1>>."
    assert second.text == "Again <<EMAIL_1>> and <<EMAIL_1>>."


class _EmptyStage:
    def person_spans(self, text: str) -> list[tuple[int, int, str]]:
        del text
        return []


def test_irish_and_uk_phones_are_redacted() -> None:
    irish = "+353 " + "85 " + _digits(1234567, 7)
    uk = "+44 " + "7700 " + _digits(900123, 6)
    redactor = PIIRedactor()
    irish_text, irish_map = redactor.redact(f"Call {irish} please.")
    uk_text, uk_map = redactor.redact(f"Call {uk} please.")
    assert irish not in irish_text
    assert uk not in uk_text
    assert any(label.startswith("<<PHONE_") for label in irish_map)
    assert any(label.startswith("<<PHONE_") for label in uk_map)


def test_irish_iban_requires_mod97() -> None:
    valid = _irish_iban()
    invalid = f"{valid[:2]}00{valid[4:]}"
    if invalid == valid:
        invalid = f"{valid[:2]}01{valid[4:]}"
    redactor = PIIRedactor()
    kept, kept_map = redactor.redact(f"Account {invalid}.")
    redacted, mapping = redactor.redact(f"Account {valid}.")
    assert kept == f"Account {invalid}."
    assert kept_map == {}
    assert valid not in redacted
    assert mapping["<<IBAN_1>>"] == valid


def _spaced_iban(compact: str) -> str:
    return " ".join(compact[index : index + 4] for index in range(0, len(compact), 4))


def test_spaced_irish_iban_requires_mod97() -> None:
    valid = _spaced_iban(_irish_iban())
    compact_invalid = _irish_iban()
    compact_invalid = f"{compact_invalid[:2]}00{compact_invalid[4:]}"
    if compact_invalid == _irish_iban():
        compact_invalid = f"{compact_invalid[:2]}01{compact_invalid[4:]}"
    invalid = _spaced_iban(compact_invalid)
    redactor = PIIRedactor()
    kept, kept_map = redactor.redact(f"Account {invalid}.")
    redacted, mapping = redactor.redact(f"Account {valid}.")
    assert kept == f"Account {invalid}."
    assert kept_map == {}
    assert valid not in redacted
    assert mapping["<<IBAN_1>>"] == valid


def test_ipv4_after_a_label_colon_is_redacted() -> None:
    address = "192.0.2." + _digits(1, 1)
    redactor = PIIRedactor()
    for prefix in ("host", "ip"):
        text = f"{prefix}:{address}"
        redacted, mapping = redactor.redact(text)
        assert address not in redacted
        assert mapping["<<IP_ADDRESS_1>>"] == address
        assert redactor.restore(redacted, mapping) == text


def test_ipv4_mapped_and_compatible_ipv6_are_one_address() -> None:
    redactor = PIIRedactor()
    for address in ("::ffff:192.0.2." + _digits(1, 1), "::192.0.2." + _digits(1, 1)):
        redacted, mapping = redactor.redact(f"Host {address} is up.")
        assert redacted == "Host <<IP_ADDRESS_1>> is up."
        assert mapping["<<IP_ADDRESS_1>>"] == address
        assert redactor.restore(redacted, mapping) == f"Host {address} is up."


def test_ipv6_is_redacted() -> None:
    address = "2001:db8::" + hex(1)[2:]
    redacted, mapping = PIIRedactor().redact(f"Host {address} is up.")
    assert address not in redacted
    assert mapping["<<IP_ADDRESS_1>>"] == address


def test_compressed_ipv6_loopback_and_link_local_are_redacted() -> None:
    redactor = PIIRedactor()
    loopback, loopback_map = redactor.redact("Host ::1 is up.")
    link, link_map = redactor.redact("Link fe80:: ready.")
    assert loopback == "Host <<IP_ADDRESS_1>> is up."
    assert loopback_map["<<IP_ADDRESS_1>>"] == "::1"
    assert link == "Link <<IP_ADDRESS_1>> ready."
    assert link_map["<<IP_ADDRESS_1>>"] == "fe80::"


def test_ipv6_rejects_clock_times_and_embedded_tokens() -> None:
    redactor = PIIRedactor()
    clock, clock_map = redactor.redact("Meet at 12:34:56.")
    embedded, embedded_map = redactor.redact("Token foo::1bar stays.")
    assert clock == "Meet at 12:34:56."
    assert clock_map == {}
    assert embedded == "Token foo::1bar stays."
    assert embedded_map == {}


def test_dashless_ssn_needs_context() -> None:
    digits = _digits(123456789, 9)
    redactor = PIIRedactor()
    bare, bare_map = redactor.redact(f"Order {digits} shipped.")
    named, named_map = redactor.redact(f"SSN {digits} on file.")
    assert bare == f"Order {digits} shipped."
    assert bare_map == {}
    assert digits not in named
    assert named_map["<<SSN_1>>"] == digits


def test_unicode_name_needs_context() -> None:
    name = "José García"
    redactor = PIIRedactor()
    bare, bare_map = redactor.redact(f"{name} called.")
    named, named_map = redactor.redact(f"My name is {name}.")
    assert bare == f"{name} called."
    assert bare_map == {}
    assert name not in named
    assert named_map["<<NAME_1>>"] == name


def test_unicode_honorific_without_period_is_name_context() -> None:
    name = "Dr Álvarez"
    redacted, mapping = PIIRedactor().redact(f"{name} called.")
    assert name not in redacted
    assert mapping["<<NAME_1>>"] == name


def test_unix_timestamp_is_not_a_phone() -> None:
    stamp = "1" + _digits(710_000_000, 9)
    zero = "0" + _digits(555_123_456, 9)
    redactor = PIIRedactor()
    for value in (stamp, zero):
        redacted, mapping = redactor.redact(f"Seen at {value}.")
        assert redacted == f"Seen at {value}."
        assert mapping == {}


def test_lowercase_irish_iban_is_redacted() -> None:
    valid = _irish_iban().lower()
    redacted, mapping = PIIRedactor().redact(f"Account {valid}.")
    assert valid not in redacted
    assert mapping["<<IBAN_1>>"] == valid


def test_irish_phone_accepts_optional_trunk_zero() -> None:
    phone = "+353 (0)85 " + _digits(1234567, 7)
    redacted, mapping = PIIRedactor().redact(f"Call {phone} please.")
    assert phone not in redacted
    assert any(label.startswith("<<PHONE_") for label in mapping)


def test_literal_placeholder_does_not_collide_with_a_new_email() -> None:
    text = "alice@example.com <<EMAIL_1>>"
    redacted, mapping = PIIRedactor().redact(text)
    assert redacted == "<<EMAIL_2>> <<EMAIL_1>>"
    assert mapping == {"<<EMAIL_2>>": "alice@example.com"}
    assert PIIRedactor.restore(redacted, mapping) == text


def test_nested_opener_reserves_the_inner_placeholder() -> None:
    text = "alice@example.com <<foo <<EMAIL_1>>"
    redacted, mapping = PIIRedactor().redact(text)
    assert redacted == "<<EMAIL_2>> <<foo <<EMAIL_1>>"
    assert mapping == {"<<EMAIL_2>>": "alice@example.com"}
    assert PIIRedactor.restore(redacted, mapping) == text


def test_fuzz_crash_input_round_trips() -> None:
    text = "<<2@\ufffd//1::"
    redacted, mapping = PIIRedactor().redact(text)
    assert "<<IP_ADDRESS_1>>" in redacted
    assert PIIRedactor.restore(redacted, mapping) == text


def test_stray_opener_and_later_closer_do_not_hide_a_placeholder() -> None:
    from llm_guardrails.pii_redactor import _literal_placeholders

    text = "alice@example.com <<hello world>> <<EMAIL_1>>"
    redacted, mapping = PIIRedactor().redact(text)
    assert redacted == "<<EMAIL_2>> <<hello world>> <<EMAIL_1>>"
    assert mapping == {"<<EMAIL_2>>": "alice@example.com"}
    assert PIIRedactor.restore(redacted, mapping) == text
    assert _literal_placeholders(text) == {"<<EMAIL_1>>"}
    assert _literal_placeholders("<<EMAIL_+1>>") == set()


def test_stray_double_bracket_keeps_html_attribute_blocking() -> None:
    mapping = {"<<EMAIL_1>>": "alice@example.com"}
    blocked = [
        '<<a href="<<EMAIL_1>>">',
        '<<<img src="<<EMAIL_1>>">',
        "<<a=<<EMAIL_1>>",
        "<a href=<<EMAIL_1>>>",
    ]
    for text in blocked:
        assert PIIRedactor.restore(text, mapping) == text
    assert PIIRedactor.restore("keep <<EMAIL_1", mapping) == "keep <<EMAIL_1"


def test_literal_placeholder_scan_stops_on_a_stray_opener() -> None:
    from llm_guardrails.pii_redactor import _literal_placeholders, _placeholder_end_at

    stray = "<<a " * 32 + ">> <<EMAIL_1>>"
    assert _placeholder_end_at(stray, 0) is None
    assert _literal_placeholders(stray) == {"<<EMAIL_1>>"}
    redacted, mapping = PIIRedactor().redact("alice@example.com " + stray)
    assert mapping == {"<<EMAIL_2>>": "alice@example.com"}
    assert "<<EMAIL_1>>" in redacted
    assert PIIRedactor.restore(redacted, mapping) == "alice@example.com " + stray


def test_ml_path_literal_placeholder_does_not_collide(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("llm_guardrails.pii_ml.load_stage", lambda path: _EmptyStage())
    text = "alice@example.com <<EMAIL_1>>"
    redacted, mapping = PIIRedactor(use_ml=True, model_path="preseeded").redact(text)
    assert redacted == "<<EMAIL_2>> <<EMAIL_1>>"
    assert mapping == {"<<EMAIL_2>>": "alice@example.com"}
    assert PIIRedactor.restore(redacted, mapping) == text


def test_placeholder_index_rejects_unicode_digits() -> None:
    from llm_guardrails.pii_redactor import _placeholder_index

    assert _placeholder_index("<<EMAIL_²>>") is None
    assert _placeholder_index("<<EMAIL_+1>>") is None
    assert _placeholder_index("<<EMAIL_2>>") == ("EMAIL", 2)


def test_ml_path_reuses_ner_name_across_turns(monkeypatch: pytest.MonkeyPatch) -> None:
    name = "Ada Lovelace"

    class _NameStage:
        def person_spans(self, text: str) -> list[tuple[int, int, str]]:
            spans: list[tuple[int, int, str]] = []
            start = 0
            while True:
                found = text.find(name, start)
                if found < 0:
                    return spans
                spans.append((found, found + len(name), name))
                start = found + len(name)

    monkeypatch.setattr("llm_guardrails.pii_ml.load_stage", lambda path: _NameStage())
    guard = PiiGuard(use_ml=True, model_path="preseeded")
    context = GuardContext()
    first = guard.check(f"Guest {name} arrived.", context=context)
    second = guard.check(f"Again {name}.", context=context)
    assert first.text == "Guest <<NAME_1>> arrived."
    assert second.text == "Again <<NAME_1>>."
    assert context.pii_mapping == {"<<NAME_1>>": name}


def test_angle_prefixed_pii_round_trips() -> None:
    redactor = PIIRedactor()
    for text in ("<::", "::", "foo::bar", "<alice@example.com", "<555-123-4567"):
        redacted, mapping = redactor.redact(text)
        assert redactor.restore(redacted, mapping) == text
