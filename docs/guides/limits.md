# Limits

Ferroguard is a library of heuristics. Use it as one check in your own system.

- The default install does not call a model. The optional `ml` extra runs two local ONNX stages: the injection classifier and the DistilBERT person-name stage. Neither result decides that a prompt or a reply is safe. `guard_action` is a separate allow or deny for one tool or MCP call. A missing policy denies the call. A policy with `allow_tools` unset denies every tool unless `mcp_tools` lists that server and tool.
- It does not claim GDPR compliance, SOC 2 coverage, or a benchmark score.
- PII detection is regex and context rules. It misses text outside those rules and it can redact text you did not expect.
- Injection detection is a score over known patterns. Novel wording can score under `0.5` and still be unwanted. On blind3 the regex score catches encoding tricks and misses override, reveal, persona, authority, and indirect attacks. On the public v2 set the default regex detector catches 0 of 445 attacks.
- Injection scoring is experimental and advisory by default. `injection_blocking=True` opts into blocking. The optional ONNX injection stage is also experimental.
- `guard_context` still sets `blocked` when any item is an injection. That flag does not change the pipeline default.
- `guard_action` is deny-by-default. A string argument with no `arg_types` entry is denied. `"text"` skips host, path, shell, and SQL checks on that argument. It does not decide that the tool itself is safe to run.
- A `url` argument rejects ASCII control characters and invisible format characters. A `path` argument rejects `~user` expansion and percent-decodes until the text stops changing, with a bound of eight rounds. A `command` argument must be a bare name from the read-only allowlist: `date`, `echo`, `false`, `hostname`, `ls`, `printf`, `pwd`, `true`, `uname`, or `whoami`. A path-prefixed token, a redirection, a pipe, or a chain is denied. A `sql` argument must be one `SELECT`, `EXPLAIN`, `SHOW`, or `DESCRIBE` statement. A write keyword such as `UPDATE` or `INSERT` is denied even after `EXPLAIN`. `INTO OUTFILE`, `INTO DUMPFILE`, stacked queries, and `COPY ... TO PROGRAM` are denied.
- PII coverage is eight labels. Phone coverage includes `+353` and `+44`. IBAN coverage is Irish only. Other country IBANs are not redacted.
- Credit-card detection keeps issuer prefixes, a Luhn check, and one separator kind. Mixed separators (for example `4111 1111-1111 1111` or `4111 - 1111 - 1111 - 1111`), dot-separated cards, single-spaced digits, and 12-digit Maestro cards are left as written.
- Output validation is not a full schema language. `hedging_score` counts hedging phrases. It is not a hallucination detector. `PostProcessResult.blocked` is true when an output guard stops the call.
- Restore leaves a placeholder unrestored inside a URL, including a URL that contains `)` or `]`, a Markdown reference destination on the next line, and a `<script>` or `<style>` body. An unclosed `<script>` or `<style>` keeps every later placeholder unrestored. Prose after a closed Markdown link or a parenthesised URL still restores.
- Any `<script` or `<style` in prose, for example "wrap it in a <script> tag, then email <<EMAIL_1>>", leaves every later placeholder unrestored to EOF, because unclosed tags fail closed.
- Secret scanning covers prefixed tokens and labelled assignments. A bare 40-character AWS secret access key is not covered. A bare 88-character Azure storage account key is not covered. Those values are redacted only next to `aws_secret_access_key`, `AWS_SECRET_ACCESS_KEY`, `SecretAccessKey`, or `AccountKey=`.
- The `pwd` key also matches the shell variable, so an env dump such as `PWD=/home/app` has the path redacted. That over-redaction follows from the key list.

## HTTP demo

`api/` is a FastAPI app that calls `GuardrailsPipeline`. It is not a hosted service. The demo has no authentication. Do not expose it as a public service.

| Method | Path | Behaviour |
| --- | --- | --- |
| `GET` | `/health` | Status and the installed `ferroguard` version |
| `POST` | `/guard/input` | PII placeholders, an injection score, and an opaque `pii_mapping_id` |
| `POST` | `/guard/output` | Validation, hedging score, and PII restore for that id |
| `POST` | `/guard/full` | Input guards, then a stub or a caller-supplied response, then output guards |
| `POST` | `/guard/context` | Scan up to 64 documents, tool results, or MCP payloads. Each `text` is at most 8000 characters. |

`text` is limited to 8000 characters (`422` above that). A body over 32768 bytes is `413`, and the message names that limit. An unknown field is `422`. `/guard/input` does not return the placeholder map. A non-empty map that fits stays in that process for 15 minutes, under `pii_mapping_id`. The store holds at most 1024 maps, 262144 UTF-8 bytes in total, 65536 bytes for one map, and 64 maps for one caller. Expired maps are dropped first. A caller over that per-caller cap loses that caller's oldest map. Other callers stay put. A map that still does not fit is `503`, and that call stores nothing. An empty map is not stored, and `pii_mapping_id` is null. The id is single-use: a second `/guard/output` is `404`, the same as an unknown, expired, or evicted id. Per-caller limits use the direct socket client IP. `X-Forwarded-For` is ignored unless the socket peer is an explicitly configured trusted proxy. `/guard/output` rejects a client-supplied `pii_mapping`. Raw PII is not in the input response. The store is not shared across workers and it is lost on restart. `/guard/full` does not store a map: restore happens inside that request, and its `pii_mapping_id` is null. A blocked prompt comes back with `"blocked": true`. `/guard/full` then has no output section.

`GuardrailsPipeline` in Python still returns `pii_mapping` to the caller. Only the HTTP demo hides it.

This line is here so a narrow viewport can scroll the code block instead of the page:

```text
ferroguard-placeholder-token-<<EMAIL_1>>-continues-without-wrapping-the-whole-layout-on-a-narrow-screen
```
