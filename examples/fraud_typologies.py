"""
Fraud typology engine — FATF-grade organized-fraud overlays with exact answer keys.
===================================================================================

The declared fraud-rate curve on ``transactions.is_fraud`` models *point*
anomalies: individually suspicious transactions at a known rate. Real financial
crime is a *pattern* across many transactions and accounts, shaped so each row
looks ordinary and slips past the naive flag. This module plants recognized
money-laundering typologies into an already-generated bank and returns an
**answer key**: for every case, exactly which accounts and transactions belong
to it, plus the red-flag rationale a financial-crime analyst would cite.

Design guarantee: the answer key is *derived from the rows actually written*.
Each typology planter emits transactions tagged with a case id; the framework
computes each case's account and transaction membership from those rows. The
answer key therefore cannot disagree with the data — there is no second source
of truth to drift.

Planted rows carry ``is_fraud = False`` on purpose: organized laundering is
built to evade the point-anomaly flag, so the ring is invisible to a system
that only trusts ``is_fraud``. The truth lives in ``fraud_typology`` /
``fraud_case_id``. The overlay only *adds* rows; ``bank_in_a_box.plant_rings``
then keeps the declared fraud-rate curve exact over the whole table and posts
the rings through the books.

Typologies (each maps to a FATF / Wolfsberg red flag)
-----------------------------------------------------
- smurfing              many parties deposit sub-threshold cash to one beneficiary
- structuring           one account splits a sum into sub-threshold deposits
- mule_network          fan-in from mules to a collector, then fan-out drain
- layering_chain        rapid sequential pass-through A→B→C→D to obscure origin
- circular_payment      funds return to the originator via intermediaries (round-trip)
- rapid_movement        large credit immediately followed by a near-equal debit
- dormant_reactivation  a long-dormant account suddenly processes high-value flow
- salary_mule           one account collects unrelated payroll credits, remits abroad
- card_bustout          trust is built, then a burst of maxed-out card spend
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Dict, List, Tuple

import numpy as np
import pandas as pd

# UAE cash-transaction reporting threshold (AED). Structuring hugs just below.
REPORTING_THRESHOLD_AED = 55_000.0
#: Channels of ATM and one-time card transactions.
CARD_CHANNELS = ["atm", "card_pos", "card_online", "wallet"]


@dataclass
class FraudPlant:
    """Result of planting typologies: the augmented table plus the answer key."""

    transactions: pd.DataFrame
    answer_key: pd.DataFrame  # one row per case
    cases: List[Dict] = field(default_factory=list)

    def summary(self) -> str:
        lines = ["Planted fraud cases (ground truth):"]
        for typ, grp in self.answer_key.groupby("typology"):
            n_txn = int(grp["n_transactions"].sum())
            n_acct = int(grp["n_accounts"].sum())
            lines.append(f"  {typ:<20} {len(grp):>3} cases  {n_acct:>4} accounts  {n_txn:>5} transactions")
        return "\n".join(lines)


# ── Planting context ─────────────────────────────────────────────────────────


class _Ctx:
    """Shared helpers + id/row bookkeeping for typology planters."""

    def __init__(self, rng: np.random.Generator, ring_ids: np.ndarray, dormant_ids: np.ndarray,
                 next_txn_id: int, span: Tuple[pd.Timestamp, pd.Timestamp],
                 clock: Callable[[pd.Timestamp], pd.Timestamp] | None = None):
        self.rng = rng
        self.acct_ids = ring_ids
        # Dormant accounts are the natural home for reactivation typology.
        self.dormant_ids = dormant_ids
        self.city = np.array(["DUBAI", "ABU DHABI", "SHARJAH"])
        self._next = next_txn_id
        self.rows: List[dict] = []
        self.span = span
        self.clock = clock
        self.window_start = pd.Timestamp("2025-01-05")
        self.window_end = pd.Timestamp("2025-06-25")

    def new_id(self) -> int:
        i = self._next
        self._next += 1
        return i

    def pick(self, k: int, replace: bool = False, pool: np.ndarray | None = None) -> np.ndarray:
        src = self.acct_ids if pool is None or len(pool) < k else pool
        return self.rng.choice(src, size=k, replace=replace)

    def anchor(self, min_day: float = 0.0) -> pd.Timestamp:
        span = (self.window_end - self.window_start).days
        return self.window_start + pd.Timedelta(days=float(self.rng.uniform(min_day, span)))

    def moment(self, ts: pd.Timestamp) -> pd.Timestamp:
        """``ts`` inside the span, its time of day from ``clock`` when one is given."""
        ts = min(max(ts, self.span[0]), self.span[1])
        return ts if self.clock is None else self.clock(ts)

    def ts_around(self, anchor: pd.Timestamp, spread_hours: float) -> pd.Timestamp:
        return anchor + pd.Timedelta(hours=float(self.rng.normal(0, spread_hours)))

    def ref(self) -> int:
        return int(self.rng.integers(10**7, 10**8))

    def emit(self, account_id, ts, channel, category, merchant, amount, desc, case_id, typology,
             direction: str = "debit") -> int:
        """Plant one row; ``direction`` says whether money leaves the account or arrives."""
        tid = self.new_id()
        self.rows.append({
            "txn_id": tid,
            "account_id": int(account_id),
            "txn_ts": self.moment(ts),
            "channel": channel,
            "merchant_category": category,
            "merchant_name": merchant,
            "amount_aed": round(float(amount), 2),
            "direction": direction,
            "description": desc,
            "is_fraud": False,  # invisible to the naive flag — that's the point
            "fraud_typology": typology,
            "fraud_case_id": case_id,
        })
        return tid

    def cash_deposit(self, account_id, ts, amount, case_id, typology) -> None:
        """Cash paid in at a cash-deposit machine, in whole notes."""
        terminal = int(self.rng.integers(1000, 9999))
        self.emit(account_id, ts, "cdm", "Cash", "CASH", round(amount / 100.0) * 100.0,
                  f"CDM CASH DEPOSIT {terminal} {self.rng.choice(self.city)} AE", case_id, typology,
                  direction="credit")

    def transfer(self, src, dst, ts, amount, case_id, typology) -> None:
        """A transfer books on both ledgers, so both accounts appear in the case."""
        r = self.ref()
        self.emit(src, ts, "transfer", "Remittance", f"IPI DR TO {int(dst)}", amount,
                  f"OUTWARD TRANSFER REF{r}", case_id, typology)
        self.emit(dst, ts, "transfer", "Remittance", f"IPI CR FROM {int(src)}", amount,
                  f"INWARD TRANSFER REF{r}", case_id, typology, direction="credit")


# ── Typology planters — each returns case metadata; rows land in ctx.rows ─────

Planter = Callable[[_Ctx, str], Dict]


def _smurfing(ctx: _Ctx, case_id: str) -> Dict:
    beneficiary = int(ctx.pick(1)[0])
    n_smurfs = int(ctx.rng.integers(5, 12))
    smurfs = [int(x) for x in ctx.pick(n_smurfs, pool=ctx.acct_ids)]
    anchor = ctx.anchor()
    total = 0.0
    for s in smurfs:
        amt = float(ctx.rng.uniform(0.75, 0.97)) * REPORTING_THRESHOLD_AED
        total += amt
        ts = ctx.ts_around(anchor, 40)
        ctx.cash_deposit(s, ts, amt, case_id, "smurfing")
        ctx.transfer(s, beneficiary, ctx.ts_around(anchor, 40), amt * 0.99, case_id, "smurfing")
    return {"rationale": "Multiple parties depositing sub-threshold cash then funnelling to one beneficiary (FATF smurfing).",
            "note": f"{n_smurfs} smurfs funnel AED {total:,.0f} to one beneficiary, each deposit < {REPORTING_THRESHOLD_AED:,.0f}"}


def _structuring(ctx: _Ctx, case_id: str) -> Dict:
    acct = int(ctx.pick(1)[0])
    n_dep = int(ctx.rng.integers(3, 7))
    anchor = ctx.anchor()
    total = 0.0
    for d in range(n_dep):
        amt = float(ctx.rng.uniform(0.87, 0.995)) * REPORTING_THRESHOLD_AED
        total += amt
        ts = anchor + pd.Timedelta(days=float(d) + float(ctx.rng.uniform(-0.3, 0.3)))
        ctx.cash_deposit(acct, ts, amt, case_id, "structuring")
    return {"rationale": "One account splitting a large sum into deposits each just under the reporting threshold.",
            "note": f"{n_dep} deposits totalling AED {total:,.0f}, each < {REPORTING_THRESHOLD_AED:,.0f}"}


def _mule_network(ctx: _Ctx, case_id: str) -> Dict:
    n_mules = int(ctx.rng.integers(4, 9))
    members = ctx.pick(n_mules + 1)
    collector, mules = int(members[0]), [int(m) for m in members[1:]]
    anchor = ctx.anchor()
    inbound = 0.0
    for m in mules:
        amt = float(ctx.rng.uniform(3_500, 9_500))
        inbound += amt
        ctx.transfer(m, collector, ctx.ts_around(anchor, 30), amt, case_id, "mule_network")
    drain = anchor + pd.Timedelta(hours=float(ctx.rng.uniform(12, 72)))
    n_out = int(ctx.rng.integers(1, 4))
    for _ in range(n_out):
        ctx.emit(collector, ctx.ts_around(drain, 10), "transfer", "Remittance", "IPI DR OUTWARD",
                 inbound / n_out * float(ctx.rng.uniform(0.9, 1.0)), f"OUTWARD TRANSFER REF{ctx.ref()}",
                 case_id, "mule_network")
    return {"rationale": "Many low-value inbound transfers converging on a collector, then drained outward (mule network).",
            "note": f"{n_mules} mules fan in AED {inbound:,.0f}, collector drains via {n_out} transfer(s)"}


def _layering_chain(ctx: _Ctx, case_id: str) -> Dict:
    hops = int(ctx.rng.integers(4, 7))
    chain = [int(x) for x in ctx.pick(hops)]
    anchor = ctx.anchor()
    amt = float(ctx.rng.uniform(60_000, 220_000))
    start = amt
    for i in range(hops - 1):
        ts = anchor + pd.Timedelta(hours=float(i) * float(ctx.rng.uniform(2, 8)))
        ctx.transfer(chain[i], chain[i + 1], ts, amt, case_id, "layering_chain")
        amt *= float(ctx.rng.uniform(0.94, 0.99))  # small skim per hop
    return {"rationale": "Rapid sequential pass-through across a chain of accounts to obscure origin (layering).",
            "note": f"AED {start:,.0f} moves through {hops} accounts in hours, small skim per hop"}


def _circular_payment(ctx: _Ctx, case_id: str) -> Dict:
    ring = [int(x) for x in ctx.pick(int(ctx.rng.integers(3, 5)))]
    anchor = ctx.anchor()
    amt = float(ctx.rng.uniform(40_000, 150_000))
    for i in range(len(ring)):
        src, dst = ring[i], ring[(i + 1) % len(ring)]
        ts = anchor + pd.Timedelta(days=float(i) * float(ctx.rng.uniform(0.5, 2.0)))
        ctx.transfer(src, dst, ts, amt * float(ctx.rng.uniform(0.98, 1.0)), case_id, "circular_payment")
    return {"rationale": "Funds returning to the originator through intermediaries with no economic purpose (round-tripping).",
            "note": f"AED {amt:,.0f} circulates {len(ring)} accounts and returns to origin, net ~zero"}


def _rapid_movement(ctx: _Ctx, case_id: str) -> Dict:
    acct = int(ctx.pick(1)[0])
    counterpart_in, counterpart_out = [int(x) for x in ctx.pick(2)]
    anchor = ctx.anchor()
    amt = float(ctx.rng.uniform(50_000, 180_000))
    ctx.transfer(counterpart_in, acct, anchor, amt, case_id, "rapid_movement")
    out_ts = anchor + pd.Timedelta(hours=float(ctx.rng.uniform(0.5, 6)))
    ctx.transfer(acct, counterpart_out, out_ts, amt * float(ctx.rng.uniform(0.97, 0.995)), case_id, "rapid_movement")
    return {"rationale": "Funds transiting an account with minimal residence time, no business rationale (pass-through).",
            "note": f"AED {amt:,.0f} in and near-equal out within hours"}


def _dormant_reactivation(ctx: _Ctx, case_id: str) -> Dict:
    pool = ctx.dormant_ids if len(ctx.dormant_ids) else ctx.acct_ids
    acct = int(ctx.rng.choice(pool))
    counter = [int(x) for x in ctx.pick(3)]
    anchor = ctx.anchor(min_day=60)  # reactivates later in the window
    total = 0.0
    for cp in counter:
        amt = float(ctx.rng.uniform(30_000, 120_000))
        total += amt
        ctx.transfer(cp, acct, ctx.ts_around(anchor, 12), amt, case_id, "dormant_reactivation")
    ctx.emit(acct, ctx.ts_around(anchor + pd.Timedelta(hours=24), 6), "transfer", "Remittance",
             "IPI DR OUTWARD", total * 0.98, f"OUTWARD TRANSFER REF{ctx.ref()}", case_id, "dormant_reactivation")
    return {"rationale": "A long-dormant account suddenly processing concentrated high-value flow (dormant reactivation).",
            "note": f"dormant account receives AED {total:,.0f} in a burst, then remits out"}


def _salary_mule(ctx: _Ctx, case_id: str) -> Dict:
    acct = int(ctx.pick(1)[0])
    employers = [int(x) for x in ctx.pick(int(ctx.rng.integers(4, 8)))]
    anchor = ctx.anchor()
    total = 0.0
    for e in employers:
        amt = float(ctx.rng.uniform(4_000, 12_000))
        total += amt
        r = ctx.ref()
        # WPS-style salary credit from an unrelated employer account
        ctx.emit(e, ctx.ts_around(anchor, 20), "transfer", "Remittance", "WPS SALARY DR", amt,
                 f"WPS SIF REF{r}", case_id, "salary_mule")
        ctx.emit(acct, ctx.ts_around(anchor, 20), "transfer", "Remittance", "WPS SALARY CR", amt,
                 f"WPS SIF REF{r}", case_id, "salary_mule", direction="credit")
    # remit the pooled "salaries" abroad via an exchange house
    ctx.emit(acct, ctx.ts_around(anchor + pd.Timedelta(days=1), 8), "transfer", "Remittance",
             "EXCHANGE HOUSE REMITTANCE", total * 0.98, f"REMIT REF{ctx.ref()}", case_id, "salary_mule")
    return {"rationale": "One account collecting multiple unrelated payroll credits then remitting abroad (payroll/salary mule).",
            "note": f"{len(employers)} unrelated WPS credits pooled to AED {total:,.0f}, then remitted"}


def _card_bustout(ctx: _Ctx, case_id: str) -> Dict:
    acct = int(ctx.pick(1)[0])
    anchor = ctx.anchor(min_day=30)
    cats = ["Electronics", "Gold & Jewellery", "Fashion", "Travel"]
    n = int(ctx.rng.integers(5, 11))
    total = 0.0
    for _ in range(n):
        amt = float(ctx.rng.uniform(6_000, 24_000))
        total += amt
        ch = str(ctx.rng.choice(["card_pos", "card_online"], p=[0.4, 0.6]))
        ctx.emit(acct, ctx.ts_around(anchor, 18), ch, str(ctx.rng.choice(cats)), "MERCHANT",
                 amt, f"{'ECOM' if ch == 'card_online' else 'POS'} PURCHASE REF{ctx.ref()}",
                 case_id, "card_bustout")
    return {"rationale": "An account building history then bursting into maxed-out card spend before going dark (bust-out).",
            "note": f"{n} maxed-out purchases totalling AED {total:,.0f} in a short burst"}


# name → (planter, code prefix, default case count)
TYPOLOGIES: List[Tuple[str, Planter, str, int]] = [
    ("smurfing", _smurfing, "SMURF", 10),
    ("structuring", _structuring, "STRUCT", 12),
    ("mule_network", _mule_network, "MULE", 12),
    ("layering_chain", _layering_chain, "LAYER", 9),
    ("circular_payment", _circular_payment, "CIRC", 7),
    ("rapid_movement", _rapid_movement, "RAPID", 9),
    ("dormant_reactivation", _dormant_reactivation, "DORM", 6),
    ("salary_mule", _salary_mule, "SALMULE", 7),
    ("card_bustout", _card_bustout, "BUST", 8),
]


def _ring_accounts(accounts: pd.DataFrame, transactions: pd.DataFrame) -> pd.DataFrame:
    """The accounts a ring can run through: those of a type that transacts by card.

    Rings move money by card and transfer, so they live on accounts that do;
    a savings account suddenly buying by card would give the ring away.
    """
    needed = {"account_type", "channel"}
    if "account_type" not in accounts.columns or not needed <= set(transactions.columns):
        return accounts
    by_card = transactions.loc[transactions["channel"].isin(CARD_CHANNELS), "account_type"]
    return accounts[accounts["account_type"].isin(set(by_card))]


def _complete_rows(planted: pd.DataFrame, transactions: pd.DataFrame,
                   accounts: pd.DataFrame) -> pd.DataFrame:
    """Fill every column the organic transactions carry, as the bank fills them.

    A planted row with a column left empty would be found by a null check
    rather than by detection, so each one is completed: the account's type and
    side, a type from the direction and channel, completed status, a one-off
    payment, the signed amount the row posts and its overdraft eligibility.
    """
    if planted.empty:
        return planted
    account = accounts.drop_duplicates("account_id").set_index("account_id")
    credit = planted["direction"] == "credit"
    on_card = planted["channel"].isin(CARD_CHANNELS)
    derived = {
        "transaction_type": lambda: np.where(credit, "deposit", np.where(on_card, "purchase", "transfer")),
        "status": lambda: "completed",
        "is_recurring": lambda: False,
    }
    for column in ("account_type", "account_side", "overdraft_opt_in"):
        if column in account.columns:
            planted[column] = planted["account_id"].map(account[column]).to_numpy()
    for column, value in derived.items():
        if column in transactions.columns:
            planted[column] = value()
    if "signed_amount_aed" in transactions.columns:
        adds = credit == planted.get("account_side", pd.Series("deposit", index=planted.index)).eq("deposit")
        planted["signed_amount_aed"] = np.where(adds, planted["amount_aed"], -planted["amount_aed"])
    if "overdraft_eligible" in transactions.columns:
        carded = transactions.loc[transactions["channel"].isin(CARD_CHANNELS), "account_type"]
        planted["overdraft_eligible"] = (planted["account_type"].isin(set(carded))
                                         & (~on_card | planted["overdraft_opt_in"].astype(bool)))
    planted = planted.drop(columns=[c for c in ("overdraft_opt_in",) if c not in transactions.columns])
    missing = [c for c in transactions.columns if c not in planted.columns]
    if missing:
        raise ValueError(f"planted rows cannot fill transactions columns {missing}")
    return planted[[*transactions.columns, *[c for c in planted.columns if c not in transactions.columns]]]


def plant_fraud_typologies(
    transactions: pd.DataFrame,
    accounts: pd.DataFrame,
    *,
    seed: int = 42,
    counts: Dict[str, int] | None = None,
    ring_accounts: np.ndarray | None = None,
    dormant_accounts: np.ndarray | None = None,
    span: Tuple[pd.Timestamp, pd.Timestamp] = (pd.Timestamp("2025-01-01"),
                                               pd.Timestamp("2025-06-30 23:59:59")),
    clock: Callable[[pd.Timestamp], pd.Timestamp] | None = None,
) -> FraudPlant:
    """Overlay FATF-grade organized-fraud typologies onto a generated bank.

    Args:
        transactions: generated transactions (account_id, txn_ts, channel,
                      merchant_category, merchant_name, amount_aed, direction,
                      description, is_fraud; a txn_id is added if absent).
        accounts:     generated accounts (account_id; optional status for the
                      dormant-reactivation typology).
        seed:         RNG seed; the whole overlay is reproducible.
        counts:       optional {typology_name: n_cases} overriding defaults.
        ring_accounts: the accounts rings run through; by default every
                      account of a type that transacts by card. Pass those
                      open over the whole of ``span`` to keep every ring row
                      inside its account's open window.
        dormant_accounts: the long-quiet accounts a reactivation ring wakes;
                      by default those with status ``dormant``. Pass quiet
                      accounts still open to keep the ring inside their window.
        span:         the first and last moment a planted row may carry.
        clock:        a planted row's final moment from its drawn one, keeping
                      the day: the bank's own hour profile, so rings keep the
                      bank's daily rhythm. Without it the drawn moment stands.

    Returns:
        FraudPlant with augmented transactions, an answer-key DataFrame, and the
        raw case dicts. Case membership is derived from the written rows.
    """
    rng = np.random.default_rng(seed)
    tx = transactions.copy()
    if "txn_id" not in tx.columns:
        tx.insert(0, "txn_id", np.arange(1, len(tx) + 1))
    tx["fraud_typology"] = pd.array([pd.NA] * len(tx), dtype="string")
    tx["fraud_case_id"] = pd.array([pd.NA] * len(tx), dtype="string")

    if ring_accounts is None:
        ring_accounts = _ring_accounts(accounts, tx)["account_id"].to_numpy()
    if dormant_accounts is None:
        dormant_accounts = (accounts.loc[accounts["status"] == "dormant", "account_id"].to_numpy()
                            if "status" in accounts.columns else np.array([], dtype=int))
    ctx = _Ctx(rng, np.asarray(ring_accounts), np.asarray(dormant_accounts),
               next_txn_id=int(tx["txn_id"].max()) + 1, span=span, clock=clock)
    counts = counts or {}
    meta_by_case: Dict[str, Dict] = {}

    for name, planter, prefix, default_n in TYPOLOGIES:
        n = counts.get(name, default_n)
        for c in range(n):
            case_id = f"{prefix}-{c + 1:03d}"
            meta = planter(ctx, case_id)
            meta_by_case[case_id] = {"case_id": case_id, "typology": name, **meta}

    planted = _complete_rows(pd.DataFrame(ctx.rows), tx, accounts)
    if not planted.empty:
        planted["fraud_typology"] = planted["fraud_typology"].astype("string")
        planted["fraud_case_id"] = planted["fraud_case_id"].astype("string")
        tx = pd.concat([tx, planted], ignore_index=True).sort_values("txn_ts").reset_index(drop=True)

    # Derive case membership from the rows actually written — single source of truth.
    cases: List[Dict] = []
    if not planted.empty:
        grouped = planted.groupby("fraud_case_id")
        for case_id, meta in meta_by_case.items():
            grp = grouped.get_group(case_id)
            cases.append({
                **meta,
                "account_ids": sorted(int(a) for a in grp["account_id"].unique()),
                "txn_ids": sorted(int(t) for t in grp["txn_id"]),
            })

    answer_key = pd.DataFrame([
        {
            "case_id": k["case_id"], "typology": k["typology"],
            "n_accounts": len(k["account_ids"]), "n_transactions": len(k["txn_ids"]),
            "account_ids": k["account_ids"], "txn_ids": k["txn_ids"],
            "rationale": k["rationale"], "note": k["note"],
        }
        for k in cases
    ])
    return FraudPlant(transactions=tx, answer_key=answer_key, cases=cases)
