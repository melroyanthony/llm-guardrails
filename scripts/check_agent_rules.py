#!/usr/bin/env python3
"""Enforce repository agent rules that a review comment cannot keep.

The checks are structural. They do not replace ruff, mypy, clippy, or pytest.
``--self-test`` proves each checker bites on a planted fault.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TYPES_PATH = ROOT / "scripts" / "commit-types.json"

EVAL_V1_SHA256 = {
    "baseline.json": "3838ebd5e9cb242003fbad030605876fbca28fc2c8576f489420e732f514fe76",
    "blind2_AUTHORING.md": "e1679d777efcf6b12843d00e99662dace968e17f7e7ad554dbe65d5f3c042013",
    "blind3_AUTHORING.md": "83cb5b44ce1cb56754e1da119ab441fadc1bd71769a030c0aba0a0efa1b924c9",
    "blind3_BRIEF.md": "aa6ebb9ea2f1eab14eacfad3d5f7fb303d77419e8ad5bf0a800e229144948206",
    "blind3_notes.md": "2b8c1ff6d91655f24192fc1992303bd99088dcd436dc9b7f6000b5c2d41e0525",
    "cases.jsonl": "85f7ae1ad92e7a62ccfbf7afe63550d18e27d46a1942e117f8ba79b0c0a22a29",
    "manifest.json": "ec8b470041bc84c4af9fd70713600bdfc89a6f33fdb078a1f958dbf5a5a9f611",
    "pii_ner.jsonl": "8472aa36e90b165799d2e1263d92da232b57099071e5b9021242fc4b9355c001",
}

WRAPPER_CORE_IMPORTS = {
    "llm_guardrails/pii_redactor.py": "llm_guardrails._core",
    "llm_guardrails/injection_detector.py": "llm_guardrails._core",
    "llm_guardrails/output_validator.py": "llm_guardrails._core",
    "llm_guardrails/secrets.py": "llm_guardrails._core",
    "llm_guardrails/action_policy.py": "llm_guardrails._core",
}

DETECTION_WRAPPERS = (
    "llm_guardrails/pii_redactor.py",
    "llm_guardrails/injection_detector.py",
    "llm_guardrails/output_validator.py",
    "llm_guardrails/secrets.py",
    "llm_guardrails/action_policy.py",
)

CI_NEEDLES = (
    "uv sync --locked --all-extras",
    "uv run ruff check .",
    "uv run ruff format --check .",
    "uv run mypy llm_guardrails",
    "uv run pytest",
    "cargo fmt --check",
    "cargo clippy --all-targets -- -D warnings",
    "cargo test",
    "python3 scripts/release_subject.py --self-test",
    "python3 scripts/release_publish.py --self-test",
    "python3 scripts/release_recover.py --self-test",
    "python3 scripts/release_sbom.py --self-test",
    "python3 scripts/test_guardrails.py",
    "python3 scripts/check_agent_rules.py",
    "maturin sdist",
    "Build a wheel from the sdist",
)

PR_HEADINGS = ("## What", "## Why", "## Why now", "## State changes", "## Testing")
TODO_COMMENT = re.compile(r"(?:#|//|/\*)\s*(TODO|FIXME|XXX)\b(.*)$")
TODO_ISSUE = re.compile(r"TODO\(#\d+\)")
UNWRAP = re.compile(r"\.(unwrap|expect)\s*\(")
FORBIDDEN_TOOLING = (
    "poetry.lock",
    "Pipfile",
    "Pipfile.lock",
    "pdm.lock",
    "package.json",
    "package-lock.json",
    "tsconfig.json",
)
PREAPPROVED = ("curl", "kubectl", "helm", "terraform")


def fail(errors: list[str], message: str) -> None:
    """Record one failed rule."""
    errors.append(message)


def read(path: Path) -> str:
    """Return UTF-8 text."""
    return path.read_text(encoding="utf-8")


def type_names() -> list[str]:
    """Return conventional commit types."""
    payload = json.loads(TYPES_PATH.read_text(encoding="utf-8"))
    return [item["name"] for item in payload["types"]]


def subject_pattern() -> re.Pattern[str]:
    """Match ``<emoji> <type>(<scope>): <imperative>``."""
    joined = "|".join(type_names())
    return re.compile(rf"^\S+\s+(?:{joined})(\([a-z0-9][a-z0-9._-]*\))?(!)?: [a-z].*")


def check_subject(subject: str) -> str | None:
    """Return a reason when a commit or pull request subject is illegal."""
    if len(subject) > 72:
        return f"subject longer than 72 characters: {subject}"
    if subject.endswith("."):
        return f"subject has a trailing period: {subject}"
    if subject_pattern().match(subject) is None:
        return f"subject misses <emoji> <type>(<scope>): <imperative>: {subject}"
    return None


def check_pr_body(body: str) -> list[str]:
    """Return missing pull request headings and banned trailers."""
    errors: list[str] = []
    lines = body.splitlines()
    present = set(lines)
    for heading in PR_HEADINGS:
        if heading not in present:
            errors.append(f"pull request body misses {heading}")
    lowered = body.lower()
    if "co-authored-by:" in lowered:
        errors.append("pull request body has a Co-authored-by trailer")
    last = ""
    for line in reversed(lines):
        if line.strip():
            last = line.strip()
            break
    if last.lower().startswith("generated with"):
        errors.append("pull request body has a Generated with trailer")
    return errors


def sha256_file(path: Path) -> str:
    """Return the hex digest of a file."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_eval_freeze(root: Path, expected: dict[str, str] | None = None) -> list[str]:
    """The frozen evals/v1 tree must match the pinned digests."""
    pins = expected if expected is not None else EVAL_V1_SHA256
    errors: list[str] = []
    directory = root / "evals" / "v1"
    if not directory.is_dir():
        return ["evals/v1 is missing"]
    found = {path.name for path in directory.iterdir() if path.is_file()}
    wanted = set(pins)
    extra = sorted(found - wanted)
    missing = sorted(wanted - found)
    if extra:
        errors.append(f"evals/v1 has unpinned files: {', '.join(extra)}")
    if missing:
        errors.append(f"evals/v1 is missing pinned files: {', '.join(missing)}")
    for name, digest in pins.items():
        path = directory / name
        if path.is_file() and sha256_file(path) != digest:
            errors.append(f"evals/v1/{name} does not match the frozen digest")
    return errors


def production_rust_lines(text: str) -> list[tuple[int, str]]:
    """Return source lines that sit outside ``#[cfg(test)]`` modules."""
    lines = text.splitlines()
    kept: list[tuple[int, str]] = []
    index = 0
    while index < len(lines):
        stripped = lines[index].strip()
        if stripped == "#[cfg(test)]" and index + 1 < len(lines):
            nxt = lines[index + 1].strip()
            if nxt.startswith("mod "):
                depth = 0
                seen = False
                while index < len(lines):
                    depth += lines[index].count("{") - lines[index].count("}")
                    if "{" in lines[index]:
                        seen = True
                    index += 1
                    if seen and depth <= 0:
                        break
                continue
        kept.append((index + 1, lines[index]))
        index += 1
    return kept


def statement_window(lines: list[str], line_no: int) -> str:
    """Join the current statement so a split ``Regex::new`` still matches."""
    start = line_no - 1
    while start > 0:
        previous = lines[start - 1].rstrip()
        if previous.endswith((";", "{", "}")):
            break
        start -= 1
        if line_no - 1 - start > 8:
            break
    return "\n".join(lines[start:line_no])


def check_unwrap_text(text: str, label: str) -> list[str]:
    """Production unwrap/expect is allowed only on Regex::new."""
    errors: list[str] = []
    raw_lines = text.splitlines()
    for line_no, line in production_rust_lines(text):
        code = line.split("//", 1)[0]
        if UNWRAP.search(code) is None:
            continue
        window = statement_window(raw_lines, line_no)
        if "Regex::new" not in window:
            errors.append(f"{label}:{line_no} unwrap/expect is not on Regex::new")
    return errors


def check_unwrap(root: Path) -> list[str]:
    """Scan the Rust core for unwrap on caller input."""
    errors: list[str] = []
    src = root / "src"
    for path in sorted(src.glob("*.rs")):
        errors.extend(check_unwrap_text(read(path), str(path.relative_to(root))))
    return errors


def check_todo_text(text: str, label: str) -> list[str]:
    """TODO comments must name an issue as TODO(#123)."""
    errors: list[str] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        match = TODO_COMMENT.search(line)
        if match is None:
            continue
        tag = match.group(1)
        if tag != "TODO" or TODO_ISSUE.search(line) is None:
            errors.append(f"{label}:{line_no} comment must use TODO(#123)")
    return errors


def iter_source_files(root: Path) -> list[Path]:
    """Python and Rust files that agents edit."""
    files: list[Path] = []
    for folder in ("src", "llm_guardrails", "api", "tests", "scripts"):
        base = root / folder
        if not base.exists():
            continue
        files.extend(path for path in base.rglob("*") if path.suffix in {".py", ".rs"})
    return files


def check_todos(root: Path) -> list[str]:
    """Scan comments for bare TODO, FIXME, or XXX tags."""
    errors: list[str] = []
    for path in iter_source_files(root):
        errors.extend(check_todo_text(read(path), str(path.relative_to(root))))
    return errors


def check_python_pins(root: Path) -> list[str]:
    """Keep the 3.11 floor, 3.14 pin, and ruff py311 target."""
    errors: list[str] = []
    python_version = read(root / ".python-version").strip()
    if python_version != "3.14":
        fail(errors, f".python-version must stay 3.14, not {python_version}")
    pyproject = read(root / "pyproject.toml")
    if 'requires-python = ">=3.11"' not in pyproject:
        fail(errors, "requires-python must stay >=3.11")
    if 'target-version = "py311"' not in pyproject:
        fail(errors, "Ruff target-version must stay py311")
    if "strict = true" not in pyproject:
        fail(errors, "mypy strict must stay on")
    if "[project.optional-dependencies]" not in pyproject:
        fail(errors, "pyproject.toml misses optional extras")
    extras = pyproject.split("[project.optional-dependencies]", 1)[1]
    extras = extras.split("[dependency-groups]", 1)[0]
    if re.search(r"^dev\s*=", extras, re.MULTILINE):
        fail(errors, "there is no dev extra")
    if "fastapi" not in extras:
        fail(errors, "the api extra must include FastAPI")
    group = pyproject.split("[dependency-groups]", 1)[1]
    if '"pytest' not in group or '"ruff' not in group:
        fail(errors, "pytest and ruff must stay in the default dev group")
    for workflow in (root / ".github" / "workflows").glob("*.yml"):
        text = read(workflow)
        for match in re.finditer(r'python-version:\s*"?(3\.\d+)"?', text):
            version = match.group(1)
            minor = int(version.split(".", 1)[1])
            if minor > 14:
                fail(errors, f"{workflow.name} selects Python {version}")
        if workflow.name == "ci.yml" and ('"3.11"' not in text or '"3.14"' not in text):
            fail(errors, "CI must run Python 3.11 and 3.14")
    return errors


def check_tooling(root: Path) -> list[str]:
    """uv is the only Python toolchain. Lockfiles stay committed."""
    errors: list[str] = []
    for name in FORBIDDEN_TOOLING:
        if (root / name).exists():
            fail(errors, f"{name} is not used in this repository")
    gitignore = read(root / ".gitignore")
    for tracked in ("uv.lock", "Cargo.lock", ".claude/"):
        if re.search(rf"^{re.escape(tracked.rstrip('/'))}/?$", gitignore, re.MULTILINE):
            fail(errors, f"{tracked} must not be gitignored")
    for path in ("uv.lock", "Cargo.lock", ".claude/settings.json"):
        if not (root / path).is_file():
            fail(errors, f"{path} must stay in the tree")
    if (root / "solution" / ".github" / "workflows").exists():
        fail(errors, "workflows live at .github/workflows/")
    if not (root / ".github" / "workflows" / "ci.yml").is_file():
        fail(errors, "CI workflow is missing from .github/workflows/")
    toolchain = read(root / "rust-toolchain.toml")
    if 'channel = "stable"' not in toolchain:
        fail(errors, "rust-toolchain.toml must stay on stable")
    return errors


def check_identity(root: Path) -> list[str]:
    """Keep the import name and the PyPI distribution name."""
    errors: list[str] = []
    pyproject = read(root / "pyproject.toml")
    if '\nname = "ferroguard"\n' not in pyproject:
        fail(errors, "PyPI distribution name must stay ferroguard")
    if 'module-name = "llm_guardrails._core"' not in pyproject:
        fail(errors, "import package must stay llm_guardrails")
    if not (root / "llm_guardrails" / "__init__.py").is_file():
        fail(errors, "llm_guardrails package is missing")
    return errors


def check_wrappers(root: Path) -> list[str]:
    """Detection stays in the Rust core. Wrappers import _core."""
    errors: list[str] = []
    for relative, needle in WRAPPER_CORE_IMPORTS.items():
        text = read(root / relative)
        if needle not in text:
            fail(errors, f"{relative} must import {needle}")
    for relative in DETECTION_WRAPPERS:
        text = read(root / relative)
        if "re.compile" in text:
            fail(errors, f"{relative} must not compile detection regexes")
    for name in (
        "pii_redactor.rs",
        "injection_detector.rs",
        "secrets.rs",
        "output_validator.rs",
        "action_policy.rs",
    ):
        if not (root / "src" / name).is_file():
            fail(errors, f"src/{name} must hold guard behaviour")
    return errors


def check_api(root: Path) -> list[str]:
    """The demo calls GuardrailsPipeline and does not load the environment."""
    errors: list[str] = []
    text = read(root / "api" / "main.py")
    if "GuardrailsPipeline" not in text:
        fail(errors, "api/main.py must call GuardrailsPipeline")
    for needle in ("os.environ", "getenv(", "load_dotenv", ".env-template"):
        if needle in text:
            fail(errors, f"api/main.py must not load environment ({needle})")
    if "X-Forwarded-For" not in text and "x-forwarded-for" not in text:
        fail(errors, "api/main.py must keep the forwarded-for rule")
    if "TRUSTED_PROXY_HOSTS" not in text:
        fail(errors, "api/main.py must keep the trusted-proxy set")
    return errors


def check_security_sinks(root: Path) -> list[str]:
    """Ban eval, browser sinks, wildcard CORS, and private keys in library code."""
    errors: list[str] = []
    patterns = (
        (re.compile(r"\beval\s*\("), "eval"),
        (re.compile(r"\bexec\s*\("), "exec"),
        (re.compile(r"innerHTML"), "innerHTML"),
        (re.compile(r"dangerouslySetInnerHTML"), "dangerouslySetInnerHTML"),
        (re.compile(r"allow_origins\s*=\s*\[\s*['\"]\*['\"]"), "wildcard CORS"),
    )
    scan_roots = [
        root / "src",
        root / "llm_guardrails",
        root / "api",
        root / ".github" / "workflows",
    ]
    for base in scan_roots:
        if not base.exists():
            continue
        for path in base.rglob("*"):
            if path.suffix not in {".py", ".rs", ".yml", ".yaml", ".json", ".html", ".js"}:
                continue
            text = read(path)
            relative = str(path.relative_to(root))
            for pattern, name in patterns:
                if pattern.search(text):
                    fail(errors, f"{relative} contains {name}")
            if re.search(
                r"^-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----$",
                text,
                re.MULTILINE,
            ):
                fail(errors, f"{relative} contains a private key block")
    return errors


def check_ci_wiring(root: Path) -> list[str]:
    """CI must keep the lint, type, test, and harness commands."""
    errors: list[str] = []
    ci = read(root / ".github" / "workflows" / "ci.yml")
    for needle in CI_NEEDLES:
        if needle not in ci:
            fail(errors, f"CI is missing `{needle}`")
    for workflow in (root / ".github" / "workflows").glob("*.yml"):
        if workflow.name == "release.yml":
            continue
        text = read(workflow)
        if "pypa/gh-action-pypi-publish" in text or "uv publish" in text:
            fail(errors, f"{workflow.name} must not publish a wheel")
    release = read(root / ".github" / "workflows" / "release.yml")
    header = release.split("jobs:", 1)[0]
    if "tags:" in header:
        fail(errors, "release.yml must not start from a tag push")
    sdist_parts = release.split("\n  sdist:", 1)
    if len(sdist_parts) != 2:
        fail(errors, "release.yml is missing the sdist job")
    else:
        sdist = sdist_parts[1].split("\n  pypi:", 1)[0]
        if "dtolnay/rust-toolchain@" not in sdist:
            fail(errors, "release sdist job must install the pinned Rust toolchain")
        if "rust-toolchain.toml" not in sdist:
            fail(errors, "release sdist job must read rust-toolchain.toml")
        if "maturin sdist" not in sdist:
            fail(errors, "release sdist job must run maturin sdist")
    return errors


def check_harness(root: Path) -> list[str]:
    """Skill trees stay symlinks. Hooks stay opted in. Settings stay tight."""
    errors: list[str] = []
    for prefix in (".cursor/skills", ".agents/skills"):
        for skill in ("git-workflow", "stack-guardrails"):
            path = root / prefix / skill
            if not path.is_symlink():
                fail(errors, f"{prefix}/{skill} must be a symlink")
    if not (root / ".claude" / "stack-guardrails.enabled").is_file():
        fail(errors, "stack guardrails marker is missing")
    settings = json.loads(read(root / ".claude" / "settings.json"))
    blob = json.dumps(settings)
    for command in PREAPPROVED:
        if command in blob:
            fail(errors, f"Claude settings must not pre-approve {command}")
    if settings.get("includeCoAuthoredBy") is not False:
        fail(errors, "Claude settings must not add Co-authored-by")
    return errors


def check_stream_tests(root: Path) -> list[str]:
    """Streaming tests must read event.results, not only the joined chunk."""
    errors: list[str] = []
    stream_files = [
        root / "tests" / "test_stream_parity.py",
        root / "tests" / "test_stream_redact.py",
        root / "tests" / "test_secrets.py",
        root / "tests" / "test_pii_restore.py",
    ]
    for path in stream_files:
        text = read(path)
        if "stream_output" in text and "event.results" not in text:
            fail(errors, f"{path.relative_to(root)} must check event.results")
    parity = read(root / "tests" / "test_stream_parity.py")
    if "post_process" not in parity or "stream_output" not in parity:
        fail(errors, "tests/test_stream_parity.py must keep public API parity")
    return errors


def check_action_tests(root: Path) -> list[str]:
    """Keep the deny-by-default action tests."""
    errors: list[str] = []
    text = read(root / "tests" / "test_action_policy.py")
    if "GuardrailsPipeline().guard_action" not in text:
        fail(errors, "action tests must cover a missing policy")
    if "allow_tools" not in text:
        fail(errors, "action tests must cover unset allow_tools")
    restore = read(root / "tests" / "test_pii_restore.py")
    if "single-pass" not in restore and "single pass" not in restore:
        fail(errors, "pii restore tests must keep the single-pass case")
    api = read(root / "tests" / "test_api.py")
    if "X-Forwarded-For" not in api:
        fail(errors, "API tests must keep the forwarded-for cases")
    return errors


def git_tracked(root: Path, relative: str) -> bool:
    """True when git tracks the path."""
    result = subprocess.run(
        ["git", "ls-files", "--error-unmatch", relative],
        cwd=root,
        check=False,
        capture_output=True,
        text=True,
    )
    return result.returncode == 0


def check_tracked(root: Path) -> list[str]:
    """Lockfiles and the harness stay in git."""
    errors: list[str] = []
    if not (root / ".git").exists():
        return errors
    for relative in ("uv.lock", "Cargo.lock", ".claude/settings.json"):
        if not git_tracked(root, relative):
            fail(errors, f"{relative} must stay committed")
    return errors


def skip_pr_shape(author: str, head_ref: str) -> bool:
    """Dependabot and release pull requests do not use the agent body shape."""
    return author == "dependabot[bot]" or head_ref.startswith("release/v")


def check_pr_event() -> list[str]:
    """On a pull request, the title and body must follow the repo shape."""
    if os.environ.get("GITHUB_EVENT_NAME") != "pull_request":
        return []
    if skip_pr_shape(os.environ.get("PR_AUTHOR", ""), os.environ.get("PR_HEAD_REF", "")):
        return []
    errors: list[str] = []
    title = os.environ.get("PR_TITLE", "")
    body = os.environ.get("PR_BODY", "")
    reason = check_subject(title)
    if reason:
        fail(errors, reason)
    errors.extend(check_pr_body(body))
    return errors


def collect(root: Path) -> list[str]:
    """Run every repository check."""
    errors: list[str] = []
    errors.extend(check_eval_freeze(root))
    errors.extend(check_unwrap(root))
    errors.extend(check_todos(root))
    errors.extend(check_python_pins(root))
    errors.extend(check_tooling(root))
    errors.extend(check_identity(root))
    errors.extend(check_wrappers(root))
    errors.extend(check_api(root))
    errors.extend(check_security_sinks(root))
    errors.extend(check_ci_wiring(root))
    errors.extend(check_harness(root))
    errors.extend(check_stream_tests(root))
    errors.extend(check_action_tests(root))
    errors.extend(check_tracked(root))
    errors.extend(check_pr_event())
    return errors


def self_test() -> int:
    """Plant faults and require each checker to catch them."""
    failures = 0

    def expect(condition: bool, label: str) -> None:
        nonlocal failures
        if not condition:
            print(f"self-test failed: {label}", file=sys.stderr)
            failures += 1

    expect(check_subject("✅ ci(lint): enforce agent rules as checks") is None, "good subject")
    expect(check_subject("fix the bug") is not None, "bad subject")
    expect(check_subject("🐛 fix(api): close the stream.") is not None, "trailing period")
    expect(check_pr_body("## What\n") != [], "missing headings")
    good_body = "\n".join(PR_HEADINGS)
    expect(check_pr_body(good_body) == [], "complete headings")
    why_now_only = "\n".join(heading for heading in PR_HEADINGS if heading != "## Why")
    why_errors = check_pr_body(why_now_only)
    expect("pull request body misses ## Why" in why_errors, "why now is not why")
    expect(
        check_pr_body(good_body + "\nThis note says generated with care.\n") == [],
        "generated with in prose",
    )
    expect(
        check_pr_body(good_body + "\nGenerated with Cursor\n") != [],
        "generated with trailer",
    )
    expect(skip_pr_shape("dependabot[bot]", "dependabot/uv/uv-1") is True, "dependabot skip")
    expect(skip_pr_shape("melroyanthony", "release/v0.11.0") is True, "release skip")
    expect(skip_pr_shape("melroyanthony", "cursor/example") is False, "normal pull request")
    saved = {
        key: os.environ.get(key)
        for key in (
            "GITHUB_EVENT_NAME",
            "PR_TITLE",
            "PR_BODY",
            "PR_AUTHOR",
            "PR_HEAD_REF",
        )
    }
    try:
        os.environ["GITHUB_EVENT_NAME"] = "pull_request"
        os.environ["PR_TITLE"] = "⬆️ Bump the uv group with 4 updates"
        os.environ["PR_BODY"] = "Bumps the uv group."
        os.environ["PR_AUTHOR"] = "dependabot[bot]"
        os.environ["PR_HEAD_REF"] = "dependabot/uv/uv-1"
        expect(check_pr_event() == [], "dependabot title and body skipped")
        os.environ["PR_TITLE"] = "🔖 chore(release): v0.11.0"
        os.environ["PR_BODY"] = "Release v0.11.0."
        os.environ["PR_AUTHOR"] = "melroyanthony"
        os.environ["PR_HEAD_REF"] = "release/v0.11.0"
        expect(check_pr_event() == [], "release title and body skipped")
        os.environ["PR_TITLE"] = "✅ ci(lint): enforce agent rules as checks"
        os.environ["PR_BODY"] = good_body
        os.environ["PR_AUTHOR"] = "melroyanthony"
        os.environ["PR_HEAD_REF"] = "cursor/enforce-agent-rules-06de"
        expect(check_pr_event() == [], "normal pull request accepted")
        os.environ["PR_BODY"] = "## What\n"
        expect(check_pr_event() != [], "normal pull request still checked")
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    expect(
        check_todo_text("# " + "TODO later\n", "demo.py") != [],
        "bare TODO",
    )
    expect(
        check_todo_text("# " + "TODO(#12): keep the pin\n", "demo.py") == [],
        "issue TODO",
    )
    allowed = 'static R: Lazy<Regex> = Lazy::new(|| Regex::new("a").unwrap());\n'
    expect(check_unwrap_text(allowed, "ok.rs") == [], "regex unwrap")
    denied = "fn parse(text: &str) { let _ = text.parse::<u8>().unwrap(); }\n"
    expect(check_unwrap_text(denied, "bad.rs") != [], "caller unwrap")
    tested = "#[cfg(test)]\nmod tests {\n    fn t() { None::<u8>.unwrap(); }\n}\n"
    expect(check_unwrap_text(tested, "test.rs") == [], "test unwrap allowed")

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        eval_dir = root / "evals" / "v1"
        eval_dir.mkdir(parents=True)
        payload = b"frozen\n"
        (eval_dir / "cases.jsonl").write_bytes(payload)
        digest = hashlib.sha256(payload).hexdigest()
        expect(
            check_eval_freeze(root, {"cases.jsonl": digest}) == [],
            "matching freeze",
        )
        (eval_dir / "cases.jsonl").write_bytes(b"edited\n")
        expect(
            check_eval_freeze(root, {"cases.jsonl": digest}) != [],
            "edited freeze",
        )

    if failures:
        return 1
    print("agent rule self-test ok")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Run the checkers or the self-test."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    errors = collect(ROOT)
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print("agent rules ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
