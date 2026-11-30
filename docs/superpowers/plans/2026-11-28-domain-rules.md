# Domain Rules Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Named, versioned domain rules that Misata's generators satisfy by construction (or refuse), that the certificate lists by name and `verify.py` re-runs, and that `misata check` runs over any folder of CSV or Parquet.

**Architecture:** Rules are YAML data in `misata/rules/packs/*.yaml`, each with roles, parameters, SQL that counts violations, `enforce` entries and fixtures. A `RuleBinding` maps roles to tables and columns; rendering substitutes quoted identifiers and quoted literals only. A bound rule becomes a `domain_rule` invariant plus an `exercised` companion in a new optional `rules` section of the v1 predicate, and compiles to existing declarations (plus four new engine capabilities) before generation. Templates and examples bind the packs their tables satisfy.

**Tech Stack:** Python 3.10+, pydantic v2, pandas, numpy, DuckDB, PyYAML, click, FastMCP, pytest, jsonschema (tests only).

**Spec:** `docs/superpowers/specs/2026-11-28-domain-rules-design.md` (binding, including Builder's calls 1–8).

## Global Constraints

- One branch and one PR: `claude/ws2-domain-rules` (this worktree, `/home/user/misata-ws2`). Never push to main, never merge, never publish (no `misata publish` without `--dry-run`, no PyPI, no Hub upload).
- Commit messages short and simple, imperative, no Co-authored-by trailers.
- Comments and docstrings say what the code does and why, in production language; never bugs, tasks, audits, workstreams or history.
- Production grade: no placeholders, no TODOs, no stubbed branches.
- STABILITY.md: no public name removed or renamed; a schema valid today stays valid; `rules` and `window_labels` are new optional top-level keys; every new field defaults to today's behaviour.
- Determinism: the same seed gives the same `misata.fingerprint(tables)["__all__"]`, with rules bound, across `batch_size` values and between `generate_from_schema` and `generate_stream`.
- The repository never calls the hosted Studio service.
- Quality ratchets: `python tools/quality.py --check` passes after every task; no function above cyclomatic complexity 15; `hand_quoted_sql_identifiers` stays 0 (every identifier through `misata.sqlutil.quote_ident`, every value through `quote_literal`); `third_party_packages_on_import` does not rise (`misata.rules` is imported lazily, never from `misata/__init__.py` at import time).
- Tests are staged with `git add -f tests/<file>` (tests/* is gitignored but tracked); never stage `__pycache__`.
- Every change to generated rows is listed under **Output changes** in `CHANGELOG.md`, measured with `python tools/output_diff.py --base origin/main`.
- Certificate format stays `https://misata.studio/attestation/certificate/v1`, additively: `domain_rule` is a new invariant kind, `rules` and `requireExercised` are new optional predicate keys, `gt` a new comparator used only inside `rules`. A certificate with no bound rule is byte-for-byte shaped as today. A frozen v1 reader verifies a certificate carrying rules (test in Task 4).
- Rule ids are `<pack>.<name>`, never reused; `version` is bumped when semantics change; certificate ids are `rule.<rule_id>@<version>[<table>]`.
- `misata/_schemas/*.json` and `schema/*.json` stay identical copies (existing test enforces it for `misata.schema.json`; Task 1 adds the same for `rule-pack.schema.json`).

## Controller amendments (binding over the task text)

1. **Overdraft fees follow the running balance.** A fee posts only when an
   eligible debit takes the account's running balance below zero (or the
   account's overdraft floor), in time order per account; it is never drawn
   as a share of eligible debits. Task 15's posted stock flow computes the
   running balance per account in time order and emits the fee rows from
   that pass, deterministically for a seed and independent of batch size
   (state carried across batches the way exact-rate quotas are). Task 17
   adds `banking.overdraft_fee_only_when_overdrawn` (the balance before the
   fee, after the triggering debit, is below the floor for every overdraft
   fee row), with positive and negative fixtures. Task 19 and Task 20 build
   fees this way and bind the new rule. The "fees drawn on eligible debits"
   wording in Tasks 15, 19 and 20 and in LIMITATIONS is superseded.
2. Executors stage tests with `git add -f tests/<file>` and never stage
   `__pycache__`.

## Review Focus

- **Identifiers and values that try to escape SQL** (a table named `x"; DROP TABLE y; --`, a column with `}` or a quote, a string param `O'Brien`, a window `"1 day; DROP"`): rendered as quoted identifiers or literals, or refused with `RuleError` before any SQL runs. Test `test_hostile_identifiers_render_quoted` and `test_window_param_rejects_text` in Task 2.
- **Vacuous passes**: a rule bound to a table with zero rows, to a column the data lacks, or whose `applies_when` selects nothing is `not_exercised`, never `passed`; it is left out of `invariants` and the verdict, and `--require-exercised` turns it into FAILED. Tests `test_zero_row_table_is_not_exercised` (Task 5) and `test_missing_column_is_not_exercised_with_reason` (Task 9).
- **Rule versions drifting from fixtures and bindings**: a binding pinned to `version: 1` against a pack at `version: 2` is refused by name; every negative fixture's violation count is pinned per `id@version` in the test file, so editing a rule without its fixture (or the reverse) fails. Tests `test_binding_version_mismatch_is_refused` (Task 6) and `test_negative_counts_are_pinned` (Task 3).
- **Joins that cannot be resolved**: a join role with no `keys`, between two tables with no relationship or with two relationships, is refused with both table names, never guessed. Test `test_ambiguous_join_is_refused` in Task 7.
- **Determinism of derived tables across batches**: fees, end-of-day balances and window labels give the same fingerprint with `batch_size=997` and `batch_size=10_000`, and in `generate_stream`. Tests `test_sourced_ledger_is_batch_size_invariant` (Task 15) and `test_fintech_template_is_batch_size_invariant` (Task 19).

---

## File Structure

| File | Responsibility |
|---|---|
| `misata/rules/__init__.py` (new) | Public names of the rules package: `Rule`, `RulePack`, `RuleError`, `load_pack`, `builtin_packs`, `get_rule` |
| `misata/rules/model.py` (new) | pydantic models: `RoleSpec`, `ParamSpec`, `EnforceEntry`, `RuleFixture`, `Rule`, `RulePack`; `RuleError` |
| `misata/rules/loader.py` (new) | Read packs from YAML; shipped-pack registry; lookup by id and version |
| `misata/rules/render.py` (new) | Placeholder grammar; render a rule under a binding to SQL with quoted identifiers and literals |
| `misata/rules/evaluate.py` (new) | Run rendered rules in DuckDB; `RuleOutcome`; fixtures; pack validation |
| `misata/rules/binding.py` (new) | Bindings a schema carries: declared, template, implied; joins completed from relationships |
| `misata/rules/enforce.py` (new) | Compile `enforce` entries into declarations; refusals |
| `misata/rules/check.py` (new) | `misata.check()` over a data folder; `CheckReport` |
| `misata/rules/suggest.py` (new) | Advisory bindings from column names and types |
| `misata/rules/packs/{physical,accounting,banking,event_labels,healthcare,insurance}.yaml` (new) | Shipped rule packs with fixtures |
| `misata/_schemas/rule-pack.schema.json`, `schema/rule-pack.schema.json` (new) | JSON Schema for rule packs |
| `misata/schema.py` | `RuleBinding`, `JoinBinding`, `SchemaConfig.rules`; `SensorResponse.floor/ceiling`; `WindowLabel`, `WindowEvent`, `SchemaConfig.window_labels`; `Relationship.min_children_when`; `StockFlowSource`, `StockFlowEntity` and new `StockFlowIdentity` fields |
| `misata/compat.py`, `misata/yaml_schema.py` | Parse and dump `rules`, `window_labels`, new fields |
| `misata/_schemas/misata.schema.json`, `schema/misata.schema.json` | Publish the new keys and fields |
| `misata/registry.py`, `misata/feasibility.py`, `misata/coherence.py` | Declarations `rules`, `window_labels`; refusals; audits |
| `misata/attestation.py` | Rule invariants, `rules` predicate section, `require_exercised`, degradation, window-label, conditional-coverage and sourced-ledger invariants; `_certify` shared with `check` |
| `misata/attestation_verify.py` | `gt` comparator; re-run and print the `rules` section |
| `misata/degradation.py` | Floor and ceiling before rounding |
| `misata/windowlabels.py` (new) | Label a table from event times |
| `misata/stockflow.py` | Ledgers derived from source tables, entity opening and balance |
| `misata/simulator.py` | Apply rule enforcement; normalise `-0.0`; window-label and sourced-ledger passes; conditional coverage |
| `misata/explain.py` | List bound rules and what they compiled to |
| `misata/cli.py` | `misata rules validate|suggest`, `misata check`, `attest --require-exercised` |
| `misata/mcp/server.py` | `check_rules` tool; `attest_dataset` carries rules |
| `misata/publish.py` | Dataset card lists rules by title |
| `misata/story_parser.py` | Fintech, healthcare and insurance templates bind their packs |
| `examples/bank_in_a_box.py`, `examples/healthcare_hospital.py`, `examples/predictive_maintenance_full.py`, `examples/accounting_statements.yaml` (new) | Generators for each pack |
| `pyproject.toml` | Ship `rules/packs/*.yaml` |
| `tests/test_rules_model.py`, `tests/test_rules_render.py`, `tests/test_rules_evaluate.py`, `tests/test_rule_packs.py`, `tests/test_rules_attestation.py`, `tests/test_rules_schema.py`, `tests/test_rules_binding.py`, `tests/test_rules_enforce.py`, `tests/test_rules_check.py`, `tests/test_rules_suggest.py`, `tests/test_sensor_bounds.py`, `tests/test_window_labels.py`, `tests/test_conditional_coverage.py`, `tests/test_sourced_stock_flow.py`, `tests/test_domain_generators.py` (new); `tests/rules_support.py` (new, shared helpers); `tests/fixtures/attestation_verify_v1.py` (new, frozen reader) | Tests |
| `docs/guides/domain-rules.md`, `docs/rules/*.md` (new), `docs/cli.md`, `docs/reference/declarations.md`, `docs/attestation/certificate-v1.md`, `docs/guides/attest.md`, `LIMITATIONS.md`, `docs/limitations.md`, `STABILITY.md`, `docs/stability.md`, `AGENTS.md`, `CHANGELOG.md`, `mkdocs.yml`, `benchmarks/results/summary.json`, `benchmarks/golden_fingerprints.json` | Docs and measurements |

---

## A. Rule model, rendering, validation

### Task 1: Rule model, pack JSON Schema and loader

**Files:**
- Create: `misata/rules/__init__.py`, `misata/rules/model.py`, `misata/rules/loader.py`, `misata/rules/packs/` (directory), `misata/_schemas/rule-pack.schema.json`, `schema/rule-pack.schema.json`
- Modify: `pyproject.toml:198` (package-data adds `"rules/packs/*.yaml"`)
- Test: `tests/test_rules_model.py`, `tests/rules_support.py` (new: `SUPPORT_PACK`, the text of `insurance.paid_le_claimed` and `insurance.filed_within_policy` exactly as Task 16 ships them, with hints; pytest fixture `support_packs(tmp_path, monkeypatch)` that copies the shipped packs plus `SUPPORT_PACK` into `tmp_path`, points `misata.rules.loader.PACKS_DIR` there and clears the `builtin_packs` cache; Tasks 5–10 use it, Task 16 deletes the fixture and its uses)

**Interfaces:**
- Consumes: `misata.exceptions.MisataError`.
- Produces:
  - `class RuleError(MisataError)`.
  - `RoleKind = Literal["table", "column", "join"]`; `ColumnType = Literal["numeric", "integer", "temporal", "string", "boolean", "any"]`; `ParamKind = Literal["string", "string_list", "number", "window"]`; `EnforceKind = Literal["constraint", "relationship", "lifecycle", "stock_flow", "sensor_bound", "window_label"]`.
  - `class RoleSpec(BaseModel)`: `kind: RoleKind`, `table: Optional[str]` (column role: the table role it lives in), `type: ColumnType = "any"`, `from_: Optional[str] = Field(None, alias="from")`, `to: Optional[str]` (join roles: table roles), `hints: List[str] = []` (regexes for `suggest`), `description: Optional[str]`.
  - `class ParamSpec(BaseModel)`: `kind: ParamKind`, `default: Optional[Any] = None`, `description: Optional[str]`.
  - `class EnforceEntry(BaseModel)`: `kind: EnforceKind`, `spec: Dict[str, Any]`; a `model_validator(mode="before")` accepts the YAML single-key form `{constraint: {...}}`.
  - `class RuleFixture(BaseModel)`: `roles: Dict[str, Any]`, `params: Dict[str, Any] = {}`, `tables: Dict[str, List[Dict[str, Any]]]`, `violations: int = Field(ge=0)`.
  - `class Rule(BaseModel)`: `id: str` (pattern `^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$`), `version: int = Field(ge=1)`, `title: str`, `statement: str`, `roles: Dict[str, RoleSpec]`, `subject: Optional[str] = None` (defaults to the first table role), `params: Dict[str, ParamSpec] = {}`, `applies_when: Optional[str] = None`, `violations: str`, `exercised: Optional[str] = None`, `examples: Optional[str] = None`, `enforce: List[EnforceEntry] = []`, `requires_formula: List[str] = []` (column roles whose bound column must carry a `formula`, for derived values no `enforce` kind writes), `citation: Optional[str] = None`, `fixtures: Dict[Literal["positive", "negative"], RuleFixture]`; property `key -> str` returns `f"{id}@{version}"`; property `subject_role -> str`.
  - `class RulePack(BaseModel)`: `pack: str`, `description: str`, `rules: List[Rule]`; validator: every rule id starts with `f"{pack}."`, ids unique; every column role's `table` names a table role; every join's `from`/`to` names table roles; `subject` names a table role; both fixtures present and `fixtures["negative"].violations > 0`.
  - `PACKS_DIR: Path`; `load_pack(path: Union[str, Path]) -> RulePack`; `builtin_packs() -> Dict[str, RulePack]` (cached, sorted by pack name, empty while no pack ships); `get_rule(rule_id: str, version: Optional[int] = None) -> Rule` raising `RuleError` naming the id (unknown) or both versions (mismatch).

- [ ] **Step 1: Write the failing tests**

```python
PACK = """
pack: demo
description: Rules for tests.
rules:
  - id: demo.paid_le_claimed
    version: 1
    title: A claim is never paid above the amount claimed
    statement: For every claim, the amount paid is at most the amount claimed.
    roles:
      claims: {kind: table}
      paid: {kind: column, table: claims, type: numeric}
      claimed: {kind: column, table: claims, type: numeric}
    violations: SELECT COUNT(*) FROM {claims} WHERE {paid} > {claimed}
    enforce:
      - constraint: {type: inequality, table: "{claims}", column_a: "{paid}", operator: "<=", column_b: "{claimed}", action: cap}
    fixtures:
      positive: {roles: {claims: c, paid: p, claimed: q}, tables: {c: [{p: 1, q: 2}]}, violations: 0}
      negative: {roles: {claims: c, paid: p, claimed: q}, tables: {c: [{p: 3, q: 2}, {p: 1, q: 2}]}, violations: 1}
"""

def test_pack_loads_and_keys_rules(tmp_path):
    path = tmp_path / "demo.yaml"; path.write_text(PACK)
    pack = load_pack(path)
    rule = pack.rules[0]
    assert rule.key == "demo.paid_le_claimed@1"
    assert rule.subject_role == "claims"
    assert rule.enforce[0].kind == "constraint"
    assert rule.enforce[0].spec["operator"] == "<="

def test_rule_id_must_carry_its_pack(tmp_path):
    path = tmp_path / "x.yaml"; path.write_text(PACK.replace("pack: demo", "pack: other"))
    with pytest.raises(RuleError, match="demo.paid_le_claimed"):
        load_pack(path)

def test_column_role_must_name_a_table_role(tmp_path):
    path = tmp_path / "x.yaml"; path.write_text(PACK.replace("table: claims, type: numeric}\n      claimed", "table: nope, type: numeric}\n      claimed"))
    with pytest.raises(RuleError, match="nope"):
        load_pack(path)

def test_a_rule_without_a_negative_fixture_is_refused(tmp_path): ...  # drop the negative line; RuleError matching "negative"

def test_unknown_rule_and_version_mismatch_are_named(monkeypatch, tmp_path):
    # point PACKS_DIR at tmp_path holding demo.yaml
    assert get_rule("demo.paid_le_claimed").version == 1
    with pytest.raises(RuleError, match="demo.nope"):
        get_rule("demo.nope")
    with pytest.raises(RuleError, match="version 2.*version 1|version 1.*version 2"):
        get_rule("demo.paid_le_claimed", version=2)

def test_pack_schema_copies_match():
    root = Path(__file__).resolve().parents[1]
    assert (root / "schema" / "rule-pack.schema.json").read_text() == \
        (root / "misata" / "_schemas" / "rule-pack.schema.json").read_text()

def test_demo_pack_validates_against_the_json_schema(tmp_path):
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads((Path(misata.__file__).parent / "_schemas" / "rule-pack.schema.json").read_text())
    jsonschema.Draft202012Validator.check_schema(schema)
    assert list(jsonschema.Draft202012Validator(schema).iter_errors(yaml.safe_load(PACK))) == []
```

- [ ] **Step 2: Run** `python -m pytest tests/test_rules_model.py -q` — Expected: FAIL, `ModuleNotFoundError: misata.rules`.

- [ ] **Step 3: Implement the models and loader in `misata/rules/model.py` and `misata/rules/loader.py`**, re-exported from `misata/rules/__init__.py`. Pydantic `ValidationError` is re-raised as `RuleError` naming the pack file and the failing rule id. The JSON Schema is hand-written (Draft 2020-12, `additionalProperties: false` at pack, rule, role, param and fixture level) and mirrors the model's required fields; `rules.enforce[]` items are objects with exactly one key from `EnforceKind`. Add `"rules/packs/*.yaml"` to `[tool.setuptools.package-data] misata`.

- [ ] **Step 4: Run** `python -m pytest tests/test_rules_model.py -q && python tools/quality.py --check` — Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add misata/rules misata/_schemas/rule-pack.schema.json schema/rule-pack.schema.json pyproject.toml
git add -f tests/test_rules_model.py tests/rules_support.py
git commit -m "Add the rule pack model and loader"
```

### Task 2: Role bindings and SQL rendering

**Files:**
- Modify: `misata/schema.py` (add `JoinBinding`, `RuleBinding` above `SchemaConfig`)
- Create: `misata/rules/render.py`
- Test: `tests/test_rules_render.py`

**Interfaces:**
- Consumes: `Rule`, `RoleSpec`, `ParamSpec`, `RuleError` (Task 1); `misata.sqlutil.quote_ident`, `quote_literal`.
- Produces:
  - `class JoinBinding(BaseModel)`: `keys: List[Tuple[str, str]] = Field(min_length=1)` (pairs of `from` column, `to` column; `keys`, not `on`, which YAML 1.1 reads as `true`).
  - `class RuleBinding(BaseModel)`: `rule: str`, `version: Optional[int] = None`, `roles: Dict[str, Union[str, JoinBinding]] = {}`, `params: Dict[str, Any] = {}`, `source: Literal["declared", "template", "implied"] = "declared"`.
  - `PLACEHOLDER = re.compile(r"\{(\$?[a-z_][a-z0-9_]*)(?:\.([a-z_][a-z0-9_]*))?\}")`.
  - `placeholder_problems(rule: Rule) -> List[str]`: every placeholder in `violations`, `exercised`, `examples`, `applies_when` names a declared role, a `$param`, or `applies_when` (not inside `applies_when` itself); a `{a.b}` form needs `a` a table role and `b` a column role of `a`. `RulePack` validation (Task 1) calls it.
  - `@dataclass(frozen=True) class RenderedRule`: `rule: Rule`, `binding: RuleBinding`, `table: str` (bound subject table), `tables: Tuple[str, ...]` (every bound table), `columns: Tuple[Tuple[str, str], ...]` (every bound (table, column)), `violations_sql: str`, `exercised_sql: str`, `examples_sql: Optional[str]`, `invariant_id: str` (`f"rule.{rule.id}@{rule.version}[{table}]"`).
  - `render(rule: Rule, binding: RuleBinding) -> RenderedRule`.

Rendering, which the tests pin:

| Placeholder | Renders as |
|---|---|
| `{t}` table role | `quote_ident(bound table)`, followed by `AS quote_ident(role)` when the role name differs from the table |
| `{c}` column role | `quote_ident(bound column)` |
| `{t.c}` | `quote_ident(t) + "." + quote_ident(column)`: qualified by the role alias |
| `{j}` join role | `" AND ".join(f"{qi(from_role)}.{qi(a)} = {qi(to_role)}.{qi(b)}")` over `keys` |
| `{$p}` string / string_list | `quote_literal(v)` / comma-joined `quote_literal`s; empty list refused |
| `{$p}` number | an integer (`operator.index`) or a finite real (`float`), not bool, rendered with `repr`; negative values (and `-0.0`) in parentheses |
| `{$p}` window | number → as number; string matching `^(\d+)(m\|h\|d)$` → `INTERVAL <n> MINUTE\|HOUR\|DAY`; anything else refused |
| `{applies_when}` | the rendered `applies_when`, or `TRUE` |

Default `exercised` is `SELECT COUNT(*) FROM {<subject>} WHERE {applies_when}`. A missing role binding, an unknown role in the binding, a `version` that differs from the rule's, or a param that fails its kind raises `RuleError` naming the rule key and the role or param. Param values fall back to `ParamSpec.default`; a param with neither is refused.

- [ ] **Step 1: Write the failing tests**

```python
def test_roles_render_as_quoted_identifiers():
    out = render(RULE, RuleBinding(rule="demo.paid_le_claimed",
                 roles={"claims": "claims", "paid": "amount_paid", "claimed": "amount_claimed"}))
    assert out.violations_sql == 'SELECT COUNT(*) FROM "claims" WHERE "amount_paid" > "amount_claimed"'
    assert out.exercised_sql == 'SELECT COUNT(*) FROM "claims" WHERE TRUE'
    assert out.invariant_id == "rule.demo.paid_le_claimed@1[claims]"

def test_hostile_identifiers_render_quoted():
    out = render(RULE, RuleBinding(rule="demo.paid_le_claimed",
                 roles={"claims": 'x"; DROP TABLE y; --', "paid": "a}b", "claimed": "it's"}))
    assert '"x""; DROP TABLE y; --"' in out.violations_sql
    assert '"a}b"' in out.violations_sql and '"it\'s"' in out.violations_sql
    con = duckdb.connect(); con.execute('CREATE TABLE "x""; DROP TABLE y; --" ("a}b" INT, "it\'s" INT)')
    assert con.execute(out.violations_sql).fetchone()[0] == 0

def test_string_params_are_literals():
    # a rule with {$values} string_list
    assert "IN ('O''Brien', 'x')" in render(LIST_RULE, binding(values=["O'Brien", "x"])).violations_sql

def test_window_param_rejects_text():
    assert "INTERVAL 24 HOUR" in render(WINDOW_RULE, binding(window="24h")).violations_sql
    assert "+ 24" in render(WINDOW_RULE, binding(window=24)).violations_sql
    with pytest.raises(RuleError, match="window"):
        render(WINDOW_RULE, binding(window="1 day; DROP TABLE t"))

def test_join_roles_render_qualified():
    sql = render(JOIN_RULE, RuleBinding(rule="demo.within", roles={
        "claims": "claims", "policies": "policies", "filed": "filed_at", "start": "start_date",
        "policy": {"keys": [["policy_id", "policy_id"]]}})).violations_sql
    assert '"claims"."policy_id" = "policies"."policy_id"' in sql

def test_unbound_role_and_version_mismatch_are_named(): ...  # RuleError matching "claimed" / "version 2"

def test_unknown_placeholder_is_a_pack_error(): ...  # placeholder_problems(rule with {nope}) == ["... {nope} ..."]
```

- [ ] **Step 2: Run** `python -m pytest tests/test_rules_render.py -q` — Expected: FAIL, `ImportError: cannot import name 'render'`.
- [ ] **Step 3: Implement `JoinBinding`, `RuleBinding` in `misata/schema.py` and `render`, `placeholder_problems`, `RenderedRule` in `misata/rules/render.py`.** `PLACEHOLDER.sub` with a resolver function; no other string interpolation of bound names.
- [ ] **Step 4: Run** `python -m pytest tests/test_rules_render.py tests/test_rules_model.py -q && python tools/quality.py --check` — Expected: PASS.
- [ ] **Step 5: Commit** — `git add misata/schema.py misata/rules/render.py misata/rules/model.py && git add -f tests/test_rules_render.py && git commit -m "Render rules with quoted identifiers"`

### Task 3: Evaluation, fixtures, `misata rules validate`, physical and accounting packs

**Files:**
- Create: `misata/rules/evaluate.py`, `misata/rules/packs/physical.yaml`, `misata/rules/packs/accounting.yaml`
- Modify: `misata/cli.py` (new `rules` group after the `capsule` group, ~line 2940)
- Test: `tests/test_rules_evaluate.py`, `tests/test_rule_packs.py`

**Interfaces:**
- Consumes: `render`, `RenderedRule`, `RuleBinding` (Task 2); `builtin_packs`, `load_pack` (Task 1); `misata.cli_output.emit`, `fail`, `EXIT_FAILED`, `EXIT_USAGE`.
- Produces:
  - `RuleStatus = Literal["passed", "failed", "not_exercised"]`.
  - `@dataclass class RuleOutcome`: `rule_id: str`, `version: int`, `title: str`, `statement: str`, `citation: Optional[str]`, `table: str`, `source: str`, `status: RuleStatus`, `violations: Optional[int]`, `exercised: Optional[int]`, `reason: Optional[str]`, `examples: List[Dict[str, Any]]`, `rendered: Optional[RenderedRule]`; property `key`; `to_dict() -> Dict[str, Any]`.
  - `connect_frames(tables: Mapping[str, pd.DataFrame]) -> Any` (in-memory DuckDB with one registered view per table).
  - `missing_bindings(con: Any, rendered: RenderedRule) -> List[str]` (`"table claims"`, `"column claims.amount_paid"` for each bound name the connection lacks, read from `information_schema.columns`).
  - `evaluate_rule(con: Any, rule: Rule, binding: RuleBinding, *, examples: int = 5) -> RuleOutcome`: missing bindings → `not_exercised` with `reason`; else run `exercised_sql`; `0` → `not_exercised` with reason `"applies to no rows"`; else run `violations_sql`; `0` → `passed`, else `failed` with up to `examples` rows from `SELECT * FROM (<examples_sql>) LIMIT n`.
  - `run_fixture(rule: Rule, which: Literal["positive", "negative"]) -> RuleOutcome`.
  - `validate_pack(pack: RulePack) -> List[str]`: per rule, a dry run of every SQL on empty tables typed from role types (`numeric`→DOUBLE, `integer`→BIGINT, `temporal`→TIMESTAMP, `string`→VARCHAR, `boolean`→BOOLEAN, `any`→VARCHAR), the positive fixture yields `violations == 0` and `exercised > 0`, the negative yields exactly its declared count. Returns one line per problem, empty when valid.
  - CLI: `misata rules validate [PACK ...]` (paths or shipped pack names; none means every shipped pack); exit 0 valid, 1 a problem, 2 unreadable; `emit(packs=[{"pack", "rules", "problems"}])`.

Packs shipped here (each rule with `title`, `statement`, roles with `hints`, SQL, `enforce`, positive and negative fixtures):

| Rule id | Roles | Violation | `enforce` | Negative fixture count |
|---|---|---|---|---|
| `physical.non_negative` | `table`, `quantity` (numeric) | `quantity < 0` | `sensor_bound {table, column, floor: 0}` | 2 |
| `physical.kelvin_positive` | `table`, `temperature` (numeric) | `temperature <= 0` | `sensor_bound {floor: 0.001}` | 1 |
| `physical.running_draws_power` | `table`, `state`, `current`, `speed`; param `running_values` (string_list, default `["running"]`) | state in running and (current or speed is NULL or 0); `applies_when` state in running | none | 2 |
| `physical.no_negative_zero` | `table`, `value` (numeric) | `value = 0 AND CAST(value AS VARCHAR) LIKE '-%'` | none (holds by write normalisation, Task 11) | 1 |
| `accounting.journal_balanced` | `lines`, `entry`, `debit`, `credit` | entries whose `ROUND(SUM(debit) - SUM(credit), 2) <> 0` | `constraint balanced_ledger` | 1 |
| `accounting.trial_balance_zero` | `lines`, `entry`, `debit`, `credit` | `CASE WHEN ABS(SUM(debit) - SUM(credit)) > 0.005 THEN 1 ELSE 0 END` | `constraint balanced_ledger` (grouped by `entry`) | 1 |
| `accounting.opening_equals_prior_closing` | `ledger`, `entity`, `period`, `opening`, `closing` | rows whose opening differs from the previous period's closing for the entity (LAG ordered by `CAST(period AS VARCHAR)`), tolerance 0.005 | `stock_flow {table, sku_column, period_column, open_column, close_column}` | 2 |
| `accounting.statement_totals_match` | `statements`, `entity`, `period`, `credits`, `debits`; `postings`, `posting_entity`, `posting_time`, `posting_amount` (signed); param `period_unit` (string, `day`/`month`) | statements whose credits differ from the sum of positive postings, or debits from the absolute sum of negative postings, for the entity in the period (`strftime(posting_time, '%Y-%m')` or `CAST(... AS DATE)`), tolerance 0.005 | `stock_flow` with `sources` (Task 15) | 2 |
| `accounting.first_statement_opening` | `statements`, `entity`, `period`, `opening`; `accounts`, `account_opening`; join `account` | entities whose earliest statement's opening differs from the account's opening balance | `stock_flow` with `entity.opening_column` (Task 15) | 1 |

`physical.running_draws_power` and `physical.no_negative_zero` have an empty `enforce`: binding them explicitly to a generated schema is refused (Task 8); they certify through implied bindings and `misata check`. The pack docs (Task 23) say so.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_rules_evaluate.py
def test_positive_and_negative_fixtures(): 
    rule = RULE  # demo.paid_le_claimed from Task 1
    assert run_fixture(rule, "positive").status == "passed"
    neg = run_fixture(rule, "negative")
    assert (neg.status, neg.violations, neg.exercised) == ("failed", 1, 2)

def test_examples_are_capped(): ...  # 7 violating rows, examples=5 → len(outcome.examples) == 5

def test_empty_applicability_is_not_exercised():
    out = evaluate_rule(connect_frames({"c": pd.DataFrame({"p": [], "q": []})}), RULE, BINDING)
    assert out.status == "not_exercised" and out.reason == "applies to no rows"

def test_validate_pack_reports_a_wrong_fixture_count(tmp_path): ...  # negative violations: 5 → one problem naming demo.paid_le_claimed@1 and "expected 5, observed 1"

def test_cli_validate_exit_codes(tmp_path):
    runner = CliRunner()
    assert runner.invoke(main, ["rules", "validate"]).exit_code == 0
    assert runner.invoke(main, ["rules", "validate", str(bad_pack)]).exit_code == 1
    out = json.loads(runner.invoke(main, ["rules", "validate", str(good_pack), "--json"]).output)
    assert out["ok"] and out["data"]["packs"][0]["problems"] == []

# tests/test_rule_packs.py — grows in Tasks 16 and 17
NEGATIVE_COUNTS = {
    "physical.non_negative@1": 2, "physical.kelvin_positive@1": 1,
    "physical.running_draws_power@1": 2, "physical.no_negative_zero@1": 1,
    "accounting.journal_balanced@1": 1, "accounting.trial_balance_zero@1": 1,
    "accounting.opening_equals_prior_closing@1": 2, "accounting.statement_totals_match@1": 2,
    "accounting.first_statement_opening@1": 1,
}
ALL_RULES = [r for p in builtin_packs().values() for r in p.rules]

@pytest.mark.parametrize("rule", ALL_RULES, ids=lambda r: r.key)
def test_positive_fixture_holds(rule):
    out = run_fixture(rule, "positive")
    assert out.status == "passed" and out.exercised > 0

@pytest.mark.parametrize("rule", ALL_RULES, ids=lambda r: r.key)
def test_negative_fixture_fails_by_its_count(rule):
    assert run_fixture(rule, "negative").violations == rule.fixtures["negative"].violations

def test_negative_counts_are_pinned():
    assert {r.key: r.fixtures["negative"].violations for r in ALL_RULES} == NEGATIVE_COUNTS

def test_every_shipped_pack_validates():
    assert {name: validate_pack(p) for name, p in builtin_packs().items()} == \
        {name: [] for name in builtin_packs()}
```

- [ ] **Step 2: Run** `python -m pytest tests/test_rules_evaluate.py tests/test_rule_packs.py -q` — Expected: FAIL (`evaluate` missing).
- [ ] **Step 3: Implement `misata/rules/evaluate.py`, the two packs and the `rules validate` command.** Fixture tables load through `pd.DataFrame.from_records`; temporal fixture values are ISO strings cast by the role type before registering.
- [ ] **Step 4: Run** `python -m pytest tests/test_rules_evaluate.py tests/test_rule_packs.py tests/test_cli_envelope.py -q && python tools/quality.py --check` — Expected: PASS.
- [ ] **Step 5: Commit** — `git add misata/rules misata/cli.py && git add -f tests/test_rules_evaluate.py tests/test_rule_packs.py && git commit -m "Run rules in DuckDB and ship physical and accounting packs"`

## B. Certificate

### Task 4: Verifier: `gt` comparator and the `rules` section

**Files:**
- Create: `tests/fixtures/__init__.py` (empty), `tests/fixtures/attestation_verify_v1.py` (byte copy of `git show HEAD:misata/attestation_verify.py`, taken before Step 3)
- Modify: `misata/attestation_verify.py:171-233` (`evaluate`, `verify`)
- Test: `tests/test_rules_attestation.py`

**Interfaces:**
- Produces:
  - `greater_than(observed: str, expected: str) -> bool` (exact decimals; non-numeric → False).
  - `evaluate(con, invariant)` honours `comparator == "gt"`.
  - `verify(directory)`: after `invariants`, for each entry of `predicate.get("rules", [])`: status `not_exercised` prints `warn  <id>: not exercised (<reason>)` and fails the run only when `predicate.get("requireExercised")`; otherwise re-runs `entry["exercised"]` and prints `FAIL  <id>: no longer exercised` when it does not hold. Closing line adds `; <n> rule(s), <m> not exercised` when the section exists.

- [ ] **Step 1: Write the failing tests**

```python
def test_gt_comparator():
    con = duckdb.connect()
    assert evaluate(con, {"sql": "SELECT 3", "valueType": "integer", "expected": "0", "comparator": "gt"}) == ("3", True)
    assert evaluate(con, {"sql": "SELECT 0", "valueType": "integer", "expected": "0", "comparator": "gt"}) == ("0", False)

def test_verifier_warns_on_unexercised_rules_and_fails_when_required(tmp_path):
    statement = _statement_with_rules(tmp_path, status="not_exercised")   # hand-built, one csv subject
    ok, lines = verify(tmp_path)
    assert ok and any(l.startswith("warn  rule.demo.paid_le_claimed@1[c]") for l in lines)
    statement["predicate"]["requireExercised"] = True; _write(tmp_path, statement)
    assert verify(tmp_path)[0] is False
```

- [ ] **Step 2: Run** `python -m pytest tests/test_rules_attestation.py -q` — Expected: FAIL (`greater_than` missing).
- [ ] **Step 3: Copy the frozen v1 reader, then implement `greater_than` and the `rules` loop in `misata/attestation_verify.py`.** The module keeps its standard-library-plus-duckdb contract; `verify` stays under complexity 15 by moving the rules loop into `_verify_rules(con, predicate) -> Tuple[int, List[str]]`.
- [ ] **Step 4: Run** `python -m pytest tests/test_rules_attestation.py tests/test_attestation.py -q && python tools/quality.py --check` — Expected: PASS.
- [ ] **Step 5: Commit** — `git add misata/attestation_verify.py && git add -f tests/fixtures/__init__.py tests/fixtures/attestation_verify_v1.py tests/test_rules_attestation.py && git commit -m "Verify rule sections with a gt comparator"`

### Task 5: Rule invariants in the certificate

**Files:**
- Modify: `misata/attestation.py` (`Attestation`, `attest`, new helpers), `misata/publish.py` (`_dataset_body`, ~line 410)
- Test: `tests/test_rules_attestation.py`

**Interfaces:**
- Consumes: `render`, `RenderedRule` (Task 2); `evaluate_rule`, `RuleOutcome`, `missing_bindings` (Task 3); `greater_than` (Task 4).
- Produces:
  - `RULE_KIND = "domain_rule"`; `RULE_EXERCISED_KIND = "domain_rule_exercised"`.
  - `rule_invariant(rendered: RenderedRule) -> Invariant` (`id=rendered.invariant_id`, `kind="domain_rule"`, `sql=violations_sql`, `expected="0"`, `value_type="integer"`, `table=rendered.table`).
  - `exercised_invariant(rendered: RenderedRule) -> Invariant` (`id=f"{invariant_id}.exercised"`, `kind="domain_rule_exercised"`, `comparator="gt"`, `expected="0"`).
  - `_certify(directory: Path, table_names: Sequence[str], invariants: Sequence[Invariant], bindings: Sequence[RuleBinding], *, spec: Dict[str, Any], seed: Optional[int], require_exercised: bool, write: bool, script_name: str) -> Attestation` — the body of today's `attest` after subjects, shared with Task 9.
  - `attest(data_dir, schema, *, spec_path=None, write=True, script_name="verify.py", extra_invariants=(), rules: Sequence[RuleBinding] = (), require_exercised: bool = False) -> Attestation`.
  - Predicate additions, present only when at least one rule is bound: `"rules": [{"id", "rule", "version", "title", "statement", "citation", "source", "table", "status", "reason", "invariant", "exercised": <exercised_invariant predicate with observed and passed>}]`; `"requireExercised": true` only when requested. An exercised rule's violation invariant is appended to `invariants`; a `not_exercised` rule's is not (its `invariant` is `null`). `result` is `PASSED` when every invariant passes and, with `require_exercised`, no rule is `not_exercised`.
  - `Attestation.rules -> List[Dict[str, Any]]`; `Attestation.not_exercised -> List[Dict[str, Any]]`; `summary()` adds `  rules: <passed> passed, <failed> failed, <n> not exercised` and one `  warn <id>: not exercised (<reason>)` line each.
  - `AttestationError` "nothing to attest" is raised only when there are no invariants and no rules.
  - Publish card: a `## Domain rules` section after `## Verified invariants`, one row per rule: title, `rule@version`, table, status.

- [ ] **Step 1: Write the failing tests**

```python
def test_bound_rule_is_certified_by_name(tmp_path):
    result = attest(_claims_dir(tmp_path, paid=[1, 2], claimed=[2, 2]), SCHEMA, rules=[BINDING])
    rule = result.rules[0]
    assert rule["id"] == "rule.insurance.paid_le_claimed@1[claims]" and rule["status"] == "passed"
    assert rule["title"] == "A claim is never paid above the amount claimed"
    assert any(i["id"] == rule["id"] and i["kind"] == "domain_rule" for i in result.invariants)
    assert rule["exercised"]["comparator"] == "gt" and rule["exercised"]["observed"] == "2"

def test_violated_rule_fails_the_certificate(tmp_path):
    result = attest(_claims_dir(tmp_path, paid=[3, 1], claimed=[2, 2]), SCHEMA, rules=[BINDING])
    assert not result.passed and result.rules[0]["status"] == "failed"

def test_zero_row_table_is_not_exercised(tmp_path):
    result = attest(_claims_dir(tmp_path, paid=[], claimed=[]), SCHEMA, rules=[BINDING])
    assert result.passed and result.rules[0]["status"] == "not_exercised"
    assert result.rules[0]["invariant"] is None
    assert not any(i["kind"] == "domain_rule" for i in result.invariants)
    assert not attest(_claims_dir(tmp_path, paid=[], claimed=[]), SCHEMA, rules=[BINDING],
                      require_exercised=True).passed

def test_certificate_without_rules_has_no_rules_key(tmp_path):
    assert "rules" not in attest(_claims_dir(tmp_path, [1], [2]), SCHEMA).statement["predicate"]

def test_v1_reader_verifies_a_certificate_carrying_rules(tmp_path):
    attest(_claims_dir(tmp_path, paid=[1, 2], claimed=[2, 2]), SCHEMA, rules=[BINDING, UNEXERCISED])
    v1 = Path(__file__).parent / "fixtures" / "attestation_verify_v1.py"
    done = subprocess.run([sys.executable, "-I", str(v1), str(tmp_path)], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout
    assert subprocess.run([sys.executable, "-I", str(tmp_path / "verify.py")]).returncode == 0

def test_dataset_card_lists_rules_by_title(tmp_path): ...  # prepare_hub_release(...).card contains "## Domain rules" and the title
```

Tests in this task bind `insurance.paid_le_claimed` through the `support_packs` fixture (Task 1).

- [ ] **Step 2: Run** `python -m pytest tests/test_rules_attestation.py -q` — Expected: FAIL (`attest() got an unexpected keyword argument 'rules'`).
- [ ] **Step 3: Implement in `misata/attestation.py` and `misata/publish.py`.** Rules are evaluated on the same connection as invariants, in binding order; ids collide-proofed with the existing `#<n>` suffix rule.
- [ ] **Step 4: Run** `python -m pytest tests/test_rules_attestation.py tests/test_attestation.py tests/test_publish*.py -q && python tools/quality.py --check` — Expected: PASS.
- [ ] **Step 5: Commit** — `git add misata/attestation.py misata/publish.py && git add -f tests/test_rules_attestation.py && git commit -m "Certify bound rules by name"`

## C. Bindings

### Task 6: The `rules` key in misata.yaml

**Files:**
- Modify: `misata/schema.py` (`SchemaConfig.rules`), `misata/compat.py` (`_ENVELOPE_KEYS`, builders at ~818), `misata/yaml_schema.py` (loader ~540-610, `_DECLARATION_KEYS` ~777), `misata/_schemas/misata.schema.json` and `schema/misata.schema.json` (`properties.rules`, `$defs.rule_binding`), `misata/registry.py`, `misata/feasibility.py` (new check, registered in `_CHECKS`), `misata/coherence.py` (new detector in `coherence_audit`), `tests/test_declaration_contract.py` (`FLOOR = 28`)
- Test: `tests/test_rules_schema.py`

**Interfaces:**
- Consumes: `RuleBinding` (Task 2); `get_rule`, `render` (Tasks 1–2); `evaluate_rule`, `connect_frames` (Task 3).
- Produces:
  - `SchemaConfig.rules: List[RuleBinding] = Field(default_factory=list)`.
  - Dict form `rules` / `__rules__`; YAML `rules:`; dumped by `save_yaml_schema` with `source` omitted when `declared`.
  - JSON Schema `rule_binding`: `{rule: string (pattern as Task 1), version: integer >= 1, roles: {string: string | {keys: [[string, string], ...]}}, params: object, source: enum [declared, template]}`, `required: [rule]`, `additionalProperties: false`.
  - `Declaration("rules", "Named domain rules, held by construction and certified by name.", "_check_rule_bindings", "domain_rule_violation", linear=False)`.
  - `_check_rule_bindings(config: Any) -> List[Conflict]`, kinds: `rule_unknown`, `rule_version_mismatch`, `rule_role_unbound` (a role missing, or bound to a table or column the schema lacks), `rule_param_invalid`; a column named in `requires_formula` without a `formula` is `rule_role_unbound` with a remedy naming the formula. Each `where` is the bound table, each `declarations` names `rules: <rule>@<version>`.
  - `_detect_domain_rule_violation(tables, schema) -> List[CoherenceFinding]` with `kind="domain_rule_violation"`, severity `high`, one finding per failed rule, `rows_affected` = violations.

- [ ] **Step 1: Write the failing tests**

```python
SPEC = {"name": "r", "seed": 3, "tables": {"claims": {"rows": 50, "columns": {
    "claim_id": {"type": "int", "unique": True, "min": 1, "max": 50},
    "amount_claimed": {"type": "float", "min": 100, "max": 900, "decimals": 2},
    "amount_paid": {"type": "float", "min": 0, "max": 90, "decimals": 2}}}},
    "rules": [{"rule": "insurance.paid_le_claimed",
               "roles": {"claims": "claims", "paid": "amount_paid", "claimed": "amount_claimed"}}]}

def test_rules_survive_the_dict_and_yaml_paths(tmp_path):
    config = misata.from_dict_schema(SPEC)
    assert config.rules[0].rule == "insurance.paid_le_claimed"
    path = save_yaml_schema(config, tmp_path / "m.yaml")
    assert load_yaml_schema(path).rules == config.rules

def test_rules_key_lints_clean():
    jsonschema = pytest.importorskip("jsonschema")
    assert list(jsonschema.Draft202012Validator(misata.json_schema()).iter_errors(SPEC)) == []

def test_unknown_rule_is_refused_by_name():
    bad = {**SPEC, "rules": [{"rule": "insurance.nope", "roles": {}}]}
    with pytest.raises(InfeasibleSchema) as e:
        misata.generate_from_schema(misata.from_dict_schema(bad))
    assert e.value.conflicts[0].kind == "rule_unknown" and "insurance.nope" in str(e.value)

def test_binding_version_mismatch_is_refused():
    bad = {**SPEC, "rules": [{**SPEC["rules"][0], "version": 2}]}
    conflicts = find_conflicts(misata.from_dict_schema(bad))
    assert [c.kind for c in conflicts] == ["rule_version_mismatch"]
    assert "version 2" in conflicts[0].arithmetic and "version 1" in conflicts[0].arithmetic

def test_role_bound_to_a_missing_column_is_refused(): ...  # paid -> "amount_payd": kind rule_role_unbound, where "claims"

def test_coherence_audit_reports_a_violated_rule(): ...  # tables with one paid > claimed → finding kind domain_rule_violation, rows_affected 1
```

(`insurance.paid_le_claimed` ships in Task 16; until then these tests use the `support_packs` fixture from Task 1.)

- [ ] **Step 2: Run** `python -m pytest tests/test_rules_schema.py tests/test_declaration_contract.py tests/test_schema_contract.py tests/test_schema_roundtrip_lint.py -q` — Expected: FAIL (`rules` dropped as unknown; floor stale after Step 3).
- [ ] **Step 3: Implement across the listed files.** Raise `FLOOR` to 28 in `tests/test_declaration_contract.py`.
- [ ] **Step 4: Run** the Step 2 command plus `python -m pytest tests/test_json_schema.py tests/test_feasibility*.py tests/test_coherence*.py -q && python tools/quality.py --check` — Expected: PASS.
- [ ] **Step 5: Commit** — `git add misata/schema.py misata/compat.py misata/yaml_schema.py misata/_schemas/misata.schema.json schema/misata.schema.json misata/registry.py misata/feasibility.py misata/coherence.py && git add -f tests/test_rules_schema.py tests/test_declaration_contract.py && git commit -m "Accept rule bindings in misata.yaml"`

### Task 7: Bound rules from a schema: declared, template, implied, joins

**Files:**
- Create: `misata/rules/binding.py`
- Modify: `misata/attestation.py` (`attest` adds `bound_rules(schema)` before `rules`), `misata/feasibility.py` (`_check_rule_bindings` uses `bound_rules` minus implied), `misata/coherence.py` (`_detect_domain_rule_violation` uses `bound_rules`)
- Test: `tests/test_rules_binding.py`

**Interfaces:**
- Consumes: `SchemaConfig`, `RuleBinding`, `JoinBinding` (Tasks 2, 6); `get_rule` (Task 1).
- Produces:
  - `complete_joins(schema: SchemaConfig, rule: Rule, binding: RuleBinding) -> RuleBinding`: for each join role left unbound, find the one relationship between the bound `from` and `to` tables (either direction) and bind `keys=[(child_key, parent_key)]` oriented `from`→`to`; none or more than one → `RuleError` naming both tables and the role.
  - `implied_bindings(schema: SchemaConfig) -> List[RuleBinding]` (`source="implied"`): each `stock_flows` entry → `accounting.opening_equals_prior_closing` with `{ledger: table, entity: sku_column, period: period_column, opening: open_column, closing: close_column}`. Tasks 11 and 13 add the sensor-floor and window-label sources to this function.
  - `bound_rules(schema: SchemaConfig) -> List[RuleBinding]`: `schema.rules` with joins completed, then implied bindings whose `(rule, roles)` no declared or template binding already covers, in that order.
  - `bindings_document(bindings: Sequence[RuleBinding]) -> Dict[str, Any]`: `{"rules": [...]}`, every join explicit, `source` dropped, ready for `misata check --rules`.

- [ ] **Step 1: Write the failing tests**

```python
def test_join_is_completed_from_the_relationship(): 
    config = misata.from_dict_schema(POLICY_CLAIMS_SPEC)   # policies.policy_id -> claims.policy_id, rule insurance.filed_within_policy without "policy"
    (b,) = bound_rules(config)
    assert b.roles["policy"] == JoinBinding(keys=[("policy_id", "policy_id")])

def test_ambiguous_join_is_refused():
    config = misata.from_dict_schema(TWO_RELATIONSHIPS_SPEC)   # claims.policy_id and claims.prior_policy_id
    with pytest.raises(RuleError, match="claims.*policies"):
        bound_rules(config)

def test_stock_flow_implies_opening_equals_prior_closing():
    (b,) = bound_rules(misata.from_dict_schema(STOCK_SPEC))
    assert (b.rule, b.source) == ("accounting.opening_equals_prior_closing", "implied")
    assert b.roles == {"ledger": "inventory", "entity": "sku", "period": "period",
                       "opening": "opening_stock", "closing": "closing_stock"}

def test_declared_binding_suppresses_the_same_implied_one(): ...  # len(bound_rules(...)) == 1, source "declared"

def test_attest_certifies_implied_rules(tmp_path):
    config = misata.from_dict_schema(STOCK_SPEC); tables = misata.generate_from_schema(config)
    result = attest(_write(tables, tmp_path), config)
    assert [r["rule"] for r in result.rules] == ["accounting.opening_equals_prior_closing"]
    assert result.rules[0]["status"] == "passed" and result.rules[0]["source"] == "implied"

def test_bindings_document_round_trips(): ...  # RuleBinding(**d) for d in bindings_document(...)["rules"] equals the completed bindings minus source
```

- [ ] **Step 2: Run** `python -m pytest tests/test_rules_binding.py -q` — Expected: FAIL (module missing).
- [ ] **Step 3: Implement `misata/rules/binding.py` and switch the three callers to `bound_rules`.** `_check_rule_bindings` turns a `RuleError` from `complete_joins` into a `rule_role_unbound` conflict; implied bindings never produce conflicts.
- [ ] **Step 4: Run** `python -m pytest tests/test_rules_binding.py tests/test_rules_schema.py tests/test_rules_attestation.py tests/test_attestation.py -q && python tools/quality.py --check` — Expected: PASS.
- [ ] **Step 5: Commit** — `git add misata/rules/binding.py misata/attestation.py misata/feasibility.py misata/coherence.py && git add -f tests/test_rules_binding.py && git commit -m "Bind rules from declarations and relationships"`

### Task 8: Compile `enforce` into declarations, refuse what cannot hold, explain it

**Files:**
- Create: `misata/rules/enforce.py`
- Modify: `misata/simulator.py` (`DataSimulator.__init__`, ~line 343: `self.config = enforce_rules(config)` before any other use of `config`), `misata/feasibility.py` (`_check_rule_bindings` adds `compile_rules(config).conflicts`), `misata/attestation.py` (`attest` derives invariants from `compile_rules(schema).schema` when it has no conflicts), `misata/explain.py` (`Explanation.rules`, `summary`, `to_dict`, `explain`)
- Test: `tests/test_rules_enforce.py`

**Interfaces:**
- Consumes: `bound_rules` (Task 7), `get_rule` (Task 1), `Conflict`, `InfeasibleSchema` (`misata/feasibility.py`).
- Produces:
  - `@dataclass(frozen=True) class CompiledRule`: `binding: RuleBinding`, `rule: Rule`, `added: Tuple[str, ...]`, `satisfied: Tuple[str, ...]` (one line per declaration, e.g. `"claims: inequality amount_paid <= amount_claimed (cap)"`).
  - `@dataclass(frozen=True) class Compilation`: `schema: SchemaConfig`, `rules: Tuple[CompiledRule, ...]`, `conflicts: Tuple[Conflict, ...]`.
  - `Compiler = Callable[[SchemaConfig, Dict[str, Any]], Tuple[str, str]]` returning `("added" | "satisfied", description)` or raising `EnforcementConflict(kind: str, where: str, arithmetic: str, remedy: str)`.
  - `COMPILERS: Dict[str, Compiler]` with `constraint`, `relationship`, `lifecycle`, `stock_flow` here; Tasks 11 and 13 register `sensor_bound` and `window_label`.
  - `render_enforce_spec(entry: EnforceEntry, rule: Rule, binding: RuleBinding) -> Dict[str, Any]`: `{role}` in a string becomes the bound name (raw, these are declaration fields, not SQL); a whole-string `{$p}` becomes the param value (lists stay lists).
  - `compile_rules(schema: SchemaConfig) -> Compilation`: pure, works on `schema.model_copy(deep=True)`, skips `source="implied"` bindings, processes bindings and entries in order.
  - `enforce_rules(schema: SchemaConfig) -> SchemaConfig`: `compile_rules(schema).schema`, or `InfeasibleSchema(list(conflicts))`.
  - `Explanation.rules: List[Dict[str, Any]]` — `{"rule", "version", "source", "table", "title", "added", "satisfied"}`; `summary()` prints `Rules:` then `  <rule>@<v> [<table>] (<source>): added N, already declared M` and an indented line per declaration.

Compiler semantics: `constraint` appends `Constraint(name=f"rule:{rule_id}", **spec)` to `spec["table"]` unless a constraint equal on every field but `name` exists (then `satisfied`). `relationship` locates the relationship by `parent_table`, `child_table` and, when given, keys; each field in `spec["set"]` at its default is set (`added`), equal is `satisfied`, different raises kind `rule_enforcement_conflict`; no such relationship raises `rule_unenforceable`. `lifecycle` and `stock_flow` add the declaration when none exists on that table (and, for lifecycles, that state column), are `satisfied` when an existing one matches on every field the spec names, and otherwise raise `rule_enforcement_conflict`. A rule with an empty `enforce`, or an entry kind with no compiler, raises `rule_unenforceable` whose `arithmetic` names the rule and the missing capability and whose `remedy` says to check it with `misata check` or declare the property directly.

- [ ] **Step 1: Write the failing tests**

```python
def test_binding_compiles_to_a_constraint_and_holds():
    config = misata.from_dict_schema(SPEC)          # Task 6 SPEC: paid drawn up to 90, claimed from 100: holds already
    comp = compile_rules(config)
    assert comp.rules[0].added == ("claims: inequality amount_paid <= amount_claimed (cap)",)
    tight = misata.from_dict_schema(_with_paid_range(SPEC, 0, 5000))
    tables = misata.generate_from_schema(tight)
    assert (tables["claims"]["amount_paid"] > tables["claims"]["amount_claimed"]).sum() == 0

def test_compile_is_idempotent_and_pure():
    config = misata.from_dict_schema(SPEC)
    once = compile_rules(config).schema
    assert config.tables[0].constraints == []
    assert compile_rules(once).rules[0].satisfied and not compile_rules(once).rules[0].added

def test_unenforceable_rule_is_refused_by_name():
    spec = {**SPEC_WITH_STATE, "rules": [{"rule": "physical.running_draws_power", "roles": {...}}]}
    with pytest.raises(InfeasibleSchema) as e:
        misata.generate_from_schema(misata.from_dict_schema(spec))
    assert e.value.conflicts[0].kind == "rule_unenforceable"
    assert "physical.running_draws_power@1" in e.value.conflicts[0].arithmetic

def test_conflicting_relationship_field_is_refused(): ...  # parent_end already "end_date", rule wants "expires_at" → rule_enforcement_conflict

def test_implied_rules_never_refuse(): ...  # STOCK_SPEC with a conflicting declaration still generates; find_conflicts == []

def test_explain_lists_rules_and_their_declarations():
    plan = misata.explain(misata.from_dict_schema(SPEC))
    assert plan.to_dict()["rules"][0]["rule"] == "insurance.paid_le_claimed"
    assert "Rules:" in plan.summary() and "inequality amount_paid <= amount_claimed" in plan.summary()

def test_same_seed_same_fingerprint_with_rules():
    a = misata.generate_from_schema(misata.from_dict_schema(SPEC))
    b = misata.generate_from_schema(misata.from_dict_schema(SPEC))
    assert misata.fingerprint(a)["__all__"] == misata.fingerprint(b)["__all__"]
```

- [ ] **Step 2: Run** `python -m pytest tests/test_rules_enforce.py -q` — Expected: FAIL (module missing).
- [ ] **Step 3: Implement `misata/rules/enforce.py` and wire the four callers.** `misata explain --json` carries `explanation.rules`; `misata explain` exits 3 when compilation conflicts.
- [ ] **Step 4: Run** `python -m pytest tests/test_rules_enforce.py tests/test_rules_schema.py tests/test_explain*.py tests/test_attestation.py -q && python tools/quality.py --check` — Expected: PASS.
- [ ] **Step 5: Commit** — `git add misata/rules/enforce.py misata/simulator.py misata/feasibility.py misata/attestation.py misata/explain.py && git add -f tests/test_rules_enforce.py && git commit -m "Compile bound rules into declarations"`

## D. Checking any data

### Task 9: `misata check`, `misata.check()`, `attest --require-exercised`

**Files:**
- Create: `misata/rules/check.py`
- Modify: `misata/attestation.py` (`available_tables(directory: Path) -> List[str]`, `_table_sources` reused), `misata/cli.py` (`check` command after `attest`; `attest --require-exercised`), `misata/__init__.py` (`_exports("misata.rules.check", "check", "CheckReport")` and `__all__`)
- Test: `tests/test_rules_check.py`

**Interfaces:**
- Consumes: `_certify` (Task 5), `evaluate_rule`, `RuleOutcome` (Task 3), `bound_rules`, `bindings_document` (Task 7), `load_yaml_schema`.
- Produces:
  - `available_tables(directory: Path) -> List[str]`: stems of `<t>.parquet|.csv|.jsonl`, `<t>/` Parquet folders and tables inside `data.duckdb`, in `directory` and `directory/tables`.
  - `load_bindings(source: Union[str, Path, Sequence[Union[RuleBinding, Mapping[str, Any]]]]) -> List[RuleBinding]`: a bindings file (`{rules: [...]}`), a misata.yaml (its `bound_rules`), or bindings in memory. Join roles must be explicit; a missing `keys` raises `RuleError` naming the role.
  - `@dataclass class CheckReport`: `directory: Path`, `outcomes: List[RuleOutcome]`, `require_exercised: bool`, `attestation: Optional[Attestation] = None`; properties `passed`, `failed`, `not_exercised`; `summary() -> str` (one line per rule: `PASS|FAIL|WARN  <title>  [<rule>@<v> on <table>]  violations <n> of <exercised>`, then example rows indented); `to_dict()`.
  - `check(data_dir: Union[str, Path], rules: Union[str, Path, Sequence[Any]], *, require_exercised: bool = False, attest: bool = False, examples: int = 5) -> CheckReport`. Bound tables absent from the folder give `not_exercised` with reason `table <name> not found`. `attest=True` writes the certificate through `_certify` with `spec` = the bindings file's digest (or the canonical JSON of the bindings) and `seed=None`.
  - CLI `misata check DATA_DIR --rules/-r FILE [--require-exercised] [--attest] [--examples N]`: exit 0 when `passed`, 1 otherwise, 2 for unreadable input; `emit(check=report.to_dict())`. `misata attest ... --require-exercised` passes through.

- [ ] **Step 1: Write the failing tests**

```python
def test_check_runs_rules_over_csv_misata_did_not_make(tmp_path):
    pd.DataFrame({"amount_paid": [10, 300, 5], "amount_claimed": [20, 200, 5]}).to_csv(tmp_path / "claims.csv", index=False)
    report = misata.check(tmp_path, [BINDING_DICT])
    (o,) = report.outcomes
    assert (o.status, o.violations, o.exercised) == ("failed", 1, 3)
    assert o.examples == [{"amount_paid": 300, "amount_claimed": 200}]
    assert not report.passed

def test_missing_column_is_not_exercised_with_reason(tmp_path):
    pd.DataFrame({"amount_claimed": [1]}).to_csv(tmp_path / "claims.csv", index=False)
    (o,) = misata.check(tmp_path, [BINDING_DICT]).outcomes
    assert o.status == "not_exercised" and o.reason == "column claims.amount_paid not found"
    assert misata.check(tmp_path, [BINDING_DICT]).passed
    assert not misata.check(tmp_path, [BINDING_DICT], require_exercised=True).passed

def test_check_attest_writes_a_verifiable_certificate(tmp_path): ...  # report.attestation.passed; python verify.py exits 0

def test_cli_check_envelope_and_exit_codes(tmp_path):
    runner = CliRunner()
    assert runner.invoke(main, ["check", str(good), "-r", str(bindings)]).exit_code == 0
    assert runner.invoke(main, ["check", str(bad), "-r", str(bindings)]).exit_code == 1
    assert runner.invoke(main, ["check", str(good), "-r", str(tmp_path / "missing.yaml")]).exit_code == 2
    env = json.loads(runner.invoke(main, ["check", str(bad), "-r", str(bindings), "--json"]).output)
    assert env["exit_code"] == 1 and env["data"]["check"]["rules"][0]["violations"] == 1

def test_parquet_and_duckdb_layouts_are_found(tmp_path): ...  # same outcome from claims.parquet and data.duckdb
```

- [ ] **Step 2: Run** `python -m pytest tests/test_rules_check.py -q` — Expected: FAIL (`misata.check` missing).
- [ ] **Step 3: Implement `misata/rules/check.py`, `available_tables`, the CLI command and the export.**
- [ ] **Step 4: Run** `python -m pytest tests/test_rules_check.py tests/test_attestation.py tests/test_cli_envelope.py tests/test_import_cost.py -q && python tools/quality.py --check` — Expected: PASS.
- [ ] **Step 5: Commit** — `git add misata/rules/check.py misata/attestation.py misata/cli.py misata/__init__.py && git add -f tests/test_rules_check.py && git commit -m "Check rule packs over any data folder"`

### Task 10: MCP `check_rules`, rules in `attest_dataset`, `misata rules suggest`

**Files:**
- Create: `misata/rules/suggest.py`
- Modify: `misata/mcp/server.py` (new `check_rules` after `attest_dataset`; `attest_dataset` gains `require_exercised` and returns rules), `misata/cli.py` (`rules suggest`)
- Test: `tests/test_rules_suggest.py`, `tests/test_mcp_server.py` (new tests), `tests/test_mcp_annotations.py` (if it enumerates tools)

**Interfaces:**
- Consumes: `check`, `load_bindings` (Task 9), `builtin_packs` (Task 1), `bindings_document` (Task 7), `confine`, `_tool_error` (`misata/mcp/server.py`).
- Produces:
  - MCP `check_rules(dataset_dir: str, rules: List[Dict[str, Any]], require_exercised: bool = False, max_examples: int = 5) -> Dict[str, Any]` returning `{"ok", "passed", "rules": [outcome.to_dict()], "not_exercised": [keys]}`; annotations `readOnlyHint=True, idempotentHint=True, openWorldHint=False`.
  - `attest_dataset(..., require_exercised: bool = False)` response adds `"rules"` and `"rules_not_exercised"`.
  - `suggest_bindings(tables: Mapping[str, Sequence[Tuple[str, str]]], relationships: Sequence[Tuple[str, str, str, str]] = ()) -> List[RuleBinding]` (`tables` maps table → `(column, type)` with types in `ColumnType`; a binding is proposed only when every table and column role matches exactly one candidate by a case-insensitive `re.fullmatch` of its `hints` and a compatible type; joins from `relationships` (parent_table, parent_key, child_table, child_key), else from one shared column name; params left at defaults).
  - `suggest_from_path(path: Union[str, Path]) -> List[RuleBinding]` (a schema file via the loader, or a data folder via DuckDB `DESCRIBE`).
  - CLI `misata rules suggest PATH`: prints YAML beginning `# Suggested from column names and types. A suggestion certifies nothing until it is in misata.yaml or a bindings file.` then `rules:`; exit 0 even when empty; `emit(suggestions=[...])`.

- [ ] **Step 1: Write the failing tests**

```python
def test_suggest_binds_only_unambiguous_roles():
    tables = {"claims": [("claim_id", "integer"), ("amount_paid", "numeric"), ("amount_claimed", "numeric")]}
    (b,) = [s for s in suggest_bindings(tables) if s.rule == "insurance.paid_le_claimed"]
    assert b.roles == {"claims": "claims", "paid": "amount_paid", "claimed": "amount_claimed"}
    two = {"claims": tables["claims"] + [("paid_amount", "numeric")]}
    assert not [s for s in suggest_bindings(two) if s.rule == "insurance.paid_le_claimed"]

def test_suggestions_never_certify(tmp_path): ...  # attest on a schema without `rules:` after `rules suggest` → result.rules == []

def test_cli_suggest_prints_pasteable_yaml(tmp_path):
    out = CliRunner().invoke(main, ["rules", "suggest", str(data_dir)]).output
    assert out.startswith("# Suggested from column names") and yaml.safe_load(out)["rules"]

def test_mcp_check_rules(tmp_path, allow_roots): ...  # check_rules(str(dir), [BINDING_DICT])["rules"][0]["violations"] == 1
def test_mcp_attest_dataset_reports_rules(tmp_path, allow_roots): ...  # "rules" in response, status "passed"
```

- [ ] **Step 2: Run** `python -m pytest tests/test_rules_suggest.py tests/test_mcp_server.py -q -k "rules or suggest"` — Expected: FAIL.
- [ ] **Step 3: Implement.** Pack `hints` are filled in Tasks 3, 16 and 17 for every column role; Task 16 adds the assertion that each shipped column role has at least one hint.
- [ ] **Step 4: Run** `python -m pytest tests/test_rules_suggest.py tests/test_mcp_server.py tests/test_mcp_annotations.py -q && python tools/quality.py --check` — Expected: PASS.
- [ ] **Step 5: Commit** — `git add misata/rules/suggest.py misata/mcp/server.py misata/cli.py && git add -f tests/test_rules_suggest.py tests/test_mcp_server.py tests/test_mcp_annotations.py && git commit -m "Suggest rule bindings and check rules over MCP"`

## E. Engine capabilities

### Task 11: Sensor floor and ceiling; `-0.0` normalised at write

**Files:**
- Modify: `misata/schema.py:884-920` (`SensorResponse.floor`, `ceiling`, validator), `misata/degradation.py:159-171` (`_respond`), `misata/feasibility.py` (`_check_wear_envelope` adds bound checks), `misata/simulator.py` (`generate_all` yield sites ~7081, 7096, 7098 pass through `_normalise_float_zeros`), JSON Schemas (`degradations.items.responses.items.properties.floor|ceiling`), `misata/rules/enforce.py` (`sensor_bound` compiler), `misata/rules/binding.py` (`implied_bindings`), `misata/attestation.py` (`_sensor_bound_invariants`)
- Test: `tests/test_sensor_bounds.py`

**Interfaces:**
- Produces:
  - `SensorResponse.floor: Optional[float] = None`, `SensorResponse.ceiling: Optional[float] = None`; validator: `floor <= ceiling` when both set.
  - `_respond` clips to `[floor, ceiling]` after noise and the monotonic pass and before `np.round`; the rounded array is returned as `rounded + 0.0`.
  - Feasibility conflict `sensor_bound_excludes_baseline` when `baseline` or `at_failure` lies outside `[floor, ceiling]`.
  - `DataSimulator._normalise_float_zeros(df: pd.DataFrame) -> pd.DataFrame` (static): every float column `+ 0.0`; NaN unchanged; non-float columns untouched; applied to every yielded batch.
  - `COMPILERS["sensor_bound"]`: spec `{table, column, floor?, ceiling?}` sets the bound on the degradation response for `(table, column)`; no such response → `rule_unenforceable`; a different existing bound → `rule_enforcement_conflict`.
  - `implied_bindings` adds `physical.non_negative {table, quantity: column}` for each response with `floor is not None and floor >= 0`.
  - `_sensor_bound_invariants(schema) -> List[Invariant]`: kinds `sensor_floor` / `sensor_ceiling`, `id=f"{table}.{column}.sensor_floor"`, SQL counts rows below/above; added to `derive_invariants`.

- [ ] **Step 1: Write the failing tests**

```python
WEAR = Degradation(table="readings", units=40, responses=[
    SensorResponse(column="wear", baseline=0.0, at_failure=1.0, noise=0.2, decimals=3, floor=0.0),
    SensorResponse(column="delta_t", baseline=0.0, at_failure=-2.0, noise=0.5, decimals=0)])

def test_floor_holds_before_rounding():
    df = degradation.generate(WEAR, seed=2020)
    assert (df["wear"] < 0).sum() == 0
    assert (df["delta_t"] < 0).sum() > 0          # an unbounded signed sensor keeps its sign

def test_no_negative_zero_anywhere():
    df = degradation.generate(WEAR, seed=2020)
    for col in ("wear", "delta_t"):
        v = df[col].to_numpy()
        assert not (np.signbit(v) & (v == 0)).any()

def test_negative_zero_is_normalised_on_every_float_column(): ...  # schema with formula producing -0.0 → generate_from_schema output has none

def test_bound_excluding_baseline_is_refused(): ...  # floor=0.5, baseline=0.0 → InfeasibleSchema kind sensor_bound_excludes_baseline

def test_floor_implies_non_negative_and_is_certified(tmp_path):
    config = _schema_with(WEAR); tables = misata.generate_from_schema(config)
    result = attest(_write(tables, tmp_path), config)
    assert [r["rule"] for r in result.rules] == ["physical.non_negative"]
    assert any(i["kind"] == "sensor_floor" for i in result.invariants) and result.passed

def test_sensor_bound_enforce_entry_sets_the_floor(): ...  # explicit physical.non_negative binding on a response without floor → compiled floor 0.0
```

- [ ] **Step 2: Run** `python -m pytest tests/test_sensor_bounds.py -q` — Expected: FAIL (`floor` unknown field).
- [ ] **Step 3: Implement across the listed files.**
- [ ] **Step 4: Run** `python -m pytest tests/test_sensor_bounds.py tests/test_degradation.py tests/test_rules_binding.py tests/test_rules_enforce.py tests/test_schema_roundtrip_lint.py -q && python tools/quality.py --check` — Expected: PASS.
- [ ] **Step 5: Commit** — `git add misata/schema.py misata/degradation.py misata/feasibility.py misata/simulator.py misata/_schemas/misata.schema.json schema/misata.schema.json misata/rules misata/attestation.py && git add -f tests/test_sensor_bounds.py && git commit -m "Bound sensor responses and write zero without a sign"`

### Task 12: Degradation schemas attest

**Files:**
- Modify: `misata/attestation.py` (`_degradation_invariants`, added to `derive_invariants`), `examples/predictive_maintenance_full.py` (`floor=0.0` on wear and `ae_energy_mv2s` responses)
- Test: `tests/test_degradation.py` (new tests)

**Interfaces:**
- Produces `_degradation_invariants(schema: SchemaConfig) -> List[Invariant]`, per degradation:
  - `failure_label` (`id=f"{table}.{failure_column}.failure_label"`): rows where `(failure = 1) <> (cycle = MAX(cycle) OVER (PARTITION BY unit))`; expected 0.
  - `rul_terminal`: rows where `failure = 1 AND rul <> 0`, or `failure = 0 AND rul <= 0`; expected 0.
  - `rul_monotonic`, only when `maintenance_policy is None`: rows where `rul <> LAG(rul) OVER (PARTITION BY unit ORDER BY cycle) - 1`; expected 0.
  - Each mirrors what `degradation.verify()` already asserts; any disagreement between the two is resolved in favour of the generator's documented semantics, and the invariant docstring states them.

- [ ] **Step 1: Write the failing tests**

```python
def test_a_degradation_schema_attests(tmp_path):
    config = _schema_with(WEAR)                      # no other declarations
    result = attest(_write(misata.generate_from_schema(config), tmp_path), config)
    kinds = {i["kind"] for i in result.invariants}
    assert {"failure_label", "rul_terminal", "rul_monotonic", "sensor_floor"} <= kinds and result.passed

def test_maintained_fleet_skips_rul_monotonic(): ...  # maintenance_policy="scheduled" → "rul_monotonic" not in kinds, still PASSED

def test_predictive_maintenance_example_has_no_negative_wear():
    df, _events = _load_example("predictive_maintenance_full").build(units=100, seed=2020)
    assert (df["ae_energy_mv2s"] < 0).sum() == 0
```

- [ ] **Step 2: Run** `python -m pytest tests/test_degradation.py -q -k "attests or monotonic or negative_wear"` — Expected: FAIL (`AttestationError: the schema declares nothing to attest`).
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `python -m pytest tests/test_degradation.py tests/test_attestation.py tests/test_examples_run.py -q -k "degrad or attest or predictive"` — Expected: PASS.
- [ ] **Step 5: Commit** — `git add misata/attestation.py examples/predictive_maintenance_full.py && git add -f tests/test_degradation.py && git commit -m "Attest degradation schemas"`

### Task 13: `window_labels` declaration

**Files:**
- Create: `misata/windowlabels.py`
- Modify: `misata/schema.py` (`WindowEvent`, `WindowLabel`, `SchemaConfig.window_labels`), `misata/compat.py`, `misata/yaml_schema.py`, JSON Schemas, `misata/registry.py`, `misata/feasibility.py`, `misata/coherence.py`, `misata/simulator.py` (Phase 2 pass after `_apply_structure_passes`; `_plan_buffers` buffers label and event tables), `misata/attestation.py`, `misata/rules/enforce.py`, `misata/rules/binding.py`, `examples/predictive_maintenance_full.py` (a `failure_within_24` window label over the degradation), `tests/test_declaration_contract.py` (`FLOOR = 29`)
- Test: `tests/test_window_labels.py`

**Interfaces:**
- Produces:
  - `class WindowEvent(BaseModel)`: `table: str`, `time_column: str`, `entity_key: str`, `where: Optional[Dict[str, Any]] = None` (equality, or membership for a list, like `Relationship.filters`).
  - `class WindowLabel(BaseModel)`: `table: str`, `time_column: str`, `entity_key: str`, `event: WindowEvent`, `window: Union[int, float, str]` (positive number, or `^\d+(m|h|d)$`), `label_column: str`, `description: Optional[str] = None`.
  - `SchemaConfig.window_labels: List[WindowLabel] = []`; dict/YAML key `window_labels`.
  - `window_delta(window: Union[int, float, str]) -> Union[float, pd.Timedelta]`.
  - `apply_window_labels(table: pd.DataFrame, events: pd.DataFrame, spec: WindowLabel) -> pd.DataFrame`: `label_column` is integer 1 exactly when the entity's next qualifying event time `e` satisfies `t <= e <= t + window`, else 0. Vectorised with `pd.merge_asof(direction="forward", by=entity)` on sorted copies; original row order restored.
  - `Declaration("window_labels", "A label set exactly from when an entity's next event falls.", "_check_window_labels", "window_label_mismatch", linear=False)`.
  - `_check_window_labels(config) -> List[Conflict]`: kinds `window_label_unknown_column`, `window_unit_mismatch` (number window on a datetime time column or text window on a numeric one), `window_label_overwrites` (label column also written by another declaration).
  - `_detect_window_label_mismatch(tables, schema)` kind `window_label_mismatch`.
  - `_window_label_invariants(schema) -> List[Invariant]` kind `window_label`, SQL counting rows whose label differs from `CASE WHEN EXISTS (SELECT 1 FROM events e WHERE e.entity = r.entity AND e.time BETWEEN r.time AND r.time + <window> AND <where>) THEN 1 ELSE 0 END`, values through `quote_literal`.
  - `COMPILERS["window_label"]`: adds the `WindowLabel` in spec form, or `satisfied` when an equal one exists.
  - `implied_bindings` adds `event_labels.window_label_agrees` for each window label whose `event.where` has exactly one column.

- [ ] **Step 1: Write the failing tests**

```python
def test_label_is_one_exactly_within_the_closed_window():
    rows = pd.DataFrame({"unit": [1]*6, "cycle": [1, 2, 3, 4, 5, 6]})
    events = pd.DataFrame({"unit": [1], "cycle": [6], "failed": [1]})
    spec = WindowLabel(table="r", time_column="cycle", entity_key="unit", label_column="soon", window=2,
                       event=WindowEvent(table="e", time_column="cycle", entity_key="unit", where={"failed": 1}))
    assert apply_window_labels(rows, events, spec)["soon"].tolist() == [0, 0, 0, 1, 1, 1]

def test_timestamp_window():
    ...  # window "24h": rows at event-25h → 0, event-24h → 1, event → 1, event+1h → 0

def test_degradation_failure_window_is_exact_and_attests(tmp_path):
    config = _schema_with(WEAR, window_labels=[FAILURE_24])
    tables = misata.generate_from_schema(config)
    df = tables["readings"]
    life = df.groupby("unit_id")["cycle"].transform("max")
    assert (df["failure_within_24"] == (df["cycle"] >= life - 24).astype(int)).all()
    result = attest(_write(tables, tmp_path), config)
    assert result.passed and "event_labels.window_label_agrees" in [r["rule"] for r in result.rules]

def test_number_window_on_datetime_is_refused(): ...  # kind window_unit_mismatch
```

- [ ] **Step 2: Run** `python -m pytest tests/test_window_labels.py tests/test_declaration_contract.py -q` — Expected: FAIL.
- [ ] **Step 3: Implement across the listed files.**
- [ ] **Step 4: Run** `python -m pytest tests/test_window_labels.py tests/test_declaration_contract.py tests/test_schema_contract.py tests/test_schema_roundtrip_lint.py tests/test_json_schema.py -q && python tools/quality.py --check` — Expected: PASS.
- [ ] **Step 5: Commit** — `git add misata examples/predictive_maintenance_full.py schema/misata.schema.json && git add -f tests/test_window_labels.py tests/test_declaration_contract.py && git commit -m "Add window labels"`

### Task 14: Conditional `min_children`

**Files:**
- Modify: `misata/schema.py:233-239` (`Relationship.min_children_when`), relationship parsing in `misata/compat.py` and `misata/yaml_schema.py`, JSON Schemas (`$defs.relationship`), `misata/simulator.py` (`_ensure_min_children` ~1297 restricts the coverage set; `_update_context` keeps the `min_children_when` columns of the parent), `misata/feasibility.py` (`_check_min_children` ~356), `misata/attestation.py` (`_min_children_invariants` ~300)
- Test: `tests/test_conditional_coverage.py`

**Interfaces:**
- Produces:
  - `Relationship.min_children_when: Optional[Dict[str, Any]] = None`: parents matching it (and `filters`, when set) receive at least `min_children`; others may receive none.
  - `_ensure_min_children` covers only matching parent ids; donors are any parent above the minimum, so non-matching parents may donate down to zero.
  - `_check_min_children`: when the `min_children_when` column is categorical with declared probabilities, the needed rows are `min_children × parent_rows × Σ probability of the matching values`; otherwise the existing bound is used.
  - `_min_children_invariants` emits the invariant for relationships with `min_children_when` (filters applied as parent predicates, values through `quote_literal`); relationships with `filters` and no `min_children_when` stay as today.

- [ ] **Step 1: Write the failing tests**

```python
def test_only_matching_parents_are_covered():
    tables = misata.generate_from_schema(misata.from_dict_schema(ENCOUNTER_CLAIMS))  # min_children 1, when {encounter_type: inpatient}
    enc, claims = tables["encounters"], tables["claims"]
    covered = set(claims["encounter_id"])
    inpatient = set(enc.loc[enc["encounter_type"] == "inpatient", "encounter_id"])
    assert inpatient <= covered
    assert len(set(enc["encounter_id"]) - covered) > 0     # outpatient encounters may have none

def test_conditional_coverage_is_attested(tmp_path):
    result = attest(...)
    assert any(i["kind"] == "min_children" for i in result.invariants) and result.passed

def test_conditional_coverage_beyond_capacity_is_refused(): ...  # 1000 inpatient-weighted parents, 10 child rows → min_children_exceeds_capacity
```

- [ ] **Step 2: Run** `python -m pytest tests/test_conditional_coverage.py -q` — Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `python -m pytest tests/test_conditional_coverage.py tests/test_attestation.py tests/test_schema_roundtrip_lint.py -q -k "coverage or min_children or schema"` — Expected: PASS; `python tools/quality.py --check` passes.
- [ ] **Step 5: Commit** — `git add misata schema/misata.schema.json && git add -f tests/test_conditional_coverage.py && git commit -m "Require children only for matching parents"`

### Task 15: Stock flows posted from source tables (fees into balances)

**Files:**
- Modify: `misata/schema.py:1067-1120` (`StockFlowSource`, `StockFlowEntity`, new `StockFlowIdentity` fields and validator), `misata/stockflow.py` (`derive_stock_flow`, `write_entity_balance`), `misata/simulator.py` (`_apply_table_identities` derives sourced ledgers; `_plan_buffers` buffers sources, entity and ledger in both memory modes), `misata/feasibility.py` (`_check_stock_flow_sources`, registered), `misata/coherence.py:2214` (`_detect_stock_flow_mismatch` orders by period text when `periods` is empty), `misata/attestation.py:517` (`_stock_flow_invariants`), JSON Schemas (`stock_flows.items`: `periods` no longer in `required`; `anyOf` requiring `periods` or `sources`), `misata/rules/enforce.py` (`stock_flow` compiler compares `sources`, `entity`)
- Test: `tests/test_sourced_stock_flow.py`

**Interfaces:**
- Produces:
  - `class StockFlowSource(BaseModel)`: `table: str`, `key: str`, `time_column: str`, `amount_column: str`, `direction: Literal["in", "out", "signed"]`, `where: Optional[Dict[str, Any]] = None`. `signed`: positive amounts post to `received_column`, the absolute value of negative ones to `shipped_column`.
  - `class StockFlowEntity(BaseModel)`: `table: str`, `key: str`, `opening_column: Optional[str] = None`, `balance_column: Optional[str] = None`.
  - `StockFlowIdentity` gains `sources: List[StockFlowSource] = []`, `period_unit: Optional[Literal["day", "month"]] = None`, `rows: Literal["span", "active"] = "span"`, `entity: Optional[StockFlowEntity] = None`, `allow_negative: bool = False`, `decimals: int = 2`; `periods: List[str] = Field(default_factory=list)`. Validator: `periods` non-empty unless `sources`; `sources` require `period_unit`; `opening` and `entity.opening_column` exclusive.
  - `derive_stock_flow(spec: StockFlowIdentity, sources: Mapping[str, pd.DataFrame], entity: Optional[pd.DataFrame]) -> pd.DataFrame`: exactly the six ledger columns; one row per (entity, period) from the entity's first posting period to its last (`span`) or only periods with postings (`active`); period labels `YYYY-MM-DD` or `YYYY-MM`; sources sorted by `(key, time, amount)` before summing; flows rounded to `decimals`; opening from `entity.opening_column` (0 when absent); closing chained.
  - `write_entity_balance(entity: pd.DataFrame, ledger: pd.DataFrame, spec: StockFlowIdentity) -> pd.DataFrame`: `balance_column` = the entity's last closing, or its opening when it has no rows.
  - `_check_stock_flow_sources(config) -> List[Conflict]`: kinds `stock_flow_source_unknown` (table or column), `stock_flow_extra_columns` (a sourced ledger table declaring columns beyond the six), `stock_flow_balance_overwrites` (balance column also a rollup or formula).
  - `_stock_flow_invariants` for sourced specs: `chain` ordered by `CAST(period AS VARCHAR)` when `periods` is empty; `non_negative` omitted when `allow_negative`; new `stock_flow_sources` (per row, received and shipped equal the recomputed source sums for that key and period, tolerance 0.005), `stock_flow_entity_opening`, `stock_flow_entity_balance`.

- [ ] **Step 1: Write the failing tests**

```python
def test_end_of_day_balance_includes_same_day_fees():
    tables = misata.generate_from_schema(misata.from_dict_schema(BANK_MINI))   # accounts, transactions(signed), fees(out), daily_balances
    d, t, f = tables["daily_balances"], tables["transactions"], tables["fees"]
    row = d.iloc[0]
    day = t[(t.account_id == row.account_id) & (t.transaction_date.astype(str) == row.balance_date)]
    fee = f[(f.account_id == row.account_id) & (f.transaction_date.astype(str) == row.balance_date)]
    assert round(row.opening_balance + day.signed_amount.sum() - fee.amount.sum(), 2) == round(row.closing_balance, 2)

def test_account_balance_is_opening_plus_everything_posted():
    ...  # accounts.balance == opening_balance + sum(signed completed txns) - sum(fees), to the cent, for every account

def test_sourced_ledger_attests(tmp_path):
    result = attest(...)
    kinds = {i["kind"] for i in result.invariants}
    assert {"stock_flow_sources", "stock_flow_entity_opening", "stock_flow_entity_balance", "stock_flow_chain"} <= kinds
    assert "stock_flow_negative" not in kinds and result.passed

def test_sourced_ledger_is_batch_size_invariant():
    a = misata.generate_from_schema(misata.from_dict_schema(BANK_MINI))   # default batch_size
    b = _generate(BANK_MINI, batch_size=997)                              # DataSimulator(..., batch_size=997)
    assert misata.fingerprint(a)["__all__"] == misata.fingerprint(b)["__all__"]
    streamed = _collect(misata.generate_stream(misata.from_dict_schema(BANK_MINI)))
    assert misata.fingerprint(streamed)["__all__"] == misata.fingerprint(a)["__all__"]

def test_extra_ledger_columns_are_refused(): ...  # kind stock_flow_extra_columns
def test_existing_stock_flows_are_unchanged(): ...  # STOCK_SPEC fingerprint equals the value recorded from origin/main in the test
```

- [ ] **Step 2: Run** `python -m pytest tests/test_sourced_stock_flow.py -q` — Expected: FAIL.
- [ ] **Step 3: Implement across the listed files.**
- [ ] **Step 4: Run** `python -m pytest tests/test_sourced_stock_flow.py tests/test_stock*.py tests/test_attestation.py tests/test_schema_roundtrip_lint.py tests/test_json_schema.py -q && python tools/quality.py --check` — Expected: PASS.
- [ ] **Step 5: Commit** — `git add misata schema/misata.schema.json && git add -f tests/test_sourced_stock_flow.py && git commit -m "Post stock flows from source tables"`

## F. Rule packs

### Task 16: `event_labels` and `insurance` packs

**Files:**
- Create: `misata/rules/packs/event_labels.yaml`, `misata/rules/packs/insurance.yaml`
- Modify: `tests/test_rule_packs.py` (`NEGATIVE_COUNTS`, hints assertion), `tests/rules_support.py` (delete `SUPPORT_PACK` and `support_packs`) and every test that used the fixture (they now run on the shipped pack)

| Rule id | Roles and params | Violation | `enforce` | Negative count |
|---|---|---|---|---|
| `event_labels.window_label_agrees` | `rows`, `rows_time`, `rows_entity`, `label`; `events`, `events_time`, `events_entity`, `events_kind`; params `event_values` (string_list), `window` (window) | rows whose `label` differs from `CASE WHEN EXISTS (... events_time BETWEEN rows_time AND rows_time + {$window} AND events_kind IN ({$event_values})) THEN 1 ELSE 0 END`; the event row itself is labelled | `window_label` | 3 (one missing at the event row, one missing at the window edge, one outside the window) |
| `insurance.paid_le_claimed` | `claims`, `paid`, `claimed` | `paid > claimed` | `constraint inequality <= cap` | 2 |
| `insurance.resolved_after_filed` | `claims`, `filed`, `resolved` | `resolved < filed` | `constraint inequality resolved >= filed` | 1 |
| `insurance.filed_within_policy` | `claims`, `filed`; `policies`, `start`, `end`; join `policy` (from `claims` to `policies`) | `filed < start OR filed > end` | `relationship {parent_table: "{policies}", child_table: "{claims}", set: {parent_time: "{start}", parent_end: "{end}", child_time: "{filed}"}}` | 2 |

- [ ] **Step 1: Add the four ids to `NEGATIVE_COUNTS` and `test_every_column_role_has_a_hint`** (`all(spec.hints for r in ALL_RULES for spec in r.roles.values() if spec.kind == "column")`).
- [ ] **Step 2: Run** `python -m pytest tests/test_rule_packs.py -q` — Expected: FAIL (`KeyError`/missing rules).
- [ ] **Step 3: Write both packs** with `title`, `statement`, `citation` (none for these), hints (`amount_paid|paid_amount|paid`, `amount_claimed|claimed_amount|claim_amount`, `filed_at|filed_on|filed_date`, `resolved_at|closed_at|settled_at`, `start_date|effective_date|coverage_start`, `end_date|expiry_date|coverage_end`), fixtures.
- [ ] **Step 4: Run** `python -m pytest tests/test_rule_packs.py tests/test_rules_*.py tests/test_mcp_server.py -q && python -m misata.cli rules validate` — Expected: PASS, exit 0.
- [ ] **Step 5: Commit** — `git add misata/rules/packs && git add -f tests/test_rule_packs.py tests/rules_support.py tests/test_rules_*.py tests/test_mcp_server.py && git commit -m "Ship event label and insurance rules"`

### Task 17: `banking` and `healthcare` packs

**Files:**
- Create: `misata/rules/packs/banking.yaml`, `misata/rules/packs/healthcare.yaml`
- Modify: `tests/test_rule_packs.py`

| Rule id | Roles and params | Violation | `enforce` | Negative count |
|---|---|---|---|---|
| `banking.sign_matches_side` | `transactions`, `amount`, `signed`, `direction`, `category`; `accounts`, `side`; join `account`; params `credit_categories` (string_list), `credit_value` (default `credit`), `deposit_side` (default `deposit`); `requires_formula: [signed]` | `direction` disagrees with `category` (`credit` exactly when category in `credit_categories`), or `signed <> CASE WHEN (side = deposit_side) = (direction = credit_value) THEN amount ELSE -amount END` | two `constraint when_then` entries: category `in` credit categories → direction `set` credit; `not_in` → `set` debit | 3 |
| `banking.reg_e_overdraft_opt_in` | `fees`, `fee_type`; `transactions`, `channel`, `recurring`; `accounts`, `opted_in`; joins `fee_transaction`, `transaction_account`; params `overdraft_value` (default `overdraft`), `card_channels` (default `["card_pos", "card_online"]`); citation `Regulation E, 12 CFR 1005.17` | overdraft fees on a one-time card transaction (`channel` in card channels and `NOT recurring`) of an account not opted in | `relationship {parent_table: "{transactions}", child_table: "{fees}", set: {filters: {overdraft_eligible: 1}}}` | 2 |
| `banking.eod_includes_fees` | `balances`, `entity`, `day`, `opening`, `closing`; `postings`, `posting_entity`, `posting_time`, `posting_amount`; `fees`, `fee_entity`, `fee_time`, `fee_amount` | rows where `closing` differs from `opening + Σ postings that day − Σ fees that day` by more than 0.005 | `stock_flow` with both sources, `period_unit: day` | 2 |
| `banking.no_activity_after_close` | `transactions`, `time`; `accounts`, `closed_at`; join `account` | `time > closed_at` | `relationship {set: {parent_end: "{closed_at}", child_time: "{time}"}}` | 1 |
| `banking.balance_equals_opening_plus_posted` | `accounts`, `balance`, `opening`; `postings`, `posting_entity`, `posting_amount`, `posting_status`; `fees`, `fee_entity`, `fee_amount`; param `posted_values` (default `["completed"]`) | accounts whose `balance` differs from `opening + Σ posted postings − Σ fees` by more than 0.005 | `stock_flow` with `entity.balance_column` | 2 |
| `healthcare.claim_after_discharge` | `claims`, `submitted`; `encounters`, `type`, `discharged`; join `encounter`; param `types` (default `["inpatient"]`) | claims for encounters of those types submitted before discharge or with no discharge; `applies_when` type in types | `relationship {set: {parent_time: "{discharged}", child_time: "{submitted}"}}` | 2 |
| `healthcare.outcome_after_submission` | `claims`, `submitted`, `decided` | `decided < submitted` | `constraint inequality decided >= submitted` | 1 |
| `healthcare.admitted_has_no_discharge` | `encounters`, `status`, `discharged`; param `admitted_values` (default `["admitted"]`) | status in admitted and discharged is not NULL | `constraint when_then {when_column: "{status}", when_op: in, when_value: "{$admitted_values}", then_column: "{discharged}", then: "null"}` | 2 |

The `signed` column of `banking.sign_matches_side` is a derived value no `enforce` kind writes, so the rule declares `requires_formula: [signed]` (Task 1) and `_check_rule_bindings` (Task 6) refuses an explicit or template binding whose `signed` column has no `formula`; `docs/rules/banking.md` states the precondition.

- [ ] **Step 1: Add the eight ids to `NEGATIVE_COUNTS`; add `test_banking_sign_precondition_is_named`** (binding `banking.sign_matches_side` to a schema whose `signed` column has no `formula` → conflict `rule_role_unbound` whose remedy contains `formula`).
- [ ] **Step 2: Run** `python -m pytest tests/test_rule_packs.py tests/test_rules_schema.py -q` — Expected: FAIL.
- [ ] **Step 3: Write both packs.**
- [ ] **Step 4: Run** `python -m pytest tests/test_rule_packs.py tests/test_rules_schema.py tests/test_rules_suggest.py -q && python -m misata.cli rules validate` — Expected: PASS, exit 0.
- [ ] **Step 5: Commit** — `git add misata/rules/packs && git add -f tests/test_rule_packs.py tests/test_rules_schema.py && git commit -m "Ship banking and healthcare rules"`

## G. Generators

Every generator task ends with the same proof: generate at its documented seed, `attest` PASSED, every bound rule `passed` (none `not_exercised` at the documented size), and the rule ids in `result.rules` equal the list the task names.

### Task 18: Insurance template

**Files:**
- Modify: `misata/story_parser.py:3959-4075` (`_build_insurance_schema`), plus the root-cause fix wherever `after_column` loses effect (investigate `misata/simulator.py:2733` date derivation, `misata/simulator.py:6178-6199` and `6423`, `misata/story_defaults.py:82` and `250`, using superpowers:systematic-debugging)
- Test: `tests/test_domain_generators.py`

**Interfaces:**
- Produces: claims gain `settlement_ratio` (float, beta a=8 b=2, 4 decimals); `amount_paid` becomes formula `round(amount_claimed * settlement_ratio, 2)` keeping its `null_if`; relationship policies→claims gains `parent_time="start_date"`, `parent_end="end_date"`, `child_time="filed_at"`; `rules=[RuleBinding(rule=r, roles=..., source="template") for r in ("insurance.paid_le_claimed", "insurance.resolved_after_filed", "insurance.filed_within_policy")]`.

- [ ] **Step 1: Write the failing tests**

```python
def test_after_column_holds_on_its_own():
    df = misata.generate_from_schema(misata.from_dict_schema(AFTER_ONLY))["t"]   # one table, filed_at + resolved_at after_column, seed 42
    assert (pd.to_datetime(df.resolved_at) < pd.to_datetime(df.filed_at)).sum() == 0

def test_insurance_template_holds_and_certifies_its_rules(tmp_path):
    config = misata.parse("an insurance company with 2k claims", seed=42)
    tables = misata.generate_from_schema(config)
    c = tables["claims"]
    assert (c.amount_paid > c.amount_claimed).sum() == 0
    assert (pd.to_datetime(c.resolved_at) < pd.to_datetime(c.filed_at)).sum() == 0
    result = attest(_write(tables, tmp_path), config)
    assert result.passed
    assert sorted(r["rule"] for r in result.rules) == ["insurance.filed_within_policy",
        "insurance.paid_le_claimed", "insurance.resolved_after_filed"]
    assert all(r["status"] == "passed" for r in result.rules)
```

- [ ] **Step 2: Run** `python -m pytest tests/test_domain_generators.py -q -k insurance or after_column` — Expected: FAIL (`resolved_at < filed_at` on rows, as the spec measured 38/117 at seed 42).
- [ ] **Step 3: Find the root cause of `after_column` losing effect, fix it where it happens, then change the template.** State the cause in the commit body in one line, in production language.
- [ ] **Step 4: Run** `python -m pytest tests/test_domain_generators.py tests/test_story_parser*.py tests/test_documented_sentences.py -q && python tools/quality.py --check` — Expected: PASS.
- [ ] **Step 5: Commit** — `git add misata && git add -f tests/test_domain_generators.py && git commit -m "Keep insurance claims inside their policy and amounts"`

### Task 19: Fintech template

**Files:**
- Modify: `misata/story_parser.py:2827-2894` (`_build_fintech_schema`); `misata/formulas.py` only if `FormulaEngine` cannot evaluate the formulas below (string comparison and `@table.column` lookups of non-numeric values)
- Test: `tests/test_domain_generators.py`

**Interfaces:**
- Produces, in the template's schema:
  - `accounts`: `account_side` (`credit` when `account_type == "credit"`, else `deposit`, by two `when_then set`), `opening_balance` (lognormal, 2 decimals, 0 for 30% via `when_then`-free probability mix), `overdraft_opt_in` (boolean, 0.25; `False` when `account_side == credit`), `status` with lifecycle `account_status` (states `active` start `opened_at`, `dormant` timestamp `inactive_since`, `closed` timestamp `closed_at`; transitions active→dormant→closed; weights 0.85/0.08/0.07), `balance` (written by the ledger entity link).
  - `transactions`: `direction` (`credit` when `transaction_type in [deposit, refund]`, else `debit`), `channel` (`card_pos`, `card_online`, `atm`, `transfer`, `standing_order`; `atm` for withdrawals, `transfer` for transfers by `when_then set`), `is_recurring` (true for `standing_order`, 0.08 elsewhere), `account_side` (denormalised parent copy), `signed_amount` formula `where((account_side == 'deposit') == (direction == 'credit'), amount, -amount)`, `overdraft_eligible` formula `where(is_recurring | ((channel != 'card_pos') & (channel != 'card_online')) | @accounts.overdraft_opt_in, 1, 0)`; relationship accounts→transactions gains `parent_time="opened_at"`, `child_time="transaction_date"`, `parent_end="inactive_since"`.
  - `fees` (new, ~2% of transactions): `fee_id`, `transaction_id` (FK; relationship filters `{overdraft_eligible: 1, direction: "debit", status: "completed"}`), `account_id` formula `@transactions.account_id`, `transaction_date` formula `@transactions.transaction_date`, `fee_type` (`overdraft`), `amount` (choices 25.00/30.00/35.00).
  - `daily_balances` (new): sourced stock flow, `sku_column="account_id"`, `period_column="balance_date"`, `open_column="opening_balance"`, `received_column="credits"`, `shipped_column="debits"`, `close_column="closing_balance"`, sources transactions (`signed`, `where={"status": "completed"}`) and fees (`out`), `period_unit="day"`, `rows="active"`, `entity=StockFlowEntity(table="accounts", key="account_id", opening_column="opening_balance", balance_column="balance")`, `allow_negative=True`.
  - Template bindings: the five `banking.*` rules (`source="template"`); `accounting.opening_equals_prior_closing` arrives implied.

- [ ] **Step 1: Write the failing tests**

```python
def test_fintech_template_holds_and_certifies_banking(tmp_path):
    config = misata.parse("a fintech with 500 customers and 5000 transactions", seed=42)
    tables = misata.generate_from_schema(config)
    a, t = tables["accounts"], tables["transactions"]
    j = t.merge(a, on="account_id", suffixes=("", "_acct"))
    assert (pd.to_datetime(j.transaction_date) > pd.to_datetime(j.closed_at)).sum() == 0
    assert (pd.to_datetime(j.transaction_date) > pd.to_datetime(j.inactive_since)).sum() == 0
    result = attest(_write(tables, tmp_path), config)
    assert result.passed
    assert sorted(r["rule"] for r in result.rules) == sorted([
        "banking.sign_matches_side", "banking.reg_e_overdraft_opt_in", "banking.eod_includes_fees",
        "banking.no_activity_after_close", "banking.balance_equals_opening_plus_posted",
        "accounting.opening_equals_prior_closing"])
    assert [r["status"] for r in result.rules] == ["passed"] * 6

def test_fintech_template_is_batch_size_invariant(): ...  # fingerprint equal at batch_size 997 and 10_000, and via generate_stream
def test_fintech_template_yaml_lints_clean(): ...  # save_yaml_schema → JSON Schema validation has no errors
```

- [ ] **Step 2: Run** `python -m pytest tests/test_domain_generators.py -q -k fintech` — Expected: FAIL.
- [ ] **Step 3: Implement the template** (and the formula support it needs, with a unit test in `tests/test_formulas*.py` for string comparison and non-numeric lookups if `FormulaEngine` changes).
- [ ] **Step 4: Run** `python -m pytest tests/test_domain_generators.py tests/test_json_schema.py tests/test_story_parser*.py tests/test_documented_sentences.py -q && python tools/quality.py --check` — Expected: PASS.
- [ ] **Step 5: Commit** — `git add misata && git add -f tests/test_domain_generators.py && git commit -m "Give the fintech template fees, balances and account lifecycles"`

### Task 20: `examples/bank_in_a_box.py`

**Files:**
- Modify: `examples/bank_in_a_box.py` (schema dict ~38-140, `main`)
- Test: `tests/test_domain_generators.py`

**Interfaces:**
- Consumes: the column shapes and bindings of Task 19, in this example's names (`accounts.opened_date`, `transactions.txn_ts`, `amount_aed`).
- Produces: `build(seed: int = SEED) -> Tuple[SchemaConfig, Dict[str, pd.DataFrame]]` used by `main()`; accounts gain `account_side`, `opening_balance_aed`, `overdraft_opt_in`, `status` lifecycle with `inactive_since`/`closed_at`, `balance_aed` from the ledger; transactions gain `direction`, `is_recurring`, `signed_amount_aed`, `overdraft_eligible`, containment on `opened_date`..`inactive_since`; `_txn_timestamps` draws each row inside its account's open window (reading the account from `context_tables`) so eligibility is satisfied by the custom generator, not repaired after it; `fees` and `daily_balances` as in Task 19; `"__rules__"` binds the five banking rules. `main()` prints `attest(...)`'s rules section in place of its hand-written rollup check.

- [ ] **Step 1: Write the failing test**

```python
def test_bank_in_a_box_certifies_banking(tmp_path):
    config, tables = _load_example("bank_in_a_box").build()
    result = attest(_write(tables, tmp_path), config)
    assert result.passed and all(r["status"] == "passed" for r in result.rules)
    assert {r["rule"] for r in result.rules} >= {"banking.no_activity_after_close", "banking.eod_includes_fees"}
```

- [ ] **Step 2: Run** `python -m pytest tests/test_domain_generators.py -q -k bank_in_a_box` — Expected: FAIL (`build` missing; 1,280 of 9,000 transactions on closed or dormant accounts today).
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `python -m pytest tests/test_domain_generators.py tests/test_examples_run.py -q -k "bank"` — Expected: PASS.
- [ ] **Step 5: Commit** — `git add examples/bank_in_a_box.py && git add -f tests/test_domain_generators.py && git commit -m "Certify the bank example against banking rules"`

### Task 21: Healthcare template and hospital example

**Files:**
- Modify: `misata/story_parser.py:2896-2958` (`_build_healthcare_schema`), `examples/healthcare_hospital.py` (schema ~45-108; `_reconcile` keeps only derivations that are not lifecycle or claims facts)
- Test: `tests/test_domain_generators.py`

**Interfaces:**
- Produces:
  - Template: new `encounters` (`encounter_id`, `patient_id`, `doctor_id`, `encounter_type` [outpatient 0.62, emergency 0.23, inpatient 0.15], `status` lifecycle `encounter_status` (`admitted` start `admitted_at`, `discharged` timestamp `discharged_at`; weights 0.1/0.9), `admitted_at`), new `claims` (`claim_id`, `encounter_id`, `submitted_at`, `decided_at`, `outcome` [paid 0.72, denied 0.12, pending 0.16], `amount_billed`, `amount_allowed` formula `round(amount_billed * allowed_ratio, 2)` with `allowed_ratio` beta); relationship encounters→claims with `filters={"status": "discharged"}`, `parent_time="discharged_at"`, `child_time="submitted_at"`, `min_children=1`, `min_children_when={"encounter_type": "inpatient"}`; `when_then` outcome == pending → `decided_at` null; inequality `decided_at >= submitted_at`; bindings `healthcare.claim_after_discharge`, `healthcare.outcome_after_submission`, `healthcare.admitted_has_no_discharge` (`source="template"`). Appointments stay as they are.
  - Example: `admissions.discharge_date` comes from the lifecycle (null for `admitted`, set for `discharged` and `transferred`), plus `claims` and the same bindings via `"__rules__"`; `build()` returns `(config, tables)`.

- [ ] **Step 1: Write the failing tests**

```python
def test_admitted_patients_have_no_discharge_date():
    _config, tables = _load_example("healthcare_hospital").build()
    adm = tables["admissions"]
    assert adm.loc[adm.status == "admitted", "discharge_date"].notna().sum() == 0   # 107 of 107 today

def test_healthcare_template_certifies_its_rules(tmp_path):
    config = misata.parse("a hospital with 2000 patients", seed=42)
    tables = misata.generate_from_schema(config)
    result = attest(_write(tables, tmp_path), config)
    assert result.passed
    assert sorted(r["rule"] for r in result.rules) == ["healthcare.admitted_has_no_discharge",
        "healthcare.claim_after_discharge", "healthcare.outcome_after_submission"]
    assert all(r["status"] == "passed" for r in result.rules)
```

- [ ] **Step 2: Run** `python -m pytest tests/test_domain_generators.py -q -k "health or admitted"` — Expected: FAIL.
- [ ] **Step 3: Implement both.**
- [ ] **Step 4: Run** `python -m pytest tests/test_domain_generators.py tests/test_examples_run.py tests/test_json_schema.py tests/test_story_parser*.py tests/test_documented_sentences.py -q && python tools/quality.py --check` — Expected: PASS.
- [ ] **Step 5: Commit** — `git add misata examples/healthcare_hospital.py && git add -f tests/test_domain_generators.py && git commit -m "Generate encounters, claims and payer outcomes"`

### Task 22: Accounting statements example

**Files:**
- Create: `examples/accounting_statements.yaml`
- Test: `tests/test_domain_generators.py`

**Interfaces:**
- Produces a misata.yaml (seed 11): `accounts` (`account_id`, `opened_on`, `opening_balance` = 0 for new accounts), `postings` (`posting_id`, `account_id`, `posted_on` (temporal eligibility from `opened_on`), `kind` [opening_deposit, deposit, withdrawal, interest, fee], `signed_amount` formula from `kind` and `amount`; `min_children: 1` on accounts→postings), `journal_lines` (`balanced_ledger`), `statements` sourced stock flow (`period_unit: month`, `rows: span`, source `postings` `signed`, `entity: {table: accounts, key: account_id, opening_column: opening_balance}`). `rules:` binds `accounting.journal_balanced`, `accounting.trial_balance_zero`, `accounting.statement_totals_match`, `accounting.first_statement_opening`; `accounting.opening_equals_prior_closing` is implied.

- [ ] **Step 1: Write the failing test**

```python
def test_accounting_statements_certify_five_rules(tmp_path):
    path = ROOT / "examples" / "accounting_statements.yaml"
    config = load_yaml_schema(path); tables = misata.generate_from_schema(config)
    result = attest(_write(tables, tmp_path), config, spec_path=path)
    assert result.passed and len(result.rules) == 5
    assert all(r["status"] == "passed" for r in result.rules)
```

- [ ] **Step 2: Run** `python -m pytest tests/test_domain_generators.py -q -k accounting` — Expected: FAIL (file missing).
- [ ] **Step 3: Write the example.**
- [ ] **Step 4: Run** `python -m pytest tests/test_domain_generators.py -q -k accounting && misata lint examples/accounting_statements.yaml` — Expected: PASS, lint clean.
- [ ] **Step 5: Commit** — `git add examples/accounting_statements.yaml && git add -f tests/test_domain_generators.py && git commit -m "Add an accounting statements example"`

## H. Docs and measurements

### Task 23: Documentation

**Files:**
- Create: `docs/guides/domain-rules.md` (format, binding three ways, enforcement and refusal, not exercised, `misata check`, `rules validate|suggest`, writing a pack), `docs/rules/index.md`, `docs/rules/{physical,accounting,banking,event_labels,healthcare,insurance}.md` (one section per rule: id@version, title, statement, roles, params with defaults, `enforce`, citation, the violation SQL)
- Modify: `mkdocs.yml` (nav: guide under the attestation guides, `Rule packs` section), `docs/cli.md` (`check`, `rules validate`, `rules suggest`, `attest --require-exercised`), `docs/reference/declarations.md` (`rules`, `window_labels`, `floor`/`ceiling`, `min_children_when`, stock-flow `sources`/`entity`/`period_unit`/`rows`/`allow_negative`), `docs/attestation/certificate-v1.md` (`domain_rule` kind, `rules` section, `gt`, `requireExercised`, statuses; marked additive within v1), `docs/guides/attest.md`, `LIMITATIONS.md` + `docs/limitations.md` (fees drawn on eligible debits rather than triggered by a running balance; a sourced ledger table holds only its six columns; rules certify what their SQL checks, not regulatory compliance; suggestions never certify), `STABILITY.md` + `docs/stability.md` (rule ids never reused, a semantic change bumps `version`, certificates and bindings name `id@version`, a pinned version that no longer ships is refused), `AGENTS.md` (table row for `misata check`, attest reports rules), `CHANGELOG.md` (`### Added`, `### Changed` entries)
- Test: `tests/test_rule_packs.py` (`test_every_rule_is_documented`)

- [ ] **Step 1: Write the failing test**

```python
def test_every_rule_is_documented():
    root = Path(__file__).resolve().parents[1] / "docs" / "rules"
    for name, pack in builtin_packs().items():
        page = (root / f"{name}.md").read_text()
        for rule in pack.rules:
            assert f"`{rule.key}`" in page and rule.title in page
```

- [ ] **Step 2: Run** `python -m pytest tests/test_rule_packs.py -q -k documented` — Expected: FAIL.
- [ ] **Step 3: Write the docs.** The guide carries a table from each coherence audit kind a rule supersedes (`when_then_violation`, `temporal_causality`, `wear_reversed`, `stock_flow_chain`) to the rule ids that certify the same property. CHANGELOG `### Added`: rule packs and `rules:`; `misata check` and `misata.check()`; `misata rules validate|suggest`; MCP `check_rules`; `window_labels`; sensor `floor`/`ceiling`; `min_children_when`; sourced stock flows; degradation invariants; certificate `rules` section. `### Changed`: certificates of degradation schemas now attest instead of refusing; `attest` includes bound and implied rules; the fintech, healthcare and insurance templates bind packs.
- [ ] **Step 4: Run** `python -m pytest tests/test_rule_packs.py tests/test_documents.py tests/test_usecase_recipes.py -q && mkdocs build --strict` (skip `mkdocs` if not installed, and say so in the report) — Expected: PASS.
- [ ] **Step 5: Commit** — `git add docs mkdocs.yml LIMITATIONS.md STABILITY.md AGENTS.md CHANGELOG.md && git add -f tests/test_rule_packs.py && git commit -m "Document domain rules"`

### Task 24: Output changes, golden fingerprints, benchmarks

**Files:**
- Modify: `CHANGELOG.md` (`### Output changes`), `benchmarks/golden_fingerprints.json`, `benchmarks/results/summary.json` and the result files it reads, any doc citing a number that moved (`README.md`, `AGENTS.md`, `docs/benchmarks.md`, `docs/validity-benchmark.md`, `docs/realism-benchmark.md`)

- [ ] **Step 1: Measure** — `python tools/output_diff.py --base origin/main > <scratch dir>/output_diff.md` (outside the repository); expected changed specs include the fintech, healthcare and insurance stories, `bank_in_a_box`, `healthcare_hospital`, and any spec with a float column that produced `-0.0`.
- [ ] **Step 2: Write `### Output changes`**: one bullet per changed spec naming the table and columns and why (new columns, regenerated values, `-0.0` written as `0.0`), matching the tool's list exactly.
- [ ] **Step 3: Re-record and rerun** — `python -m benchmarks.golden --update`; `python -m benchmarks.validity_bench`; `python -m benchmarks.realism_bench --seed N` for the seeds in `summary.json`; `python -m benchmarks.summarize <seed dirs>`. Update `summary.json` and each cited number that moved, with its command unchanged.
- [ ] **Step 4: Verify** — `python -m benchmarks.golden` exits 0; `python -m pytest tests/test_golden*.py tests/test_benchmark*.py -q` passes; `git diff --stat benchmarks/results` lists only files whose numbers moved.
- [ ] **Step 5: Commit** — `git add CHANGELOG.md benchmarks README.md AGENTS.md docs && git commit -m "Record output changes from domain rules"`

## I. Verification

### Task 25: Whole-branch verification

- [ ] **Step 1:** `python -m pytest -q -x -n auto` (or without `-n` when xdist is absent) — Expected: all pass.
- [ ] **Step 2:** `python tools/quality.py --check` — Expected: exit 0; `hand_quoted_sql_identifiers` 0; no new complexity-over-15 function.
- [ ] **Step 3:** `python -m misata.cli rules validate --json` — Expected: `ok: true`, every pack with `problems: []`.
- [ ] **Step 4:** End-to-end in the scratchpad: `misata generate --story "an insurance company with 2k claims" --seed 42 -o ins`, `misata attest ins -s ins/misata.yaml --require-exercised`, `python ins/verify.py`, `python tests/fixtures/attestation_verify_v1.py ins`, `misata check ins -r <bindings from misata explain --json> --json` — Expected: exit 0 each; the certificate lists three `insurance.*` rules by title.
- [ ] **Step 5:** Determinism: generate the fintech story twice at seed 42 and once at `batch_size=997` — Expected: identical `misata.fingerprint(tables)["__all__"]`.
- [ ] **Step 6:** `git log --format=%B origin/main..HEAD | grep -ci "co-authored"` — Expected: `0`. `git status --short | grep __pycache__` — Expected: empty. `grep -rnE "TODO|FIXME|XXX" misata/rules misata/windowlabels.py` — Expected: empty.
- [ ] **Step 7:** Re-read the spec's Goals, Anti-goals and Builder's calls 1–8 against the branch diff and list any gap in the final report (none expected).
