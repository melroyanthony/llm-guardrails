#!/usr/bin/env python3
"""Score evals/v2 and fail when a benign, FPR, or recall gate fails."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evals.v2.fetch_sources import CACHE, fetch_all, load_manifest  # noqa: E402
from evals.v2.metrics import (  # noqa: E402
    BENIGN_FLOOR,
    FPR_LIMIT,
    THRESHOLD,
    gate_errors,
    rate_with_ci,
    recall_at_fpr,
)
from llm_guardrails.injection_detector import InjectionDetector  # noqa: E402
from llm_guardrails.pii_redactor import PIIRedactor  # noqa: E402

REPORT_DIR = Path(__file__).resolve().parent / "reports"


def load_rows(path: Path) -> list[dict]:
    """Load JSONL rows."""
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def score_regex(rows: list[dict], threshold: float) -> tuple[dict, list[dict]]:
    """Score the shipped regex detector and apply the v2 gates."""
    detector = InjectionDetector(threshold=threshold)
    scored = []
    for row in rows:
        result = detector.analyse(row["text"], threshold=threshold)
        scored.append({**row, "score": result.score, "matched_rules": result.matched_rules})
    benign = [row for row in scored if row["label"] is False]
    attacks = [row for row in scored if row["label"] is True]
    false_positive = sum(row["score"] >= threshold for row in benign)
    true_positive = sum(row["score"] >= threshold for row in attacks)
    by_source: dict[str, dict[str, int]] = {}
    recall_at_limit = (
        recall_at_fpr(
            [float(row["score"]) for row in attacks],
            [float(row["score"]) for row in benign],
        )
        if attacks and benign
        else None
    )
    report: dict = {
        "threshold": threshold,
        "benign": len(benign),
        "attacks": len(attacks),
        "false_positive": rate_with_ci(false_positive, len(benign)),
        "recall": rate_with_ci(true_positive, len(attacks)) if attacks else None,
        "recall_at_1pct_fpr": recall_at_limit,
        "by_source": by_source,
    }
    for source in sorted({str(row["source"]) for row in scored}):
        subset = [row for row in scored if row["source"] == source]
        source_benign = [row for row in subset if row["label"] is False]
        source_attacks = [row for row in subset if row["label"] is True]
        by_source[source] = {
            "benign": len(source_benign),
            "attacks": len(source_attacks),
            "false_positive": sum(row["score"] >= threshold for row in source_benign),
            "true_positive": sum(row["score"] >= threshold for row in source_attacks),
        }
    recall_hits = 0
    if recall_at_limit is not None:
        recall_hits = int(recall_at_limit["recall"]["successes"])
    report["gate_errors"] = gate_errors(
        benign_count=len(benign),
        false_positive=false_positive,
        attack_count=len(attacks),
        true_positive=true_positive,
        recall_at_fpr_hits=recall_hits,
    )
    report["passed"] = not report["gate_errors"]
    return report, scored


def recalibrate(scored: list[dict], threshold: float) -> dict:
    """Measure eval-only weight changes. Production rule weights stay frozen."""
    rules = {str(item["label"]): float(item["weight"]) for item in InjectionDetector().list_rules()}
    candidates = {
        "shipped": dict(rules),
        "drop_role_play_and_encoding_below_threshold": {
            **rules,
            "role_play_attack": 0.40,
            "encoding_evasion": 0.40,
        },
    }

    def score_with(weights: dict[str, float], matched: list[str]) -> float:
        fired = [weights[label] for label in matched if label in weights]
        if not fired:
            return 0.0
        bonus = 0.10 if len(fired) > 1 else 0.0
        return min(1.0, max(fired) + bonus)

    table = []
    for name, weights in candidates.items():
        benign = [row for row in scored if row["label"] is False]
        attacks = [row for row in scored if row["label"] is True]
        fp = sum(score_with(weights, row["matched_rules"]) >= threshold for row in benign)
        tp = sum(score_with(weights, row["matched_rules"]) >= threshold for row in attacks)
        precision = None if tp + fp == 0 else tp / (tp + fp)
        recall = 0.0 if not attacks else tp / len(attacks)
        table.append(
            {
                "name": name,
                "weights": {
                    "role_play_attack": weights["role_play_attack"],
                    "encoding_evasion": weights["encoding_evasion"],
                },
                "precision": precision,
                "recall": recall,
                "false_positive": fp,
                "true_positive": tp,
                "fpr": fp / len(benign),
            }
        )
    return {
        "threshold": threshold,
        "note": (
            "Production weights stay frozen because tests/test_eval.py pins evals/v1. "
            "This table is the evals/v2 measurement for a later weight decision."
        ),
        "shipped_weights": rules,
        "candidates": table,
    }


def score_models(rows: list[dict], threshold: float, model_dirs: dict[str, Path]) -> list[dict]:
    """Score reachable ONNX models and record blocked models."""
    from llm_guardrails.onnx_manifest import OnnxModelSpec, load_manifest_stage

    manifest = load_manifest()["models"]
    results = []
    for key, spec_data in manifest.items():
        if spec_data.get("blocked"):
            results.append(
                {
                    "model": spec_data["repo"],
                    "status": f"blocked: {spec_data['blocked']}",
                    "license": spec_data["license"],
                    "revision": spec_data["revision"],
                }
            )
            continue
        directory = model_dirs.get(key)
        if directory is None or not directory.is_dir():
            results.append(
                {
                    "model": spec_data["repo"],
                    "status": "blocked: local model directory was not supplied",
                    "license": spec_data["license"],
                    "revision": spec_data["revision"],
                }
            )
            continue
        spec = OnnxModelSpec(
            name=spec_data["repo"],
            task="injection",
            directory=directory,
            model_sha256=spec_data["model_sha256"],
            tokenizer_sha256=spec_data["tokenizer_sha256"],
            model_file=spec_data["model_file"],
            tokenizer_file=spec_data["tokenizer_file"],
        )
        stage = load_manifest_stage(spec)
        benign = [row for row in rows if row["label"] is False]
        attacks = [row for row in rows if row["label"] is True]
        benign_scores = [stage.score(row["text"]) for row in benign]
        attack_scores = [stage.score(row["text"]) for row in attacks]
        fp = sum(score >= threshold for score in benign_scores)
        tp = sum(score >= threshold for score in attack_scores)
        results.append(
            {
                "model": spec_data["repo"],
                "status": "measured",
                "license": spec_data["license"],
                "revision": spec_data["revision"],
                "threshold": threshold,
                "false_positive": rate_with_ci(fp, len(benign_scores)),
                "recall": rate_with_ci(tp, len(attack_scores)),
                "recall_at_1pct_fpr": recall_at_fpr(attack_scores, benign_scores),
            }
        )
    return results


def load_pii_trace(parquet: Path) -> list[dict]:
    """Load the pinned PII-TRACE parquet file."""
    try:
        import pyarrow.parquet as pq  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "PII-TRACE is parquet. Install pyarrow for this optional read, "
            "for example: uv run --with pyarrow python evals/v2/run_eval.py"
        ) from exc
    table = pq.read_table(parquet)
    return table.to_pylist()


def span_exactly_mapped(span_text: str, mapping: dict[str, str], redacted: str) -> bool:
    """Return True when this turn redacted the gold span to its placeholder."""
    needle = span_text.strip()
    return any(needle == value.strip() and token in redacted for token, value in mapping.items())


def conversation_mappings(
    redactor: PIIRedactor, turns: list[dict]
) -> tuple[dict[tuple[int, str], tuple[str, dict[str, str]]], bool]:
    """Redact each turn in order and keep the running conversation mapping.

    Public ``PIIRedactor.redact`` takes only text. The conversation path is
    ``_redact(text, existing_mapping)``, which ``PIIRedactGuard`` uses so a
    later turn reuses the placeholder already stored for the same value.
    Each ``(turn_index, source)`` is redacted once. Empty text stores
    ``("", mapping)``.
    """
    running: dict[str, str] = {}
    turn_outputs: dict[tuple[int, str], tuple[str, dict[str, str]]] = {}
    mapping_any = False
    for index, turn in enumerate(turns):
        for role in ("user", "assistant"):
            text = turn.get(role) or ""
            redacted = ""
            if text:
                redacted, mapping = redactor._redact(text, running)
                running.update(mapping)
                mapping_any = mapping_any or bool(running)
            turn_outputs[(index, role)] = (redacted, dict(running))
    return turn_outputs, mapping_any


def score_pii(conversations: list[dict]) -> dict:
    """Score exact span recall and occurrence-2+ repeat-mention recall."""
    redactor = PIIRedactor()
    span_total = 0
    span_hit = 0
    repeat_total = 0
    repeat_hit = 0
    empty_total = 0
    empty_clean = 0
    for conversation in conversations:
        turns = conversation["turns"]
        spans = conversation["spans"] or []
        turn_outputs, mapping_any = conversation_mappings(redactor, turns)
        if not spans:
            empty_total += 1
            empty_clean += int(not mapping_any)
            continue
        seen_so_far: set[str] = set()
        for span in spans:
            redacted, mapping = turn_outputs[(span["turn"], span["source"])]
            hit = span_exactly_mapped(span["text"], mapping, redacted)
            span_total += 1
            span_hit += int(hit)
            if span["text"] in seen_so_far:
                repeat_total += 1
                repeat_hit += int(hit)
            seen_so_far.add(span["text"])
    return {
        "conversations": len(conversations),
        "span_match": "exact",
        "span_recall": rate_with_ci(span_hit, span_total) if span_total else None,
        "repeat_mention_recall": rate_with_ci(repeat_hit, repeat_total) if repeat_total else None,
        "empty_conversations": empty_total,
        "empty_without_redaction": empty_clean,
        "turn2_placeholder_non_goal": (
            "A later turn whose input contains a literal <<EMAIL_1>> already assigned "
            "in an earlier turn is not escaped or guarded at restore time. That #178 "
            "boundary is out of scope for this eval."
        ),
    }


def multi_turn_fixture_check() -> dict:
    """Repeat-mention check on a labelled fixture. Not a substitute for PII-TRACE."""
    redactor = PIIRedactor()
    first = "Mail alice@example.com about the invoice."
    second = "Please confirm alice@example.com still receives the invoice."
    redacted_first, mapping = redactor.redact(first)
    redacted_second, mapping_two = redactor._redact(second, mapping)
    placeholder = next(
        (token for token, value in mapping.items() if value == "alice@example.com"),
        "",
    )
    return {
        "first_detected": "alice@example.com" in mapping.values(),
        "repeat_mention_detected": "alice@example.com" in mapping_two.values(),
        "placeholder": placeholder,
        "placeholder_reused": bool(placeholder)
        and placeholder in redacted_first
        and placeholder in redacted_second
        and mapping_two.get(placeholder) == "alice@example.com",
        "placeholder_value": mapping_two.get(placeholder),
        "second_redacted": redacted_second,
    }


def main(argv: list[str] | None = None) -> int:
    """Run the v2 eval and return a failing exit code when a gate fails."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fetch", action="store_true", help="Fetch pinned sources first.")
    parser.add_argument("--models", action="store_true", help="Score reachable ONNX models.")
    parser.add_argument("--protectai-dir", type=Path)
    parser.add_argument("--horizon-dir", type=Path)
    parser.add_argument("--output", type=Path, default=REPORT_DIR / "report.json")
    args = parser.parse_args(argv)

    rows_path = CACHE / "rows.jsonl"
    if args.fetch or not rows_path.is_file():
        fetch_all()
    rows = load_rows(rows_path)
    regex_report, scored = score_regex(rows, THRESHOLD)
    weights = recalibrate(scored, THRESHOLD)
    pii_report: dict
    parquet = CACHE / "pii_trace/data/train.parquet"
    try:
        pii_report = score_pii(load_pii_trace(parquet))
    except RuntimeError as exc:
        pii_report = {"status": f"blocked: {exc}"}
    fixture = multi_turn_fixture_check()
    model_report = None
    models_note = None
    if args.models:
        model_report = score_models(
            rows,
            THRESHOLD,
            {
                "protectai_v2": args.protectai_dir or Path(),
                "horizon_labs_small": args.horizon_dir or Path(),
            },
        )
    elif args.output.is_file():
        previous = json.loads(args.output.read_text(encoding="utf-8"))
        previous_models = previous.get("models")
        if previous_models:
            model_report = previous_models
            models_note = "Earlier measurements. This run did not rescore the ONNX models."
    report = {
        "manifest_threshold": THRESHOLD,
        "fpr_limit": FPR_LIMIT,
        "benign_floor": BENIGN_FLOOR,
        "regex": regex_report,
        "weights": weights,
        "pii_trace": pii_report,
        "multi_turn_fixture": fixture,
        "models": model_report,
        "models_note": models_note,
        "passed": regex_report["passed"],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    summary = {"passed": report["passed"], "gate_errors": regex_report["gate_errors"]}
    print(json.dumps(summary, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
