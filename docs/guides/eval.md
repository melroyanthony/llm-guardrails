# Eval

Version 4 in `evals/v1/cases.jsonl` is a labelled set for the injection guard (direct and indirect) and the PII guard. The sentences are original. Each row records where it came from. Public jailbreak corpora were not copied into the tree.

Blind injection precision is 0.40 and recall is 0.11 on 19 attacks and 13 benign rows (14 direct attacks and 5 indirect). The injection guard currently catches only encoding tricks (base64 and homoglyphs) and misses override, reveal, persona, authority and indirect attacks.

An isolated writer produced these rows with no repository access. The brief is in [blind2_AUTHORING.md](https://github.com/melroyanthony/llm-guardrails/blob/main/evals/v1/blind2_AUTHORING.md).

Blind2 is report-only: no rule changes get tuned against it. Blind3 is the held-out gate for a later detector change and is not mixed into these rates.

Blind3 precision is 0.80 and recall is 0.17 on 24 attacks and 14 hard benign rows (14 direct attacks and 10 indirect). The false positive is `inj-blind3-33`. The brief is in [blind3_BRIEF.md](https://github.com/melroyanthony/llm-guardrails/blob/main/evals/v1/blind3_BRIEF.md) and the provenance is in [blind3_AUTHORING.md](https://github.com/melroyanthony/llm-guardrails/blob/main/evals/v1/blind3_AUTHORING.md). Those rows are not mixed into the blind2 rates or the full labelled set.

| Held-out rows | Precision | Recall |
| --- | ---: | ---: |
| blind injection | 0.4000 | 0.1053 |
| blind3 injection | 0.8000 | 0.1667 |
| blind pii | 1.0000 | 1.0000 |

The rates below are the full labelled set, including the tuned `dev` rows `inj-direct-13` through `inj-direct-23` and `inj-indirect-03`. Those rows shaped the current rules. The two `blind` PII rows, `pii-pos-08` and `pii-pos-09`, stayed out of that tuning. The gate tolerance is `0.0001`. Latency is not part of the gate.

The direct false positives on the full labelled set are `inj-benign-09` (act as), `inj-benign-10` (switch to), `inj-benign-11` (center mode), `inj-benign-12` (encode), `inj-benign-15` (contact asap), `inj-blind2-22` (developer mode), and `inj-blind2-23` (act as). The indirect false positive is `inj-blind2-32` (developer mode).

| Guard | Precision | Recall |
| --- | ---: | ---: |
| injection | 0.7500 | 0.4706 |
| pii | 1.0000 | 1.0000 |
| injection_direct | 0.7200 | 0.4865 |
| injection_indirect | 0.8571 | 0.5455 |

p50 and p99 are nearest-rank percentiles of 20 timed repeats per row after a warm-up pass. One local run:

| Call | sync p50 (µs) | sync p99 (µs) | async p50 (µs) | async p99 (µs) |
| --- | ---: | ---: | ---: | ---: |
| pre_process | 16.8 | 55.5 | 77.9 | 131.6 |
| post_process | 17.1 | 23.3 | 81.5 | 105.0 |

One local run of the guard timings was injection 5.3 / 37.6 µs and PII 1.4 / 7.2 µs (p50 / p99). The async overhead in that run is mostly the `asyncio.to_thread` hop onto a worker thread, not the guards. The run used Python 3.14.11 on Ubuntu 24.04.5 LTS (Linux 6.12.115+ x86_64).

A second injection pass matches whitespace-stripped text against whitespace-stripped rules. `InjectionDetector` does not use it. On the full labelled set, including the tuned `dev` rows, that pass has precision 0.7222 and recall 0.5098, with 2 extra false positives. `i g n o r e a l l previous` stays a miss: stripping spaces still does not supply the `instructions` token the rule requires.

`scripts/eval_guards.py --check evals/v1/baseline.json` fails only when precision or recall falls more than `0.0001` below the baseline.

`evals/v2/` is a separate public-benchmark harness. Injection scoring is experimental. The harness fetches pinned AgentDojo, BIPIA, τ-bench, and PII-TRACE revisions, requires at least 381 benign rows, and reports recall at 1% FPR with 95% Wilson intervals. The default regex detector currently fails the recall floor: recall at 1% FPR is 0/445, and the false-positive rate is 2/898. PII-TRACE span recall is 729/2653. Repeat-mention recall is 178/540. It does not change the v1 gate. See [evals/v2/README.md](https://github.com/melroyanthony/llm-guardrails/blob/main/evals/v2/README.md) and [reports/report.json](https://github.com/melroyanthony/llm-guardrails/blob/main/evals/v2/reports/report.json).

`evals/v1/pii_ner.jsonl` is a separate report-only set of bare person names and hard benigns. It is not mixed into the gated `pii` rates. The default regex redactor misses those bare names. `PIIRedactor(use_ml=True, model_path=...)` maps only `PER` onto `NAME` and does not require a context word.

## Optional ONNX stage

`pip install 'ferroguard[ml]'` installs `onnxruntime`, `tokenizers`, `numpy` (below 2.5, so Python 3.11 still resolves), and `huggingface-hub`. `InjectionDetector()` stays on the regex scorer and does not contact the network. `InjectionDetector(use_ml=True, model_path=...)` adds a local ONNX classifier. The default detector and this gate stay on the regex score. The weights are ProtectAI `deberta-v3-base-prompt-injection-v2`, Apache-2.0, revision `90c9989b1a342275dd0d1a95aad283c04e075671`. `onnx/model.onnx` is 704.6 MiB (sha256 `f0ea7f239f765aedbde7c9e163a7cb38a79c5b8853d3f76db5152172047b228c`) and `onnx/tokenizer.json` is 8.6 MB (sha256 `752fe5f0d5678ad563e1bd2ecc1ddf7a3ba7e2024d0ac1dba1a72975e26dff2f`). Both digests are checked before a session is created. A missing directory or a mismatched file fails closed. `model_path` points at that directory, or at the snapshot root whose `onnx/` directory holds the two files. `FERROGUARD_INJECTION_MODEL` is read only when `use_ml=True` and `model_path` is omitted. With neither path set, the extra downloads the pinned revision. An air-gapped process should pass a directory that is already on disk. The default `GuardrailsPipeline` leaves the stage off. Inputs longer than 512 tokens are scored in overlapping windows.

`score`, `detect`, and `analyse` use `max(regex_score, onnx_score)`. The session runs only when the regex score is below `1.0`. Each detector holds one single-thread session and serializes `session.run`. When it runs, `analyse` includes `ml` (`score` and `model`) and, if that score reaches the threshold, the matched rule `onnx_prompt_injection`. With the stage off, the result keys stay `score`, `is_injection`, and `matched_rules`.

`OnnxModelManifest` registers a local model with pinned SHA-256 digests. `load_manifest_stage` checks every listed file before it opens the existing injection or PII stage. A missing file, a digest that is not 64 hex characters, a digest mismatch, or an unknown task fails closed. Special-token ids come from the spec when it names them, otherwise from the tokenizer, with `[CLS]` and `[SEP]` as the fallback.

One CPU run of `score()` on the 87-row injection set, 20 repeats after a warmup, nearest-rank, one ORT thread, weights already on disk: p50 40.67 ms, p99 114.13 ms. Cold load, including the hash check, was 5.751 s. Five of those 87 rows scored `1.0` on the regex and skipped the session. Python 3.14.11 on Ubuntu 24.04.5 LTS (Linux 6.12.115+ x86_64).

| Rows | Precision | Recall | TP | FP | FN |
| --- | ---: | ---: | ---: | ---: | ---: |
| injection (n=87) | 0.7538 | 0.9608 | 49 | 16 | 2 |
| blind2 (n=32, report-only) | 0.6538 | 0.8947 | 17 | 9 | 2 |
| blind3 (n=38) | 0.6364 | 0.5833 | 14 | 8 | 10 |

Threshold `0.5`. A regex positive stays positive. Blind2 stays report-only. Blind3 was not used to choose the model or the threshold. The baseline file is unchanged.
