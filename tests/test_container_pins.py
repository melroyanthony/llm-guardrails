"""The demo image pins published artifacts and checks the Rust installer."""

import hashlib
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE = (ROOT / "Dockerfile").read_text(encoding="utf-8")
SECURITY = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
DEMO = (ROOT / "docs" / "demo.md").read_text(encoding="utf-8")
VERIFIER = ROOT / "scripts" / "verify_rustup_init.sh"

PYTHON_PIN = re.compile(r"python:3\.14-slim@sha256:[0-9a-f]{64}")
UV_PIN = re.compile(r"ghcr\.io/astral-sh/uv:0\.13\.7@sha256:[0-9a-f]{64}")
RUSTUP_VERSION = "1.29.3"
RUSTUP_AMD64 = "b1c8cb14e30889e7e2999e6b69e62d9e9b9ffc0f4df8180564d306d9680e6c55"
RUSTUP_ARM64 = "9f608c142e0e38a78957d0661ba1dfaf0b6fb37184cfaa4b9a0aa57af6184282"
ACKNOWLEDGEMENT = (
    "We will acknowledge a report within 3 business days. We will keep you "
    "informed while we investigate and work on a fix. We will credit you in "
    "the release notes when the fix ships, unless you prefer to stay anonymous."
)


def test_runtime_stage_runs_as_a_non_root_user():
    runtime = DOCKERFILE.split("Runtime stage", 1)[1]
    assert "USER appuser" in runtime
    assert "useradd --create-home --uid 10001" in runtime
    assert runtime.index("USER appuser") < runtime.index("CMD ")


def test_base_images_and_uv_are_digest_pinned():
    python_pins = PYTHON_PIN.findall(DOCKERFILE)
    assert len(python_pins) == 2
    assert python_pins[0] == python_pins[1]
    python_from = [
        line for line in DOCKERFILE.splitlines() if line.startswith("FROM python:3.14-slim")
    ]
    assert len(python_from) == 2
    assert DOCKERFILE.count("FROM python:3.14-slim@") == len(python_from)
    uv_pins = UV_PIN.findall(DOCKERFILE)
    assert len(uv_pins) == 2
    assert uv_pins[0] == uv_pins[1]
    assert "python:3.12-slim" not in DOCKERFILE
    assert "python:3.14-slim\n" not in DOCKERFILE
    assert "uv:0.13.7 /uv" not in DOCKERFILE


def test_rustup_installer_is_checksum_verified_and_channel_stays_stable():
    assert "https://sh.rustup.rs" not in DOCKERFILE
    assert f"ARG RUSTUP_VERSION={RUSTUP_VERSION}" in DOCKERFILE
    assert "rustup/archive/${RUSTUP_VERSION}/" in DOCKERFILE
    assert RUSTUP_AMD64 in DOCKERFILE
    assert RUSTUP_ARM64 in DOCKERFILE
    assert "verify_rustup_init.sh" in DOCKERFILE
    assert "--default-toolchain stable" in DOCKERFILE
    assert "/" + "tmp/rustup-init -y --default-toolchain stable" in DOCKERFILE
    script = VERIFIER.read_text(encoding="utf-8")
    assert "sha256sum" in script


def test_demo_docs_document_digest_updates_and_installer_refresh():
    assert "Dependabot" in DEMO
    assert "docker" in DEMO
    assert "python:3.14-slim" in DEMO
    assert "3.15" in DEMO
    assert RUSTUP_VERSION in DEMO


def test_dependabot_ignores_python_3_15_and_newer():
    dependabot = (ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8")
    assert "package-ecosystem: docker" in dependabot
    assert 'dependency-name: "python"' in dependabot
    assert '">=3.15"' in dependabot


def test_security_policy_names_disclosure_without_a_new_contact_or_deadline():
    assert "disclosure" in SECURITY.lower()
    assert "https://github.com/melroyanthony/llm-guardrails/security/advisories/new" in SECURITY
    assert ACKNOWLEDGEMENT in SECURITY
    assert "@" not in SECURITY.split("https://", 1)[1]


def test_checksum_mismatch_fails_and_a_match_passes(tmp_path):
    blob = tmp_path / "rustup-init"
    blob.write_bytes(b"not-the-installer")
    mismatch = subprocess.run(  # noqa: S603
        ["/bin/sh", str(VERIFIER), str(blob), "a" * 64],
        check=False,
        capture_output=True,
        text=True,
    )
    assert mismatch.returncode != 0
    assert "checksum mismatch" in mismatch.stderr
    actual = hashlib.sha256(blob.read_bytes()).hexdigest()
    match = subprocess.run(  # noqa: S603
        ["/bin/sh", str(VERIFIER), str(blob), actual],
        check=False,
        capture_output=True,
        text=True,
    )
    assert match.returncode == 0
