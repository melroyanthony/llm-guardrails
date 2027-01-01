# AGENTS.md

Guidance for any coding agent or contributor working in this repository.
Tool-agnostic: nothing here is specific to a particular assistant.

## What this repository is

`llm_guardrails` is a Python library. The Rust crate in `src/` implements PII
redaction, prompt-injection scoring, output validation, and `guard_action`, and
PyO3 exports it as `llm_guardrails._core`. The modules under `llm_guardrails/`
are thin wrappers. `api/` is a FastAPI demo that calls `GuardrailsPipeline`.
It does not call a model, and it does not read `.env-template`. The demo has
no authentication. Do not treat it as a public service.

Do not rename the import `llm_guardrails`. The PyPI distribution name is
`ferroguard`. `scripts/check_agent_rules.py` pins both names. Do not publish a
wheel from this tree; `release.yml` does that. The same script fails if another
workflow publishes.

## Core behaviours

1. **Surface assumptions** before non-trivial work.
2. **Stop on confusion.** Name the conflict. Do not pick an interpretation in silence.
3. **Push back** with a concrete downside and an alternative.
4. **Scope discipline.** Touch only what the task requires. Do not reformat neighbours, add features you were not asked for, or delete comments you did not write.
5. **Verification.** Build, typecheck, lint, and test before claiming done. Read the output. Say what ran and what did not. If a tool or fact is missing, say so. For a UI change, exercise the flow.
6. **Security.** No secrets in code or logs. Validate inputs at boundaries.
7. **Own the loop.** A coordinating session is done when the pull request is merged, the work is abandoned, or the human takes it back.
8. **Commit subject.** `<emoji> <type>(<scope>): <lower-case imperative>`. Under 72 characters. No trailing period. The body says why. No `Co-authored-by` or `Generated with` trailer. Commit a meaningful unit when it is green. The local hook is `.claude/hooks/scripts/commit-style.py`. CI checks the pull request title with `scripts/check_agent_rules.py`.
9. **Pull request.** The title uses that subject. One label: `feature`, `bug`, `refactor`, `upgrade`, `docs`, `internal`, `breaking`, or `security`. Link `Closes #N` when an issue exists. Write the body in ASD-STE100 Simplified Technical English. Use `## What`, `## Why`, `## Why now`, `## State changes`, and `## Testing`. CI checks those headings. CI does not re-run on the pull_request `edited` event, and a fix to only the pull request title or body needs a new push (an empty commit is fine) to be checked again. Add a before/after Mermaid diagram when the change alters state, data or control flow, or a module or API boundary. Skip that diagram on docs, dependency bumps, and tiny fixes. The body shape is in `.claude/skills/git-workflow/SKILL.md`.
10. **Merge.** Required CI is green. The independent reviewer has confirmed the current full head SHA, or the lead has waived a hold on that SHA. A new push needs a new confirmation. When the human asks, use `gh pr merge <number> --squash --delete-branch`. The commit on `main` is the pull request title plus ` (#N)`. GitHub still allows merge commits and rebase, and it does not delete the head branch on its own.
11. **Ask first** before merging, deleting, force-pushing, changing production config, or sending a message as someone else. Do not force-push a shared branch or skip hooks unless the human says so.
12. **Hand off** symptoms, a repro, constraints, and done. Label a root-cause guess as a hypothesis. Do not start the next pipeline stage without the judge or the human. Prefer the simplest change that meets the requirement.

When an intent matches a skill under `.claude/skills/`, read that skill before acting. User-invoked skills do not chain into another user-invoked skill.

## Library conventions

- **Rust.** CI runs `cargo fmt` and `cargo clippy --all-targets -- -D warnings`. Guard behaviour lives in `src/` (`scripts/check_agent_rules.py`). Fallible paths return `Result`. `Regex::new` inside a `Lazy` static may panic: a bad pattern is a programmer error. Do not add `unwrap` on caller input. The rule script allows production `unwrap`/`expect` only on `Regex::new`.
- **Python.** Wrappers stay thin. Detection logic does not move back into `llm_guardrails/`. The rule script requires each guard wrapper to import `_core` and forbids `re.compile` in those wrappers. Tooling is `uv` only. Ruff lints and formats. `target-version` is `py311`. pytest and ruff are the default `dev` dependency group. The `api` extra is FastAPI. `uv sync --locked --all-extras` installs both. There is no `dev` extra. CI and `scripts/check_agent_rules.py` enforce that toolchain.
- **API.** `api/main.py` calls `GuardrailsPipeline`. It does not grow its own checks and it does not load environment variables. `scripts/check_agent_rules.py` checks those two points. Per-caller PII-store limits use the socket client IP. `X-Forwarded-For` is ignored unless the peer is in the explicit trusted-proxy set. `tests/test_api.py` covers that.
- **Release.** A releasable push to `main` opens a release pull request unless every releasable commit since the last tag is `docs`. Skip the PyPI release on a `docs:`-only pull request. The highest bump since the last tag wins. `chore(release)` does not bump again. The job commits `🔖 chore(release): vX.Y.Z` on `release/vX.Y.Z` and does not push `main`. A person squash-merges that pull request. That merge starts the workflow again, which tags the commit in the same run, builds the abi3 wheels and sdist, and publishes them to PyPI with trusted publishing. A tag push does not start that work: `GITHUB_TOKEN` would not trigger another workflow. Release PRs are opened by the Actions bot (`github-actions[bot]`), so their `pull_request` workflow runs sit at `action_required`; before merging, approve those runs (`POST /repos/{owner}/{repo}/actions/runs/{id}/approve`), because the `workflow_dispatch` runs on the same head do not satisfy the ruleset's 9 required checks. This stalled v0.11.3 (#230) and an earlier release.
- **Frozen eval set.** Do not edit `evals/v1/`. `scripts/check_agent_rules.py` pins every file digest in that directory.
- **PII restore.** `pii_restore` is a single pass. A restored value is not scanned again. Placeholders stay unrestored inside URLs, scheme-less links, Markdown links or images, and HTML attributes. `tests/test_pii_restore.py` covers this.
- **Actions.** `guard_action` denies by default. A missing policy denies every call. `allow_tools=None` denies every tool unless `mcp_tools` lists that server and tool. `tests/test_action_policy.py` covers this.
- **Docs.** Keep `README.md`, `docs/`, and the Mermaid diagrams in sync with the code.
- **Streams.** In streaming and completion tests, check `event.results[i].text` for raw secrets or PII. Checking only `event.chunk` or `event.text` is not enough. `scripts/check_agent_rules.py` requires `event.results` in the stream test files.
- **PII parity.** When changing PII or redaction rules, prove the fix through the public API (`post_process` and `stream_output`) with differential streaming-vs-`post_process` parity tests. `tests/test_stream_parity.py` is that suite.
- **Scale.** Assert scaling or perf regressions with deterministic work counters (scanned characters or scan calls), not single-sample wall-clock ratios on short baselines.
- **Rebuild.** After a Rust or Python change, rebuild with `uv run --with maturin maturin develop`. Do not use `uv run maturin develop`. Then run the full `uv run pytest` suite. Do not run a hand-picked subset.
- **Harness scripts.** When a change touches `scripts/` or `.github/workflows/`, run the self-tests listed under Commands, including `scripts/check_agent_rules.py --self-test`. CI runs the same set.

## Delivery process

**Roles.** Melroy (owner) sets direction and makes the owner-only calls: credentials, repo settings, licensing, and anything public, costly, or irreversible. Engineering Lead owns scope, priorities, merge order, and tie-breaks, and does not write code. Shipwright executes: specs, issues, cloud agents, squash-merge, releases, and dependency upkeep. SWE is the independent reviewer (`staff-pr-review`) and CI diagnostician. Its findings go to the channel in Review, not GitHub, unless the owner says otherwise.

**PR flow.**

1. Open the PR. Self-review the diff. Fold those fixes into one push.
2. SWE reviews that head with `staff-pr-review`. Post the PR link and the full head SHA in the Review channel. That request is not confirmation. Confirmation quotes the full 40-character head SHA and explicitly confirms it. A new push needs a new confirmation. A hold blocks the merge until it is fixed or the lead waives that SHA.
3. Squash-merge with the title `<emoji> type(scope): subject (#N)`, delete the branch, and let the release workflow cut the version. Merge only when the human asks.
4. Escalate to Engineering Lead after 3 review rounds without confirmation, or on a disagreement. Only owner-only items go to the owner.

**Dependencies.** Detection is cargo-deny and pip-audit in CI plus the daily scheduled Security run. Python and Rust dependencies only move in a targeted `uv lock --upgrade-package <pkg>==<fixed>` or `cargo update -p <crate> --precise <fixed>` PR that cites the advisory ID. The monthly toolchain refresh also runs `uv lock --upgrade --exclude-newer <date 7 days ago>` and `cargo update`, one PR per ecosystem. Dependabot covers only `docker` and `github-actions`. Python is pinned to 3.14 until EL/Melroy revisit at 3.15.1+; deps sweeps must not bump `requires-python`, `.python-version`, `python-version` for `astral-sh/setup-uv`, or Ruff `target-version` past 3.14. CI also runs 3.11. `scripts/check_agent_rules.py` pins those interpreter values.

## Review

Agreed 2026-11-03 by Melroy and the Engineering Lead.

- Independent reviewer: SWE (`staff-pr-review`)
- GitHub login:
- Channel: the melroyanthony/llm-guardrails group chat
- Lead: Engineering Lead
- Tie-breaker: Engineering Lead

SWE reviews every pull request. Depth follows the diff. Auth or secrets, a file format, a wire contract, a migration, a release workflow or script, or a major dependency bump takes a full review. A lockfile-only or docs-only diff takes a quick pass. Every other diff takes a Quick pass.

## Commit messages

Conventional Commits with a leading gitmoji, in the style of tiangolo's repositories:

```
<emoji> <type>(<scope>): <imperative, lower-case subject>
```

| Type | Emoji | Use for |
| --- | --- | --- |
| `feat` | ✨ | New capability |
| `fix` | 🐛 | Bug fix |
| `refactor` | ♻️ | Behaviour-preserving restructuring |
| `perf` | ⚡️ | Performance work |
| `docs` | 📝 | Documentation |
| `test` | ✅ | Tests |
| `ci` | 👷 | GitHub Actions and other CI config |
| `build` | 📦 | Build pipeline |
| `chore` | 🔧 | Tooling and config that is none of the above |
| `deps` | ⬆️ | Dependency bumps |
| `style` | 🎨 | Formatting only |
| `revert` | ⏪️ | Reverts |
| `security` | 🔒️ | Security hardening |

Other emoji are fine where they describe the change better, keeping the same type: 🔥 removing code, 🚚 moving or renaming, 🚨 fixing warnings, 💚 fixing CI, 🎉 initial commit, 🔖 a release commit.

Scopes are warn-level in `.commitlintrc.json`. `feat` bumps minor. A `!` before the colon, or a footer line that starts with `BREAKING CHANGE: ` or `BREAKING-CHANGE: ` followed by text, bumps minor while the version is below 1.0, and major from 1.0.0 up. A mention in prose or backticks does not. The changelog section is still Breaking changes. Every other type above bumps patch, including `test`, `ci`, `docs`, and `chore`.

A breaking change must use `!` before the colon in the squash title (`type!:` or `type(scope)!:`), or a footer line in the squash commit body that starts with `BREAKING CHANGE: ` or `BREAKING-CHANGE: ` and then text, so the release automation bumps the version without a manual edit.

## Commands

```bash
uv sync --locked --all-extras
uv run --with maturin maturin develop
uv run ruff check .
uv run ruff format --check .
uv run pytest
cargo fmt --check
cargo clippy --all-targets -- -D warnings
cargo test
python3 scripts/test_guardrails.py
python3 scripts/release_subject.py --self-test
python3 scripts/release_publish.py --self-test
python3 scripts/release_recover.py --self-test
python3 scripts/release_sbom.py --self-test
python3 scripts/check_agent_rules.py --self-test
python3 scripts/check_agent_rules.py
```

Mutation baseline, not a CI gate:

```bash
cargo mutants --file src/pii_redactor.rs --file src/injection_detector.rs --file src/secrets.rs --file src/output_validator.rs --file src/action_policy.rs --timeout 30
```

## Layout

| Path | Purpose |
| --- | --- |
| `src/` | Rust core, exported through PyO3 |
| `llm_guardrails/` | Python wrappers and `GuardrailsPipeline` |
| `api/` | FastAPI demo |
| `tests/` | pytest |
| `scripts/` | Release classifier and harness checks |
| `.github/workflows/` | CI at the repository root |
| `.claude/` | Slim agent harness: two skills, agents, commands, hooks |

## Harness provenance

The full skill catalog lives in `melroyanthony/sdlc-claude-code-conf` and is
installed per user or as a plugin. It is not copied into this repository. A
second skill tree would make Cursor and Copilot list every skill twice.

`.claude/skills/` holds the two skills this repo runs. `.cursor/skills/` and
`.agents/skills/` are symlinks to those directories, not copies.
`scripts/check_agent_rules.py` checks those symlinks.

When you have a local checkout of the conf, refresh a review copy with:

```bash
scripts/install-harness-from.sh /path/to/sdlc-claude-code-conf
```

That script copies the checkout into `.claude/upstream/` for review. It does not replace `.claude/` or `AGENTS.md`. Read its header before you run it.

Known harness bugs this repo does not repeat:

- Workflows live at `.github/workflows/`, not `solution/.github/workflows/`. `scripts/check_agent_rules.py` checks that path.
- `uv.lock`, `Cargo.lock`, and `.claude/` are committed. They are not gitignored. The same script checks that.
- The release job pushes the version commit to `main` without force, then tags that commit. It does not rewrite a plugin manifest. The same run publishes the wheels to PyPI.
- Claude settings do not pre-approve `curl`, `kubectl`, `helm`, or `terraform`. `scripts/check_agent_rules.py` checks that.
