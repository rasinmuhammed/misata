---
title: "Accounting rules: the Misata accounting rule pack"
description: "Double-entry ledgers and account statements: entries that balance, a trial balance that nets to zero, periods that chain, statement totals that match their postings and first statements that open at the account's opening balance."
---

# Accounting rules

Double-entry ledgers and account statements: entries that balance, a trial balance that nets to zero, periods that chain, statement totals that match their postings and first statements that open at the account's opening balance.

Pack file: [`misata/rules/packs/accounting.yaml`](https://github.com/rasinmuhammed/misata/blob/main/misata/rules/packs/accounting.yaml).
How rules are bound, enforced and certified: [Domain rules](../guides/domain-rules.md).

| Rule | Title |
|---|---|
| [`accounting.journal_balanced@1`](#accountingjournal_balanced1) | Every journal entry balances |
| [`accounting.trial_balance_zero@1`](#accountingtrial_balance_zero1) | The trial balance nets to zero |
| [`accounting.opening_equals_prior_closing@1`](#accountingopening_equals_prior_closing1) | A period opens at the previous period's closing balance |
| [`accounting.statement_totals_match@1`](#accountingstatement_totals_match1) | A statement's totals equal its period's postings |
| [`accounting.first_statement_opening@1`](#accountingfirst_statement_opening1) | An account's first statement opens at the account's opening balance |

## `accounting.journal_balanced@1`

**Every journal entry balances**

Under double-entry bookkeeping every journal entry records equal debits and credits: for each entry, the sum of its lines' debit amounts equals the sum of their credit amounts, each amount rounded to the cent and the sums taken exactly. A missing amount counts as zero; a NaN, infinite or non-numeric amount is invalid and counts as one violation, and its entry is not also checked for balance, since its sums are unknown; lines with no entry are not checked.

**Roles**

- `lines`: table. Suggested from names matching `journal|ledger|lines|entries|postings`.
- `entry`: column of `lines`. Suggested from names matching `entry_id|journal_id|entry|journal_entry|voucher`.
- `debit`: numeric column of `lines`, finite. Suggested from names matching `debit|dr`.
- `credit`: numeric column of `lines`, finite. Suggested from names matching `credit|cr`.

**Enforced by**

```yaml
- constraint:
    type: balanced_ledger
    table: '{lines}'
    group_by: ['{entry}']
    debit_column: '{debit}'
    credit_column: '{credit}'
```

**Example binding**

```yaml
rules:
- rule: accounting.journal_balanced
  version: 1
  roles: {lines: journal_lines, entry: entry_id, debit: debit, credit: credit}
```

**Violations**

The query counting the rows that break the rule, rendered for the example
binding. When it runs, each column whose role declares a type is read
through `TRY_CAST` to that type, and every stored value that does not
convert adds one violation; those reads are left out here.
A role marked finite also reads a stored NaN or infinity as missing and
counts each one as a violation; that check is left out here too.
A rule over sums leaves unchecked the group holding a row whose value
does not convert, since that row is already counted once; with the reads
left out no row fails to convert, so that subquery reads `WHERE FALSE`.

```sql
SELECT COUNT(*) FROM (
  SELECT "entry_id" FROM main."journal_lines" AS "lines" WHERE ("entry_id" IS NOT NULL)
    AND "entry_id" NOT IN (SELECT "entry_id" FROM (SELECT * FROM main."journal_lines" WHERE FALSE) AS "lines" WHERE "entry_id" IS NOT NULL)
  GROUP BY "entry_id"
  HAVING COALESCE(SUM(CAST(ROUND("debit", 2) AS DECIMAL(38, 2))), 0) <> COALESCE(SUM(CAST(ROUND("credit", 2) AS DECIMAL(38, 2))), 0)
)
```

## `accounting.trial_balance_zero@1`

**The trial balance nets to zero**

Under double-entry bookkeeping the trial balance nets to zero: across every line of the ledger, total debits equal total credits, each amount rounded to the cent and the totals taken exactly. A missing amount counts as zero; a NaN, infinite or non-numeric amount is invalid and counts as one violation, and the ledger is then not also checked for balance, since its totals are unknown. The ledger is checked as a whole: it is one exercised unit when it has any line, and one violation when the totals differ.

**Roles**

- `lines`: table. Suggested from names matching `journal|ledger|lines|entries|postings`.
- `entry`: column of `lines`. Suggested from names matching `entry_id|journal_id|entry|journal_entry|voucher`.
- `debit`: numeric column of `lines`, finite. Suggested from names matching `debit|dr`.
- `credit`: numeric column of `lines`, finite. Suggested from names matching `credit|cr`.

**Enforced by**

```yaml
- constraint:
    type: balanced_ledger
    table: '{lines}'
    group_by: ['{entry}']
    debit_column: '{debit}'
    credit_column: '{credit}'
```

**Example binding**

```yaml
rules:
- rule: accounting.trial_balance_zero
  version: 1
  roles: {lines: journal_lines, entry: entry_id, debit: debit, credit: credit}
```

**Violations**

The query counting the rows that break the rule, rendered for the example
binding. When it runs, each column whose role declares a type is read
through `TRY_CAST` to that type, and every stored value that does not
convert adds one violation; those reads are left out here.
A role marked finite also reads a stored NaN or infinity as missing and
counts each one as a violation; that check is left out here too.
A rule over sums leaves unchecked the group holding a row whose value
does not convert, since that row is already counted once; with the reads
left out no row fails to convert, so that subquery reads `WHERE FALSE`.

```sql
SELECT CASE WHEN EXISTS (SELECT 1 FROM (SELECT * FROM main."journal_lines" WHERE FALSE) AS "lines") THEN 0
  WHEN COALESCE(SUM(CAST(ROUND("debit", 2) AS DECIMAL(38, 2))), 0) <> COALESCE(SUM(CAST(ROUND("credit", 2) AS DECIMAL(38, 2))), 0) THEN 1 ELSE 0 END FROM main."journal_lines" AS "lines"
```

## `accounting.opening_equals_prior_closing@1`

**A period opens at the previous period's closing balance**

For every entity, each period's opening balance equals the closing balance of the entity's previous period within half a cent, periods ordered in their own type (numbers, dates, timestamps, or ISO text such as YYYY-MM, which sorts in time order). An entity's first period is not checked; a missing opening or prior closing counts as a difference. An entity has one row per period: every row of a period the entity records more than once counts as a violation.

**Roles**

- `ledger`: table. Suggested from names matching `ledger|balances|statements|inventory|stock`.
- `entity`: column of `ledger`. Suggested from names matching `account_id|sku|entity_id|item_id|product_id`.
- `period`: column of `ledger`. Suggested from names matching `period|month|balance_date|statement_date|day`.
- `opening`: numeric column of `ledger`. Suggested from names matching `opening|open_balance|opening_balance|opening_stock`.
- `closing`: numeric column of `ledger`. Suggested from names matching `closing|close_balance|closing_balance|closing_stock`.

**Enforced by**

```yaml
- stock_flow: {table: '{ledger}', sku_column: '{entity}', period_column: '{period}', open_column: '{opening}',
    close_column: '{closing}'}
```

**Example binding**

```yaml
rules:
- rule: accounting.opening_equals_prior_closing
  version: 1
  roles: {ledger: balances, entity: account_id, period: period, opening: opening_balance,
    closing: closing_balance}
```

**Violations**

The query counting the rows that break the rule, rendered for the example
binding. When it runs, each column whose role declares a type is read
through `TRY_CAST` to that type, and every stored value that does not
convert adds one violation; those reads are left out here.

```sql
SELECT COUNT(*) FROM (
  SELECT *, LAG("closing_balance") OVER chain AS prior_closing,
    ROW_NUMBER() OVER chain AS chain_position,
    COUNT(*) OVER (PARTITION BY "account_id", "period") AS period_rows
  FROM main."balances" AS "ledger" WHERE ("account_id" IS NOT NULL AND "period" IS NOT NULL)
  WINDOW chain AS (PARTITION BY "account_id" ORDER BY "period", "opening_balance", "closing_balance")
) WHERE period_rows > 1 OR (chain_position > 1
  AND ("opening_balance" IS NULL OR prior_closing IS NULL
    OR ABS("opening_balance" - prior_closing) > 0.005))
```

## `accounting.statement_totals_match@1`

**A statement's totals equal its period's postings**

For every statement, its credits equal the sum of the entity's positive postings dated in the statement's period, and its debits equal the sum of the absolute values of the entity's negative postings in that period, each within half a cent. Periods are calendar months labelled YYYY-MM or days labelled YYYY-MM-DD, as period_unit sets. A statement period must be YYYY-MM or YYYY-MM-DD text, or a date or timestamp: an integer month carries no year and cannot be placed. A period held as a date or timestamp stands for the month or day containing it, and postings are placed in periods by their UTC time. A period with no postings totals zero, a posting with no amount counts as zero, and a posting with no time belongs to no period. A missing statement total counts as a difference. A stored amount or time that is not a number or a time counts as one violation, and the statements of the period that posting falls in are not also checked, since their totals are unknown. Every other statement is checked, including two statements for the same entity and period.

**Roles**

- `statements`: table. Suggested from names matching `statements?|balances|daily_balances`.
- `entity`: column of `statements`. Suggested from names matching `account_id|entity_id|customer_id`.
- `period`: column of `statements`. Suggested from names matching `period|month|statement_month|balance_date|statement_date`.
- `credits`: numeric column of `statements`. Suggested from names matching `credits|total_credits|deposits|money_in`.
- `debits`: numeric column of `statements`. Suggested from names matching `debits|total_debits|withdrawals|money_out`.
- `postings`: table. Suggested from names matching `postings|transactions|ledger_entries`.
- `posting_entity`: column of `postings`. Suggested from names matching `account_id|entity_id|customer_id`.
- `posting_time`: temporal column of `postings`. Suggested from names matching `posted_at|posted_on|transaction_date|created_at|timestamp`.
- `posting_amount`: numeric column of `postings`. Suggested from names matching `signed_amount|amount`.

**Params**

- `period_unit`: string, default `month`. One of `day`, `month`. The length of a statement period, day or month.

**Enforced by**

```yaml
- stock_flow:
    table: '{statements}'
    sku_column: '{entity}'
    period_column: '{period}'
    received_column: '{credits}'
    shipped_column: '{debits}'
    period_unit: '{$period_unit}'
    sources:
    - {table: '{postings}', key: '{posting_entity}', time_column: '{posting_time}', amount_column: '{posting_amount}',
      direction: signed}
```

**Example binding**

```yaml
rules:
- rule: accounting.statement_totals_match
  version: 1
  roles: {statements: statements, entity: account_id, period: period, credits: credits, debits: debits,
    postings: postings, posting_entity: account_id, posting_time: posted_at, posting_amount: signed_amount}
  params: {period_unit: month}
```

**Violations**

The query counting the rows that break the rule, rendered for the example
binding. When it runs, each column whose role declares a type is read
through `TRY_CAST` to that type, and every stored value that does not
convert adds one violation; those reads are left out here.
A rule over sums leaves unchecked the group holding a row whose value
does not convert, since that row is already counted once; with the reads
left out no row fails to convert, so that subquery reads `WHERE FALSE`.

```sql
WITH flows AS (
  SELECT "postings"."account_id" AS flow_entity,
    strftime(CAST("postings"."posted_at" AS TIMESTAMP),
      CASE 'month' WHEN 'month' THEN '%Y-%m' ELSE '%Y-%m-%d' END) AS flow_period,
    SUM(CASE WHEN "postings"."signed_amount" > 0 THEN "postings"."signed_amount" ELSE 0 END)
      AS flow_credits,
    SUM(CASE WHEN "postings"."signed_amount" < 0 THEN -"postings"."signed_amount" ELSE 0 END)
      AS flow_debits
  FROM main."postings" AS "postings"
  WHERE "postings"."account_id" IS NOT NULL AND "postings"."posted_at" IS NOT NULL
  GROUP BY 1, 2
), unchecked AS (
  SELECT DISTINCT "postings"."account_id" AS unchecked_entity,
    strftime(CAST("postings"."posted_at" AS TIMESTAMP),
      CASE 'month' WHEN 'month' THEN '%Y-%m' ELSE '%Y-%m-%d' END) AS unchecked_period
  FROM (SELECT * FROM main."postings" WHERE FALSE) AS "postings"
  WHERE "postings"."account_id" IS NOT NULL AND "postings"."posted_at" IS NOT NULL
) SELECT COUNT(*) FROM main."statements" AS "statements" LEFT JOIN flows
  ON flows.flow_entity = "statements"."account_id"
  AND flows.flow_period = COALESCE(
    strftime(TRY_CAST("statements"."period" AS TIMESTAMP), CASE 'month' WHEN 'month' THEN '%Y-%m' ELSE '%Y-%m-%d' END),
    CAST("statements"."period" AS VARCHAR))
WHERE ("statements"."account_id" IS NOT NULL AND "statements"."period" IS NOT NULL)
  AND NOT EXISTS (SELECT 1 FROM unchecked
    WHERE unchecked.unchecked_entity = "statements"."account_id"
    AND unchecked.unchecked_period = COALESCE(
      strftime(TRY_CAST("statements"."period" AS TIMESTAMP), CASE 'month' WHEN 'month' THEN '%Y-%m' ELSE '%Y-%m-%d' END),
      CAST("statements"."period" AS VARCHAR)))
  AND ("statements"."credits" IS NULL OR "statements"."debits" IS NULL
    OR ABS("statements"."credits" - COALESCE(flows.flow_credits, 0)) > 0.005
    OR ABS("statements"."debits" - COALESCE(flows.flow_debits, 0)) > 0.005)
```

## `accounting.first_statement_opening@1`

**An account's first statement opens at the account's opening balance**

For every account with statements, the opening balance of each statement in its earliest period (periods ordered in their own type) equals the account's opening balance, its balance before any posting, within half a cent. An opening deposit recorded as a posting therefore enters the first statement once, among its credits, and not again in its opening balance. A missing opening balance on either side counts as a difference.

**Roles**

- `statements`: table. Suggested from names matching `statements?|balances|daily_balances`.
- `entity`: column of `statements`. Suggested from names matching `account_id|entity_id|customer_id`.
- `period`: column of `statements`. Suggested from names matching `period|month|statement_month|balance_date|statement_date`.
- `opening`: numeric column of `statements`. Suggested from names matching `opening|opening_balance|open_balance`.
- `accounts`: table. Suggested from names matching `accounts?`.
- `account_opening`: numeric column of `accounts`. Suggested from names matching `opening_balance|initial_balance|starting_balance`.
- `account`: join from `statements` to `accounts`.

**Enforced by**

```yaml
- stock_flow:
    table: '{statements}'
    sku_column: '{entity}'
    period_column: '{period}'
    open_column: '{opening}'
    entity: {table: '{accounts}', opening_column: '{account_opening}'}
```

**Example binding**

```yaml
rules:
- rule: accounting.first_statement_opening
  version: 1
  roles:
    statements: statements
    entity: account_id
    period: period
    opening: opening_balance
    accounts: accounts
    account_opening: opening_balance
    account:
      keys:
      - [account_id, account_id]
```

**Violations**

The query counting the rows that break the rule, rendered for the example
binding. When it runs, each column whose role declares a type is read
through `TRY_CAST` to that type, and every stored value that does not
convert adds one violation; those reads are left out here.

```sql
SELECT COUNT(*) FROM (
  SELECT "statements"."opening_balance" AS statement_opening,
    "accounts"."opening_balance" AS account_opening_balance,
    RANK() OVER (PARTITION BY "statements"."account_id"
      ORDER BY "statements"."period") AS period_rank
  FROM main."statements" AS "statements" JOIN main."accounts" AS "accounts" ON "statements"."account_id" = "accounts"."account_id" WHERE ("statements"."account_id" IS NOT NULL AND "statements"."period" IS NOT NULL)
) WHERE period_rank = 1
  AND (statement_opening IS NULL OR account_opening_balance IS NULL
    OR ABS(statement_opening - account_opening_balance) > 0.005)
```
