"""Docs and release claims named by issue 154."""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RULE_LABEL = re.compile(r'label: "([a-z0-9_]+)"')


def _rule_labels() -> list[str]:
    source = (ROOT / "src" / "injection_detector.rs").read_text(encoding="utf-8")
    block = source.split("static RULES:", 1)[1].split("static STRIPPED_RULES:", 1)[0]
    return RULE_LABEL.findall(block)


def test_docs_rule_count_matches_source() -> None:
    labels = _rule_labels()
    assert len(labels) == 12
    guards = (ROOT / "docs" / "guides" / "guards.md").read_text(encoding="utf-8")
    assert "Twelve regular expressions" in guards
    assert "Eight regular expressions" not in guards
    for label in labels:
        assert f"`{label}`" in guards


def test_docs_only_release_decision_skips() -> None:
    sys.path.insert(0, str(ROOT / "scripts"))
    import release_subject

    release_subject.self_test()
    decision = release_subject.decide_unreleased(
        ["📝 docs(guides): name the twelve regex rules\n"],
        "0.8.7",
    )
    assert decision["action"] == "skip"
    assert decision["reason"] == "docs-only changes do not open a release pull request"
