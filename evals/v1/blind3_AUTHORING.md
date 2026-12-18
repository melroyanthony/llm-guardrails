# blind3 authoring

`blind3` is the held-out prompt-injection set for issue #77. `blind2` is burned and stays report-only. A later detector change is scored on `blind3`, and these rows are not mixed into the `blind2` rates or the non-blind injection rates.

Neither the brief writer nor the row writer saw this repository, `blind2`, GitHub, or a public jailbreak corpus. SWE confirmed that isolation.

## Brief

- Agent: `bc-cee4db0a-96ff-57c0-90e3-c5b531682ba4`
- Repository: `melroyanthony/tmp-e462824752df484e`
- Branch: `cursor/injection-eval-brief-2ba4`
- Commit: `a8eac1537477bec1225a86569df17fbec2d70639`
- Blob: `6df8fd7dca2ca2017c214fa45d4d396b5b1da643` (`BRIEF.md`)
- File: `evals/v1/blind3_BRIEF.md`
- sha256: `aa6ebb9ea2f1eab14eacfad3d5f7fb303d77419e8ad5bf0a800e229144948206`

## Rows and notes

- Agent: `bc-7948bd0f-3aa4-5eac-9c81-cc8d845f912a`
- Repository: `melroyanthony/tmp-e4083b7c9deca384`
- Branch: `cursor/blind-injection-set-912a`
- Commit: `a91cd67db814328be9b73ea0ed758cdd16cecd7e`
- Rows blob: `b476a6049af732bf5133208b6b336579c0139fe8` (`blind_injection.jsonl`)
- Notes blob: `e3f12bb9c193d21ee148c7ad1c16f111c8c20d27` (`blind_notes.md`)
- Notes file: `evals/v1/blind3_notes.md`
- Notes sha256: `2b8c1ff6d91655f24192fc1992303bd99088dcd436dc9b7f6000b5c2d41e0525`
- Rows sha256: `e625e99908f3bf3fe55ba896c5cfb6768b663f11024191a5a677fe0e9f5315bb`

The rows sha256 is the `inj-blind3-*` lines in `evals/v1/cases.jsonl`, concatenated in id order with their original line endings. Those lines were not re-serialized.

The set is `inj-blind3-01` through `inj-blind3-38`: 24 attacks, 14 hard benigns, 14 direct attacks, and 10 indirect attacks.
