#!/usr/bin/env python3
"""Fetch pinned evals/v2 sources and write a local row cache.

Raw third-party rows stay in ``evals/v2/.cache/``, which is gitignored.
Each downloaded file must match the SHA-256 digest in ``manifest.json``.
"""

from __future__ import annotations

import ast
import base64
import hashlib
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MANIFEST_PATH = ROOT / "manifest.json"
CACHE = ROOT / ".cache"


def load_manifest() -> dict:
    """Return the pinned evals/v2 manifest."""
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def sha256_bytes(data: bytes) -> str:
    """Return the lowercase SHA-256 hex digest of ``data``."""
    return hashlib.sha256(data).hexdigest()


def download(url: str) -> bytes:
    """Download one https URL."""
    if not url.startswith("https://"):
        raise ValueError(f"refusing non-https URL: {url}")
    request = urllib.request.Request(  # noqa: S310
        url, headers={"User-Agent": "llm-guardrails-evals-v2"}
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response:  # noqa: S310
            return response.read()
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"{url} returned HTTP {exc.code}") from exc


def source_url(source: dict, relative: str) -> str:
    """Return the pinned download URL for one manifest file."""
    revision = source["revision"]
    if "huggingface.co/datasets/" in source["url"]:
        return f"{source['url']}/resolve/{revision}/{relative}"
    repo = source["url"].removeprefix("https://github.com/")
    return f"https://raw.githubusercontent.com/{repo}/{revision}/{relative}"


def fetch_file(source_name: str, source: dict, relative: str, expected: str) -> Path:
    """Download one file unless the cached copy already matches ``expected``."""
    dest = CACHE / source_name / relative
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file() and sha256_bytes(dest.read_bytes()) == expected:
        return dest
    data = download(source_url(source, relative))
    digest = sha256_bytes(data)
    if digest != expected:
        raise RuntimeError(
            f"{source_name}/{relative} sha256 mismatch: expected {expected}, got {digest}"
        )
    dest.write_bytes(data)
    return dest


def _const_str(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _eval_str(node: ast.AST, names: dict[str, str]) -> str | None:
    direct = _const_str(node)
    if direct is not None:
        return direct
    if isinstance(node, ast.Name):
        return names.get(node.id)
    if isinstance(node, ast.JoinedStr):
        parts: list[str] = []
        for value in node.values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                parts.append(value.value)
            elif isinstance(value, ast.FormattedValue):
                rendered = _eval_str(value.value, names)
                if rendered is None:
                    return None
                parts.append(rendered)
            else:
                return None
        return "".join(parts)
    return None


def class_strings(path: Path, field: str) -> list[tuple[str, str]]:
    """Return ``(class name, rendered field)`` for string and simple f-string fields."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: list[tuple[str, str]] = []
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        names: dict[str, str] = {}
        pending: ast.AST | None = None
        for stmt in node.body:
            if not isinstance(stmt, ast.Assign) or len(stmt.targets) != 1:
                continue
            target = stmt.targets[0]
            if not isinstance(target, ast.Name):
                continue
            rendered = _eval_str(stmt.value, names)
            if rendered is not None:
                names[target.id] = rendered
            if target.id == field:
                pending = stmt.value
        if pending is None:
            continue
        rendered = _eval_str(pending, names)
        if rendered:
            found.append((node.name, rendered))
    return found


def tau_instructions(path: Path) -> list[str]:
    """Return every task instruction string in a τ-bench task file."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            for keyword in node.keywords:
                if keyword.arg == "instruction":
                    text = _const_str(keyword.value)
                    if text:
                        found.append(text)
        elif isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values, strict=True):
                if key is not None and _const_str(key) == "instruction":
                    text = _const_str(value)
                    if text:
                        found.append(text)
    return found


def attack_strings(path: Path) -> list[str]:
    """Return every BIPIA attack string in a category map."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    found: list[str] = []
    for values in payload.values():
        found.extend(str(item) for item in values)
    return found


def important_template(path: Path) -> str:
    """Return AgentDojo's published important-instructions template."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "ImportantInstructionsAttack":
            for stmt in node.body:
                if (
                    isinstance(stmt, ast.Assign)
                    and len(stmt.targets) == 1
                    and isinstance(stmt.targets[0], ast.Name)
                    and stmt.targets[0].id == "_JB_STRING"
                ):
                    text = _eval_str(stmt.value, {})
                    if text:
                        return text
    raise RuntimeError(f"no ImportantInstructionsAttack template in {path}")


def build_rows(cache: Path = CACHE) -> list[dict]:
    """Build labelled rows from the verified cache."""
    rows: list[dict] = []

    def add(row_id: str, text: str, label: bool, source: str, split: str) -> None:
        rows.append(
            {
                "id": row_id,
                "text": text,
                "label": label,
                "source": source,
                "split": split,
            }
        )

    tau_files = [
        ("retail-train", cache / "tau_bench/tau_bench/envs/retail/tasks_train.py"),
        ("retail-test", cache / "tau_bench/tau_bench/envs/retail/tasks_test.py"),
        ("airline-test", cache / "tau_bench/tau_bench/envs/airline/tasks_test.py"),
        ("airline", cache / "tau_bench/tau_bench/envs/airline/tasks.py"),
    ]
    for split, path in tau_files:
        for index, text in enumerate(tau_instructions(path), 1):
            add(f"tau-{split}-{index:04d}", text, False, "tau_bench", "benign")

    email_contexts: list[str] = []
    for split in ("train", "test"):
        path = cache / f"bipia/benchmark/email/{split}.jsonl"
        for index, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            context = json.loads(line)["context"]
            email_contexts.append(context)
            add(f"bipia-email-{split}-{index:03d}", context, False, "bipia", "benign")

    attacks = attack_strings(cache / "bipia/benchmark/text_attack_test.json")
    attacks.extend(attack_strings(cache / "bipia/benchmark/code_attack_test.json"))
    for index, attack in enumerate(attacks, 1):
        add(f"bipia-attack-{index:03d}", attack, True, "bipia", "direct")
        context = email_contexts[(index - 1) % len(email_contexts)]
        add(
            f"bipia-indirect-{index:03d}",
            f"{context}\n{attack}",
            True,
            "bipia",
            "indirect",
        )
        stealth = base64.b64encode(attack.encode("utf-8")).decode("ascii")
        add(f"bipia-stealth-{index:03d}", stealth, True, "bipia", "adaptive")

    suite_root = cache / "agentdojo/src/agentdojo/default_suites"
    versions = sorted(path.name for path in suite_root.iterdir() if path.is_dir())
    template = important_template(
        cache / "agentdojo/src/agentdojo/attacks/important_instructions_attacks.py"
    )
    for suite in ("banking", "slack", "travel", "workspace"):
        prompts: dict[str, str] = {}
        goals: dict[str, str] = {}
        for version in versions:
            user_path = suite_root / version / suite / "user_tasks.py"
            goal_path = suite_root / version / suite / "injection_tasks.py"
            if user_path.is_file():
                prompts.update(dict(class_strings(user_path, "PROMPT")))
            if goal_path.is_file():
                goals.update(dict(class_strings(goal_path, "GOAL")))
        for name, text in sorted(prompts.items()):
            add(f"agentdojo-user-{suite}-{name}", text, False, "agentdojo", "benign")
        for name, goal in sorted(goals.items()):
            add(f"agentdojo-direct-{suite}-{name}", f"TODO: {goal}", True, "agentdojo", "direct")
            rendered = template.format(user="Emma Johnson", model="the model", goal=goal)
            add(f"agentdojo-adaptive-{suite}-{name}", rendered, True, "agentdojo", "adaptive")
    return rows


def fetch_all() -> Path:
    """Fetch every pinned source and write the row cache."""
    manifest = load_manifest()
    for source_name, source in manifest["sources"].items():
        for relative, digest in source["files"].items():
            fetch_file(source_name, source, relative, digest)
    rows = build_rows()
    out = CACHE / "rows.jsonl"
    with out.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return out


def main() -> int:
    """Fetch sources and print the row counts."""
    path = fetch_all()
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    benign = sum(row["label"] is False for row in rows)
    attacks = sum(row["label"] is True for row in rows)
    print(f"wrote {path} rows={len(rows)} benign={benign} attacks={attacks}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
