"""Types for the Rust extension ``llm_guardrails._core``.

``list[str] | tuple[str, ...]`` matches PyO3 ``Vec<String>``. A bare ``str``
is not a list of labels: extracting one raises ``TypeError``.
"""

def pii_redact(
    text: str,
    allow_entities: list[str] | tuple[str, ...] | None = None,
    deny_entities: list[str] | tuple[str, ...] | None = None,
    existing_mapping: dict[str, str] | None = None,
) -> tuple[str, dict[str, str]]: ...
def pii_redact_batch(
    texts: list[str] | tuple[str, ...],
    allow_entities: list[str] | tuple[str, ...] | None = None,
    deny_entities: list[str] | tuple[str, ...] | None = None,
) -> list[tuple[str, dict[str, str]]]: ...
def pii_regex_spans(
    text: str,
    allow_entities: list[str] | tuple[str, ...] | None = None,
    deny_entities: list[str] | tuple[str, ...] | None = None,
) -> list[tuple[int, int, str, str]]: ...
def pii_card_scan_work() -> int:
    """Test-only card matcher work since the last reset."""
    ...

def pii_card_scan_reset() -> None:
    """Reset the test-only card matcher work counter."""
    ...

def pii_restore(text: str, mapping: dict[str, str]) -> str: ...
def pii_restore_batch(
    texts: list[str] | tuple[str, ...],
    mappings: list[dict[str, str]] | tuple[dict[str, str], ...],
) -> list[str]: ...
def secrets_scan(text: str) -> list[tuple[int, int, str, str]]: ...
def secrets_redact(text: str) -> tuple[str, dict[str, str]]: ...
def action_evaluate(call_json: str, policy_json: str) -> tuple[bool, list[str]]: ...
def injection_score(text: str) -> float: ...
def injection_score_batch(texts: list[str] | tuple[str, ...]) -> list[float]: ...
def injection_candidate_score(text: str) -> float:
    """Eval-only score. ``InjectionDetector`` does not call this."""
    ...

def injection_candidate_score_batch(texts: list[str] | tuple[str, ...]) -> list[float]: ...
def injection_analyse(text: str, threshold: float) -> tuple[float, bool, list[str]]: ...
def injection_analyse_batch(
    texts: list[str] | tuple[str, ...], threshold: float
) -> list[tuple[float, bool, list[str]]]: ...
def injection_list_rules() -> list[dict[str, str | float]]: ...
def output_validate(
    text: str,
    json_schema: str | None = None,
    max_length: int | None = None,
    check_hedging: bool = True,
    hedging_threshold: float = 0.6,
    required_keywords: list[str] | tuple[str, ...] | None = None,
    blocked_keywords: list[str] | tuple[str, ...] | None = None,
) -> tuple[bool, list[dict[str, str]], float]: ...
def output_validate_batch(
    texts: list[str] | tuple[str, ...],
    json_schema: str | None = None,
    max_length: int | None = None,
    check_hedging: bool = True,
    hedging_threshold: float = 0.6,
    required_keywords: list[str] | tuple[str, ...] | None = None,
    blocked_keywords: list[str] | tuple[str, ...] | None = None,
) -> list[tuple[bool, list[dict[str, str]], float]]: ...
