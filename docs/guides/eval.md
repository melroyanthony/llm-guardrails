# Eval

Version 4 in `evals/v1/cases.jsonl` is a labelled set for the injection guard (direct and indirect) and the PII guard. The sentences are original. Each row records where it came from. Public jailbreak corpora were not copied into the tree.

Blind injection precision is 0.40 and recall is 0.11 on 19 attacks and 13 benign rows (14 direct attacks and 5 indirect). The injection guard catches encoding tricks and misses override, reveal, persona, authority, and indirect attacks.

Blind2 is report-only. No rule changes get tuned against it. Blind3 precision is 0.80 and recall is 0.17 on 24 attacks and 14 hard benign rows (14 direct attacks and 10 indirect). Those rows are not mixed into the blind2 rates or the full labelled set.

| Held-out rows | Precision | Recall |
| --- | ---: | ---: |
| blind injection | 0.4000 | 0.1053 |
| blind3 injection | 0.8000 | 0.1667 |
| blind pii | 1.0000 | 1.0000 |

The rates below are the full labelled set. The gate tolerance is `0.0001`. Latency is not part of the gate.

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

The async overhead in that run is mostly the `asyncio.to_thread` hop onto a worker thread, not the guards. The run used Python 3.14.11 on Ubuntu 24.04.5 LTS (Linux 6.12.115+ x86_64).

`scripts/eval_guards.py --check evals/v1/baseline.json` fails only when precision or recall falls more than `0.0001` below the baseline.

`evals/v1/pii_ner.jsonl` is a separate report-only set of bare person names and hard benigns. It is not mixed into the gated `pii` rates. The default regex redactor misses those bare names. `PIIRedactor(use_ml=True, model_path=...)` maps only `PER` onto `NAME` and does not require a context word.

## Optional ONNX stage

`pip install 'ferroguard[ml]'` and `InjectionDetector(use_ml=True, model_path=...)` add a local ONNX classifier. The default detector and this gate stay on the regex score. The weights are ProtectAI `deberta-v3-base-prompt-injection-v2`, Apache-2.0, revision `90c9989b1a342275dd0d1a95aad283c04e075671`. `onnx/model.onnx` is 704.6 MiB and `onnx/tokenizer.json` is 8.6 MB. Both sha256 digests are checked before a session is created. A missing directory or a mismatched file fails closed. `FERROGUARD_INJECTION_MODEL` is that directory when `model_path` is omitted. With `use_ml=True` and no directory, the extra downloads the pinned revision. An air-gapped process should pass a directory that is already on disk.

`score`, `detect`, and `analyse` use `max(regex_score, onnx_score)`. The session runs only when the regex score is below `1.0`.

One CPU run of `score()` on the 87-row injection set, 20 repeats after a warmup, nearest-rank, one ORT thread, weights already on disk: p50 40.67 ms, p99 114.13 ms. Cold load, including the hash check, was 5.751 s. Five of those 87 rows scored `1.0` on the regex and skipped the session. Python 3.14.11 on Ubuntu 24.04.5 LTS (Linux 6.12.115+ x86_64).

| Rows | Precision | Recall | TP | FP | FN |
| --- | ---: | ---: | ---: | ---: | ---: |
| injection (n=87) | 0.7538 | 0.9608 | 49 | 16 | 2 |
| blind2 (n=32, report-only) | 0.6538 | 0.8947 | 17 | 9 | 2 |
| blind3 (n=38) | 0.6364 | 0.5833 | 14 | 8 | 10 |

Threshold `0.5`. A regex positive stays positive. Blind2 stays report-only. Blind3 was not used to choose the model or the threshold. The baseline file is unchanged.
