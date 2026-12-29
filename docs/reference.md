# Reference

The public import is `llm_guardrails`. These are the entry points. Behaviour that the guards leave out is on [Limits](guides/limits.md). The labelled set is on [Eval](guides/eval.md).

## Pipeline

`GuardrailsPipeline` runs the registry.

| Method | What it returns |
| --- | --- |
| `pre_process(text)` | `PreProcessResult`: sanitised text, the placeholder map, the injection result, and `blocked` |
| `post_process(text, pii_mapping=None)` | `PostProcessResult`: restored text, validation, and `blocked`. A block skips restore |
| `stream_output(chunks, mode="detect")` | Detect yields one event per chunk, then a completion event with an empty chunk and the full-text check. Holdback withholds the overlap tail until it has been scanned, and does not release that tail when the final check blocks. When `redact_output=True`, both modes hold an unstable tail, emit redacted text, and flush any held redacted tail on the completion event. `pii_restore` does not run |
| `pre_process_async`, `post_process_async`, `stream_output_async` | The same results. The async methods run the sync work with `asyncio.to_thread` |

`injection_threshold` is checked at construction. Outside 0 to 1, including NaN, is `ValueError`. A bool or a non-number is `TypeError`.

## Context

`guard_context(items, threshold=0.5)` scores each `document`, `tool`, or `mcp` item with the injection detector. `guard_context_async` matches it. The result still sets `blocked` when any item is an injection. That is separate from pipeline injection scoring, which is advisory unless `injection_blocking=True`. An unknown source, an empty text, an unknown key, or a threshold outside 0 to 1 is rejected before any score is returned.

`GuardContext` is the object a `Guard.check` receives. Its `injection_threshold` is a strict float from 0 to 1, so a bool, NaN, or an out-of-range value is a validation error. `pii_mapping` stays on that context across turns, so a later turn reuses the placeholder already stored for the same value. A new context starts with an empty map. `pre_process` sets `raw_text` to the caller input. The injection guard scores that raw text when it is set.

## Detectors

| Class | Call |
| --- | --- |
| `PIIRedactor` | `redact` returns `(text, mapping)`. The same value reuses one placeholder. `restore` puts the originals back in prose, and leaves placeholders inside URLs, scheme-less links, Markdown links or images, Markdown reference definitions, HTML attributes, and `<script>` or `<style>` bodies |
| `InjectionDetector` | `score`, `detect`, and `analyse`. A per-call `threshold` uses the same 0 to 1 check. `use_ml=True` adds the optional experimental ONNX stage; `model_path` or `FERROGUARD_INJECTION_MODEL` is the local weight directory |
| `OutputValidator` | `validate(text, rules)` checks max length, a top-level JSON `type` and `required`, and keywords. The hedging score is `hedging_score` |

Each call has an `_async` variant, and all but `detect` have `_batch`. Each `_core` call copies its inputs and detaches from the interpreter with `Python::detach` before the pure functions run. The batch entry points are `pii_redact_batch`, `pii_restore_batch`, `injection_score_batch`, `injection_candidate_score_batch`, `injection_analyse_batch`, and `output_validate_batch`. `PIIRedactor`, `InjectionDetector`, and `OutputValidator` expose those as `redact_batch`, `restore_batch`, `score_batch`, `analyse_batch`, and `validate_batch`.

## Registry

`GuardRegistry.builtins()` registers `pii`, `injection`, `output_validation`, and `pii_restore`. Injection scoring is advisory unless `injection_blocking=True`. `use_ml=False` is the default. `injection_model_path` and `pii_model_path` select the two ONNX directories when `use_ml=True`. `pipeline.register` adds a `Guard`. `check(text, context=...)` returns a `GuardResult`. A result with `blocks` true and `passed` false stops the rest of that stage.
