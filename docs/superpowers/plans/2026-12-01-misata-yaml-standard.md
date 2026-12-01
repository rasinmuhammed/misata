# misata.yaml Standard Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make `spec/` the single canonical, versioned definition of `misata.yaml`. It is checked against the loader and against every example, and it comes with a standalone specification.

**Architecture:**
- `spec/*.schema.json` is the hand-edited source.
- `schema/*.schema.json` is a generated mirror at the published URL.
- `misata/_schemas/` is filled at wheel build time and resolved from `spec/` in source checkouts.

**Tech Stack:** Python 3.10+, setuptools build_meta with a minimal `setup.py` `build_py` hook, jsonschema (already a test and dev dependency), PyYAML.

**Spec:** `docs/superpowers/specs/2026-12-01-misata-yaml-standard-design.md`

## Global Constraints

- **Generated output is byte-identical.** `python tools/output_diff.py --base origin/claude/nlp-sentences` reports 0 changed.
- **The published URL is unchanged.** `https://raw.githubusercontent.com/rasinmuhammed/misata/main/schema/misata.schema.json` keeps serving the full schema, and its `$id` is unchanged.
- **No new core dependency.** jsonschema stays out of `[project].dependencies`.
- **Ratchets.**
  - `python tools/quality.py --check` passes.
  - mypy errors stay at 29 or fewer.
  - New functions have complexity 15 or less.
- **Commits.**
  - Short messages.
  - No Co-authored-by trailer.
  - Commit with explicit paths: `git commit -m "<msg>" -- <paths>`.
  - `tests/` is gitignored, so add new test files with `git add -f`.
- **Comments and docstrings.** Describe present behaviour only. Never refer to history, bugs or tasks.

## Review Focus

- **A wheel installed without the repository.** `json_schema()` and the CLI envelope schema load from package data.
- **An sdist built and installed elsewhere.** The `spec/` files are in the sdist, so the build hook finds them.
- **`spec_version: 2`.** It is refused with `SchemaValidationError`, naming the supported versions. A dict schema with `__spec_version__` or `spec_version` behaves the same.
- **A YAML file without `name`.** It validates against the schema and loads with the stem as its name.
- **Windows checkouts.** No symlinks are used.

---

### Task 1: Canonical spec/ and the build hook

**Files:**
- Create: `spec/misata.schema.json`, `spec/rule-pack.schema.json`, `spec/cli-envelope.schema.json` (`git mv` from `misata/_schemas/`).
- Create: `setup.py` with a `build_py` subclass that copies `spec/*.schema.json` into `<build_lib>/misata/_schemas/`.
- Modify:
  - `MANIFEST.in` (create it if absent) to include `spec/*.json` and `spec/README.md`;
  - `pyproject.toml` package-data, so `_schemas/*.json` stays listed;
  - `misata/_schemas/__init__.py`;
  - `misata/yaml_schema.py` `json_schema()`;
  - `misata/cli_output.py` and any other reader of `_schemas`.
- Create: `tools/sync_spec.py` (`--check` and `--write`), which mirrors `spec/misata.schema.json` and `spec/rule-pack.schema.json` to `schema/`.
- Test: `tests/test_spec_files.py`.

**Interfaces:**
- Produces `misata._schemas.load(name: str) -> dict[str, Any]` and `misata._schemas.path(name: str) -> Traversable | Path`.
  - The package resource is used when it exists.
  - Otherwise the file comes from `Path(misata.__file__).parent.parent / "spec" / name`.
  - Otherwise it raises `FileNotFoundError`, naming the published URL.

- [ ] Write the tests:
  - `load("misata.schema.json")["$id"]` equals the current published URL.
  - `sync_spec --check` passes.
  - Editing a temporary copy makes `--check` fail. Pass the spec and mirror directories as arguments.
  - `python -m build --wheel` into `tmp_path` produces a wheel listing `misata/_schemas/misata.schema.json`, `rule-pack.schema.json` and `cli-envelope.schema.json`. Mark this test `slow` if the repo has that marker; otherwise keep it, since it runs in about 20 s.
  - `misata/_schemas/` in git holds no `.json` files: run `git ls-files misata/_schemas`.
- [ ] Run them and see them fail.
- [ ] Implement. Replace `test_public_schema_copy_matches_source` in `tests/test_schema_roundtrip_lint.py` with the sync check, and update other tests that open `misata/_schemas/*.json` by path to use `misata._schemas.load`.
- [ ] Run the full schema-related tests:
  `pytest tests -q -k "schema or envelope or spec or cli_surface"`.
  Run `output_diff`. Then commit "Make spec/ the canonical schema".

### Task 2: spec_version and an optional name

**Files:**
- Modify:
  - `spec/misata.schema.json`: add `spec_version` (`{"const": 1}` plus a description, optional) and remove `name` from `required`. Describe `name` as defaulting to the file's stem.
  - `misata/schema.py`: add `SchemaConfig.spec_version: int = 1`.
  - `misata/yaml_schema.py` and `misata/compat.py`: read `spec_version` from YAML and from dict `__spec_version__`, and add it to the envelope keys if that is how top-level keys are declared.
  - The serializer: write `spec_version` only when it is not 1.
  - Regenerate `schema/` with `tools/sync_spec.py --write`.
- Test: `tests/test_spec_version.py`.

**Interfaces:**
- Produces `misata.yaml_schema.SUPPORTED_SPEC_VERSIONS: tuple[int, ...] = (1,)`.

- [ ] Write the tests:
  - YAML with `spec_version: 1` loads.
  - `spec_version: 2` raises `misata.errors.SchemaValidationError`, whose message contains `"spec_version 2"` and `"1"`.
  - A dict with `__spec_version__: 2` does the same.
  - A YAML without `name` validates against `load("misata.schema.json")` and loads.
  - The fingerprint of a schema with and without `spec_version: 1` is equal.
  - `save_yaml_schema` round-trips without adding the key.
- [ ] Watch them fail, implement, watch them pass. Commit "Version the misata.yaml format".

### Task 3: Schema and loader contract, and the spec validator

**Files:**
- Create: `tools/validate_specs.py`.
  - It walks repository `*.yaml` and `*.yml` files whose top-level mapping has `tables`.
  - It skips `.github`, `node_modules`, build output and dbt files.
  - It also walks fenced `yaml` blocks with `tables` in `*.md` under the repo root, `docs/` and `examples/`. It skips `docs/superpowers/`, `blog/`, `research*/` and `grant-applications/`.
  - Each is validated with `jsonschema.Draft202012Validator`.
  - It prints `path[:block N]: <json pointer>: <message>`.
  - `--check` exits 1 on any error.
- Modify: the seven failing doc blocks should now pass because `name` is optional. Fix any other real errors in the docs, not in the schema, unless the loader accepts the construct; in that case fix the schema.
- Modify: `tests/test_schema_contract.py`, or create `tests/test_spec_contract.py`, to check both directions.
  - Top-level keys: schema `properties` == the loader's accepted top-level keys. Read these from `compat._ENVELOPE_KEYS`, `_DIRECT_TOP_LEVEL_KEYS` and the YAML loader's own key set; do not hand-keep a list.
  - Table, column and relationship fields: each schema property is read by the loader, and each field the loader reads is in the schema.
  - If an existing test already covers one direction, extend it rather than duplicate it.
- Test: `tests/test_validate_specs.py`.
  - The repo passes `--check`.
  - A temporary markdown file with an invalid block fails with its path and pointer.
- [ ] TDD as above. Commit "Validate every example spec against the schema".

### Task 4: Clean descriptions

- Rewrite every `description` in `spec/*.schema.json` that narrates history, compares with a former field or quotes a docstring's rationale. It becomes one or two present-tense sentences on what the field does and what it guarantees.
- Keep the guarantees. Drop the reST markup.
- Run `tools/sync_spec.py --write`.
- Test: assert no description contains "used to", "previously", "before this", "was refused" or "``". Commit "Describe every field in present tense".

### Task 5: The standalone specification and SchemaStore content

**Files:**
- Create: `spec/README.md`. It covers the sections in design goal 4, plus a conformance section and versioning rules, and is written so that an implementer in another language can build against it. Draw every declaration's guarantee from the schema and `docs/reference/declarations.md`.
- Create: `spec/v1/misata.schema.json` as a generated copy, written by `sync_spec`, whose `$id` is the v1 URL.
- Create: `docs/reference/spec.md`, which includes `spec/README.md` with the snippet syntax the docs already use, or links to it if the docs do not use snippets. Add it to the mkdocs navigation.
- Fix `docs/validate.md` to name `misata.schema.json`.
- Create: `docs/release/schemastore.md` with the exact JSON to replace in SchemaStore's `src/api/json/catalog.json`. Keep `url` and `fileMatch` as they are, and add `"versions": {"1": "https://raw.githubusercontent.com/rasinmuhammed/misata/main/spec/v1/misata.schema.json"}`. Include a PR title and body for the user to submit.
- Add a CHANGELOG Unreleased entry for each of: `spec_version`, optional `name`, `spec/`, and `tools/validate_specs.py`.
- Commit "Write the misata.yaml specification".

### Final verification

- The full suite: `python -m pytest tests -q -p no:cacheprovider -W error::misata.errors.MisataDeprecationWarning`.
- `quality.py --check`, mypy, `output_diff` (0 changed), `snapshot_goldens --check`, `benchmarks.golden`, `sentence_score --parse-only --check`.
- `python -m build`, then install the wheel into a fresh venv. Without the repository on the path, `misata.experimental.json_schema()["$id"]` loads, and `misata generate` runs on a schema that has no `name`.
