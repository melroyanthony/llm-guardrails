"""Guard base class and registry.

Built-in checks register as guards. A pipeline starts with those four
concerns and can take more. The whitespace of a name is the registry key.
"""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from llm_guardrails._stream_scan import StreamMemory, note_window, window_validation
from llm_guardrails._threads import run_blocking
from llm_guardrails.action_policy import ActionPolicy, evaluate_call
from llm_guardrails.injection_detector import InjectionDetector, InjectionResult
from llm_guardrails.output_validator import OutputValidator, ValidationResult, ValidationRules
from llm_guardrails.pii_redactor import PIIRedactor
from llm_guardrails.secrets import redact_secrets


class GuardStage(StrEnum):
    """Where a guard runs."""

    INPUT = "input"
    OUTPUT = "output"
    ACTION = "action"


class GuardContext(BaseModel):
    """Values a guard may read or update for the rest of this call."""

    model_config = {"arbitrary_types_allowed": True}

    pii_mapping: dict[str, str] = Field(default_factory=dict)
    injection_threshold: float = Field(0.5, ge=0, le=1, strict=True)
    validation_rules: ValidationRules | None = None
    stream_window: str | None = None
    stream_complete: bool = False
    stream_scan: StreamMemory | None = None
    raw_text: str | None = None


class GuardResult(BaseModel):
    """One guard's verdict.

    ``text`` is what the next guard sees. ``blocks`` stops the remaining
    guards on this call when ``passed`` is false.
    """

    model_config = {"arbitrary_types_allowed": True}

    name: str
    passed: bool
    blocks: bool = False
    score: float = 0.0
    reason: str = ""
    text: str
    extra: dict[str, Any] = Field(default_factory=dict)


class Guard(ABC):
    """Base class for a named check at one stage."""

    name: str
    stage: GuardStage

    @abstractmethod
    def check(self, text: str, *, context: GuardContext) -> GuardResult:
        """Score or rewrite ``text``."""

    async def check_async(self, text: str, *, context: GuardContext) -> GuardResult:
        """Async ``check``. The result matches the sync call."""
        return await run_blocking(self.check, text, context=context)


class GuardRegistry:
    """Ordered map of guards. Each name is registered once."""

    def __init__(self) -> None:
        """Start with no guards."""
        self._guards: dict[str, Guard] = {}

    def register(self, guard: Guard) -> None:
        """Add ``guard``. A second registration of the same name is an error.

        A custom ``OUTPUT`` guard is inserted before ``pii_restore`` when that
        restore guard is already registered.
        """
        if not isinstance(guard, Guard):
            raise TypeError("registry accepts Guard instances")
        if guard.name in self._guards:
            raise ValueError(f"guard {guard.name!r} is already registered")
        if (
            guard.stage == GuardStage.OUTPUT
            and guard.name != "pii_restore"
            and "pii_restore" in self._guards
        ):
            restore = self._guards.pop("pii_restore")
            self._guards[guard.name] = guard
            self._guards["pii_restore"] = restore
            return
        self._guards[guard.name] = guard

    def remove(self, name: str) -> None:
        """Drop a registered guard."""
        if name not in self._guards:
            raise KeyError(name)
        del self._guards[name]

    def get(self, name: str) -> Guard:
        """Return the guard registered as ``name``."""
        if name not in self._guards:
            raise KeyError(name)
        return self._guards[name]

    def names(self) -> list[str]:
        """Registration order."""
        return list(self._guards)

    def for_stage(self, stage: GuardStage) -> list[Guard]:
        """Guards for ``stage``, in registration order."""
        return [guard for guard in self._guards.values() if guard.stage == stage]

    @classmethod
    def builtins(
        cls,
        *,
        pii_allow_entities: list[str] | None = None,
        pii_deny_entities: list[str] | None = None,
        use_ml: bool = False,
        injection_model_path: str | None = None,
        pii_model_path: str | None = None,
        redact_output: bool = False,
        injection_blocking: bool = False,
    ) -> GuardRegistry:
        """Build the PII, injection, and validation guards, plus PII restore.

        ``use_ml`` defaults to false, so the optional ONNX extra is not
        imported. ``injection_model_path`` and ``pii_model_path`` are separate
        directories because the two models are not interchangeable.
        """
        if not isinstance(use_ml, bool):
            raise TypeError(f"use_ml must be a bool, not {type(use_ml).__name__}")
        if (injection_model_path is not None or pii_model_path is not None) and not use_ml:
            raise ValueError("injection_model_path and pii_model_path require use_ml=True")
        if not isinstance(redact_output, bool):
            raise TypeError(f"redact_output must be a bool, not {type(redact_output).__name__}")
        if not isinstance(injection_blocking, bool):
            raise TypeError(
                f"injection_blocking must be a bool, not {type(injection_blocking).__name__}"
            )
        registry = cls()
        registry.register(
            PiiGuard(
                pii_allow_entities,
                pii_deny_entities,
                use_ml=use_ml,
                model_path=pii_model_path,
            )
        )
        registry.register(
            InjectionGuard(
                use_ml=use_ml,
                model_path=injection_model_path,
                blocking=injection_blocking,
            )
        )
        registry.register(OutputValidationGuard())
        if redact_output:
            registry.register(
                OutputRedactGuard(
                    pii_allow_entities,
                    pii_deny_entities,
                    use_ml=use_ml,
                    model_path=pii_model_path,
                )
            )
        registry.register(PiiRestoreGuard())
        return registry


class PiiGuard(Guard):
    """Redact PII and store the placeholder map on the context."""

    name = "pii"
    stage = GuardStage.INPUT

    def __init__(
        self,
        allow_entities: list[str] | None = None,
        deny_entities: list[str] | None = None,
        *,
        use_ml: bool = False,
        model_path: str | None = None,
    ) -> None:
        """Build the redactor from the allow and deny labels."""
        self._redactor = PIIRedactor(
            allow_entities=allow_entities,
            deny_entities=deny_entities,
            use_ml=use_ml,
            model_path=model_path,
        )

    def check(self, text: str, *, context: GuardContext) -> GuardResult:
        """Redact ``text`` and store the placeholder map on ``context``.

        Placeholders stay stable for the life of ``context``. A later turn
        reuses the token already stored for the same value.
        """
        sanitised, mapping = self._redactor._redact(text, context.pii_mapping)
        context.pii_mapping.update(mapping)
        return GuardResult(
            name=self.name,
            passed=True,
            blocks=False,
            text=sanitised,
            extra={"mapping": mapping},
        )


class InjectionGuard(Guard):
    """Score injection. Block only when ``blocking`` is true."""

    name = "injection"
    stage = GuardStage.INPUT

    def __init__(
        self,
        *,
        use_ml: bool = False,
        model_path: str | None = None,
        blocking: bool = False,
    ) -> None:
        """Build the detector. Blocking stays off unless the caller opts in."""
        if not isinstance(blocking, bool):
            raise TypeError(f"blocking must be a bool, not {type(blocking).__name__}")
        self._detector = InjectionDetector(use_ml=use_ml, model_path=model_path)
        self.blocking = blocking

    def check(self, text: str, *, context: GuardContext) -> GuardResult:
        """Report the injection score. Block only when blocking is opted in.

        Pipeline input scoring uses ``context.raw_text`` when that field is
        set, so PII placeholders do not reach the detector. A direct call
        with the default context still scores ``text``. The result text
        stays the redacted input.
        """
        scored = context.raw_text if context.raw_text is not None else text
        injection = self._detector.analyse(scored, threshold=context.injection_threshold)
        blocked = self.blocking and injection.is_injection
        return GuardResult(
            name=self.name,
            passed=not blocked,
            blocks=blocked,
            score=injection.score,
            reason=", ".join(injection.matched_rules),
            text=text,
            extra={"injection": injection},
        )


class OutputValidationGuard(Guard):
    """Validate model text. A failure is reported and does not stop later guards."""

    name = "output_validation"
    stage = GuardStage.OUTPUT

    def __init__(self) -> None:
        """Build the output validator."""
        self._validator = OutputValidator()

    def check(self, text: str, *, context: GuardContext) -> GuardResult:
        """Record validation. A failure does not stop later guards."""
        validation = self._validate(text, context)
        return GuardResult(
            name=self.name,
            passed=validation.is_valid,
            blocks=False,
            score=validation.hedging_score,
            text=text,
            extra={"validation": validation},
        )

    def _validate(self, text: str, context: GuardContext) -> ValidationResult:
        """Scan the tail window during a stream, and the full text otherwise."""
        if (
            context.stream_window is not None
            and not context.stream_complete
            and context.stream_scan is not None
        ):
            note_window(context.stream_scan, context.stream_window, context.validation_rules)
            return window_validation(context.stream_scan, context.validation_rules)
        return self._validator.validate(text, context.validation_rules)


class OutputRedactGuard(Guard):
    """Redact PII and secrets in model output. Placeholders are left for restore."""

    name = "output_redact"
    stage = GuardStage.OUTPUT

    def __init__(
        self,
        allow_entities: list[str] | None = None,
        deny_entities: list[str] | None = None,
        *,
        use_ml: bool = False,
        model_path: str | None = None,
    ) -> None:
        """Build the output redactor from the same PII settings as the input guard."""
        self._redactor = PIIRedactor(
            allow_entities=allow_entities,
            deny_entities=deny_entities,
            use_ml=use_ml,
            model_path=model_path,
        )

    def check(self, text: str, *, context: GuardContext) -> GuardResult:
        """Redact leaked PII and secrets. The input placeholder map is unchanged."""
        if context.stream_scan is not None and (
            context.stream_window is not None or context.stream_complete
        ):
            return GuardResult(
                name=self.name,
                passed=True,
                blocks=False,
                text=context.stream_scan.redacted_text,
            )
        shielded, shields = _shield_placeholders(text, context.pii_mapping)
        redacted, secret_mapping = redact_secrets(shielded)
        redacted, pii_mapping = self._redactor.redact(redacted)
        redacted, secret_mapping = _output_placeholders(redacted, secret_mapping)
        redacted, pii_mapping = _output_placeholders(redacted, pii_mapping)
        redacted = _unshield_placeholders(redacted, shields)
        return GuardResult(
            name=self.name,
            passed=True,
            blocks=False,
            text=redacted,
            extra={"pii_mapping": pii_mapping, "secret_mapping": secret_mapping},
        )


class ActionPolicyGuard(Guard):
    """Allow or deny one tool call. A denial blocks the call."""

    name = "action_policy"
    stage = GuardStage.ACTION

    def __init__(self, policy: ActionPolicy) -> None:
        """Keep the policy used for every action check."""
        if not isinstance(policy, ActionPolicy):
            raise TypeError("policy must be an ActionPolicy")
        self.policy = policy

    def check(self, text: str, *, context: GuardContext) -> GuardResult:
        """Deny the call when the policy rejects it."""
        del context
        try:
            call = json.loads(text)
        except json.JSONDecodeError:
            call = None
        decision = evaluate_call(call, self.policy)
        return GuardResult(
            name=self.name,
            passed=decision.allowed,
            blocks=not decision.allowed,
            text=text,
            reason="; ".join(decision.reasons),
            extra={"action": decision},
        )


class PiiRestoreGuard(Guard):
    """Put original PII back when the context still holds a map."""

    name = "pii_restore"
    stage = GuardStage.OUTPUT

    def check(self, text: str, *, context: GuardContext) -> GuardResult:
        """Put original PII back when the context still holds a map."""
        restored = PIIRedactor.restore(text, context.pii_mapping) if context.pii_mapping else text
        return GuardResult(name=self.name, passed=True, blocks=False, text=restored)


_PLACEHOLDER_TOKEN = re.compile(r"<<[A-Z][A-Z0-9_]*>>")


def _shield_placeholders(text: str, mapping: dict[str, str]) -> tuple[str, dict[str, str]]:
    """Hide existing placeholders so output redaction cannot rename them."""
    shields: dict[str, str] = {}
    found = list(mapping)
    for match in _PLACEHOLDER_TOKEN.finditer(text):
        token = match.group(0)
        if token not in found:
            found.append(token)
    for index, placeholder in enumerate(found):
        shield = f"\ue000{index}\ue001"
        shields[shield] = placeholder
        text = text.replace(placeholder, shield)
    return text, shields


def _unshield_placeholders(text: str, shields: dict[str, str]) -> str:
    """Put the input placeholders back after output redaction."""
    for token, placeholder in shields.items():
        text = text.replace(token, placeholder)
    return text


def _output_placeholders(text: str, mapping: dict[str, str]) -> tuple[str, dict[str, str]]:
    """Rename output placeholders so restore cannot expand them."""
    renamed: dict[str, str] = {}
    for placeholder in sorted(mapping, key=len, reverse=True):
        inner = placeholder.removeprefix("<<").removesuffix(">>")
        replacement = f"<<OUTPUT_{inner}>>"
        text = text.replace(placeholder, replacement)
        renamed[replacement] = mapping[placeholder]
    return text, renamed


def empty_injection() -> InjectionResult:
    """Return the injection result used when that guard does not run."""
    return InjectionResult(score=0.0, is_injection=False, matched_rules=[])


def empty_validation() -> ValidationResult:
    """Return the validation result used when that guard does not run."""
    return ValidationResult(is_valid=True)
