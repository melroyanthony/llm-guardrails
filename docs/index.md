---
hide:
  - navigation
---

# Check a prompt before you send it.

Ferroguard redacts PII and secrets, scores prompt injection, and can gate a tool or MCP call. It also checks model output. The checks run locally. The library does not call a model.

## Install

```text
pip install ferroguard
```

The import name is `llm_guardrails`, not `ferroguard`.

## Quickstart

```python title="quickstart.py"
--8<-- "examples/quickstart.py"
```

```text
Mail <<EMAIL_1>> about the notes.
blocked False
```

## What it checks

| Check | Default | Notes |
| --- | --- | --- |
| PII | On | Seven labels. The caller keeps the placeholder map |
| Secrets | Off | `redact_output=True` scans the reply for structured secrets |
| Injection | On | Regex score on the prompt. `guard_context` uses the same detector |
| `guard_action` | Deny | Allow or deny one tool or MCP call. A missing policy denies the call |
| Output | On | Max length, top-level JSON type, and keywords |
| Bias | On | A few stereotype and imbalance patterns |
| OpenTelemetry | Off | `ferroguard[otel]` records one span per guard call |

!!! note "Optional stages"
    `ferroguard[ml]` adds the ONNX injection and person-name stages. The default pipeline leaves both off. Spans from `ferroguard[otel]` do not include prompt text, reply text, or placeholder maps.

## Held-out snapshot

Blind3 is the held-out injection set. The regex rates are the gated baseline. The regex-plus-ONNX rates score the same rows with the optional classifier. They are not a new gate.

| Set | Precision | Recall |
| --- | ---: | ---: |
| blind3 injection | 0.8000 | 0.1667 |
| blind3 regex + ONNX | 0.6364 | 0.5833 |

## Next

| Page | Start here for |
| --- | --- |
| [Install](install.md) | Package names, extras, and the longer example |
| [Guards](guides/guards.md) | Pipeline switches, diagrams, and `guard_action` |
| [Limits](guides/limits.md) | What the checks leave out |
| [Eval](guides/eval.md) | Labelled sets, pins, and timings |
| [OWASP](guides/owasp.md) | LLM Top 10 2026 coverage |
| [Reference](reference.md) | Public calls |
| [Demo](demo.md) | The local FastAPI app |
