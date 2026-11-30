# misata.__all__ audit (0.9.8.1, origin/main 9bc35f8)

192 names in `misata.__all__`; all import cleanly; no duplicates; `_LAZY` and `__all__` agree (plus the 6 one-liners and `enrich_text` defined in `__init__.py` and the `spark` submodule).
Proposed tiers: **core 29** (17 entry points/types + 7 return types + 5 errors), **experimental 64**, **internal 99**.

Columns: *top-level uses* counts `misata.<name>`, `from misata import <name>` and backticked doc mentions per surface. *via module* counts `from <defining module> import <name>` (how the CLI, MCP and most tests actually reach things). Surfaces: README, PYPI, QS = QUICKSTART, AGENTS, docs (docs/**/*.md minus docs/superpowers), ex (examples py/yaml), ex.md (examples READMEs), tests, MCP (misata/mcp), CLI (misata/cli*.py), bench, int (other misata modules, code only).

Flags: documented-entry-point = README/PYPI/QUICKSTART/AGENTS show it as a Python call; python-api.md = listed in docs/reference/python-api.md; internal-but-used = proposed internal yet reached from docs/examples/CLI/MCP/benchmarks 3+ times.

## Notes

- misata.SchemaValidationError is misata.validation.SchemaValidationError, a different class from misata.exceptions.SchemaValidationError; InfeasibleSchema subclasses the latter, so `except misata.SchemaValidationError` does not catch the infeasibility refusal raised by generate_from_schema(strict=True).
- misata.TextGenerator (misata.generators.base) is not the TextGenerator the engine uses (misata.generators_legacy.TextGenerator).
- generate_diff's docstring calls misata.to_csv, which does not exist; kaggle_integration docstrings call misata.ingest_csv, exported as ingest_csv_vocab.
- register_generator is the same object as generator (an alias in __all__).
- The misata.generators.base classes and misata.constraints classes are imported by nothing in the package except misata/__init__.py: exported API with no engine behind it. docs/constraints.md says 'Constraints run at generation time, not as post-processing' while showing them as standalone df post-processors.
- The CLI imports private helpers from the package root (misata._attach_capsule, misata._collect_batches) and the MCP server imports misata.cli._prune_config_for_skip.
- `misata.__getattr__` falls back to importing any submodule by name (`misata.textkit`, `misata.interpretation`, ...), so every module is reachable as a top-level attribute without being in `__all__`. `_Package.__setattr__` keeps `solve`, `explain` and `fingerprint` bound to the functions when their same-named submodules are imported.
- `tests/test_import_cost.py` pins `__all__` against `dir(misata)` and `_LAZY` against the TYPE_CHECKING block; `tests/test_public_api.py` covers the one-liners. Any tier move must update both.

## 1.0 / stability claims

- `pyproject.toml` classifier: `Development Status :: 5 - Production/Stable` at version 0.9.8.1. STABILITY.md (and its copy docs/stability.md) says semantic versioning and cross-version guarantees apply only from 1.0 and that a MINOR bump may break until then; its own checklist has an open item to re-check this classifier. The two currently contradict each other; `4 - Beta` matches the policy until the cut.
- STABILITY.md checklist ticks 'Three-part versions (0.9.7)', but `__version__`, CITATION.cff and mcpb/manifest.json say 0.9.8.1 (four parts) and the changelog has 0.9.7.1, 0.9.7.2, 0.9.8.1 entries. server.json still says 0.9.8.
- STABILITY.md checklist says '~160 names in `misata.__all__`'; there are 192.
- STABILITY.md: `generate(strict=...)` flips from False to True at 1.0 (open checklist item). `generate_from_schema(strict=True)` is already the default, so the two core generators disagree until then.
- README badges: PyPI version, Python versions, CI tests, license, Colab, Smithery. None claims stability or 1.0; no 'production-ready' wording found in README, PYPI.md or docs.

Not exported, but documented or needed by a core call:

- `misata.feasibility.InfeasibleSchema`: raised by generate_from_schema(strict=True); python-api.md and the CLI exit-3 contract name it; belongs in misata.errors
- `misata.exceptions.MisataInterpretationError / MisataInterpretationWarning`: raised/emitted by misata.generate(strict=...); STABILITY.md leaves their 1.0 status open
- `misata.interpretation.SentenceResult / Interpretation`: return type of the core misata.generate()
- `misata.yaml_schema.load_schema_file`: python-api.md documents it as the loader for every schema file form the CLI accepts; the natural core 'load a spec' call
- `misata.publish.PublishRefused`: raised by prepare_hub_release; python-api.md names it
- `misata.generate_diff`: public function defined in misata/__init__.py, missing from __all__; zero uses outside its own docstring

## Table

| name | kind | module | top-level uses | via module | tier | reason | flags |
|---|---|---|---|---|---|---|---|
| `generate` | function | `misata` | README:1 PYPI:1 QS:2 AGENTS:1 docs:211 docs/superpowers:24 ex:2 tests:67 MCP:1 bench:2 int:3 | int:1 | **core** | Sentence to tables; the headline entry point in every README/AGENTS/QUICKSTART example; MCP calls misata.generate. | documented-entry-point(README,PYPI,QS,AGENTS), python-api.md, used-by-MCP |
| `generate_from_schema` | function | `misata` | README:2 PYPI:2 QS:3 AGENTS:3 docs:72 docs/superpowers:20 ex:15 ex.md:1 tests:608 MCP:1 bench:12 int:8 | tests:1 | **core** | Dict/YAML/SchemaConfig to tables; the most used name everywhere (608 test uses); MCP calls it. | documented-entry-point(README,PYPI,QS,AGENTS), python-api.md, used-by-MCP |
| `generate_stream` | function | `misata` | README:1 PYPI:1 AGENTS:1 docs:12 docs/superpowers:3 tests:13 | - | **core** | Bounded-memory generation; README and AGENTS recommend it for larger-than-memory data. | documented-entry-point(README,PYPI,AGENTS), python-api.md |
| `parse` | function | `misata` | QS:3 docs:36 docs/superpowers:3 ex:4 tests:35 MCP:1 bench:1 int:4 | - | **core** | Sentence to SchemaConfig without generating; QUICKSTART's two-step path and called as misata.parse by the MCP server. | documented-entry-point(QS), python-api.md, used-by-MCP |
| `Attestation` | class | `misata.attestation` | - | int:2 | **core** | Return type of attest(). | core-return-type |
| `AttestationError` | exception | `misata.attestation` | docs/superpowers:2 | tests:2 MCP:2 CLI:3 int:2 | **core** | Raised by attest(); CLI and MCP catch it. misata.errors. | used-by-MCP, used-by-CLI, errors-namespace |
| `attest` | function | `misata.attestation` | AGENTS:1 docs:9 docs/superpowers:4 tests:5 | ex:2 tests:21 MCP:1 CLI:2 int:2 | **core** | Certificate of the written files; AGENTS' required check; CLI --attest and MCP attest_dataset. | documented-entry-point(AGENTS), python-api.md, used-by-MCP, used-by-CLI |
| `CoherenceReport` | class | `misata.coherence` | docs:1 | - | **core** | Return type of coherence_audit. | python-api.md, core-return-type |
| `coherence_audit` | function | `misata.coherence` | docs:3 docs/superpowers:1 ex:6 tests:1 MCP:2 | tests:16 CLI:1 int:1 | **core** | Reader-visible contradictions audit; MCP audit_dataset calls misata.coherence_audit; CLI audit. | python-api.md, used-by-MCP, used-by-CLI |
| `from_dict_schema` | function | `misata.compat` | docs:21 docs/superpowers:20 ex:15 tests:386 MCP:4 int:1 | tests:1 int:6 | **core** | Dict to SchemaConfig; MCP calls misata.from_dict_schema 4x; 386 test uses; needed to pass a dict spec to seed_database/attest. | python-api.md, used-by-MCP |
| `SeedReport` | class | `misata.db` | docs:2 | - | **core** | Return type of seed_database. | python-api.md, core-return-type |
| `seed_database` | function | `misata.db` | README:1 PYPI:1 QS:1 AGENTS:1 docs:24 | tests:3 MCP:1 CLI:2 int:1 | **core** | Seed a live DB in one transaction; README/QUICKSTART/AGENTS entry point; CLI seed and MCP seed_database. | documented-entry-point(README,PYPI,QS,AGENTS), python-api.md, used-by-MCP, used-by-CLI |
| `from_ddl` | function | `misata.ddl` | README:1 PYPI:1 AGENTS:1 docs:12 ex.md:1 tests:4 bench:2 | tests:1 int:1 | **core** | SQL DDL to SchemaConfig; README/AGENTS first-row entry point. | documented-entry-point(README,PYPI,AGENTS), python-api.md |
| `ConformanceWarning` | warning | `misata.exceptions` | docs:14 docs/superpowers:6 tests:4 | tests:9 int:21 | **core** | Documented warnings.simplefilter target; 14 docs mentions. misata.errors. | python-api.md, errors-namespace |
| `MisataError` | exception | `misata.exceptions` | docs/superpowers:3 tests:2 | tests:1 CLI:1 int:5 | **core** | Root of the exception hierarchy; CLI catches it. Move to misata.errors and keep a top-level alias. | used-by-CLI, errors-namespace |
| `MisataWarning` | warning | `misata.exceptions` | docs:4 docs/superpowers:5 tests:1 | tests:2 | **core** | Root warning category; python-api.md documents filtering on it. misata.errors. | python-api.md, errors-namespace |
| `Explanation` | class | `misata.explain` | - | - | **core** | Return type of explain(); to_dict() is the CLI/MCP payload. | core-return-type |
| `explain` | function | `misata.explain` | AGENTS:1 docs:3 docs/superpowers:1 tests:10 | tests:2 MCP:1 CLI:1 | **core** | Plan and conflicts without generating; AGENTS 'plan before you generate'; CLI explain and MCP explain_schema. | documented-entry-point(AGENTS), python-api.md, used-by-MCP, used-by-CLI |
| `fingerprint` | function | `misata.fingerprint` | AGENTS:2 docs:6 docs/superpowers:10 ex.md:1 tests:66 bench:1 | - | **core** | Canonical per-table hash for committed fixtures; AGENTS recommends it; 66 test uses. | documented-entry-point(AGENTS), python-api.md |
| `schema_from_db` | function | `misata.introspect` | AGENTS:1 docs:5 | tests:5 MCP:1 CLI:4 | **core** | Introspect a live DB; AGENTS entry point; CLI schema/seed and MCP seed_database. | documented-entry-point(AGENTS), python-api.md, used-by-MCP, used-by-CLI |
| `GenContext` | class | `misata.plugins` | docs:1 | int:1 | **core** | The argument a @generator function receives; part of the decorator contract. | core-return-type |
| `generator` | function | `misata.plugins` | docs:2 | - | **core** | The @misata.generator decorator for custom column generators; the CLI --plugin flag documents it. |  |
| `CheckReport` | class | `misata.rules.check` | docs/superpowers:4 | tests:1 | **core** | Return type of check(). | core-return-type |
| `check` | function | `misata.rules.check` | AGENTS:1 docs:3 docs/superpowers:10 tests:2 | tests:3 MCP:1 CLI:1 | **core** | Domain-rule check over any data folder; AGENTS lists it; CLI check and MCP check_rules. | documented-entry-point(AGENTS), used-by-MCP, used-by-CLI |
| `SchemaConfig` | class | `misata.schema` | docs:28 docs/superpowers:17 ex:7 tests:19 CLI:1 int:1 | tests:65 CLI:2 bench:7 int:46 | **core** | The type every loader returns and every generator, seeder and attester takes. | python-api.md, used-by-CLI |
| `RealismReport` | class | `misata.tells` | docs:1 | - | **core** | Return type of a core function (score, passed, summary, to_dict). | python-api.md, core-return-type |
| `realism_report` | function | `misata.tells` | AGENTS:2 docs:9 tests:5 MCP:1 | CLI:1 bench:1 | **core** | AGENTS' 'check the result' step; MCP check_realism and CLI realism use it. | documented-entry-point(AGENTS), python-api.md, used-by-MCP, used-by-CLI |
| `SchemaValidationError` | exception | `misata.validation` | tests:3 MCP:1 | tests:3 CLI:1 | **core** | Raised by validate_schema/generation; MCP catches misata.SchemaValidationError. BUG: misata.SchemaValidationError (misata.validation) is a different class from misata.exceptions.SchemaValidationError, so it does not catch InfeasibleSchema. | used-by-MCP, used-by-CLI, errors-namespace |
| `load_yaml_schema` | function | `misata.yaml_schema` | docs:4 docs/superpowers:1 tests:18 MCP:1 | tests:18 CLI:1 | **core** | Load a misata.yaml spec; MCP calls misata.load_yaml_schema. Consider promoting yaml_schema.load_schema_file (any schema file form) as the core loader. | python-api.md, used-by-MCP, used-by-CLI |
| `enrich_text` | function | `misata` | docs:6 tests:1 | - | **experimental** | Text enrichment on arbitrary data; two docs pages. |  |
| `generate_more` | function | `misata` | docs:3 | - | **experimental** | Heuristic append that offsets only a column literally named 'id'; one docs page; overlaps the unexported generate_diff. Candidate for deprecation. |  |
| `preview` | function | `misata` | docs:19 ex:1 int:1 | - | **experimental** | DetectionReport for UI confirmation; overlaps generate(...).report and explain(); 19 doc mentions but no CLI/MCP use. | python-api.md |
| `CoherenceFinding` | class | `misata.coherence` | docs/superpowers:1 | - | **experimental** | Element of CoherenceReport.findings; reachable through the report. |  |
| `story_audit` | function | `misata.coherence` | docs:3 tests:21 | CLI:1 int:1 | **experimental** | Invariant grade behind generate_from_schema(verify=True); overlaps coherence_audit and attest. | used-by-CLI |
| `IntegrityReport` | class | `misata.compat` | - | - | **experimental** | Return type of verify_integrity. |  |
| `verify_integrity` | function | `misata.compat` | tests:1 | tests:1 MCP:1 | **experimental** | FK integrity check, used by MCP via misata.compat; overlaps attest(). | used-by-MCP |
| `conformance_preview` | function | `misata.conformance` | docs:5 tests:2 | ex:1 int:4 | **experimental** | Pre-generation curve plan; superseded by explain(). Deprecation candidate. |  |
| `seed_database_sqlalchemy` | function | `misata.db` | - | - | **experimental** | SQLAlchemy-engine variant; zero uses. |  |
| `seed_from_sqlalchemy_models` | function | `misata.db` | docs:3 | - | **experimental** | Models-to-DB in one call; three docs mentions. |  |
| `from_django` | function | `misata.django_import` | README:1 PYPI:1 AGENTS:1 docs:5 | - | **experimental** | Documented entry point (README/AGENTS) but an optional framework integration; could be core if Django support is a 1.0 promise. | documented-entry-point(README,PYPI,AGENTS), python-api.md |
| `DocumentTemplate` | class | `misata.documents` | - | tests:3 | **experimental** | Per-row document rendering; keep under misata.documents. |  |
| `generate_documents` | function | `misata.documents` | docs:2 tests:1 | tests:1 | **experimental** | Per-row document rendering; two docs mentions. |  |
| `list_document_templates` | function | `misata.documents` | docs:1 | tests:1 | **experimental** | Companion to generate_documents. |  |
| `build_evalpack` | function | `misata.evalpack` | docs:2 | ex:1 tests:8 CLI:1 | **experimental** | Evalpack builder; python-api.md documents it as misata.evalpack.build_evalpack, not top-level. | python-api.md, used-by-CLI |
| `decode_json_columns` | function | `misata.export` | docs:1 | int:1 | **experimental** | Read-side helper for JSON columns. |  |
| `to_arrow` | function | `misata.export` | docs:1 | tests:1 | **experimental** | Documented export helper. | python-api.md |
| `to_duckdb` | function | `misata.export` | docs:3 | - | **experimental** | Documented export helper. | python-api.md |
| `to_jsonl` | function | `misata.export` | docs:4 | - | **experimental** | Documented export helper. | python-api.md |
| `to_parquet` | function | `misata.export` | docs:5 tests:3 | - | **experimental** | Documented export helper (python-api.md, export.md); propose a misata.export namespace. | python-api.md |
| `to_polars` | function | `misata.export` | docs:3 | - | **experimental** | Documented export helper. | python-api.md |
| `to_seed_sql` | function | `misata.export` | docs:1 | tests:1 CLI:2 | **experimental** | Documented export helper; CLI seed path. | python-api.md, used-by-CLI |
| `to_sql` | function | `misata.export` | docs:1 | - | **experimental** | Documented export helper. | python-api.md |
| `FidelityReport` | class | `misata.fidelity` | docs:1 | - | **experimental** | Return type of fidelity_report. | python-api.md |
| `PrivacyReport` | class | `misata.fidelity` | - | - | **experimental** | Return type of privacy_report; zero external use. |  |
| `fidelity_report` | function | `misata.fidelity` | docs:3 tests:10 | - | **experimental** | Needs real data; useful but scoring may change; keep under misata.fidelity. | python-api.md |
| `privacy_report` | function | `misata.fidelity` | tests:3 | - | **experimental** | Privacy metrics are a claim the project tells agents not to make; keep namespaced, not top-level. |  |
| `schema_from_sqlalchemy` | function | `misata.introspect` | - | tests:1 CLI:2 int:1 | **experimental** | SQLAlchemy metadata to SchemaConfig; CLI --sqlalchemy uses it via misata.introspect. | used-by-CLI |
| `LLMSchemaGenerator` | class | `misata.llm_parser` | QS:2 docs:6 | ex:1 tests:17 CLI:4 int:1 | **experimental** | Shown in QUICKSTART and the package docstring; optional deps and provider churn make it unsuitable for a 1.x promise. | documented-entry-point(QS), used-by-CLI |
| `OutcomeCurveBuilder` | class | `misata.outcome_builder` | docs:6 tests:5 | - | **experimental** | Fluent builder documented in the outcome-curves guide. |  |
| `RateCurveBuilder` | class | `misata.outcome_builder` | tests:1 | - | **experimental** | Fluent builder; one test use. |  |
| `apply_preset` | function | `misata.presets` | docs:3 | int:1 | **experimental** | Presets are reachable through generate_from_schema(preset=...) and --preset; the function itself is secondary. | python-api.md |
| `process_audit` | function | `misata.process` | docs:1 | int:1 | **experimental** | Process-mining niche; one docs mention. |  |
| `simulate_process` | function | `misata.process` | - | - | **experimental** | Process-mining niche; no doc/test/CLI use through the top level. |  |
| `to_xes` | function | `misata.process` | docs:1 | - | **experimental** | Process-mining export; one docs mention. |  |
| `mimic` | function | `misata.profiler` | README:2 PYPI:2 AGENTS:2 docs:13 tests:16 bench:1 | CLI:1 | **experimental** | Documented entry point in README and AGENTS, but fitted to real rows and explicitly not private; promote to core only if its signature and caveats are frozen. | documented-entry-point(README,PYPI,AGENTS), python-api.md, used-by-CLI |
| `HubRelease` | class | `misata.publish` | docs:1 | - | **experimental** | Publish API; outward-facing. | python-api.md |
| `prepare_hub_release` | function | `misata.publish` | docs:3 | tests:2 CLI:1 | **experimental** | Publish API; documented in python-api.md. | python-api.md, used-by-CLI |
| `publish_to_hub` | function | `misata.publish` | docs:2 | tests:1 CLI:1 | **experimental** | Publish API; documented in python-api.md. | python-api.md, used-by-CLI |
| `Column` | class | `misata.schema` | docs:6 tests:8 | tests:66 bench:7 int:29 | **experimental** | Spec model; heavily used via misata.schema (66 test files) but freezing the pydantic constructor is a bigger promise than freezing the YAML spec. |  |
| `Constraint` | class | `misata.schema` | docs/superpowers:1 | tests:11 bench:4 int:12 | **experimental** | Spec model (declared constraints). |  |
| `GroupShares` | class | `misata.schema` | - | tests:5 bench:2 int:2 | **experimental** | Spec model for a documented declaration. |  |
| `OutcomeCurve` | class | `misata.schema` | docs:3 tests:1 | tests:23 bench:2 int:10 | **experimental** | Spec model for outcome curves; used directly in docs and tests. |  |
| `Process` | class | `misata.schema` | - | int:2 | **experimental** | Pydantic model for process declarations; the YAML key is the contract, not the class. |  |
| `RateCurve` | class | `misata.schema` | docs:2 docs/superpowers:5 tests:3 | tests:3 int:8 | **experimental** | Spec model for rate curves. |  |
| `Relationship` | class | `misata.schema` | docs:3 | tests:34 bench:7 int:20 | **experimental** | Spec model; used directly in docs and 34 test files. |  |
| `Table` | class | `misata.schema` | docs:6 tests:4 | tests:60 bench:7 int:18 | **experimental** | Spec model; used directly in docs and 60 test files. |  |
| `WaterfallIdentity` | class | `misata.schema` | - | tests:4 int:3 | **experimental** | Spec model for a documented declaration. |  |
| `DbtDuckDBRunner` | class | `misata.solve` | docs:1 | tests:3 | **experimental** | solve() runner. | python-api.md |
| `PythonRunner` | class | `misata.solve` | docs:1 tests:1 | - | **experimental** | solve() runner. | python-api.md |
| `SQLRunner` | class | `misata.solve` | docs:1 | tests:1 MCP:1 | **experimental** | solve() runner; MCP uses it via misata.solve. | python-api.md, used-by-MCP |
| `SolveResult` | class | `misata.solve` | docs:2 | - | **experimental** | Return type of solve(). | python-api.md |
| `Target` | class | `misata.solve` | docs:2 tests:1 | tests:1 | **experimental** | solve() input. | python-api.md |
| `solve` | function | `misata.solve` | AGENTS:1 docs:3 tests:1 | tests:1 MCP:1 | **experimental** | Documented in AGENTS and python-api.md, MCP solve_outcome uses it; a newer, larger API (runners, targets) still settling. | documented-entry-point(AGENTS), python-api.md, used-by-MCP |
| `spark` | module | `misata.spark` | docs:2 ex:3 ex.md:3 tests:1 | tests:2 | **experimental** | Optional Spark/Delta integration module; keep as the misata.spark submodule, no need to list it in __all__. |  |
| `DetectionReport` | class | `misata.story_parser` | docs:2 tests:2 | - | **experimental** | Return type of preview(). | python-api.md |
| `generate_timeseries` | function | `misata.timeseries` | docs:4 tests:1 | - | **experimental** | Standalone single-series generator; docs/timeseries.md only. |  |
| `CsvValidationReport` | class | `misata.validation` | docs:1 | - | **experimental** | Return type of validate_csv. | python-api.md |
| `validate_csv` | function | `misata.validation` | docs:5 | CLI:1 | **experimental** | Documented in python-api.md and docs/validate.md; CLI validate wraps it. | python-api.md, used-by-CLI |
| `validate_schema` | function | `misata.validation` | docs:3 tests:2 MCP:1 | tests:4 CLI:1 int:1 | **experimental** | MCP validate_yaml calls misata.validate_schema; explain() is the documented planning entry point. | used-by-MCP, used-by-CLI |
| `ValidationReport` | class | `misata.validator` | docs:1 | - | **experimental** | Return type of validate_domain. |  |
| `validate_domain` | function | `misata.validator` | README:1 PYPI:1 docs:5 MCP:2 | - | **experimental** | MCP validate_domain tool calls misata.validate_domain; README/PYPI backtick it only as the MCP tool name. Name hides misata.validator.validate. | used-by-MCP |
| `json_schema` | function | `misata.yaml_schema` | docs/superpowers:1 tests:15 MCP:1 | - | **experimental** | JSON Schema of misata.yaml for editors; MCP calls misata.json_schema. | used-by-MCP |
| `save_yaml_schema` | function | `misata.yaml_schema` | docs:3 docs/superpowers:1 tests:7 | tests:8 CLI:3 | **experimental** | Round-trip writer; documented in python-api.md; CLI uses via misata.yaml_schema. | python-api.md, used-by-CLI |
| `AssetStore` | class | `misata.assets` | - | tests:1 int:3 | **internal** | Vocabulary asset storage; engine internals. |  |
| `KaggleAssetIngestor` | class | `misata.assets` | - | tests:1 int:1 | **internal** | Kaggle ingestion internals. |  |
| `KaggleDatasetDescriptor` | class | `misata.assets` | - | tests:1 int:1 | **internal** | Kaggle ingestion internals. |  |
| `LicensePolicy` | class | `misata.assets` | - | tests:1 int:1 | **internal** | Kaggle ingestion internals. |  |
| `install_capsule` | function | `misata.capsule_registry` | - | tests:1 CLI:1 | **internal** | Behind `misata capsule install`. | used-by-CLI |
| `load_registry_capsule` | function | `misata.capsule_registry` | - | tests:2 int:1 | **internal** | Capsule registry internals. |  |
| `registry_names` | function | `misata.capsule_registry` | - | CLI:1 | **internal** | Behind `misata capsule registry`. | used-by-CLI |
| `ConformancePreview` | class | `misata.conformance` | docs:1 | - | **internal** | Return type of conformance_preview. |  |
| `CurvePreview` | class | `misata.conformance` | docs:2 | - | **internal** | Nested type of ConformancePreview. |  |
| `PeriodPreview` | class | `misata.conformance` | docs:1 | - | **internal** | Nested type of ConformancePreview. |  |
| `BaseConstraint` | class | `misata.constraints` | - | - | **internal** | Standalone DataFrame post-processor hierarchy; the engine never imports misata.constraints. |  |
| `ColumnRangeConstraint` | class | `misata.constraints` | docs:1 | tests:6 | **internal** | Standalone post-processor; docs import it from misata.constraints. |  |
| `ConstraintEngine` | class | `misata.constraints` | docs:1 | tests:2 | **internal** | Standalone post-processor runner; two tests. |  |
| `InequalityConstraint` | class | `misata.constraints` | docs:1 | tests:6 | **internal** | Standalone post-processor; docs import it from misata.constraints. |  |
| `NotNullConstraint` | class | `misata.constraints` | docs:1 | - | **internal** | Standalone post-processor; docs import it from misata.constraints. |  |
| `RangeConstraint` | class | `misata.constraints` | - | - | **internal** | Standalone post-processor; zero uses. |  |
| `RatioConstraint` | class | `misata.constraints` | docs:1 | - | **internal** | Standalone post-processor; docs import it from misata.constraints. |  |
| `SumConstraint` | class | `misata.constraints` | docs:1 | - | **internal** | Standalone post-processor; docs/constraints.md imports it from misata.constraints. |  |
| `UniqueConstraint` | class | `misata.constraints` | docs:2 | - | **internal** | Standalone post-processor; docs import it from misata.constraints. |  |
| `GenerationContext` | class | `misata.context` | - | - | **internal** | Engine state; zero external uses. |  |
| `ColumnOverride` | class | `misata.customization` | - | - | **internal** | Zero uses anywhere. |  |
| `Customizer` | class | `misata.customization` | - | - | **internal** | Zero uses anywhere. |  |
| `load_tables_from_db` | function | `misata.db` | docs:1 | CLI:4 | **internal** | CLI helper (validate-data, quality). | used-by-CLI, internal-but-used |
| `AssetProvenance` | class | `misata.domain_capsule` | - | tests:1 int:5 | **internal** | Capsule internals. |  |
| `DomainCapsule` | class | `misata.domain_capsule` | - | tests:2 CLI:1 int:6 | **internal** | Capsule internals; CLI imports from misata.domain_capsule. | used-by-CLI |
| `VocabularyAsset` | class | `misata.domain_capsule` | - | tests:1 int:4 | **internal** | Capsule internals. |  |
| `FactEngine` | class | `misata.engines.fact_engine` | - | tests:2 int:15 | **internal** | Engine component. |  |
| `EvalPackResult` | class | `misata.evalpack` | docs:1 | - | **internal** | Return type; lives in misata.evalpack. | python-api.md |
| `EvalQuestion` | class | `misata.evalpack` | - | ex:1 | **internal** | Evalpack data class; lives in misata.evalpack. |  |
| `ColumnGenerationError` | exception | `misata.exceptions` | - | int:1 | **internal** | Specific error; belongs in misata.errors, not the top level. | errors-namespace |
| `ConfigurationError` | exception | `misata.exceptions` | docs:1 | tests:1 int:1 | **internal** | Specific error; belongs in misata.errors. | errors-namespace |
| `ExportError` | exception | `misata.exceptions` | - | int:1 | **internal** | Specific error; belongs in misata.errors. | errors-namespace |
| `LLMError` | exception | `misata.exceptions` | - | - | **internal** | LLM-only error; belongs in misata.errors. | errors-namespace |
| `BaseGenerator` | class | `misata.generators.base` | - | int:1 | **internal** | Legacy generator hierarchy not used by DataSimulator. |  |
| `BooleanGenerator` | class | `misata.generators.base` | - | int:1 | **internal** | Legacy generator hierarchy not used by DataSimulator. |  |
| `CONDITIONAL_LOOKUPS` | constant | `misata.generators.base` | - | - | **internal** | Zero uses anywhere. |  |
| `CategoricalGenerator` | class | `misata.generators.base` | - | int:1 | **internal** | Legacy generator hierarchy not used by DataSimulator. |  |
| `ConditionalCategoricalGenerator` | class | `misata.generators.base` | - | - | **internal** | Zero uses anywhere. |  |
| `DateGenerator` | class | `misata.generators.base` | - | int:1 | **internal** | Legacy generator hierarchy not used by DataSimulator. |  |
| `FloatGenerator` | class | `misata.generators.base` | - | tests:2 int:1 | **internal** | Legacy generator hierarchy not used by DataSimulator. |  |
| `ForeignKeyGenerator` | class | `misata.generators.base` | - | int:1 | **internal** | Legacy generator hierarchy not used by DataSimulator. |  |
| `GeneratorFactory` | class | `misata.generators.base` | - | tests:1 int:1 | **internal** | Legacy generator hierarchy not used by DataSimulator. |  |
| `IntegerGenerator` | class | `misata.generators.base` | - | int:1 | **internal** | Legacy generator hierarchy not used by DataSimulator. |  |
| `TextGenerator` | class | `misata.generators.base` | - | tests:5 int:1 | **internal** | misata.generators.base class; the engine actually uses a different TextGenerator from misata.generators_legacy. |  |
| `create_conditional_generator` | function | `misata.generators.base` | - | - | **internal** | Zero uses anywhere. |  |
| `EnrichmentResult` | class | `misata.kaggle_integration` | - | - | **internal** | Kaggle integration; zero uses. |  |
| `detect_column_assets` | function | `misata.kaggle_integration` | - | - | **internal** | Kaggle integration; zero uses. |  |
| `enrich_from_kaggle` | function | `misata.kaggle_integration` | - | - | **internal** | Network-dependent Kaggle integration; zero uses. |  |
| `ingest_csv_vocab` | function | `misata.kaggle_integration` | - | - | **internal** | Renamed alias of kaggle_integration.ingest_csv; zero uses (its docstring still says misata.ingest_csv). |  |
| `kaggle_find` | function | `misata.kaggle_integration` | - | - | **internal** | Kaggle integration; zero uses. |  |
| `kaggle_status` | function | `misata.kaggle_integration` | - | - | **internal** | Kaggle integration; zero uses. |  |
| `LOCALE_PACKS` | constant | `misata.locales` | - | - | **internal** | Locale data. |  |
| `detect_locale` | function | `misata.locales` | docs:2 | tests:1 | **internal** | Locale detection internals; one docs page. |  |
| `get_locale_pack` | function | `misata.locales` | docs:1 | tests:1 | **internal** | Locale internals; one docs mention. |  |
| `detect_locale_from_story` | function | `misata.locales.detector` | - | tests:1 int:2 | **internal** | Locale detection internals. |  |
| `LocalePack` | class | `misata.locales.packs` | - | tests:1 int:2 | **internal** | Locale data class. |  |
| `LocaleRegistry` | class | `misata.locales.registry` | - | tests:1 int:14 | **internal** | Faker cache internals. |  |
| `NoiseInjector` | class | `misata.noise` | - | int:1 | **internal** | Engine component; noise is declared in the schema. |  |
| `add_noise` | function | `misata.noise` | - | - | **internal** | Zero uses anywhere. |  |
| `register_generator` | function | `misata.plugins` | - | - | **internal** | Same object as generator (alias); keep one name. |  |
| `PRESETS` | constant | `misata.presets` | - | - | **internal** | Preset table constant; internal data. |  |
| `DataProfiler` | class | `misata.profiler` | docs:1 | tests:1 | **internal** | Implementation behind mimic(); one docs mention. |  |
| `DistributionProfile` | class | `misata.profiles` | - | - | **internal** | Zero uses outside misata.profiles. |  |
| `generate_with_profile` | function | `misata.profiles` | - | - | **internal** | Zero uses outside misata.profiles. |  |
| `get_profile` | function | `misata.profiles` | - | - | **internal** | Zero uses outside misata.profiles. |  |
| `list_profiles` | function | `misata.profiles` | - | - | **internal** | Zero uses outside misata.profiles. |  |
| `DataQualityChecker` | class | `misata.quality` | - | CLI:1 | **internal** | Behind `misata quality`; CLI imports from misata.quality. | used-by-CLI |
| `check_quality` | function | `misata.quality` | - | CLI:1 int:1 | **internal** | Behind `misata quality`. | used-by-CLI |
| `RecipeSpec` | class | `misata.recipes` | - | CLI:1 | **internal** | Implementation of `misata recipe`; CLI imports from misata.recipes. | used-by-CLI |
| `RunManifest` | class | `misata.recipes` | - | CLI:1 | **internal** | Implementation of `misata recipe`. | used-by-CLI |
| `load_recipe` | function | `misata.recipes` | - | CLI:1 | **internal** | Implementation of `misata recipe`. | used-by-CLI |
| `DataCard` | class | `misata.reporting` | - | - | **internal** | Report bundle component; zero external uses. |  |
| `FidelityChecker` | class | `misata.reporting` | - | - | **internal** | Used internally by generate_from_schema(min_quality_score=...); zero external uses. |  |
| `GenerationReportBundle` | class | `misata.reporting` | - | - | **internal** | Report bundle component; zero external uses. |  |
| `PrivacyAnalyzer` | class | `misata.reporting` | - | - | **internal** | Heuristic analyser behind the oracle report; zero external uses. |  |
| `analyze_generation` | function | `misata.reporting` | tests:2 | tests:1 | **internal** | Report helper; tests only. |  |
| `build_oracle_report` | function | `misata.reporting` | tests:3 bench:1 | tests:2 CLI:1 | **internal** | Behind `misata generate --oracle`; CLI imports from misata.reporting. | used-by-CLI |
| `NoiseConfig` | class | `misata.schema` | - | tests:2 int:3 | **internal** | Nested spec model; reach it via misata.schema. |  |
| `RealismConfig` | class | `misata.schema` | docs:1 | tests:7 CLI:3 int:4 | **internal** | Nested spec model; CLI imports it from misata.schema. | used-by-CLI, internal-but-used |
| `ScenarioEvent` | class | `misata.schema` | - | tests:2 CLI:1 int:6 | **internal** | Nested spec model; CLI imports it from misata.schema. | used-by-CLI |
| `DataSimulator` | class | `misata.simulator` | docs:2 docs/superpowers:2 CLI:1 int:1 | tests:39 CLI:4 bench:2 int:6 | **internal** | Engine class; generate_from_schema/generate_stream wrap it. The CLI and misata/api.py import it from the top level (repoint to misata.simulator). | used-by-CLI, internal-but-used |
| `GenerationResult` | class | `misata.simulator` | - | - | **internal** | Unused anywhere outside simulator.py. |  |
| `SmartValueGenerator` | class | `misata.smart_values` | - | tests:2 int:2 | **internal** | LLM-backed value pools used inside the engine. |  |
| `StoryParser` | class | `misata.story_parser` | docs:3 docs/superpowers:3 tests:2 | tests:26 MCP:1 CLI:3 int:4 | **internal** | Implementation behind parse/preview/generate; CLI and MCP import it from misata.story_parser. | used-by-MCP, used-by-CLI, internal-but-used |
| `list_templates` | function | `misata.templates.library` | - | int:1 | **internal** | Template library internals; CLI templates-list. |  |
| `load_template` | function | `misata.templates.library` | - | int:1 | **internal** | Template library internals; CLI uses misata.templates. |  |
| `Anomaly` | class | `misata.timeseries` | docs:1 | tests:1 | **internal** | Config type; reach via misata.timeseries. |  |
| `Seasonality` | class | `misata.timeseries` | docs:1 | tests:1 | **internal** | Config type; reach via misata.timeseries. |  |
| `TimeSeriesConfig` | class | `misata.timeseries` | docs:1 | tests:1 | **internal** | Config type for generate_timeseries; reach via misata.timeseries. |  |
| `TimeSeriesGenerator` | class | `misata.timeseries` | - | tests:1 | **internal** | Implementation class; one test. |  |
| `Trend` | class | `misata.timeseries` | docs:1 | tests:1 | **internal** | Config type; reach via misata.timeseries. |  |
| `validate_data` | function | `misata.validation` | - | tests:2 CLI:3 int:1 | **internal** | Quick post-generation check; only the CLI uses it (via misata.validation). | used-by-CLI, internal-but-used |
| `ValidationResult` | class | `misata.vocab_validator` | - | - | **internal** | Vocabulary filtering internals; name collides conceptually with ValidationReport/CsvValidationReport. |  |
| `validate_vocabulary` | function | `misata.vocab_validator` | - | tests:1 int:2 | **internal** | Vocabulary filtering internals. |  |
| `SemanticVocabularyGenerator` | class | `misata.vocabulary` | - | tests:1 int:2 | **internal** | Engine component. |  |
| `WORKFLOW_PRESETS` | constant | `misata.workflows` | - | - | **internal** | Engine data. |  |
| `WorkflowEngine` | class | `misata.workflows` | - | tests:1 int:1 | **internal** | Engine component. |  |
| `JSON_SCHEMA_URL` | constant | `misata.yaml_schema` | - | - | **internal** | Constant; zero uses. |  |
| `MISATA_YAML_TEMPLATE` | constant | `misata.yaml_schema` | tests:1 | tests:1 CLI:1 | **internal** | Scaffold text for `misata init`. | used-by-CLI |

## Purpose (first docstring line)

| name | purpose |
|---|---|
| `parse` | Parse a plain-English story into a SchemaConfig. |
| `preview` | Inspect what Misata would generate from a story — without generating any rows. |
| `generate` | One-liner: story → dict of DataFrames, with a report on the story. |
| `generate_stream` | Yield ``(table_name, batch_df)`` tuples without holding the dataset. |
| `generate_from_schema` | Generate data from an already-built SchemaConfig. |
| `generate_more` | Extend an existing dataset by generating additional rows. |
| `from_ddl` | Parse SQL DDL CREATE TABLE statements into a :class:`SchemaConfig`. |
| `fingerprint` | Per-table and whole-dataset hashes of ``tables``. |
| `mimic` | Generate a synthetic twin of a CSV file or DataFrame. |
| `DataProfiler` | Analyzes a DataFrame and produces a Misata ``SchemaConfig`` that mirrors |
| `fidelity_report` | Score how closely *synthetic* matches *real*. |
| `FidelityReport` | Synthetic-vs-real fidelity, overall and per component. |
| `privacy_report` | Measure how safely the synthetic data hides the real rows. |
| `PrivacyReport` | How safely the synthetic data hides the real rows it learned from. |
| `realism_report` | Scan tables for the statistical tells of generated data. |
| `RealismReport` | Every applicable tell check, with an overall score. |
| `generator` | Register a column generator under ``name``. Usable as a decorator |
| `register_generator` | Register a column generator under ``name``. Usable as a decorator |
| `GenContext` | GenContext(table: 'str', column: 'str', size: 'int', rows: 'pd.DataFrame', rng: 'np.random.Generator', params: 'Dict[str, Any]', tables: 'Dict[str, pd.DataFrame]', _relationships: 'list' = <factory>) |
| `Process` | A process each case moves through, written out as an event log. |
| `simulate_process` | Return ``(events, final_state)`` for every row of ``cases``. |
| `process_audit` | Check an event log against a process declaration, from the rows alone. |
| `to_xes` | Write an event log as IEEE 1849 XES (the format ProM, PM4Py, Disco and |
| `from_django` | A :class:`SchemaConfig` for Django models. |
| `apply_preset` | A copy of ``schema`` with the preset's defaults filled in. |
| `PRESETS` | dict (len 5) |
| `from_dict_schema` | Convert a plain dict schema definition to a Misata ``SchemaConfig``. |
| `verify_integrity` | Verify referential integrity across all FK relationships. |
| `IntegrityReport` | Result of a referential integrity check across FK relationships. |
| `Column` | Defines a single column in a table. |
| `Constraint` | Defines a business rule constraint to enforce during generation. |
| `NoiseConfig` | Configuration for optional realism noise injection. |
| `GroupShares` | Declare exact shares of a measure across the values of a categorical |
| `WaterfallIdentity` | Declare a movements table whose rows reconcile to per-period balances. |
| `OutcomeCurve` | Defines a temporal/seasonal pattern for a numeric column. |
| `RateCurve` | Declares an exact rate target for a boolean or categorical column per period. |
| `RealismConfig` | Configuration for advanced realism features. |
| `Relationship` | Defines a parent-child relationship between tables. |
| `ScenarioEvent` | Defines a time-based or conditional modifier to apply to data. |
| `SchemaConfig` | Complete configuration for synthetic data generation. |
| `Table` | Defines a table to be generated. |
| `DataSimulator` | High-performance synthetic data simulator. |
| `GenerationResult` | Collected generation output with validation and advisory reports. |
| `FactEngine` | Generates fact rows that satisfy exact period-level targets. |
| `OutcomeCurveBuilder` | Fluent builder for :class:`~misata.schema.OutcomeCurve`. |
| `RateCurveBuilder` | Fluent builder for :class:`~misata.schema.RateCurve`. |
| `conformance_preview` | Return a :class:`ConformancePreview` without generating any rows. |
| `build_evalpack` | Generate a database from ``schema`` and emit a verified evalpack. |
| `EvalPackResult` | Outcome of :func:`build_evalpack`. |
| `EvalQuestion` | A single question whose answer derives from the declared spec. |
| `ConformancePreview` | Structured pre-generation planning report. |
| `CurvePreview` | Preview for a single OutcomeCurve. |
| `PeriodPreview` | Planned outcome for a single period bucket. |
| `StoryParser` | Parses natural language stories into SchemaConfig objects. |
| `DetectionReport` | Structured account of what the StoryParser understood from a story. |
| `LLMSchemaGenerator` | Generate realistic schemas from natural language using LLMs. |
| `SchemaValidationError` | Raised when a SchemaConfig fails pre-generation checks. |
| `validate_schema` | Validate a SchemaConfig before generation starts. |
| `validate_data` | Quick validation of generated data. |
| `validate_csv` | Profile a CSV file (or DataFrame) and optionally check it against a schema. |
| `CsvValidationReport` | Per-column profile of a CSV/DataFrame with optional schema conformance check. |
| `generate_timeseries` | Generate a time-series DataFrame. |
| `TimeSeriesConfig` | Full configuration for a time-series generation run. |
| `TimeSeriesGenerator` | Generates a time-series DataFrame from a TimeSeriesConfig. |
| `Trend` | Describes the long-run direction of the series. |
| `Seasonality` | A single periodic seasonal component. |
| `Anomaly` | A single anomalous event injected into the series. |
| `TextGenerator` | Generator for text values using Faker with locale support. |
| `BaseGenerator` | Abstract base class for all data generators. |
| `IntegerGenerator` | Generator for integer values with various distributions. |
| `FloatGenerator` | Generator for floating-point values with various distributions. |
| `BooleanGenerator` | Generator for boolean values. |
| `CategoricalGenerator` | Generator for categorical values with optional weights. |
| `DateGenerator` | Generator for date values. |
| `ForeignKeyGenerator` | Generator for foreign key references. |
| `GeneratorFactory` | Factory for creating generators based on column type. |
| `ConditionalCategoricalGenerator` | Generator for categorical values that depend on another column. |
| `CONDITIONAL_LOOKUPS` | dict (len 4) |
| `create_conditional_generator` | Create a conditional generator from built-in lookup tables. |
| `BaseConstraint` | Abstract base class for all constraints. |
| `SumConstraint` | Ensures sum of a column (optionally grouped) doesn't exceed a value. |
| `RangeConstraint` | Ensures values in a column stay within a range. |
| `UniqueConstraint` | Ensures values in column(s) are unique. |
| `NotNullConstraint` | Ensures a column has no null values. |
| `RatioConstraint` | Ensures ratio between categories matches target distribution. |
| `ConstraintEngine` | Engine for applying multiple constraints to a DataFrame. |
| `GenerationContext` | Manages state across multi-table data generation. |
| `MisataError` | Base exception for all Misata errors. |
| `MisataWarning` | Base category for every warning Misata emits. |
| `ConformanceWarning` | Part of what was declared will not hold exactly as written. |
| `ColumnGenerationError` | Raised when column generation fails. |
| `LLMError` | Base class for LLM-related errors. |
| `ConfigurationError` | Raised when configuration is invalid. |
| `ExportError` | Base class for export-related errors. |
| `SmartValueGenerator` | Generate context-aware realistic values using LLM. |
| `DistributionProfile` | A named distribution configuration for realistic generation. |
| `get_profile` | Get a profile by name. |
| `list_profiles` | List all available profile names. |
| `generate_with_profile` | Generate values using a named profile. |
| `RecipeSpec` | Minimal recipe wrapper around existing generation inputs. |
| `RunManifest` | Machine-readable metadata for a recipe run. |
| `load_recipe` | Load a YAML or JSON recipe file. |
| `PrivacyAnalyzer` | Simple heuristic privacy analyzer. |
| `FidelityChecker` | Schema-based fidelity checking. |
| `DataCard` | Compact machine-readable dataset card. |
| `GenerationReportBundle` | Optional post-generation report bundle. |
| `analyze_generation` | Run advisory reports for generated data. |
| `build_oracle_report` | Build Misata Oracle: a proof-oriented, shareable generation report. |
| `WorkflowEngine` | Applies workflow rules and emits event streams. |
| `WORKFLOW_PRESETS` | dict (len 3) |
| `AssetStore` | Versioned local store for reusable vocabulary assets. |
| `KaggleAssetIngestor` | Convert Kaggle-exported files into local vocabulary assets. |
| `KaggleDatasetDescriptor` | Metadata needed to ingest a Kaggle dataset safely. |
| `LicensePolicy` | Simple allow/block policy for dataset licenses. |
| `AssetProvenance` | Metadata describing where a vocabulary asset came from. |
| `VocabularyAsset` | A named vocabulary with provenance and optional scope. |
| `DomainCapsule` | Resolved domain context used by realism-aware generators. |
| `SemanticVocabularyGenerator` | Compile a domain capsule from schema hints and asset-backed vocabularies. |
| `DocumentTemplate` | Jinja2-backed document template for generating per-row documents. |
| `generate_documents` | Generate one document per row from a Misata table. |
| `list_document_templates` | Return names of all built-in document templates. |
| `load_yaml_schema` | Load a ``misata.yaml`` schema file into a :class:`~misata.schema.SchemaConfig`. |
| `save_yaml_schema` | Serialize a :class:`~misata.schema.SchemaConfig` to a ``misata.yaml`` file. |
| `MISATA_YAML_TEMPLATE` | str (len 4265) |
| `json_schema` | Return the JSON Schema for ``misata.yaml`` as a Python dict. |
| `JSON_SCHEMA_URL` | str (len 85) = 'https://raw.githubusercontent.com/rasinmuhammed/misata/main/schema/misata.sc |
| `InequalityConstraint` | Enforces col_a OP col_b by adjusting col_a on violating rows. |
| `ColumnRangeConstraint` | Enforces low_column <= column <= high_column by clipping. |
| `enrich_from_kaggle` | Download Kaggle vocabulary assets for a domain and persist them locally. |
| `ingest_csv_vocab` | Import a local CSV file into the Misata asset store. |
| `kaggle_find` | Search Kaggle for datasets matching a domain without downloading. |
| `kaggle_status` | Print a summary of locally stored vocabulary assets. |
| `detect_column_assets` | Heuristically map CSV column names to Misata asset names. |
| `EnrichmentResult` | Summary of a ``enrich_from_kaggle()`` run. |
| `NoiseInjector` | Inject realistic noise and imperfections into synthetic data. |
| `add_noise` | Convenience function to add noise to a DataFrame. |
| `Customizer` | Central customization engine for attribute-level control. |
| `ColumnOverride` | Define custom generation logic for a specific column. |
| `enrich_text` | Enrich textual columns or values with realistic domain-authentic text. |
| `DataQualityChecker` | Validate generated synthetic data for realism and correctness. |
| `check_quality` | Convenience function for quick quality checks. |
| `attest` | Check a written dataset against its schema and record the result. |
| `check` | Run bound domain rules over a data folder and report each one. |
| `CheckReport` | The outcome of :func:`check`: one ``RuleOutcome`` per bound rule, in binding order. |
| `explain` | Everything Misata will do with ``schema``, without generating a row. |
| `Explanation` | The plan for one schema. ``to_dict()`` is what the CLI and MCP tool return. |
| `solve` | Move outcome-curve levers until the pipeline's metrics hit their targets. |
| `HubRelease` | Everything one publish uploads, checked and ready to send. |
| `prepare_hub_release` | Verify a dataset directory and assemble what publishing it uploads. |
| `publish_to_hub` | Create the dataset repository if needed and upload the release in one commit. |
| `SolveResult` | The outcome of :func:`solve`. |
| `Target` | A metric the pipeline must produce, and the outcome curve that moves it. |
| `SQLRunner` | DuckDB queries over the generated tables, one per metric. |
| `PythonRunner` | A Python callable as the pipeline: ``fn(tables) -> {metric: values}``. |
| `DbtDuckDBRunner` | A dbt project run on a temporary DuckDB warehouse. |
| `Attestation` | The outcome of :func:`attest`. |
| `AttestationError` | The dataset cannot be attested: missing tables or nothing to check. |
| `coherence_audit` | Audit generated tables for reader-visible contradictions. |
| `story_audit` | Grade a generated multi-table dataset against the full invariant |
| `CoherenceReport` | Advisory coherence report over a generated dataset. |
| `CoherenceFinding` | One coherence defect located at a table (and optionally a column). |
| `validate_vocabulary` | Filter a candidate vocabulary down to values safe to generate from. |
| `ValidationResult` | Accepted values plus the rejects and why, for review/reporting. |
| `install_capsule` | Copy a registry capsule into the user's capsule directory for editing. |
| `load_registry_capsule` | (no docstring) |
| `registry_names` | (no docstring) |
| `load_template` | Load a pre-built schema template. |
| `list_templates` | List all available built-in templates. |
| `to_parquet` | Write each table to a Parquet file. |
| `to_duckdb` | Load tables into a DuckDB database and return the connection. |
| `to_jsonl` | Write each table to a newline-delimited JSON (JSON Lines) file. |
| `to_polars` | Convert generated tables to Polars DataFrames. |
| `to_sql` | Write each table as a .sql file containing CREATE TABLE + INSERT statements. |
| `to_seed_sql` | Export all tables into a single, topologically sorted SQL seed file. |
| `to_arrow` | Write each table as an Apache Arrow IPC file (.arrow). |
| `decode_json_columns` | A copy of ``df`` with JSON text columns parsed into dicts and lists. |
| `validate_domain` | Run domain validation over generated tables. |
| `ValidationReport` | ValidationReport(domain: 'str', findings: 'List[Finding]' = <factory>) |
| `spark` | Apache Spark and Delta Lake integration for Misata. |
| `seed_database` | Seed a database from a SchemaConfig. |
| `seed_database_sqlalchemy` | Seed a database using a SQLAlchemy engine. |
| `seed_from_sqlalchemy_models` | Build a schema from SQLAlchemy models/metadata and seed the database. |
| `SeedReport` | SeedReport(db_url: 'str', dialect: 'str', total_rows: 'int', table_rows: 'Dict[str, int]', created_tables: 'List[str]' = <factory>, truncated_tables: 'List[str]' = <factory>, duration_seconds: 'float' = 0.0) |
| `load_tables_from_db` | Load tables from a database into DataFrames. |
| `schema_from_db` | (no docstring) |
| `schema_from_sqlalchemy` | (no docstring) |
| `detect_locale` | Detect locale from a plain-English story or description. |
| `detect_locale_from_story` | Detect the most likely locale from *story* text. |
| `get_locale_pack` | Return the :class:`LocalePack` for *locale*, falling back to ``en_US``. |
| `LocaleRegistry` | Thread-safe cache of Faker instances keyed by locale code. |
| `LocalePack` | LocalePack(locale_code: str, country_name: str, language: str, faker_locale: str, currency_code: str, currency_symbol: str, decimal_separator: str = '.', thousands_separator: str = ',', salary_min: float = 10000, salary_median: float = 40000, salary_max: float = 200000, salary_lognormal_mean: float = 10.6, salary_lognormal_std: float = 0.5, date_format: str = 'YYYY-MM-DD', phone_prefix: str = '+1', postcode_pattern: str = '\\d{5}', national_id_label: str = 'National ID', national_id_pattern: str = '\\d{9}', age_mean: float = 38.0, age_std: float = 14.0, top_cities: List[str] = <factory>, common_banks: List[str] = <factory>, tax_rate_typical: float = 0.25, company_suffixes: List[str] = <factory>, vat_rate: float = 0.2, timezone: str = 'UTC') |
| `LOCALE_PACKS` | dict (len 20) |
