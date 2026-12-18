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
