set shell := ["bash", "-uc"]

# List available recipes
default:
    @just --list

# Install the api extra and the default dev group, then build the extension
setup:
    uv sync --locked --all-extras
    uv run --with maturin maturin develop

# Same as setup
build: setup

# Rust tests and pytest. The first cargo test does not need Python.
test:
    cargo test --no-default-features
    cargo test
    uv run pytest

# Ruff, rustfmt, and clippy. Ruff line length stays 100
lint:
    uv run ruff check .
    uv run ruff format --check .
    cargo fmt --check
    cargo fmt --manifest-path fuzz/Cargo.toml --check
    cargo clippy --all-targets -- -D warnings
    cargo clippy --all-targets --no-default-features -- -D warnings
    python3 scripts/check_agent_rules.py --self-test
    python3 scripts/check_agent_rules.py

# Format Python and Rust
fmt:
    uv run ruff format .
    cargo fmt

# Setup, lint, tests, release self-tests, and scripts/test_guardrails.py
ci: setup lint test
    python3 scripts/release_subject.py --self-test
    python3 scripts/release_publish.py --self-test
    python3 scripts/release_recover.py --self-test
    python3 scripts/release_sbom.py --self-test
    python3 scripts/test_guardrails.py
    python3 scripts/check_agent_rules.py --self-test
    python3 scripts/check_agent_rules.py
