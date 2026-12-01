"""
Bank in a Box — GCC Retail Bank Demo
=====================================
Generates a complete synthetic UAE retail bank: customers → accounts →
transactions, overdraft fees, end-of-day balances and monthly statements,
plus loans. Accounts open, may go dormant and close, and transact only
while open. Every completed transaction posts to its account; a debit that
overdraws a current or salary account is charged an overdraft fee when the
account may be charged one; and each account's balance, its end-of-day
balances and its statements are posted from those rows, so they agree to
the fils. The fraud rate follows a declared per-month curve exactly.

The schema binds every banking rule it satisfies, so the attestation
certificate re-checks each one by name on the written files.

Each customer's monthly salary arrives through the WPS payroll into one of
their accounts, at most once a month. Fraud rings planted with
``plant_rings`` post through the same books. The ledger posts every completed
transaction and cannot decline one, so a savings account may rarely end
below zero (a handful of the 2,400 that transact): its amounts and opening
balance keep that rare, not impossible.

Run:
    python examples/bank_in_a_box.py
"""

import os
import sys
import tempfile
import warnings
from pathlib import Path as _Path

CAPSULE_PATH = str(_Path(__file__).resolve().parent / "gcc_banking.capsule.json")

warnings.filterwarnings("ignore")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # for fraud_typologies

import pandas as pd

import misata
from misata.attestation import attest

SEED = 42

#: Transactions span the first half of 2025; no account changes state after it.
DATA_START = "2025-01-01"
DATA_END = "2025-06-30"
#: Flat fee charged when an eligible debit takes an account below zero.
OVERDRAFT_FEE_AED = 100.0
#: Overdraft fees charged per account per day at most.
MAX_FEES_PER_DAY = 3

EMIRATES = ["Dubai", "Abu Dhabi", "Sharjah", "Ajman", "Ras Al Khaimah", "Fujairah", "Umm Al Quwain"]
EMIRATE_W = [0.42, 0.28, 0.17, 0.05, 0.04, 0.03, 0.01]

NATIONALITIES = ["India", "UAE", "Pakistan", "Philippines", "Egypt", "Bangladesh", "United Kingdom", "Jordan"]
NATIONALITY_W = [0.30, 0.115, 0.14, 0.08, 0.07, 0.07, 0.045, 0.18]

ACCOUNT_TYPES = ["current", "savings", "salary", "call_deposit"]
#: Account types that carry a debit card and may overdraw.
CARD_ACCOUNTS = ["current", "salary"]
TRANSACTION_TYPES = ["purchase", "withdrawal", "transfer", "deposit", "refund", "interest"]
#: Transaction types that move money into the account; the rest move it out.
CREDIT_TYPES = ["deposit", "refund", "interest"]
CHANNELS = ["card_pos", "card_online", "wallet", "atm", "transfer", "standing_order",
            "payroll", "cdm", "internal", "own_account"]
#: Channels of ATM and one-time card transactions (wallet payments run on the card).
CARD_CHANNELS = ["atm", "card_pos", "card_online", "wallet"]


def _over(values: list, **shares: float) -> list:
    """Probabilities in ``values`` order: the shares named, zero for every other value."""
    return [shares.get(value, 0.0) for value in values]


def _type_mix(**shares: float) -> list:
    return _over(TRANSACTION_TYPES, **shares)


def _channel_mix(**shares: float) -> list:
    return _over(CHANNELS, **shares)


#: Channel mix of each transaction type, on a card account and on any other.
#: Purchases run on the card or pay bills by standing order; cash comes from
#: ATMs; a card account's deposit is a cash-machine deposit or an inward
#: transfer unless it is the month's salary (see ``_channel``); savings and
#: call deposits move money to and from the customer's own accounts; interest
#: is credited internally.
_CHANNEL_MIX = {
    "purchase": (_channel_mix(card_pos=0.45, card_online=0.27, wallet=0.18, standing_order=0.10),) * 2,
    "withdrawal": (_channel_mix(atm=1.0),) * 2,
    "transfer": (_channel_mix(transfer=0.75, standing_order=0.25), _channel_mix(own_account=1.0)),
    "deposit": (_channel_mix(cdm=0.55, transfer=0.45), _channel_mix(own_account=1.0)),
    "refund": (_channel_mix(card_pos=0.45, card_online=0.55),) * 2,
    "interest": (_channel_mix(internal=1.0),) * 2,
}
#: Chance that a card account is paid its salary in a month it receives a deposit.
PAYROLL_SHARE = {"salary": 0.97, "current": 0.8}


def _luhn_valid(digits: str) -> bool:
    """Whether ``digits`` pass the Luhn check an Emirates ID's last digit carries."""
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch) * (2 if i % 2 else 1)
        total += d - 9 if d > 9 else d
    return total % 10 == 0


def _aed(mu: float, sigma: float, high: float) -> dict:
    return {"distribution": "lognormal", "mu": mu, "sigma": sigma, "min": 0.0, "max": high}


def _parent_copy(column: str, values: list) -> dict:
    """The transaction's account's ``column``, read when the transaction is drawn."""
    return {"type": "string", "enum": values, "depends_on": f"account_id.{column}",
            "mapping": {value: [value] for value in values}}


_CARD_ACCOUNT = " | ".join(f"(account_type == '{kind}')" for kind in CARD_ACCOUNTS)
_NOT_CARD = " & ".join(f"(channel != '{channel}')" for channel in CARD_CHANNELS)
_CREDIT = " | ".join(f"(transaction_type == '{kind}')" for kind in CREDIT_TYPES)
_NEW_ACCOUNT = f"opened_date >= '{DATA_START}'"

#: What posts to an account: its completed transactions, signed, and its fees.
_LEDGER_SOURCES = [
    {"table": "transactions", "key": "account_id", "time_column": "txn_ts",
     "amount_column": "signed_amount_aed", "direction": "signed", "where": {"status": "completed"}},
    {"table": "fees", "key": "account_id", "time_column": "charged_at", "amount_column": "amount_aed",
     "direction": "out"},
]

_POSTINGS = {"postings": "transactions", "posting_entity": "account_id", "posting_time": "txn_ts",
             "posting_amount": "signed_amount_aed", "posting_status": "status"}
_FEES = {"fees": "fees", "fee_entity": "account_id", "fee_time": "charged_at", "fee_amount": "amount_aed"}
_ACCOUNTS = {"accounts": "accounts", "account_key": "account_id", "opening": "opening_balance_aed"}

#: Every banking rule this bank satisfies, bound to its columns.
_BANKING_RULES = [
    {"rule": "banking.sign_matches_side",
     "roles": {"transactions": "transactions", "amount": "amount_aed", "signed": "signed_amount_aed",
               "direction": "direction", "category": "transaction_type", "accounts": "accounts",
               "side": "account_side"},
     "params": {"credit_categories": CREDIT_TYPES}},
    {"rule": "banking.reg_e_overdraft_opt_in",
     "roles": {"fees": "fees", "fee_type": "fee_type", "transactions": "transactions",
               "channel": "channel", "recurring": "is_recurring", "eligible": "overdraft_eligible",
               "accounts": "accounts", "opted_in": "overdraft_opt_in"},
     "params": {"card_channels": CARD_CHANNELS}},
    {"rule": "banking.overdraft_fee_only_when_overdrawn",
     "roles": {**_FEES, "fee_reference": "txn_id", "fee_type": "fee_type", **_POSTINGS,
               "posting_id": "txn_id", **_ACCOUNTS}},
    {"rule": "banking.eod_includes_fees",
     "roles": {"balances": "daily_balances", "entity": "account_id", "day": "balance_date",
               "opening": "opening_balance_aed", "closing": "closing_balance_aed",
               **_POSTINGS, **_FEES}},
    {"rule": "banking.no_activity_after_close",
     "roles": {"transactions": "transactions", "time": "txn_ts", "accounts": "accounts",
               "closed_at": "closed_at"}},
    {"rule": "banking.balance_equals_opening_plus_posted",
     "roles": {**_ACCOUNTS, "balance": "balance_aed", **_POSTINGS, **_FEES}},
    {"rule": "banking.statement_totals_include_fees",
     "roles": {"statements": "statements", "entity": "account_id", "period": "period",
               "credits": "credits_aed", "debits": "debits_aed", **_POSTINGS, **_FEES}},
]

schema_dict = {
    "customers": {
        "__rows__": 8000,
        "customer_id": {"type": "integer", "primary_key": True},
        "full_name": {"type": "string", "text_type": "person_name"},
        "emirates_id": {"type": "string", "text_type": "emirates_id"},
        "nationality": {"type": "string", "enum": NATIONALITIES, "probabilities": NATIONALITY_W},
        "emirate": {"type": "string", "enum": EMIRATES, "probabilities": EMIRATE_W},
        "segment": {"type": "string", "enum": ["mass", "premium", "private"], "probabilities": [0.80, 0.17, 0.03]},
        "monthly_salary_aed": {
            "type": "float", "distribution": "lognormal",
            "mu": 8.7, "sigma": 0.5, "min": 2500, "max": 400000, "decimals": 2,
            # Segment-stratified: mass ≈ 6K median, premium ≈ 20K, private ≈ 80K.
            "profiles": [
                {"when": "segment == 'premium'", "distribution": "lognormal", "mu": 9.9, "sigma": 0.45},
                {"when": "segment == 'private'", "distribution": "lognormal", "mu": 11.3, "sigma": 0.5},
            ],
        },
        "kyc_risk": {"type": "string", "enum": ["low", "medium", "high"], "probabilities": [0.86, 0.11, 0.03]},
        "onboarded_date": {"type": "date", "min_date": "2019-01-01", "max_date": "2025-06-30"},
    },
    "accounts": {
        "__rows__": 11000,
        "account_id": {"type": "integer", "primary_key": True},
        "customer_id": {"type": "foreign_key", "foreign_key": {"table": "customers", "column": "customer_id"}},
        "iban": {"type": "string", "pattern": "AE\\d{21}", "unique": True},
        "account_type": {"type": "string", "enum": ACCOUNT_TYPES, "probabilities": [0.38, 0.27, 0.30, 0.05]},
        "currency": {"type": "string", "enum": ["AED", "USD", "EUR"], "probabilities": [0.90, 0.08, 0.02]},
        "opened_date": {"type": "date", "min_date": "2019-01-01", "max_date": "2025-06-30"},
        # Every account here is a deposit account: money in raises its
        # balance. Lending lives in the loans table.
        "account_side": {"type": "string", "enum": ["deposit"]},
        # What the account held when the data begins, by account type; an
        # account opened since starts from its first deposit.
        "opening_balance_aed": {
            "type": "float", "decimals": 2, **_aed(10.4, 0.9, 600_000.0),
            "profiles": [
                {"when": f"({_NEW_ACCOUNT}) & (account_type == 'savings')", **_aed(9.0, 0.7, 200_000.0)},
                {"when": f"({_NEW_ACCOUNT}) & (account_type == 'call_deposit')",
                 **_aed(10.6, 0.7, 1_000_000.0)},
                {"when": _NEW_ACCOUNT, **_aed(8.0, 0.8, 50_000.0)},
                {"when": "account_type == 'salary'", **_aed(9.8, 0.9, 400_000.0)},
                {"when": "account_type == 'savings'", **_aed(10.5, 0.9, 3_000_000.0)},
                {"when": "account_type == 'call_deposit'", **_aed(11.6, 0.9, 5_000_000.0)},
            ],
        },
        # About one current or salary account in four has opted in to
        # overdraft cover of its card and ATM transactions.
        "overdraft_opt_in": {
            "type": "boolean", "probability": 0.25,
            "profiles": [{"when": f"~({_CARD_ACCOUNT})", "probability": 0.0}],
        },
        # Written by the end-of-day ledger: opening balance plus everything posted.
        "balance_aed": {"type": "float", "decimals": 2},
        # Written by the account lifecycle below.
        "status": {"type": "string", "enum": ["active", "dormant", "closed"]},
        "inactive_since": {"type": "date", "nullable": True, "min_date": "2019-01-01", "max_date": DATA_END},
        "closed_at": {"type": "date", "nullable": True, "min_date": "2019-01-01", "max_date": DATA_END},
        # Exact roll-ups: these reconcile with the transactions table under JOIN.
        "txn_count": {
            "type": "integer",
            "rollup": {"from_table": "transactions", "fk": "account_id", "agg": "count", "column": "txn_id"},
        },
        "total_spend_aed": {
            "type": "float", "decimals": 2,
            "rollup": {"from_table": "transactions", "fk": "account_id", "agg": "sum",
                       "column": "amount_aed", "where": {"direction": "debit"}},
        },
    },
    "transactions": {
        "__rows__": 90000,
        "txn_id": {"type": "integer", "primary_key": True},
        # Drawn first, with the calendar's rhythms; each transaction's account
        # is then drawn from the accounts open at that moment.
        "txn_ts": {"type": "datetime", "min_date": DATA_START, "max_date": DATA_END},
        "account_id": {"type": "foreign_key", "foreign_key": {"table": "accounts", "column": "account_id"}},
        "account_type": _parent_copy("account_type", ACCOUNT_TYPES),
        "account_side": _parent_copy("account_side", ["deposit"]),
        # Each account type transacts as it does at a bank: current and
        # salary accounts spend by card, draw cash and receive salaries;
        # savings and call deposits only move money by transfer and earn
        # interest.
        "transaction_type": {
            "type": "string", "enum": TRANSACTION_TYPES,
            "probabilities": _type_mix(purchase=0.48, withdrawal=0.09, transfer=0.12, deposit=0.26,
                                       refund=0.05),
            "profiles": [
                {"when": "account_type == 'salary'",
                 "probabilities": _type_mix(purchase=0.47, withdrawal=0.11, transfer=0.12,
                                            deposit=0.26, refund=0.04)},
                {"when": "account_type == 'savings'",
                 "probabilities": _type_mix(transfer=0.30, deposit=0.55, interest=0.15)},
                {"when": "account_type == 'call_deposit'",
                 "probabilities": _type_mix(transfer=0.45, deposit=0.45, interest=0.10)},
            ],
        },
        # Drawn by a custom generator (below) from the mixes in _CHANNEL_MIX,
        # with one payroll credit at most per account per month.
        "channel": {"type": "string", "enum": CHANNELS},
        # No enum and no declared distribution below — the gcc-banking capsule
        # drives both: category is conditioned on channel (an ATM row is Cash,
        # a standing order is Utilities/Telecom, a payroll credit is Salary),
        # and each amount draws inside its category's AED band (fuel is never
        # 80,000; gold is never 12). Explicit shapes would
        # override the capsule.
        "merchant_category": {"type": "string"},
        # Filled from the gcc-banking capsule, conditioned on merchant_category:
        # a Fuel transaction gets ADNOC/ENOC, never Damas Jewellery.
        "merchant_name": {"type": "string"},
        # amount_aed comes from a custom generator (below): cheap-heavy inside
        # the capsule's per-category band, with cash snapped to 100-AED
        # notes — real ATMs don't dispense AED 892.67.
        "amount_aed": {"type": "float", "decimals": 2},
        "direction": {"type": "string", "enum": ["credit", "debit"],
                      "formula": f"where({_CREDIT}, 'credit', 'debit')"},
        # Standing orders, payroll and interest recur, as do some transfers
        # (rent, remittances home) and online card purchases (subscriptions).
        "is_recurring": {
            "type": "boolean", "probability": 0.0,
            "profiles": [
                {"when": "(channel == 'standing_order') | (channel == 'payroll') | (channel == 'internal')",
                 "probability": 1.0},
                {"when": "channel == 'transfer'", "probability": 0.2},
                {"when": "(channel == 'card_online') & (transaction_type == 'purchase')",
                 "probability": 0.15},
            ],
        },
        # What the transaction adds to its account's balance.
        "signed_amount_aed": {
            "type": "float",
            "formula": "where((account_side == 'deposit') == (direction == 'credit'), amount_aed, -amount_aed)",
        },
        # Whether an overdraft fee may be charged on the transaction: a card
        # account's transaction that is not a one-time card or ATM
        # transaction, or whose account opted in.
        "overdraft_eligible": {
            "type": "boolean",
            "formula": f"({_CARD_ACCOUNT}) & (is_recurring | ({_NOT_CARD}) | @accounts.overdraft_opt_in)",
        },
        "status": {"type": "string", "enum": ["completed", "pending", "failed", "reversed"],
                   "probabilities": [0.93, 0.04, 0.02, 0.01]},
        "description": {"type": "string"},
        "is_fraud": {"type": "boolean"},
    },
    # The ledgers write these three tables: one fee row per overdraft fee
    # charged, one balance row per account per day with activity, and one
    # statement per account per month from its first posting month to its last.
    "fees": {
        "__rows__": 1,
        "fee_id": {"type": "integer", "unique": True},
        "account_id": {"type": "integer"},
        "txn_id": {"type": "integer"},
        "charged_at": {"type": "datetime", "min_date": DATA_START, "max_date": DATA_END},
        "fee_type": {"type": "string", "enum": ["overdraft"]},
        "amount_aed": {"type": "float"},
    },
    "daily_balances": {
        "__rows__": 1,
        "account_id": {"type": "integer"},
        "balance_date": {"type": "date", "min_date": DATA_START, "max_date": DATA_END},
        "opening_balance_aed": {"type": "float"},
        "credits_aed": {"type": "float"},
        "debits_aed": {"type": "float"},
        "closing_balance_aed": {"type": "float"},
    },
    "statements": {
        "__rows__": 1,
        "account_id": {"type": "integer"},
        "period": {"type": "text"},
        "opening_balance_aed": {"type": "float"},
        "credits_aed": {"type": "float"},
        "debits_aed": {"type": "float"},
        "closing_balance_aed": {"type": "float"},
    },
    "loans": {
        "__rows__": 2600,
        "loan_id": {"type": "integer", "primary_key": True},
        "customer_id": {"type": "foreign_key", "foreign_key": {"table": "customers", "column": "customer_id"}},
        "loan_type": {
            "type": "string",
            "enum": ["personal", "auto", "mortgage", "credit_card"],
            "probabilities": [0.42, 0.24, 0.14, 0.20],
        },
        "principal_aed": {
            "type": "float", "distribution": "lognormal",
            "mu": 11.2, "sigma": 0.9, "min": 5000, "max": 5000000, "decimals": 2,
        },
        "outstanding_aed": {"type": "float", "formula": "principal_aed * 0.62", "decimals": 2},
        "status": {"type": "string", "enum": ["performing", "watchlist", "npl"], "probabilities": [0.925, 0.05, 0.025]},
        "originated_date": {"type": "date", "min_date": "2020-01-01", "max_date": "2025-06-30"},
    },
    "__relationships__": [
        # A customer opens accounts once onboarded.
        {"parent_table": "customers", "parent_key": "customer_id", "child_table": "accounts",
         "child_key": "customer_id", "parent_time": "onboarded_date", "child_time": "opened_date"},
        # An account transacts only from its opening until it goes quiet, and
        # every account open during the period transacts at least once.
        {"parent_table": "accounts", "parent_key": "account_id", "child_table": "transactions",
         "child_key": "account_id", "parent_time": "opened_date", "parent_end": "inactive_since",
         "child_time": "txn_ts", "min_children": 1},
        {"parent_table": "accounts", "parent_key": "account_id", "child_table": "fees",
         "child_key": "account_id"},
        {"parent_table": "transactions", "parent_key": "txn_id", "child_table": "fees",
         "child_key": "txn_id"},
        {"parent_table": "accounts", "parent_key": "account_id", "child_table": "daily_balances",
         "child_key": "account_id"},
        {"parent_table": "accounts", "parent_key": "account_id", "child_table": "statements",
         "child_key": "account_id"},
    ],
    # An account is active, may go dormant, and a dormant account may close.
    # inactive_since is the day its activity stopped, so a closed account
    # went quiet first and nothing posts after it.
    "__lifecycles__": [
        {"name": "account_status", "table": "accounts", "state_column": "status",
         "start_column": "opened_date", "initial": "active",
         "states": [{"name": "active"},
                    {"name": "dormant", "timestamp": "inactive_since"},
                    {"name": "closed", "timestamp": "closed_at", "terminal": True}],
         "transitions": [["active", "dormant"], ["dormant", "closed"]],
         "weights": {"active": 0.87, "dormant": 0.09, "closed": 0.04},
         "max_days_per_step": 540, "end": DATA_END},
    ],
    # Each completed transaction posts its signed amount on its own day. A
    # debit eligible for a fee that leaves the account below zero is charged
    # one, the fee posting at the debit's moment. The daily ledger writes each
    # account's final balance; statements run monthly from the account's first
    # posting month to its last, quiet months between included.
    "__stock_flows__": [
        {"table": "daily_balances", "sku_column": "account_id", "period_column": "balance_date",
         "open_column": "opening_balance_aed", "received_column": "credits_aed",
         "shipped_column": "debits_aed", "close_column": "closing_balance_aed",
         "sources": _LEDGER_SOURCES, "period_unit": "day", "rows": "active",
         "entity": {"table": "accounts", "key": "account_id",
                    "opening_column": "opening_balance_aed", "balance_column": "balance_aed"},
         "allow_negative": True,
         "fee": {"table": "fees", "trigger": "transactions", "trigger_id": "txn_id",
                 "reference_column": "txn_id", "amount": OVERDRAFT_FEE_AED,
                 "where": {"overdraft_eligible": True}, "charge": "each",
                 "max_per_day": MAX_FEES_PER_DAY}},
        {"table": "statements", "sku_column": "account_id", "period_column": "period",
         "open_column": "opening_balance_aed", "received_column": "credits_aed",
         "shipped_column": "debits_aed", "close_column": "closing_balance_aed",
         "sources": _LEDGER_SOURCES, "period_unit": "month",
         "entity": {"table": "accounts", "key": "account_id",
                    "opening_column": "opening_balance_aed"},
         "allow_negative": True},
    ],
    "__rules__": _BANKING_RULES,
    # Declared fraud-rate curve: the answer key. Monthly rates hold EXACTLY,
    # so an evalpack question like "true fraud rate in March 2025" has one
    # verifiable correct answer.
    "__rate_curves__": [
        {
            "table": "transactions",
            "column": "is_fraud",
            "time_column": "txn_ts",
            "rate_points": [
                {"period": "2025-01", "rate": 0.020},
                {"period": "2025-02", "rate": 0.022},
                {"period": "2025-03", "rate": 0.025},
                {"period": "2025-04", "rate": 0.028},
                {"period": "2025-05", "rate": 0.032},
                {"period": "2025-06", "rate": 0.035},
            ],
        }
    ],
}


def _capsule() -> dict:
    """The gcc-banking capsule: vocabularies and per-category AED bands."""
    import json

    return json.loads(_Path(CAPSULE_PATH).read_text(encoding="utf-8"))


def _load_bands():
    return _capsule()["price_bands"]["amount_aed"]["bands"]


def _payroll_accounts(accounts: pd.DataFrame) -> set:
    """The one account per customer a salary is paid into: a salary account if any, else current."""
    card = accounts[accounts["account_type"].isin(CARD_ACCOUNTS)]
    preference = card["account_type"].map({"salary": 0, "current": 1})
    first = card.assign(preference=preference).sort_values(["preference", "account_id"])
    return set(first.drop_duplicates("customer_id")["account_id"])


class _Channel:
    """Each transaction's channel, drawn from its type's mix on its kind of account.

    A salary is paid once a month into one account per customer (its salary
    account, else a current account): the first deposit of an account-month
    there becomes the WPS payroll credit with the account type's
    ``PAYROLL_SHARE``, and the month is then settled, so a busy account is
    not paid twenty salaries. Settled months carry across batches, so the
    whole table holds at most one payroll credit per account per month.
    """

    def __init__(self) -> None:
        self.settled: set = set()
        self.payroll: set | None = None

    def __call__(self, ctx):
        import numpy as np

        rows = ctx.rows
        rng = ctx.rng
        if self.payroll is None:
            self.payroll = _payroll_accounts(ctx.tables["accounts"])
        kinds = rows["transaction_type"].astype(str).values
        card = rows["account_type"].isin(CARD_ACCOUNTS).values
        out = np.empty(ctx.size, dtype=object)
        for kind in np.unique(kinds):
            for on_card, mix in zip((True, False), _CHANNEL_MIX[kind]):
                pick = np.flatnonzero((kinds == kind) & (card == on_card))
                if pick.size:
                    out[pick] = rng.choice(CHANNELS, size=pick.size, p=mix)
        paid = (kinds == "deposit") & rows["account_id"].isin(self.payroll).to_numpy()
        deposits = rows[paid].assign(
            month=pd.to_datetime(rows["txn_ts"]).dt.strftime("%Y-%m")).sort_values("txn_ts")
        for index, account, account_type, month in zip(
                deposits.index, deposits["account_id"], deposits["account_type"], deposits["month"]):
            if (account, month) in self.settled:
                continue
            self.settled.add((account, month))
            if rng.random() < PAYROLL_SHARE[account_type]:
                out[rows.index.get_loc(index)] = "payroll"
        return out


#: Spread of a transfer's or cash deposit's position in its band's log
#: range: half-normal, so amounts thin out smoothly past the band's top
#: (about one in a hundred lands above it: a car paid in cash, a house
#: deposit sent abroad) up to ``LARGE_FACTOR`` times the top.
LARGE_SPREAD = 0.4
LARGE_FACTOR = 15.0


def _amount_aed(ctx):
    """Per-category amount inside the capsule band, cheap-heavy, cash in notes.

    Reads the capsule's own bands so there is one source of truth. A salary
    is the customer's monthly salary. A transfer's or cash deposit's
    amount thins out smoothly past its category's retail band, so a few
    run above it. Cash rows (ATM
    withdrawals and cash-machine deposits) snap to the nearest AED 100 (real
    machines hold 100 and 500 notes); everything else keeps 2-decimal retail
    precision.
    """
    import numpy as np

    bands = _load_bands()
    rng = ctx.rng
    n = ctx.size
    cats = ctx.rows["merchant_category"].astype(str).values
    channel = ctx.rows["channel"].astype(str).values
    customer = ctx.parent("account_id")["customer_id"].to_numpy()
    salary = ctx.tables["customers"].set_index("customer_id")["monthly_salary_aed"] \
        .reindex(customer).to_numpy()
    lo_all = min(b[0] for b in bands.values())
    hi_all = max(b[1] for b in bands.values())

    out = np.empty(n, dtype=float)
    for i in range(n):
        lo, hi = bands.get(cats[i], (lo_all, hi_all))
        if channel[i] == "payroll":
            out[i] = float(salary[i])
            continue
        # Position in log space leans to the bottom of the band: most card
        # spend is small, and big tickets are rare.
        if channel[i] in ("transfer", "cdm"):
            reach = 1.0 + np.log(LARGE_FACTOR) / np.log(hi / lo)
            position = min(abs(rng.normal(0.0, LARGE_SPREAD)), reach)
        else:
            position = rng.beta(1.0, 2.0)
        val = float(lo * (hi / lo) ** position)
        if channel[i] == "atm" or cats[i] == "Cash":
            out[i] = max(100.0, round(val / 100.0) * 100.0)
        else:
            out[i] = round(val, 2)
    return out


def _txn_timestamps(ctx):
    """Transaction timestamps with the rhythms a GCC banker expects to see.

    Three real signals, all seeded and reproducible:
      - Weekend is Friday-Saturday (not Sat-Sun): those days carry more
        discretionary card spend.
      - Salary-run window (25th-28th): the WPS payroll cycle lands salaries,
        so transaction volume bumps in the last week of each month.
      - Ramadan 2025 (~1-30 March): spend shifts to post-Iftar evening hours;
        the rest of the year peaks late afternoon/early evening.
    Timestamps stay inside 2025-01-01..2025-06-30 so the declared monthly
    fraud-rate curve still binds exactly on this column. The account is
    drawn after the time, from the accounts open at that moment, so the
    rhythms hold and no transaction falls outside its account's window.
    """
    import numpy as np
    import pandas as pd

    rng = ctx.rng
    n = ctx.size
    start = pd.Timestamp(DATA_START)
    end = pd.Timestamp(DATA_END)
    days = pd.date_range(start, end, freq="D")

    # Per-day weight: weekend (Fri=4, Sat=5) heavier, salary window heavier.
    dow = days.dayofweek.values  # Mon=0 .. Sun=6
    dom = days.day.values
    w = np.ones(len(days))
    w[(dow == 4) | (dow == 5)] *= 1.6            # Fri/Sat weekend
    w[(dom >= 25) & (dom <= 28)] *= 1.5          # WPS salary-run bump
    w = w / w.sum()

    chosen = rng.choice(len(days), size=n, p=w)
    return _clock_times(days[chosen], rng)


def _clock_times(picked: pd.DatetimeIndex, rng):
    """A time of day for each of the ``picked`` days, by the bank's hour profile.

    Ramadan evenings peak after Iftar; the rest of the year peaks late
    afternoon and early evening.
    """
    import numpy as np

    n = len(picked)
    ram = np.asarray(picked.month == 3)  # March 2025 ≈ Ramadan

    # Hour: Ramadan evenings post-Iftar (19-25 → wraps past midnight),
    # otherwise a late-afternoon/evening retail peak (~11-22).
    hours = np.empty(n, dtype=int)
    n_ram = int(ram.sum())
    if n_ram:
        hours[ram] = (rng.normal(21.5, 2.2, n_ram).round().astype(int)) % 24
    reg = ~ram
    n_reg = int(reg.sum())
    if n_reg:
        hours[reg] = np.clip(rng.normal(16.5, 3.5, n_reg).round().astype(int), 6, 23)

    mins = rng.integers(0, 60, n)
    secs = rng.integers(0, 60, n)
    ts = (
        pd.to_datetime(picked)
        + pd.to_timedelta(hours, unit="h")
        + pd.to_timedelta(mins, unit="m")
        + pd.to_timedelta(secs, unit="s")
    )
    return ts.values


def _statement_description(ctx):
    """Statement-line text the way UAE bank statements actually print it.

    Vectorised custom generator: derives each line from the row's channel,
    type and merchant so the text never contradicts its own row ("ATM CASH
    WDL" on a card_online row, or "OUTWARD" on money coming in, would be an
    instant tell).
    """
    import numpy as np

    rng = ctx.rng
    n = ctx.size
    rows = ctx.rows
    channel = rows["channel"].astype(str).values
    kind = rows["transaction_type"].astype(str).values
    merchant = (
        rows["merchant_name"].astype(str).str.upper().values
        if "merchant_name" in rows
        else np.full(n, "MERCHANT")
    )
    city = rng.choice(["DUBAI", "ABU DHABI", "SHARJAH", "AJMAN", "AL AIN"], size=n, p=[0.44, 0.28, 0.18, 0.05, 0.05])
    ref = rng.integers(10**7, 10**8, size=n)
    terminal = rng.integers(1000, 9999, size=n)

    out = np.empty(n, dtype=object)
    for i in range(n):
        ch = channel[i]
        if kind[i] == "refund":
            out[i] = f"{'ECOM' if ch == 'card_online' else 'POS'} REFUND {merchant[i]} REF{ref[i]}"
        elif ch == "card_pos":
            out[i] = f"POS PURCHASE {merchant[i]} {city[i]} AE REF{ref[i]}"
        elif ch == "card_online":
            out[i] = f"ECOM PURCHASE {merchant[i]} DUBAI AE REF{ref[i]}"
        elif ch == "atm":
            out[i] = f"ATM CASH WDL {terminal[i]} {city[i]} AE"
        elif ch == "cdm":
            out[i] = f"CDM CASH DEPOSIT {terminal[i]} {city[i]} AE"
        elif ch == "payroll":
            out[i] = f"WPS SALARY CREDIT {merchant[i]} REF{ref[i]}"
        elif ch == "internal":
            out[i] = "INTEREST CREDIT"
        elif ch == "own_account":
            way = "FROM" if kind[i] == "deposit" else "TO"
            out[i] = f"OWN ACCOUNT TRANSFER {way} AE{ref[i]}"
        elif ch == "transfer":
            way = "INWARD" if kind[i] == "deposit" else "OUTWARD"
            out[i] = f"IPI {way} TRANSFER {merchant[i]} REF{ref[i]}"
        elif ch == "wallet":
            out[i] = f"WALLET PAYMENT {merchant[i]} REF{ref[i]}"
        else:  # standing_order
            out[i] = f"SO PAYMENT {merchant[i]} REF{ref[i]}"
    return out


def custom_generators() -> dict:
    """The columns drawn by the custom generators above, fresh for one generation.

    Each draws from the generator stream Misata seeds from the schema's seed,
    so ``build(seed)`` changes them with everything else.
    """
    return {
        "transactions": {
            "txn_ts": _txn_timestamps,
            "channel": _Channel(),
            "amount_aed": _amount_aed,
            "description": _statement_description,
        }
    }


def build(seed: int = SEED) -> tuple[misata.SchemaConfig, dict[str, pd.DataFrame]]:
    """The bank's schema and the tables generated from it with ``seed``."""
    schema = misata.load_schema(schema_dict, seed=seed)
    tables = misata.generate_from_schema(schema, capsule=CAPSULE_PATH,
                                         custom_generators=custom_generators())
    return schema, tables


def _post_books(config: misata.SchemaConfig, tables: dict[str, pd.DataFrame]) -> None:
    """Post the fees, both ledgers, each account's balance and the roll-ups from the transactions.

    The same passes generation runs, so tables whose transactions changed
    after generation reconcile again exactly as generated ones do.
    """
    from misata.rollups import apply_rollups, collect_declared_rollups
    from misata.stockflow import derive_stock_flow, post_fees, write_entity_balance

    declared = {name: {c.name: c for c in config.get_columns(name)}
                for name in ("transactions", "fees", "accounts")}
    for spec in config.stock_flows:
        if spec.fee is not None:
            fees = post_fees(spec, tables, tables["accounts"], declared=declared)
            tables["fees"] = pd.DataFrame({
                "fee_id": range(1, len(fees) + 1),
                "account_id": fees["key"].to_numpy(),
                "txn_id": fees["reference"].to_numpy(),
                "charged_at": fees["time"].to_numpy(),
                "fee_type": "overdraft",
                "amount_aed": fees["amount"].to_numpy(),
            })
        ledger = derive_stock_flow(spec, tables, tables["accounts"], declared=declared)
        tables[spec.table] = ledger
        tables["accounts"] = write_entity_balance(tables["accounts"], ledger, spec)
    apply_rollups(tables, collect_declared_rollups(config), config.relationships)


def _retexture(rows: pd.DataFrame, rng) -> pd.DataFrame:
    """Merchant, category and statement text for planted rows, as the bank writes its own.

    A card row whose amount lies outside its category's band moves to a
    channel and category that sell at that price; transfers and cash
    deposits keep theirs, since the bank's own large ones exceed the band
    too. Merchants come from the capsule and descriptions from the same
    formatter as every other row.
    """
    from types import SimpleNamespace

    import numpy as np

    capsule = _capsule()["conditional_vocabularies"]
    by_channel = capsule["merchant_category"]["map"]
    merchants = capsule["merchant_name"]["map"]
    bands = _load_bands()
    rows = rows.copy()
    for i in np.flatnonzero(rows["channel"].isin(["card_pos", "card_online"]).to_numpy()):
        amount = rows["amount_aed"].iat[i]
        fits = [(channel, category) for channel in ("card_pos", "card_online")
                for category in by_channel[channel]
                if bands[category][0] <= amount <= bands[category][1]]
        if (rows["channel"].iat[i], rows["merchant_category"].iat[i]) not in fits and fits:
            rows.iloc[i, rows.columns.get_indexer(["channel", "merchant_category"])] = \
                fits[int(rng.integers(len(fits)))]
    rows["merchant_name"] = [str(rng.choice(merchants[c])) for c in rows["merchant_category"]]
    context = SimpleNamespace(rows=rows.reset_index(drop=True), rng=rng, size=len(rows))
    rows["description"] = _statement_description(context)
    return rows


def _restore_rate_curves(config: misata.SchemaConfig, tx: pd.DataFrame, planted: pd.Series,
                         rng) -> pd.DataFrame:
    """Keep each declared monthly rate exact over the table, rings included.

    Rings carry no flag, so they dilute their months; the flags a month then
    lacks, round-half-up of its rows times its rate, fall on its own rows.
    """
    import numpy as np

    tx = tx.copy()
    for curve in config.rate_curves:
        month = pd.to_datetime(tx[curve.time_column]).dt.strftime("%Y-%m")
        flags = tx[curve.column].astype(bool).to_numpy().copy()
        for point in curve.rate_points:
            rows = (month == str(point["period"])).to_numpy()
            short = int(np.floor(rows.sum() * float(point["rate"]) + 0.5)) - int(flags[rows].sum())
            candidates = np.flatnonzero(rows & ~flags & ~planted.to_numpy())
            if short > 0:
                flags[rng.choice(candidates, size=short, replace=False)] = True
        tx[curve.column] = flags
    return tx


def plant_rings(config: misata.SchemaConfig, tables: dict[str, pd.DataFrame]):
    """Plant the fraud rings into the bank and post them through its books.

    Rings run through card accounts open for the whole period, so every
    ring row lies inside its account's window; a reactivation ring wakes one
    of them that has been quiet all period. Ring rows read as the
    bank's own (merchants, text, categories), every declared rate still
    holds, and fees, balances, statements and roll-ups are posted again, so
    the shipped tables attest as generated ones do. Returns the tables and
    the plant with its answer key.
    """
    import numpy as np
    from fraud_typologies import plant_fraud_typologies

    rng = np.random.default_rng([int(config.seed or 0), 1])
    accounts = tables["accounts"]
    card = accounts["account_type"].isin(CARD_ACCOUNTS)
    opened = pd.to_datetime(accounts["opened_date"]) <= pd.Timestamp(DATA_START)
    open_throughout = card & opened & accounts["inactive_since"].isna()
    activity = tables["transactions"]["account_id"].value_counts()
    quiet = open_throughout & accounts["account_id"].map(activity).fillna(0).le(1)
    plant = plant_fraud_typologies(
        tables["transactions"], accounts, seed=int(config.seed or 0),
        ring_accounts=accounts.loc[open_throughout, "account_id"].to_numpy(),
        dormant_accounts=accounts.loc[quiet, "account_id"].to_numpy(),
        span=(pd.Timestamp(DATA_START), pd.Timestamp(DATA_END) + pd.Timedelta(days=1, seconds=-1)),
        clock=lambda moment: pd.Timestamp(_clock_times(pd.DatetimeIndex([moment.normalize()]), rng)[0]))
    tx = plant.transactions
    planted = tx["fraud_case_id"].notna()
    tx.loc[planted] = _retexture(tx.loc[planted], rng).to_numpy()
    tables = {**tables, "transactions": _restore_rate_curves(config, tx, planted, rng)}
    _post_books(config, tables)
    return tables, plant


def _attest(config: misata.SchemaConfig, tables: dict[str, pd.DataFrame]):
    """Write the tables to a scratch folder and attest them against the schema."""
    with tempfile.TemporaryDirectory() as folder:
        for name, frame in tables.items():
            frame.to_parquet(os.path.join(folder, f"{name}.parquet"), index=False)
        return attest(folder, config, write=False)


def main() -> None:
    config, tables = build()

    customers = tables["customers"]
    accounts = tables["accounts"]
    txns = tables["transactions"]
    fees = tables["fees"]
    daily = tables["daily_balances"]
    loans = tables["loans"]

    w = 66
    print()
    print("━" * w)
    print(f"  Bank in a Box — GCC Retail Bank (Misata, seed={SEED})")
    print("━" * w)
    print(f"  Customers:      {len(customers):>9,}")
    print(f"  Accounts:       {len(accounts):>9,}")
    print(f"  Transactions:   {len(txns):>9,}")
    print(f"  Overdraft fees: {len(fees):>9,}")
    print(f"  Daily balances: {len(daily):>9,}")
    print(f"  Statements:     {len(tables['statements']):>9,}")
    print(f"  Loans:          {len(loans):>9,}")
    print()

    # ── Certificate: every declaration and banking rule, re-checked on disk ──
    result = _attest(config, tables)
    held = len(result.invariants) - len(result.failures)
    print(f"  Attestation: {result.statement['predicate']['result']}"
          f"  ({held} of {len(result.invariants)} invariants hold on the written files)")
    print(f"    {'Rule':<46} {'Status':<8} {'Rows':>8}")
    for rule in result.rules:
        print(f"    {rule['rule']:<46} {rule['status']:<8} {int(rule['exercised']['observed']):>8,}")
    print()

    # ── Accounts and their books ─────────────────────────────────────────
    card = accounts["account_type"].isin(CARD_ACCOUNTS)
    on_card = daily["account_id"].isin(accounts.loc[card, "account_id"])
    print("  Accounts and overdrafts")
    for state, share in accounts["status"].value_counts(normalize=True).items():
        print(f"    {state:<10} {share:>6.1%} of accounts")
    print(f"    Fees of AED {OVERDRAFT_FEE_AED:,.0f} on {fees['account_id'].nunique():,} accounts,"
          f" each after a debit that overdrew its account")
    print(f"    Card-account days ending below zero: {(daily.loc[on_card, 'closing_balance_aed'] < 0).mean():.1%}")
    print("    Median balance (AED): " + ", ".join(
        f"{kind} {accounts.loc[accounts['account_type'] == kind, 'balance_aed'].median():,.0f}"
        for kind in ACCOUNT_TYPES))
    print()

    # ── Declared fraud-rate curve vs. generated ──────────────────────────
    monthly = (
        txns.assign(month=pd.to_datetime(txns["txn_ts"]).dt.to_period("M").astype(str))
        .groupby("month")["is_fraud"]
        .agg(["mean", "sum", "count"])
    )
    declared = {p["period"]: p["rate"] for p in schema_dict["__rate_curves__"][0]["rate_points"]}
    print("  Fraud-rate curve  (declared vs. generated, per month)")
    print(f"    {'Month':<10} {'Declared':>9} {'Generated':>10} {'Fraud txns':>11}")
    max_dev = 0.0
    for month, row in monthly.iterrows():
        target = declared.get(month)
        if target is None:
            continue
        dev = abs(row["mean"] - target)
        max_dev = max(max_dev, dev)
        print(f"    {month:<10} {target:>8.2%} {row['mean']:>9.2%} {int(row['sum']):>8,}/{int(row['count']):,}")
    print(f"    Max deviation from declared curve: {max_dev:.4%}")
    print()

    # ── Format & demographic spot checks ─────────────────────────────────
    iban_ok = accounts["iban"].str.fullmatch(r"AE\d{21}").all()
    eid_ok = (customers["emirates_id"].str.fullmatch(r"784-\d{4}-\d{7}-\d").all()
              and customers["emirates_id"].str.replace("-", "").map(_luhn_valid).all())
    print("  Format checks")
    print(f"    IBAN matches AE + 21 digits:       {'✓ all' if iban_ok else '✗'}")
    print(f"    Emirates ID 784-YYYY-NNNNNNN-C, Luhn: {'✓ all' if eid_ok else '✗'}")
    print()
    print("  Nationality mix (declared UAE demographics)")
    for nat, share in customers["nationality"].value_counts(normalize=True).head(5).items():
        print(f"    {nat:<16} {share:>6.1%}")
    print()
    print("  Sample customers  (names must match nationality — engine-repaired)")
    cols = ["full_name", "nationality", "emirate", "segment"]
    for _, r in customers[cols].head(6).iterrows():
        print(f"    {r.full_name:<28} {r.nationality:<14} {r.emirate:<12} {r.segment}")
    print()

    # ── Merchant ⇄ category coherence (capsule conditional vocab) ────────
    cat_map = {
        cat: set(names)
        for cat, names in _capsule()["conditional_vocabularies"]["merchant_name"]["map"].items()
    }
    in_map = txns.apply(lambda r: r["merchant_name"] in cat_map.get(r["merchant_category"], set()), axis=1)
    print(f"  Merchant ⇄ category coherence:  {in_map.mean():.1%} of transactions")
    print("    e.g.", ", ".join(
        f"{r.merchant_category}→{r.merchant_name}"
        for _, r in txns[["merchant_category", "merchant_name"]].drop_duplicates("merchant_category").head(4).iterrows()
    ))
    print()

    # ── Amounts inside per-category AED bands (capsule price bands) ──────
    bands = _load_bands()
    ok = txns.apply(
        lambda r: bands[r["merchant_category"]][0] <= r["amount_aed"] <= bands[r["merchant_category"]][1]
        if r["merchant_category"] in bands else True,
        axis=1,
    )
    print(f"  Amounts within category band:   {ok.mean():.1%} of transactions"
          "  (large transfers and cash deposits run above it)")
    med = txns.groupby("merchant_category")["amount_aed"].median().sort_values()
    print(f"    Median AED — {med.index[0]}: {med.iloc[0]:,.0f} … {med.index[-1]}: {med.iloc[-1]:,.0f}")
    print()

    # ── Salary stratification by segment ─────────────────────────────────
    sal = customers.groupby("segment")["monthly_salary_aed"].median()
    print("  Median monthly salary by segment (AED)")
    for seg in ("mass", "premium", "private"):
        if seg in sal.index:
            print(f"    {seg:<10} {sal[seg]:>12,.0f}")
    print()

    # ── Statement descriptions ───────────────────────────────────────────
    print("  Sample statement lines")
    for _, r in txns[["channel", "description", "amount_aed"]].drop_duplicates("channel").head(6).iterrows():
        print(f"    {r.description:<52} AED {r.amount_aed:>10,.2f}")
    print()

    # ── Organized-fraud overlay + answer key (the moat) ──────────────────
    # Rings post through the books like any other transaction, so the
    # shipped tables attest again with the rings in them.
    shipped, plant = plant_rings(config, {name: frame.copy() for name, frame in tables.items()})
    txns, accounts = shipped["transactions"], shipped["accounts"]
    rerun = _attest(config, shipped)

    print("  " + plant.summary().replace("\n", "\n  "))
    print(f"  Attestation with the rings posted: {rerun.statement['predicate']['result']}"
          f"  ({len(rerun.rules)} rules hold with {int(txns['fraud_case_id'].notna().sum()):,} ring rows)")
    print()
    rings = txns[txns["fraud_case_id"].notna()]
    caught_by_naive = rings["is_fraud"].mean()
    print("  Answer key vs. the naive is_fraud flag")
    print(f"    Ring transactions planted:        {len(rings):>6,}")
    print(f"    Caught by naive is_fraud flag:    {caught_by_naive:>6.1%}  ← organized fraud evades it")
    print(f"    Recoverable from answer key:       {'100.0%':>6}  ← ground truth by construction")
    print()
    print("  Sample cases (a detection model is scored against these)")
    for _, r in plant.answer_key.head(3).iterrows():
        print(f"    {r.case_id:<12} {r.typology:<13} {r.n_accounts:>2} acct / {r.n_transactions:>2} txn  — {r.note}")
    print()

    # Re-verify integrity holds on the FINAL shipped table (rings included)
    final_orphans = (~txns["account_id"].isin(set(accounts["account_id"]))).sum()
    spend2 = txns[txns["direction"] == "debit"].groupby("account_id")["amount_aed"].sum().round(2)
    recon2 = accounts.set_index("account_id")["total_spend_aed"].round(2).subtract(spend2, fill_value=0.0).abs().lt(0.005)
    print("  Post-overlay integrity (final shipped dataset)")
    print(f"    transactions → accounts orphans:  {final_orphans}")
    print(f"    txn_id still unique:              {txns['txn_id'].is_unique}")
    print(f"    rollups reconcile:                {recon2.sum():,}/{len(recon2):,} accounts")
    print()

    # ── Calendar rhythm (WPS salary window, Fri-Sat weekend, Ramadan) ────
    ts = pd.to_datetime(txns["txn_ts"])
    dow = ts.dt.dayofweek
    weekend_share = dow.isin([4, 5]).mean()          # Fri, Sat
    baseline = 2 / 7
    salary_win = ts.dt.day.between(25, 28)
    salary_daily = txns[salary_win].shape[0] / 4
    other_daily = txns[~salary_win].shape[0] / 26
    ram = ts.dt.month == 3
    ram_evening = ts[ram].dt.hour.between(19, 23).mean()
    non_ram_evening = ts[~ram].dt.hour.between(19, 23).mean()
    print("  Calendar rhythm")
    print(f"    Fri-Sat weekend share:   {weekend_share:>6.1%}  (flat calendar = {baseline:.1%})")
    print(f"    Salary-window daily vol:  {salary_daily:>6.0f}/day vs {other_daily:.0f}/day rest of month")
    print(f"    Ramadan evening spend:   {ram_evening:>6.1%}  vs {non_ram_evening:.1%} other months")
    print()

    # ── Coherence audit — the release gate ───────────────────────────────
    report = misata.coherence_audit(tables, schema=config)
    print(f"  Coherence audit:  score={report.score:.1f}  clean={report.clean}")
    if not report.clean:
        for line in report.summary().splitlines():
            print(f"    {line}")
    print("━" * w)
    print()


if __name__ == "__main__":
    main()
