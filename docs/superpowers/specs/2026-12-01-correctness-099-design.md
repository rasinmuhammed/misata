# 0.9.9 correctness wave

## Intent

0.9.9 is the release for fixes, realism and value. Every open issue that gives wrong or
surprising rows is either fixed or has its limit documented before the tag. The rule the
fixes serve is the one Misata promises: a declaration is honoured or refused, never
silently replaced.

## Findings (verified on claude/ws4-spec 63a0538)

Each issue was reproduced with a seeded script; root causes are named by file.

| # | Status | Root cause | Batch |
|---|---|---|---|
| 13 | reproduces (SaaS only of 18 templates) | `attestation._row_rule_invariants` ignores a cascade's `propagate_to` value | A |
| 14 | reproduces | `simulator/_core.py` re-runs formulas after constraints; `composition.PASS_ORDER` misstates it | A |
| 15 | partly: warns, then falls back to a random range with children before the parent | `simulator/temporal._gap_days` calls `integers(lo, hi)` with lo == hi | A |
| 18 | reproduces: 1,050 rows for 1,000, duplicate keys, attest FAILED | `noise.py` appends whole-row copies after context is recorded | A |
| 19 tip | reproduces: tip == subtotal on every row | `rollups._TOTAL_COL_RE` treats every `*_amount` as a line-item total | B |
| 17 | reproduces: no ID matches its pattern; 73% of names fit no culture | name-based `uuid` guess wins over `pattern`; name repair skips unknown names | B |
| 20 | reproduces: 506 of 3,000 gaps off by one | the time grid's carry never moves `after_column` date followers | C |
| 19 tenure | fixed through `generate()`; wall-clock fallbacks remain elsewhere | `floats.py`, `temporal.py`, `fact_engine.py`, `presets.py` read today's date | C |
| 27 | reproduces: 46 `*_at` columns declared `date` | template builders; the parser retypes them | C |
| 29, 30, 34 | reproduce; 15 of 18 domain pages name absent columns | CLI loaders and exit codes, a stale example, docs | F |
| 31 | reproduces on pandas 3.1, 11 sites; numpy generic-unit `NaT` also warns | engine call sites | E |
| 23 | reproduces: 14 of 200 seeds leave a coverable parent uncovered | greedy head-of-queue assignment in `simulator/foreign_keys.py` | D |
| 16 | reproduces: three batch sizes, three fingerprints | column streams are keyed by batch start | D |
| 26 | feature | the generator keeps every ancestor column | D |
| 33, 35 (eligibility) | reproduce | small lodging grammar; payroll relationship has no `parent_time` or `min_children` | G |
| 21, 22, 25, 35 (cadence) | features | periodic children, LOS-scaled charges, ledger declines | H |

Related defects found on the way, fixed in the batch that owns the code: `pattern` ignored
on every `*_id` text column; `subtotal` summing `unit_price` without `quantity`;
`--db-batch-size` changing CSV output; the `ml` preset emitting duplicate keys;
`load_schema` refusing `__seed__`; `tax_withheld` holding a rate; the diversity message
rounding 4.15 down to "4x"; `tools/output_diff.py` not covering the sentence templates or
the `.py` examples.

## Decisions

Taken by the controller under the standing instruction to do what is best for the
project. Each is a 0.9.9 output change listed in the CHANGELOG.

- **#14: refuse.** A `when_then` that sets, nulls or un-nulls a column with a formula is a
  conflict reported by `explain` and refused at generation, with the remedy of writing the
  condition into the formula with `where(...)`. Inequalities on formula columns stay legal.
  *Cost if wrong:* schemas that relied on the formula winning now fail with a named remedy.
- **#15: `min == max` means exactly that gap; `min > max` is refused; `relative_to` becomes
  inclusive like `after_column`.** One rule for both, stated in `spec/README.md`. Moves the
  healthcare and pharma template goldens. *Cost if wrong:* those templates' dates shift by
  at most one day at the upper bound.
- **#16: generate in a fixed internal chunk of 10,000 rows and re-slice to the requested
  batch size.** Output is byte-identical at the default size and identical across every
  batch size. Row-addressed streams would change every spec and the realism benchmark for
  no user-visible gain. *Cost if wrong:* memory per chunk is fixed rather than following a
  smaller `batch_size`; a smaller internal chunk can be chosen later as a format change.
- **#18: `duplicate_rate` means near-duplicate rows under fresh keys, at the declared row
  count.** It is implemented on the existing `Duplicates` declaration: duplicated rows
  overwrite others, unique columns stay unique, children are untouched. *Cost if wrong:*
  users who wanted literal key collisions to test deduplication lose them; they can still
  declare them with a degradation.
- **#16, #23, #26 land without output change** wherever the current behaviour already
  succeeds, proven by `output_diff` and the template goldens.
- **Batch H is out of 0.9.9's fix scope.** #21, #22, #25 and the cadence half of #35 are new
  declaration families. Their limits stay documented in `LIMITATIONS.md` and the issues stay
  open for design after the correctness batches land.

## Order

E → A → B → C → F → D → G. One branch, `claude/correctness-099`, stacked on
`claude/ws4-spec`; one commit series per batch; one PR.

## Proof

- **First commit:** `tools/output_diff.py` fingerprints the 18 sentence templates and the
  `.py` examples, so template changes become visible.
- **Every batch:** a failing test first, then:
  - `output_diff` with each changed spec listed and explained;
  - `snapshot_goldens --check`, regenerated only for intended changes, each named in the
    CHANGELOG under Output changes;
  - the four conformance suites;
  - the quality ratchet and mypy ≤ 29.
- **#13:** attest over all 18 template sentences at seeds 42 and 7 becomes a test.
- **Final:** the full suite under `-W error::DeprecationWarning` for the engine's own
  warnings.

## Anti-goals

- Widening a declared domain to make a certificate pass.
- Changing thresholds to make a realism check pass.
- Any output change not named in the CHANGELOG.
