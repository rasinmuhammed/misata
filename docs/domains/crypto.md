---
title: "Generate Crypto & Web3 Synthetic Data in Python"
description: Generate realistic crypto and Web3 synthetic datasets in Python, wallets, tokens, blockchain transactions, and price history with correct hex addresses, gas fee distributions, and transaction type mixes. No real on-chain data required.
---

# Generate Crypto and Web3 Synthetic Data in Python

Blockchain analytics, DeFi protocol testing, and on-chain ML models all require transaction data that looks real: 0x-prefixed hex wallet addresses, gas fees that follow lognormal distributions reflecting network congestion variance, and a realistic mix of transaction types. Misata generates a four-table Web3 dataset, wallets, tokens, transactions, and price history, with all of this built in.

Every `txn_id` is unique. Every wallet address is correct EVM format. Transaction amounts and USD values are lognormal with a heavy tail reflecting DeFi's whale-dominated value distribution.

```python
import misata

tables = misata.generate(
    "A crypto trading platform with wallets, blockchain transactions, and token prices",
    rows=2000,
    seed=42,
)
print(list(tables.keys()))   # ['wallets', 'tokens', 'transactions', 'token_prices']
print(tables["wallets"][["chain", "usd_balance"]].groupby("chain").describe())
```

## What Misata generates

Four tables: `wallets`, `tokens`, `transactions` (each sent `from_wallet` a wallet, in a token), and `token_prices` (daily price records per token). Full FK integrity throughout.

### Tables and columns

| Table | Columns |
|:--|:--|
| `wallets` | `wallet_id`, `address`, `chain`, `wallet_type`, `eth_balance`, `usd_balance`, `is_defi_active`, `created_at` |
| `tokens` | `token_id`, `symbol`, `name`, `category`, `market_cap`, `listed_at` |
| `transactions` | `txn_id`, `from_wallet`, `token_id`, `txn_type`, `amount`, `usd_value`, `gas_fee_usd`, `status`, `block_number`, `txn_at` |
| `token_prices` | `price_id`, `token_id`, `price_usd`, `volume_24h`, `market_cap`, `pct_change_24h`, `recorded_at` |

### Realistic distributions

- **Wallet addresses** are 0x-prefixed hex strings of the correct 40-character EVM format
- **Tokens** pair each `symbol` with its own `name` and `category`: ETH is Ethereum, a layer1; USDC is USD Coin, a stablecoin; ARB is Arbitrum, a layer2
- **`gas_fee_usd`** is lognormal, from low-congestion fees of cents to peak-gas fees capped at $500
- **`txn_type`** is transfer 35%, swap 28%, stake 12%, unstake 8%, bridge 7%, mint 4%, burn 4%, claim 2%; `status` is 92% confirmed, 5% pending, 3% failed
- **`usd_balance`** is lognormal with a heavy tail: the median wallet holds about $1,000, a few whales hold millions
- **`pct_change_24h`** on `token_prices` is normal around zero with a 5-point standard deviation, clipped to -50% and +100%

## Quick start

```python
import misata

tables = misata.generate(
    "A crypto DeFi protocol with wallets, tokens and transactions",
    rows=2000,
    seed=42,
)

# Transaction type distribution
print(tables["transactions"]["txn_type"].value_counts(normalize=True))

# Gas fee stats by transaction type
print(tables["transactions"].groupby("txn_type")["gas_fee_usd"].describe())

# Wallet address format check
print(tables["wallets"]["address"].head())  # all start with 0x
assert tables["wallets"]["address"].str.startswith("0x").all()
```

## Common use cases

- **Blockchain analytics tool development**: build wallet profiling, token flow, and transaction clustering dashboards before indexing a live node
- **DeFi protocol backend testing**: seed a test environment with wallets, token balances, and transaction histories for contract interaction testing
- **Transaction classification models**: train supervised classifiers to distinguish transfers, swaps, stakes, and bridges using realistic feature distributions
- **Fraud and anomaly detection**: generate normal transaction baselines with correct distributions, then inject anomalous patterns for detection algorithm development
- **Price feed and oracle testing**: use `token_prices` with realistic volume and market cap to test price feed consumers and TWAP calculations
- **Portfolio analytics development**: test P&L calculations, position tracking, and performance attribution against multi-token wallet histories

## Advanced: multi-chain generation

Every wallet's `chain` is one of seven: ethereum 35%, solana 20%, polygon 15%, bnb_chain 12%, avalanche 8%, arbitrum 6%, optimism 4%. A sentence naming chains does not reweight them; to focus on some chains, parse the sentence and declare the mix:

```python
import misata

schema = misata.parse("A crypto DeFi protocol with wallets, tokens and transactions", rows=2000)
chain = next(c for c in schema.columns["wallets"] if c.name == "chain")
chain.distribution_params["choices"] = ["ethereum", "polygon"]
chain.distribution_params["probabilities"] = [0.7, 0.3]
tables = misata.generate_from_schema(schema, seed=42)
print(tables["wallets"]["chain"].value_counts(normalize=True))
```

## Advanced: quality-guaranteed generation

```python
tables = misata.generate(
    "Crypto trading platform with 2k wallets",
    min_quality_score=85,
    smart_correlations=True,  # infers correlations between related numeric columns of a table
    rows=2000,
    seed=42,
)
```

## Related guides

- [Multi-table Synthetic Data](../guides/multi-table-synthetic-data.md)
- [Anomaly Injection](../guides/anomaly-injection.md)
- [Database Seeding in Python](../guides/database-seeding-python.md)
- [Faker vs SDV vs Misata](../guides/faker-vs-sdv-vs-misata.md)
