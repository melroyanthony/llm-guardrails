"""Prompt-injection detection via pattern matching and heuristic scoring.

Thin Python wrapper around the Rust ``_core`` implementation.  The Rust
engine provides compiled regex matching for all detection rules.
"""

from __future__ import annotations

from pydantic import BaseModel

from llm_guardrails._core import (
    injection_analyse,
    injection_analyse_batch,
    injection_list_rules,
    injection_score,
    injection_score_batch,
)
from llm_guardrails._threads import run_blocking


class InjectionResult(BaseModel):
    """Result of an injection-detection scan."""

    score: float
    """Injection-likelihood score in [0.0, 1.0]."""

    is_injection: bool
    """Whether the score exceeds the configured threshold."""

    matched_rules: list[str]
    """Human-readable labels of the rules that fired."""


class InjectionDetector:
    """Score and classify user prompts for injection risk.

    The text is normalised before the rules run: NFKC, invisible characters
    removed, common homoglyphs folded to ASCII, and spaced-out letters
    collapsed. The jailbreak token ``DAN`` is matched in uppercase only, so
    a person named Dan is not flagged. ``do anything now`` still matches in
    any case.

    Parameters
    ----------
    threshold : float
        Score at or above which ``detect`` returns ``True``.
        Defaults to ``0.5``.
    """

    def __init__(self, threshold: float = 0.5) -> None:
        self.threshold = threshold

    def score(self, text: str) -> float:
        """Return an injection-likelihood score in ``[0.0, 1.0]``."""
        return injection_score(text)

    async def score_async(self, text: str) -> float:
        """Async ``score``. The result matches the sync call."""
        return await run_blocking(self.score, text)

    def score_batch(self, texts: list[str]) -> list[float]:
        """Score each text, in order, in one core call."""
        return injection_score_batch(texts)

    async def score_batch_async(self, texts: list[str]) -> list[float]:
        """Async ``score_batch``. The result matches the sync call."""
        return await run_blocking(self.score_batch, texts)

    def detect(self, text: str, threshold: float | None = None) -> bool:
        """Return ``True`` if the text is classified as a prompt injection."""
        effective = threshold if threshold is not None else self.threshold
        return self.score(text) >= effective

    async def detect_async(self, text: str, threshold: float | None = None) -> bool:
        """Async ``detect``. The result matches the sync call."""
        return await run_blocking(self.detect, text, threshold)

    def analyse(self, text: str, threshold: float | None = None) -> InjectionResult:
        """Full analysis with score, boolean flag, and matched-rule labels."""
        effective = threshold if threshold is not None else self.threshold
        score, is_injection, matched_rules = injection_analyse(text, effective)
        return InjectionResult(
            score=score,
            is_injection=is_injection,
            matched_rules=matched_rules,
        )

    async def analyse_async(self, text: str, threshold: float | None = None) -> InjectionResult:
        """Async ``analyse``. The result matches the sync call."""
        return await run_blocking(self.analyse, text, threshold)

    def analyse_batch(
        self, texts: list[str], threshold: float | None = None
    ) -> list[InjectionResult]:
        """Analyse each text, in order, in one core call."""
        effective = threshold if threshold is not None else self.threshold
        return [
            InjectionResult(score=score, is_injection=is_injection, matched_rules=matched_rules)
            for score, is_injection, matched_rules in injection_analyse_batch(texts, effective)
        ]

    async def analyse_batch_async(
        self, texts: list[str], threshold: float | None = None
    ) -> list[InjectionResult]:
        """Async ``analyse_batch``. The result matches the sync call."""
        return await run_blocking(self.analyse_batch, texts, threshold)

    def list_rules(self) -> list[dict[str, str | float]]:
        """Return a human-readable list of all active detection rules."""
        return injection_list_rules()

    async def list_rules_async(self) -> list[dict[str, str | float]]:
        """Async ``list_rules``. The result matches the sync call."""
        return await run_blocking(self.list_rules)
