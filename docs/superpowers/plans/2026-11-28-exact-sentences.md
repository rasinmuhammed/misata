# Exact Sentences Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A sentence passed to `misata.generate()` is honoured exactly, or the returned report (and, with `strict=True`, an error) says which words were not honoured and why.

**Architecture:** The story parser records a ledger of claims, each with its sentence span and the declaration it produced; a coverage rule turns every uncovered number into an `unrecognized` claim. After generation, each claim is measured against the rows. `generate()` returns a `dict` subclass carrying the report. Engine rounding for flat rates becomes exact over the whole table.

**Tech Stack:** Python 3.10+, pandas, numpy, pytest, click (CLI), FastMCP (MCP server).

**Spec:** `docs/superpowers/specs/2026-11-28-exact-sentences-design.md`

## Global Constraints

- Branch `claude/ws1-exact-sentences` in a git worktree, based on `origin/main`. One PR. Never push to main, never merge, never publish.
- Commit messages short and simple. No Co-authored-by trailers.
- Comments and docstrings describe what the code does and why, in production language; never reference bugs, tasks, audits or history.
- STABILITY.md holds: no public name removed or renamed. `generate()` keeps returning a mapping of table name to DataFrame.
- `MisataInterpretationWarning` subclasses `MisataWarning`; it is a sibling of `ConformanceWarning`, not a child. The changelog says so.
- Rounding: ties round half up (`round_half_up(x) = floor(x + 0.5)`); exact totals split across batches or months use largest remainder (ties to the earlier part). Tests assert `count == round_half_up(rate × rows)`.
- Every recognised number or choice label in a sentence enters the claim ledger; none goes unaccounted for.
- Determinism: the same seed gives the same `misata.fingerprint(tables)["__all__"]`.
- Tests are staged with `git add -f tests/<file>` (tests/* is gitignored but tracked); never stage `__pycache__`.
- No function may cross cyclomatic complexity 15 (`tools/quality.py` ratchet).
- Every task review checks the design doc, determinism, and that no comment or docstring refers to defects or this workstream.
- Quality ratchets: `python tools/quality.py --check` must pass; ruff and mypy counts may not rise.
- Every change to generated rows is listed under **Output changes** in `CHANGELOG.md`.

## Review Focus

- A rate whose count is not whole (7% of 333 rows): honoured at the nearest whole row, and the report gives the realised rate (23/333 = 6.91%). Test in Task 2.
- The same concept stated twice with different values ("12% churn ... churn of 15%"): a conflict, `not_honored`, strict raises. Test in Task 4.
- Number spellings: `5k`, `1,000`, `2.5%`, `12 %`. Each is either covered by a claim or reported. Test in Task 3.
- Structured-spec sentences (`looks_like_spec`) and the `min_quality_score` retry path return a `GenerationResult` with a report too. Test in Task 8.
- `copy.copy`, `pickle` and `dict(result)` on a `GenerationResult`: the first two keep `.report`, the third yields a plain dict. Test in Task 1.

---

## File Structure

| File | Responsibility |
|---|---|
| `misata/interpretation.py` (new) | `Claim`, `Default`, `Interpretation`, `GenerationResult`, `measure(interpretation, tables)` |
| `misata/exceptions.py` | `MisataInterpretationWarning`, `MisataInterpretationError` |
| `misata/story_claims.py` (new) | `ClaimLedger`: span recording, the number-coverage rule, conflict detection |
| `misata/story_parser.py` | Extractors record claims; flat rates go to `exact_incidence`; attribute binding; defaults listing; `interpretation()` |
| `misata/simulator.py` | Table-exact cumulative rounding for `exact_incidence` and flat rate curves |
| `misata/__init__.py` | `generate(strict=...)` returns `GenerationResult` |
| `misata/cli.py` | `generate --story` prints the report; `--json` carries it |
| `misata/mcp/server.py` | `preview_story`, `generate_dataset` include `interpretation` |
| `tests/story_examples.py` (new) | Registry of every documented sentence and its expected claims |
| `tests/test_interpretation.py`, `tests/test_story_claims.py`, `tests/test_exact_rates.py`, `tests/test_documented_sentences.py` (new) | Tests |
| `CHANGELOG.md`, `STABILITY.md`, `docs/stability.md`, `docs/generation/interpretation.md` (new), sentence examples in README/PYPI/QUICKSTART/docs | Docs |

---

### Task 1: Report model and result type

**Files:**
- Create: `misata/interpretation.py`
- Modify: `misata/exceptions.py`
- Test: `tests/test_interpretation.py`

**Interfaces:**
- Produces:
  - `ClaimKind = Literal["count", "rate", "target", "attribute", "qualitative", "period", "unrecognized"]`
  - `ClaimStatus = Literal["honored", "interpreted", "not_honored"]`
  - `@dataclass(frozen=True) class Claim: text: str; span: tuple[int, int]; kind: ClaimKind; status: ClaimStatus; declaration: str | None = None; table: str | None = None; column: str | None = None; stated: float | str | None = None; actual: float | str | None = None; reason: str | None = None`
  - `@dataclass(frozen=True) class Default: table: str; column: str | None; value: str`
  - `@dataclass(frozen=True) class Interpretation: sentence: str; claims: tuple[Claim, ...]; defaults: tuple[Default, ...]` with properties `declared`, `interpreted`, `not_honored` (each `tuple[Claim, ...]`), methods `located(claim: Claim) -> str`, `summary() -> str`, `to_dict() -> dict[str, Any]`, `with_claims(claims: Iterable[Claim]) -> Interpretation`
  - `class GenerationResult(dict[str, pd.DataFrame])` with `__init__(self, tables: Mapping[str, pd.DataFrame], report: Interpretation)`, attribute `report`, `__str__`, `__reduce__`, `__copy__`
  - `class MisataInterpretationWarning(MisataWarning)`; `class MisataInterpretationError(MisataError)` with `__init__(self, interpretation: Interpretation)` and attribute `interpretation`; `str(err)` is the located explanation of every not-honoured claim

- [ ] **Step 1: Write the failing tests**

```python
SENTENCE = "SaaS startup with 500 users and 7% refund rate"

def _report():
    return Interpretation(
        sentence=SENTENCE,
        claims=(
            Claim("500 users", (18, 27), "count", "honored", "users.__rows__ = 500",
                  "users", None, 500, 500),
            Claim("7% refund rate", (32, 46), "unrecognized", "not_honored",
                  reason="no table or column for refunds"),
        ),
        defaults=(Default("subscriptions", None, "rows = 600"),),
    )

def test_located_puts_carets_under_the_span():
    r = _report()
    assert r.located(r.claims[1]).splitlines() == [SENTENCE, " " * 32 + "^" * 14]

def test_summary_has_three_sections_in_order():
    s = _report().summary()
    assert s.index("Declared from the sentence") < s.index("Assumed") < s.index("Not honoured")
    assert "7% refund rate" in s and "no table or column for refunds" in s

def test_result_is_a_dict_with_report():
    df = pd.DataFrame({"a": [1]})
    res = GenerationResult({"t": df}, _report())
    assert isinstance(res, dict) and list(res) == ["t"] and res.report.sentence == SENTENCE
    assert "Not honoured" in str(res) and "t: 1 rows" in str(res)

def test_result_survives_pickle_and_copy_and_dict_drops_it():
    res = GenerationResult({"t": pd.DataFrame({"a": [1]})}, _report())
    assert pickle.loads(pickle.dumps(res)).report == res.report
    assert copy.copy(res).report == res.report
    assert type(dict(res)) is dict

def test_error_carries_interpretation_and_locates_claims():
    err = MisataInterpretationError(_report())
    assert err.interpretation.not_honored[0].text == "7% refund rate"
    assert "^" * 14 in str(err)

def test_warning_is_a_sibling_of_conformance_warning():
    assert issubclass(MisataInterpretationWarning, MisataWarning)
    assert not issubclass(MisataInterpretationWarning, ConformanceWarning)

def test_to_dict_round_trips_through_json():
    d = json.loads(json.dumps(_report().to_dict()))
    assert d["claims"][1]["status"] == "not_honored" and d["claims"][0]["span"] == [18, 27]
```

- [ ] **Step 2: Run and see them fail**

Run: `pytest tests/test_interpretation.py -v`
Expected: FAIL, `ModuleNotFoundError: misata.interpretation`

- [ ] **Step 3: Implement** the types above. `summary()` lists honoured and interpreted claims under "Declared from the sentence" (with `stated → actual` when both are known), defaults under "Assumed", and not-honoured claims under "Not honoured" with `located()` and the reason; empty sections are omitted. `__reduce__` returns `(GenerationResult, (dict(self), self.report))`.

- [ ] **Step 4: Run and see them pass**

Run: `pytest tests/test_interpretation.py -v` → PASS

- [ ] **Step 5: Commit** `git commit -m "Add the sentence interpretation report"`

---

### Task 2: Table-exact flat rates in the engine

**Files:**
- Modify: `misata/simulator.py` (`_apply_exact_incidence`, `_enforce_rate_curve`, batch state in `__init__`)
- Test: `tests/test_exact_rates.py`

**Interfaces:**
- Produces: `exact_incidence` (`mode: exact`, global `rate`) yields exactly `round_half_up(N × rate)` true rows over a table of N rows regardless of batch size; a `RateCurve` whose only anchor is `period: all` does the same. Per-group `rates` give `round_half_up(n_g × rate_g)` per group. Parts (batches, months) are allocated by largest remainder.

- [ ] **Step 1: Write the failing tests** (dict schemas through `misata.from_dict_schema` + `misata.generate_from_schema`)

```python
@pytest.mark.parametrize("rows,rate,expected", [(500, 0.12, 60), (25_000, 0.07, 1_750), (333, 0.07, 23)])
def test_exact_incidence_is_exact_over_the_table(rows, rate, expected):
    tables = generate_from_schema(from_dict_schema(_flag_schema(rows, exact_incidence=rate), seed=3))
    assert int(tables["users"]["flag"].sum()) == expected

def test_exact_incidence_exact_across_small_batches():
    # batch_size=1000 forces 25 batches
    assert _count_with_batch_size(25_000, 0.07, batch_size=1_000) == 1_750

@pytest.mark.parametrize("rows,rate,expected", [(500, 0.12, 60), (12_345, 0.031, 383)])
def test_flat_rate_curve_is_exact_over_the_table(rows, rate, expected):
    tables = generate_from_schema(from_dict_schema(_flag_schema(rows, flat_rate_curve=rate), seed=42))
    assert int(tables["users"]["flag"].sum()) == expected

def test_grouped_exact_incidence_is_exact_per_group_over_the_table(): ...
    # group_by arm, rates {a: 0.15, b: 0.55}, 25_000 rows, batch_size=1_000:
    # each group's true count == round(group_size * rate)
```

`_flag_schema` builds `users` with a `signup_date` date column over 2024 and a boolean `flag`.

- [ ] **Step 2: Run and see them fail** — `pytest tests/test_exact_rates.py -v`; expect the 500-row flat curve to give 61 and the multi-batch cases to miss.

- [ ] **Step 3: Implement largest-remainder allocation.** A documented `round_half_up` helper fixes the table total. Batch sizes are known before generation, so the per-batch shares are allocated up front by largest remainder; within a batch, that share is split across months the same way. Document the tie rule in `_apply_exact_incidence`'s docstring. Add a test that each batch's count is within one of `rate × batch_rows`, and a determinism test on the fingerprint.

- [ ] **Step 4: Run and see them pass** — the new file, then `pytest tests -k "rate_curve or exact_incidence or conformance" -q` → PASS

- [ ] **Step 5: Add the Output changes entry** to `CHANGELOG.md` under the unreleased heading: flat rate curves and `exact_incidence` are exact over the whole table; affected: any schema declaring either.

- [ ] **Step 6: Commit** `git commit -m "Make flat rates exact over the whole table"`

---

### Task 2b: Measure which specs' output changed

**Files:**
- Create: `tools/output_diff.py`
- Modify: `CHANGELOG.md`

**Interfaces:**
- Produces: `python tools/output_diff.py --base <ref>` prints, for every spec in `benchmarks/golden.py`'s set, the conformance suites (`benchmarks/gauntlet.py`, `warren.py`, `ledger.py`, `borough.py`) and every YAML spec under `examples/`, whether `misata.fingerprint(...)["__all__"]` differs between `<ref>` (checked out in a temporary worktree) and the working tree. Exit 0 always; output is a Markdown list.

- [ ] **Step 1:** Write the tool; run `python tools/output_diff.py --base origin/main` after Task 2.
- [ ] **Step 2:** List every changed spec under **Output changes** in `CHANGELOG.md`, with the declaration responsible. If `benchmarks/golden_fingerprints.json` covers a changed spec, regenerate it with its own command and commit the new fingerprints.
- [ ] **Step 3:** Rerun in Task 12 and update the list for later output changes.
- [ ] **Step 4: Commit** `git commit -m "List specs whose output changed"`

---

### Task 3: Claim ledger and the number-coverage rule

**Files:**
- Create: `misata/story_claims.py`
- Modify: `misata/story_parser.py` (`_extract_scale`, `_apply_explicit_counts`, `unhandled_claims` callers, `parse`)
- Test: `tests/test_story_claims.py`

**Interfaces:**
- Consumes: `Claim`, `Interpretation` (Task 1)
- Produces:
  - `class ClaimLedger` with `record(claim: Claim) -> None`, `uncovered_numbers(sentence: str) -> list[tuple[str, tuple[int, int]]]`, `claims() -> tuple[Claim, ...]`
  - `NUMBER_TOKEN: re.Pattern` matching `5k`, `1,000`, `2.5%`, `12 %`, `$50k`, `10x`
  - `StoryParser.interpretation() -> Interpretation` (valid after `parse`; `actual` unset)
  - `StoryParser.parse` keeps its signature and return type; it records claims instead of emitting the old free-text `ConformanceWarning`s for unhandled claims (warnings move to Task 8)

- [ ] **Step 1: Write the failing tests**

```python
def test_counts_are_honoured_claims_with_spans():
    p = StoryParser(); s = "A hospital with 500 patients and 50 doctors"; p.parse(s)
    counts = [c for c in p.interpretation().claims if c.kind == "count"]
    assert {(c.text, c.table, c.stated) for c in counts} == {("500 patients", "patients", 500), ("50 doctors", "doctors", 50)}
    assert all(s[c.span[0]:c.span[1]] == c.text for c in counts)

def test_unrecognised_rate_is_reported_with_its_span():
    p = StoryParser(); s = "SaaS startup with 500 users and 7% refund rate"; p.parse(s)
    [c] = p.interpretation().not_honored
    assert c.kind == "unrecognized" and s[c.span[0]:c.span[1]].startswith("7%")

@pytest.mark.parametrize("sentence", ["A SaaS company with 5k users", "A SaaS company with 1,000 customers",
                                      "A fintech with 2.5% fraud", "A SaaS company with 12 % churn"])
def test_every_number_is_covered(sentence):
    p = StoryParser(); p.parse(sentence)
    assert p._ledger.uncovered_numbers(sentence) == []

def test_a_year_is_a_period_claim():
    p = StoryParser(); p.parse("A SaaS company with 500 users in 2024")
    assert any(c.kind == "period" and c.text == "2024" for c in p.interpretation().claims)
```

- [ ] **Step 2: Run and see them fail** — `pytest tests/test_story_claims.py -v`

- [ ] **Step 3: Implement.** Each extractor that consumes a number records a `Claim` with its regex match span. After all extractors run, every `NUMBER_TOKEN` match not inside a recorded span becomes `Claim(kind="unrecognized", status="not_honored", reason=...)`, spanning the token through the end of its clause (up to the next `,`, `;`, `.` or "and"). `unhandled_claims` and `_unsupported_declaration_mentions` keep their public behaviour but feed the ledger. `detection_report()` keeps working and lists not-honoured claims in `warnings`.

- [ ] **Step 4: Run** the new file plus `pytest tests/test_story_parser.py tests/test_story_value_parsing.py -q` → PASS

- [ ] **Step 5: Commit** `git commit -m "Record every sentence claim with its span"`

---

### Task 4: Flat sentence rates are exact; per-period rates and conflicts are refused

**Files:**
- Modify: `misata/story_parser.py` (`_extract_rate_curves`, `_build_saas_schema` churn wiring, `TEMPORAL_PATTERNS` handling)
- Test: `tests/test_story_claims.py`

**Interfaces:**
- Consumes: `ClaimLedger` (Task 3), table-exact `exact_incidence` (Task 2)
- Produces: flat rate claims set `exact_incidence = {"mode": "exact", "rate": r}` on the target boolean column (for a categorical target, `exact_incidence` is not applicable, so a flat `RateCurve` remains, now exact by Task 2); no flat `RateCurve` is emitted for a boolean target. Claim `declaration` reads e.g. `users.churned exact_incidence rate=0.12`.

- [ ] **Step 1: Write the failing tests**

```python
def test_twelve_percent_churn_is_exactly_sixty_of_five_hundred():
    t = misata.generate("SaaS startup with 500 users, monthly subscriptions, and 12% churn", seed=42)
    assert int(t["users"]["churned"].sum()) == 60

def test_flat_churn_uses_exact_incidence_not_a_rate_curve():
    schema = StoryParser().parse("A SaaS company with 500 users and 12% churn")
    col = next(c for c in schema.get_columns("users") if c.name == "churned")
    assert col.distribution_params["exact_incidence"] == {"mode": "exact", "rate": 0.12}
    assert not [rc for rc in schema.rate_curves if rc.column == "churned"]

@pytest.mark.parametrize("phrase", ["20% monthly churn", "20% churn per month", "churn of 5% a week"])
def test_per_period_rate_is_refused_not_misread(phrase):
    p = StoryParser(); p.parse(f"A SaaS company with 5k users and {phrase}")
    [c] = p.interpretation().not_honored
    assert c.kind == "rate" and "per-period" in c.reason
    col = next(c for c in p._last_schema.get_columns("users") if c.name == "churned")
    assert "exact_incidence" not in col.distribution_params

def test_conflicting_rates_are_refused():
    p = StoryParser(); p.parse("A SaaS company with 500 users, 12% churn, and churn of 15%")
    assert {c.stated for c in p.interpretation().not_honored} == {0.12, 0.15}

def test_period_anchored_rate_stays_a_rate_curve():
    schema = StoryParser().parse("A fintech with 2000 customers and 3% fraud in Q1 rising to 8% by Q4")
    assert any(rc.column == "is_fraud" and rc.interpolate for rc in schema.rate_curves)
```

- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Implement.** Detect a period-unit qualifier (`monthly|weekly|daily|quarterly|annual|yearly|per (day|week|month|quarter|year)|a (day|week|month|year)|each (…)`) within the rate's clause; such a rate records `not_honored` with reason "a per-period rate needs a churn-hazard declaration, which the sentence path cannot express; state an overall rate or declare rate_curves". Remove the Bernoulli-probability wiring of churn in `_build_saas_schema`; the exact claim replaces it.
- [ ] **Step 4: Run and see them pass**, plus `pytest tests/test_story_parser.py -q`.
- [ ] **Step 5: Commit** `git commit -m "Make sentence rates exact and refuse per-period rates"`

---

### Task 5: Stated attributes bind; defaults are listed

**Files:**
- Modify: `misata/story_parser.py` (new `_bind_attributes(story, schema)`, `_collect_defaults(schema)` called from `parse`)
- Test: `tests/test_story_claims.py`

**Interfaces:**
- Produces: attribute claims `Claim(kind="attribute", declaration="subscriptions.billing_cycle = monthly", ...)`. Every recognised choice label anywhere in the sentence is recorded: inside the four-word window before the table noun it binds (`honored`); outside it, `not_honored` with reason starting "unbound"; matching several candidate columns or tables, `not_honored` with reason starting "ambiguous". `Interpretation.defaults` lists every table whose row count was not stated (`rows = N`), every categorical, boolean or distribution-shaped column with no claim on it (`billing_cycle: monthly 35% / annual 65%`), and every unstated date range or time window (`users.signup_date: 2023-01-01 to 2024-12-31`).

- [ ] **Step 1: Write the failing tests**

```python
def test_monthly_subscriptions_are_all_monthly():
    t = misata.generate("SaaS startup with 500 users, monthly subscriptions, and 12% churn", seed=42)
    assert set(t["subscriptions"]["billing_cycle"]) == {"monthly"}

def test_two_named_labels_keep_both():
    p = StoryParser(); s = p.parse("A SaaS company with 500 users and monthly and annual subscriptions")
    col = next(c for c in s.get_columns("subscriptions") if c.name == "billing_cycle")
    assert sorted(col.distribution_params["choices"]) == ["annual", "monthly"]

def test_unmentioned_columns_are_listed_as_defaults():
    p = StoryParser(); p.parse("A SaaS company with 500 users")
    d = {(x.table, x.column) for x in p.interpretation().defaults}
    assert ("subscriptions", "billing_cycle") in d and ("subscriptions", None) in d
    assert ("users", "email") not in d

@pytest.mark.parametrize("sentence", [
    "A SaaS company with 500 users and subscriptions billed monthly",
    "A SaaS company with 500 users and subscriptions that renew monthly",
    "A SaaS company with 500 users and a monthly report",
])
def test_a_label_outside_the_window_is_reported_unbound(sentence):
    p = StoryParser(); s = p.parse(sentence)
    col = next(c for c in s.get_columns("subscriptions") if c.name == "billing_cycle")
    assert len(col.distribution_params["choices"]) == 2
    [c] = [c for c in p.interpretation().not_honored if c.text == "monthly"]
    assert c.kind == "attribute" and c.reason.startswith("unbound")

def test_a_label_matching_two_columns_is_reported_ambiguous():
    # implementer: pick a template where one label is a choice of two columns
    # (grep the domain builders); assert reason starts with "ambiguous"
    ...

def test_unstated_dates_are_listed_as_defaults():
    p = StoryParser(); p.parse("A SaaS company with 500 users")
    assert any(d.table == "users" and d.column == "signup_date" for d in p.interpretation().defaults)
```

- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Implement** `_bind_attributes` (label occurrences outside every window, or matching several columns or tables, are recorded as unbound or ambiguous, never dropped): for each table, find its noun (table name, singular, or `_COUNT_SYNONYMS`) in the sentence; take the up-to-four words before it joined by `and`, `or`, `,`; any word equal to a normalised choice label of a categorical column in that table restricts the column to the named labels, weights renormalised from the template. A column already targeted by a rate claim is skipped.
- [ ] **Step 4: Run and see them pass.**
- [ ] **Step 5: Commit** `git commit -m "Bind stated attributes and list the defaults used"`

---

### Task 6: Subscription status follows churn

**Files:**
- Modify: `misata/story_parser.py` (`_build_saas_schema` status column and churn cascade)
- Test: `tests/test_story_claims.py`

**Interfaces:**
- Produces: in SaaS schemas, a subscription is `cancelled` exactly when its user churned; non-churned users' subscriptions draw from `active`, `paused`, `trialing` (template weights renormalised). The rule appears in `defaults` as `Default("subscriptions", "status", "cancelled exactly when the user churned")`.

- [ ] **Step 1: Write the failing test**

```python
@pytest.mark.parametrize("seed", [1, 42, 7])
def test_cancelled_iff_user_churned(seed):
    t = misata.generate("SaaS startup with 500 users and 12% churn", seed=seed)
    merged = t["subscriptions"].merge(t["users"][["user_id", "churned"]], on="user_id")
    assert ((merged["status"] == "cancelled") == merged["churned"]).all()
```

- [ ] **Step 2: Run and see it fail** (independent 18% cancellations break the equivalence).
- [ ] **Step 3: Implement** by removing `cancelled` from the template's status choices and keeping the churn cascade (`propagate_to={"subscriptions": {"status": "cancelled"}}`); confirm the cascade covers every subscription of a churned user. Grep the other domain builders for a churn flag beside a status holding `cancelled`; apply the same rule wherever both exist, with the same test parametrised over those domains.
- [ ] **Step 4: Run and see it pass.**
- [ ] **Step 5: Commit** `git commit -m "Derive subscription status from churn"`

---

### Task 7: Qualitative and curve claims are reported with their interpretation

**Files:**
- Modify: `misata/story_parser.py` (`_extract_target_month_points`, `_extract_qualitative_month_modifiers`, `_extract_multiplier_growth`, `_extract_quarter_anchors`, named events, growth/crash patterns)
- Test: `tests/test_story_claims.py`

**Interfaces:**
- Produces: stated curve values (`$50k in January`) are `Claim(kind="target")` with declaration `subscriptions.mrr curve month 1 = 50000`; qualitative words are `Claim(kind="qualitative", status="interpreted", declaration="revenue Q4 × 1.15 of baseline")`; multipliers (`10x growth`, `doubled`) are `kind="target"` with the end-to-start ratio as `stated`.

- [ ] **Step 1: Write the failing tests**

```python
def test_strong_q4_flat_q2_is_reported_and_holds():
    t = misata.generate("SaaS revenue: strong Q4, flat Q2", seed=42)
    rep = t.report
    assert {c.text for c in rep.interpreted} >= {"strong Q4", "flat Q2"}
    q = _quarter_totals(t, rep)   # helper: sums the curve's value column by quarter
    assert q[4] > q[3]

def test_stated_month_targets_are_exact():
    t = misata.generate("SaaS mrr $50k in January, doubled by December", seed=42)
    m = _monthly_totals(t, t.report)
    assert m[1] == pytest.approx(50_000, abs=0.01) and m[12] == pytest.approx(100_000, abs=0.01)
```

- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Implement** the claim recording in each extractor listed, with spans.
- [ ] **Step 4: Run and see them pass.**
- [ ] **Step 5: Commit** `git commit -m "Report curve and qualitative claims"`

---

### Task 8: `generate(strict=...)` returns a measured report

**Files:**
- Modify: `misata/__init__.py` (`generate`), `misata/interpretation.py` (`measure`)
- Test: `tests/test_interpretation.py`

**Interfaces:**
- Consumes: `StoryParser.interpretation()` (Tasks 3–7)
- Produces:
  - `measure(interpretation: Interpretation, tables: Mapping[str, pd.DataFrame]) -> Interpretation`: fills `actual` for count, rate, attribute and curve claims from the rows; any claim whose actual differs from stated (counts and rates: different whole-row count than `round(N × rate)`; attributes: a value outside the named labels; curve targets: off by more than 0.01) becomes `not_honored` with the measured value in `reason`.
  - `generate(story, rows=10_000, seed=None, ..., strict: bool = False) -> GenerationResult`; the new parameter is keyword-compatible (appended last).

- [ ] **Step 1: Write the failing tests**

```python
def test_generate_returns_measured_report():
    t = misata.generate("SaaS startup with 500 users, monthly subscriptions, and 12% churn", seed=42)
    churn = next(c for c in t.report.claims if c.column == "churned")
    assert churn.status == "honored" and churn.actual == pytest.approx(0.12)

def test_not_honoured_claim_warns_once_each():
    with pytest.warns(MisataInterpretationWarning) as rec:
        misata.generate("SaaS startup with 500 users and 7% refund rate", seed=1)
    assert sum("7% refund rate" in str(w.message) for w in rec) == 1

def test_strict_raises_before_generating(monkeypatch):
    called = []
    monkeypatch.setattr(misata, "generate_from_schema", lambda *a, **k: called.append(1))
    with pytest.raises(MisataInterpretationError) as e:
        misata.generate("SaaS startup with 500 users and 7% refund rate", strict=True)
    assert not called and "7% refund rate" in str(e.value)

def test_strict_passes_a_clean_sentence():
    assert isinstance(misata.generate("A SaaS company with 500 users and 12% churn", seed=1, strict=True), GenerationResult)

def test_structured_spec_and_quality_retry_paths_return_reports():
    assert misata.generate("Table users with 50 rows", seed=1).report is not None
    assert misata.generate("A SaaS company with 200 users", seed=1, min_quality_score=1).report is not None
```

- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Implement**; in strict mode raise before generation if the parse has not-honoured claims, and after `measure` if measurement finds one.
- [ ] **Step 4: Run** `pytest tests/test_interpretation.py tests/test_story_parser.py -q` → PASS
- [ ] **Step 5: Commit** `git commit -m "Return a measured interpretation from generate"`

---

### Task 9: CLI and MCP show the interpretation

**Files:**
- Modify: `misata/cli.py` (`generate` story branch), `misata/mcp/server.py` (`preview_story`, `generate_dataset`)
- Test: `tests/test_cli_interpretation.py`, extend the MCP server tests that cover `preview_story`/`generate_dataset`

**Interfaces:**
- Produces: `misata generate --story S` prints `Interpretation.summary()` before writing; with `--json`, `data.interpretation == Interpretation.to_dict()` and the envelope validates against `misata/_schemas/cli-envelope.schema.json`; `--strict` flag maps to `strict=True` and exits with the code chosen in Step 0, with each not-honoured claim in `conflicts` (`kind="interpretation"`, `where`=located text, `declarations=[claim text]`, `arithmetic`=reason, `remedy`). MCP responses gain an `interpretation` key.

- [ ] **Step 0: Choose the exit code.** Read `misata/_schemas/cli-envelope.schema.json` (`code`: 0 ok, 1 failed, 2 usage, 3 infeasible) and the `EXIT_*` constants imported by `misata/cli.py` (including `EXIT_REFUSED`) with their call sites. Pick the code whose documented meaning fits "the sentence states something that cannot hold" (expected: 3, `infeasible`, unless a constant already documents a closer meaning) and record the reason in `docs/cli.md`.
- [ ] **Step 1: Write the failing tests** with `click.testing.CliRunner`: text output contains "Declared from the sentence"; `--json` envelope validates with `jsonschema` and has `data.interpretation.claims`; `--strict` on the refund sentence exits with the chosen code and one conflict. MCP: `preview_story("SaaS startup with 500 users and 7% refund rate")["interpretation"]["claims"]` has a `not_honored` entry.
- [ ] **Step 2: Run and see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run and see them pass**, plus `pytest tests -k "cli or mcp" -q`.
- [ ] **Step 5: Commit** `git commit -m "Show the interpretation in the CLI and MCP tools"`

---

### Task 10: Every documented sentence is tested

**Files:**
- Create: `tests/story_examples.py`, `tests/test_documented_sentences.py`
- Modify: the README, PYPI, QUICKSTART and docs pages whose sentences cannot be honoured

**Interfaces:**
- Consumes: `generate(..., strict=False)` and its report (Task 8)
- Produces:
  - `documented_sentences() -> dict[str, list[str]]`: every literal first argument of `misata.generate(` and every `--story "..."` in `README.md`, `PYPI.md`, `QUICKSTART.md`, `docs/**/*.md`, mapped to the files citing it
  - `EXAMPLES: dict[str, Expect]` where `@dataclass class Expect: counts: dict[str, int] = {}; rates: dict[tuple[str, str], float] = {}; attributes: dict[tuple[str, str], set[str]] = {}; directions: list[tuple[str, str, str]] = []` (`("Q4", ">", "Q3")`); an empty `Expect()` asserts only that nothing is `not_honored`

- [ ] **Step 1: Write the registry test first**: `test_every_documented_sentence_is_registered` fails listing the unregistered sentences (about 99 today). Then `test_documented_sentence[...]` parametrised over `EXAMPLES`: generate with `seed=42`, assert `report.not_honored == ()`, every count equals the table's rows, every rate equals the measured `round(N × rate) / N`, every attribute's values are within the set, every direction holds over the curve's period totals.
- [ ] **Step 2: Run and see them fail**; record which sentences report not-honoured claims.
- [ ] **Step 3: Fill the registry** from each sentence's stated numbers and attributes. For each sentence that cannot be honoured (e.g. "20% monthly churn"), rewrite it in every doc that cites it to an honourable form ("20% churn"), or remove it, keeping the surrounding prose true. List each rewrite in the PR description.
- [ ] **Step 4: Run** `pytest tests/test_documented_sentences.py -q` → PASS. Mark the parametrised generation test `@pytest.mark.slow` only if the file takes over 120 s, and add it to the CI job that runs slow tests.
- [ ] **Step 5: Commit** `git commit -m "Test every documented sentence"` (docs rewrites in a separate `git commit -m "Rewrite documented sentences Misata cannot honour"`)

---

### Task 11: Policy and reference docs

**Files:**
- Modify: `STABILITY.md`, `docs/stability.md`, `CHANGELOG.md`, `LIMITATIONS.md`, `docs/limitations.md`, `AGENTS.md` (sentence row), `docs/generation/` index
- Create: `docs/generation/interpretation.md`

- [ ] **Step 1:** STABILITY.md (and its docs mirror): a "Sentences" section stating that a sentence's recognised counts, rates and attributes are guarantees, the report lists everything else, and `strict` defaults to `True` from 1.0 (until then `False`, with `MisataInterpretationWarning`). Add it to the pre-1.0 checklist.
- [ ] **Step 2:** CHANGELOG unreleased: **Added** (`GenerationResult.report`, `strict`, the warning and error classes, CLI `--strict` and its exit code); **Changed** (`MisataInterpretationWarning` is a sibling of `ConformanceWarning` under `MisataWarning`; a filter on `ConformanceWarning` does not catch it); **Output changes** (exact sentence rates, bound attributes, SaaS status from churn, table-exact flat rates with round-half-up, plus Task 2b's spec list).
- [ ] **Step 2b:** LIMITATIONS.md (and its docs mirror): per-period churn ("20% monthly churn") is unsupported on the sentence path and refused with an explanation; declare `rate_curves` or state an overall rate instead.
- [ ] **Step 3:** `docs/generation/interpretation.md`: what the report contains, the three sections with the README sentence's real output pasted from a run, strict mode, and how to fix a not-honoured claim by moving to a dict or YAML schema.
- [ ] **Step 4:** `mkdocs build --strict` passes (if mkdocs is installed in the dev extra; otherwise state that it was not run).
- [ ] **Step 5: Commit** `git commit -m "Document sentence interpretation and strict mode"`

---

### Task 12: Verification before completion

- [ ] Rerun `python tools/output_diff.py --base origin/main` and update the CHANGELOG list.
- [ ] Run and show output: `pytest tests -q`, `python -m ruff check misata tests`, `python -m mypy misata`, `python tools/quality.py --check`, `python -m build`.
- [ ] Run the README one-liner and paste `print(result)` into the PR description.
- [ ] Request the code review pass, fix findings, open the PR from `claude/ws1-exact-sentences`. Do not merge.
