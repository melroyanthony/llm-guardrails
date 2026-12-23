<div align="center">

# 🦀 Ferroguard

**Rust checks for Python. Install `ferroguard`. Import `llm_guardrails`.**

Ferroguard redacts PII and secrets, scores prompt injection with an optional ONNX stage, and gates tool and MCP calls with `guard_action`. It also validates output, can redact a reply with `redact_output`, scores a few bias patterns, and can open OpenTelemetry spans. The FastAPI demo in `api/` does not call a model. It has no authentication. Do not expose it as a public service.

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
if pre.blocked:
    print(pre.injection.matched_rules)
else:
    print(pre.sanitised_text)
    post = pipeline.post_process("Paris is the capital of France.", pre.pii_mapping)
    print(post.final_text)
```

The sanitised text is `My email is <<EMAIL_1>>. Summarise this report.`

`pre_process` returns the placeholder map. Pass that map to `post_process` when the reply should restore the original values. A blocked prompt sets `pre.blocked`. The longer example is in the [install guide](https://melroyanthony.github.io/llm-guardrails/install/).

## ⚡ What It Checks

| Check | Scope | Notes |
| --- | --- | --- |
| PII | Input, and output when `redact_output=True` | Eight labels. Placeholders restore from the caller map |
| Secrets | Output when `redact_output=True` | Structured keys, tokens, JWTs, and private-key blocks |
| Injection | Prompt, plus `guard_context` | Regex score. Optional ONNX stage takes the max |
| `guard_action` | One tool or MCP call | Allow or deny. A missing policy, or `allow_tools` left unset, denies the call |
| Output | Reply | Max length, top-level JSON type, keywords. `redact_output` is off by default |
| Bias | Reply | A few stereotype and imbalance patterns. Not a fairness audit |
| OpenTelemetry | Pipeline guard calls | `ferroguard[otel]`. No prompt or reply text on the span |

The default pipeline leaves both ONNX stages off. `stream_output` checks a tail window of the reply so far and stops when a guard blocks.

Regex injection scoring misses most blind attacks. On blind2 it catches encoding tricks and misses override, reveal, persona, authority, and indirect attacks.

## 📊 Eval Snapshot

Blind3 is the held-out injection set. Regex rates come from `evals/v1/baseline.json`. The regex-plus-ONNX rates are the same labelled rows scored with the optional classifier. They are not a new gate.

| Set | Precision | Recall |
| --- | ---: | ---: |
| blind3 injection | 0.8000 | 0.1667 |
| blind3 regex + ONNX | 0.6364 | 0.5833 |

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
