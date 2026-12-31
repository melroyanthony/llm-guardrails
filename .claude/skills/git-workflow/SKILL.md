---
name: git-workflow
description: Commit subjects, pull request shape, and direct releases from main. Use when committing, opening a PR, or changing release automation.
---

# Git workflow

## Commit subject

`<emoji> <type>(<scope>): <lower-case imperative>`. Under 72 characters. No trailing period. The body says why. Footers are `Closes #N`, `Fixes #N`, `Refs #N`, or `BREAKING CHANGE:`. No `Co-authored-by` and no "Generated with" trailer. CI checks the pull request title with `scripts/check_agent_rules.py`.

Types and emoji are the table in `AGENTS.md` and `scripts/commit-types.json`. Extra emoji that keep the same type: 🔥 🚚 🚨 💚 🎉 🔖.

## Pull request

Title is the subject. One label from `feature`, `bug`, `refactor`, `upgrade`, `docs`, `internal`, `breaking`, `security`.

Write the body in ASD-STE100 Simplified Technical English. Use active voice. Put one idea in each sentence. Keep each sentence at 20 words or fewer. Use the same term for the same thing. CI checks that the five required headings are present.

Body:

```markdown
## What

<what this pull request changes>

Closes #N

## Why

<why the current behaviour is wrong or incomplete>

## Why now

<why this change lands in this pull request>

## State changes

<see State changes below>

## Testing

<see Testing below>
```

Use `Refs #N` when the pull request must not close the issue. Omit the issue line when no issue exists.

Add a before/after Mermaid diagram when the pull request changes state, data or control flow, or a module or API boundary. Skip that diagram on docs, dependency bumps, and tiny fixes.

### State changes

Cover explicit and implicit state machines. Include flags, status fields, and nullable checks.

When state changes:

- Draw before and after Mermaid `stateDiagram-v2` diagrams.
- Add a transition table.
- Cover four failure cases: illegal states, interrupted work, concurrent writers, and dead ends.
- Back each case with concrete pull request evidence: exact test names and CI or run results.

When state does not change, write one line:

`State changes: none — <reason>`

### Testing

Name each suite that ran. Say what each suite checks. Give the rerun command. Name anything that was not verified.

Branch from `main` as `feat/issue-N-short-name` or `fix/issue-N-short-name`. Do not force-push a shared branch.

## Release

A releasable push to `main` opens a release pull request unless every releasable commit since the last tag is `docs`. `scripts/release_subject.py` takes the highest bump since the last tag and consumes `## Unreleased`. The job commits `🔖 chore(release): vX.Y.Z` on `release/vX.Y.Z` and does not push `main`. A person squash-merges that pull request. That merge starts the workflow again, which tags the commit in the same run, builds the abi3 wheels and sdist, and publishes them to PyPI with trusted publishing. A tag push does not start that work.

## Merge

Required CI is green. SWE has confirmed the current full head SHA with `staff-pr-review`, or the lead has waived a hold on that SHA. A new push needs a new confirmation. Escalate after 3 review rounds without confirmation, or on a disagreement.

Only when the human asks: `gh pr merge <number> --squash --delete-branch`.
