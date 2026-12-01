# misata.yaml as a standard

## Intent

`misata.yaml` should be a file format anyone can write, check and implement against without
reading Misata's Python. Editors already fetch its JSON Schema through SchemaStore. This work
makes that schema the one canonical, versioned definition: it is checked against the loader,
every example in the repository is checked against it, and a standalone specification sits
next to it. The TypeScript CLI will later read the same files.

## Findings (verified on claude/nlp-sentences b4dc999)

- **Two copies.** The schema exists twice, as `schema/misata.schema.json` and
  `misata/_schemas/misata.schema.json`. A test keeps the two equal.
- **SchemaStore is already live.** The catalog entry `misata.yaml` matches `misata.yaml`,
  `misata.yml`, `*.misata.yaml` and `*.misata.yml`. It points at
  `raw.githubusercontent.com/rasinmuhammed/misata/main/schema/misata.schema.json`.
  So does the `# yaml-language-server` header that `misata init` writes into users' files.
  That URL must keep working.
- **The schema is stricter than the loader.** It requires `name`, but the YAML loader
  defaults `name` to the file's stem. Seven documented snippets therefore show as errors in
  any editor:
  - README.md and PYPI.md;
  - five guide and reference pages.

  Of the remaining blocks, 25 doc blocks and 12 repository YAML files validate.
- **No format version.** No `spec_version` key exists, so a future breaking change has no
  way to be declared or refused.
- **Field descriptions narrate history.** Some descriptions are copied from Python docstrings
  that say what an older field did. Editors show these as hover text.
- **A wrong filename in the docs.** `docs/validate.md` names `misata_schema.json`, which
  does not exist.
- **CI does not validate files.** It does not check repository YAML or documentation blocks
  against the schema.

## Goals

1. **One canonical file.**
   - `spec/misata.schema.json` is the single hand-edited source, alongside
     `rule-pack.schema.json` and `cli-envelope.schema.json`.
   - `schema/misata.schema.json` is generated from it and stays byte-identical, so the
     published URL keeps serving the full schema.
   - `misata/_schemas/` stops being a committed copy. The wheel gets the files at build time,
     and source checkouts read `spec/`.
2. **A format version.**
   - A top-level `spec_version` is optional, defaults to `1`, and the schema accepts only
     `1`.
   - The loader refuses an unknown version with an error that names the versions it
     supports.
   - Versioning rules in `spec/README.md`:
     - additive keys keep the version;
     - a change to meaning or a removal bumps it;
     - each released version is published at `spec/v<N>/misata.schema.json`.
3. **Schema and loader agree.**
   - `name` becomes optional, documented as defaulting to the file stem.
   - A contract test runs both ways:
     - every top-level key and table, column and relationship field the loader reads is in
       the schema;
     - every key the schema allows is read by the loader.
   - Every repository spec and documentation block that the loader accepts validates
     against the schema.
4. **A standalone specification.** `spec/README.md` describes, without referring to the
   implementation:
   - the document's structure;
   - tables, columns and types;
   - relationships;
   - each declaration family and what it guarantees;
   - seeds and determinism;
   - versioning;
   - conformance: what a conforming generator must hold, and how `misata attest` checks it.
5. **A CI check.**
   - `tools/validate_specs.py` validates every `misata.yaml`-shaped file and every
     documentation YAML block that has `tables`.
   - `--check` exits non-zero on the first error and prints the path and the JSON pointer.
   - The test suite runs it, so CI does.
6. **SchemaStore.** Prepare the update to the existing entry, which adds a `versions` map to
   the versioned URL. The user submits it.
7. **Clean descriptions.** Every description says what the field does now, in present
   tense.

## Non-goals

- The TypeScript CLI. It is its own workstream and consumes `spec/` as is.
- Changing what any schema generates. Output stays byte-identical:
  `tools/output_diff.py` reports 0 changed specs.

## Anti-goals

- Breaking the published URL or any user's editor header.
- A schema that rejects a file the loader accepts, or accepts a file the loader rejects
  for its structure.
- Two hand-edited copies of the schema.

## Approaches

- **A. Canonical in `spec/`, generated mirror in `schema/`, packaged at build time (chosen).**
  - The URL and SchemaStore keep working.
  - There is one source to edit.
  - The wheel carries the files without a committed copy in the package.
- **B. Make `schema/misata.schema.json` a `$ref` alias to `spec/`.**
  - It saves one generated file.
  - It relies on every editor and validator resolving a remote relative `$ref`, which
    IntelliJ and some CI validators handle inconsistently.
  - Rejected for a file that millions of SchemaStore lookups reach.
- **C. Keep the schema inside the package and point `spec/` at it.** This puts the
  standard inside one implementation, which is what this work exists to undo.

## Design

- **Build step.**
  - A minimal `setup.py` adds a `build_py` step that copies `spec/*.schema.json` into the
    build's `misata/_schemas/`.
  - `misata/_schemas/__init__.py` resolves a schema in this order:
    1. the package resource, when one exists (the wheel);
    2. otherwise `<repo>/spec/<file>` (a source checkout or an editable install).
  - `json_schema()` and the CLI envelope reader use that resolver.
  - A test builds the wheel and asserts the three files are inside it.
- **Mirror.**
  - `tools/sync_spec.py` writes `schema/*.schema.json` from `spec/`.
  - `--check` fails on any difference, and the test suite runs `--check`.
  - The existing `$id` stays at the `schema/` URL, so the published identity does not move.
- **Versioning.**
  - `spec_version` is added to the schema, the loader and `SchemaConfig`, and is accepted in
    a dict schema.
  - It is not part of the spec hash when it equals the default, so existing hashes stay
    stable.
- **Docs.**
  - `docs/reference/spec.md` includes `spec/README.md`, and the navigation links it.
  - `docs/validate.md` names the right file.

## Left to the builder

- The spec's prose and section order, within the goals.
- How the contract test enumerates the loader's keys, as long as it reads them from the
  loader's own key sets and not from a hand-kept list.
