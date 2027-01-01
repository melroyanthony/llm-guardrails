---
description: Secrets, injection, and browser sinks
paths: "**/*.py, **/*.rs, **/*.yaml, **/*.yml, **/*.json"
---

# Security

- No hard-coded secrets. No secrets in logs. Ruff `S` and `scripts/check_agent_rules.py` catch private-key blocks in library code.
- No `eval`. No unsanitized `innerHTML` or `dangerouslySetInnerHTML`. Ruff `S307` and the rule script check those sinks.
- No `*` CORS on a deployment that is not loopback-only. The rule script rejects `allow_origins=["*"]`.
- The guards are regex and heuristic checks. Do not describe them as a complete injection or compliance control.
- PII mappings stay in memory and are returned to the caller. Do not log the mapping or the original text.
- The output validator checks top-level JSON `type` and `required` only. It is not full JSON Schema.
