---
title: "Stability Policy, What Holds Across Misata Versions"
description: "Which outputs Misata keeps stable between releases: declared outcomes and integrity always, individual rows only within one version, and how output changes and deprecations are announced."
---

<!-- Mirrors STABILITY.md at the repository root. Edit both together. -->

# Stability policy

> **Status: adopted, October 2026.** Release cadence, the Output changes
> changelog section and the deprecation window apply from 0.9.7. Semantic
> versioning and the cross-version guarantees below apply from 1.0; until
> then a MINOR bump (0.9 to 0.10) may break, and is announced as Breaking in
> the changelog.

A test-data library is something people pin in CI and regenerate fixtures
from months later. That only works if what changes between versions is
predictable. This page says what Misata guarantees across versions, what it
does not, and how changes are announced.

## Versioning

From 1.0, versions are `MAJOR.MINOR.PATCH`, as in
[Semantic Versioning](https://semver.org):

| Bump | May contain | Never contains |
|---|---|---|
| PATCH (1.4.**2**) | bug fixes that do not change generated rows for a valid schema | new features, changed output bytes, removed or renamed API |
| MINOR (1.**5**.0) | new declarations, new defaults, realism improvements, changed output bytes (announced) | removed or renamed public API, a valid schema becoming invalid |
| MAJOR (**2**.0.0) | removals and breaking changes, each listed with a migration note | changes without a migration note |

Before 1.0 a release may carry a fourth part for a follow-up fix to the
same MINOR (`0.9.8.1`). From 1.0 every version has exactly three parts.

## Release cadence

Releases are batched: at most one MINOR a fortnight, and a PATCH only when a
fix is worth shipping on its own. Several fixes a day go into one release, not
several. A release that changes generated output says so in a dedicated
**Output changes** section of the changelog, naming the columns or
declarations affected.

## What holds across versions

These hold for any schema that was valid in the version it was written for,
across every MINOR and PATCH release of the same MAJOR:

- **Declared outcomes.** A declared curve total, rate, share, retention,
  roll-up, lifecycle, ledger identity or event-log correspondence comes out
  exactly as declared, and the story audit and `misata.conformance` check it
  from the rows, independently of the generator.
- **Integrity.** Zero foreign-key orphans; unique columns are unique;
  declared widths, ranges and choices hold.
- **The schema language.** A valid YAML or dict schema stays valid. A
  declaration that has to change is deprecated first (below), never silently
  reinterpreted.
- **The public API.** Names in `misata.__all__` and documented CLI commands
  and flags keep working.

## What may change

- **Individual rows.** The same schema and seed produce byte-identical output
  within one MINOR series (all 1.5.x), at any `batch_size`, held in memory or
  streamed (`generate_stream`, `bounded_memory=True`, `misata generate -o`).
  A MINOR release may change rows: new
  realism defaults, better priors, fixed bugs. Pin the MINOR version
  (`misata~=1.5.0`) when exact bytes matter; record the version with any
  fixture you check in. `misata.fingerprint(tables)` gives one canonical
  hash per table and for the whole dataset (independent of file format and
  dtype); check it into your fixtures to detect any change. Misata's own CI
  regenerates a set of story, dict and DDL schemas on Linux, macOS and
  Windows and requires the same fingerprints on all three
  (`python -m benchmarks.golden`).
- **Undeclared defaults.** Anything you did not declare (a distribution
  Misata chose, a time-of-day rhythm, popularity weighting) is a default, and
  defaults improve. Declare it to make it a guarantee.
- **Warnings and messages.** Wording is not API.

## API tiers

Every name of the Python API belongs to one tier, listed in
[API tiers](reference/api-tiers.md):

- **Core** is `misata.__all__`. Core names and their signatures are promised
  for all of 1.x: a change that would break a caller waits for 2.0.
- **Experimental** is `misata.experimental`. These names work and are tested,
  but a MINOR release may change their signatures; each such change has a
  changelog entry.
- **Internal** names are everything else. They are not public, and may
  change or go in any release.

## Sentences

A sentence given to `misata.generate()` is read by a rule parser, and what it
recognises is a guarantee:

- **Recognised counts, rates and attributes hold exactly.** "500 users" gives
  500 rows, "12% churn" gives `round_half_up(500 x 0.12)` churned users (ties
  round up), and "monthly subscriptions" makes every subscription monthly.
  Each is measured against the generated rows, not assumed.
- **The report lists everything else.** `result.report` names each claim the
  sentence made as `honored`, `interpreted` (a qualitative phrase, with how it
  was read) or `not_honored` (with the reason), and every choice the template
  made because the sentence did not say. A claim that is not honoured also
  emits a `MisataInterpretationWarning`.
- **`strict` defaults to `False` until 1.0**, so a not-honoured claim warns and
  the data is still returned. From 1.0 it defaults to `True`: a sentence that
  is not honoured exactly raises `MisataInterpretationError`. Pass `strict`
  explicitly if your code must behave the same on both sides of 1.0.

What the parser recognises may grow, and the defaults the report lists may
improve: a phrase reported as not honoured may become honoured in a later
release. `SentenceResult`, `Interpretation`, `MisataInterpretationWarning` and
`MisataInterpretationError` are imported from `misata.interpretation` and
`misata.errors`, not from the top-level `misata` namespace (see
[API tiers](reference/api-tiers.md)).

## Domain rules

A domain rule is named `<pack>.<name>` and carries a `version`:

- **A rule id is never reused.** A rule that is withdrawn keeps its id
  retired; a new property gets a new id.
- **A change of meaning bumps the version.** Any change to what a rule
  accepts or refuses (its SQL, its roles, its param defaults) ships as the
  next `version`; wording, hints and fixtures that leave its verdicts alone
  do not.
- **Certificates and bindings name `id@version`.** A certificate records the
  version each rule was checked against (`rule.<id>@<version>[<table>]`), and
  a binding may pin one with `version`.
- **A pinned version that no longer ships is refused.** A binding that pins
  a version the installed pack does not define is refused
  (`rule_version_mismatch` before generation, an error from `misata check`
  and `misata attest`), never checked under the newer meaning.
- **New certificate fields are additive.** `rules`, `requireExercised`,
  `skipped`, the `gt` comparator, a subject's `annotations.columnTypes` and
  the `domain_rule`, `domain_rule_exercised` and `domain_rule_required`
  invariant kinds were added within certificate predicate v1, with the other
  invariant kinds listed in
  [certificate-v1.md](attestation/certificate-v1.md#kinds). `rules`,
  `gt` and the `domain_rule` kinds appear only when a rule is bound
  (`domain_rule_required` only when `requireExercised` is set), `skipped`
  only when a claim is skipped, `requireExercised` only when it is asked for
  and `columnTypes` only on a file whose reader would mistype a column. The
  [Versioning](attestation/certificate-v1.md#versioning) section says
  what a reader that ignores each one sees.

## Deprecation

A public name, CLI flag or schema key that is going away first emits a
`MisataDeprecationWarning` (a `DeprecationWarning`) naming its replacement, for at least two MINOR releases,
and is removed only in the next MAJOR. The changelog lists every deprecation
under **Deprecated**.

## Checklist before 1.0

- [x] Adopt this page.
- [x] Batched releases (0.9.7).
- [x] Changelog notes carry **Output changes** and **Breaking** sections.
- [x] Duplicate exports removed from `misata.__all__`.
- [ ] Flip `misata.generate(strict=...)` to `True` and update the examples that rely on the warning.
- [x] Decide which names are public at 1.0: the 30 core names in
      `misata.__all__`, with the rest experimental or internal and
      deprecated at the package root with a warning
      ([API tiers](reference/api-tiers.md)).
- [ ] Three-part versions from 1.0 (0.9.8.1 still has four).
- [ ] Set the `Development Status` classifier to `5 - Production/Stable` at
      1.0 (it is `4 - Beta` until then).

The next release is 0.9.9, for fixes, realism and value
([0.9.9 release plan](release/0.9.9.md)). 1.0 follows only after 0.9.9 has
been evaluated in use. The full list for 1.0, with who does each step of the
release, is the [1.0 release checklist](release/1.0-checklist.md).
