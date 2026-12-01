# Sentence understanding

## Intent

`misata.generate("<sentence>")` is the fastest way into Misata and the one
agents reach for first. Its promise, set by the exact-flagship work, is that
every stated fact holds exactly or is reported as not honoured. That promise
holds today only for facts written with digits. A probe of 62 varied
sentences found 21 correct, 18 honestly refused, and 23 wrong or ignored
without a word. Sentences that fail silently:

- "two thousand users" falls back to the default count;
- "2.5k customers" builds 5,000 rows;
- "each customer has 3-5 orders" builds 5 orders in total;
- "without churn" keeps a 15% churn rate;
- "over the last 18 months" leaves the template's 2022–2024 range in place.

This workstream makes sentence understanding broad and honest, and
measures it. It stays deterministic and needs no LLM key, network or model
download.

## Findings (verified on claude/ws3-api-cut c5021f7)

- **Parser:** the pipeline lives in `story_parser.py`, about 4,300 lines. It does:
  - keyword domain detection over 18 domains;
  - hand-written builders, one per domain;
  - a noun composer for everything else;
  - regex extraction of counts, rates, curves and trends.
- **What gets reported:**
  - Claims live in a `ClaimLedger` with spans. An unrecognised phrase is reported only if it contains a digit (`record_unrecognised_numbers`).
  - No module reads number words.
  - Nine nouns can carry a rate.
  - There is no negation, no per-parent relationship and no time window.
- **Detection:**
  - Locale detection matches raw substrings: "thousand" is detected as en_US and "turbines" as hi_IN.
  - Weak keywords are enough to choose a template: "parking sessions" builds a gaming schema.
- **Template dates:** the date ranges are fixed. HR `hire_date` runs up to today, and CRM `close_date` reaches past the window.
- **Coverage:** 537 distinct sentences reach the parser in the test suite. Only the 164 documented ones are checked against what their words state.
- **Text:**
  - Course and streaming titles use the product-name grammar.
  - Hotel names are company names, and hotel reviews read like product reviews.
  - Social comments repeat: 147 distinct strings over 6,400 rows.
  - Composed person tables get no names.

## Goals

1. **A scored corpus:**
   - 400 or more sentences, each with the interpretation its words state.
   - Each sentence carries a category: counts, numbers, relationships, rates, negation, windows, attributes, domains, multi-sentence or refusal.
   - It is scored per category.
   - CI holds every category at or above its recorded score.
2. **No silent guessing.**
   - Every content word in a sentence is either:
     - read into a declaration;
     - recognised as naming the domain, a table or a column;
     - a function word;
     - or reported as not understood.
   - A fact that cannot be honoured is refused with its span, as now.
3. **One number reader.** It handles:
   - digits with separators;
   - k, m, bn, thousand, million and billion;
   - decimals with a suffix;
   - number words up to the billions;
   - "a dozen", "a few hundred" (reported as assumed);
   - fractions and ratios: "one in ten", "a third", "half";
   - ranges: "3-5", "3 to 5", "between 3 and 5".
4. **Per-parent relationships.** Each of these becomes a children-per-parent declaration, so the child table's count is derived from its parents:
   - "each customer has 3-5 orders";
   - "an average of 4 orders per customer";
   - "every doctor sees about 20 patients".

   A per-parent figure is never also read as a table total.
5. **Negation and absence.**
   - "no refunds", "without churn", "zero fraud", "none churned" and "no orders are cancelled" set a rate of 0 or exclude a label.
   - When nothing can carry the negated fact, it is refused.
   - More nouns can carry a rate: refunds, cancellations and plan or payment-method shares.
6. **Time windows.**
   - "in 2022", "from Jan 2023 to June 2024", "during Q3 2024", "between March and September 2023" and "over the last 18 months" set the window of every date column.
   - Relative windows end at a fixed reference date, reported as assumed, so a seed reproduces the same data on any day.
   - No template column runs past its window.
7. **Detection that does not misfire:**
   - token-anchored locale and domain keywords;
   - generic words ("sessions", "delivery", "store") cannot select a template alone;
   - wider synonyms for entities;
   - composed schemas link people, assets and places by foreign keys where the sentence relates them.
8. **Text that fits its table:**
   - titles, names and reviews follow the table's domain;
   - comment pools large enough to avoid visible repetition;
   - composed person tables get names.

## Non-goals

- An LLM or ML model in the default path, or a new core dependency.
- Languages other than English.
- Changing dict, YAML or DDL schemas' meaning. Only sentence-derived schemas
  change.

## Anti-goals

- **A broader reader that guesses.** A phrase it half-understands must not be presented as honoured.
- **A regression on any documented sentence.** All 164 keep their stated facts.
- **Output that changes without a record.** Rows a sentence produces change only where its words were misread before. Each such change is listed under Output changes in the changelog, and the template golden is regenerated in the same commit with the reason.
- **A grammar no one can extend.** Each reader is a small module with its own tests and corpus category.

## Approaches

- **A. Layered deterministic reader with a coverage pass (chosen).**
  - The readers are:
    - a number normaliser that rewrites text through the existing offset map;
    - clause segmentation;
    - one small reader per fact kind: counts, relationships, rates and negation, windows, attributes;
    - a final pass that accounts for every content word.
  - The corpus is the arbiter.
  - This fits the existing `ClaimLedger` and spans, adds no dependency, and makes each gain measurable.
- **B. A dependency parser such as spaCy.** Better syntax, but it needs a large dependency and a model download and is slower to import. The `third_party_packages_on_import` and `core_dependencies` ratchets forbid it, and it still needs the same domain lexicon.
- **C. An LLM by default.** This breaks "no key, deterministic, offline" and the zero-hosted-call rule. It stays opt-in behind `--use-llm`.

## Design

- **Number reading.** `misata/story_numbers.py` finds every number expression with its span, value, kind (count, rate, fraction, range or year) and exactness. All the regexes that read numbers today consume its output instead of re-parsing digits. `NUMBER_TOKEN`'s "unrecognised" check runs over its spans, so "two thousand" can be reported.
- **Relationships.** `misata/story_relationships.py` reads per-parent phrases into declarations on the relationship: a children-per-parent range or mean, using the engine's existing `min_children`, `max_children` and per-parent count support. It records relationship claims that `Interpretation.measure()` re-checks on the rows.
- **Negation.** Negation is a reader over rate nouns and attribute labels, sharing `RATE_NOUN_MAP`, which grows. A rate of 0 is an exact declaration. A label exclusion goes through `story_attributes`.
- **Windows.**
  - `misata/story_windows.py` returns a window `(start, end)` and its span.
  - The builders read one window from the parser instead of hard-coded ranges.
  - Columns relative to today are anchored to the window end.
  - The reference date for relative windows defaults to the window end the templates use today (2024-12-31). It is reported as assumed, and `generate(..., today=...)` overrides it.
- **Coverage.** `misata/story_lexicon.py` holds:
  - function words;
  - domain and entity vocabulary drawn from the builders' tables and columns.

  After the readers run, any remaining content word becomes a claim "not understood: '<word>'" with status not_honored. `strict=True` refuses on it, like any other unhonoured fact.
- **Corpus.**
  - `tests/sentence_corpus/*.yaml` holds one file per category. Each entry has the sentence, its expected tables, counts, rates, relationships, window, labels and the phrases that must be refused.
  - `tests/test_sentence_corpus.py` scores it.
  - `tools/sentence_score.py` prints the per-category table.
  - `tests/sentence_corpus/baseline.json` is the ratchet.
  - The 164 documented sentences stay in `story_examples.py` and must pass outright.
- **Text.** The table and domain go into `_infer_semantic`, and new microtext grammars are added for titles, lodging, comments and services. Composed person tables get name columns.

## Order

1. corpus and scorer, with the current scores as the baseline;
2. number reader;
3. coverage pass;
4. relationships;
5. negation and rates;
6. windows;
7. detection and composer;
8. text.

Each step raises the baseline it targets in the same commit.

## Left to the builder

- Exact grammar of each reader within the goals.
- Lexicon contents.
- Corpus wording.
- How a children-per-parent mean maps onto the engine's existing relationship knobs, provided the stated figure holds exactly or is refused.
