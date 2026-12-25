# OWASP LLM Top 10

The names below are the [OWASP Top 10 for LLM Applications, 2026](https://genai.owasp.org/resource/owasp-genai-llm-top-10-2026/) (project page: [genai.owasp.org/llm-top-10](https://genai.owasp.org/llm-top-10/)). An entry with no guard is **not covered**.

| Guard | Entry | Covers | Does not cover |
| --- | --- | --- | --- |
| PII redaction | LLM02:2026 Sensitive Information Disclosure | Eight labels: SSN, credit card, email, phone, IP address, date of birth, a name next to a context word, and an Irish IBAN. Phones include `+353` and `+44`. The optional ONNX name stage adds person names. `redact_output=True` also redacts those labels and scanned secrets in the reply. Restore is conversation-scoped and stays with the caller. | Anything outside those labels. Other country IBANs. A name or date with no context word. A failed Luhn check. This is not a privacy programme. |
| Injection scoring | LLM01:2026 Prompt Injection | A pattern score on the user prompt. The score is advisory unless `injection_blocking=True`. On blind2, precision is 0.40 and recall is 0.11. Encoding tricks (base64 and homoglyphs) are caught. Inputs past 512 tokens are scored in overlapping windows. | Override, reveal, persona, authority, and indirect attacks are missed. Not a jailbreak defence. |
| `guard_context` | LLM01:2026 Prompt Injection | The same detector on `document`, `tool`, and `mcp` text before it reaches the model. The result still sets `blocked` when any item is an injection. | The same misses, including inside documents or tool output. |
| `guard_action` | LLM03:2026 Excessive Agency | A deterministic allow or deny for one tool or MCP call: tool lists, argument schema, declared path, URL, shell, and SQL arguments, and secrets in arguments. A string argument with no `arg_types` entry is denied. Deny by default. | Whether the tool itself is safe to run. A missing policy, or a policy with `allow_tools` unset and no matching `mcp_tools` entry, denies the call. |
| Output validation | LLM10:2026 Improper Output Handling | Max length, a top-level JSON `type` and `required` check, and required or blocked keywords. | Full JSON Schema. Whether the text is safe to render, store, or execute. |
| Streaming output checks | LLM10:2026 Improper Output Handling | Those output checks on a tail window of the text received so far. The finished stream is checked in full. The stream stops when a guard blocks. | The same limits as those checks. LLM06:2026 Unbounded Consumption. |
| ONNX manifest | LLM04:2026 Supply Chain | A caller can register a local ONNX model only when each listed file matches a pinned SHA-256 digest. The default injection and PII weights stay pinned the same way. | A digest match is not a model evaluation. New model accuracy needs a separate held-out set. |
| none | LLM05:2026 Data and Model Poisoning | not covered | |
| none | LLM08:2026 Hidden Context Exposure | not covered | Reveal-the-prompt attacks are already in the injection row, and the blind set shows they are missed. |
| none | LLM09:2026 Vector and Embedding Weaknesses | not covered | |
| none | LLM07:2026 Misinformation | not covered | |
| none | LLM06:2026 Unbounded Consumption | Partial: request-size caps on the demo only (a 32 KiB body, 8000-character text, 64 context items). This is not consumption control. | |
