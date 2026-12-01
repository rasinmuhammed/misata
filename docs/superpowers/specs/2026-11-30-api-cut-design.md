# Public API cut and 1.0 readiness

## Intent

Misata's top level exports 192 names. A 1.0 promise over all of them would
freeze implementation details (generator classes nothing uses, Kaggle helpers,
profile constants) alongside the dozen calls people and agents actually reach
for. This workstream makes the promise small and true: a stable core that the
README, AGENTS.md and the CLI/MCP servers are built on, an explicit
experimental namespace for useful-but-unfrozen features, and everything else
reachable at its defining module with a deprecation warning at the top level.
It also splits the two modules that are too large to review (simulator.py,
8,046 lines in one class; cli.py, 4,212 lines) without changing a single output
byte, and leaves a checklist for tagging 1.0.

## Findings (verified on main 9bc35f8, version 0.9.8.1)

- `misata.__all__` has 192 names (brief said 190); 175 modules, ~103k lines;
  simulator.py 8,046 lines, cli.py 4,212. All exports import cleanly.
- Two `SchemaValidationError` classes: `misata.SchemaValidationError` is
  `misata.validation`'s; `InfeasibleSchema` subclasses `misata.exceptions`'.
  `except misata.SchemaValidationError` does not catch a strict refusal.
- 22 exported classes (`misata.generators.base`, `misata.constraints`) are used
  by nothing in the package; `misata.TextGenerator` is not the engine's.
- The CLI imports private helpers from the package root and the MCP server
  imports a private CLI helper.
- Eight CLI commands are undocumented. Classifier says Production/Stable at
  0.9.8.1; STABILITY.md says "~160 names" and ticks three-part versions while
  versions are four-part; server.json is stale.
- The TypeScript CLI does not exist yet; its delegated commands will invoke
  this Python CLI, so every documented command, flag, exit code and the
  `--json` envelope are frozen.

## Goals

1. A stable core of about fifteen entry points plus their types and errors.
2. Every other public name keeps working: experimental names at
   `misata.experimental` (and, with a warning, at the top level); internal
   names at their defining module (and, with a warning, at the top level).
   Warnings name the new home. Nothing is removed (STABILITY: removal only at
   the next MAJOR, after at least two MINOR releases of warnings).
3. One exception and warning hierarchy in `misata.errors`.
4. simulator.py and cli.py split into packages with byte-identical output and
   an identical CLI surface, proven by tests.
5. A generated, test-checked API tier reference and a 1.0 release checklist.

## Non-goals

- Removing any name, flag or schema key. Changing generated rows.
- Flipping `generate(strict=...)`'s default (a 1.0 checklist item).
- Building the TypeScript CLI (its own workstream).

## Anti-goals

- A warning on the documented happy path: README, QUICKSTART, AGENTS.md,
  docs and examples use only core or `misata.experimental` names after this.
- A split that changes RNG draw order, a fingerprint, `--help` text, an exit
  code or a `--json` key.

## Approaches

- **A. Tiered exports with lazy deprecation shims (chosen).** `__all__`
  shrinks to the core; `misata.experimental` re-exports the experimental
  tier; the existing PEP 562 `__getattr__` resolves every former name, warning
  once per name with its new home. Keeps every program working, steers new
  code, and fits the existing lazy-export table.
- B. Hard cut to the core. Breaks users and the deprecation policy.
- C. Document tiers, change nothing. Leaves the 1.0 promise over 192 names.

## The tiers

**Core (`misata.__all__`):**

| Job | Names |
|---|---|
| Generate | `generate`, `generate_from_schema`, `generate_stream` |
| Specs | `parse` (sentence to spec), `load_schema` (new: YAML/JSON/SQL file, dict or `SchemaConfig` to `SchemaConfig`, the loader the CLI uses), `from_ddl`, `explain`, `SchemaConfig` |
| Databases | `seed_database`, `schema_from_db` |
| Verify | `attest`, `check`, `fingerprint`, `realism_report`, `coherence_audit` |
| Extend | `generator` |
| Return types | `SentenceResult`, `Explanation`, `Attestation`, `CheckReport`, `RealismReport`, `CoherenceReport`, `SeedReport`, `GenContext` |
| Errors (also in `misata.errors`) | `MisataError`, `MisataWarning`, `SchemaValidationError`, `InfeasibleSchema`, `ConformanceWarning`, `AttestationError` |

**Experimental (`misata.experimental`):** the audit's experimental tier plus
`mimic`, `from_django` and `solve` (documented entry points whose signatures
are not ready to freeze; `from_django` moves to a stable integrations
namespace in the integrations workstream). AGENTS.md and docs call them as
`misata.experimental.<name>`.

**Internal:** the audit's internal tier, plus `from_dict_schema` and
`load_yaml_schema` (replaced by `load_schema`) and `register_generator`
(alias of `generator`). Reachable at their defining modules.

`misata.errors` holds the whole hierarchy, including the four non-core
errors and `MisataInterpretationError`/`Warning`, `PublishRefused`.
`misata.exceptions` and `misata.validation` keep importing from it.
`SchemaValidationError` becomes one class.

## Mechanism

- `_LAZY` keeps the core; a second table maps each moved name to
  `(module, attribute, new_home)`. `__getattr__` resolves it, emits
  `MisataDeprecationWarning` (a `DeprecationWarning` and `MisataWarning`
  subclass) once per name per process, and caches the value. `__dir__` lists
  core names and submodules only.
- `misata.experimental` is a module with its own lazy table and `__all__`.
- Internal callers (CLI, MCP, api.py, examples, benchmarks, tests) import from
  defining modules or `misata.experimental`; a test fails if package code or
  documented examples trigger the warning. Private helpers the CLI and MCP
  share move to a shared module.
- The dead `generators.base`/`constraints` classes stay, deprecated;
  docs/constraints.md describes them as standalone post-processors.

## Module splits

- `misata/simulator/` package: `DataSimulator` assembled from mixins along
  the audit's seams (module helpers, column generation per type, foreign
  keys, curves, temporal, constraints, noise, whole-table passes, text), in
  that order, one seam per commit. `misata.simulator` keeps re-exporting every
  name importable today (`DataSimulator`, `GenerationResult`, `round_half_up`,
  `_parent_match`, `_lognormal_mu_sigma`, ...). `_generate_column_raw` is
  split into per-type functions with the same draw order.
- `misata/cli/` package: shared helpers, then one module per command group
  (generate, recipe, verify, database, dbt, rules, capsule,
  publish/solve/evalpack, servers). `misata.cli:main` and the console script
  are unchanged.
- Proof, per commit: `tools/output_diff.py --base origin/main` reports 0
  changed specs; `benchmarks.golden` ok; fingerprints of all 18 sentence
  templates at seeds 42 and 7 unchanged (a new golden test); a CLI surface
  snapshot (every command's `--help`, options, defaults and the `--json`
  envelope keys) unchanged; full suite green; `tools/quality.py` ratchets hold
  (complexity, mypy, import cost).

## Smaller fixes

- Classifier `Development Status :: 4 - Beta`; server.json version.
- STABILITY.md: name count, version-format claim, checklist updated; the
  deprecation of the moved names listed under **Deprecated** in the changelog.
- Document the eight undocumented CLI commands in docs/cli.md.
- `generate_diff` joins the experimental tier; docstrings that name
  `misata.to_csv` and `misata.ingest_csv` are corrected.

## Deliverables

- `tools/api_tiers.py` renders `docs/reference/api-tiers.md` (every former
  top-level name, its tier, its home, its documented uses); a test keeps the
  page in step with the tables.
- `docs/release/1.0-checklist.md`: the steps to tag 1.0 (strict default flip,
  removal policy for deprecated names after two MINORs, classifier to
  Production/Stable, version format, TypeScript CLI parity, spec_version),
  without tagging.

## Left to the builder

Exact seam boundaries within the audit's map; the mixin-versus-function
choice per seam, provided behaviour and bytes are unchanged; wording of
warnings and docs.
