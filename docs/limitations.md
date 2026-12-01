---
title: "Limitations, Where Misata Is Expected to Fail"
description: "Every known boundary of the Misata library, found by adversarial testing: rounding of declared rates, US-leaning priors, grammar-generated text, memory limits of streaming and what reproducibility covers."
---

<!-- Mirrors LIMITATIONS.md at the repository root. Edit both together. -->

# Where Misata is expected to fail

This page lists the boundaries of the library as they actually are, found by
adversarial testing of our own output. Every guarantee Misata makes is
machine-checkable (certificates, audits, tests); everything on this page is
what those checks do not cover, or cover only partially. If a claim elsewhere
in the docs seems to contradict this page, this page wins and the docs have a
bug worth reporting.

## Values and vocabulary

- **City to state is exact only for the 58 cities with embedded geodata.**
  Amsterdam always gets North Holland. A generated city outside that set gets a
  state that is correct for its country but may not be correct for that city
  (Toulouse can appear in Ile-de-France). Countries outside the 14 with
  state/format pools fall back to generic values.
- **Priors are name-routed and English-first.** A column named `rating` gets a
  J-shaped distribution; a column named `bewertung` does not. Recognition is by
  exact and suffix name match, deliberately conservative: a name the router
  does not recognise gets a generic distribution, not a guessed one.
- **Priors are US-flavoured where currency or culture matters.** Salary shapes
  center on US dollar magnitudes, price endings follow US retail conventions.
  Locale packs adjust names, phones, and formats, not economic distributions.
- **Free text is grammar-generated, not written.** It agrees with its row:
  reviews follow their rating and name their product, ticket subjects,
  descriptions and resolutions describe one issue, a clinical note keeps one
  case (complaint, findings, diagnosis, medicine and advice agree), a blog
  post stays on one topic, feedback talks about one product's features. It
  does not repeat itself: every kind passes the exact-duplicate, skeleton and
  near-copy checks. On vocabulary, measured by `realism_report` at 2,000 rows
  (real text compresses under 3x under gzip; the check warns above 4x):
  every kind passes except chief complaints, which compress about 4.2x. They
  are seven-word triage fragments, and real triage text is at least as
  repetitive, so there is no real reference to calibrate that kind against.
  Several kinds pass with little margin (3.9-4.0x): product descriptions,
  delivery instructions, discharge instructions, churn reasons and bios. A reader skimming rows will not notice; a
  classifier trained on word n-grams still could. Closing the rest needs
  larger phrase banks or a language model in the data path; Misata keeps
  generation deterministic, seedable and offline instead.
- **Fictional entities are the point, not a bug.** Company names, people, and
  products do not exist. Anything needing real-world facts in the values
  (actual ticker prices, real addresses) is out of scope by design.

## Values and vocabulary (capsule price bands)

- **Price bands need the category generated first.** A capsule's price band
  draws from the row's category value, so the category column must precede
  the price column in the schema's column order. When it does not, the band
  quietly does not apply and the price falls back to its usual priors; the
  audit detector will then flag any out-of-band rows, so the defect is loud
  in the report even though generation gave no warning.
- **The band detector only knows declared bands.** `price_band_violation`
  fires solely when a capsule with `price_bands` is attached (via
  `realism.capsule_file` or the bundled registry). Without a capsule, a $500
  jar of honey is not a defect the audit can name, because nothing in the
  schema says what honey costs.

## Statistics

- **Declared rates are subject to integer rounding.** A 2% rate over 4,824
  rows cannot be exactly 2.00% (96 flagged rows gives 1.99%, 97 gives 2.01%).
  Evalpacks drop such questions rather than ship them; plain generation gets
  the closest achievable count. Anchor-month feasibility can be planned (see
  the docs), interpolated months usually cannot.
- **Aggregate targets take precedence over declared per-row bounds.** A period
  target that is infeasible under the column's min/max (`min * rows > target`)
  is met by violating the bound, by design: the total is the declaration a
  dashboard checks. Generation emits a `ConformanceWarning` naming the period,
  the bound and the total it would need, and the conformance preview shows the
  same conflict before anything is generated.
- **Row-count clamps change the row size, not the totals.** When a period
  target needs more rows than `max_transactions_per_period` allows (or fewer
  than the minimum), the row count is held to the bound and each row grows or
  shrinks to keep the total exact. Every aggregate check still passes while
  the per-row mean leaves `avg_transaction_value`. Generation emits a
  `ConformanceWarning` naming the periods and the mean they ended up with.
  `warnings.simplefilter("error", misata.MisataWarning)` turns this and every
  other Misata warning into an error, which is the setting to use in CI.
- **Group shares need enough rows per bucket.** A `group_shares` declaration
  places at least one row in every positive-share group, so a curve period
  with fewer rows than groups cannot host the split. Such a bucket is skipped
  with a warning and keeps its generated values; the period total still holds,
  the shares inside that period do not. Tiny shares also inherit integer
  effects: 1% of a 40-row month is one row carrying the whole 1% target.
- **No learned correlation structure.** Misata does not fit a copula or a
  neural model to real data. Correlations exist only when declared, inferred
  from the well-known name pairs `smart_correlations` covers, or implied by a
  mechanism (a review score driving its text). Subtle real-world dependence
  (weather and sales, say) will be absent unless you declare it.

## Cross-table stories

- **SCD2 and stock-flow trajectories are generated, not declared.** The
  invariants are exact (versions tile, ledgers chain), but the particular
  version counts, change dates, and stock movements come from seeded draws.
  Evalpacks therefore ship no questions from these identities: their answers
  would be measured from data rather than derived from a declaration, which
  the answer-key-first construction forbids.
- **Segmented waterfalls partition rows, they do not follow row counts you
  chose.** Each tenant's row share follows its declared gross movement, so a
  tiny tenant on a big table still gets few rows. Declare more rows if every
  tenant needs a dense history.
- **Payments are deliberately not forced to equal order totals.** Partial
  payments and installments are real, so `payment.amount == order.total` is
  not enforced or checked. If your story needs exact settlement, declare it.
- **A cancelled order can carry a payment.** Refund flows make this valid, so
  it is not "fixed". Ship dates and tracking numbers are gated on status;
  payments are not.
- **Sibling share columns are detected, never repaired.** Columns like
  `pct_cash`/`pct_card`/`pct_online` that fail to sum to a whole are flagged by
  `story_audit` as advisory findings. Forcing normalisation would corrupt
  columns that were never partitions of the same whole, so we refuse to guess.
- **A self-referencing hierarchy grows within each 10,000-row chunk.** A
  row's parent is an earlier row of its own chunk, so a table over 10,000 rows
  holds a forest per chunk: under `partition_by` or a shared `parent_time`
  and `child_time`, each chunk's first row of each partition starts a tree;
  otherwise a chunk's first row may hang under a row of an earlier chunk. The
  forest is acyclic either way, but a tree never spans more than one chunk.
- **`story_audit` checks the rules it has.** It is a catalog of named
  invariants grown from real failures, not a semantic understanding of your
  domain. Data can pass the audit and still be wrong in ways no rule covers.
  A clean audit means "no known defect class present", nothing stronger.

## Intervals and bounds

- **`no_overlap` moves intervals forward; it never shortens or reassigns
  them.** An entity with more interval time than its day holds is laid end to
  end and runs past the day, a time grid's hours or the column's declared
  window. The audit and the certificate report it. Declare durations and
  counts that fit the entity's day.
- **`capacity` moves rows between resources, never in time.** It picks
  uniformly among the allowed resources with room, not the nearest or the most
  similar, and a row with no allowed resource free keeps its own and overfills
  it, with a warning.
- **Containment draws a moment uniformly inside the parent's span.** It honours
  the child column's minute grid but not the grid's hours window, and
  `parent_end` needs `child_time` on the child itself (the `child_time_table`
  form is only a lower bound).
- **A contained time stays inside its declared window, not always inside its
  parent's span.** A row whose parent span does not meet the window of its
  time (or of the time it follows by a fixed gap) keeps its time, with a
  warning that counts the rows, and the certificate's containment check fails
  on them. Windows that can never meet a parent span are refused before
  generation; overlapping ones are only partly covered when some parents'
  spans fall outside the window.
- **A bound keeps outcome curves and group shares on its column, nothing
  else.** The amount `lte_parent` or `sum_lte_parent` removes moves within the
  curve period and share group. A waterfall, joint distribution or roll-up
  declared over the same column is not consulted.
- **A stock flow's movements scale with its opening level.** With `opening`
  declared, a SKU that opens at 0 receives and ships a unit or two per period;
  the ledger still chains exactly.
- **A posted ledger's periods and a fee's days are UTC days.** Each posting
  is placed in its day or month, and counted against a fee's `max_per_day`, by
  its UTC time; a naive timestamp is read as UTC. A timezone-aware local time
  late in the evening can land on the next UTC day, so its daily balance and
  fee cap are the next day's.
- **A posted ledger's tables have as many rows as the postings call for.** The
  ledger's declared row count and the fee table's are not used; `misata
  explain` reports them as posted from sources and `misata lint` notes a
  declared count.
- **A posted ledger never declines a debit.** Postings are drawn before the
  ledger runs, so a debit that takes an account below its floor still posts;
  without `allow_negative` the ledger warns of such rows rather than declining
  them, and the attestation fails them. An account that may not overdraw (a
  savings account) can end below zero, and is kept rare only by its amounts
  and opening balance. Only accounts matching the fee's `entity_where` are
  charged a fee for it.
- **A posted ledger's rows run from each entity's first posting to its last.**
  An account's statements stop at the month of its last posting, not at the
  end of the data, so a quiet account has no statements for the months after
  it went quiet.
- **A posted ledger table holds only its six columns.** Entity, period,
  opening, received, shipped and closing are derived from the postings; any
  other column on the ledger table is refused (`stock_flow_extra_columns`).
  Keep descriptive columns on the entity table.

## Sentences

- **A rate per period is refused, not approximated.** "20% monthly churn" or
  "churn of 5% a week" is a hazard, and no declaration on the sentence path
  models one, so it is reported as not honoured and the column keeps its
  template distribution. It is never read as an overall rate. State an overall
  rate ("12% churn"), or declare `rate_curves` in a dict or YAML schema.
- **A count per label is refused.** "300 monthly and 200 annual subscriptions"
  needs an exact category split, which a sentence cannot express. A count
  before one label ("300 monthly subscriptions") and a count before a list
  ("500 free and premium users") size the table; the split itself belongs in a
  schema.
- **A label list that mixes values with other words binds nothing.** "motor
  and home policies" on a column whose values are auto, home and life leaves
  the column on its template distribution, and each member is reported. The
  same holds for a list with an ambiguous member. Labels bind only within four
  words before a table's noun; a label elsewhere is reported as unbound. A
  percentage before a label is a share of it ("30% premium players"), and a
  label describing the business ("a mobile game") binds no column.
- **A growth percentage of 100% or less is not applied.** "MRR grows 50%"
  may be per period or overall, so it is reported as not honoured; state the
  start and end values or a multiplier ("grows 1.5x"). A multiplier between
  two periods ("Q4 revenue is double Q3") is reported the same way.
- **A trend phrase needs a curve to act on.** "Churn spikes in Q3", "summer
  slump" or "doubled by December" is applied only where the template builds an
  outcome curve and a reading covers the phrase; otherwise it is reported as
  not honoured with the reason. A trend about a rate ("churn spikes") is never
  applied to the revenue curve. Qualitative phrases that are applied are
  `interpreted`: the report checks the direction (Q4 above Q3), not a value.
- **Rounding is to the nearest row.** A rate whose product with the row count
  is not whole is honoured at the nearest whole row, ties rounding up, and the
  report gives the realised rate.
- **Only choices the template has columns for are recognised.** A figure or
  phrase with no matching column ("7% refund rate" on SaaS) is reported as not
  honoured; Misata does not invent a column for it.
- **A fintech sentence's books are sparse per account.** Five thousand
  transactions over 650 accounts and three years average eight per account,
  with no payday rhythm, so an account whose few postings are mostly debits
  stays overdrawn: about one deposit account in twenty ends below zero, and
  only checking accounts are charged for it.
  Accounts close only after going quiet (active, dormant, closed), so every
  closed account has an `inactive_since`. The overdraft economics are US: a
  flat $35 fee, at most three a day, and Regulation E opt-in for card and ATM
  transactions.
- **A fintech volume curve sets the amounts.** With a stated curve ("volume
  doubled over the year") the transactions fall in the curve's months and
  their amounts are fitted to its totals, so a deposit is no larger than a
  card purchase and weekends are not quieter; the books still reconcile.
- **A hospital sentence's charges do not follow the length of stay.** A
  claim's `amount_billed` is drawn by encounter type, so a ten-day inpatient
  stay is not billed more than a two-day one. The economics are US: charges,
  allowed shares and denial rates of a US payer.
- **A hospital sentence bills only after discharge.** Every claim is
  submitted after its encounter's discharge; interim billing of a long
  inpatient stay while the patient is still admitted (Medicare type of bill
  112 and 113) is not modelled.
- **Interest is an ordinary posting.** In a fintech sentence and
  `examples/accounting_statements.yaml`, interest arrives as ordinary
  postings of the interest type at irregular times, with amounts drawn like
  any other type's, not as a monthly accrual proportional to the balance. A busy
  savings account can be credited several times in a month and a quiet one
  in none.

## Domain rules

- **A rule certifies what its SQL checks, nothing more.** A passing
  `banking.reg_e_overdraft_opt_in` says the rows hold one consequence of
  Regulation E; it does not say a bank's programme complies with the
  regulation, and no rule certifies regulatory compliance.
- **A suggestion never certifies.** `misata rules suggest` matches column
  names and types, not meaning. A suggested binding certifies nothing until
  it is written into a schema or bindings file and the data is checked.
- **A rule that applies to no row certifies nothing.** It is listed as not
  exercised and left out of the verdict; pass `--require-exercised` to fail
  it.
- **Only shipped packs bind.** A rule pack written elsewhere can be
  validated with `misata rules validate`, but bindings resolve only against
  the packs in `misata/rules/packs`.

## Realism report

- **The realism report detects tells, it does not prove realism.** Each
  check is a threshold heuristic over a known regularity of real data
  (long-tailed money, concentrated popularity, weekly and daily rhythm,
  name-derived emails). A clean report means none of those tells is present,
  not that the data would fool a classifier trained on production. Measuring
  that needs real data (`fidelity_report`).
- **Column roles are guessed from names.** A money column named `bewertung`
  or a timestamp named `when` gets no shape checks. Benford is applied only to
  transaction-style totals, not to prices or salaries, where it does not hold.
- **A table whose every row reconciles is read as a ledger.** One opening and
  one closing column with inflow and outflow columns (named like `credits`,
  `debits`, `received`, `shipped`) that add up on every row are complete by
  construction, so the `too_clean` check counts only the table's other
  columns.

## Scale and memory

- **Whole-table passes still buffer their tables.** `generate_stream` takes
  a story, a dict schema, a `SchemaConfig`, a schema file or DDL. A one-hop
  roll-up (`customers.order_count`, `orders.total` from line items) is
  accumulated per parent while the child streams, so only the parent is held:
  3M orders stream with a 66 MB peak, which grows with the stored key pool
  (about 16 bytes per row), not with row width. Multi-hop roll-ups, cascades,
  group shares, lifecycles, composite keys and cross-table clamps still hold
  their tables in memory, and buffered parents arrive after their children's
  batches. `generate_from_schema` builds everything in memory as before.

## Reproducibility and interfaces (anchored mode)

- **Anchored and legacy modes produce different bytes for the same seed.**
  `generation_mode: "anchored"` derives per-site RNG streams, so switching an
  existing schema to anchored regenerates everything once. After that,
  edits are local. Anchored becomes the default at 0.9; pin the mode
  explicitly if the transition matters to you.
- **Edit stability follows the dependency graph, not the diff.** Editing a
  parent's key column legitimately re-rolls its children's foreign keys;
  editing a column that a formula, correlation, or identity reads re-rolls
  those outputs. "Only what you touch changes" means what the edit touches
  semantically, which can be more than the line you edited.
- **Changing a table's row count re-rolls that table.** Streams are anchored
  per site, not per row, so growing a table from 1,000 to 1,100 rows redraws
  the whole table (its columns' streams are consumed at different lengths).
  Row-level extension stability needs counter-based RNG and is not built.
- **A declared aggregate beats causality on the same row.** When a fact-table
  row cannot both postdate its parent and stay in its declared period, the
  period wins, the warning says so, and the story audit reports the row.
  Align the parent's date range with the curve window to avoid the conflict.

## Reproducibility and interfaces

- **Default fan-out assumes repeat customers.** Popularity weighting
  (children-per-parent Gini about 0.55) fits stores and SaaS. Declare the
  domain as `marketplace`, `travel` or `realestate` and person-like parents
  (customers, buyers, guests) get a mild weighting while products stay
  concentrated; declare `min_children: 1` when every customer has ordered at
  least once. The [realism benchmark](realism-benchmark.md) measures this.
- **Default time-of-day rhythms follow the declared domain.** Daytime for most
  businesses; night-heavy for `transport`, `taxi`, `mobility` and `nightlife`;
  evening for `gaming` and `social`. A domain that does not match the activity
  gets the wrong curve: declare the domain, or `hour_weights` on the column.
- **No fare prior for rides.** Taxi and ride totals take the generic money
  shape, which is wider than real fares; declare the distribution.
- **Name-derived emails need a Latin-script name.** A name in another script
  keeps its generated email, which then does not match the name.
- **Determinism is per-version, and cross-platform within a version.** CI
  regenerates a set of schemas on Linux, macOS and Windows and requires
  identical `misata.fingerprint` hashes; floats are hashed to 10 significant
  digits, so a last-bit libm difference does not count, but a value on a
  rounding boundary could. See [the stability policy](stability.md) for the
  cross-version contract. The same schema, seed and misata version
  reproduce byte-identical output, at any `batch_size`. Upgrading may change the RNG stream (it did
  in 0.8.1.29 and 0.8.2): declared outcomes, identities, and integrity
  survive any upgrade, individual rows do not. Pin the version for
  bit-identical regeneration; evalpack manifests record version, seed, and
  spec hash for exactly this purpose.
- **Strict typing is aspirational, not current.** The public API ships type
  hints and a `py.typed` marker, but the codebase does not pass
  `disallow_untyped_defs` today (roughly 500 unannotated internals). The mypy
  configuration reflects what actually holds.
- **LLM-designed schemas inherit the LLM's mistakes.** The parser validates
  structure, semantic inference repairs common mis-typings, and generation is
  deterministic after that point, but a provider that invents a wrong column
  or bad choices produces a wrong (if internally coherent) dataset. Review the
  schema, not just the data.

## How this page is maintained

Every entry here started as a reproduced defect or a deliberate design
refusal. When an entry gets fixed, it moves to the changelog with its
before/after numbers and a test that keeps it fixed. If you hit a failure not
listed here, that is a bug in this page too: please report both.
