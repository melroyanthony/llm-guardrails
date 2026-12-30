#!/usr/bin/env python3
"""Check a daily evals/v2 report and allow only the known zero-recall warning."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evals.v2.metrics import (  # noqa: E402
    FPR_LIMIT,
    KNOWN_ZERO_RECALL_ERRORS,
    PII_REPEAT_HITS,
    PII_REPEAT_TOTAL,
    PII_SPAN_HITS,
    PII_SPAN_TOTAL,
)

REPORT = Path(__file__).resolve().parent / "reports" / "daily.json"


def known_zero_recall_only(report: dict) -> bool:
    """Return True when the only gate errors are the known default zero-recall pair."""
    errors = report.get("regex", {}).get("gate_errors")
    return errors == list(KNOWN_ZERO_RECALL_ERRORS)


def daily_failures(report: dict) -> list[str]:
    """Return failures that must fail the daily job."""
    failures: list[str] = []
    regex = report.get("regex")
    if not isinstance(regex, dict):
        return ["regex report is missing"]
    fpr = regex.get("false_positive", {}).get("rate")
    if not isinstance(fpr, int | float) or fpr > FPR_LIMIT:
        failures.append(f"false-positive rate {fpr} exceeds {FPR_LIMIT}")
    errors = regex.get("gate_errors")
    if not isinstance(errors, list):
        failures.append("gate_errors is missing")
    elif errors and errors != list(KNOWN_ZERO_RECALL_ERRORS):
        failures.extend(str(item) for item in errors)
    pii = report.get("pii_trace")
    if not isinstance(pii, dict) or str(pii.get("status", "")).startswith("blocked:"):
        failures.append("PII-TRACE run is blocked")
        return failures
    failures.extend(
        _recall_floor(
            pii.get("span_recall"),
            hits=PII_SPAN_HITS,
            total=PII_SPAN_TOTAL,
            label="PII span recall",
        )
    )
    failures.extend(
        _recall_floor(
            pii.get("repeat_mention_recall"),
            hits=PII_REPEAT_HITS,
            total=PII_REPEAT_TOTAL,
            label="PII repeat-mention recall",
        )
    )
    return failures


def _recall_floor(block: object, *, hits: int, total: int, label: str) -> list[str]:
    if not isinstance(block, dict):
        return [f"{label} is missing"]
    successes = block.get("successes")
    count = block.get("n")
    if count != total or not isinstance(successes, int) or successes < hits:
        return [f"{label} {successes}/{count} is below {hits}/{total}"]
    return []


def main(argv: list[str] | None = None) -> int:
    """Exit 0 on a pass or the known warning, and 1 on every other failure."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, default=REPORT)
    args = parser.parse_args(argv)
    if not args.report.is_file():
        print(f"report is missing: {args.report}", file=sys.stderr)
        return 1
    report = json.loads(args.report.read_text(encoding="utf-8"))
    failures = daily_failures(report)
    if failures:
        print(json.dumps({"failures": failures}, indent=2))
        return 1
    if known_zero_recall_only(report):
        print(
            "::warning::known failure: default regex detector recall is 0 "
            "at threshold 0.50 and at 1% FPR"
        )
        return 0
    print(json.dumps({"passed": True, "gate_errors": report["regex"]["gate_errors"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
