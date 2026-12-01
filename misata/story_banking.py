"""The fintech template: deposit and credit accounts whose books reconcile.

Accounts open, may go quiet (``dormant``) and close, and transact only while
open. Every completed transaction posts to its account with the sign its
direction and account side give it; an eligible debit that overdraws a
deposit account is charged an overdraft fee; and end-of-day balances,
monthly statements and each account's balance are posted from those rows,
so they agree with the transactions and fees to the cent. The banking rules
the template satisfies are bound by name, so the attestation certificate
lists each one.
"""

from __future__ import annotations

from typing import Any

from misata.schema import (Column, Lifecycle, LifecycleState, Relationship,
                           RuleBinding, StockFlowEntity, StockFlowFee, StockFlowIdentity,
                           StockFlowSource, Table)

#: Transaction types that move money into the account; every other type moves it out.
CREDIT_TYPES = ["deposit", "refund", "payment", "interest"]
#: Channels of ATM and one-time debit card transactions (Regulation E).
CARD_CHANNELS = ["atm", "card_pos", "card_online"]
#: The first day of transactions; an account opened since starts from its first deposit.
DATA_START = "2022-01-01"
#: The last day of the data: no account changes state after it.
DATA_END = "2024-12-31"
#: The overdraft fee, the most common US flat fee.
OVERDRAFT_FEE = 35.0
#: US programmes cap overdraft fees per account per business day.
MAX_FEES_PER_DAY = 3

ACCOUNT_TYPES = ["checking", "savings", "investment", "credit"]
TRANSACTION_TYPES = ["purchase", "transfer", "withdrawal", "deposit", "refund", "payment",
                     "interest"]
#: Transaction type shares (in ``TRANSACTION_TYPES`` order) of every account
#: type but checking, whose shares are the column's own.
_TYPE_SHARES = {
    "savings": [0.0, 0.35, 0.05, 0.42, 0.0, 0.0, 0.18],
    "investment": [0.0, 0.5, 0.0, 0.5, 0.0, 0.0, 0.0],
    "credit": [0.84, 0.0, 0.0, 0.0, 0.04, 0.12, 0.0],
}

_POSTED = {"status": "completed"}
_POSTINGS = {"posting_entity": "account_id", "posting_time": "transaction_date",
             "posting_amount": "signed_amount", "posting_status": "status"}
_FEES = {"fee_entity": "account_id", "fee_time": "fee_date", "fee_amount": "amount"}


def _money(mu: float, sigma: float, low: float, high: float) -> dict[str, Any]:
    return {"distribution": "lognormal", "mu": mu, "sigma": sigma, "min": low, "max": high,
            "decimals": 2}


def account_columns(num_accounts: int) -> list[Column]:
    """Accounts: a side, an opening balance and an opt-in, and a lifecycle's state and times.

    An account's opening balance is what it held when the data begins:
    lognormal by account type for an account opened before, a first deposit
    for one opened since, and for a credit account the amount owed. About
    one checking account in five has opted in to overdraft coverage of card
    and ATM transactions; only a checking account can overdraw. ``balance`` is written
    by the ledger and the lifecycle writes ``status``, ``inactive_since``
    and ``closed_at``.
    """
    new = f"opened_at >= '{DATA_START}'"
    return [
        Column(name="account_id", type="int", unique=True,
               distribution_params={"min": 1, "max": num_accounts + 1}),
        Column(name="customer_id", type="foreign_key"),
        Column(name="account_type", type="categorical", distribution_params={
            "choices": ACCOUNT_TYPES,
            "probabilities": [0.55, 0.22, 0.08, 0.15]}),
        Column(name="opened_at", type="datetime", distribution_params={
            "start": "2016-01-01", "end": "2024-06-30"}),
        Column(name="account_side", type="categorical", distribution_params={
            "choices": ["deposit", "credit"],
            "formula": "where(account_type == 'credit', 'credit', 'deposit')"}),
        Column(name="opening_balance", type="float", distribution_params={
            **_money(7.4, 1.2, 0.0, 250_000.0),
            "profiles": [
                {"when": f"(account_type == 'credit') & ({new})", **_money(5.5, 1.0, 0.0, 5_000.0)},
                {"when": "account_type == 'credit'", **_money(6.9, 1.0, 0.0, 25_000.0)},
                {"when": new, **_money(6.3, 0.9, 0.0, 20_000.0)},
                {"when": "account_type == 'savings'", **_money(8.3, 1.3, 0.0, 500_000.0)},
                {"when": "account_type == 'investment'", **_money(9.4, 1.3, 0.0, 2_000_000.0)},
            ]}),
        Column(name="overdraft_opt_in", type="boolean", distribution_params={
            "probability": 0.2,
            "profiles": [{"when": "account_type != 'checking'", "probability": 0.0}]}),
        Column(name="balance", type="float", distribution_params={"decimals": 2}),
        Column(name="status", type="categorical", distribution_params={
            "choices": ["active", "dormant", "closed"]}),
        Column(name="inactive_since", type="date", nullable=True),
        Column(name="closed_at", type="datetime", nullable=True),
    ]


def account_lifecycle() -> Lifecycle:
    """An account is active, may go quiet, and a quiet account may close.

    ``inactive_since`` is the day the account's activity stopped, so a
    closed account went quiet first and no transaction posts after it.
    """
    return Lifecycle(
        name="account_status", table="accounts", state_column="status",
        start_column="opened_at", initial="active",
        states=[LifecycleState(name="active"),
                LifecycleState(name="dormant", timestamp="inactive_since"),
                LifecycleState(name="closed", timestamp="closed_at", terminal=True)],
        transitions=[("active", "dormant"), ("dormant", "closed")],
        weights={"active": 0.85, "dormant": 0.08, "closed": 0.07},
        max_days_per_step=540, end=DATA_END)


def _parent_copy(column: str, values: list[str]) -> Column:
    """The transaction's account's ``column``, read when the transaction is drawn."""
    return Column(name=column, type="categorical", distribution_params={
        "choices": values, "depends_on": f"account_id.{column}",
        "mapping": {value: [value] for value in values}})


def _by_type(default: dict[str, Any], **per_type: dict[str, Any]) -> dict[str, Any]:
    """``default`` with one profile per transaction type that differs from it."""
    return {**default, "profiles": [{"when": f"transaction_type == '{kind}'", **params}
                                    for kind, params in per_type.items()]}


def transaction_columns(num_transactions: int) -> list[Column]:
    """Transactions: a type, its direction and channel, and the amount it posts.

    Each account type transacts as it does at a bank: a checking account
    buys by card, withdraws cash, transfers, receives deposits and refunds;
    a savings account receives deposits and interest, transfers out and
    rarely withdraws cash; an investment account only moves money in and
    out by transfer; a credit account mostly buys and is paid down. Amounts
    follow the type (card purchases in tens of dollars, deposits in the
    hundreds to thousands, interest in dollars); cash comes from ATMs,
    transfers move by transfer or standing order, deposits and payments
    arrive by transfer, and interest is credited internally. A standing
    order and interest recur, as do some online card purchases
    (subscriptions) and transfers (payroll, rent, autopay).
    ``signed_amount`` is what the transaction adds to its account's
    balance, and ``overdraft_eligible`` says whether an overdraft fee may be
    charged on it: a checking account's transaction that is not a one-time
    card or ATM transaction, or whose account opted in.

    The time and the account come first, since the account is drawn from
    those open at the time and the type and amount follow its account.
    """
    card = " & ".join(f"(channel != '{c}')" for c in CARD_CHANNELS)
    credit = " | ".join(f"(transaction_type == '{kind}')" for kind in CREDIT_TYPES)
    return [
        Column(name="transaction_id", type="int", unique=True,
               distribution_params={"min": 1, "max": num_transactions + 1}),
        Column(name="transaction_date", type="date", distribution_params={
            "start": DATA_START, "end": DATA_END}),
        Column(name="account_id", type="foreign_key"),
        _parent_copy("account_type", ACCOUNT_TYPES),
        _parent_copy("account_side", ["deposit", "credit"]),
        Column(name="transaction_type", type="categorical", distribution_params={
            "choices": TRANSACTION_TYPES,
            "probabilities": [0.48, 0.13, 0.10, 0.25, 0.04, 0.0, 0.0],
            "profiles": [{"when": f"account_type == '{kind}'", "probabilities": shares}
                         for kind, shares in _TYPE_SHARES.items()]}),
        Column(name="amount", type="float", distribution_params=_by_type(
            {"min": 0.01, "decimals": 2},
            transfer=_money(5.1, 1.0, 5.0, 25_000.0),
            withdrawal=_money(4.5, 0.6, 20.0, 1_000.0),
            deposit=_money(6.9, 0.8, 10.0, 50_000.0),
            refund=_money(3.4, 0.9, 0.5, 2_000.0),
            payment=_money(5.4, 0.8, 10.0, 20_000.0),
            interest=_money(1.8, 1.2, 0.01, 2_000.0))),
        Column(name="direction", type="categorical", distribution_params={
            "choices": ["credit", "debit"],
            "formula": f"where({credit}, 'credit', 'debit')"}),
        Column(name="channel", type="categorical", distribution_params=_by_type(
            {"choices": ["card_pos", "card_online", "atm", "transfer", "standing_order",
                         "internal"],
             "probabilities": [0.58, 0.34, 0.0, 0.0, 0.08, 0.0]},
            withdrawal={"probabilities": [0.0, 0.0, 1.0, 0.0, 0.0, 0.0]},
            transfer={"probabilities": [0.0, 0.0, 0.0, 0.75, 0.25, 0.0]},
            deposit={"probabilities": [0.0, 0.0, 0.0, 1.0, 0.0, 0.0]},
            refund={"probabilities": [0.45, 0.55, 0.0, 0.0, 0.0, 0.0]},
            payment={"probabilities": [0.0, 0.0, 0.0, 0.6, 0.4, 0.0]},
            interest={"probabilities": [0.0, 0.0, 0.0, 0.0, 0.0, 1.0]})),
        Column(name="is_recurring", type="boolean", distribution_params={
            "probability": 0.0,
            "profiles": [
                {"when": "(channel == 'standing_order') | (channel == 'internal')",
                 "probability": 1.0},
                {"when": "(channel == 'transfer') & (transaction_type == 'deposit')",
                 "probability": 0.6},
                {"when": "channel == 'transfer'", "probability": 0.2},
                {"when": "(channel == 'card_online') & (transaction_type == 'purchase')",
                 "probability": 0.15},
            ]}),
        Column(name="signed_amount", type="float", distribution_params={
            "formula": "where((account_side == 'deposit') == (direction == 'credit'),"
                       " amount, -amount)"}),
        Column(name="overdraft_eligible", type="boolean", distribution_params={
            "formula": f"(account_type == 'checking') & (is_recurring | ({card})"
                       f" | @accounts.overdraft_opt_in)"}),
        Column(name="status", type="categorical", distribution_params={
            "choices": ["completed", "pending", "failed", "reversed"],
            "probabilities": [0.88, 0.06, 0.04, 0.02]}),
        Column(name="is_fraud", type="boolean", distribution_params={"probability": 0.02}),
    ]


def posted_columns() -> dict[str, list[Column]]:
    """The tables the ledgers write: fees, end-of-day balances and monthly statements."""
    ledger = [Column(name="opening_balance", type="float"), Column(name="credits", type="float"),
              Column(name="debits", type="float"), Column(name="closing_balance", type="float")]
    return {
        "fees": [
            Column(name="fee_id", type="int", unique=True),
            Column(name="account_id", type="int"),
            Column(name="transaction_id", type="int"),
            Column(name="fee_date", type="date"),
            Column(name="fee_type", type="categorical", distribution_params={
                "choices": ["overdraft"]}),
            Column(name="amount", type="float"),
        ],
        "daily_balances": [Column(name="account_id", type="int"),
                           Column(name="balance_date", type="date"), *ledger],
        "statements": [Column(name="account_id", type="int"),
                       Column(name="period", type="text"),
                       *[col.model_copy() for col in ledger]],
    }


def posted_tables() -> list[Table]:
    """The ledger tables; their rows are the fees charged and the periods posted."""
    return [Table(name=name, row_count=1) for name in ("fees", "daily_balances", "statements")]


def relationships() -> list[Relationship]:
    """A customer opens accounts once a customer; an account transacts only while open."""
    return [
        Relationship(parent_table="customers", child_table="accounts",
                     parent_key="customer_id", child_key="customer_id",
                     parent_time="created_at", child_time="opened_at"),
        Relationship(parent_table="accounts", child_table="transactions",
                     parent_key="account_id", child_key="account_id",
                     parent_time="opened_at", parent_end="inactive_since",
                     child_time="transaction_date"),
        Relationship(parent_table="accounts", child_table="fees",
                     parent_key="account_id", child_key="account_id"),
        Relationship(parent_table="transactions", child_table="fees",
                     parent_key="transaction_id", child_key="transaction_id"),
        Relationship(parent_table="accounts", child_table="daily_balances",
                     parent_key="account_id", child_key="account_id"),
        Relationship(parent_table="accounts", child_table="statements",
                     parent_key="account_id", child_key="account_id"),
    ]


def _sources() -> list[StockFlowSource]:
    return [StockFlowSource(table="transactions", key="account_id",
                            time_column="transaction_date", amount_column="signed_amount",
                            direction="signed", where=dict(_POSTED)),
            StockFlowSource(table="fees", key="account_id", time_column="fee_date",
                            amount_column="amount", direction="out")]


def ledgers() -> list[StockFlowIdentity]:
    """End-of-day balances that charge overdraft fees, and monthly statements.

    Each completed transaction posts its signed amount on its own day. A
    debit eligible for a fee that leaves a deposit account below zero is
    charged one, at most three a day, debits of a day posting smallest
    first; the fee posts the same day. The daily ledger writes each
    account's final balance; statements run monthly from an account's first
    activity to its last, quiet months included.
    """
    daily = StockFlowIdentity(
        table="daily_balances", sku_column="account_id", period_column="balance_date",
        open_column="opening_balance", received_column="credits", shipped_column="debits",
        close_column="closing_balance", sources=_sources(), period_unit="day", rows="active",
        entity=StockFlowEntity(table="accounts", key="account_id",
                               opening_column="opening_balance", balance_column="balance"),
        allow_negative=True,
        fee=StockFlowFee(table="fees", trigger="transactions", trigger_id="transaction_id",
                         reference_column="transaction_id", amount=OVERDRAFT_FEE,
                         where={"overdraft_eligible": True}, charge="each",
                         max_per_day=MAX_FEES_PER_DAY))
    monthly = StockFlowIdentity(
        table="statements", sku_column="account_id", period_column="period",
        open_column="opening_balance", received_column="credits", shipped_column="debits",
        close_column="closing_balance", sources=_sources(), period_unit="month", rows="span",
        entity=StockFlowEntity(table="accounts", key="account_id",
                               opening_column="opening_balance"),
        allow_negative=True)
    return [daily, monthly]


def rule_bindings() -> list[RuleBinding]:
    """Every banking rule the template satisfies, bound to its columns."""
    fees = {"fees": "fees", **_FEES}
    postings = {"postings": "transactions", **_POSTINGS}
    accounts = {"accounts": "accounts", "account_key": "account_id",
                "opening": "opening_balance"}
    bindings: list[tuple[str, dict[str, str], dict[str, Any]]] = [
        ("banking.sign_matches_side",
         {"transactions": "transactions", "amount": "amount", "signed": "signed_amount",
          "direction": "direction", "category": "transaction_type", "accounts": "accounts",
          "side": "account_side"},
         {"credit_categories": CREDIT_TYPES}),
        ("banking.reg_e_overdraft_opt_in",
         {"fees": "fees", "fee_type": "fee_type", "transactions": "transactions",
          "channel": "channel", "recurring": "is_recurring", "eligible": "overdraft_eligible",
          "accounts": "accounts", "opted_in": "overdraft_opt_in"},
         {"card_channels": CARD_CHANNELS}),
        ("banking.overdraft_fee_only_when_overdrawn",
         {**fees, "fee_reference": "transaction_id", "fee_type": "fee_type", **postings,
          "posting_id": "transaction_id", **accounts}, {}),
        ("banking.eod_includes_fees",
         {"balances": "daily_balances", "entity": "account_id", "day": "balance_date",
          "opening": "opening_balance", "closing": "closing_balance", **postings, **fees}, {}),
        ("banking.no_activity_after_close",
         {"transactions": "transactions", "time": "transaction_date", "accounts": "accounts",
          "closed_at": "closed_at"}, {}),
        ("banking.balance_equals_opening_plus_posted",
         {**accounts, "balance": "balance", **postings, **fees}, {}),
        ("banking.statement_totals_include_fees",
         {"statements": "statements", "entity": "account_id", "period": "period",
          "credits": "credits", "debits": "debits", **postings, **fees}, {}),
    ]
    return [RuleBinding(rule=rule, roles=roles, params=params, source="template")
            for rule, roles, params in bindings]
