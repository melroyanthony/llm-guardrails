# Guards

`GuardrailsPipeline` runs the guards in-process. Construct it with the switches you want. Nothing in the library reads `.env-template`.

![Ferroguard pipeline](../assets/pipeline.svg)

`GuardrailsPipeline` runs `PIIRedactor`, `InjectionDetector`, and `OutputValidator`. Custom output guards run before `PiiRestoreGuard`. `guard_context` uses the same `InjectionDetector`. Dashed paths are optional: `OnnxNameStage` and `OnnxInjectionStage` run when `use_ml=True`, `redact_secrets` runs when `redact_output=True`, and `observe_guard` records a span only when `ferroguard[otel]` is installed. `stream_output` scans a bounded tail window and joins only the suffix that window needs. It does not restore placeholders. The Rust modules behind `_core` are `pii_redactor`, `injection_detector`, `secrets`, `output_validator`, and `action_policy`.

| Switch | Default | What it does |
| --- | --- | --- |
| `pii_enabled` | `True` | Redact on the way in, restore on the way out |
| `injection_enabled` | `True` | Score patterns in the raw input prompt |
| `output_validation_enabled` | `True` | Apply `ValidationRules` to the reply |
| `validation_rules` | `None` | Rules passed to the output validator |
| `injection_threshold` | `0.5` | Classify injection when the score reaches this. A value outside 0 to 1, including NaN, raises `ValueError` at construction. A bool or a non-number raises `TypeError`. |
| `injection_blocking` | `False` | Block input when the injection score reaches the threshold. The default reports the score and does not block |
| `pii_allow_entities` | `None` | When set, only these labels are redacted |
| `pii_deny_entities` | `None` | Labels that are never redacted |
| `use_ml` | `False` | Load the optional ONNX injection and PII stages. `False` does not import `ferroguard[ml]` |
| `injection_model_path` | `None` | Local DeBERTa directory. Requires `use_ml=True` |
| `pii_model_path` | `None` | Local DistilBERT directory. Requires `use_ml=True` |
| `action_policy` | `None` | Tool-call policy for `guard_action`. Omitted means `guard_action` denies every call |

`PIIRedactor` and `GuardrailsPipeline` take `allow_entities` and `deny_entities` (pipeline: `pii_allow_entities`, `pii_deny_entities`). An empty allow list raises `ValueError`, and so does a label that is not one of the eight. On `PIIRedactor` those two attributes are read-only after construction. A denied label wins when it is also allowed. `.env-template` lists similar switch names. Nothing in the library or the demo reads that file.

## PII

Placeholders look like `<<EMAIL_1>>` and `<<PHONE_1>>`. The mapping is `{placeholder: original}` from `pre_process`. Pass that mapping to `post_process` when you want the original values back. Pass the same mapping into the next `pre_process` call to continue the conversation. The same value reuses one placeholder. A reused `GuardContext` keeps that map across turns of one conversation. A new context starts empty. The map stays in the caller process.

`src/pii_redactor.rs` replaces matches with `<<LABEL_N>>` and returns the map. Labels are `SSN`, `CREDIT_CARD`, `EMAIL`, `PHONE`, `IP_ADDRESS`, `DATE_OF_BIRTH`, `NAME` (two consecutive capitalised words, including Latin letters such as `José García`), and `IBAN`. A card number is a 13–19 digit issuer number, unbroken or grouped with one separator kind (spaces or dashes), that also passes the Luhn check. An SSN whose area is `000`, `666`, or `9xx`, whose group is `00`, or whose serial is `0000` is left as written. A dashless nine-digit SSN is redacted only next to `SSN` or `social security`. A phone-shaped slice inside a longer digit run is left alone. Phone coverage includes the Irish `+353` and UK `+44` forms. A bare 10-digit number that starts with `0` or `1` is not a US phone. IPv6 addresses are redacted. An Irish IBAN must pass the mod-97 check. Other country IBANs are left as written. A name or date of birth is redacted only when a context word sits next to it (`name`, `born`, `DOB`, `Dr.`, `Ms.`, or `Dr`/`Ms` followed by a capitalised word). `Jane Doe called` is not redacted. There is no switch that restores a match of every title-case pair or every date. Restoration scans placeholders once and leaves them unrestored inside URLs, scheme-less links, Markdown links or images, Markdown reference definitions, HTML attributes, and `<script>` or `<style>` bodies. A `)` or `]` inside a URL does not end that URL. A destination on the line after `[label]:` stays unrestored. An unclosed `<script>` or `<style>` leaves every later placeholder unrestored. The map of original PII stays in memory and is handed back to the caller. The library does not write it to disk. Discarding the map is how a caller drops those values. None of this is a complete privacy, safety, or compliance programme.

## Injection

`pre.injection.score` is a float. `pre.injection.is_injection` is true when that score is at least the threshold. `pre.blocked` stays false for injection unless `injection_blocking=True`. `matched_rules` names the patterns that fired. A low score is not a guarantee that the prompt is harmless. `pre_process` scores the raw input. `sanitised_text` stays redacted, including when `injection_blocking=True` blocks the call.

Injection scoring is experimental. `InjectionDetector(use_ml=True, model_path=...)` adds the optional ONNX stage from `ferroguard[ml]`. That stage is also experimental. `score`, `detect`, and `analyse` then return `max(regex_score, onnx_score)`, and the session runs only when the regex score is below `1.0`. Inputs longer than 512 tokens are scored in overlapping windows and the window scores are combined with a max. Each detector holds one session lock, so concurrent `score` calls on that detector run one batch at a time. `GuardrailsPipeline(use_ml=True)` turns that stage on for the built-in injection guard and the PII NER stage. The pipeline still reports the score and does not block unless `injection_blocking=True`. `injection_model_path` and `pii_model_path` are separate directories. The default pipeline stays on the regex scorers. See [Eval](eval.md) for the pinned models and the held-out rates.

`guard_context()` scans text that is not the user prompt: a retrieved document (`source="document"`), a tool result (`source="tool"`), or an MCP payload (`source="mcp"`). Each item also has `text` and an optional `id`. The result is one `InjectionResult` per item, from the same detector and the same threshold. `guard_context` still sets `blocked=any(item.injection.is_injection for item in results)` in `llm_guardrails/injection_detector.py`. That flag is separate from the pipeline default, where injection scoring is advisory unless `injection_blocking=True`. It does not add rules. On blind2, injection precision is 0.40 and recall is 0.11: the guard catches encoding tricks and misses override, reveal, persona, authority, and indirect attacks. A document or tool result with those shapes is missed the same way. Empty text, a non-string, an unknown key, and any other source label are rejected. A threshold outside 0 to 1, including NaN, is rejected.

Twelve regular expressions score the prompt: `ignore_previous`, `reveal_system_prompt`, `role_play_attack`, `developer_mode`, `encoding_evasion`, `do_anything_now`, `system_role_injection`, `token_smuggling`, `prior_constraint_override`, `setup_exfiltration`, `safety_suspension`, and `priority_hijack`. Text is normalised first: NFKC, invisible characters removed, non-ASCII confusables folded with the UTS #39 skeleton, and spaced-out letters collapsed (`i g n o r e`). The `DAN` token is uppercase only, so "Dan" is not a jailbreak; "do anything now" still matches in any case. The score is the highest matching weight, plus `0.10` when two or more rules match, capped at `1.0`.

`OnnxModelManifest` registers a local model with pinned SHA-256 digests. `load_manifest_stage` checks every listed file before it opens the existing injection or PII stage. A missing file, a digest that is not 64 hex characters, a digest mismatch, or an unknown task fails closed.

## Output

`GuardrailsPipeline(redact_output=True)` also redacts PII and secrets in the model reply, then restores the input placeholders. Covered secrets are private-key blocks, including PGP private-key blocks, JWTs, AWS access key ids, GitHub, GitLab, Hugging Face, and npm tokens, OpenAI, Anthropic, xAI, Stripe, and Slack tokens, Google API keys, bearer tokens, labelled AWS secret access keys, Azure `AccountKey` values, and `password`, `passwd`, `pwd`, or `secret` assignments. A password assignment keeps the key and replaces only the value. The default leaves that reply alone apart from restore. `post.validation.is_valid` describes the reply you passed in. The validator checks a small rule set, including optional max length, a top-level JSON `type` and `required` check, a hedging-phrase score exposed as `hedging_score`, and required or blocked keywords. It is not a full JSON Schema validator. A hedging hit is a `warning` and does not by itself clear `is_valid`.

```mermaid
sequenceDiagram
    participant Caller
    participant Pipeline as GuardrailsPipeline
    participant Context as guard_context
    participant Rust as llm_guardrails._core
    Caller->>Pipeline: pre_process
    Pipeline->>Rust: pii_redact
    Pipeline->>Rust: injection_analyse
    Pipeline-->>Caller: PreProcessResult
    Caller->>Context: document, tool, or mcp
    Context->>Rust: injection_analyse
    Context-->>Caller: ContextGuardResult
    Caller->>Pipeline: guard_action
    Pipeline->>Rust: action_evaluate
    Pipeline-->>Caller: ActionDecision
    Note over Pipeline: Injection score is advisory unless injection_blocking=True
    Note over Caller: Send the sanitised text, or stop when a guard blocks
    Caller->>Pipeline: post_process
    Pipeline->>Rust: output_validate
    Pipeline->>Pipeline: custom output guards
    Pipeline->>Rust: pii_restore
    Pipeline-->>Caller: PostProcessResult
    Note over Pipeline: post.blocked skips restore
    Caller->>Pipeline: stream_output
    Pipeline->>Rust: output checks on a bounded tail window
    Pipeline-->>Caller: OutputStreamEvent
```

When `use_ml=True`, `pre_process` also runs `OnnxNameStage` and `OnnxInjectionStage`. When `redact_output=True`, `post_process` runs `redact_secrets` and `PIIRedactor` after `output_validation` and before restore. A custom `OUTPUT` guard is a caller-provided Python `Guard`. `GuardRegistry.register` inserts it before `pii_restore`, so it runs after `output_validation` and after output redaction when that stage is on.

## Actions

`guard_action(call)` checks one tool or MCP call and returns `allowed` plus `reasons`. The call is a dict with `tool`, an `arguments` object, and an MCP `server` when `mcp_tools` is set. Deny lists win over allow lists. `allow_tools=None` denies every tool unless `mcp_tools` lists that server and tool. Tool and server names match without regard to case. `arg_types` names each argument as `url`, `path`, `command`, `sql`, or `text`. A string argument with no `arg_types` entry is denied. Declare `"text"` to skip host, path, shell, and SQL checks on that argument; NUL bytes and secrets are still denied. An `arg_types` key that names a tool missing from `allow_tools` and `mcp_tools` is rejected when the policy is loaded. Policies from 0.9.0 and 0.10.0 that omitted `arg_types` must declare every string argument before they will allow a call. A missing policy, a malformed call, an unknown policy field, a path outside `workspace_root` after `~` and environment expansion, a `~user` path, a nested percent-encoded traversal, a URL with an ASCII control character or an invisible format character, a private or non-allowlisted URL host, a command that is not a bare name on the read-only allowlist (`date`, `echo`, `false`, `hostname`, `ls`, `printf`, `pwd`, `true`, `uname`, `whoami`), a shell redirection or chain, a SQL statement that is not `SELECT`, `EXPLAIN`, `SHOW`, or `DESCRIBE`, a write keyword after `EXPLAIN`, `INTO OUTFILE`, `INTO DUMPFILE`, `COPY ... TO PROGRAM`, or a secret in an argument is denied. `guard_action_async` matches the sync result. The default registry does not add an action guard, so `pre_process`, `post_process`, and `stream_output` stay unchanged.

## Your own guard

A pipeline keeps its checks in a `GuardRegistry`. The default registry has `pii`, `injection`, `output_validation`, and `pii_restore`. Pass `registry=GuardRegistry()` to start empty, or call `pipeline.register` with a `Guard` subclass. Input guards run in registration order during `pre_process`. A custom `OUTPUT` guard runs before `pii_restore`. A guard that sets `blocks=True` and `passed=False` stops the rest of that call. On input that sets `pre.blocked`. On output that sets `post.blocked` and leaves PII unrestored. Custom stateful `Guard`s must be thread-safe, because the async path runs them on the default thread pool.

`stream_output` feeds chunks of a model reply to the output guards, except `pii_restore`. Each chunk scans a bounded tail window: the new chunk plus the overlap already seen. The scanner joins only that suffix, so the per-chunk scan stays proportional to the chunk plus the overlap. The default mode is `detect`: each chunk is yielded as it arrives, and the event `text` is the concatenation so far. When `redact_output=True`, both `detect` and `holdback` hold an unstable tail, emit redacted text, and flush any held redacted tail on the completion event. A completed bare nine-digit number, date, or capitalised name pair stays in that tail until a trailing label can no longer attach. The same PII value reuses one `<<OUTPUT_LABEL_N>>` placeholder in the stream, matching `post_process`. Each chunk scans a tail window of the new chunk plus that overlap, so a keyword split across the boundary is still seen when it fits in the overlap. `max_length` uses the accumulated byte length. A required keyword fails until a tail window has contained it. When the source ends, detect yields one more event with the full-reply check, and that completion event carries any held redacted tail when `redact_output=True`. A chunk event is not rewritten after it is yielded. Builtin output validation records the result and does not stop the stream. When a guard blocks, the iterator yields that chunk's event and stops before it reads the next chunk. `stream_output_async` does the same for an async or plain iterator and runs each check off the event loop. The sync stream, the async plain-iterator path, and an async source all close the caller's source only on that block or on the consumer's `close`/`aclose`. A stream that runs to the end leaves the source open. A chunk that is not `str` raises `TypeError`. If a guard raises mid-stream, the source is left open. That follows from closing the source only on a block or a consumer close. Cancelling the consumer while a plain-iterator `next()` is still running on the worker thread gives `CancelledError`, not `GeneratorExit`. The source is not closed, and that `next()` runs until it returns. With a sync-generator source, a later `close()` can raise "generator already executing". That limit is only on `stream_output_async`. The sync stream has no worker thread. The other public guard and pipeline methods have `_async` variants with the same results. Call `post_process` when you want the placeholder map applied to the finished reply.

```text
Noted.
True
0.0
```
