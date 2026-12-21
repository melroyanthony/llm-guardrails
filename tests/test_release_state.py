"""Property tests for the explicit release recovery state machine."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from hypothesis import example, given
from hypothesis import strategies as st

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = str(ROOT / "scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import release_recover  # noqa: E402

_SUBJECT = "🔖 chore(release): v0.3.1"
_TAGS = st.sampled_from(["v0.3.1", "v0.3.2", "not-a-tag", ""])
_SUBJECTS = st.sampled_from([_SUBJECT, "🔖 chore(release): v0.3.2", "feat: other"])
_COUNTS = st.integers(min_value=-1, max_value=3)


def _inputs():
    return st.tuples(_TAGS, _SUBJECTS, st.booleans(), _COUNTS, st.booleans(), st.booleans())


@given(_inputs())
@example(("v0.3.1", _SUBJECT, False, 0, False, True))
@example(("v0.3.1", _SUBJECT, False, 0, True, True))
def test_plan_matches_the_classified_transition(inputs: tuple) -> None:
    tag, subject, release_exists, asset_count, pypi_succeeded, sbom_acceptable = inputs
    state = release_recover.classify_release_state(
        tag,
        subject,
        release_exists,
        asset_count,
        pypi_succeeded=pypi_succeeded,
        sbom_acceptable=sbom_acceptable,
    )
    decision = release_recover.plan(
        tag,
        subject,
        release_exists,
        asset_count,
        pypi_succeeded=pypi_succeeded,
        sbom_acceptable=sbom_acceptable,
    )
    assert decision == release_recover.transition_release_state(state, tag)
    assert decision["action"] in {"continue", "recover", "sbom"}
    if decision["action"] == "continue":
        assert decision["tag"] == ""
    else:
        assert decision["tag"] == tag.strip()
        assert release_recover.workflow_mode(decision["action"]) in {"wheels", "sbom"}


@given(_inputs())
def test_plan_is_idempotent_across_interrupted_retries(inputs: tuple) -> None:
    first = release_recover.plan(
        inputs[0],
        inputs[1],
        inputs[2],
        inputs[3],
        pypi_succeeded=inputs[4],
        sbom_acceptable=inputs[5],
    )
    second = release_recover.plan(
        inputs[0],
        inputs[1],
        inputs[2],
        inputs[3],
        pypi_succeeded=inputs[4],
        sbom_acceptable=inputs[5],
    )
    assert first == second


@given(st.booleans(), _COUNTS, st.booleans(), st.booleans())
@example(False, 0, False, True)
def test_matching_tag_without_release_is_never_stranded(
    release_exists: bool,
    asset_count: int,
    pypi_succeeded: bool,
    sbom_acceptable: bool,
) -> None:
    state = release_recover.classify_release_state(
        "v0.3.1",
        _SUBJECT,
        release_exists,
        asset_count,
        pypi_succeeded=pypi_succeeded,
        sbom_acceptable=sbom_acceptable,
    )
    decision = release_recover.plan(
        "v0.3.1",
        _SUBJECT,
        release_exists,
        asset_count,
        pypi_succeeded=pypi_succeeded,
        sbom_acceptable=sbom_acceptable,
    )
    if not release_exists and asset_count >= 0:
        assert state in {
            release_recover.ReleaseState.TAGGED,
            release_recover.ReleaseState.TAGGED_PUBLISHED,
        }
        assert decision["action"] in {"recover", "sbom"}
        assert decision["tag"] == "v0.3.1"
        if pypi_succeeded:
            assert decision["action"] == "sbom"
        else:
            assert decision["action"] == "recover"


@given(_TAGS, _SUBJECTS, st.booleans(), _COUNTS, st.booleans(), st.booleans())
def test_illegal_tag_or_subject_never_recovers(
    tag: str,
    subject: str,
    release_exists: bool,
    asset_count: int,
    pypi_succeeded: bool,
    sbom_acceptable: bool,
) -> None:
    match = release_recover.TAG_RE.fullmatch(tag.strip())
    version = release_recover.release_version(subject)
    if match and version == match.group(1) and asset_count >= 0:
        return
    state = release_recover.classify_release_state(
        tag,
        subject,
        release_exists,
        asset_count,
        pypi_succeeded=pypi_succeeded,
        sbom_acceptable=sbom_acceptable,
    )
    assert state is release_recover.ReleaseState.INVALID
    assert release_recover.plan(
        tag,
        subject,
        release_exists,
        asset_count,
        pypi_succeeded=pypi_succeeded,
        sbom_acceptable=sbom_acceptable,
    ) == {"action": "continue", "tag": ""}


def test_workflow_mode_rejects_continue_and_unknown_actions() -> None:
    for action in ("continue", "", "publish", "tag"):
        try:
            release_recover.workflow_mode(action)
        except SystemExit as exc:
            assert "refusing action" in str(exc)
        else:
            raise AssertionError(f"{action!r} was accepted")


def test_pagination_finds_a_publish_run_past_the_first_page() -> None:
    pages = [
        {
            "workflow_runs": [
                {
                    "id": index,
                    "status": "completed",
                    "conclusion": "success",
                    "head_sha": "later",
                }
                for index in range(100)
            ]
        },
        {
            "workflow_runs": [
                {
                    "id": 42093909645,
                    "status": "completed",
                    "conclusion": "failure",
                    "head_sha": "published",
                }
            ]
        },
    ]
    tags = [{"name": "v0.3.1", "sha": "t31", "parent": "p31"}]

    def is_ancestor(ancestor: str, head: str) -> bool:
        return ancestor == "t31" and head in {"published", "later"}

    def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        if argv[:2] == ["gh", "api"] and "--paginate" in argv:
            return subprocess.CompletedProcess(argv, 0, json.dumps(pages), "")
        if argv[:3] == ["gh", "run", "view"]:
            conclusion = "success" if argv[3] == "42093909645" else "skipped"
            return subprocess.CompletedProcess(
                argv,
                0,
                json.dumps(
                    {
                        "jobs": [
                            {"name": "Publish to PyPI", "conclusion": conclusion},
                            {"name": "Release SBOM", "conclusion": "failure"},
                        ]
                    }
                ),
                "",
            )
        raise AssertionError(argv)

    assert release_recover.publish_succeeded(
        "melroyanthony/llm-guardrails",
        "v0.3.1",
        run=run,
        tags=tags,
        is_ancestor=is_ancestor,
    )


def test_missing_release_is_created_before_sbom_upload(tmp_path: Path) -> None:
    sbom = tmp_path / "ferroguard.spdx.json"
    import release_sbom

    document = release_sbom.build_release_sbom(
        "0.3.1",
        ["pydantic>=2.0,<3.0"],
        [{"filename": "ferroguard-0.3.1.tar.gz", "sha256": "a" * 64}],
        "2026-11-05T00:00:00Z",
    )
    sbom.write_text(json.dumps(document), encoding="utf-8")
    calls: list[list[str]] = []

    def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(list(argv))
        if argv[:3] == ["gh", "release", "view"]:
            if any(call[:3] == ["gh", "release", "create"] for call in calls):
                return subprocess.CompletedProcess(argv, 0, '{"tagName":"v0.3.1"}', "")
            return subprocess.CompletedProcess(argv, 1, "", "release not found")
        if argv[:3] == ["gh", "release", "create"]:
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[:3] == ["gh", "release", "upload"]:
            return subprocess.CompletedProcess(argv, 0, "", "")
        raise AssertionError(argv)

    release_recover.upload_release_asset(
        "v0.3.1",
        sbom,
        "melroyanthony/llm-guardrails",
        run=run,
    )
    assert calls[1][:4] == ["gh", "release", "create", "v0.3.1"]
    assert "--verify-tag" in calls[1]
    assert calls[-1][:3] == ["gh", "release", "upload"]
