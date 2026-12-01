---
title: "Generate Fintech Synthetic Data in Python"
description: Generate realistic fintech synthetic datasets in Python, customers, bank accounts, transactions, fraud flags, and credit scores with reconciled balances and configurable fraud rates. No real data required.
---

# Generate Fintech Synthetic Data in Python

Fintech applications handle sensitive financial data, transaction histories, credit scores, account balances, and fraud signals. Using real customer data for development, ML training, or load testing creates compliance risk. Misata generates statistically accurate fintech synthetic data: customers with realistic FICO-range credit scores, accounts whose daily balances and monthly statements reconcile with their transactions, and transaction streams with configurable fraud rates.

`is_fraud` is a boolean flag on transactions, and the fraud rate is extracted directly from your story description so you can control the class imbalance in training datasets.

```python
import misata

tables = misata.generate("A fintech with 2k customers and 3% fraud rate", rows=2000, seed=42)
print(list(tables.keys()))   # ['customers', 'accounts', 'transactions', 'daily_balances', 'statements', 'fees']
print(tables["transactions"]["is_fraud"].mean())  # ~0.03
```

## What Misata generates

Six tables: `customers` → `accounts` → `transactions`, with each account's `daily_balances`, monthly `statements` and overdraft `fees`. Every transaction references a real account; every account references a real customer. A transaction's `signed_amount` is its `amount` signed by the account's side and the transaction's `direction`, and each day's and statement's closing balance is its opening balance plus credits minus debits.

### Tables and columns

| Table | Columns |
|:--|:--|
| `customers` | `customer_id`, `first_name`, `last_name`, `email`, `credit_score`, `country`, `created_at` |
| `accounts` | `account_id`, `customer_id`, `account_type`, `opened_at`, `account_side`, `opening_balance`, `overdraft_opt_in`, `balance`, `status`, `inactive_since`, `closed_at` |
| `transactions` | `transaction_id`, `transaction_date`, `account_id`, `account_type`, `account_side`, `transaction_type`, `amount`, `direction`, `channel`, `is_recurring`, `signed_amount`, `overdraft_eligible`, `status`, `is_fraud` |
| `daily_balances` | `account_id`, `balance_date`, `opening_balance`, `credits`, `debits`, `closing_balance` |
| `statements` | `account_id`, `period`, `opening_balance`, `credits`, `debits`, `closing_balance` |
| `fees` | `fee_id`, `account_id`, `transaction_id`, `fee_date`, `fee_type`, `amount` |

### Realistic distributions

- **`credit_score`** is normal around 680 (σ=80) within the FICO range 300–850
- **Fraud rate** is configurable from the story: `"2% fraud"`, `"high fraud rate"`, `"3% fraud rate"` all work
- **National IDs**: a sentence that names one, such as "CPF IDs", adds a `national_id` column to `customers` in that country's format
- **`transaction_type`:** purchase 39%, deposit 28%, transfer 19%, withdrawal 6%, interest 4%, refund 3%, payment 1%
- **Transaction amounts** have a median near $140 with a long tail, a realistic mix of small everyday purchases and large transfers
- **`account_type`:** checking 56%, savings 21%, credit 15%, investment 7%

## Quick start

```python
import misata

tables = misata.generate(
    "Brazilian fintech with 2k customers, R$ transactions, CPF IDs, 3% fraud rate",
    rows=2000,
    seed=42,
)

# Fraud rate matches description
fraud_rate = tables["transactions"]["is_fraud"].mean()
print(f"Fraud rate: {fraud_rate:.1%}")  # ~3.0%

# Credit score distribution
print(tables["customers"]["credit_score"].describe())

# CPF numbers in Brazilian format
print(tables["customers"]["national_id"].head())  # ###.###.###-##
```

## Common use cases

- **Fraud detection ML**: generate training datasets with precise class imbalances (1% fraud for baseline, 10% fraud for stress-testing) without touching production transactions
- **Credit scoring model development**: get customers with realistic FICO-range credit scores and account histories
- **Anti-money laundering (AML) testing**: generate transaction graphs with configurable anomaly rates for rule engine validation
- **Open banking API testing**: seed test accounts with realistic transaction histories before connecting to sandbox providers
- **Regulatory sandbox**: replace real customer PII with synthetic equivalents that preserve statistical properties for compliance testing
- **Payment infrastructure load testing**: generate millions of transactions with valid FK references to stress-test processing pipelines

## Advanced: fraud scenario curves

Generate a dataset where the fraud rate changes over the year, useful for training models on temporal fraud patterns:

```python
tables = misata.generate(
    "Fintech with 5k customers: 1% fraud in Q1 rising to 8% by Q4",
    rows=5000,
    seed=42,
)
```

## Advanced: multi-locale fintech

```python
# German fintech: "German" selects the de_DE locale
tables = misata.generate("German fintech with 3k customers and transactions", rows=3000)

# American fintech: "American" selects the en_US locale
tables = misata.generate("American lending fintech with 5k customers", rows=5000)

# Indian fintech: "Indian" selects the hi_IN locale
tables = misata.generate("Indian fintech with transactions and 2k customers", rows=2000)
```

## Advanced: accounting statements from a schema file

[`examples/accounting_statements.yaml`](https://github.com/rasinmuhammed/misata/blob/main/examples/accounting_statements.yaml)
declares deposit accounts that open with an opening deposit, their postings,
a two-line general-ledger journal entry for every posting and monthly
statements posted from the postings. The certificate checks the five
`accounting` rules by name: entries balance, the trial balance nets to zero,
statement totals match their month's postings, the first statement opens at
the account's opening balance and each later one at the previous closing.
An account's statements run from the month of its opening deposit to the
month of its last posting, not to the end of the data. Interest is credited
as an ordinary posting at irregular times, not as a month-end accrual on the
balance. A savings account averages about one interest posting a month, but
the spread is wide: at seed 11, of 1,295 savings account-months 574 have no
interest posting, 383 one, 168 two and 170 three or more, and a busy account
is credited up to about twenty times in a month (34 at seed 2024).

```bash
misata generate -c examples/accounting_statements.yaml -o out
misata attest out -s examples/accounting_statements.yaml
```

## Advanced: quality-guaranteed generation

```python
tables = misata.generate(
    "Fintech with 5k customers and 2% fraud rate",
    min_quality_score=85,
    smart_correlations=True,  # infers correlations between related numeric columns of a table
    rows=5000,
    seed=42,
)
```

## Privacy and compliance

Misata generates fully synthetic data, no real customer records, no real account numbers, no real transaction data. All names and emails are generated, not sampled from real people. Safe to use in development, staging, and demo environments without data protection review.

## Related guides

- [Multi-table Synthetic Data](../guides/multi-table-synthetic-data.md)
- [Anomaly Injection](../guides/anomaly-injection.md)
- [Localisation](../localisation.md)
- [Database Seeding in Python](../guides/database-seeding-python.md)
- [Faker vs SDV vs Misata](../guides/faker-vs-sdv-vs-misata.md)
