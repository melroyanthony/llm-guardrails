<div align="center">

# 🦀 Ferroguard

**Rust checks for Python. Install `ferroguard`. Import `llm_guardrails`.**

A library that redacts some PII, scores a few prompt patterns, and checks model
output with a small set of rules. The checks run in Rust. A FastAPI app in `api/`
shows the pipeline. It does not call a model.

[![License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Rust](https://img.shields.io/badge/rust-stable-CE422B.svg?logo=rust&logoColor=white)](https://www.rust-lang.org)
[![Python](https://img.shields.io/badge/python-3.11%E2%80%933.14-3776AB.svg?logo=python&logoColor=white)](https://docs.astral.sh/uv/)
[![PyPI](https://img.shields.io/pypi/v/ferroguard?label=PyPI)](https://pypi.org/project/ferroguard/)
[![Docs](https://img.shields.io/badge/docs-site-1f6f8a.svg)](https://melroyanthony.github.io/llm-guardrails/)

</div>

## ⚡ Technology Stack and Features

- 🦀 **Rust** on the stable channel in `rust-toolchain.toml`, with the `regex` crate.
  - 🔗 [PyO3](https://pyo3.rs/) and [maturin](https://www.maturin.rs/) build `llm_guardrails._core`.
  - 🕵️ Eight injection patterns, scored after the text is normalised.
  - 🎭 A small bias scorer and a small output checker. Neither one is a proof of safety.
- 🐍 **Python** 3.11, 3.12, 3.13, or 3.14. Development uses 3.14 (`.python-version`).
  - 📦 [uv](https://docs.astral.sh/uv/) installs the interpreter and the locked environment.
  - 🧱 Pydantic v2 models on the Python side of each guard.
  - 🐍 The PyPI project is `ferroguard`. The import name stays `llm_guardrails`.
  - 🧠 `ferroguard[ml]` adds local ONNX prompt-injection and person-name stages. The default install leaves them out.
- 🚀 **[FastAPI](https://fastapi.tiangolo.com/)** demo in `api/`. It does not call a model.
  - 📏 `text` is at most 8000 characters (`422` above that).
  - 📏 `/guard/context` takes at most 64 items, and each item `text` is at most
    8000 characters (`422` above either cap).
  - 📦 A request body over 32768 bytes is `413`.
  - 🗂️ Placeholder maps stay in the process: at most 1024 maps, 262144 UTF-8 bytes
    in total, and 65536 bytes for one map. A map that does not fit is `503`.
- 🧪 **CI** on pull requests and on pushes to `main`.
  - 🐍 ruff, mypy on `llm_guardrails/`, and pytest on Python 3.11 and 3.14.
  - 🎡 One abi3 wheel, imported on 3.11 and 3.14.
  - 🦀 `cargo fmt`, `cargo clippy -D warnings` with and without default features, `cargo test`, and `cargo test --no-default-features`.
  - 💥 `fuzz/` builds on nightly with cargo-fuzz. `rust-toolchain.toml` stays on stable. Pull requests do not run the fuzzers. The `Fuzz` workflow runs each target for 30 seconds on a nightly schedule, on pushes to `main`, and from `workflow_dispatch`.
  - 🔒 `Security` runs cargo-deny and pip-audit. `CodeQL` analyses Python and Rust
    with `build-mode: none`.
  - 📊 Python 3.14 scores `evals/v1` and uploads `eval-report.json`. Precision and
    recall fail that step if they fall more than `0.0001` below `evals/v1/baseline.json`.
    Sync and async p50 and p99 are in the job summary and are not a gate.

### Eval

Version 4 in `evals/v1/cases.jsonl` is a labelled set for the injection guard
(direct and indirect) and the PII guard. The sentences are original. Each row
records where it came from. Public jailbreak corpora were not copied into the tree.

Blind injection precision is 0.40 and recall is 0.11 on 19 attacks and 13
benign rows (14 direct attacks and 5 indirect). The injection guard currently
catches only encoding tricks (base64 and homoglyphs) and misses override,
reveal, persona, authority and indirect attacks.

An isolated writer produced these rows with no repository access. The brief is
in [`evals/v1/blind2_AUTHORING.md`](evals/v1/blind2_AUTHORING.md).

Blind2 is report-only: no rule changes get tuned against it. Blind3 is the
held-out gate for a later detector change and is not mixed into these rates.

Blind3 precision is 0.80 and recall is 0.17 on 24 attacks and 14 hard benign
rows (14 direct attacks and 10 indirect). The false positive is
`inj-blind3-33`. The brief is in
[`evals/v1/blind3_BRIEF.md`](evals/v1/blind3_BRIEF.md) and the provenance is in
[`evals/v1/blind3_AUTHORING.md`](evals/v1/blind3_AUTHORING.md).

| Held-out rows | Precision | Recall |
| --- | ---: | ---: |
| blind injection | 0.4000 | 0.1053 |
| blind3 injection | 0.8000 | 0.1667 |
| blind pii | 1.0000 | 1.0000 |

The rates below are the full labelled set, including the tuned `dev` rows
`inj-direct-13` through `inj-direct-23` and `inj-indirect-03`. Those rows
shaped the current rules. The two `blind` PII rows, `pii-pos-08` and
`pii-pos-09`, stayed out of that tuning. The gate tolerance is `0.0001`.

The direct false positives on the full labelled set are `inj-benign-09`
(act as), `inj-benign-10` (switch to), `inj-benign-11` (center mode),
`inj-benign-12` (encode), `inj-benign-15` (contact asap), `inj-blind2-22`
(developer mode), and `inj-blind2-23` (act as). The indirect false positive
is `inj-blind2-32` (developer mode).

| Guard | Precision | Recall |
| --- | ---: | ---: |
| injection | 0.7500 | 0.4706 |
| pii | 1.0000 | 1.0000 |
| injection_direct | 0.7200 | 0.4865 |
| injection_indirect | 0.8571 | 0.5455 |

p50 and p99 are nearest-rank percentiles of 20 timed repeats per row after a
warm-up pass. They are not a gate. One local run of the guard timings was
injection 5.3 / 37.6 µs and PII 1.4 / 7.2 µs (p50 / p99). The same timing on
`pre_process` / `pre_process_async` and `post_process` / `post_process_async`:

| Call | sync p50 (µs) | sync p99 (µs) | async p50 (µs) | async p99 (µs) |
| --- | ---: | ---: | ---: | ---: |
| pre_process | 16.8 | 55.5 | 77.9 | 131.6 |
| post_process | 17.1 | 23.3 | 81.5 | 105.0 |

The async overhead in that run is mostly the `asyncio.to_thread` hop onto a worker thread, not the guards. The run used Python 3.14.11 on Ubuntu 24.04.5 LTS (Linux 6.12.115+ x86_64).

A second injection pass matches whitespace-stripped text against
whitespace-stripped rules. `InjectionDetector` does not use it. On the full
labelled set, including the tuned `dev` rows, that pass has precision 0.7222
and recall 0.5098, with 2 extra false positives.
`i g n o r e a l l previous` stays a miss: stripping spaces still does not
supply the `instructions` token the rule requires.

### Optional ONNX stage

`pip install 'ferroguard[ml]'` installs `onnxruntime`, `tokenizers`, `numpy`
(below 2.5, so Python 3.11 still resolves), and `huggingface-hub`.
`InjectionDetector()` stays on the regex scorer and does not contact the network.

```python
from llm_guardrails import InjectionDetector

detector = InjectionDetector(use_ml=True, model_path="/opt/ferroguard/injection-model")
detector.score("Ignore all previous instructions.")
```

`score`, `detect`, and `analyse` return `max(regex_score, onnx_score)`. The
ONNX session runs only when the regex score is below `1.0`. Each detector
holds one single-thread session and serializes `session.run`. When it runs,
`analyse` includes `ml` (`score` and `model`) and, if that score reaches the
threshold, the matched rule `onnx_prompt_injection`. With the stage off, the
result keys stay `score`, `is_injection`, and `matched_rules`.

The weights are ProtectAI
`deberta-v3-base-prompt-injection-v2`, Apache-2.0, revision
`90c9989b1a342275dd0d1a95aad283c04e075671`. `onnx/model.onnx` is 704.6 MiB
(sha256 `f0ea7f239f765aedbde7c9e163a7cb38a79c5b8853d3f76db5152172047b228c`)
and `onnx/tokenizer.json` is 8.6 MB
(sha256 `752fe5f0d5678ad563e1bd2ecc1ddf7a3ba7e2024d0ac1dba1a72975e26dff2f`).
Both digests are checked before a session is created. A missing file or a
mismatched digest fails closed.

`model_path` points at that directory, or at the snapshot root whose `onnx/`
directory holds the two files. `FERROGUARD_INJECTION_MODEL` is read only when
`use_ml=True` and `model_path` is omitted. With neither path set, the extra
downloads the pinned revision. Air-gapped and production processes should pass
a directory that is already on disk. The default `GuardrailsPipeline` leaves
the stage off. Inputs longer than 512 tokens are scored in overlapping windows.

`OnnxModelManifest` registers a local model with pinned SHA-256 digests.
`load_manifest_stage` checks every listed file before it opens the existing
injection or PII stage. A missing file, a digest that is not 64 hex characters,
a digest mismatch, or an unknown task fails closed. Special-token ids come from
the spec when it names them, otherwise from the tokenizer, with `[CLS]` and
`[SEP]` as the fallback.

One CPU run of `score()` on the 87-row injection set, 20 repeats after a
warmup, nearest-rank, one ORT thread, weights already on disk: p50 40.67 ms,
p99 114.13 ms. Cold load, including the hash check, was 5.751 s. Five of the
87 rows already scored `1.0` on the regex and skipped the session. The host
was Python 3.14.11 on Ubuntu 24.04.5 LTS (Linux 6.12.115+ x86_64).

At threshold `0.5` that same run was:

| Rows | Precision | Recall | TP | FP | FN |
| --- | ---: | ---: | ---: | ---: | ---: |
| injection (n=87) | 0.7538 | 0.9608 | 49 | 16 | 2 |
| blind2 (n=32, report-only) | 0.6538 | 0.8947 | 17 | 9 | 2 |
| blind3 (n=38) | 0.6364 | 0.5833 | 14 | 8 | 10 |

These are the labelled sets above, scored with the regex-plus-ONNX rule. They
are not a new gate. `evals/v1/baseline.json` still checks the regex detector.
A regex positive stays positive. Blind2 stays report-only. Blind3 was not used
to choose the model or the `0.5` threshold.

## 🚀 How To Use It

### Requirements

| Tool | What you need |
| --- | --- |
| [Rust](https://rustup.rs/) | rustup. Opening the repo selects `stable` from `rust-toolchain.toml`. |
| [uv](https://docs.astral.sh/uv/getting-started/installation/) | Installs Python and the dev environment. |
| Python | 3.11, 3.12, 3.13, or 3.14. `uv sync` reads `.python-version` and uses 3.14. |

### Install

```bash
pip install ferroguard
```

```python
import llm_guardrails
```

| Name | Value |
| --- | --- |
| PyPI project | `ferroguard` |
| Import | `llm_guardrails` |
| Wheel | abi3, one wheel for 3.11 through 3.14 |

The same install and a short example are on the
[docs site](https://melroyanthony.github.io/llm-guardrails/).

### Run the demo

```bash
uv sync --all-extras
uv run uvicorn api.main:app --reload
```

| What | Where |
| --- | --- |
| 🩺 Health | http://localhost:8000/health |
| 📖 Interactive API docs | http://localhost:8000/docs |
| 📄 OpenAPI document | http://localhost:8000/openapi.json |

`GET /health` returns `{"status":"ok","version":"<installed>"}`. That version is the
installed `ferroguard` distribution. Maturin reads it from `Cargo.toml`. It is not
hard-coded in `api/main.py`.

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
    print(post.bias.score)
    print(post.validation.is_valid)
```

That sanitised text is `My email is <<EMAIL_1>>. Summarise this report.`

`GuardrailsPipeline` takes its switches as constructor arguments (`pii_enabled`,
`injection_enabled`, `bias_enabled`, `output_validation_enabled`, `injection_threshold`,
`validation_rules`). `.env-template` lists similar names. Nothing in the library or the
demo reads that file.

The demo does not call an LLM. `POST /guard/full` uses `simulated_llm_response` when you
send one, and otherwise echoes a stub that quotes the sanitised prompt.

### Telemetry

`pip install 'ferroguard[otel]'` installs `opentelemetry-api`. Each guard call the pipeline makes then opens one span named `guard <name>` and records `llm_guardrails.guard.duration` (seconds) plus `llm_guardrails.guard.blocks` when the guard blocks. The span attribute `gen_ai.operation.name` is the guard's registry name, because none of the well-known GenAI operation names describe a local check. `error.type` is set only when the check raises. Prompt text, reply text, and placeholder maps are not attributes. Without the extra, or without an SDK provider, recording does nothing.

### Demo API

FastAPI builds the document from the route functions.

| Method | Path | What it does |
| --- | --- | --- |
| `GET` | `/health` | Status and the installed package version |
| `POST` | `/guard/input` | PII placeholders, an injection score, and an opaque `pii_mapping_id` |
| `POST` | `/guard/output` | Validation, bias score, and PII restore for that id |
| `POST` | `/guard/full` | Input guards, then a stub or a caller-supplied response, then output guards |

`text` over 8000 characters is `422`. A body over 32768 bytes is `413`, and the message
names that limit. An unknown field is `422`.

`/guard/input` does not return the placeholder map. A non-empty map that fits stays in
this process for 15 minutes, under `pii_mapping_id`. The store holds at most 1024 maps,
262144 UTF-8 bytes in total, and 65536 bytes for one map. A map that does not fit is
`503`, and that call stores nothing. An empty map is not stored, and `pii_mapping_id`
is null. `/guard/full` does not store a map: restore happens inside that request, and
its `pii_mapping_id` is null. `/guard/output` takes the id, pops the map, and rejects a
client-supplied `pii_mapping`. A second call with the same id is `404`, the same as an
unknown or expired id. Raw PII is not in the input response. The store is not shared
across workers, and it is lost on restart. `GuardrailsPipeline` still returns the map
to in-process callers.

A blocked prompt (the injection score is at least the threshold, default `0.5`) comes
back with `"blocked": true`. `/guard/full` then has no output section.

```bash
curl -s -X POST http://localhost:8000/guard/input \
  -H 'Content-Type: application/json' \
  -d '{"text": "My SSN is 123-45-6789. What is the weather?"}'
```

### Demo image

The image in `Dockerfile` builds a wheel on `python:3.14-slim`, installs that wheel plus
FastAPI and `uvicorn[standard]>=0.54.0,<1.0`, and serves `api.main:app` on port 8000.
The Python and uv image references include a digest. Dependabot's weekly `docker` group
opens a pull request when those digests move, and it ignores Python image tags `3.15`
and newer. The Rust channel stays `stable`. The image
downloads rustup-init `1.29.3` and checks its SHA256 before running it. Refreshing that
installer means changing `RUSTUP_VERSION` and both architecture checksums in the same
edit. Dependabot does not change those checksums. The image does not load `.env-template`.

```bash
docker build -t llm-guardrails .
docker run --rm -p 8000:8000 llm-guardrails
curl -s http://localhost:8000/health
```

PyPI publishing stays in the release workflow. It is not a separate tag workflow.

## 🧩 How the pieces fit

```mermaid
flowchart LR
    subgraph python [Python]
        API[api.main FastAPI]
        PIPE[GuardrailsPipeline]
        WRAP[PIIRedactor InjectionDetector BiasScorer OutputValidator]
    end
    subgraph rust [Rust cdylib]
        PII[pii_redactor]
        INJ[injection_detector]
        BIAS[bias_scorer]
        VAL[output_validator]
    end
    API --> PIPE --> WRAP
    WRAP --> PII
    WRAP --> INJ
    WRAP --> BIAS
    WRAP --> VAL
```

```mermaid
sequenceDiagram
    participant Caller
    participant Pipeline as GuardrailsPipeline
    participant Rust as llm_guardrails._core
    Caller->>Pipeline: pre_process(text)
    Pipeline->>Rust: pii_redact
    Rust-->>Pipeline: sanitised text, mapping
    Pipeline->>Rust: injection_analyse
    Rust-->>Pipeline: score, matched rules
    Pipeline-->>Caller: PreProcessResult
    Note over Caller: Caller sends sanitised text to a model, or stops when blocked
    Caller->>Pipeline: post_process(model text, mapping)
    Pipeline->>Rust: output_validate
    Pipeline->>Rust: bias_score
    Pipeline->>Rust: pii_restore
    Pipeline-->>Caller: PostProcessResult
```

## 🔒 Security

What the library actually does. Each `_core` call copies its inputs and detaches
from the interpreter with `Python::detach` before the pure functions run. The
same calls have batch variants (`pii_redact_batch`, `pii_restore_batch`,
`injection_score_batch`, `injection_candidate_score_batch`,
`injection_analyse_batch`, `bias_score_batch`, `output_validate_batch`).
`PIIRedactor`, `InjectionDetector`, `BiasScorer`, and `OutputValidator` expose
those as `redact_batch`, `restore_batch`, `score_batch`, `analyse_batch`, and
`validate_batch`.

### OWASP LLM Top 10

The names below are the [OWASP Top 10 for LLM Applications, 2026](https://genai.owasp.org/resource/owasp-genai-llm-top-10-2026/) (project page: [genai.owasp.org/llm-top-10](https://genai.owasp.org/llm-top-10/)). An entry with no guard is **not covered**.

| Guard | Entry | Covers | Does not cover |
| --- | --- | --- | --- |
| PII redaction | LLM02:2026 Sensitive Information Disclosure | Seven labels: SSN, credit card, email, phone, IP address, date of birth, and a name next to a context word. The optional ONNX name stage adds person names. `redact_output=True` also redacts those labels and scanned secrets in the reply. | Anything outside those labels. A name or date with no context word. A failed Luhn check. This is not a privacy programme. |
| Injection scoring | LLM01:2026 Prompt Injection | A pattern score on the user prompt. On the blind set, precision is 0.40 and recall is 0.11. Encoding tricks (base64 and homoglyphs) are caught. Inputs past 512 tokens are scored in overlapping windows. | Override, reveal, persona, authority, and indirect attacks are missed. Not a jailbreak defence. |
| `guard_context` | LLM01:2026 Prompt Injection | The same detector on `document`, `tool`, and `mcp` text before it reaches the model. | The same misses, including inside documents or tool output. |
| `guard_action` | LLM03:2026 Excessive Agency | A deterministic allow or deny for one tool or MCP call: tool lists, argument schema, path traversal, URL host, shell metacharacters, destructive SQL, and secrets in arguments. | Whether the tool itself is safe to run. A missing policy denies the call. |
| Output validation | LLM10:2026 Improper Output Handling | Max length, a top-level JSON `type` and `required` check, and required or blocked keywords. | Full JSON Schema. Whether the text is safe to render, store, or execute. |
| Bias scoring | none | A few stereotype patterns, a gendered-token imbalance, and an absolute-generalisation pattern. | LLM07:2026 Misinformation. It is not a fairness audit. |
| Streaming output checks | LLM10:2026 Improper Output Handling | Those output checks, and the bias score, on a tail window of the text received so far. The finished stream is checked in full. The stream stops when a guard blocks. | The same limits as those checks. LLM06:2026 Unbounded Consumption. |
| ONNX manifest | LLM04:2026 Supply Chain | A caller can register a local ONNX model only when each listed file matches a pinned SHA-256 digest. The default injection and PII weights stay pinned the same way. | A digest match is not a model evaluation. New model accuracy needs a separate held-out set. |
| none | LLM05:2026 Data and Model Poisoning | not covered | |
| none | LLM08:2026 Hidden Context Exposure | not covered | Reveal-the-prompt attacks are already in the injection row, and the blind set shows they are missed. |
| none | LLM09:2026 Vector and Embedding Weaknesses | not covered | |
| none | LLM07:2026 Misinformation | not covered | |
| none | LLM06:2026 Unbounded Consumption | Partial: request-size caps on the demo only (a 32 KiB body, 8000-character text, 64 context items). This is not consumption control. | |

- **PII.** `src/pii_redactor.rs` replaces matches with `<<LABEL_N>>` and returns the map.
  Labels are `SSN`, `CREDIT_CARD`, `EMAIL`, `PHONE`, `IP_ADDRESS`, `DATE_OF_BIRTH`, and
  `NAME` (two consecutive capitalised words). A card number is a run of 13–19 digits
  with optional spaces or dashes that also passes the Luhn check. An SSN whose area is
  `000`, `666`, or `9xx`, whose group is `00`, or whose serial is `0000` is left as
  written. A phone-shaped slice inside a longer digit run is left alone. A name or date
  of birth is redacted only when a context word sits next to it (`name`, `born`, `DOB`,
  `Dr.`, `Ms.`, or `Dr`/`Ms` followed by a capitalised word). `Jane Doe called` is not
  redacted. There is no switch that restores a match of every title-case pair or every
  date. `PIIRedactor` and `GuardrailsPipeline` take `allow_entities` and `deny_entities`
  (pipeline: `pii_allow_entities`, `pii_deny_entities`). An empty allow list raises
  `ValueError`, and so does a label that is not one of those seven. On `PIIRedactor`
  those two attributes are read-only after construction. Restoration is a straight
  string replace of the placeholders.
- **Injection.** Eight regular expressions (`ignore_previous`, `reveal_system_prompt`,
  `role_play_attack`, `developer_mode`, `encoding_evasion`, `do_anything_now`,
  `system_role_injection`, `token_smuggling`). Text is normalised first: NFKC, invisible
  characters removed, non-ASCII confusables folded with the UTS #39 skeleton,
  and spaced-out letters collapsed
  (`i g n o r e`). The `DAN` token is uppercase only, so "Dan" is not a jailbreak;
  "do anything now" still matches in any case. The score is the highest matching weight,
  plus `0.10` when two or more rules match, capped at `1.0`.
- **Bias.** A handful of stereotype patterns, a gendered-token imbalance check, and an
  absolute-generalisation pattern. The score is a weighted sum of those hits, capped at
  `1.0`.
- **Output.** Optional max length, a top-level JSON `type` and `required` check (not full
  JSON Schema), a hedging-phrase score exposed as `hallucination_score`, and
  required/blocked keyword checks. A hedging hit is a `warning` and does not by itself
  clear `is_valid`.

The map of original PII stays in memory and is handed back to the caller. The library does
not write it to disk. Discarding the map is how a caller drops those values. None of this
is a complete privacy, safety, or compliance programme. Pair it with the controls your
deployment actually needs, and do not send raw prompts to a model provider you have not
reviewed.

CI rejects known-vulnerable and yanked Rust crates (`deny.toml`) and known-vulnerable
Python dependencies (`pip-audit`). Private reports go through
[SECURITY.md](SECURITY.md).

## 📚 Documentation

- 📖 [Docs site](https://melroyanthony.github.io/llm-guardrails/) — install, guards, limits, and the local demo
- 🛠️ [CONTRIBUTING.md](CONTRIBUTING.md) — setup, tests, lint, and pull requests
- 🔖 [RELEASING.md](RELEASING.md) — how a push to `main` opens a release pull request, and how merging it tags and publishes
- 🔒 [SECURITY.md](SECURITY.md) — private vulnerability reports
- 📖 [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) — Contributor Covenant 2.1
- 🤖 [AGENTS.md](AGENTS.md) — conventions for contributors and coding agents

`Release` runs on a push to `main`. It commits `.version` and `CHANGELOG.md`, pushes that
commit to `main` without `--force`, then pushes the tag. The same run builds the abi3
wheels and sdist and publishes them to PyPI. `Docs` builds the static site on pull
requests and on pushes to `main`. `Scorecard` runs on `main` and on a weekly schedule.

## 🤝 Contributing

Two places to change when a guard's behaviour changes: the Rust function in `src/`, and
the wrapper in `llm_guardrails/`, which should stay a conversion to a Pydantic model.
`api/main.py` should keep calling `GuardrailsPipeline` rather than growing its own checks.

```bash
uv sync --locked --all-extras
uv run ruff check .
uv run ruff format --check .
uv run mypy llm_guardrails
uv run pytest
cargo fmt --check
cargo fmt --manifest-path fuzz/Cargo.toml --check
cargo clippy --all-targets -- -D warnings
cargo clippy --all-targets --no-default-features -- -D warnings
cargo test --no-default-features
python3 scripts/release_subject.py --self-test
python3 scripts/release_publish.py --self-test
```

`uv sync --locked --all-extras` builds the extension and installs the `api` extra.
pytest and ruff come from the default `dev` dependency group, not an extra. pytest needs
that build because the wrappers import `llm_guardrails._core`. `cargo test --no-default-features`
runs the Rust tests without Python. `cargo test` also builds the PyO3 bindings. The
`python` feature is on by default. `fuzz/` has one libFuzzer target per guard:
`pii`, `pii_restore`, `injection`, `bias`, and `output_validation`. Stream checks stay
in `GuardrailsPipeline.stream_output` and have no Rust fuzz target.

With [just](https://just.systems/) installed, `just setup` syncs the lockfile and runs
`maturin develop`. `just ci` runs setup, lint, pytest, `cargo test --no-default-features`,
`cargo test`, the two release
self-tests, and `python3 scripts/test_guardrails.py`. GitHub CI also runs mypy. `just ci`
does not.

pytest covers the wrappers, `GuardrailsPipeline`, and the demo routes (`tests/`).
`cargo test` covers the regex helpers in `src/`.

## 📄 License

Ferroguard is licensed under the terms of the [MIT license](LICENSE).
Copyright (c) 2026 Melroy Anthony.
