# Guards

`GuardrailsPipeline` runs the guards in-process. Construct it with the switches you want. Nothing in the library reads `.env-template`.

| Switch | Default | What it does |
| --- | --- | --- |
| `pii_enabled` | `True` | Redact on the way in, restore on the way out |
| `injection_enabled` | `True` | Score patterns in the sanitised prompt |
| `bias_enabled` | `True` | Score a few bias patterns in the reply |
| `output_validation_enabled` | `True` | Apply `ValidationRules` to the reply |
| `injection_threshold` | `0.5` | Block when the injection score reaches this. A value outside 0 to 1, including NaN, raises `ValueError` at construction. A bool or a non-number raises `TypeError`. |
| `pii_allow_entities` | `None` | When set, only these labels are redacted |
| `pii_deny_entities` | `None` | Labels that are never redacted |
| `use_ml` | `False` | Load the optional ONNX injection and PII stages. `False` does not import `ferroguard[ml]` |
| `injection_model_path` | `None` | Local DeBERTa directory. Requires `use_ml=True` |
| `pii_model_path` | `None` | Local DistilBERT directory. Requires `use_ml=True` |
| `action_policy` | `None` | Tool-call policy for `guard_action`. Omitted means `guard_action` denies every call |

`allow_entities` and `deny_entities` are read-only after construction. An empty allow list raises `ValueError`. A denied label wins when it is also allowed. Unknown labels raise `ValueError`.

## PII

Placeholders look like `<<EMAIL_1>>` and `<<PHONE_1>>`. The mapping is `{placeholder: original}` from `pre_process`. Pass that mapping to `post_process` when you want the original values back.

SSNs whose area is `000`, `666`, or `9xx`, whose group is `00`, or whose serial is `0000` are left alone. A name or date of birth is redacted only beside a context word such as `name`, `born`, `DOB`, `Dr.`, or `Ms.`. `Jane Doe called` is not redacted.

## Injection

`pre.injection.score` is a float. `pre.blocked` is true when that score is at least the threshold. `matched_rules` names the patterns that fired. A low score is not a guarantee that the prompt is harmless.

`InjectionDetector(use_ml=True, model_path=...)` adds the optional ONNX stage from `ferroguard[ml]`. `score`, `detect`, and `analyse` then return `max(regex_score, onnx_score)`, and the session runs only when the regex score is below `1.0`. Inputs longer than 512 tokens are scored in overlapping windows and the window scores are combined with a max. `GuardrailsPipeline(use_ml=True)` turns that stage on for the built-in injection guard and the PII NER stage. `injection_model_path` and `pii_model_path` are separate directories. The default pipeline stays on the regex scorers. See [Eval](eval.md) for the pinned models and the held-out rates.

`guard_context()` scans text that is not the user prompt: a retrieved document (`source="document"`), a tool result (`source="tool"`), or an MCP payload (`source="mcp"`). Each item also has `text` and an optional `id`. The result is one `InjectionResult` per item, from the same detector and the same threshold, plus `blocked` when any item is an injection. It does not add rules. On the blind set in the README, injection precision is 0.40 and recall is 0.11: the guard catches encoding tricks and misses override, reveal, persona, authority, and indirect attacks. A document or tool result with those shapes is missed the same way. Empty text, a non-string, an unknown key, and any other source label are rejected. A threshold outside 0 to 1, including NaN, is rejected.

## Output

`GuardrailsPipeline(redact_output=True)` also redacts PII and secrets in the model reply, then restores the input placeholders. The default leaves that reply alone apart from restore. `post.validation.is_valid` and `post.bias.score` describe the reply you passed in. The validator checks a small rule set, including top-level JSON `type` and `required` when you ask it to. It is not a full JSON Schema validator. The bias scorer looks for a few patterns. A score of `0.0` only means those patterns did not fire.

## Actions

`guard_action(call)` checks one tool or MCP call and returns `allowed` plus `reasons`. The call is a dict with `tool`, an `arguments` object, and an optional MCP `server`. Deny lists win over allow lists. A missing policy, a malformed call, a path with `..`, a private or non-allowlisted URL host, a shell metacharacter, destructive SQL, or a secret in an argument is denied. `guard_action_async` matches the sync result. The default registry does not add an action guard, so `pre_process`, `post_process`, and `stream_output` stay unchanged.

## Your own guard

A pipeline keeps its checks in a `GuardRegistry`. The default registry has `pii`, `injection`, `output_validation`, `bias`, and `pii_restore`. Pass `registry=GuardRegistry()` to start empty, or call `pipeline.register` with a `Guard` subclass. Input guards run in registration order during `pre_process`. A guard that sets `blocks=True` and `passed=False` stops the rest of that call and sets `pre.blocked`. Custom stateful `Guard`s must be thread-safe, because the async path runs them on the default thread pool.

`stream_output` feeds chunks of a model reply to the output guards, except `pii_restore`. The default mode is `detect`: each chunk is yielded as it arrives, and the event `text` is the concatenation so far. `mode="holdback"` keeps an overlap tail unreleased until the next chunk or the end of the stream, and scans that tail before releasing it. Each chunk scans a tail window of the new chunk plus that overlap, so a keyword split across the boundary is still seen when it fits in the overlap. `max_length` uses the accumulated byte length. A required keyword fails until a tail window has contained it. When the source ends, detect yields one more event with an empty chunk and the full-reply check. A chunk event is not rewritten after it is yielded. Builtin output validation records the result and does not stop the stream. When a guard blocks, the iterator yields that chunk's event and stops before it reads the next chunk. `stream_output_async` does the same for an async or plain iterator and runs each check off the event loop. The sync stream, the async plain-iterator path, and an async source all close the caller's source only on that block or on the consumer's `close`/`aclose`. A stream that runs to the end leaves the source open. A chunk that is not `str` raises `TypeError`. If a guard raises mid-stream, the source is left open. That follows from closing the source only on a block or a consumer close. Cancelling the consumer while a plain-iterator `next()` is still running on the worker thread gives `CancelledError`, not `GeneratorExit`. The source is not closed, and that `next()` runs until it returns. With a sync-generator source, a later `close()` can raise "generator already executing". That limit is only on `stream_output_async`. The sync stream has no worker thread. The other public guard and pipeline methods have `_async` variants with the same results. Call `post_process` when you want the placeholder map applied to the finished reply.

```text
Noted.
True
0.0
```
