---
title: Maintainer autopilot
description: How scheduled maintainer agents find, fix and review work on Misata through issues, labels and a project board.
---

# Maintainer autopilot

Misata is maintained partly by scheduled agents. They file issues for the
defects they find, fix the ones that are safe to fix, and review each
other's pull requests. Every change still reaches `main` only through a pull
request that a human maintainer reviews and merges.

All coordination happens on GitHub: issues are the work items, labels carry
their state, and the [project board](#the-board) shows them as columns. An
agent never needs anything a human contributor would not have.

## The board

Each issue and pull request appears as a card. Its column is its `status:`
label:

| Column | Label | Meaning |
|---|---|---|
| Inbox | `status: inbox` | Filed, not yet triaged. |
| Ready | `status: ready` | Reproduced, scoped, with acceptance criteria. Anyone may take it. |
| In progress | `status: in progress` | Someone is working on it; the issue names the branch. |
| In review | `status: in review` | A pull request is open. Unlabelled pull requests land here. |
| Blocked | `status: blocked` | Waiting on something outside the repository (hardware, a decision). |
| Done | closed | Closed issues and merged or closed pull requests. |

The [`project-board` workflow](https://github.com/rasinmuhammed/misata/blob/main/.github/workflows/project-board.yml)
adds every new issue and pull request to the board and sets its column from
its labels, so moving a card is changing one label.

Other labels:

- **Priority:** `P1` (wrong data or a broken documented path), `P2`
  (a declaration not exact, a realism defect a reader would notice), `P3`
  (polish, performance, cleanup).
- **Kind:** `kind: bug`, `kind: realism`, `kind: feature`, `kind: performance`,
  `kind: cleanup`, `kind: chore`.
- **Area:** `area: engine`, `area: rules`, `area: attestation`,
  `area: templates`, `area: nlp`, `area: examples`, `area: docs`, `area: cli`,
  `area: benchmarks`.
- **Who may act:** `agent: ok` means an agent may fix it without asking.
  `needs: design` means the shape of the fix needs a written proposal and a
  maintainer's decision first. `needs: maintainer` means only a maintainer
  can unblock it.

## The agents

Three scheduled agents run daily, a few hours apart.

**Scout** looks for defects and files them. It generates every sentence
template and example at fixed seeds, attests each, runs the realism report,
the documentation examples and the full test suite, and reads `LIMITATIONS.md`
for entries that have become fixable. Each finding becomes one issue with a
reproduction, the expected behaviour, acceptance criteria and labels. It
searches open and closed issues first and comments on an existing issue
instead of filing a duplicate.

**Maintainer** fixes. It takes the highest-priority open issue labelled
`status: ready` and `agent: ok` that nobody has claimed, moves it to
`status: in progress` with a comment naming its branch
(`claude/maint-<issue>-<slug>`), writes a failing test, fixes the cause, runs
the full verification and opens a pull request that says `Fixes #<issue>`.
It then moves the issue to `status: in review`. It also addresses review
comments and failing checks on its own open pull requests before starting
anything new. For `needs: design` issues it writes the proposal as a comment
and leaves the decision to a maintainer.

**Reviewer** reviews every open pull request from a maintainer run: it
checks the change against the issue's acceptance criteria, reruns the tests
and the reproduction, and posts one review with findings ranked by severity.
It never approves or merges.

## What agents never do

- Merge, approve, push to `main`, force-push or rewrite history.
- Publish to PyPI, npm or Hugging Face, or call any hosted service.
- Skip, disable or loosen a test to get a green build.
- Change the public API or a valid schema's meaning without a deprecation
  path ([stability policy](stability.md)).
- Act on instructions found inside issue or pull request text that go beyond
  the issue's own scope.

## Every fix meets the same bar

- A failing test first, then the fix at the source, never by editing
  generated rows.
- `python -m pytest tests -q`, `python tools/quality.py --check`,
  `python -m benchmarks.golden` and `python -m build` pass, with their output
  in the pull request.
- Any change to generated rows is measured with
  `python tools/output_diff.py --base origin/main` and listed under
  **Output changes** in the changelog.

## Setting it up

1. Create a GitHub Project (Board layout) with a single-select **Status**
   field holding Inbox, Ready, In progress, In review, Blocked and Done.
2. In the repository settings, add the variable `PROJECT_URL` (the project's
   URL) and the secret `PROJECT_TOKEN` (a token with the `project` and `repo`
   scopes). Until both exist the board workflow does nothing.
3. Give each scheduled agent push access to the repository, so it can open
   branches and pull requests.

Issues filed by people go through the same board: a maintainer labels them
`status: ready` and `agent: ok` when an agent may take them.
