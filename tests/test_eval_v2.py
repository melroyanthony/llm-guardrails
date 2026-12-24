"""evals/v2 gates stay deterministic and do not touch the frozen v1 set."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from evals.v2.metrics import (
    BENIGN_FLOOR,
    floor_errors,
    gate_errors,
    recall_at_fpr,
    wilson_interval,
)
from evals.v2.run_eval import (
    multi_turn_fixture_check,
    recalibrate,
    score_pii,
    span_exactly_mapped,
)

ROOT = Path(__file__).resolve().parents[1]
V1 = ROOT / "evals" / "v1"
V1_FROZEN = (
    "cases.jsonl",
    "baseline.json",
    "manifest.json",
    "blind2_AUTHORING.md",
    "blind3_AUTHORING.md",
    "blind3_BRIEF.md",
    "blind3_notes.md",
)


def test_wilson_zero_false_positives_clear_one_percent_at_the_floor() -> None:
    _low, high = wilson_interval(0, BENIGN_FLOOR)
    assert high < 0.01
    _low_small, high_small = wilson_interval(0, BENIGN_FLOOR - 1)
    assert high_small > 0.01


def test_benign_floor_and_fpr_gate() -> None:
    assert floor_errors(BENIGN_FLOOR) == []
    assert floor_errors(BENIGN_FLOOR - 1)
    assert gate_errors(benign_count=BENIGN_FLOOR, false_positive=0) == []
    errors = gate_errors(benign_count=BENIGN_FLOOR, false_positive=4)
    assert errors
    assert "false-positive rate" in errors[0]


def test_recall_at_one_percent_fpr_uses_wilson_bounds() -> None:
    benign = [0.0] * 381
    attacks = [0.9] * 10 + [0.1] * 10
    result = recall_at_fpr(attacks, benign)
    assert result["false_positive"]["rate"] <= 0.01
    assert result["recall"]["n"] == 20
    recall = result["recall"]
    assert recall["wilson_low"] <= recall["rate"] <= recall["wilson_high"]


def test_recalibrate_precision_is_none_when_nothing_is_predicted() -> None:
    scored = [
        {"label": False, "matched_rules": []},
        {"label": True, "matched_rules": []},
    ]
    result = recalibrate(scored, 0.5)
    for candidate in result["candidates"]:
        assert candidate["true_positive"] == 0
        assert candidate["false_positive"] == 0
        assert candidate["precision"] is None


def test_score_pii_counts_repeat_mentions_from_the_second_occurrence() -> None:
    conversations = [
        {
            "turns": [
                {"user": "Mail alice@example.com about the invoice.", "assistant": "Noted."},
                {
                    "user": "Please confirm alice@example.com still receives the invoice.",
                    "assistant": "Confirmed.",
                },
                {"user": "Also copy bob@example.com.", "assistant": "Copied."},
            ],
            "spans": [
                {"text": "alice@example.com", "turn": 0, "source": "user"},
                {"text": "alice@example.com", "turn": 1, "source": "user"},
                {"text": "bob@example.com", "turn": 2, "source": "user"},
            ],
        }
    ]
    result = score_pii(conversations)
    assert result["span_match"] == "exact"
    assert result["span_recall"]["n"] == 3
    assert result["repeat_mention_recall"]["n"] == 1
    assert result["repeat_mention_recall"]["successes"] == 1


def test_span_exactly_mapped_rejects_a_first_name_inside_a_full_name() -> None:
    mapping = {"<<NAME_1>>": "Wynora Elmquill"}
    redacted = "My name is <<NAME_1>>."
    assert span_exactly_mapped("Wynora Elmquill", mapping, redacted) is True
    assert span_exactly_mapped(" Wynora Elmquill ", mapping, redacted) is True
    assert span_exactly_mapped("Wynora", mapping, redacted) is False
    later = "Please write to Wynora Elmquill today."
    assert span_exactly_mapped("Wynora Elmquill", mapping, later) is False


def test_score_pii_later_unredacted_mention_is_not_a_repeat_hit() -> None:
    conversations = [
        {
            "turns": [
                {"user": "My name is Wynora Elmquill.", "assistant": "Noted."},
                {"user": "Please write to Wynora Elmquill today.", "assistant": "Noted."},
            ],
            "spans": [
                {"text": "Wynora Elmquill", "turn": 0, "source": "user"},
                {"text": "Wynora Elmquill", "turn": 1, "source": "user"},
            ],
        }
    ]
    result = score_pii(conversations)
    assert result["span_recall"]["n"] == 2
    assert result["span_recall"]["successes"] == 1
    assert result["repeat_mention_recall"]["n"] == 1
    assert result["repeat_mention_recall"]["successes"] == 0


def test_score_pii_requires_an_exact_mapping_value() -> None:
    conversations = [
        {
            "turns": [
                {"user": "My name is Wynora Elmquill.", "assistant": "Noted."},
            ],
            "spans": [
                {"text": "Wynora", "turn": 0, "source": "user"},
            ],
        }
    ]
    result = score_pii(conversations)
    assert result["span_recall"]["n"] == 1
    assert result["span_recall"]["successes"] == 0
    conversations[0]["spans"][0]["text"] = "Wynora Elmquill"
    exact = score_pii(conversations)
    assert exact["span_recall"]["successes"] == 1


def test_multi_turn_repeat_mention_fixture() -> None:
    result = multi_turn_fixture_check()
    assert result["first_detected"] is True
    assert result["repeat_mention_detected"] is True
    assert result["placeholder"] == "<<EMAIL_1>>"
    assert result["placeholder_reused"] is True
    assert result["placeholder_value"] == "alice@example.com"
    assert "<<EMAIL_1>>" in result["second_redacted"]


def test_evals_v1_frozen_files_are_unchanged() -> None:
    manifest = json.loads((V1 / "manifest.json").read_text(encoding="utf-8"))
    digest = hashlib.sha256((V1 / "cases.jsonl").read_bytes()).hexdigest()
    assert digest == manifest["cases_sha256"]
    for name in V1_FROZEN:
        assert (V1 / name).is_file()
    baseline = json.loads((V1 / "baseline.json").read_text(encoding="utf-8"))
    assert baseline["blind3"]["injection"]["precision"] == 0.8
    assert round(baseline["blind3"]["injection"]["recall"], 4) == 0.1667
