# Module sizes and split seams (0.9.8.1, origin/main 9bc35f8)

misata/ holds ~103,000 lines of Python. The 20 largest modules:

| # | module | lines |
|---|---|---|
| 1 | `misata/simulator.py` | 8046 |
| 2 | `misata/story_parser.py` | 4386 |
| 3 | `misata/cli.py` | 4212 |
| 4 | `misata/realism.py` | 3903 |
| 5 | `misata/llm_parser.py` | 2795 |
| 6 | `misata/coherence.py` | 2763 |
| 7 | `misata/feasibility.py` | 2606 |
| 8 | `misata/schema.py` | 2552 |
| 9 | `misata/scenarios.py` | 2146 |
| 10 | `misata/attestation.py` | 2092 |
| 11 | `misata/mcp/server.py` | 1979 |
| 12 | `misata/textkit.py` | 1835 |
| 13 | `misata/spark.py` | 1734 |
| 14 | `misata/compat.py` | 1428 |
| 15 | `misata/vocab_seeds.py` | 1421 |
| 16 | `misata/solve.py` | 1289 |
| 17 | `misata/validation.py` | 1267 |
| 18 | `misata/microtext.py` | 1255 |
| 19 | `misata/evalpack.py` | 1223 |
| 20 | `misata/__init__.py` | 1172 |

## misata/simulator.py (8,046 lines)

Shape: ~470 lines of module-level helpers (lines 1-470), three small dataclasses, and one class, `DataSimulator`, of **7,574 lines and 147 methods** (lines 473-8046). The single largest method, `_generate_column_raw`, is **1,276 lines** (2521-3796). Every method group shares the same instance state: `self.config`, `self.rng` and `self.context` are read by 9-10 of the 10 groups below; `__init__` sets 40 attributes (`_pk_store`, `_key_store`, `_coverage_store`, `_unique_*`, `_exact_rate_*`, `_parent_temporal_density`, `fact_engine`, `noise_injector`, `workflow_engine`, ...).

External import surface that a split must keep at `misata.simulator`: `DataSimulator` (55 importers), `GenerationResult`, `round_half_up` (tests + `misata/interpretation.py`), `_parent_match`, `_lognormal_mu_sigma` (tests). No test monkeypatches simulator attributes.

### Responsibility groups (methods of DataSimulator unless noted)

Line spans overlap because methods of a group are scattered through the file; sizes are summed method lengths.

| group | methods | lines | main locations | what it does |
|---|---|---|---|---|
| module helpers | 25 functions + `_Pins`, `_ParentSpans`, `_BufferPlan`, `GenerationResult` | ~470 | 1-470 | money/count name tests, ns time helpers, lognormal params, `round_half_up`, `largest_remainder_split`, rule compilation |
| orchestration | 20 (`__init__`, `topological_sort`, `_dependency_order`, `generate_batches`, `generate_all`, `generate_with_reports`, `_update_context`, `_refresh_context`, `_anchor`, `_run_pass`, `_batch_plan`, `export_to_csv`, `get_summary`, ...) | 762 | 491-677, 877-904, 1053-1151, 1227-1279, 4169-4417, 4592, 5283, 7887-8046 | state, table order, batch loop, context, entry points |
| column generation | 13 (`generate_column`, `_generate_column_raw`, `_generate_nested`, `_call_custom_generator`, `_collect_context_columns`, `_quantize_numeric`, `_enforce_unique_text`, `_generate_column_with_profiles`, ...) | 1,844 | 1005-1051, 2062-2519, **2521-3796**, 6360-6432 | per-type value generation and custom generators |
| foreign keys | 23 (`_get_parent_ids`, `_temporal_eligible_fk`, `_partitioned_fk`, `_fk_popularity_weights`, `_ensure_min_children`, `_place_first_children`, `_generate_self_referential_fk`, `_unique_fk`, coverage helpers, ...) | 872 | 906-934, 1153-1199, 1253-2060, 5857-5873 | parent selection, popularity, partitions, min_children, coverage, self-references |
| curves and rates | 19 (`apply_outcome_curves`, `_generate_fact_table`, `_apply_rate_curves`, `_enforce_rate_curve`, `_rebalance_relative_batch`, `_fit_curve_within_bounds`, `_apply_time_density_curve`, `_apply_exact_incidence`, `_apply_time_series_columns`, quotas, ...) | 1,147 | 3898-4001, 4438-5388, 6639-6787 | exact outcome/rate curves, fact tables, density maps |
| constraints and rules | 15 (`apply_constraints`, `_apply_single_constraint`, `_apply_when_then`, `_apply_balanced_ledger`, inequality/range repair, `_apply_formula_columns`, `_apply_state_machine`, null_if, protected columns) | 614 | 4003-4055, 4419-4436, 5390-5821, 6516-6549, 7169-7333 | declared constraints, row rules, formulas, ledgers, state machines |
| noise, nulls, correlation | 10 (`_resolve_noise_config`, `_apply_configured_noise`, `_apply_anomalies`, `_apply_cluster_effects`, `_apply_correlations`, `_apply_null_rates`, `_apply_informative_missingness`, `_fix_correlated_columns`, ...) | 523 | 4057-4167, 6133-6354, 6438-6633, 7335-7377 | declared dirt, correlation, missingness |
| temporal coherence | 16 (`_lifecycle_timestamps`, `_derived_time_columns`, `_parent_relative_times`, `_after_column_times`, `_shape_activity_times`, `_fix_cross_table_temporal`, `_fix_self_referential_temporal`, `_fix_denormalized_parent_columns`, hour/weekend weights, ...) | 670 | 1201-1225, 5823-6131, 6793-7167 | time ordering across columns and tables, activity rhythms |
| whole-table passes | 16 (`_plan_buffers`, `_buffer_table`, `_rollup_specs`, `_apply_rollups_and_clamps`, `_apply_table_identities`, `_apply_stock_flows`, `_apply_structure_passes`, `_apply_window_labels`, `_renumber_whole_table`, ...) | 560 | 5456-5523, 7379-7885 | buffering decisions for streaming, roll-ups, identities, stock flows |
| text and capsules | 6 (`_capsule_*_for_column`, `_prose_last`, `_parent_text_context`, `_generate_template_text`) | 254 | 679-1003 | capsule vocabularies, template text |
| events | 2 (`apply_event`, `propagate_event_cascade`) | 98 | 3798-3896 | scenario events |

### Cross-group calls (call sites of `self.<method>` from one group into another)

```
whole_table_passes -> orchestration        19   (13 of them are self._anchor, 4 self._refresh_context)
column_generation  -> foreign_keys         15   (_ensure_min_children 4, _first_child_unplaced 3, _place_first_children 2, ...)
orchestration      -> curves_and_rates     10
orchestration      -> whole_table_passes   10   (_normalise_float_zeros 3, ...)
orchestration      -> noise_nulls_corr      8
column_generation  -> temporal_coherence    7   (_after_column_times, _parent_relative_times, _shape_activity_times)
curves_and_rates   -> orchestration         7   (_get_column_params 3, _planned_row_count 2)
column_generation  -> text_and_capsules     5
orchestration      -> constraints_rules     5
foreign_keys       -> orchestration         4   (_planned_row_count, _declared_columns)
orchestration      -> foreign_keys          4   (_record_coverage 3)
orchestration      -> column_generation     4
noise_nulls_corr   -> constraints_rules     4
every other pair                         <= 3
```

Read: the graph is a star around orchestration plus one strong edge column_generation -> foreign_keys. No two leaf groups call each other heavily, so each leaf can move out without dragging another. `curves_and_rates` re-runs a mini pipeline (it calls into noise, temporal, constraints and column generation once each) when it regenerates a fact table; that is the only leaf with fan-out to four groups.

### Recommended split

`misata/simulator/` package, `__init__.py` re-exporting `DataSimulator`, `GenerationResult`, `round_half_up`, `largest_remainder_split`, `_parent_match`, `_lognormal_mu_sigma` so every existing import keeps working.

1. `simulator/_helpers.py` (~470): the module-level functions and small dataclasses. Zero coupling to the class; mechanical move. Do first.
2. `simulator/columns/` (~1,850): turn `_generate_column_raw` into a dispatch table of per-type functions. Natural sub-seams inside it: custom-generator hook 2540-2553, domain/locale priors 2554-2567, `depends_on` conditional 2568-2735 (168), stratified `profiles` 2736-2752, templates 2755-2766, categorical 2767-2846 (80), int 2847-3029 (183), float 3030-3263 (234, incl. `@parent` mean/std resolution 3045-3175), date 3264-3309, foreign_key 3310-3441 (132, delegates to the FK group), uuid/json/array 3442-3457, text 3458-3758 (301), boolean/time/datetime 3759-3794. This is the highest-value cut: it removes the 1,276-line method and makes each type testable alone.
3. `simulator/foreign_keys.py` (~870): parent selection, partitions, coverage, min_children, self-references. Its inbound edges are few and named (`_get_parent_ids`, `_ensure_min_children`, `_first_child_unplaced`, `_place_first_children`, `_record_coverage`); it reads `_pk_store`, `_key_store`, `_coverage_store`, `_first_child_parents`, `_unique_fk_used`, `_span_cache`.
4. `simulator/curves.py` (~1,150): outcome/rate curves and fact tables; owns `_exact_rate_state`, `_exact_rate_totals`, `_relative_curve_totals`, `fact_engine`, `_parent_temporal_density`.
5. `simulator/temporal.py` (~670), `simulator/constraints.py` (~610), `simulator/noise.py` (~520), `simulator/passes.py` (whole-table, ~560), `simulator/text.py` (~250 + events ~100 can join orchestration).
6. What stays in `simulator/core.py`: `DataSimulator.__init__`, ordering, the batch loop, context, `_anchor`/`_run_pass`, and the public `generate_*` methods (~760).

Mechanism: mixin classes (`class DataSimulator(ColumnsMixin, ForeignKeysMixin, CurvesMixin, ...)`) are the zero-behaviour-change first step, since every method keeps `self` and its call sites; the 40 shared attributes stay on one instance. The cleaner end state is to give each group an explicit state object (e.g. `KeyStore` for `_pk_store`/`_key_store`/`_coverage_store`/`_unique_fk_used`, `RateState` for the `_exact_rate_*` maps) so the dependency is visible in signatures rather than via `self`. Determinism risk: RNG draw order must not change, so keep call order identical and gate with `misata.fingerprint` golden tests on the conformance suites before and after each move.

## misata/cli.py (4,212 lines)

Shape: one click group `main` (cls `MisataGroup` from `misata/cli_output.py`, which owns the JSON envelope and exit codes) and 49 commands/groups, each a decorated function. Option decorators are large: `generate` spans 323-748 (426 lines, 165 of them decorators). Cross-command coupling is low: commands call shared helpers, rarely each other.

| group | functions | lines (incl. decorators) | locations | notes |
|---|---|---|---|---|
| shared helpers + root group | `_apply_scenario_file`, `_load_yaml_or_json`, `_load_schema`, `_write_json`, `_serialize_quality_report`, `_serialize_validation_report`, `_open_sink`, `_generate_tables`, `_resolve_recipe_schema`, `print_banner`, `main` | ~194 (+ imports 1-52) | 1-266 | everything below depends on these |
| generate family | `init`, `generate`, `_seed_generated`, `_require_sentence_for_strict`, `_show_interpretation`, `_attestation_data`, `_studio_hint`, `parse`, `graph`, `mimic`, `examples`, `template`, `templates_list` | ~967 | 269-848, 1106-1254, 1285-1518, 1699-1719 | `generate` alone 426 |
| recipe | `recipe`, `recipe_init`, `recipe_run` | ~249 | 851-1103 | uses `_resolve_recipe_schema` (move it here) |
| verification | `validate_cmd`, `validate_data_cmd`, `quality_cmd`, `audit_cmd`, `attest_cmd`, `_run_check`, `check_cmd`, `realism_cmd`, `lint_cmd`, `explain_cmd`, `provenance_cmd` | ~699 | 1521-1599, 1633-1695, 1753-1813, 3146-3555, 3684-3781 | uses `_attestation_data` from generate family |
| database + importers | `seed_cmd`, `_prune_config_for_skip`, `schema_cmd`, `sandbox_cmd`, `prisma_seed_cmd`, `synth_import_cmd` | ~566 | 1602-1630, 2051-2494, 3931-4029 | `_prune_config_for_skip` is imported by `misata/mcp/server.py`: move it to a non-CLI module (e.g. `misata.db` or `misata.schema_ops`) |
| dbt | `dbt_seed_cmd`, `dbt_unit_test_cmd`, `dbt_fixture_cmd`, `dbt_mutate_cmd` | ~693 | 1816-2048, 2497-2817, 3784-3924 | self-contained |
| rules | `rules_group`, `rules_list`, `rules_validate`, `rules_suggest`, `_role_text`, `_rule_pack_source`, `SUGGESTION_HEADER` | ~134 | 2941-3088 | self-contained |
| capsule | `capsule_group` + `create`, `show`, `registry`, `install` | ~111 | 2820-2938 | self-contained |
| evalpack / solve / publish | `evalpack_cmd`, `solve_cmd`, `publish_cmd` | ~175 | 3091-3143, 3558-3681 | `solve_cmd` uses `_attestation_data` |
| servers | `serve`, `studio`, `mcp_group`, `mcp_run`, `mcp_status`, `mcp_install` | ~226 | 1257-1282, 1722-1750, 4032-4208 | `mcp_install` alone 143 |

Cross-group edges (module-level call sites): recipe -> shared 13, generate -> shared 12, verify -> shared 11, database -> shared 5, servers -> shared 4, dbt -> shared 4, verify -> generate 3 (`_attestation_data`, `_show_interpretation`), evalpack/solve/publish -> shared 2, -> generate 1 (`_attestation_data`). (A reported shared -> recipe edge is a local variable named `recipe` in `_resolve_recipe_schema`, not a call.)

### Recommended split

`misata/cli/` package: `__init__.py` defines `main` and imports each command module so registration happens on import; it re-exports `main` and the names tests import (`generate`, `template`, `templates_list`, `examples`, `schema_cmd`, `_prune_config_for_skip` until MCP stops importing it). Console script `misata = misata.cli:main` stays valid.

- `cli/_common.py`: the shared helpers, plus `_attestation_data` and `_show_interpretation` (used by three groups). Also stop importing `misata._attach_capsule` / `misata._collect_batches` from the package root: move them to a module (`misata.generation` or `misata.simulator`) both `__init__` and the CLI import.
- `cli/generate.py`, `cli/recipe.py`, `cli/verify.py`, `cli/database.py`, `cli/dbt.py`, `cli/rules.py`, `cli/capsule.py`, `cli/publish.py` (evalpack/solve/publish), `cli/servers.py`. Fold `cli_output.py` and `cli_interpretation.py` into the package as `cli/_output.py` and `cli/_interpretation.py` (keep shims at the old paths: `misata.cli_output` is imported by tests).
- Largest resulting file is generate (~970) then verify (~700) and dbt (~690); everything else under 600.
- Risk is low: click registration order defines `--help` listing order only (alphabetical by default in click.Group), and no test monkeypatches `misata.cli` module attributes except `cli.Path` in tests/test_cli.py:404, which needs `Path` reachable as `misata.cli.Path` or the test updated.

## Other large modules worth noting

- `story_parser.py` (4,386) and `llm_parser.py` (2,795): sentence parsing; not part of this audit's split request, but story_parser is the second largest file.
- `realism.py` (3,903), `coherence.py` (2,763), `feasibility.py` (2,606), `schema.py` (2,552) are each single-responsibility but large; `schema.py` holds the whole spec model, which is the real 1.0 contract.
