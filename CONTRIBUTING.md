# Contributing

Thanks for helping with `llm_guardrails`. By participating you agree to the
[Code of Conduct](CODE_OF_CONDUCT.md). Contributions are licensed under the
[MIT License](LICENSE).

Report a vulnerability in private. See [SECURITY.md](SECURITY.md). Do not open
a public issue for one.

## Setup

You need [Rust](https://rustup.rs/) and [uv](https://docs.astral.sh/uv/).
Opening the repo selects the stable channel in `rust-toolchain.toml`, including
rustfmt and clippy. Python 3.11 or newer works. Development uses 3.14
(`.python-version`).

With [just](https://just.systems/) installed:

```bash
just setup
```

That is the same as:

```bash
uv sync --locked --all-extras
uv run --with maturin maturin develop
```

`uv sync --locked --all-extras` installs the locked environment. `--all-extras`
is the `api` extra (FastAPI and uvicorn). pytest and ruff are the default
`dev` dependency group in `pyproject.toml`, not an extra, so they are
installed without `--extra dev`. `maturin develop` builds the PyO3 extension
into that environment and leaves it editable. pytest imports
`llm_guardrails._core`, so the extension
has to exist first. Python edits are picked up from the editable install.
Run `uv run --with maturin maturin develop` again after you change Rust.

`just build` is the same recipe as `just setup`.

Two places to change when a guard's behaviour changes: the Rust function in
`src/`, and the wrapper in `llm_guardrails/`, which should stay a conversion to
a Pydantic model. `api/main.py` should keep calling `GuardrailsPipeline` rather
than growing its own checks.

```bash
uv sync --locked --all-extras
uv run ruff check .
uv run ruff format --check .
uv run mypy llm_guardrails
uv run pytest
cargo fmt --check
cargo fmt --manifest-path fuzz/Cargo.toml --check
cargo clippy --all-targets -- -D warnings
cargo clippy --all-targets --no-default-features -- -D warnings
cargo test --no-default-features
python3 scripts/test_guardrails.py
python3 scripts/release_subject.py --self-test
python3 scripts/release_publish.py --self-test
python3 scripts/release_recover.py --self-test
python3 scripts/release_sbom.py --self-test
python3 scripts/check_agent_rules.py --self-test
python3 scripts/check_agent_rules.py
```

Mutation testing is optional. It is not a CI gate:

```bash
cargo mutants --file src/pii_redactor.rs --file src/injection_detector.rs --file src/secrets.rs --file src/output_validator.rs --file src/action_policy.rs --timeout 30
```

`uv sync --locked --all-extras` builds the extension and installs the `api`
extra. pytest needs that build because the wrappers import `llm_guardrails._core`.
`cargo test --no-default-features` runs the Rust tests without Python.
`cargo test` also builds the PyO3 bindings. The `python` feature is on by default.
pytest covers the wrappers, `GuardrailsPipeline`, and the demo routes (`tests/`).
`cargo test` covers the regex helpers in `src/`.

## Tests

```bash
just test
```

`just test` runs `cargo test --no-default-features`, then `cargo test`, then `uv run pytest`.
The first command builds the guards with the `python` feature off. `uv run pytest` runs `tests/`.

## Lint and format

Ruff line length stays 100 (`pyproject.toml`). This repo does not use Black
or isort.

```bash
just lint
just fmt
```

`just lint` runs:

- `uv run ruff check .`
- `uv run ruff format --check .`
- `cargo fmt --check`
- `cargo fmt --manifest-path fuzz/Cargo.toml --check`
- `cargo clippy --all-targets -- -D warnings`
- `cargo clippy --all-targets --no-default-features -- -D warnings`
- `python3 scripts/check_agent_rules.py --self-test`
- `python3 scripts/check_agent_rules.py`

`just fmt` writes formatting with `uv run ruff format .` and `cargo fmt`.

`just ci` runs setup, lint, pytest, `cargo test --no-default-features`,
`cargo test`, the two release self-tests, and `python3 scripts/test_guardrails.py`.
`just ci` does not run mypy. GitHub CI also runs `uv run mypy llm_guardrails`.

CI runs on pull requests and on pushes to `main`. It runs ruff, mypy on
`llm_guardrails/`, and pytest on Python 3.11 and 3.14. One abi3 wheel is
imported on 3.11 and 3.14. Rust checks are `cargo fmt`, `cargo clippy -D warnings`
with and without default features, `cargo test`, and `cargo test --no-default-features`.
`fuzz/` builds on nightly with cargo-fuzz. `rust-toolchain.toml` stays on stable.
Pull requests do not run the fuzzers. The `Fuzz` workflow runs each target for
30 seconds on a nightly schedule, on pushes to `main`, and from `workflow_dispatch`.
`Security` runs cargo-deny and pip-audit. `CodeQL` analyses Python and Rust with
`build-mode: none`. Python 3.14 scores `evals/v1` and uploads `eval-report.json`.
Pull requests also run the offline `evals/v2` tests. A separate daily workflow
runs the full default v2 eval.
Precision and recall fail that step if they fall more than `0.0001` below
`evals/v1/baseline.json`. Sync and async p50 and p99 are in the job summary and
are not a gate. `Docs` builds the static site on pull requests and on pushes to
`main`. `Scorecard` runs on `main` and on a weekly schedule. CI rejects
known-vulnerable and yanked Rust crates (`deny.toml`) and known-vulnerable Python
dependencies (`pip-audit`).

`fuzz/` has one libFuzzer target per guard: `pii`, `pii_restore`, `injection`,
and `output_validation`. Stream checks stay in
`GuardrailsPipeline.stream_output` and have no Rust fuzz target.

Optional, the same ruff and cargo checks on commit:

```bash
uv tool install pre-commit
pre-commit install
pre-commit run --all-files
```

`.pre-commit-config.yaml` also runs basic hygiene hooks (whitespace, YAML,
TOML, private keys, merge conflicts).

## Commits

`<emoji> <type>(<scope>): <lower-case imperative>`. Under 72 characters. No
trailing period. The body says why. A scope is optional.

| Type | Emoji | Use for |
| --- | --- | --- |
| `feat` | ✨ | New capability |
| `fix` | 🐛 | Bug fix |
| `docs` | 📝 | Documentation |
| `test` | ✅ | Tests |
| `ci` | 👷 | GitHub Actions and other CI config |
| `chore` | 🔧 | Tooling and config that is none of the above |

The full table, and how a breaking change is marked, is in
[AGENTS.md](AGENTS.md). `Closes #N` goes in the footer when an issue exists.

## Pull requests

Branch from `main`. A name like `feat/issue-N-short-name` or
`fix/issue-N-short-name` is enough.

The title is the commit subject. Use the sections in
[`.github/PULL_REQUEST_TEMPLATE.md`](.github/PULL_REQUEST_TEMPLATE.md): what,
why, why now, state changes, and testing. Write those sections in ASD-STE100
Simplified Technical English. Run `just ci` before you ask for review.

A maintainer squash-merges. The squash commit on `main` is the pull request
title. Do not force-push `main`.
