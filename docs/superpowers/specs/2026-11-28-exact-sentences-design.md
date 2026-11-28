# Exact sentences: design

Workstream 1 of the trust programme. Status: decisions fixed by the
maintainer on 2026-11-28; this document records them for the plan.

## Intent

`misata.generate("SaaS startup with 500 users, monthly subscriptions, and
12% churn", seed=42)` is the first thing most people run. Today it returns
61 churned users of 500 (12.2%) and 382 of 600 subscriptions billed
annually. A tool whose pitch is "known, verifiable answers" cannot get its
own one-liner approximately right. After this work, a sentence is either
honoured exactly or the caller is told, with the words located, what was
not honoured and why.

## Verified causes

| Symptom | Cause |
|---|---|
| 61 of 500 churned | "12% churn" becomes both a Bernoulli probability on `users.churned` and a flat `RateCurve` (`period: all`). `_enforce_rate_curve` rounds each month separately (`simulator.py`, `round(n_period × rate)`), so twelve rounding errors accumulate. |
| 382 of 600 annual | "monthly" is never parsed; the SaaS template's fixed 35/65 monthly/annual split applies. |
| 151 cancelled subscriptions vs 61 churned users | The template's `status` column draws `cancelled` at 18% independently, then a churn cascade adds more. |
| "7% refund rate" has no effect and no warning | `unhandled_claims` excuses fragments heuristically; this one slips through. |
| "20% monthly churn" yields 20% overall churn | The rate regex ignores the period qualifier. |
| `exact_incidence` exact only per 10,000-row batch | The pass runs per batch with `round`; its docstring says `floor`. |

## Decisions (maintainer)

1. **Exact where Misata can.** Recognised rates and counts are made exact.
   Flat sentence rates route to `exact_incidence` (`mode: exact`). The
   change is announced under **Output changes** in the changelog.
2. **Never silent where it cannot.** Numbers Misata cannot honour or does
   not recognise produce a report entry and a `MisataInterpretationWarning`.
   `generate(strict=True)` raises with a located explanation. STABILITY.md
   records that the default becomes `strict=True` at 1.0.
3. **Qualitative claims are reported**, with how each was interpreted;
   tests assert the direction holds (Q4 above Q3), not a value.
4. **Misreads are bugs.** "20% monthly churn" is modelled per month or
   rejected with an explanation, never read as overall churn.
5. **Stated attributes bind.** "monthly subscriptions" makes
   `billing_cycle` monthly. Template defaults apply only to what the
   sentence did not mention, and the report lists every default used.
6. **Cross-table consistency.** Subscription status derives from declared
   churn; the template's independent random cancellation goes.
7. **Return type stays a mapping.** `generate()` returns a `dict` subclass
   with the report on `result.report` and a readable `__str__`.
8. **Every documented sentence is tested.** README, PYPI, QUICKSTART and
   docs examples each get a test; any that cannot be honoured is rewritten
   or removed.

### Amendments (maintainer, plan review)

9. **Nothing recognised goes unaccounted for.** The four-word window
   decides what binds, but every recognised choice label anywhere in the
   sentence enters the claim ledger. A label outside the window, or one
   matching more than one candidate column or table, is `not_honored`
   with reason "unbound" or "ambiguous", and an error under `strict=True`.
10. **Warning hierarchy.** `MisataInterpretationWarning` subclasses
    `MisataWarning`, the existing base. `ConformanceWarning` and it are
    siblings. The changelog says so.
11. **Defaults cover time.** The defaults list includes unstated date
    ranges and time windows.
12. **Rounding.** Ties round half up (`floor(x + 0.5)`), documented. An
    exact total split across months or batches is allocated by largest
    remainder, so the table total is exact and every part is within one row
    of its quota. Tests assert `count == round_half_up(rate × rows)`.
13. **Output changes are measured.** After the engine change, every
    conformance and example spec is fingerprinted on `main` and on the
    branch; every spec whose fingerprint changed is listed under Output
    changes.
14. **Exit code.** `--strict` uses an exit code chosen after checking the
    envelope schema and `cli.py` for existing meanings, and the choice is
    documented.
15. **Per-period churn** is refused (approved). LIMITATIONS.md gets an
    entry; docs using the phrase are rewritten to say something true.
16. **Review gate.** Every task review checks the design doc, determinism
    (same seed gives the same fingerprint), and that no comment or
    docstring refers to defects or to this workstream.

## Approaches considered

- **A. Patch each extractor in place** and keep `unhandled_claims` as the
  safety net. Smallest diff, but "never silent" stays a heuristic: any
  phrasing the heuristic excuses is still dropped.
- **B. Claim ledger with a coverage rule (chosen).** Every extractor
  records the span of sentence text it consumed and the declaration it
  produced. After parsing, any number token not covered by a recorded span
  becomes an `unrecognized` claim. "Never silent" becomes a property of
  the ledger, not of each regex. After generation, each claim is checked
  against the rows, so `honored` is evidence, not intent.
- **C. Replace the rule parser with a grammar.** Most robust long-term,
  far beyond this workstream, and it would change every template's output.

B was chosen because it gives the guarantee structurally while keeping
templates and their output stable except where a claim was being violated.

## Design

### Report model (`misata/interpretation.py`)

- `Claim`: the sentence words and their character span, a `kind`
  (`count`, `rate`, `target`, `attribute`, `qualitative`, `period`, `unrecognized`),
  a `status` (`honored`, `interpreted`, `not_honored`), the declaration it
  produced (rendered as text), its target table and column, the stated
  value, the actual value measured from the rows, and a reason.
- `Default`: a template choice the sentence did not override (table row
  counts not stated; categorical, boolean and distribution-shaped columns;
  date ranges and time windows).
  Identifier, key, name, email and other structural text columns are not
  listed: they carry no business claim.
- `Interpretation`: the sentence, claims, defaults; `summary()` renders
  three sections (declared from the sentence, assumed, not honoured) with a
  caret line under each located claim; `to_dict()` for JSON surfaces.
- `GenerationResult(dict)`: tables plus `.report`; `__str__` prints the
  summary and a one-line-per-table shape listing. Pickles and copies keep
  the report.

### Engine exactness

- `exact_incidence` and flat (`period: all`) rate curves hit
  `round_half_up(N × rate)` over the whole table. The total is split across
  batches, and within a batch across months, by largest remainder, so each
  part is within one row of its share. Per-period rate anchors keep per-period rounding.
- When `N × rate` is not whole, the claim is honoured at the nearest whole
  row and the report gives the realised rate.

### Parser

- Flat sentence rates write `exact_incidence` on the target column and no
  flat `RateCurve`. Period anchors and rising/falling ranges stay rate
  curves.
- A rate qualified by a period unit ("monthly", "per month", "a week",
  "annual" next to the rate) is a per-period hazard. No declaration models
  a per-period hazard today, so it is `not_honored` with that reason; the
  docs examples that use it are rewritten.
- Attributes: a choice label of a categorical column (normalised, e.g.
  `monthly`) appearing in the words that modify that table's noun
  ("monthly subscriptions", "auto and home policies") restricts the column
  to the named labels. Every other occurrence of a recognised label is
  recorded as `not_honored` ("unbound" outside the window, "ambiguous"
  when it matches several columns or tables). Several named labels keep their template weights,
  renormalised.
- Two claims on the same target with different values are a conflict:
  `not_honored`, and strict mode raises.
- The warning for a not-honoured claim is `MisataInterpretationWarning`,
  a sibling of `ConformanceWarning` under `MisataWarning`.

### SaaS consistency

`subscriptions.status` draws only from non-cancelled states for users who
did not churn; every subscription of a churned user is `cancelled`. The
report states this rule as a derived default.

### Surfaces

- `misata.generate(..., strict=False)` returns `GenerationResult`; emits one
  `MisataInterpretationWarning` per not-honoured claim; with `strict=True`
  raises `MisataInterpretationError` (carrying `.interpretation`) before
  generating when the parse already shows a not-honoured claim, and after
  generating when verification finds one.
- `misata generate --story` prints the summary; `--json` puts
  `interpretation` in the envelope's `data`; `--strict` fails with a
  documented exit code chosen against the existing ones.
- MCP `preview_story` and `generate_dataset` include `interpretation`.

## Goals, non-goals, anti-goals

- Goal: every documented sentence is honoured exactly or reports what it
  could not honour, and a test proves which.
- Non-goal: new declaration types (a churn hazard model), a new parser, or
  changes to `generate_from_schema` dict/YAML semantics beyond the rounding
  fix.
- Anti-goal: a report that claims `honored` without measuring the rows.

## Left to the builder

Internal helper names, how the ledger threads through the domain builders,
and the exact wording of reasons, within the plan's interfaces.
