# Sentence Understanding Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `misata.generate("<sentence>")` reads numbers in words, children per parent, negation, time windows and wider vocabulary. It reports every word it did not understand, and a scored corpus of 400+ sentences measures it.

**Architecture:** Small deterministic readers, each its own module with its own tests and its own corpus category:
- `story_numbers` rewrites the sentence into canonical digits through an offset map, so the existing regexes and the existing claim relocation keep working;
- `story_relationships`, `story_negation` and `story_windows` turn phrases into declarations and record their claims in the existing `ClaimLedger`;
- `story_lexicon` runs last and accounts for every content word.

A corpus under `tests/sentence_corpus/` holds the expected facts for each sentence, and a ratchet file holds the ids that pass. Each task adds its reader and raises the ratchet in the same commit.

**Tech Stack:** Python 3.10+, pydantic schema models, pandas, PyYAML (already a core dependency), pytest. No new dependency.

**Spec:** `docs/superpowers/specs/2026-11-30-sentence-understanding-design.md`

## Global Constraints

- No new core dependency and no network or LLM in the default path. `python tools/quality.py --check` must pass after every task. It ratchets `core_dependencies` (8), `third_party_packages_on_import` (0), `complexity_over_15` (80), `complexity_over_40` (6) and `mypy_errors` (38). Every function in a new module has cyclomatic complexity ≤ 15.
- Deterministic for a seed on any calendar date: no reader, builder or template reads the clock (`datetime.now`, `date.today`, `pd.Timestamp.now`) on the sentence path once Task 6 lands.
- English only. `--use-llm` stays opt-in and untouched. Never call `api.misata.studio`.
- Only sentence-derived schemas change meaning. Dict, YAML, DDL and structured-spec (`looks_like_spec`) schemas generate the same rows. Engine additions (`max_children`, ISO `max_date`, `as_of`) are new optional parameters whose absence changes nothing.
- **Output check, run in every task before committing:**
  - `python tools/output_diff.py --base origin/claude/ws3-api-cut` must list no changed spec. That covers every `examples/*.yaml`, the golden cases and the four conformance suites (gauntlet, warren, ledger, borough), and it is how dict, YAML and DDL stability is proven.
  - `python tools/snapshot_goldens.py --check` must pass. If the task intentionally changes sentence rows, it runs `python tools/snapshot_goldens.py --write` in the same commit instead.
  - Any change to rows that a sentence produces gets an entry under `## Unreleased` → `### Output changes` in `CHANGELOG.md`. The entry names the sentence shape, what it built before and what it builds now.
- All 164 documented sentences keep passing: `python -m pytest tests/test_documented_sentences.py -q` in every task. `tests/story_examples.py` expectations are never loosened to make a task pass.
- Full suite before each commit: `python -m pytest -q -W error::misata.errors.MisataDeprecationWarning`.
- Comments and docstrings use clean production language. They describe what code does and never mention bugs, tasks, probes, plans or history.
- Commits: one per task, short imperative message, no `Co-authored-by` trailer, `git commit -m "<message>" -- <paths>`.
- The corpus ratchet (`tests/sentence_corpus/baseline.json`) only grows. A task that makes an entry pass writes it with `python tools/sentence_score.py --write` in the same commit, and no entry listed there may start failing.

## Review Focus

1. **Number words that are not quantities.** Examples: "one of", "no one", "Fortune 500", "Web3", "B2B", "Q3", "first", "each quarter", "a hundred percent sure". They must not become counts or rates. The test belongs to Task 2: `test_words_that_are_not_quantities`.
2. **A per-parent figure next to a stated child total that contradicts it.** Example: "1000 customers and 2000 orders, each customer has 3-5 orders". The phrase is refused with the arithmetic, never silently resized. The test belongs to Task 4: `test_range_that_contradicts_stated_total_is_refused`.
3. **Negation cues inside non-negating phrases.** Examples: "no more than 5% churn", "not only orders but returns", "a no-code platform", "nothing but", "no longer". None of them sets a rate of 0. The test belongs to Task 5: `test_cues_that_do_not_negate`.
4. **Running on another day or year, or passing `today` as a string.** The same seed must give identical rows. The test belongs to Task 6: `test_rows_do_not_depend_on_the_clock` and `test_today_accepts_iso_string`.
5. **Punctuation, possessives, hyphens, abbreviations and emoji in the coverage pass.** Examples: "Acme's", "e-commerce", "U.S.", "🚀". Spans stay inside the sentence and equal its slice, and nothing raises. The test belongs to Task 3: `test_unread_runs_survive_punctuation`.

---

## File Structure

| File | Responsibility | Task |
|---|---|---|
| `tests/sentence_corpus/<category>.yaml` (10 files) | Sentences and the facts their words state | 1 |
| `tests/sentence_corpus/baseline.json` | Ids that pass, per category | 1, raised by 2–7 |
| `tools/sentence_score.py` | Loads, scores and prints the corpus, and writes the ratchet | 1 |
| `tests/test_sentence_corpus.py` | Corpus well-formedness and ratchet | 1 |
| `misata/story_numbers.py` | Number expressions and the canonical sentence | 2 |
| `misata/story_lexicon.py` | Function, framing and weak words; the coverage pass | 3, 7 |
| `misata/story_relationships.py` | Children-per-parent statements and their declarations | 4 |
| `misata/story_negation.py` | Negation phrases | 5 |
| `misata/story_windows.py` | Time windows, reference date and date bounding | 6 |
| `misata/story_text.py` | Text types for sentence-built tables | 8 |
| `misata/story_parser.py`, `story_claims.py`, `interpretation.py` | Wiring, claims, measurement | 2–8 |
| `misata/schema.py`, `simulator/foreign_keys.py`, `feasibility.py`, `attestation.py` | `max_children` | 4 |
| `misata/simulator/temporal.py`, `simulator/columns/floats.py` | ISO `max_date`, `as_of` | 6 |
| `misata/locales/detector.py`, `composer.py` | Token-anchored detection, entity links | 7, 8 |
| `misata/microtext.py`, `realism.py` | New grammars and their dispatch | 8 |

---

### Task 1: Corpus, scorer and baseline ratchet

**Files:**
- Create: `tests/sentence_corpus/{counts,numbers,relationships,rates,negation,windows,attributes,domains,multi_sentence,refusal}.yaml`
- Create: `tests/sentence_corpus/baseline.json`
- Create: `tools/sentence_score.py`
- Test: `tests/test_sentence_corpus.py`

**Interfaces:**
- Consumes: `StoryParser().parse(sentence, default_rows=...)` and `StoryParser.interpretation()` (`misata/story_parser.py:1575`, `:2045`), `SchemaConfig.get_table/get_columns`, `misata.simulator.round_half_up`, `story_examples.EXAMPLES`.
- Produces (later tasks run these, never edit the scoring rules):
  ```python
  # tools/sentence_score.py
  ROOT: Path; CORPUS_DIR = ROOT / "tests" / "sentence_corpus"; BASELINE = CORPUS_DIR / "baseline.json"
  CATEGORIES: tuple[str, ...] = ("counts", "numbers", "relationships", "rates", "negation",
                                 "windows", "attributes", "domains", "multi_sentence", "refusal")
  MINIMUM_ENTRIES: dict[str, int] = {"counts": 45, "numbers": 55, "relationships": 40, "rates": 45,
      "negation": 40, "windows": 45, "attributes": 35, "domains": 45, "multi_sentence": 25, "refusal": 30}
  ENTRY_KEYS = frozenset({"id", "sentence", "rows", "today", "domain", "tables", "counts", "rates",
                          "labels", "relationships", "window", "refused", "note"})
  EXEMPT_DATE_WORDS: tuple[str, ...] = ("birth", "dob", "expir", "valid_until", "maturity", "due_date")
  @dataclass(frozen=True)
  class EntryResult:
      id: str; category: str; sentence: str; passed: bool; failures: tuple[str, ...]
  def load_corpus(directory: Path = CORPUS_DIR) -> dict[str, list[dict[str, Any]]]
  def score_entry(entry: Mapping[str, Any]) -> EntryResult
  def score_corpus(corpus: Mapping[str, list[dict[str, Any]]]) -> dict[str, list[EntryResult]]
  def read_baseline(path: Path = BASELINE) -> dict[str, dict[str, Any]]   # {"counts": {"total": int, "passing": [ids]}}
  def write_baseline(results: Mapping[str, list[EntryResult]], path: Path = BASELINE) -> None
  def main(argv: list[str] | None = None) -> int   # flags: --write, --check, --failures [CATEGORY]
  ```

**Corpus YAML schema.** One file per category. The file holds a mapping with exactly two keys:

```yaml
category: relationships          # equals the file stem
entries:
  - id: relationships-001        # "<category>-NNN", unique across the corpus
    sentence: "An ecommerce store with 1000 customers where each customer has 3-5 orders"
    rows: 1000                   # optional; default_rows for parse; default 1000
    today: 2024-12-31            # optional; passed as parse(today=...); YAML date
    domain: ecommerce            # optional; detected domain, or "composed", or "generic"
    tables: [customers, products, orders]          # optional; the exact set of tables built
    counts: {customers: 1000, orders: 4000}        # optional; table -> row_count
    rates: {users.churned: 0.12, orders.status=returned: 0.07}   # optional; see scoring
    labels: {subscriptions.billing_cycle: [monthly]}             # optional; exact choice set
    relationships:               # optional
      - {parent: customers, child: orders, min: 3, max: 5}
      - {parent: customers, child: orders, mean: 4}
    window: {start: 2023-01-01, end: 2024-06-30}   # optional; inclusive
    refused: ["7% refund rate"]  # exact not-honoured claim texts in sentence order; default []
    note: "free text for the reader"   # optional, ignored by scoring
```

**Scoring.** An entry passes only when every key it states holds and parsing raised nothing (all-or-nothing). A category's score is the number of its entries that pass, out of its total.
- `domain`: `parser.detected_domain`, or `"composed"` when `getattr(parser, "_composed_structurally", False)`, or else `"generic"`.
- `tables`: `{t.name for t in schema.tables} == set(tables)`.
- `counts`: `schema.get_table(t).row_count == n`. A missing table fails.
- `rates`: a key `t.c` is a boolean column whose `distribution_params["exact_incidence"]` is `{"mode": "exact", "rate": r}`, or a rate curve on `(t, c)` with `true_value is True` and the single point `{"period": "all", "rate": r}`. A key `t.c=v` is a rate curve on `(t, c)` with `str(true_value) == v` and that single point. The tolerance is `1e-6`.
- `labels`: `{str(x) for x in choices} == set(labels)` on the categorical column.
- `relationships`: a `Relationship` with that `parent_table` and `child_table` exists.
  - `min` checks `rel.min_children == min`.
  - `max` checks `getattr(rel, "max_children", None) == max`.
  - `mean` checks `child.row_count == round_half_up(mean * parent.row_count)`.
- `window`: every `date` or `datetime` column in every table, except names containing an `EXEMPT_DATE_WORDS` entry, must meet one of these:
  - it has `start ≥ window.start` and `end ≤ window.end`;
  - it is derived (`after_column` or `relative_to`) and has an ISO `max_date ≤ window.end`.

  Any other date column fails.
- `refused`: `tuple(c.text for c in parser.interpretation().not_honored) == tuple(refused)`. An absent key means `()`.
- Exceptions: any exception becomes the single failure `f"{type(e).__name__}: {e}"`, and the entry fails. Before Task 6 that includes `parse()` rejecting `today`.
- Warnings are suppressed while scoring.

**Authoring rules for the corpus:**
- Write 405 or more entries. Each category needs at least its `MINIMUM_ENTRIES`.
- Include all 62 probe sentences, which cover every failure the spec lists. A sentence may appear only once in the corpus, and no sentence may be in `story_examples.EXAMPLES`.
- Every entry states what the design promises for its words, not what the code does today. That gives `refused` its final value, including "not understood" words.
- Entries outside `refusal` and `domains` avoid words the design does not promise to understand.
- Multi-label category splits ("60% by card and 40% by PayPal"), per-period hazards, non-English text and a negated table noun ("no sellers from outside the US") are entries whose `refused` names the phrase.
- `refusal` holds 30 or more entries whose point is the refused phrase.

- [ ] **Step 1: Write the failing tests** in `tests/test_sentence_corpus.py`. Load the tool with `importlib.util.spec_from_file_location`, following `tests/test_template_fingerprints.py:22`.

```python
def test_corpus_is_well_formed():
    corpus = tool.load_corpus()
    assert set(corpus) == set(tool.CATEGORIES)
    ids = [e["id"] for es in corpus.values() for e in es]
    assert len(ids) == len(set(ids)) and sum(map(len, corpus.values())) >= 400
    for category, entries in corpus.items():
        assert len(entries) >= tool.MINIMUM_ENTRIES[category]
        for e in entries:
            assert set(e) <= tool.ENTRY_KEYS and {"id", "sentence"} <= set(e)
            assert e["id"].startswith(category + "-")
    sentences = [e["sentence"] for es in corpus.values() for e in es]
    assert len(sentences) == len(set(sentences))
    assert not set(sentences) & set(EXAMPLES)

@pytest.mark.parametrize("category", CATEGORIES)
def test_category_keeps_its_passing_entries(category):   # every baseline id still passes
    ...  # failure message lists id, sentence and failures of each regression

def test_baseline_is_current():   # totals equal, and no passing id is missing from baseline.json
    ...  # message: "run python tools/sentence_score.py --write"

def test_score_entry_reports_each_failure():
    r = tool.score_entry({"id": "counts-x", "sentence": "A SaaS company with 500 users",
                          "counts": {"users": 400}, "refused": ["nothing"]})
    assert not r.passed and len(r.failures) == 2
```

Score the corpus once per session with a module-scoped fixture.

- [ ] **Step 2: Run them and confirm they fail.** Run `python -m pytest tests/test_sentence_corpus.py -q`. It fails because `tools/sentence_score.py` is missing.
- [ ] **Step 3: Implement `tools/sentence_score.py`** with the interface above.
  - `main()` with no flags prints one row per category and a closing `all` row, with columns `category  passed  total  baseline`.
  - `--failures [CATEGORY]` prints each failing entry's id, sentence and failure lines.
  - `--write` refuses with exit 1 when an id listed in the baseline now fails. Otherwise it writes `{"<category>": {"total": N, "passing": [sorted ids]}}` with `indent=2`, `sort_keys=True` and a trailing newline.
  - `--check` exits 1 on a regression or a stale baseline.
- [ ] **Step 4: Write the ten corpus files** following the schema and authoring rules.
- [ ] **Step 5: Record the baseline of the current code.** Run `python tools/sentence_score.py --write`, then `python tools/sentence_score.py`. Expect most of `numbers`, `relationships`, `negation` and `windows` to fail. Paste the printed table into the commit body.
- [ ] **Step 6: Run the tests and confirm they pass.** `python -m pytest tests/test_sentence_corpus.py -q` passes and takes under 30 s.
- [ ] **Step 7: Run the full suite.** Expect no output change, since no product code moved.
- [ ] **Step 8: Commit.** `git add tests/sentence_corpus tools/sentence_score.py tests/test_sentence_corpus.py && git commit -m "Score sentences against a corpus" -- tests/sentence_corpus tools/sentence_score.py tests/test_sentence_corpus.py`

---

### Task 2: Number reader

**Files:**
- Create: `misata/story_numbers.py`
- Modify: `misata/story_parser.py` (`parse` at `:1617`, which calls `with_percent_signs`; `_count_claim` at `:2140`)
- Modify: `misata/story_claims.py`. Nothing is removed; `with_percent_signs` stays public.
- Test: `tests/test_story_numbers.py`

**Interfaces:**
- Produces:
  ```python
  # misata/story_numbers.py
  Span = tuple[int, int]
  NumberKind = Literal["count", "percent", "fraction", "range", "year", "money", "multiplier"]
  @dataclass(frozen=True)
  class NumberExpr:
      text: str              # as written
      span: Span             # in the text it was found in
      kind: NumberKind
      value: float           # a range's low end; a percent or fraction as a share in [0, 1]
      high: float | None = None   # a range's high end
      exact: bool = True     # False for vague quantities ("a few hundred", "several thousand")
      canonical: str = ""    # what the canonical sentence holds in its place; "" = unchanged
  @dataclass(frozen=True)
  class Canonical:
      text: str                       # the sentence with canonical digits and "%"
      origin: tuple[int, ...]         # len(text) + 1 positions into the written sentence
      numbers: tuple[NumberExpr, ...] # spans in canonical-text coordinates, text as written
      def written_span(self, span: Span) -> Span
  def find_numbers(sentence: str) -> tuple[NumberExpr, ...]      # sorted, non-overlapping
  def canonical_sentence(sentence: str) -> Canonical             # applies with_percent_signs too
  ```
- Consumes: `story_claims.with_percent_signs`, `ClaimLedger.relocate`.
- Later tasks read `StoryParser._canonical: Canonical`, which `parse()` sets.

**Grammar:**
- Digits with separators: "3,500".
- Suffixes `k`, `m`, `bn` and `b`, and the words thousand, million and billion, after digits or decimals: "2.5k", "1.2M", "1.5 million", "2bn".
- Number words from zero to the billions, including "one hundred and fifty".
- "a dozen" is 12, exact. "a dozen thousand" is 12000.
- Vague quantities are `exact=False`:

  | Phrase | Value |
  |---|---|
  | "a few" | 3 |
  | "several" | 5 |
  | "dozens of" | 36 |
  | "a few hundred" | 300 |
  | "several hundred" | 500 |
  | "hundreds of" | 300 |
  | "a few thousand" | 3000 |
  | "several thousand" | 5000 |
  | "thousands of" | 3000 |

- Fractions become `"%"` in canonical text, written `f"{value * 100:.10g}%"`:
  - "one in N" and "one out of every N";
  - "a third", "two thirds", "a quarter of", "three quarters", "half of";
  - "a quarter" only when followed by "of".
- Ranges: "3-5", "3–5", "3 to 5", "between 3 and 5". A range is not rewritten. "from X to Y" is never a range, because it is a trend.
- Years: four digits from 1900 to 2099 after in, since, from, to, during, of, a month name or Q1–Q4, and never followed by a count noun.
- Money: a leading `$` or a following "dollars" or "usd". Canonical form is `$` plus digits.
- Multipliers: `Nx`. They are not rewritten.
- Standalone "one", "zero", "a" and "an" are returned, where they are numbers, but not rewritten.
- Canonical counts are plain digits with no separator or suffix.

- [ ] **Step 1: Write the failing tests** in `tests/test_story_numbers.py`.

```python
@pytest.mark.parametrize("phrase,kind,value,canonical", [
    ("two thousand users", "count", 2000, "2000"), ("2.5k customers", "count", 2500, "2500"),
    ("1.2M orders", "count", 1_200_000, "1200000"), ("1.5 million users", "count", 1_500_000, "1500000"),
    ("3,500 customers", "count", 3500, "3500"), ("10K users", "count", 10_000, "10000"),
    ("twenty thousand orders", "count", 20_000, "20000"), ("one hundred and fifty rooms", "count", 150, "150"),
    ("a dozen thousand customers", "count", 12_000, "12000"), ("2bn events", "count", 2e9, "2000000000"),
    ("$50k in January", "money", 50_000, "$50000"), ("12 percent churn", "percent", 0.12, "12%"),
    ("one in ten users churn", "fraction", 0.1, "10%"), ("a third of orders", "fraction", 1 / 3, "33.33333333%"),
    ("half of orders", "fraction", 0.5, "50%"), ("three quarters of users", "fraction", 0.75, "75%"),
])
def test_reads_each_form(phrase, kind, value, canonical): ...  # first NumberExpr: kind, value (rel 1e-9), canonical

def test_vague_quantity_is_inexact():
    [n] = find_numbers("a few hundred users"); assert (n.value, n.exact) == (300, False)

@pytest.mark.parametrize("phrase,low,high", [("3-5 orders", 3, 5), ("3 to 5 orders", 3, 5),
                                             ("between 1 and 3 subscriptions", 1, 3)])
def test_ranges(phrase, low, high): ...   # kind "range", canonical ""

def test_from_to_is_not_a_range():
    assert all(n.kind != "range" for n in find_numbers("grows from $50k to $120k"))

@pytest.mark.parametrize("text", ["one of the users", "no one churns", "Fortune 500 clients", "Web3 wallets",
    "B2B SaaS", "churn in Q3", "the first order", "each quarter", "a hundred percent sure"])
def test_words_that_are_not_quantities(text):   # Review Focus 1
    assert canonical_sentence(text).text == text

def test_canonical_origin_maps_back():
    c = canonical_sentence("A SaaS company with two thousand users")
    assert c.text == "A SaaS company with 2000 users"
    assert c.written_span((20, 24)) == (20, 32)

def test_parser_reads_words_and_reports_spans_as_written():
    p = StoryParser(); s = p.parse("A SaaS company with two thousand users", default_rows=1000)
    assert s.get_table("users").row_count == 2000
    [claim] = [c for c in p.interpretation().claims if c.kind == "count"]
    assert claim.text == "two thousand users" and claim.status == "honored"

def test_vague_count_is_interpreted():
    p = StoryParser(); s = p.parse("A SaaS company with a few hundred users", default_rows=1000)
    assert s.get_table("users").row_count == 300
    assert [c.status for c in p.interpretation().claims if c.kind == "count"] == ["interpreted"]

def test_unused_number_word_is_reported():
    p = StoryParser(); p.parse("A SaaS company with 500 users and two thousand widgets", default_rows=1000)
    assert "two thousand widgets" in [c.text for c in p.interpretation().not_honored]

def test_suffix_decimal_counts_whole_figure():
    assert StoryParser().parse("An ecommerce store with 2.5k customers").get_table("customers").row_count == 2500
```

- [ ] **Step 2: Run them and confirm they fail.** Run `python -m pytest tests/test_story_numbers.py -q`. Expect an `ImportError` on `misata.story_numbers`.
- [ ] **Step 3: Implement `misata/story_numbers.py`.** Use one compiled alternation per form. `find_numbers` resolves overlaps longest-first. Every function has complexity ≤ 15.
- [ ] **Step 4: Wire it into `parse()`.**
  - Replace `story, origin = with_percent_signs(story)` with `canonical = canonical_sentence(written)`, `story = canonical.text` and `origin = list(canonical.origin)`, and keep `self._canonical = canonical`.
  - Give `_count_claim` a keyword `exact: bool = True`. Pass `exact=False` when a `NumberExpr` with `exact=False` lies inside the count's span; the claim's status is then `"interpreted"`.
  - Suffix branches that canonical text can no longer reach (`[KkMm]` in `_NUM`, `k\b` in `_EXPLICIT_COUNT_RE`, the suffix branches of `_parse_number`) are removed.
- [ ] **Step 5: Run the tests and confirm they pass.** Run `python -m pytest tests/test_story_numbers.py tests/test_interpretation.py tests/test_documented_sentences.py -q`.
- [ ] **Step 6: Raise the ratchet.** Run `python tools/sentence_score.py --write`. Target: `numbers` ≥ 90% and `counts` ≥ 90% of their entries.
- [ ] **Step 7: Run the output check (Global Constraints).**
  - Goldens: `--check` passes, because the golden sentences hold no figures.
  - Add a CHANGELOG Output changes entry: "Counts written with a decimal and a suffix ('2.5k customers') build 2,500 rows, not 5,000. Counts written in words ('two thousand users') build that many rows, not the default."
- [ ] **Step 8: Commit** with message "Read numbers in words".

---

### Task 3: Coverage pass

**Files:**
- Create: `misata/story_lexicon.py`
- Modify: `misata/story_parser.py`. `_account_for_claims` (`:2083`) calls the pass last.
- Test: `tests/test_story_lexicon.py`

**Interfaces:**
- Consumes: `ClaimLedger.covers` (`story_claims.py:85`), `composer.singularize`, `StoryParser.DOMAIN_KEYWORDS`, `RATE_NOUN_MAP`, `_COUNT_SYNONYMS`, `MONTHS`, `QUALITATIVE_MONTH_FACTORS`, `NAMED_EVENT_MODIFIERS`, `story_attributes.FUNCTION_WORDS`/`BUSINESS_NOUNS`/`choice_labels`, and the `_LOCALE_SIGNALS` keywords of the detected locale.
- Produces:
  ```python
  # misata/story_lexicon.py
  FUNCTION_WORDS: frozenset[str]   # articles, prepositions, pronouns, auxiliaries, conjunctions
  FRAMING_WORDS: frozenset[str]    # words that frame a request and state no fact: company, business,
                                   # startup, dataset, data, realistic, typical, online, platform, app ...
  NOT_UNDERSTOOD_REASON = "not understood: no reader turned it into a declaration, so it had no effect on the data"
  def words(sentence: str) -> tuple[tuple[str, Span], ...]   # [A-Za-z][A-Za-z'-]* tokens, lowercased, possessive 's dropped
  def schema_vocabulary(schema: SchemaConfig, domain: str | None, locale: str | None) -> frozenset[str]
  def unread_runs(sentence: str, ledger: ClaimLedger, vocabulary: frozenset[str]) -> tuple[Span, ...]
  def record_unread_words(sentence: str, ledger: ClaimLedger, vocabulary: frozenset[str]) -> None
  ```

**Rules:**
- A word is accounted for when any of these holds:
  - a recorded claim's span covers it;
  - it, or its singular, is in `FUNCTION_WORDS`, `FRAMING_WORDS` or the schema vocabulary.
- The schema vocabulary holds:
  - the table names and their singulars;
  - the underscore parts of column names;
  - the choice labels;
  - the detected domain's keywords;
  - the `_COUNT_SYNONYMS` keys;
  - the month and period words;
  - the forms in `RATE_NOUN_MAP`;
  - the qualitative and named-event words;
  - the keywords of the detected locale.
- Adjacent unread words, separated only by spaces or hyphens, form one run. Each run becomes one claim: `kind="unrecognized"`, `status="not_honored"`, `reason=NOT_UNDERSTOOD_REASON`, and `text` equal to the run's slice.
- `FRAMING_WORDS` never holds a word that states a fact.

- [ ] **Step 1: Write the failing tests.**

```python
def test_unknown_words_are_reported():
    p = StoryParser(); p.parse("A SaaS company with 500 users and purple elephants", default_rows=1000)
    [c] = [c for c in p.interpretation().not_honored if c.reason == NOT_UNDERSTOOD_REASON]
    assert c.text == "purple elephants"

def test_documented_sentences_have_no_unread_words():
    for sentence, expect in EXAMPLES.items():
        p = StoryParser(); p.parse(sentence, default_rows=1000)
        unread = {c.text for c in p.interpretation().claims if c.reason == NOT_UNDERSTOOD_REASON}
        assert unread <= set(expect.not_honored), sentence

def test_framing_words_state_no_fact():
    facts = ({f for spec in StoryParser.RATE_NOUN_MAP.values() for f in spec["forms"]}
             | set(StoryParser.MONTHS) | set(StoryParser.QUALITATIVE_MONTH_FACTORS)
             | {"no", "not", "without", "zero", "none", "never", "day", "week", "month", "quarter", "year",
                "daily", "weekly", "monthly", "quarterly", "yearly", "annual", "grows", "growth", "decline"})
    assert not FRAMING_WORDS & facts

def test_strict_refuses_unread_word():
    with pytest.raises(MisataInterpretationError):
        misata.generate("A SaaS company with 500 users and purple elephants", rows=200, seed=1, strict=True)

def test_unread_runs_survive_punctuation():   # Review Focus 5
    s = "Acme's U.S. e-commerce store 🚀 with 500 customers, and zorblax!"
    p = StoryParser(); p.parse(s, default_rows=1000)
    for c in p.interpretation().claims:
        assert s[c.span[0]:c.span[1]] == c.text
    assert "zorblax" in [c.text for c in p.interpretation().not_honored]

def test_runs_relocate_through_rewritten_numbers():
    s = "A SaaS company with two thousand users and purple elephants"
    p = StoryParser(); p.parse(s, default_rows=1000)
    assert ("purple elephants", (43, 59)) in [(c.text, c.span) for c in p.interpretation().not_honored]
```

- [ ] **Step 2: Run them and confirm they fail.** Run `python -m pytest tests/test_story_lexicon.py -q`.
- [ ] **Step 3: Implement `misata/story_lexicon.py`.** Call `record_unread_words(story, self._ledger, schema_vocabulary(schema, self.detected_domain, self.detected_locale))` as the last line of `_account_for_claims`. That runs on canonical text, before relocation.
- [ ] **Step 4: Grow the lexicon until the documented sentences pass.** Run `python -m pytest tests/test_story_lexicon.py tests/test_documented_sentences.py tests/test_interpretation.py tests/test_cli_interpretation.py -q`. Add words to `FRAMING_WORDS` only when they state no fact.
- [ ] **Step 5: Raise the ratchet.** Run `python tools/sentence_score.py --write`. Target: `refusal` ≥ 75%, and no category loses a baseline id.
- [ ] **Step 6: Run the output check.**
  - Rows are unchanged, so goldens `--check` passes.
  - Add a CHANGELOG entry under `### Changed`: "`misata.generate` reports every word no reader understood as not honoured; `strict=True` refuses on it."
- [ ] **Step 7: Commit** with message "Report words no reader understood".

---

### Task 4: Per-parent relationships

**Files:**
- Modify: `misata/schema.py`. `Relationship` gets `max_children` next to `min_children` (`:253`).
- Modify: `misata/simulator/foreign_keys.py`. Add `_ensure_max_children` next to `_ensure_min_children` (`:583`), with the same call sites, including the streaming batches that share `_min_children_state`.
- Modify: `misata/feasibility.py`. Add `_check_max_children` next to `_check_min_children` (`:336`) and register it where that one is registered.
- Modify: `misata/attestation.py`. Add `_max_children_claims` next to `_min_children_claims` (`:536`), added to the invariants at `:1436`.
- Modify: `README.md`. Add `max_children` to the declaration table row at `:250`.
- Modify: the JSON Schema export, if `tests/test_json_schema.py` requires it.
- Create: `misata/story_relationships.py`
- Modify: `misata/story_parser.py`. `parse`, `_explicit_count_matches` (`:1862`), `_scale_matches` (`:478`) and `_record_count_claims` skip per-parent spans.
- Modify: `misata/interpretation.py`. Add `"relationship"` to `ClaimKind`, `_measure_relationship`, and a dispatch in `_measured`.
- Test: `tests/test_max_children.py`, `tests/test_story_relationships.py`

**Interfaces:**
- Produces:
  ```python
  # misata/schema.py, on Relationship
  max_children: Optional[int] = Field(default=None, ge=1)  # validator: max_children >= min_children
  # misata/feasibility.py  -> Conflict(kind="max_children_exceeds_capacity", ...) when
  #   child rows > max_children × parent rows; Conflict(kind="max_children_scope") when max_children
  #   is combined with filters, partition_by or min_children_when
  # misata/attestation.py  -> Invariant(kind="max_children"): no parent key holds more than max_children rows

  # misata/story_relationships.py
  @dataclass(frozen=True)
  class PerParent:
      text: str; span: Span                 # canonical-text coordinates
      parent_noun: str; child_noun: str     # as written, lowercased
      low: int; high: int                   # inclusive; low == high for "each has 3 orders"
      mean: float | None                    # "an average of 4", "about 20", "4 orders per customer"
      exact: bool                           # False after about/around/roughly/~
  def find_per_parent(text: str, numbers: Sequence[NumberExpr]) -> tuple[PerParent, ...]
  def declare_per_parent(schema: SchemaConfig, statements: Sequence[PerParent],
                         noun_table: Callable[[str], str | None],
                         stated_counts: Mapping[str, int]) -> tuple[list[Claim], list[Default]]
  NO_RELATIONSHIP_REASON = "the schema has no relationship from {parent} to {child}, so a count per {parent_singular} could not be declared"
  CONTRADICTS_TOTAL_REASON = "{total} {child} cannot give each of {parents} {parent} {stated}"
  ```
- Consumes: `Canonical.numbers` (Task 2) and `StoryParser._noun_table` (`:1852`).

**Phrasings `find_per_parent` reads:**
- "each|every <parent> (has|have|places|gets|owns|holds|sees|makes|books|with) [about|around|roughly|~|exactly] <N|range|one|a single> <child>";
- "<N> <child> per|each <parent>";
- "an average of N <child> per <parent>" and "on average N <child> per <parent>";
- "<N> <parent>, each with <N|range> <child>". Here the parent is the noun just before "each".

**Mapping:**
- A range: `min_children=low` and `max_children=high`. The child's `row_count` is `round_half_up(parents × (low + high) / 2)`, recorded as a `Default(table=child, column=None, value="<rows> rows, <mid> per <parent>, the middle of <low>-<high>")`.
- An exact N: `min_children = max_children = N` and `row_count = N × parents`.
- A mean: `row_count = round_half_up(mean × parents)`. Claim status:
  - `"honored"` when the statement is exact and `row_count / parents == mean`;
  - `"interpreted"` when it is exact but `row_count / parents` differs from the mean, or when it is inexact.
- A child total stated in the sentence wins only when `low × parents ≤ total ≤ high × parents` (or equals `mean × parents` for a mean). Otherwise the per-parent claim is not honoured with `CONTRADICTS_TOTAL_REASON`.
- Only a direct `Relationship(parent_table, child_table)` carries the declaration. A link only through a join table is refused with `NO_RELATIONSHIP_REASON`.
- A per-parent span is never read as a table total.
- Claim fields: `kind="relationship"`, `table=child`, `params={"parent": p, "child_key": k, "min": low, "max": high}` or `{"parent": p, "child_key": k, "mean": m}`, and `declaration="customers→orders: 3 to 5 per customer"`.
- `_measure_relationship(claim, tables)` counts children per parent, giving zero-child parents a 0:
  - for a range, every count must lie in `[min, max]`;
  - for a mean, `len(child) / len(parent)` must equal the mean for an honoured claim.

- [ ] **Step 1: Write the failing engine tests** in `tests/test_max_children.py`.

```python
def _schema(max_children, children=400):   # customers(100) -> orders(children), min_children=3
    ...
def test_every_parent_stays_within_bounds():
    t = misata.generate_from_schema(_schema(5), seed=7)
    n = t["orders"].customer_id.value_counts().reindex(t["customers"].customer_id, fill_value=0)
    assert n.between(3, 5).all() and len(t["orders"]) == 400
def test_capacity_conflict(): # children=600 > 5 × 100
    assert "max_children_exceeds_capacity" in [c.kind for c in misata.explain(_schema(5, 600)).conflicts]
def test_scope_conflict_with_filters(): ...   # kind "max_children_scope"
def test_attest_rechecks_max_children(tmp_path): ...   # PASSED; a hand-edited CSV with 6 children -> FAILED
def test_streaming_respects_max_children(): ...        # generate_stream with batch_size 50 -> same bounds
def test_validator_rejects_max_below_min():
    with pytest.raises(ValidationError): Relationship(..., min_children=4, max_children=3)
```

- [ ] **Step 2: Run them and confirm they fail.** Then implement the engine part. `_ensure_max_children` moves surplus rows from parents above the maximum to eligible parents below it. It picks the receiving parents with the relationship's popularity weights (`_fk_popularity_weights`), draws from the same seeded stream, and runs before `_ensure_min_children`. Confirm the tests pass.
- [ ] **Step 3: Write the failing parser tests** in `tests/test_story_relationships.py`.

```python
def test_range_per_parent():
    s = StoryParser().parse("An ecommerce store with 1000 customers where each customer has 3-5 orders")
    rel = _rel(s, "customers", "orders")
    assert (rel.min_children, rel.max_children, s.get_table("orders").row_count) == (3, 5, 4000)
def test_mean_per_parent():
    s = StoryParser().parse("An ecommerce store with 200 customers and an average of 4 orders per customer")
    assert s.get_table("orders").row_count == 800
def test_each_with_range():
    s = StoryParser().parse("A CRM with 300 companies, each with 2 to 6 contacts")
    assert (_rel(s, "companies", "contacts").min_children, s.get_table("contacts").row_count) == (2, 1200)
def test_per_parent_figure_is_not_a_total():
    p = StoryParser(); p.parse("A SaaS company with 500 users, each user has between 1 and 3 subscriptions")
    assert all(c.declaration != "subscriptions.row_count = 3" for c in p.interpretation().claims)
def test_indirect_link_is_refused():
    p = StoryParser(); p.parse("A hospital with 50 doctors; every doctor sees about 20 patients")
    assert [c.reason for c in p.interpretation().not_honored][:1] == [
        NO_RELATIONSHIP_REASON.format(parent="doctors", child="patients", parent_singular="doctor")]
def test_range_that_contradicts_stated_total_is_refused():   # Review Focus 2
    p = StoryParser(); s = p.parse("An ecommerce store with 1000 customers and 2000 orders, each customer has 3-5 orders")
    assert s.get_table("orders").row_count == 2000
    assert any(c.kind == "relationship" and c.status == "not_honored" for c in p.interpretation().claims)
@pytest.mark.slow
def test_rows_carry_the_range():
    t = misata.generate("An ecommerce store with 300 customers where each customer has 3-5 orders", seed=42)
    assert [c.status for c in t.report.claims if c.kind == "relationship"] == ["honored"]
```

- [ ] **Step 4: Run them and confirm they fail.** Then implement `story_relationships.py` and the wiring. In `parse()`, the per-parent declarations run after `_apply_explicit_counts`, and `_per_parent_spans` is set before the count readers run.
- [ ] **Step 5: Run the tests and confirm they pass.** Run `python -m pytest tests/test_max_children.py tests/test_story_relationships.py tests/test_feasibility.py tests/test_attestation.py tests/test_json_schema.py tests/test_documented_sentences.py -q`.
- [ ] **Step 6: Raise the ratchet.** Run `python tools/sentence_score.py --write`. Target: `relationships` ≥ 90%.
- [ ] **Step 7: Run the output check.**
  - `output_diff` shows no change, which proves `max_children` is inert unless declared.
  - Goldens pass `--check`.
  - CHANGELOG `### Added`: `Relationship.max_children`, re-checked by `misata attest`.
  - CHANGELOG Output changes: "'each customer has 3-5 orders' builds 3 to 5 orders per customer, not 5 orders in total; 'an average of 4 orders per customer' builds 4 × customers orders."
- [ ] **Step 8: Commit** with message "Read children per parent".

---

### Task 5: Negation and rates

**Files:**
- Create: `misata/story_negation.py`
- Modify: `misata/story_parser.py`. `RATE_NOUN_MAP` (`:1015`) gains `"refunded"`. Add `_resolve_negations`, called from `parse()` after `_resolve_story_rates`.
- Modify: `misata/story_attributes.py`. Add `exclude_label`, and wider `label_shares` phrasings (`:422`).
- Test: `tests/test_story_negation.py`

**Interfaces:**
- Produces:
  ```python
  # misata/story_negation.py
  NegationCue = Literal["no", "zero", "without", "none", "never", "not"]
  @dataclass(frozen=True)
  class Negation:
      text: str; span: Span      # canonical-text coordinates, the whole phrase
      cue: NegationCue
      target: str                # the negated word, lowercased: "refunds", "churn", "cancelled"
      scope: str | None          # a separately named noun: "orders" in "no orders are cancelled"
  NOT_NEGATIONS: tuple[str, ...] = ("no more than", "no less than", "no fewer than", "not only",
                                    "no-code", "no code", "nothing but", "no longer", "not just")
  def find_negations(text: str) -> tuple[Negation, ...]
  NEGATION_REASON = "nothing in the schema carries {target!r}, so its absence could not be declared"
  NEGATED_TABLE_REASON = "a table cannot be declared empty or filtered from a sentence; declare it in a schema"
  # misata/story_attributes.py
  def exclude_label(schema: SchemaConfig, target: Target, label: Any) -> list[Any]  # remaining labels, probabilities renormalised
  ```
- Consumes: `RATE_NOUN_MAP` and `_rate_target` (`:1220`), `_apply_exact_rates` (`:1559`), `choice_labels`, `apply_bindings`.

**Phrasings:**
- "no X", "zero X", "without X", "never X";
- "none (of them|of the <noun>) <verb-ed>";
- "no <noun> (is|are|was|were|get|gets) <participle>";
- "nobody <verb>s".

**Resolution, in order:**
1. A rate-noun form whose target column is boolean declares exact rate 0. The claim has `kind="rate"`, `stated=0.0` and `params={"exact_rate": 0.0}`.
2. A rate-noun form whose target is a label of a categorical column (`column_true_values`), or a choice label, excludes the label with `exclude_label`. The claim has `kind="attribute"` and `params={"labels": tuple(remaining)}`, so the existing attribute measurement checks it.
3. A label that is a lifecycle state, or one set by a scenario-event cascade, is refused with `NEGATION_REASON`.
4. A negated table noun is refused with `NEGATED_TABLE_REASON`.
5. Anything else is refused with `NEGATION_REASON`.

A negation and a positive rate on the same column are both refused with the existing conflict reason.

**New share phrasings** each give one flat rate curve, as `label_shares` already does:
- "N% on the <label> plan";
- "N% (paid|pay) (by|with|via) <label>";
- "N% of <noun> (are|is|were) <label>";
- "N% of <noun> on <label>".

A split over two or more labels of one column stays refused with `SHARE_REASON`.

- [ ] **Step 1: Write the failing tests.**

```python
def test_no_refunds_excludes_label():
    s = StoryParser().parse("An ecommerce store with 1000 orders and no refunds")
    assert "refunded" not in _choices(s, "orders", "status")
def test_without_churn_is_rate_zero():
    s = StoryParser().parse("A SaaS company with 500 users without churn")
    assert _col(s, "users", "churned").distribution_params["exact_incidence"] == {"mode": "exact", "rate": 0.0}
@pytest.mark.parametrize("sentence", ["A fintech with 2000 customers and zero fraud",
    "A SaaS company with 500 users, none of them churned", "An ecommerce store where no orders are cancelled"])
def test_negations_are_honoured(sentence): ...   # one honoured claim covering the phrase, nothing not honoured
def test_negated_table_is_refused():
    p = StoryParser(); p.parse("A marketplace with no sellers from outside the US")
    assert NEGATED_TABLE_REASON in [c.reason for c in p.interpretation().not_honored]
@pytest.mark.parametrize("sentence", ["A SaaS company with no more than 5% churn", "A no-code platform with 300 users",
    "Not only orders but returns", "A SaaS company with 500 users that no longer churn"])
def test_cues_that_do_not_negate(sentence):   # Review Focus 3
    s = StoryParser().parse(sentence)
    assert all((c.distribution_params or {}).get("exact_incidence", {}).get("rate") != 0.0
               for cols in s.columns.values() for c in cols)
def test_refund_rate_on_ecommerce():
    s = StoryParser().parse("An ecommerce store with 2000 orders and a 5% refund rate")
    assert _flat_rate(s, "orders", "status", "refunded") == 0.05
def test_premium_plan_share():
    s = StoryParser().parse("A SaaS company with 1000 users, 30% on the premium plan")
    assert _flat_rate(s, *_plan_column(s), "premium") == 0.3
def test_two_label_split_stays_refused():
    p = StoryParser(); p.parse("An ecommerce store with 1000 orders, 60% paid by card and 40% by PayPal")
    assert SHARE_REASON in [c.reason for c in p.interpretation().not_honored]
@pytest.mark.slow
def test_rows_hold_negation():
    t = misata.generate("An ecommerce store with 1000 orders and no refunds", seed=42)
    assert "refunded" not in set(t["orders"].status) and not t.report.not_honored
```

- [ ] **Step 2: Run them and confirm they fail.**
- [ ] **Step 3: Implement** `story_negation.py`, `exclude_label`, the `"refunded"` entry in `RATE_NOUN_MAP` (forms `refund`, `refunds`, `refunded`; columns `is_refunded`, `refunded`, `status`; `column_true_values={"status": "refunded"}`), and the share phrasings.
- [ ] **Step 4: Run the tests and confirm they pass.** Run `python -m pytest tests/test_story_negation.py tests/test_exact_rates.py tests/test_group_shares.py tests/test_documented_sentences.py -q`. `'SaaS startup with 500 users and 7% refund rate'` stays refused, because SaaS has no refund column.
- [ ] **Step 5: Raise the ratchet.** Run `python tools/sentence_score.py --write`. Target: `negation` ≥ 90%, `rates` ≥ 85% and `refusal` ≥ 90%.
- [ ] **Step 6: Run the output check.** Goldens pass `--check`. CHANGELOG Output changes: "'no refunds', 'without churn', 'zero fraud' and 'no orders are cancelled' remove the label or set the rate to 0; refund rates and single-plan or payment-method shares are declared."
- [ ] **Step 7: Commit** with message "Read negation as absence".

---

### Task 6: Time windows and a fixed reference date

**Files:**
- Create: `misata/story_windows.py`
- Modify: `misata/story_parser.py`:
  - `parse(story, default_rows=10000, today=None)`;
  - `_explicit_year_match` (`:774`) takes years in [1990, 2099] and does not read the clock;
  - `_extract_reference_year` (`:784`) uses `self._today.year`;
  - the HR `hire_date` loses `"max_date": "today"` (`:3149`), because the bounding below sets it.
- Modify: `misata/__init__.py`. `generate(..., today: "date | str | None" = None)` (`:204`) passes it to `parse`. Document it in the docstring's Args.
- Modify: `misata/simulator/temporal.py:239`. `max_date` accepts an ISO date as well as `"today"`, on both the `after_column` and the `relative_to` paths.
- Modify: `misata/simulator/columns/floats.py:80`. `date_diff_to` honours an optional `as_of` ISO date and defaults to now, as before.
- Modify: `misata/interpretation.py`. Add `"window"` to `ClaimKind`, `_measure_window`, and a dispatch in `_measured` that passes all tables.
- Modify: `tools/snapshot_goldens.py:65`. `fixed_clock(instant: str = CLOCK)`.
- Test: `tests/test_story_windows.py`

**Interfaces:**
- Produces:
  ```python
  # misata/story_windows.py
  REFERENCE_DATE: date = date(2024, 12, 31)
  EXEMPT_DATE_WORDS: tuple[str, ...] = ("birth", "dob", "expir", "valid_until", "maturity", "due_date")
  @dataclass(frozen=True)
  class Window:
      start: date; end: date        # inclusive
      span: Span                    # canonical-text coordinates
      relative: bool                # "the last 18 months", "the past two years", "since 2023", "this year"
  def parse_today(value: date | str | None) -> date            # None -> REFERENCE_DATE; ISO string accepted
  def find_windows(text: str, today: date, excluded: Sequence[Span] = ()) -> tuple[Window, ...]
  def bound_dates(schema: SchemaConfig, end: date, start: date | None = None) -> tuple[tuple[str, str], ...]
  MANY_WINDOWS_REASON = "the sentence states more than one time window"
  CURVE_OUTSIDE_WINDOW_REASON = "the outcome or rate curve's periods fall outside {start}..{end}"
  ```
- Consumes: `Canonical.numbers` with kind `"year"` (Task 2), and the ledger spans of curve, rate and year claims as `excluded`.

**Windows** (today = 2024-12-31):

| Phrase | Window |
|---|---|
| "in 2022" | 2022-01-01..2022-12-31 |
| "from Jan 2023 to June 2024" | 2023-01-01..2024-06-30 |
| "during Q3 2024" | 2024-07-01..2024-09-30 |
| "between March and September 2023" | 2023-03-01..2023-09-30 |
| "over the last 18 months" | 2023-07-01..2024-12-31 |
| "in the past two years" | 2023-01-01..2024-12-31 |
| "over the last year" | 2024-01-01..2024-12-31 |
| "last year" | 2023-01-01..2023-12-31 |
| "this year" | 2024-01-01..2024-12-31 |
| "since 2023" | 2023-01-01..2024-12-31 (relative) |

- A phrase that a curve, rate or year claim already consumed is never a window. For example, the "December 2024" in "grows from $50k in January to $120k in December 2024" is a curve anchor.

**`bound_dates`** visits every `date` or `datetime` column whose name contains no `EXEMPT_DATE_WORDS` entry:
- A column with literal `start`/`end` gets `[start, end]` when `start` is given. Otherwise its `end` becomes `min(end, today)`. A column whose start falls after `end` raises `MisataError` naming it.
- A derived column (`after_column`, `relative_to`) gets `max_date = end.isoformat()`.
- Every float column with `date_diff_to` gets `as_of = end.isoformat()`.

`parse()` always calls it:
- With one window, it calls `bound_dates(schema, window.end, window.start)`.
- With no window, it calls `bound_dates(schema, today)`. That pins the CRM `close_date`, real-estate `close_date`, travel `departure_at`, HR `hire_date` and `tenure_years`, and every derived column, at the reference date.

**Window claims:**
- `kind="window"`, `table=None` and `params={"start", "end", "columns"}`.
- Status is `"honored"` for an absolute window or an explicit `today`. It is `"interpreted"` for a relative window with the default reference date, with `declaration=f"every date in {start}..{end} (today taken as {today})"`.
- Two or more windows are each refused with `MANY_WINDOWS_REASON`.
- A window that would exclude a curve's periods is refused with `CURVE_OUTSIDE_WINDOW_REASON`.

- [ ] **Step 1: Write the failing tests.**

```python
@pytest.mark.parametrize("phrase,start,end", [...the table above...])
def test_window_phrases(phrase, start, end):
    [w] = find_windows(f"An ecommerce store with 1000 orders {phrase}", REFERENCE_DATE)
    assert (w.start, w.end) == (date.fromisoformat(start), date.fromisoformat(end))
def test_curve_month_is_not_a_window():
    text = "Ecommerce revenue grows from $50000 in January to $120000 in December 2024"
    assert find_windows(text, REFERENCE_DATE, excluded=[(0, len(text))]) == ()
def test_window_bounds_every_event_date():
    s = StoryParser().parse("A logistics company with 3000 shipments between March and September 2023")
    assert _bounds(s, "shipments", "shipped_at") == ("2023-03-01", "2023-09-30")
    assert _col(s, "shipments", "delivered_at").distribution_params["max_date"] == "2023-09-30"
def test_relative_window_is_interpreted_and_today_overrides():
    p = StoryParser(); p.parse("An ecommerce store with 1000 orders over the last 18 months")
    assert [c.status for c in p.interpretation().claims if c.kind == "window"] == ["interpreted"]
    p.parse("An ecommerce store with 1000 orders over the last 18 months", today=date(2026, 6, 30))
    assert _bounds(p._last_schema, "orders", "order_date") == ("2025-01-01", "2026-06-30")
def test_today_accepts_iso_string():   # Review Focus 4
    a = misata.generate("An HR system with 50 employees", rows=50, seed=3, today="2024-12-31")
    b = misata.generate("An HR system with 50 employees", rows=50, seed=3)
    assert misata.fingerprint(a)["__all__"] == misata.fingerprint(b)["__all__"]
@pytest.mark.parametrize("domain", ["hr", "crm", "travel", "realestate"])
def test_rows_do_not_depend_on_the_clock(domain):   # Review Focus 4
    prints = []
    for instant in ("2026-06-15T12:00:00", "2031-02-01T08:00:00"):
        with snapshot.fixed_clock(instant):
            prints.append(snapshot.template_fingerprint(snapshot.SENTENCES[domain], 42))
    assert prints[0] == prints[1]
@pytest.mark.parametrize("domain", sorted(snapshot.SENTENCES))
def test_no_template_date_passes_the_reference_date(domain): ...   # every non-exempt date column max <= 2024-12-31
def test_two_windows_are_refused(): ...   # "... in 2022 and during Q3 2024" -> both MANY_WINDOWS_REASON
def test_iso_max_date_and_as_of_in_dict_schema(): ...   # engine: max_date "2023-06-30" caps; as_of fixes tenure
@pytest.mark.slow
def test_corpus_windows_hold_in_rows():   # every windows-category entry with `window`: generate seed 42, all
    ...                                   # non-exempt date values within [start, end]; report claims honoured
```

- [ ] **Step 2: Run them and confirm they fail.**
- [ ] **Step 3: Implement** the engine parameters first and check `output_diff` shows no change. Then implement `story_windows.py` and the parser and `generate` wiring.
- [ ] **Step 4: Run the tests and confirm they pass.** Run `python -m pytest tests/test_story_windows.py tests/test_interpretation.py tests/test_documented_sentences.py -q`.
- [ ] **Step 5: Raise the ratchet.** Run `python tools/sentence_score.py --write`. Target: `windows` ≥ 90%.
- [ ] **Step 6: Run the output check.**
  - Goldens change for at least hr, crm and travel, and for every curve whose sentence names no year: that curve now lies in 2024, not the current year. Run `python tools/snapshot_goldens.py --write`.
  - `output_diff` shows no change.
  - CHANGELOG Output changes: "Sentence templates no longer read the clock: dates end by 2024-12-31 (or `today=`), HR hire dates and tenure are measured to that date, CRM and real-estate close dates and travel departures no longer run past it, and a curve with no named year lies in 2024. 'in 2022', 'during Q3 2024', 'over the last 18 months' and the like bound every event date."
  - CHANGELOG Added: the `today=` argument of `misata.generate`, ISO `max_date` and `as_of`.
- [ ] **Step 7: Commit** with message "Read time windows".

---

### Task 7: Detection and composer

**Files:**
- Modify: `misata/locales/detector.py:288`. Keywords match on word boundaries, using `(?<![a-z0-9])kw(?![a-z0-9])`. A non-alphanumeric keyword, such as a currency symbol, still matches as written.
- Modify: `misata/story_lexicon.py`. Add `WEAK_KEYWORDS`.
- Modify: `misata/story_parser.py`. `_detect_domain` (`:428`) ignores weak-only matches. Grow `_COUNT_SYNONYMS` (`:1818`) and `DOMAIN_KEYWORDS` with strong multi-word phrases.
- Modify: `misata/composer.py`. Add `relate_entities`, used by `compose_schema` (`:523`).
- Test: `tests/test_story_detection.py`

**Interfaces:**
- Produces:
  ```python
  # misata/story_lexicon.py
  WEAK_KEYWORDS: frozenset[str]   # at least: sessions, delivery, deliveries, store, stores, shop, platform, app,
                                  # orders, products, game, levels, matches, series, feed, policy, claim, premium,
                                  # coverage, credit, research, routes, drivers, listings, pipeline, leads, contacts
  # misata/composer.py
  RELATING_VERBS: frozenset[str]
  def relate_entities(story: str, entities: Sequence[ComposedEntity]) -> list[tuple[str, str]]  # (parent singular, child singular)
  ```

**Rules:**
- A domain is chosen only when at least one hit is not in `WEAK_KEYWORDS`, or the literal domain name appears. Otherwise the composer runs.
- Strong phrases keep the documented sentences: "online shop", "online store", "webshop", "web shop", "retail store".
- `relate_entities` reads these patterns:
  - "<A> and their <B>";
  - "<B> of <A>";
  - "<A> <relating verb> <B>";
  - "matching <A> to <B>".

  The parent is the person or place entity, or for two people, the one named first. The child gets `<parent>_id` and a `Relationship`.
- A composed event entity keeps its existing parents.

- [ ] **Step 1: Write the failing tests.**

```python
@pytest.mark.parametrize("story,expected", [("A SaaS company with two thousand users", None),
    ("A wind farm with 40 turbines", None), ("A gaming cafe in Indiana with 300 customers", None),
    ("A German SaaS with 500 users in Berlin", "de_DE"), ("Indian fintech startup with ₹ payments", "hi_IN")])
def test_locale_keywords_are_whole_words(story, expected):
    assert detect_locale_from_story(story) == expected
@pytest.mark.parametrize("story,not_domain", [("A parking garage with 500 spots and 20000 parking sessions", "gaming"),
    ("A drone fleet with 30 drones making deliveries", "logistics")])
def test_weak_keywords_do_not_choose_a_template(story, not_domain):
    p = StoryParser(); p.parse(story); assert p.detected_domain != not_domain
@pytest.mark.parametrize("story,table,n", [("A webshop with 1000 clients", "customers", 1000),
    ("An HR system with 600 staff", "employees", 600), ("A subscription business with 800 accounts", "users", 800),
    ("A school with 1200 pupils and 60 teachers", "pupils", 1200)])
def test_entity_synonyms(story, table, n):
    assert StoryParser().parse(story).get_table(table).row_count == n
def test_composer_links_related_entities():
    s = StoryParser().parse("A veterinary practice with 600 pets and their owners")
    assert ("owners", "pets") in {(r.parent_table, r.child_table) for r in s.relationships}
def test_composer_links_cases_to_lawyers_and_clients():
    s = StoryParser().parse("A law firm with 50 lawyers, 400 clients and 900 cases")
    assert {("lawyers", "cases"), ("clients", "cases")} <= {(r.parent_table, r.child_table) for r in s.relationships}
```

- [ ] **Step 2: Run them and confirm they fail.** Then implement.
- [ ] **Step 3: Run the tests and confirm they pass.** Run `python -m pytest tests/test_story_detection.py tests/test_composer.py tests/test_detection_report.py tests/test_locales.py tests/test_documented_sentences.py -q`.
- [ ] **Step 4: Raise the ratchet.** Run `python tools/sentence_score.py --write`. Targets: `domains` ≥ 85%, `attributes` ≥ 85% and `multi_sentence` ≥ 85%.
- [ ] **Step 5: Run the output check.**
  - If a golden sentence's detected domain or locale moved, run `--write` and give the reason in CHANGELOG. None is expected to move.
  - CHANGELOG Output changes: "Locale and domain keywords match whole words ('thousand' no longer selects en_US, 'Indiana' no longer hi_IN); a generic word alone ('sessions', 'delivery', 'store') no longer selects a template; composed schemas link related entities by foreign key."
- [ ] **Step 6: Commit** with message "Anchor domain and locale keywords".

---

### Task 8: Text that fits its table

**Files:**
- Create: `misata/story_text.py`
- Modify: `misata/story_parser.py`. `_enrich_schema_text_types` (`:2333`) stamps `text_type` from `story_text_type` before the generic hints.
- Modify: `misata/realism.py`. Add `_infer_semantic(..., domain: str | None = None)` (`:1145`), and dispatch branches for the new semantics next to the existing ones (`:563`ff).
- Modify: `misata/microtext.py`. Add the grammars and methods below to `MicrotextGenerator` (`:908`).
- Modify: the JSON Schema `text_type` enum, which gets the new types.
- Modify: `misata/composer.py`. Widen `PERSON_WORDS` (`:46`) so composed person tables get `first_name`/`last_name`.
- Test: `tests/test_story_text.py`

**Interfaces:**
- Produces:
  ```python
  # misata/story_text.py
  STORY_TEXT_TYPES: Mapping[tuple[str, str, str], str]   # (domain, table, column) -> text_type
  def story_text_type(domain: str | None, table: str, column: str) -> str | None
  # misata/realism.py
  def _infer_semantic(self, column_name: str, table_name: str, domain: str | None = None) -> str  # None: unchanged
  # misata/microtext.py, on MicrotextGenerator
  def course_titles(self, size: int) -> np.ndarray
  def show_titles(self, size: int) -> np.ndarray
  def lodging_names(self, size: int) -> np.ndarray
  def lodging_reviews(self, size: int, ratings: Optional[Sequence] = None,
                      context: Optional[Dict[str, Sequence]] = None) -> np.ndarray
  def lodging_review_titles(self, size: int, ratings: Optional[Sequence] = None) -> np.ndarray
  def social_comments(self, size: int) -> np.ndarray
  def service_names(self, size: int) -> np.ndarray
  ```
- New text types: `course_title`, `show_title`, `lodging_name`, `lodging_review`, `lodging_review_title`, `social_comment`, `service_name`.
- Only the sentence path writes these types, so dict and YAML schemas that do not name them generate the same text. `comments()`, `reviews()` and the product-name grammar are untouched.

**Mapping:**

| Domain | Column | Text type |
|---|---|---|
| edtech | `courses.title` | `course_title` |
| streaming | the content table's `title` | `show_title` |
| travel | `hotels.name` | `lodging_name` |
| travel | `reviews.body` | `lodging_review` |
| travel | `reviews.title` | `lodging_review_title` |
| social | `comments.body` / `comments.content` | `social_comment` |
| composed | a `services` table's `name` | `service_name` |

The exact keys come from the builders.

- [ ] **Step 1: Write the failing tests.**

```python
def test_social_comments_do_not_repeat():
    c = misata.generate("A social media app with 400 users and posts", rows=300, seed=42)["comments"]["body"]
    assert c.nunique() / len(c) >= 0.6
def test_hotel_text_reads_as_lodging():
    t = misata.generate("A hotel chain with 20 hotels and 600 bookings", rows=300, seed=42)
    assert _text_type(t, "hotels", "name") == "lodging_name" and _text_type(t, "reviews", "body") == "lodging_review"
def test_course_titles_are_not_product_names(): ...  # edtech courses.title text_type course_title; no value equals a product-name draw
def test_composed_people_have_names():
    t = misata.generate("A law firm with 50 lawyers, 400 clients and 900 cases", rows=300, seed=42)
    assert {"first_name", "last_name"} <= set(t["lawyers"].columns)
def test_realism_report_passes_text_checks():
    for s in ("A social media app with 400 users and posts", "A hotel chain with 20 hotels and 600 bookings",
              "An edtech platform with 300 students and 30 courses"):
        r = misata.realism_report(misata.generate(s, rows=600, seed=42))
        assert not [c for c in r.checks if c.check in ("value_diversity", "text_templates", "text_diversity")
                    and c.status != "pass"], s
def test_infer_semantic_without_domain_is_unchanged(): ...  # sampled (column, table) pairs from test_declared_text_type agree with domain=None
```

- [ ] **Step 2: Run them and confirm they fail.** Then implement. Each grammar is large enough that 6,400 draws give a distinct ratio of at least 0.6.
- [ ] **Step 3: Run the tests and confirm they pass.** Run `python -m pytest tests/test_story_text.py tests/test_microtext_capacity.py tests/test_declared_text_type.py tests/test_json_schema.py tests/test_documented_sentences.py -q`.
- [ ] **Step 4: Check the ratchet.** Run `python tools/sentence_score.py --check`. No baseline id may be lost. If composed people's names changed which words are understood, also run `--write`.
- [ ] **Step 5: Run the output check.**
  - Goldens change for social, travel, edtech and streaming. Run `--write`.
  - `output_diff` shows no change.
  - CHANGELOG Output changes: "Sentence-built course and show titles, hotel names and reviews, social comments and service names use grammars of their own; composed person tables carry names."
- [ ] **Step 6: Commit** with message "Fit text to its table".

---

Test files define their own small schema accessors (`_rel`, `_col`, `_bounds`, `_choices`, `_flat_rate`, `_plan_column`, `_text_type`). Each one reads a single table, column, relationship, rate curve or declared `text_type` from a `SchemaConfig`. For a generated result, the schema comes from `StoryParser().parse` of the same sentence. None of the accessors is shared between files.

## Self-review notes

- **Spec coverage.** Every goal in the spec maps to a task:

  | Goal | Task |
  |---|---|
  | 1. Scored corpus | 1 |
  | 2. No silent guessing | 3 |
  | 3. One number reader | 2 |
  | 4. Per-parent relationships | 4 |
  | 5. Negation and absence | 5 |
  | 6. Time windows | 6 |
  | 7. Detection that does not misfire | 7 |
  | 8. Text that fits its table | 8 |

  The anti-goals are covered too:
  - a broader reader that guesses: `refused` equality in the corpus, plus the coverage pass;
  - no documented regression: the 164 sentences run in every task;
  - output changes are recorded: the output check;
  - a grammar anyone can extend: one module per reader.
- **Type consistency:**
  - `Canonical.numbers` spans are in canonical-text coordinates, and so are the spans of `PerParent`, `Negation` and `Window`. The ledger relocates every claim through `Canonical.origin`.
  - `ClaimKind` gains `"relationship"` (Task 4) and `"window"` (Task 6).
  - Both measurers are dispatched in `_measured` with the whole table mapping, the way `_measure_qualitative` is.
