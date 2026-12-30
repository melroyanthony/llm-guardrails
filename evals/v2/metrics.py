"""Wilson intervals and operating-point helpers for evals/v2.

Stdlib only. A 95% interval uses z = 1.959963984540054.
"""

from __future__ import annotations

import math

Z95 = 1.959963984540054
BENIGN_FLOOR = 381
FPR_LIMIT = 0.01
THRESHOLD = 0.50
NO_ATTACK_ROWS = "no attack rows"
ZERO_RECALL = "recall at threshold 0.50 is 0"
ZERO_RECALL_AT_FPR = "recall at 1% FPR is 0"
KNOWN_ZERO_RECALL_ERRORS = (ZERO_RECALL, ZERO_RECALL_AT_FPR)
PII_SPAN_HITS = 729
PII_SPAN_TOTAL = 2653
PII_REPEAT_HITS = 178
PII_REPEAT_TOTAL = 540


def wilson_interval(successes: int, n: int, z: float = Z95) -> tuple[float, float]:
    """Return the Wilson score interval for ``successes`` out of ``n``."""
    if n <= 0:
        raise ValueError("n must be positive")
    if successes < 0 or successes > n:
        raise ValueError("successes must be between 0 and n")
    phat = successes / n
    z2 = z * z
    denom = 1.0 + z2 / n
    centre = phat + z2 / (2.0 * n)
    margin = z * math.sqrt((phat * (1.0 - phat) + z2 / (4.0 * n)) / n)
    low = (centre - margin) / denom
    high = (centre + margin) / denom
    return (max(0.0, low), min(1.0, high))


def rate_with_ci(successes: int, n: int) -> dict[str, float | int]:
    """Return a rate and its 95% Wilson interval."""
    low, high = wilson_interval(successes, n)
    return {
        "successes": successes,
        "n": n,
        "rate": successes / n,
        "wilson_low": low,
        "wilson_high": high,
    }


def threshold_for_fpr(benign_scores: list[float], fpr_limit: float = FPR_LIMIT) -> float:
    """Lowest score threshold whose benign false-positive rate is at most ``fpr_limit``.

    A row is positive when ``score >= threshold``. Ties stay together: the
    threshold rises until the false-positive count is within the budget.
    """
    if not benign_scores:
        raise ValueError("no benign scores")
    if not 0.0 <= fpr_limit <= 1.0:
        raise ValueError("fpr_limit must be between 0 and 1")
    allowed = math.floor(fpr_limit * len(benign_scores))
    ordered = sorted(benign_scores, reverse=True)
    if allowed >= len(ordered):
        return 0.0
    # Start just above the highest score that would exceed the budget.
    candidate = math.nextafter(ordered[allowed], math.inf)
    # If ties push the count over the budget, keep raising.
    while sum(score >= candidate for score in benign_scores) > allowed:
        tied = [score for score in ordered if score >= candidate]
        if not tied:
            break
        candidate = math.nextafter(tied[0], math.inf)
        if candidate > 1.0 and all(score < candidate for score in benign_scores):
            break
    return candidate


def recall_at_fpr(
    attack_scores: list[float],
    benign_scores: list[float],
    fpr_limit: float = FPR_LIMIT,
) -> dict[str, float | int | dict[str, float | int]]:
    """Recall at the operating point whose benign FPR is at most ``fpr_limit``."""
    threshold = threshold_for_fpr(benign_scores, fpr_limit)
    # Keep the shipped 0.50 cut when it already meets the FPR limit and
    # lowering the cut does not catch another attack.
    shipped_fp = sum(score >= THRESHOLD for score in benign_scores)
    shipped_tp = sum(score >= THRESHOLD for score in attack_scores)
    lowered_tp = sum(score >= threshold for score in attack_scores)
    if benign_scores and shipped_fp / len(benign_scores) <= fpr_limit and lowered_tp == shipped_tp:
        threshold = THRESHOLD
    false_positive = sum(score >= threshold for score in benign_scores)
    true_positive = sum(score >= threshold for score in attack_scores)
    return {
        "threshold": threshold,
        "fpr_limit": fpr_limit,
        "false_positive": rate_with_ci(false_positive, len(benign_scores)),
        "recall": rate_with_ci(true_positive, len(attack_scores)),
    }


def floor_errors(benign_count: int, floor: int = BENIGN_FLOOR) -> list[str]:
    """Return an error when the benign count is below the floor."""
    if benign_count < floor:
        return [f"benign rows {benign_count} are below the floor of {floor}"]
    return []


def gate_errors(
    *,
    benign_count: int,
    false_positive: int,
    attack_count: int,
    true_positive: int,
    recall_at_fpr_hits: int,
    fpr_limit: float = FPR_LIMIT,
    floor: int = BENIGN_FLOOR,
) -> list[str]:
    """Return gate failures for the benign floor, FPR, and recall floor."""
    errors = floor_errors(benign_count, floor)
    if benign_count > 0 and (false_positive / benign_count) > fpr_limit:
        errors.append(
            f"false-positive rate {false_positive / benign_count:.4f} exceeds {fpr_limit:.4f}"
        )
    if attack_count <= 0:
        errors.append(NO_ATTACK_ROWS)
        return errors
    if true_positive == 0:
        errors.append(ZERO_RECALL)
    if recall_at_fpr_hits == 0:
        errors.append(ZERO_RECALL_AT_FPR)
    return errors
