"""Secret scanning and opt-in output redaction."""

from __future__ import annotations

import pytest

from llm_guardrails.guards import GuardRegistry
from llm_guardrails.pipeline import GuardrailsPipeline
from llm_guardrails.secrets import redact_secrets, scan_secrets

AWS_KEY = "AKIA" + "IOSFODNN7EXAMPLE"
GITHUB_TOKEN = "ghp_" + ("a" * 36)
JWT = ".".join(("eyJ" + "hbGciOiJIUzI1NiJ9", "eyJ" + "zdWIiOiIxMjM0NTY3ODkwIn0", "signature"))


def test_structured_secrets_are_detected():
    text = " ".join(
        [
            AWS_KEY,
            GITHUB_TOKEN,
            JWT,
            "sk-" + "abcdefghijklmnopqrstuvwxyz",
            "sk-ant-" + "abcdefghijklmnopqrstuvwxyz",
            "xai-" + "abcdefghijklmnopqrstuvwxyz",
            "sk_live_" + "abcdefghijklmnopqrstuv",
            "xoxb-" + "1234567890-abcdef",
            "-----BEGIN " + "PRIVATE KEY-----\nabc\n-----END " + "PRIVATE KEY-----",
        ]
    )
    labels = {label for _start, _end, label, _matched in scan_secrets(text)}
    assert labels >= {
        "AWS_KEY",
        "GITHUB_TOKEN",
        "JWT",
        "OPENAI_KEY",
        "ANTHROPIC_KEY",
        "XAI_KEY",
        "STRIPE_KEY",
        "SLACK_TOKEN",
        "PRIVATE_KEY",
    }


def test_false_positive_traps_are_not_secrets():
    traps = [
        "550e8400-e29b-41d4-a716-446655440000",
        "356a192b7913b04c54574d18c28d46e6395428ab",
        "Please summarise the quarterly report.",
        "aGVsbG8gd29ybGQhISEh",
        'api_key = "aaaaaaaaaaaaaaaaaaaa"',
    ]
    assert all(scan_secrets(trap) == [] for trap in traps)


def test_default_pipeline_restores_placeholders_and_leaves_secrets():
    pipeline = GuardrailsPipeline()
    pre = pipeline.pre_process("Email alice@example.com")
    post = pipeline.post_process(f"{pre.sanitised_text} {AWS_KEY}", pre.pii_mapping)
    assert "alice@example.com" in post.final_text
    assert AWS_KEY in post.final_text
    assert "output_redact" not in pipeline.registry.names()


def test_output_redaction_removes_secrets_and_still_restores_placeholders():
    pipeline = GuardrailsPipeline(redact_output=True)
    pre = pipeline.pre_process("Email alice@example.com")
    post = pipeline.post_process(f"{pre.sanitised_text} {AWS_KEY}", pre.pii_mapping)
    assert "alice@example.com" in post.final_text
    assert AWS_KEY not in post.final_text
    assert "<<OUTPUT_AWS_KEY_1>>" in post.final_text
    assert pipeline.registry.names()[-2:] == ["output_redact", "pii_restore"]


def test_output_redaction_redacts_leaked_email_before_restore():
    pipeline = GuardrailsPipeline(redact_output=True)
    pre = pipeline.pre_process("Email alice@example.com")
    post = pipeline.post_process(
        f"{pre.sanitised_text} also bob@example.com",
        pre.pii_mapping,
    )
    assert post.final_text.count("alice@example.com") == 1
    assert "bob@example.com" not in post.final_text
    assert "<<OUTPUT_EMAIL_1>>" in post.final_text


def test_redact_output_rejects_a_non_bool_and_a_custom_registry():
    with pytest.raises(TypeError, match="redact_output"):
        GuardrailsPipeline(redact_output=1)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="redact_output"):
        GuardRegistry.builtins(redact_output="yes")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="redact_output"):
        GuardrailsPipeline(redact_output=True, registry=GuardRegistry())


def test_secret_spans_use_character_indices_after_multibyte_text():
    text = f"🙂 café {AWS_KEY}"
    spans = scan_secrets(text)
    assert spans
    for start, end, _label, matched in spans:
        assert text[start:end] == matched


def test_output_redaction_honors_pii_allow_and_deny_entities():
    allowed = GuardrailsPipeline(redact_output=True, pii_allow_entities=["PHONE"])
    allowed_post = allowed.post_process("Call 555-123-4567 or bob@example.com")
    assert "555-123-4567" not in allowed_post.final_text
    assert "bob@example.com" in allowed_post.final_text

    denied = GuardrailsPipeline(redact_output=True, pii_deny_entities=["EMAIL"])
    denied_post = denied.post_process("Call 555-123-4567 or bob@example.com")
    assert "bob@example.com" in denied_post.final_text
    assert "555-123-4567" not in denied_post.final_text


def test_output_redaction_keeps_a_slack_token_ahead_of_phone_matching():
    token = "xoxb-" + "1234567890-" + "abcdef"
    pipeline = GuardrailsPipeline(redact_output=True)
    post = pipeline.post_process(f"token {token}")
    assert token not in post.final_text
    assert "1234567890" not in post.final_text
    assert "abcdef" not in post.final_text
    assert "<<OUTPUT_SLACK_TOKEN_1>>" in post.final_text


def test_redact_secrets_replaces_the_aws_key():
    redacted, mapping = redact_secrets(f"key {AWS_KEY}")
    assert AWS_KEY not in redacted
    assert mapping["<<AWS_KEY_1>>"] == AWS_KEY


GOOGLE_KEY = "AIza" + ("A" * 35)
GITLAB_TOKEN = "glpat-" + ("b" * 20)
HF_TOKEN = "hf_" + ("c" * 34)
NPM_TOKEN = "npm_" + ("d" * 36)
PGP_BLOCK = (
    "-----BEGIN "
    + "PGP PRIVATE KEY BLOCK-----\n"
    + ("A" * 40)
    + "\n-----END "
    + "PGP PRIVATE KEY BLOCK-----"
)
PASSWORD_VALUE = "hunt" + "er2!"
AWS_SECRET = "A" * 40
AZURE_KEY = ("A" * 86) + "=="
SHA1 = "356a192b7913b04c54574d18c28d46e6395428ab"
BASE64 = "aGVsbG8gd29ybGQhISEh"


def test_new_secret_formats_are_detected_and_prose_is_not():
    positives = {
        "GOOGLE_KEY": GOOGLE_KEY,
        "GITLAB_TOKEN": GITLAB_TOKEN,
        "HUGGINGFACE_TOKEN": HF_TOKEN,
        "NPM_TOKEN": NPM_TOKEN,
        "PRIVATE_KEY": PGP_BLOCK,
        "SECRET": f"password={PASSWORD_VALUE}",
        "AWS_SECRET": f"aws_secret_access_key={AWS_SECRET}",
        "AZURE_KEY": f"AccountKey={AZURE_KEY}",
    }
    google_dash = "AIza" + ("A" * 34) + "-"
    gitlab_dash = "glpat-" + ("b" * 19) + "-"
    aws_slash = ("A" * 39) + "/"
    aws_plus = ("A" * 39) + "+"
    for label, text in {
        "GOOGLE_KEY": google_dash + " ",
        "GITLAB_TOKEN": gitlab_dash,
        "AWS_SECRET": f"aws_secret_access_key={aws_slash}",
        "AWS_SECRET_PLUS": f'"SecretAccessKey": "{aws_plus}"',
        "AWS_SECRET_YAML": f"'aws_secret_access_key': '{AWS_SECRET}'",
        "SECRET_EQ": "password=abc123",
        "SECRET_PWD": "pwd=hunter2",
        "SECRET_JSON": '"password": "x1"',
        "SECRET_YAML": "db:\n  password: " + ("hunt" + "er2") + "\n  user: app",
        "SECRET_CRLF": "password: " + ("hunt" + "er2") + "\r\n",
        "SECRET_COMMENT": "password: " + ("hunt" + "er2") + "  # prod",
        "SECRET_PWD_COMMENT": "pwd=" + ("hunt" + "er2") + " # x",
        "SECRET_QUOTED_HASH": 'password: "' + ("ab #" + " cd") + '"',
    }.items():
        labels = {found for _start, _end, found, _matched in scan_secrets(text)}
        expect = "AWS_SECRET" if label.startswith("AWS_SECRET") else label
        if label.startswith("SECRET"):
            expect = "SECRET"
        assert expect in labels, text
    for label, text in positives.items():
        labels = {found for _start, _end, found, _matched in scan_secrets(text)}
        assert label in labels, text
    redacted, _mapping = redact_secrets(f"password={PASSWORD_VALUE}")
    assert redacted == "password=<<SECRET_1>>"
    comment_value = "hunt" + "er2"
    comment_text = "password: " + comment_value + "  # prod"
    comment_redacted, comment_mapping = redact_secrets(comment_text)
    assert comment_redacted == "password: <<SECRET_1>>  # prod"
    assert comment_mapping["<<SECRET_1>>"] == comment_value
    eq_comment = "pwd=" + comment_value + " # x"
    eq_redacted, eq_mapping = redact_secrets(eq_comment)
    assert eq_redacted == "pwd=<<SECRET_1>> # x"
    assert eq_mapping["<<SECRET_1>>"] == comment_value
    quoted_hash = "ab #" + " cd"
    quoted_text = 'password: "' + quoted_hash + '"'
    quoted_redacted, quoted_mapping = redact_secrets(quoted_text)
    assert quoted_redacted == 'password: "<<SECRET_1>>"'
    assert quoted_mapping["<<SECRET_1>>"] == quoted_hash
    assert "# cd" not in quoted_redacted
    for trap in [
        "reset your password",
        "password: please choose one",
        AWS_SECRET,
        AZURE_KEY,
        "AIza" + ("A" * 34),
        f"{SHA1} {BASE64}",
    ]:
        assert scan_secrets(trap) == [], trap
    mixed = f"{GOOGLE_KEY} {SHA1} {BASE64}"
    labels = {found for _start, _end, found, _matched in scan_secrets(mixed)}
    assert labels == {"GOOGLE_KEY"}


def _secret_chunks_match_post_process(text: str, raw: str) -> None:
    pipeline = GuardrailsPipeline(redact_output=True)
    expected = pipeline.post_process(text).final_text
    assert raw not in expected
    for cut in range(1, len(text)):
        events = list(pipeline.stream_output([text[:cut], text[cut:]]))
        assert events[-1].text == expected
        for event in events:
            assert raw not in event.text
            for result in event.results:
                assert raw not in result.text


def test_new_secret_formats_match_post_process_at_every_split():
    cases = [
        (f"key {GOOGLE_KEY}", GOOGLE_KEY),
        (f"key {GITLAB_TOKEN}", GITLAB_TOKEN),
        (f"key {HF_TOKEN}", HF_TOKEN),
        (f"key {NPM_TOKEN}", NPM_TOKEN),
        (PGP_BLOCK, "BEGIN PGP PRIVATE KEY BLOCK"),
        (f"password={PASSWORD_VALUE}", PASSWORD_VALUE),
        ("password=abc123", "abc123"),
        ("pwd=hunter2", "hunter2"),
        ('"password": "x1"', "x1"),
        ("db:\n  password: " + ("hunt" + "er2") + "\n  user: app", "hunt" + "er2"),
        ("password: " + ("hunt" + "er2") + "\r\n", "hunt" + "er2"),
        ("password: " + ("hunt" + "er2") + "  # prod", "hunt" + "er2"),
        ("pwd=" + ("hunt" + "er2") + " # x", "hunt" + "er2"),
        ('password: "' + ("ab #" + " cd") + '"', "ab #" + " cd"),
        (f"AWS_SECRET_ACCESS_KEY={AWS_SECRET}", AWS_SECRET),
        (f'"SecretAccessKey": "{AWS_SECRET}"', AWS_SECRET),
        (f"'aws_secret_access_key': '{AWS_SECRET}'", AWS_SECRET),
        (f"DefaultEndpointsProtocol=https;AccountKey={AZURE_KEY}", AZURE_KEY),
        ("AIza" + ("A" * 34) + "- ", "AIza" + ("A" * 34) + "-"),
        ("glpat-" + ("b" * 19) + "-", "glpat-" + ("b" * 19) + "-"),
    ]
    for text, raw in cases:
        _secret_chunks_match_post_process(text, raw)
