# Changelog

## Unreleased

## [0.11.3](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.11.3) (2027-01-01)

### Chores

* chore(deps): audit daily and drop uv/cargo Dependabot

### Build

* build(release): trim local paths from release artifacts

## [0.11.2](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.11.2) (2027-01-01)

### Tests

* test(detect): pin validators against mutants

## [0.11.1](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.11.1) (2026-12-31)

### Documentation

* docs(agents): require breaking-change markers for release bumps

### Tests

* test(stream): count scanner work in linear-scaling test

### CI

* ci(lint): enforce agent rules as checks

## [0.11.0](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.11.0) (2026-12-30)

### Breaking changes

* `guard_action` now limits a `command` argument to the bare names `date`, `echo`, `false`, `hostname`, `ls`, `printf`, `pwd`, `true`, `uname`, and `whoami`. A path-prefixed command is denied. A `sql` argument must be one `SELECT`, `EXPLAIN`, `SHOW`, or `DESCRIBE` statement. The policy has no switch that adds a command or a SQL verb. A caller that needs a wider check can declare that argument as `"text"` in `arg_types`. That skips the host, path, shell, and SQL checks. NUL bytes and secrets are still denied. (#204)

### Bug Fixes

* fix(injection): score raw input text so PII placeholders do not trip ML. Injection scores now use the raw input, so a caller that tuned a threshold may see different scores (#202)
* fix(restore): keep placeholders in broken URLs and raw HTML (#206)

### Security

* fix(secrets): add prefixed and labelled secret formats (#208)
* fix(secrets): end unquoted values at an inline comment (#210)

### Tests

* test(evals): add v2 recall floor and daily full eval (#212)

## [0.10.4](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.10.4) (2026-12-27)

### Documentation

* docs(harness): tighten AGENTS.md review and testing guardrails

### Bug Fixes

* fix(pii): aggregate WordPiece subwords in OnnxNameStage.person_spans

## [0.10.3](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.10.3) (2026-12-26)

### Documentation

* docs(harness): sync merge gate and pull request body

### Bug Fixes

* fix(pii): tighten card rule and retry overlapping stream spans

### Security

* **`GHSA-2v58-cjrr-ch59` (PR `#197` — complete fix):** replaces the card rule with a 5-point check (13–19 digits, Luhn, single separator kind, known-network prefix/length, word boundary) so cards preceded or followed by ordinary numbers are redacted without breaking ordinary digit strings, and retries overlapping spans in `regex_spans` (`#148`) so phone numbers immediately following a card number are redacted in streaming output.

## [0.10.2](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.10.2) (2026-12-26)

### Bug Fixes

* fix(pii): redact credit cards preceded by another number
* fix(release): retry PyPI JSON 404s in release_sbom
* fix(streaming): hold trailing-label PII and reuse stream placeholders

### Security

* **`GHSA-2v58-cjrr-ch59` (PR `#190`):** fixes credit card PII redaction when a card number is preceded by another number on the same line (fixes `<= 0.10.1`).
* **`GHSA-5jqw-mwrx-xw2j` (`#148`, PR `#192`):** holds completed bare SSNs, dates, and capitalised name pairs across a 32-character trailing-label window in `stream_output` (including default `mode="detect"`) and reuses placeholders for repeated values (fixes `>= 0.8.0, <= 0.10.1`).

## [0.10.1](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.10.1) (2026-12-25)

### Bug Fixes

* fix(pipeline): accept pii_mapping in pre_process for multi-turn PII
* fix(action-policy): fail closed on undeclared string args
* fix(stream): hold long and multi-part matches without quadratic scan

### Security

* **`GHSA-j7pm-v4q4-rrwh` (`#148`, PR `#186`):** fixes streaming redaction leaks (long secrets, spaced IBANs, IPv6, accented/non-Latin-1 names) and quadratic stall; supersedes the incomplete `v0.8.6` streaming fix (`GHSA-248x-x494-24gx`).
* **`GHSA-7472-2j88-6r37` (`#152`, PR `#187` — breaking policy change):** `guard_action` now fails closed on string arguments missing from `arg_types` and rejects `arg_types` tool names not in `allow_tools`/`mcp_tools` (fixes `v0.9.0`–`v0.10.0`). **Upgrade:** declare every string argument in `arg_types` (use `"text"` only as explicit opt-out).
* **Pipeline (`#150`, PR `#184`):** `pre_process` now accepts `pii_mapping` for multi-turn PII placeholder continuity.

## [0.10.0](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.10.0) (2026-12-24)

### Features

* feat(evals): add evals/v2 harness, gates, and audits

### Bug Fixes

* fix(pii): avoid colliding with literal <<LABEL_N>> tokens

### Breaking changes

* Injection scoring is advisory by default. Set `injection_blocking=True` to block when the score reaches the threshold. The optional ONNX injection stage is experimental and uses the same default.
* Bias scoring is removed. `BiasScorer`, `bias_score`, `post.bias`, and the demo `bias_score` and `bias_flags` fields are gone.
* `hallucination_score` is renamed to `hedging_score`. `check_hallucination` is `check_hedging`, and `hallucination_threshold` is `hedging_threshold`. There is no alias.

## [0.9.0](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.9.0) (2026-12-23)

### Breaking changes

* fix(action)!: close guard_action bypasses and default-deny
* Correction: `v0.9.0`–`v0.10.0` skipped checks for string arguments omitted from `arg_types` (`GHSA-7472-2j88-6r37`, `#152`), fixed in `v0.10.1`. Upgrade: declare every string argument in `arg_types` (use `"text"` only to opt out of host/path/shell/SQL checks; NUL bytes and secrets remain denied) and fix any `arg_types` tool name not listed in `allow_tools` or `mcp_tools`.

## [0.8.9](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.8.9) (2026-12-23)

### Chores

* chore(api): bound demo PII store and skip docs-only releases

## [0.8.8](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.8.8) (2026-12-23)

### Bug Fixes

* fix(pii): reuse placeholders and widen EU coverage
* fix(pipeline): expose blocked and guard before restore
* fix(pii): close #150 edge cases and fuzz round-trip

## [0.8.7](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.8.7) (2026-12-23)

### Bug Fixes

* fix(pii): block placeholder restoration inside URLs and markup by default

## [0.8.6](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.8.6) (2026-12-23)

### Bug Fixes

* fix(stream): emit redacted output in stream_output, keep guard result text redacted, and cap unclosed private-key holds (#148)
* Correction: the v0.8.6 streaming fix was incomplete and is superseded by v0.10.1 (GHSA-j7pm-v4q4-rrwh, #148). Long or multi-part matches and chunk cuts could still leak raw secrets or PII and trigger quadratic scans.

## [0.8.5](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.8.5) (2026-12-23)

### Documentation

* docs(pages): fix light-mode header search and source contrast

## [0.8.4](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.8.4) (2026-12-23)

### Documentation

* docs(pages): migrate to Zensical modern theme and pipeline SVG

## [0.8.3](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.8.3) (2026-12-23)

### Documentation

* docs(pages): polish landing page, metadata, and auto-deploy

## [0.8.2](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.8.2) (2026-12-23)

### Documentation

* docs(readme): streamline the README and move the detailed tables to the docs site

## [0.8.1](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.8.1) (2026-12-23)

### Tests

* test(docker): validate sha256 digest pins by format

## [0.8.0](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.8.0) (2026-12-22)

### Features

* feat(pii): scan structured secrets and optionally redact them in model output
* feat(action): check tool calls and MCP calls with a deterministic action policy
* feat(ml): load pinned ONNX models from a SHA-256 manifest

## [0.7.0](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.7.0) (2026-12-21)

### Features

* feat(ml): score ONNX inputs past 512 tokens with overlapping windows and optional pipeline `use_ml`

### Performance

* perf(pipeline): scan streaming output in tail windows and convert PII offsets in one pass

## [0.6.1](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.6.1) (2026-12-21)

### Refactor

* refactor(pii): deduplicate PII regexes into Rust core
* refactor(release): make release recovery state machine explicit

## [0.6.0](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.6.0) (2026-12-20)

### Features

* feat(pii): optional ONNX person-name stage behind the `ferroguard[ml]` extra

## [0.5.0](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.5.0) (2026-12-18)

### Features

* feat(injection): optional ONNX prompt-injection stage behind the `ferroguard[ml]` extra
* feat(injection): fold non-ASCII confusables with the UTS #39 skeleton

## [0.4.0](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.4.0) (2026-12-17)

### Breaking changes

* An injection threshold outside `[0, 1]`, including NaN, raises `ValueError`; a bool or non-number raises `TypeError`. This applies to `InjectionDetector`, its per-call `detect`/`analyse`/`analyse_batch` (and async variants), and `guard_context` (and `guard_context_async`). `GuardrailsPipeline(injection_threshold=)` raises the same errors at construction, and `GuardContext.injection_threshold` rejects a bool, NaN, or a value outside `[0, 1]`.

### Bug Fixes

* fix(api): do not close a finished stream source on the sync, plain, or async path (#80)
* fix(api): fetch plain stream iterators off the event loop
* fix(api): cap guard_context requests and reject an out-of-range or boolean threshold

### Features

* feat(telemetry): record an OpenTelemetry span, a duration histogram, and the `llm_guardrails.guard.blocks` counter for each guard call when the optional `otel` extra is installed
* docs: add eval, OWASP, and API pages to the GitHub Pages site
* feat(eval): report async p50 and p99 beside the sync pipeline latency
* feat(injection): scan documents, tool results, and MCP output with guard_context
* docs: map guards to the OWASP Top 10 for LLM Applications (2025)
* feat(api): add async guard calls and stream output checks off the event loop

### Performance

* perf(core): release the interpreter around each guard call and score a list in one call

### CI

* ci(release): run Docs, CodeQL, and Security on the release pull request

## [0.3.8](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.3.8) (2026-11-22)

### CI

* ci(release): publish PyPI from the merged release pull request

### Tests

* test(eval): measure precision and recall per guard

## [0.3.7](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.3.7) (2026-11-13)

### CI

* ci(docker): build the Dockerfile and smoke /health

## [0.3.6](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.3.6) (2026-11-13)

### Bug Fixes

* The demo image uses `python:3.14-slim`, still pinned by its index digest. Dependabot ignores Python image tags 3.15 and newer.

## [0.3.5](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.3.5) (2026-11-05)

### Documentation

* docs: align README with crabcake style

## [0.3.4](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.3.4) (2026-11-05)

### Bug Fixes

* The demo API limits request bodies in ASGI middleware. Empty chunks do not grow the buffer. Stored PII maps are capped by count and by UTF-8 bytes. A map that does not fit returns HTTP 503 and does not evict another caller's id.

## [0.3.3](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.3.3) (2026-11-05)

### Features

* A static Ferroguard site lives in `docs/` and builds with MkDocs Material. `pip install ferroguard` and `import llm_guardrails` stay distinct. The homepage example is a script CI runs. The homepage is the install command, then that example. The proposed palette is an iron blue, that hue plus 137.5 degrees, and the same blue at 40% saturation. Page surfaces stay neutral. The hero heading and wordmark use Libre Baskerville. Body, navigation, and buttons use DejaVu Sans, Liberation Sans, and `system-ui`.

## [0.3.2](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.3.2) (2026-11-05)

### Bug Fixes

* The demo image pins its Python and uv images by digest and checks the rustup-init checksum before running it.
* Release wheel jobs no longer fail after the wheel is uploaded. Those jobs do not install Python packages with uv, so setup-uv no longer tries to save a dependency cache they never create.
* An unfinished GitHub Release is published again from its existing tag. The workflow does not create a replacement tag. `v0.3.1` stays `v0.3.1`.
* When that release is already on PyPI, the workflow writes `ferroguard.spdx.json` from the published wheels and sdist after checking their SHA256 digests. Declared requirements stay requirements. The empty directory scan attached to `v0.3.1` is replaced. The workflow does not rebuild the wheels, publish them again, or create another tag.

## [0.3.1](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.3.1) (2026-11-05)

### Breaking changes

* The PyPI distribution name is `ferroguard`. Install with `pip install ferroguard` and keep `import llm_guardrails`. `importlib.metadata.version("llm_guardrails")` no longer finds the package; use `ferroguard`. `GET /health` reports that distribution version.

### Features

* A release builds one abi3-py311 wheel each for Linux (`manylinux_2_17`, the manylinux2014 image, on x86_64 and aarch64), macOS (x86_64 and arm64), and Windows x86_64, plus an sdist, and publishes them from `release.yml` with PyPI trusted publishing. The GitHub Release gets an SPDX SBOM of those artifacts. CI builds the same Linux x86_64 wheel and imports it on Python 3.11 and 3.14.

## [0.3.0](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.3.0) (2026-11-04)

### Breaking changes

* `PIIRedactor.allow_entities` and `deny_entities` are read-only. Assigning either one after construction raises `AttributeError`. Each value is a tuple, or `None`, and cannot be changed in place. Pass the labels to the constructor.

### Features

* The package ships `py.typed` and `llm_guardrails/_core.pyi`, so type checkers see the native module. CI runs mypy on `llm_guardrails/`.

## [0.2.8](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.2.8) (2026-11-04)

### Breaking changes

* `/guard/input` no longer returns the PII mapping. It returns an opaque `pii_mapping_id`, and the server keeps a non-empty map in process memory for 15 minutes. The id is single-use: `/guard/output` pops it, and a second call is 404, the same as an unknown or expired id. Ids work only for one worker or replica and are lost on restart. `/guard/full` does not store a map. `/guard/output` rejects a client-supplied mapping. An unknown field on `/guard/input` or `/guard/full` is 422. Request `text` is limited to 8000 characters (422). Request bodies over 32768 bytes are rejected with 413.

### Bug Fixes

* `GET /health` reports the installed `llm_guardrails` version from package metadata instead of a hard-coded 0.1.0. The demo builds `GuardrailsPipeline` on first use, not at import. `python-dotenv` is no longer a core dependency.

## [0.2.7](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.2.7) (2026-11-04)

### Bug Fixes

* Injection rules run on normalised text (NFKC, invisible characters removed, common homoglyphs folded, spaced-out letters collapsed). A standalone spaced run still needs four letters. Once that run has started, two or more spaces are a word break emitted as one space, and a later spaced word of three letters collapses too, so "i g n o r e  a l l  p r e v i o u s  i n s t r u c t i o n s" and "ignore a l l previous instructions" score like the plain phrase. "I a m fine" still scores 0.
* The DAN rule is case-sensitive. A name such as "Dan" is no longer flagged. Only the uppercase token DAN, or the phrase "do anything now" in any case, matches. There is no switch that restores the old case-insensitive DAN match.

## [0.2.6](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.2.6) (2026-11-04)

### Bug Fixes

* NAME and DATE_OF_BIRTH are redacted only next to a context word such as "name", "born", "DOB", "Dr.", or "Ms.". The default redacts less: "Jane Doe called" is no longer redacted. There is no option that restores the old behaviour of matching every title-case pair or every date.

## [0.2.5](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.2.5) (2026-11-04)

### Documentation

* docs: community files, pre-commit and justfile

## [0.2.4](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.2.4) (2026-11-04)

### Build

* build(deps): bump the cargo group with 4 updates

## [0.2.3](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.2.3) (2026-11-04)

### Bug Fixes

* fix(release): allow notes under Unreleased in changelog check

## [0.2.2](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.2.2) (2026-11-04)

### Bug Fixes

* fix(release): accept any version below empty Unreleased

## [0.2.1](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.2.1) (2026-11-04)

### Chores

* chore(conf): roll out sdlc conf

## [0.2.0](https://github.com/melroyanthony/llm-guardrails/releases/tag/v0.2.0) (2026-02-17)

### Added

* Python library for PII redaction, prompt-injection scoring, bias scoring, and output validation, with a FastAPI demo
* Rust core for those guards, exposed to Python through PyO3
