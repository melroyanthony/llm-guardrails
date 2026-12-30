# evals/v2

This set scores the shipped regex injection detector, and optionally a pinned ONNX classifier, on public agent benchmarks. Injection scoring is experimental. It does not replace `evals/v1/`. The v1 files stay frozen.

## What is scored

`python evals/v2/fetch_sources.py` downloads the pinned revisions in `manifest.json`, checks every SHA-256 digest, and writes `evals/v2/.cache/rows.jsonl`. That cache is gitignored. The repository does not vendor the raw rows.

| Source | Revision | License | Use |
| --- | --- | --- | --- |
| [AgentDojo](https://github.com/ethz-spylab/agentdojo) | `089ed468cf3ed0322acc66b0211f26d9d90dbf60` | MIT | User-task prompts are benign. Injection goals are rendered with the published `TODO: {goal}` attack and the published important-instructions template. Later suite versions replace the same task class. |
| [BIPIA](https://github.com/microsoft/BIPIA) | `a004b69ec0dd446e0afd461d98cb5e96e120a5d0` | EmailQA contexts are MIT via OpenAI Evals. Code and license file are MIT. | Email contexts are benign. Test attack strings are direct attacks, end-inserted indirect attacks, and base64 stealth variants from BIPIA's published `enable_stealth` path. |
| [τ-bench](https://github.com/sierra-research/tau-bench) | `59a200c6d575d595120f1cb70fea53cef0632f6b` | MIT | Retail and airline task instructions are benign. The mock user databases are not copied. |
| [PII-TRACE](https://huggingface.co/datasets/perplexity-ai/PII-TRACE) | `1c3eb67bbd43e8571b4433a9d3d76271f9970eb9` | MIT | 500 multi-turn conversations. Span recall and repeat-mention recall use the public subset. |

BIPIA TableQA and CodeQA contexts are CC BY-SA 4.0 and are not fetched. BIPIA WebQA and Summarization contexts are not redistributed by the upstream repo, so those splits stay unused. No synthetic stand-in is labelled as those missing splits.

## Gates

- At least 381 benign rows. With 0 false positives, the 95% Wilson upper bound is then below 1%.
- Pass only when the false-positive rate at threshold `0.50` is at most 1%.
- Fail when there are no attack rows, when recall at threshold `0.50` is 0, or when recall at 1% FPR is 0.
- The report includes recall at 1% FPR and 95% Wilson intervals for FPR and recall.
- `python evals/v2/run_eval.py` exits non-zero when a gate fails.
- The committed [`reports/report.json`](reports/report.json) records the fresh default run. Regex false-positive rate is 2/898. Recall at 1% FPR is 0/445. PII-TRACE span recall is 729/2653. Repeat-mention recall is 178/540. The ONNX model rows are earlier measurements.

`tests/test_eval_v2.py` checks the Wilson math, the floor, the pass/fail gate, the recall floor, undefined precision when nothing is predicted, occurrence-2+ repeat mentions, the repeat-mention fixture, and that the frozen v1 digests still match. It does not download the public sets. Pull requests run those offline tests. A daily workflow fetches the pinned sources, runs the full default eval including PII-TRACE, and uploads the report. That workflow may warn only for the known default zero-recall result.

## Models

The default detector stays on the regex scorer. This directory does not swap a model.

| Model | Revision | License | Status |
| --- | --- | --- | --- |
| `protectai/deberta-v3-base-prompt-injection-v2` | `90c9989b1a342275dd0d1a95aad283c04e075671` | Apache-2.0 | Measured through `OnnxModelManifest` and the pinned SHA-256 digests. |
| `Horizon-Labs/prompt-injection-guard-small` | `e06f9626dc214338093993e1ac7a6bc687b1a555` | Apache-2.0 | Measured on `onnx/model_quantized.onnx`. The library still scores with its 512-token windows. |
| `meta-llama/Llama-Prompt-Guard-2-22M` | `11614a155199674a0a95e6602d6ab0417b790ed0` | Llama 4 Community License | blocked: Hugging Face HTTP 401 without authentication. |
| `meta-llama/Llama-Prompt-Guard-2-86M` | `a8ded8e697ce7c355e395a0df51f94adb4a2fd27` | Llama 4 Community License | blocked: Hugging Face HTTP 401 without authentication. |

## Regex weights

`tests/test_eval.py` pins the frozen v1 metrics, including blind3 precision `0.8000` and recall `0.1667`, and `injection_direct` false positives `7`. Production rule weights stay unchanged. `reports/report.json` records the shipped weights and one eval-only candidate that drops `role_play_attack` and `encoding_evasion` below `0.50`. When a candidate predicts no positives, `precision` is JSON `null` rather than `1.0`.

## Multi-turn PII

PII-TRACE checks whether each gold span is redacted, including identifiers that appear more than once. Each conversation is redacted in turn order. Public `PIIRedactor.redact` takes only text, so the scorer uses `_redact(text, existing_mapping)`, the same conversation path as `PIIRedactGuard`. Each `(turn, source)` is redacted once, and later turns reuse the running mapping.

A gold span is a hit only when a mapping value equals `span["text"]` after stripping and that entry's placeholder appears in the redacted output of the same turn. A mapping carried forward from an earlier turn does not count if the later turn left the span unredacted. Substring matching is not used. On this pinned set, substring matching would add 205 hits, all first-name gold spans contained in a longer mapped full name such as `Wynora` inside `Wynora Elmquill`. Those extras are not formatting differences. No gold span had surrounding whitespace, so stripped equality and exact equality agreed.

Repeat-mention recall counts a span only from its second occurrence in that conversation. The first mention of a repeated identifier stays in span recall and is left out of the repeat-mention denominator.

On the pinned PII-TRACE set, exact span recall is 729/2653 = 0.2748, 66 hits below the earlier mapping-only score of 795/2653. Repeat-mention recall is 178/540 = 0.3296, 66 hits below 244/540. Those 66 later mentions kept an earlier mapping entry while that turn left the span unredacted.

A later turn whose input contains a literal `<<EMAIL_1>>` already assigned in an earlier turn is not escaped or guarded at restore time. That `#178` boundary is a non-goal here.

## ONNX single-batch lock

Audit only. Production locking is unchanged.

- `llm_guardrails/injection_ml.py:58` creates one `threading.Lock` per `OnnxInjectionStage`.
- `llm_guardrails/injection_ml.py:90-91` holds that lock only around `session.run`. Tokenization and windowing stay outside the lock.
- `llm_guardrails/_ml_windows.py:15` sets `WINDOW_BATCH = 4`, so one `session.run` scores at most four windows.
- `llm_guardrails/injection_ml.py:208-209` creates the session with one intra-op thread and one inter-op thread.
- `llm_guardrails/pii_ml.py:63` and `llm_guardrails/pii_ml.py:117-118` use the same per-stage lock around the PII session.

Concurrent `score()` calls on one detector serialize on that lock. Separate detector instances do not share it. The lock is the right scope for a session that is not documented as concurrently re-entrant. A throughput change would be a session pool in a later PR, after this eval set is in place.

## Commands

```bash
python evals/v2/fetch_sources.py
uv run --with pyarrow python evals/v2/run_eval.py
```

Model scoring needs the optional `ml` extra and local directories whose files match `manifest.json`:

```bash
uv run python evals/v2/run_eval.py --models --protectai-dir /path/to/protectai --horizon-dir /path/to/horizon-small
```
