<div align="center">

# 🦀 Ferroguard

**Rust checks for Python. Install `ferroguard`. Import `llm_guardrails`.**

Ferroguard keeps conversation-scoped PII on the caller's machine. It replaces matched values with placeholders, returns the map to the caller, and restores those values in the reply. The map stays in memory. The library does not write it to disk. The same value reuses one placeholder across turns of one `GuardContext`. A new context starts empty.

Regex injection scoring and `guard_action` are limited checks. Injection scoring is experimental. It misses most blind attacks. On blind3 it catches encoding tricks and misses override, reveal, persona, authority, and indirect attacks. On the public v2 set the default regex detector catches 0 of 445 attacks. The score is advisory by default. Set `injection_blocking=True` to block when the score reaches the threshold. `guard_action` denies a tool or MCP call unless a policy allows it. A missing policy denies every call. Neither check decides that a prompt or a tool call is safe.

The FastAPI demo in `api/` does not call a model. It has no authentication. Do not expose it as a public service.

[![PyPI](https://img.shields.io/pypi/v/ferroguard?label=PyPI)](https://pypi.org/project/ferroguard/)
[![License](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/melroyanthony/llm-guardrails/blob/main/LICENSE)
[![Rust](https://img.shields.io/badge/rust-stable-CE422B.svg?logo=rust&logoColor=white)](https://www.rust-lang.org)
[![Python](https://img.shields.io/badge/python-3.11%E2%80%933.14-3776AB.svg?logo=python&logoColor=white)](https://docs.astral.sh/uv/)
[![Docs](https://img.shields.io/badge/docs-site-1f6f8a.svg)](https://melroyanthony.github.io/llm-guardrails/)

</div>

## 🚀 How To Use It

Python 3.11 through 3.14. The PyPI project is `ferroguard`. The import name stays `llm_guardrails`. Wheels are abi3.

```bash
pip install ferroguard
uv add ferroguard
pip install 'ferroguard[ml]' 'ferroguard[otel]' 'ferroguard[api]'
```

```python
from llm_guardrails import GuardrailsPipeline

pipeline = GuardrailsPipeline()
pre = pipeline.pre_process("My email is alice@example.com. Summarise this report.")
print(pre.sanitised_text)
print(pre.injection.score, pre.injection.is_injection, pre.blocked)
post = pipeline.post_process("Paris is the capital of France.", pre.pii_mapping)
print(post.final_text)
print(post.blocked, post.validation.hedging_score)
```

The sanitised text is `My email is <<EMAIL_1>>. Summarise this report.`

`pre_process` returns the placeholder map. Pass that map to `post_process` when the reply should restore the original values. `pre.blocked` stays false for an injection score unless `injection_blocking=True`. `post.blocked` is true when an output guard stops the call, and restore does not run. The longer example is in the [install guide](https://melroyanthony.github.io/llm-guardrails/install/).

A later turn of the same conversation passes the previous map back into `pre_process`, so a new address does not reuse `<<EMAIL_1>>`:

```python
first = pipeline.pre_process("I am alice@example.com")
second = pipeline.pre_process("Forward to bob@example.com", first.pii_mapping)
print(second.sanitised_text)  # Forward to <<EMAIL_2>>
```

To block on the injection score:

```python
pipeline = GuardrailsPipeline(injection_blocking=True)
```

## ⚡ What It Checks

| Check | Scope | Notes |
| --- | --- | --- |
| PII | Input, and output when `redact_output=True` | Eight labels. Placeholders restore from the caller map. Phones include `+353` and `+44`. An Irish IBAN must pass mod-97 |
| Secrets | Output when `redact_output=True` | Structured keys, tokens, JWTs, and private-key blocks |
| Injection | Prompt, plus `guard_context` | Experimental regex score, advisory by default. Optional experimental ONNX stage takes the max. `guard_context` still sets `blocked` when any item is an injection |
| `guard_action` | One tool or MCP call | Deny by default. A missing policy, or `allow_tools` left unset, denies the call. A string argument with no `arg_types` entry is denied; declare `"text"` to opt out of host, path, shell, and SQL checks |
| Output | Reply | Max length, top-level JSON type, keywords, and `hedging_score`. `PostProcessResult.blocked` reports an output block. `redact_output` is off by default |
| OpenTelemetry | Pipeline guard calls | `ferroguard[otel]`. No prompt or reply text on the span |

The default pipeline leaves both ONNX stages off. `stream_output` checks a tail window of the reply so far and stops when a guard blocks. Custom output guards run before `PiiRestoreGuard`.

Experimental regex injection scoring misses most blind attacks. On blind2 it catches encoding tricks and misses override, reveal, persona, authority, and indirect attacks.

## 📊 Eval Snapshot

Blind3 is the held-out injection set. Regex rates come from `evals/v1/baseline.json`. The regex-plus-ONNX rates are the same labelled rows scored with the optional classifier. They are not a new gate.

| Set | Precision | Recall |
| --- | ---: | ---: |
| blind3 injection | 0.8000 | 0.1667 |
| blind3 regex + ONNX | 0.6364 | 0.5833 |

The public v2 set is a separate measurement. Fresh regex and PII-TRACE numbers are in [`evals/v2/reports/report.json`](https://github.com/melroyanthony/llm-guardrails/blob/main/evals/v2/reports/report.json). The harness notes are in [`evals/v2/README.md`](https://github.com/melroyanthony/llm-guardrails/blob/main/evals/v2/README.md).

| v2 measure | Result |
| --- | ---: |
| Regex false-positive rate at `0.50` | 2/898 = 0.0022 |
| Regex recall at 1% FPR | 0/445 = 0 |
| PII-TRACE span recall | 729/2653 = 0.2748 |
| PII-TRACE repeat-mention recall | 178/540 = 0.3296 |

The default regex detector fails the v2 recall floor. The ONNX model rows in that report are earlier measurements. This run did not rescore those models.

| Call | sync p50 (µs) | sync p99 (µs) | async p50 (µs) | async p99 (µs) |
| --- | ---: | ---: | ---: | ---: |
| pre_process | 16.8 | 55.5 | 77.9 | 131.6 |
| post_process | 17.1 | 23.3 | 81.5 | 105.0 |

Full tables, blind2, and the authoring notes are on the [eval guide](https://melroyanthony.github.io/llm-guardrails/guides/eval/).

## 🧩 How the pieces fit

The FastAPI demo calls `GuardrailsPipeline`, and the Python guards call `llm_guardrails._core`.

![Ferroguard pipeline](https://melroyanthony.github.io/llm-guardrails/assets/pipeline.svg)

The same diagram and the call sequence are on the [guards guide](https://melroyanthony.github.io/llm-guardrails/guides/guards/).

## 📚 Documentation

The [docs site](https://melroyanthony.github.io/llm-guardrails/) holds the pages below. Repository files use GitHub links so the PyPI page can open them.

| Page | What it holds |
| --- | --- |
| [Install](https://melroyanthony.github.io/llm-guardrails/install/) | Package names, extras, and the quickstart |
| [Guards](https://melroyanthony.github.io/llm-guardrails/guides/guards/) | Pipeline switches, PII, injection, output, and `guard_action` |
| [Limits](https://melroyanthony.github.io/llm-guardrails/guides/limits/) | What the checks leave out, and the demo caps |
| [Eval](https://melroyanthony.github.io/llm-guardrails/guides/eval/) | Labelled sets, ONNX pins, and timings |
| [OWASP](https://melroyanthony.github.io/llm-guardrails/guides/owasp/) | LLM Top 10 2026 coverage |
| [Reference](https://melroyanthony.github.io/llm-guardrails/reference/) | Public calls and batch entry points |
| [Demo](https://melroyanthony.github.io/llm-guardrails/demo/) | Local API, image pins, and Dependabot |
| [CONTRIBUTING.md](https://github.com/melroyanthony/llm-guardrails/blob/main/CONTRIBUTING.md) | Setup, tests, and pull requests |
| [RELEASING.md](https://github.com/melroyanthony/llm-guardrails/blob/main/RELEASING.md) | How a release pull request publishes |
| [SECURITY.md](https://github.com/melroyanthony/llm-guardrails/blob/main/SECURITY.md) | Private vulnerability reports |
| [CHANGELOG.md](https://github.com/melroyanthony/llm-guardrails/blob/main/CHANGELOG.md) | Release notes |
| [CODE_OF_CONDUCT.md](https://github.com/melroyanthony/llm-guardrails/blob/main/CODE_OF_CONDUCT.md) | Contributor Covenant 2.1 |
| [AGENTS.md](https://github.com/melroyanthony/llm-guardrails/blob/main/AGENTS.md) | Conventions for contributors and coding agents |

## 🤝 Contributing

Setup, tests, and pull requests are in [CONTRIBUTING.md](https://github.com/melroyanthony/llm-guardrails/blob/main/CONTRIBUTING.md). Report a vulnerability in private, as [SECURITY.md](https://github.com/melroyanthony/llm-guardrails/blob/main/SECURITY.md) describes.

## 📄 License

Ferroguard is licensed under the [MIT license](https://github.com/melroyanthony/llm-guardrails/blob/main/LICENSE). Copyright (c) 2026 Melroy Anthony.
