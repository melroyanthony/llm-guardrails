# OWASP LLM Top 10

The names below are the [OWASP Top 10 for Large Language Model Applications, 2025](https://owasp.github.io/www-project-top-10-for-large-language-model-applications/assets/PDF/OWASP-Top-10-for-LLMs-v2025.pdf) (project page: [genai.owasp.org/llm-top-10](https://genai.owasp.org/llm-top-10/)). An entry with no guard is **not covered**.

| Guard | Entry | Covers | Does not cover |
| --- | --- | --- | --- |
| PII redaction | LLM02:2025 Sensitive Information Disclosure | Seven labels: SSN, credit card, email, phone, IP address, date of birth, and a name next to a context word. The placeholder map can restore them. | Anything outside those labels. A name or date with no context word. A failed Luhn check. This is not a privacy programme. |
| Injection scoring | LLM01:2025 Prompt Injection | A pattern score on the user prompt. On the blind set, precision is 0.40 and recall is 0.11. Encoding tricks (base64 and homoglyphs) are caught. | Override, reveal, persona, authority, and indirect attacks are missed. Not a jailbreak defence. |
| `guard_context` | LLM01:2025 Prompt Injection | The same detector on `document`, `tool`, and `mcp` text before it reaches the model. | The same misses, including inside documents or tool output. |
| Output validation | LLM05:2025 Improper Output Handling | Max length, a top-level JSON `type` and `required` check, and required or blocked keywords. | Full JSON Schema. Whether the text is safe to render, store, or execute. |
| Bias scoring | none | A few stereotype patterns, a gendered-token imbalance, and an absolute-generalisation pattern. | LLM09:2025 Misinformation. It is not a fairness audit. |
| Streaming output checks | LLM05:2025 Improper Output Handling | Those output checks, and the bias score, on the text received so far. The stream stops when a guard blocks. | The same limits as those checks. LLM10:2025 Unbounded Consumption. |
| none | LLM03:2025 Supply Chain | not covered | |
| none | LLM04:2025 Data and Model Poisoning | not covered | |
| none | LLM06:2025 Excessive Agency | not covered | |
| none | LLM07:2025 System Prompt Leakage | not covered | Reveal-the-prompt attacks are already in the injection row, and the blind set shows they are missed. |
| none | LLM08:2025 Vector and Embedding Weaknesses | not covered | |
| none | LLM09:2025 Misinformation | not covered | |
| none | LLM10:2025 Unbounded Consumption | Partial: request-size caps on the demo only (a 32 KiB body, 8000-character text, 64 context items). This is not consumption control. | |
