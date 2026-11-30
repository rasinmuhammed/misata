---
title: "Banking rules: the Misata banking rule pack"
description: "Deposit accounts and their transactions, fees, balances and statements: signs that agree with the account side, overdraft fees charged only with the account holder's consent and only on a debit that overdraws, balances and statements that include every fee, and no activity after an account closes."
---

# Banking rules

Deposit accounts and their transactions, fees, balances and statements: signs that agree with the account side, overdraft fees charged only with the account holder's consent and only on a debit that overdraws, balances and statements that include every fee, and no activity after an account closes.

Pack file: [`misata/rules/packs/banking.yaml`](https://github.com/rasinmuhammed/misata/blob/main/misata/rules/packs/banking.yaml).
How rules are bound, enforced and certified: [Domain rules](../guides/domain-rules.md).

| Rule | Title |
|---|---|
| [`banking.sign_matches_side@1`](#bankingsign_matches_side1) | A transaction's direction and sign agree with its category and account side |
| [`banking.reg_e_overdraft_opt_in@1`](#bankingreg_e_overdraft_opt_in1) | No overdraft fee on a one-time card or ATM transaction without opt-in |
| [`banking.overdraft_fee_only_when_overdrawn@1`](#bankingoverdraft_fee_only_when_overdrawn1) | An overdraft fee follows a debit that takes the balance below the floor |
| [`banking.eod_includes_fees@1`](#bankingeod_includes_fees1) | An end-of-day balance includes the day's fees |
| [`banking.no_activity_after_close@1`](#bankingno_activity_after_close1) | No transaction falls after its account closed |
| [`banking.balance_equals_opening_plus_posted@1`](#bankingbalance_equals_opening_plus_posted1) | An account's balance is its opening balance plus everything posted |
| [`banking.statement_totals_include_fees@1`](#bankingstatement_totals_include_fees1) | A statement's totals equal its period's postings and fees |

## `banking.sign_matches_side@1`

**A transaction's direction and sign agree with its category and account side**

Every transaction with a category has the credit value as its direction when the category is one of the credit categories and the debit value otherwise. Its signed amount is the amount when the account side is the deposit side and the direction is credit, or the side is any other and the direction is debit, and minus the amount in the other two cases, within half a cent; a missing amount requires a missing signed amount. The sign is checked only for a transaction with a direction whose account is found with a side. A transaction with no category makes no claim about its direction and is not checked. The signed amount is a derived value: a Misata schema binding this rule must declare it as a formula column.

**Roles**

- `transactions`: table. Suggested from names matching `(.+_)?(transactions?|txns?)`.
- `amount`: numeric column of `transactions`, finite. Suggested from names matching `(?!signed_)(.+_)?amount(_[a-z]{3})?`.
- `signed`: numeric column of `transactions`, finite. The amount with the sign the account side and direction give it. Suggested from names matching `signed_amount(_[a-z]{3})?|signed`.
- `direction`: string column of `transactions`. Suggested from names matching `direction|debit_credit|credit_debit|dr_cr`.
- `category`: string column of `transactions`. Suggested from names matching `(transaction_|txn_)?(category|type)`.
- `accounts`: table. Suggested from names matching `(.+_)?accounts?`.
- `side`: string column of `accounts`. Suggested from names matching `(account_)?side|normal_balance`.
- `account`: join from `transactions` to `accounts`.

**Params**

- `credit_categories`: string_list, no default. The categories that move money into the account.
- `credit_value`: string, default `credit`. The direction a credit category takes.
- `debit_value`: string, default `debit`. The direction every other category takes.
- `deposit_side`: string, default `deposit`. The account side a credit adds to.

**Enforced by**

```yaml
- constraint: {type: when_then, table: '{transactions}', when_column: '{category}', when_op: in,
    when_value: '{$credit_categories}', then_column: '{direction}', then: set, then_value: '{$credit_value}'}
- constraint: {type: when_then, table: '{transactions}', when_column: '{category}', when_op: not_in,
    when_value: '{$credit_categories}', then_column: '{direction}', then: set, then_value: '{$debit_value}'}
```

The column bound to `signed` is checked but written by no enforce entry,
so it must be a formula column; a binding to any other column is refused
as `rule_role_unbound`.

**Example binding**

```yaml
rules:
- rule: banking.sign_matches_side
  version: 1
  roles:
    transactions: transactions
    amount: amount
    signed: signed_amount
    direction: direction
    category: category
    accounts: accounts
    side: side
    account:
      keys:
      - [account_id, account_id]
  params:
    credit_categories: [salary, refund]
```

**Violations**

The query counting the rows that break the rule, rendered for the example
binding. When it runs, each column whose role declares a type is read
through `TRY_CAST` to that type, and every stored value that does not
convert adds one violation; those reads are left out here.
A role marked finite also reads a stored NaN or infinity as missing and
counts each one as a violation; that check is left out here too.

```sql
SELECT COUNT(*) FROM (
  SELECT "transactions"."direction" AS direction_found,
    CASE WHEN "transactions"."category" IN ('salary', 'refund')
      THEN 'credit' ELSE 'debit' END AS direction_expected,
    "accounts"."side" AS side_found, "transactions"."signed_amount" AS signed_found,
    CASE WHEN ("accounts"."side" = 'deposit') = ("transactions"."direction" = 'credit')
      THEN "transactions"."amount" ELSE -"transactions"."amount" END AS signed_expected
  FROM main."transactions" AS "transactions" LEFT JOIN main."accounts" AS "accounts" ON "transactions"."account_id" = "accounts"."account_id" WHERE ("transactions"."category" IS NOT NULL)
) WHERE direction_found IS DISTINCT FROM direction_expected
  OR (side_found IS NOT NULL AND direction_found IS NOT NULL
    AND ((signed_found IS NULL) <> (signed_expected IS NULL)
      OR ABS(signed_found - signed_expected) > 0.005))
```

## `banking.reg_e_overdraft_opt_in@1`

**No overdraft fee on a one-time card or ATM transaction without opt-in**

Regulation E (12 CFR 1005.17) requires a consumer's affirmative consent before a bank charges an overdraft fee on an ATM or one-time debit card transaction. This rule checks one consequence of that in the data: no fee of the overdraft type references a transaction whose channel is one of the card channels and which is not recurring, on an account that has not opted in. A transaction with no recurring flag counts as one-time and an account with no opt-in as not opted in; a fee whose transaction or account is not found is not checked. A passing check says the data holds this property, not that a bank complies with the regulation. A Misata schema binding this rule declares the transaction's overdraft eligibility as a formula column: true when the transaction is not a one-time card or ATM transaction (its channel is not a card channel, or it is recurring) or its account opted in; the ledger's fee is then charged only on eligible debits.

**Roles**

- `fees`: table. Suggested from names matching `(.+_)?(fees?|charges)`.
- `fee_type`: string column of `fees`. Suggested from names matching `(fee_)?(type|kind|code)`.
- `transactions`: table. Suggested from names matching `(.+_)?(transactions?|txns?)`.
- `channel`: string column of `transactions`. Suggested from names matching `(transaction_|txn_|payment_)?channel|payment_method`.
- `recurring`: boolean column of `transactions`. Suggested from names matching `(is_)?recurring`.
- `eligible`: boolean column of `transactions`. Whether an overdraft fee may be charged on the transaction: it is not a one-time card or ATM transaction, or its account opted in. Suggested from names matching `(is_)?(overdraft|od)_eligible`.
- `accounts`: table. Suggested from names matching `(.+_)?accounts?`.
- `opted_in`: boolean column of `accounts`. Suggested from names matching `(is_)?(overdraft_|od_)?opt(ed)?_in`.
- `fee_transaction`: join from `fees` to `transactions`.
- `transaction_account`: join from `transactions` to `accounts`.

**Params**

- `overdraft_value`: string, default `overdraft`. The fee type of an overdraft fee.
- `card_channels`: string_list, default `[atm, card_pos, card_online]`. The channels of ATM and one-time debit card transactions.

**Enforced by**

```yaml
- stock_flow:
    fee:
      table: '{fees}'
      trigger: '{transactions}'
      where: {'{eligible}': true}
```

The column bound to `eligible` is checked but written by no enforce entry,
so it must be a formula column; a binding to any other column is refused
as `rule_role_unbound`.

**Citation**

Regulation E, 12 CFR 1005.17

**Example binding**

```yaml
rules:
- rule: banking.reg_e_overdraft_opt_in
  version: 1
  roles:
    fees: fees
    fee_type: fee_type
    transactions: transactions
    channel: channel
    recurring: is_recurring
    eligible: overdraft_eligible
    accounts: accounts
    opted_in: overdraft_opt_in
    fee_transaction:
      keys:
      - [transaction_id, transaction_id]
    transaction_account:
      keys:
      - [account_id, account_id]
```

**Violations**

The query counting the rows that break the rule, rendered for the example
binding. When it runs, each column whose role declares a type is read
through `TRY_CAST` to that type, and every stored value that does not
convert adds one violation; those reads are left out here.

```sql
SELECT COUNT(*) FROM main."fees" AS "fees" JOIN main."transactions" AS "transactions" ON "fees"."transaction_id" = "transactions"."transaction_id" JOIN main."accounts" AS "accounts" ON "transactions"."account_id" = "accounts"."account_id" WHERE ("fees"."fee_type" = 'overdraft') AND "transactions"."channel" IN ('atm', 'card_pos', 'card_online')
  AND NOT COALESCE("transactions"."is_recurring", FALSE)
  AND NOT COALESCE("accounts"."overdraft_opt_in", FALSE)
```

## `banking.overdraft_fee_only_when_overdrawn@1`

**An overdraft fee follows a debit that takes the balance below the floor**

Every fee of the overdraft type references a posted debit that left the account's balance below the floor, the balance taken after that debit and before the fee. The balance is replayed per account from its opening balance (zero when missing) over its posted transactions in time order, each fee of any type debiting it right after the transaction it references; a fee whose transaction has not posted does not enter the replay. A transaction has posted when its status is one of the posted values and it has an account and a time; transactions are identified by a unique id. Transactions at the same instant replay credits first, then debits smallest first (low_to_high) or largest first (high_to_low), then by transaction id. Amounts are rounded to the cent and summed exactly, and a missing amount counts as zero. An overdraft fee whose transaction is not a posted debit is a violation, and so is one charged to another account than its transaction's or dated before its transaction (or not dated). A value that is not a number or a time counts as one violation; when it belongs to a posted transaction, a fee or an opening balance, the fees of its account are not also checked, since its balances are unknown.

**Roles**

- `fees`: table. Suggested from names matching `(.+_)?(fees?|charges)`.
- `fee_reference`: column of `fees`. The id of the transaction that triggered the fee. Suggested from names matching `(transaction|txn|posting|trigger)_id`.
- `fee_entity`: column of `fees`. The account the fee posts to in the ledger. Suggested from names matching `account_id|account_number|acct_id`.
- `fee_time`: temporal column of `fees`. The time the fee posts at in the ledger. Suggested from names matching `(fee|charged|assessed|posted)_(at|on|date|ts|time)`.
- `fee_amount`: numeric column of `fees`, finite. Suggested from names matching `(fee_)?amount(_[a-z]{3})?`.
- `fee_type`: string column of `fees`. Suggested from names matching `(fee_)?(type|kind|code)`.
- `postings`: table. Suggested from names matching `(.+_)?(transactions?|txns?|postings)`.
- `posting_id`: column of `postings`. The transaction's unique id. Suggested from names matching `(transaction|txn|posting)_id`.
- `posting_entity`: column of `postings`. Suggested from names matching `account_id|account_number|acct_id`.
- `posting_time`: temporal column of `postings`. Suggested from names matching `(transaction|txn|posted|posting|booked|booking|value)_(at|on|date|ts|time|timestamp)`.
- `posting_amount`: numeric column of `postings`, finite. Suggested from names matching `signed_amount(_[a-z]{3})?|net_amount`.
- `posting_status`: string column of `postings`. Suggested from names matching `(transaction_|txn_|posting_)?status`.
- `accounts`: table. Suggested from names matching `(.+_)?accounts?`.
- `account_key`: column of `accounts`. Suggested from names matching `account_id|account_number|acct_id`.
- `opening`: numeric column of `accounts`, finite. Suggested from names matching `opening_balance(_[a-z]{3})?|initial_balance|starting_balance`.

**Params**

- `overdraft_value`: string, default `overdraft`. The fee type of an overdraft fee.
- `posted_values`: string_list, default `[completed]`. The statuses of a transaction that has posted.
- `floor`: number, default `0`. The balance below which a debit overdraws the account.
- `order`: string, default `low_to_high`. One of `low_to_high`, `high_to_low`. How debits at the same instant replay.

**Enforced by**

```yaml
- stock_flow:
    decimals: 2
    entity: {table: '{accounts}', key: '{account_key}', opening_column: '{opening}'}
    sources:
    - table: '{postings}'
      key: '{posting_entity}'
      time_column: '{posting_time}'
      amount_column: '{posting_amount}'
      direction: signed
      where: {'{posting_status}': '{$posted_values}'}
    - {table: '{fees}', key: '{fee_entity}', time_column: '{fee_time}', amount_column: '{fee_amount}',
      direction: out}
    fee: {table: '{fees}', trigger: '{postings}', trigger_id: '{posting_id}', reference_column: '{fee_reference}',
      floor: '{$floor}', floor_column: null, order: '{$order}'}
```

**Example binding**

```yaml
rules:
- rule: banking.overdraft_fee_only_when_overdrawn
  version: 1
  roles: {fees: fees, fee_reference: transaction_id, fee_entity: account_id, fee_time: fee_date,
    fee_amount: amount, fee_type: fee_type, postings: transactions, posting_id: transaction_id,
    posting_entity: account_id, posting_time: posted_at, posting_amount: signed_amount, posting_status: status,
    accounts: accounts, account_key: account_id, opening: opening_balance}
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
WITH posted AS (
  SELECT "postings"."transaction_id" AS ref, "postings"."account_id" AS entity,
    "postings"."posted_at" AS moment,
    COALESCE(CAST(ROUND("postings"."signed_amount", 2) AS DECIMAL(38, 2)), 0) AS net
  FROM main."transactions" AS "postings"
  WHERE "postings"."account_id" IS NOT NULL AND "postings"."posted_at" IS NOT NULL
    AND "postings"."status" IN ('completed')
), charged AS (
  SELECT "fees"."transaction_id" AS ref, ("fees"."fee_type" = 'overdraft') AS overdraft,
    "fees"."account_id" AS fee_entity, "fees"."fee_date" AS fee_moment,
    COALESCE(CAST(ROUND("fees"."amount", 2) AS DECIMAL(38, 2)), 0) AS fee
  FROM main."fees" AS "fees"
), events AS (
  SELECT entity, moment, net AS trigger_net, ref, 0 AS step, net AS amount FROM posted
  UNION ALL
  SELECT p.entity, p.moment, p.net, p.ref, 1, -c.fee FROM charged c JOIN posted p ON p.ref = c.ref
), replayed AS (
  SELECT *, SUM(amount) OVER (PARTITION BY entity ORDER BY moment, trigger_net < 0,
    CASE WHEN 'low_to_high' = 'high_to_low' AND trigger_net < 0 THEN trigger_net
      ELSE -trigger_net END, ref, step) AS running
  FROM events
), triggers AS (
  SELECT r.ref, r.entity, r.moment, r.trigger_net,
    COALESCE(CAST(ROUND("accounts"."opening_balance", 2) AS DECIMAL(38, 2)), 0) + r.running
      AS balance_after
  FROM replayed r LEFT JOIN main."accounts" AS "accounts" ON "accounts"."account_id" = r.entity
  WHERE r.step = 0
), unchecked AS (
  SELECT "postings"."account_id" AS entity FROM (SELECT * FROM main."transactions" WHERE FALSE) AS "postings"
  WHERE "postings"."status" IN ('completed')
  UNION SELECT p.entity FROM (SELECT * FROM main."fees" WHERE FALSE) AS "fees" JOIN posted p ON p.ref = "fees"."transaction_id"
  UNION SELECT "accounts"."account_id" FROM (SELECT * FROM main."accounts" WHERE FALSE) AS "accounts"
) SELECT COUNT(*) FROM charged c LEFT JOIN triggers t ON t.ref = c.ref WHERE c.overdraft AND CASE
  WHEN t.ref IS NULL THEN c.ref IS NULL OR c.ref NOT IN (
    SELECT "postings"."transaction_id" FROM (SELECT * FROM main."transactions" WHERE FALSE) AS "postings"
    WHERE "postings"."transaction_id" IS NOT NULL)
  ELSE t.entity NOT IN (SELECT entity FROM unchecked WHERE entity IS NOT NULL)
    AND (t.trigger_net >= 0 OR t.balance_after >= 0
      OR c.fee_entity IS DISTINCT FROM t.entity
      OR c.fee_moment IS NULL OR c.fee_moment < t.moment) END
```

## `banking.eod_includes_fees@1`

**An end-of-day balance includes the day's fees**

For every end-of-day balance row, the closing balance equals the opening balance plus the account's posted transactions (status one of the posted values) dated that UTC day, minus the fees dated that day, each amount rounded to the cent and the sums taken exactly. The day is a date, a timestamp or YYYY-MM-DD text. A transaction or fee needs an account and a time to post, a missing amount counts as zero, and a missing opening or closing balance counts as a difference. A stored amount or time that is not a number or a time counts as one violation, and the balance row of the day it falls on is not also checked, since its sums are unknown.

**Roles**

- `balances`: table. Suggested from names matching `(.+_)?(daily_|eod_|end_of_day_)?balances`.
- `entity`: column of `balances`. Suggested from names matching `account_id|account_number|acct_id`.
- `day`: column of `balances`. Suggested from names matching `(balance_|business_|statement_)?(date|day)`.
- `opening`: numeric column of `balances`, finite. Suggested from names matching `opening(_balance)?(_[a-z]{3})?`.
- `closing`: numeric column of `balances`, finite. Suggested from names matching `closing(_balance)?(_[a-z]{3})?`.
- `postings`: table. Suggested from names matching `(.+_)?(transactions?|txns?|postings)`.
- `posting_entity`: column of `postings`. Suggested from names matching `account_id|account_number|acct_id`.
- `posting_time`: temporal column of `postings`. Suggested from names matching `(transaction|txn|posted|posting|booked|booking|value)_(at|on|date|ts|time|timestamp)`.
- `posting_amount`: numeric column of `postings`, finite. Suggested from names matching `signed_amount(_[a-z]{3})?|net_amount`.
- `posting_status`: string column of `postings`. Suggested from names matching `(transaction_|txn_|posting_)?status`.
- `fees`: table. Suggested from names matching `(.+_)?(fees?|charges)`.
- `fee_entity`: column of `fees`. Suggested from names matching `account_id|account_number|acct_id`.
- `fee_time`: temporal column of `fees`. Suggested from names matching `(fee|charged|assessed|posted)_(at|on|date|ts|time)`.
- `fee_amount`: numeric column of `fees`, finite. Suggested from names matching `(fee_)?amount(_[a-z]{3})?`.

**Params**

- `posted_values`: string_list, default `[completed]`. The statuses of a transaction that has posted.

**Enforced by**

```yaml
- stock_flow:
    table: '{balances}'
    sku_column: '{entity}'
    period_column: '{day}'
    open_column: '{opening}'
    close_column: '{closing}'
    period_unit: day
    decimals: 2
    sources:
    - table: '{postings}'
      key: '{posting_entity}'
      time_column: '{posting_time}'
      amount_column: '{posting_amount}'
      direction: signed
      where: {'{posting_status}': '{$posted_values}'}
    - {table: '{fees}', key: '{fee_entity}', time_column: '{fee_time}', amount_column: '{fee_amount}',
      direction: out}
```

**Example binding**

```yaml
rules:
- rule: banking.eod_includes_fees
  version: 1
  roles: {balances: daily_balances, entity: account_id, day: balance_date, opening: opening_balance,
    closing: closing_balance, postings: transactions, posting_entity: account_id, posting_time: posted_at,
    posting_amount: signed_amount, posting_status: status, fees: fees, fee_entity: account_id,
    fee_time: fee_date, fee_amount: amount}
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
WITH flows AS (
  SELECT flow_entity, flow_day, SUM(flow_amount) AS flow_net FROM (
    SELECT "postings"."account_id" AS flow_entity,
      strftime("postings"."posted_at", '%Y-%m-%d') AS flow_day,
      COALESCE(CAST(ROUND("postings"."signed_amount", 2) AS DECIMAL(38, 2)), 0) AS flow_amount
    FROM main."transactions" AS "postings"
    WHERE "postings"."account_id" IS NOT NULL AND "postings"."posted_at" IS NOT NULL
      AND "postings"."status" IN ('completed')
    UNION ALL
    SELECT "fees"."account_id", strftime("fees"."fee_date", '%Y-%m-%d'),
      -COALESCE(CAST(ROUND("fees"."amount", 2) AS DECIMAL(38, 2)), 0)
    FROM main."fees" AS "fees"
    WHERE "fees"."account_id" IS NOT NULL AND "fees"."fee_date" IS NOT NULL
  ) GROUP BY flow_entity, flow_day
), unchecked AS (
  SELECT "postings"."account_id" AS unchecked_entity,
    strftime("postings"."posted_at", '%Y-%m-%d') AS unchecked_day
  FROM (SELECT * FROM main."transactions" WHERE FALSE) AS "postings"
  WHERE "postings"."status" IN ('completed')
  UNION
  SELECT "fees"."account_id", strftime("fees"."fee_date", '%Y-%m-%d') FROM (SELECT * FROM main."fees" WHERE FALSE) AS "fees"
), checked AS (
  SELECT "balances"."opening_balance" AS opening_found, "balances"."closing_balance" AS closing_found,
    "balances"."account_id" AS entity_found,
    COALESCE(strftime(TRY_CAST("balances"."balance_date" AS TIMESTAMP), '%Y-%m-%d'),
      CAST("balances"."balance_date" AS VARCHAR)) AS day_found
  FROM main."daily_balances" AS "balances" WHERE ("balances"."account_id" IS NOT NULL AND "balances"."balance_date" IS NOT NULL)
) SELECT COUNT(*) FROM checked LEFT JOIN flows
  ON flows.flow_entity = checked.entity_found AND flows.flow_day = checked.day_found
WHERE NOT EXISTS (SELECT 1 FROM unchecked
    WHERE unchecked.unchecked_entity = checked.entity_found
    AND unchecked.unchecked_day = checked.day_found)
  AND (checked.opening_found IS NULL OR checked.closing_found IS NULL
    OR CAST(ROUND(checked.closing_found, 2) AS DECIMAL(38, 2))
      <> CAST(ROUND(checked.opening_found, 2) AS DECIMAL(38, 2)) + COALESCE(flows.flow_net, 0))
```

## `banking.no_activity_after_close@1`

**No transaction falls after its account closed**

Every transaction of an account that has closed is dated no later than the account's closing time. A closing time that is a date, or a timestamp at midnight, closes the account at the end of that day, so a transaction at 15:00 on the closing date is within it; a closing time with a time of day is the last instant. A transaction with no time, an account with no closing time, and a transaction whose account is not found are not checked.

**Roles**

- `transactions`: table. Suggested from names matching `(.+_)?(transactions?|txns?)`.
- `time`: temporal column of `transactions`. Suggested from names matching `(transaction|txn|posted|posting|booked|booking|value)_(at|on|date|ts|time|timestamp)`.
- `accounts`: table. Suggested from names matching `(.+_)?accounts?`.
- `closed_at`: temporal column of `accounts`. Suggested from names matching `closed_(at|on|date)|close_date|closure_date`.
- `account`: join from `transactions` to `accounts`.

**Enforced by**

```yaml
- relationship:
    parent_table: '{accounts}'
    child_table: '{transactions}'
    set: {parent_end: '{closed_at}', child_time: '{time}'}
```

**Example binding**

```yaml
rules:
- rule: banking.no_activity_after_close
  version: 1
  roles:
    transactions: transactions
    time: posted_at
    accounts: accounts
    closed_at: closed_at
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
SELECT COUNT(*) FROM main."transactions" AS "transactions" JOIN main."accounts" AS "accounts" ON "transactions"."account_id" = "accounts"."account_id" WHERE "transactions"."posted_at" IS NOT NULL AND "accounts"."closed_at" IS NOT NULL AND CASE WHEN "accounts"."closed_at" = date_trunc('day', "accounts"."closed_at")
  THEN CAST("transactions"."posted_at" AS DATE) > CAST("accounts"."closed_at" AS DATE)
  ELSE "transactions"."posted_at" > "accounts"."closed_at" END
```

## `banking.balance_equals_opening_plus_posted@1`

**An account's balance is its opening balance plus everything posted**

Every account's balance equals its opening balance (zero when missing) plus all of its posted transactions (status one of the posted values), minus all of its fees, each amount rounded to the cent and the sums taken exactly. A transaction or fee needs an account and a time to post, a missing amount counts as zero, and a missing balance counts as a difference. A stored amount or time that is not a number or a time counts as one violation, and its account is not also checked, since its sums are unknown.

**Roles**

- `accounts`: table. Suggested from names matching `(.+_)?accounts?`.
- `account_key`: column of `accounts`. Suggested from names matching `account_id|account_number|acct_id`.
- `balance`: numeric column of `accounts`, finite. Suggested from names matching `(current_|account_|ledger_|available_)?balance(_[a-z]{3})?`.
- `opening`: numeric column of `accounts`, finite. Suggested from names matching `opening_balance(_[a-z]{3})?|initial_balance|starting_balance`.
- `postings`: table. Suggested from names matching `(.+_)?(transactions?|txns?|postings)`.
- `posting_entity`: column of `postings`. Suggested from names matching `account_id|account_number|acct_id`.
- `posting_time`: temporal column of `postings`. Suggested from names matching `(transaction|txn|posted|posting|booked|booking|value)_(at|on|date|ts|time|timestamp)`.
- `posting_amount`: numeric column of `postings`, finite. Suggested from names matching `signed_amount(_[a-z]{3})?|net_amount`.
- `posting_status`: string column of `postings`. Suggested from names matching `(transaction_|txn_|posting_)?status`.
- `fees`: table. Suggested from names matching `(.+_)?(fees?|charges)`.
- `fee_entity`: column of `fees`. Suggested from names matching `account_id|account_number|acct_id`.
- `fee_time`: temporal column of `fees`. Suggested from names matching `(fee|charged|assessed|posted)_(at|on|date|ts|time)`.
- `fee_amount`: numeric column of `fees`, finite. Suggested from names matching `(fee_)?amount(_[a-z]{3})?`.

**Params**

- `posted_values`: string_list, default `[completed]`. The statuses of a transaction that has posted.

**Enforced by**

```yaml
- stock_flow:
    decimals: 2
    entity: {table: '{accounts}', key: '{account_key}', opening_column: '{opening}', balance_column: '{balance}'}
    sources:
    - table: '{postings}'
      key: '{posting_entity}'
      time_column: '{posting_time}'
      amount_column: '{posting_amount}'
      direction: signed
      where: {'{posting_status}': '{$posted_values}'}
    - {table: '{fees}', key: '{fee_entity}', time_column: '{fee_time}', amount_column: '{fee_amount}',
      direction: out}
```

**Example binding**

```yaml
rules:
- rule: banking.balance_equals_opening_plus_posted
  version: 1
  roles: {accounts: accounts, account_key: account_id, balance: balance, opening: opening_balance,
    postings: transactions, posting_entity: account_id, posting_time: posted_at, posting_amount: signed_amount,
    posting_status: status, fees: fees, fee_entity: account_id, fee_time: fee_date, fee_amount: amount}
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
WITH flows AS (
  SELECT flow_entity, SUM(flow_amount) AS flow_net FROM (
    SELECT "postings"."account_id" AS flow_entity,
      COALESCE(CAST(ROUND("postings"."signed_amount", 2) AS DECIMAL(38, 2)), 0) AS flow_amount
    FROM main."transactions" AS "postings"
    WHERE "postings"."account_id" IS NOT NULL AND "postings"."posted_at" IS NOT NULL
      AND "postings"."status" IN ('completed')
    UNION ALL
    SELECT "fees"."account_id", -COALESCE(CAST(ROUND("fees"."amount", 2) AS DECIMAL(38, 2)), 0)
    FROM main."fees" AS "fees"
    WHERE "fees"."account_id" IS NOT NULL AND "fees"."fee_date" IS NOT NULL
  ) GROUP BY flow_entity
), unchecked AS (
  SELECT "postings"."account_id" AS unchecked_entity FROM (SELECT * FROM main."transactions" WHERE FALSE) AS "postings"
  WHERE "postings"."status" IN ('completed')
  UNION SELECT "fees"."account_id" FROM (SELECT * FROM main."fees" WHERE FALSE) AS "fees"
), checked AS (
  SELECT "accounts"."account_id" AS entity_found, "accounts"."balance" AS balance_found,
    "accounts"."opening_balance" AS opening_found
  FROM main."accounts" AS "accounts" WHERE ("accounts"."account_id" IS NOT NULL)
) SELECT COUNT(*) FROM checked LEFT JOIN flows ON flows.flow_entity = checked.entity_found WHERE checked.entity_found NOT IN (
    SELECT unchecked_entity FROM unchecked WHERE unchecked_entity IS NOT NULL)
  AND (checked.balance_found IS NULL
    OR CAST(ROUND(checked.balance_found, 2) AS DECIMAL(38, 2))
      <> COALESCE(CAST(ROUND(checked.opening_found, 2) AS DECIMAL(38, 2)), 0)
        + COALESCE(flows.flow_net, 0))
```

## `banking.statement_totals_include_fees@1`

**A statement's totals equal its period's postings and fees**

For every statement, its credits equal the sum of the account's posted transactions (status one of the posted values) with a positive amount dated in the statement's period, and its debits equal the sum of the absolute values of its posted transactions with a negative amount in that period plus the fees dated in it, each amount rounded to the cent and the sums taken exactly. Periods are calendar months labelled YYYY-MM or days labelled YYYY-MM-DD, as period_unit sets; a period held as a date or timestamp stands for the month or day containing it, and transactions and fees are placed in periods by their UTC time. A transaction or fee needs an account and a time to post, a missing amount counts as zero, and a missing statement total counts as a difference. A stored amount or time that is not a number or a time counts as one violation, and the statements of the period it falls in are not also checked, since their totals are unknown. Unlike accounting.statement_totals_match, this rule reads a ledger that posts fees.

**Roles**

- `statements`: table. Suggested from names matching `(.+_)?statements?`.
- `entity`: column of `statements`. Suggested from names matching `account_id|account_number|acct_id`.
- `period`: column of `statements`. Suggested from names matching `period|month|statement_(month|period|date)`.
- `credits`: numeric column of `statements`, finite. Suggested from names matching `(total_)?credits|deposits|money_in`.
- `debits`: numeric column of `statements`, finite. Suggested from names matching `(total_)?debits|withdrawals|money_out`.
- `postings`: table. Suggested from names matching `(.+_)?(transactions?|txns?|postings)`.
- `posting_entity`: column of `postings`. Suggested from names matching `account_id|account_number|acct_id`.
- `posting_time`: temporal column of `postings`. Suggested from names matching `(transaction|txn|posted|posting|booked|booking|value)_(at|on|date|ts|time|timestamp)`.
- `posting_amount`: numeric column of `postings`, finite. Suggested from names matching `signed_amount(_[a-z]{3})?|net_amount`.
- `posting_status`: string column of `postings`. Suggested from names matching `(transaction_|txn_|posting_)?status`.
- `fees`: table. Suggested from names matching `(.+_)?(fees?|charges)`.
- `fee_entity`: column of `fees`. Suggested from names matching `account_id|account_number|acct_id`.
- `fee_time`: temporal column of `fees`. Suggested from names matching `(fee|charged|assessed|posted)_(at|on|date|ts|time)`.
- `fee_amount`: numeric column of `fees`, finite. Suggested from names matching `(fee_)?amount(_[a-z]{3})?`.

**Params**

- `period_unit`: string, default `month`. One of `day`, `month`. The length of a statement period, day or month.
- `posted_values`: string_list, default `[completed]`. The statuses of a transaction that has posted.

**Enforced by**

```yaml
- stock_flow:
    table: '{statements}'
    sku_column: '{entity}'
    period_column: '{period}'
    received_column: '{credits}'
    shipped_column: '{debits}'
    period_unit: '{$period_unit}'
    decimals: 2
    sources:
    - table: '{postings}'
      key: '{posting_entity}'
      time_column: '{posting_time}'
      amount_column: '{posting_amount}'
      direction: signed
      where: {'{posting_status}': '{$posted_values}'}
    - {table: '{fees}', key: '{fee_entity}', time_column: '{fee_time}', amount_column: '{fee_amount}',
      direction: out}
```

**Example binding**

```yaml
rules:
- rule: banking.statement_totals_include_fees
  version: 1
  roles: {statements: statements, entity: account_id, period: period, credits: credits, debits: debits,
    postings: transactions, posting_entity: account_id, posting_time: posted_at, posting_amount: signed_amount,
    posting_status: status, fees: fees, fee_entity: account_id, fee_time: fee_date, fee_amount: amount}
  params: {period_unit: month}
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
WITH flows AS (
  SELECT flow_entity, flow_period, SUM(flow_credit) AS flow_credits,
    SUM(flow_debit) AS flow_debits
  FROM (
    SELECT "postings"."account_id" AS flow_entity,
      strftime("postings"."posted_at",
        CASE 'month' WHEN 'month' THEN '%Y-%m' ELSE '%Y-%m-%d' END) AS flow_period,
      GREATEST(COALESCE(CAST(ROUND("postings"."signed_amount", 2) AS DECIMAL(38, 2)), 0), 0)
        AS flow_credit,
      GREATEST(-COALESCE(CAST(ROUND("postings"."signed_amount", 2) AS DECIMAL(38, 2)), 0), 0)
        AS flow_debit
    FROM main."transactions" AS "postings"
    WHERE "postings"."account_id" IS NOT NULL AND "postings"."posted_at" IS NOT NULL
      AND "postings"."status" IN ('completed')
    UNION ALL
    SELECT "fees"."account_id",
      strftime("fees"."fee_date",
        CASE 'month' WHEN 'month' THEN '%Y-%m' ELSE '%Y-%m-%d' END),
      CAST(0 AS DECIMAL(38, 2)),
      COALESCE(CAST(ROUND("fees"."amount", 2) AS DECIMAL(38, 2)), 0)
    FROM main."fees" AS "fees"
    WHERE "fees"."account_id" IS NOT NULL AND "fees"."fee_date" IS NOT NULL
  ) GROUP BY flow_entity, flow_period
), unchecked AS (
  SELECT "postings"."account_id" AS unchecked_entity,
    strftime("postings"."posted_at",
      CASE 'month' WHEN 'month' THEN '%Y-%m' ELSE '%Y-%m-%d' END) AS unchecked_period
  FROM (SELECT * FROM main."transactions" WHERE FALSE) AS "postings"
  WHERE "postings"."status" IN ('completed')
  UNION
  SELECT "fees"."account_id", strftime("fees"."fee_date",
    CASE 'month' WHEN 'month' THEN '%Y-%m' ELSE '%Y-%m-%d' END)
  FROM (SELECT * FROM main."fees" WHERE FALSE) AS "fees"
), checked AS (
  SELECT "statements"."account_id" AS entity_found,
    COALESCE(strftime(TRY_CAST("statements"."period" AS TIMESTAMP),
        CASE 'month' WHEN 'month' THEN '%Y-%m' ELSE '%Y-%m-%d' END),
      CAST("statements"."period" AS VARCHAR)) AS period_found,
    "statements"."credits" AS credits_found, "statements"."debits" AS debits_found
  FROM main."statements" AS "statements" WHERE ("statements"."account_id" IS NOT NULL AND "statements"."period" IS NOT NULL)
) SELECT COUNT(*) FROM checked LEFT JOIN flows
  ON flows.flow_entity = checked.entity_found AND flows.flow_period = checked.period_found
WHERE NOT EXISTS (SELECT 1 FROM unchecked
    WHERE unchecked.unchecked_entity = checked.entity_found
    AND unchecked.unchecked_period = checked.period_found)
  AND (checked.credits_found IS NULL OR checked.debits_found IS NULL
    OR CAST(ROUND(checked.credits_found, 2) AS DECIMAL(38, 2))
      <> COALESCE(flows.flow_credits, 0)
    OR CAST(ROUND(checked.debits_found, 2) AS DECIMAL(38, 2))
      <> COALESCE(flows.flow_debits, 0))
```
