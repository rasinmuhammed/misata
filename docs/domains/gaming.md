---
title: "Generate Gaming Synthetic Data in Python"
description: Generate realistic gaming synthetic datasets in Python, players, matches, sessions, and achievements with Pareto XP distributions, realistic K/D ratios, and leaderboard data. No real player data required.
---

# Generate Gaming Synthetic Data in Python

Gaming data has a distinctive statistical signature: player levels and hours played follow heavy-tailed distributions (most players are low-level, a small elite dominates leaderboards), kills and deaths per match are skewed around a K/D near 1, and every match, session and achievement falls after the player registered. Misata generates a four-table gaming dataset, players, matches, sessions, and achievements, where all of this is built in and every FK relationship is valid.

Whether you're testing a leaderboard API, training a churn prediction model on player activity, or building a game analytics dashboard, you can have a statistically accurate gaming dataset running in seconds.

```python
import misata

tables = misata.generate("A competitive FPS game with 10k players and ranked matches", rows=10_000, seed=42)
print(list(tables.keys()))   # ['players', 'matches', 'sessions', 'achievements']
print(tables["players"][["level", "total_hours_played", "win_rate"]].describe())
```

## What Misata generates

Four tables: `players`, and for each player their `matches` (per-game stats: kills, deaths, assists, score), `sessions` (play time by device and region) and `achievements` (milestone records). All FKs are valid; `played_at`, `started_at` and `unlocked_at` are never before the player's `registered_at`.

### Tables and columns

| Table | Columns |
|:--|:--|
| `sessions` | `session_id`, `player_id`, `started_at`, `duration_minutes`, `device`, `region` |
| `achievements` | `achievement_id`, `player_id`, `achievement_name`, `rarity`, `xp_reward`, `unlocked_at` |
| `players` | `player_id`, `username`, `email`, `country`, `level`, `rank`, `total_matches`, `win_rate`, `total_hours_played`, `account_type`, `is_banned`, `registered_at` |
| `matches` | `match_id`, `player_id`, `game_mode`, `result`, `duration_minutes`, `kills`, `deaths`, `assists`, `score`, `xp_earned`, `played_at` |

### Realistic distributions

- **Player `level`** follows a right-skewed lognormal, median 25, with a long elite tail to level 100
- **`total_hours_played`** is lognormal: a median near 300 hours and a few players with thousands
- **Kills and deaths** per match are lognormal (medians 7 and 6), so K/D centres near 1 with a long tail
- **`rank`:** bronze 28%, silver 25%, gold 22%, platinum 13%, diamond 6%, master 4%, grandmaster 2%
- **Achievement `rarity`:** common 55%, rare 27%, epic 12%, legendary 5%

## Quick start

```python
import misata

tables = misata.generate("An esports platform with 5k players and ranked matches", rows=5000, seed=42)

# K/D analysis
matches = tables["matches"].copy()
matches["kd_ratio"] = matches["kills"] / matches["deaths"].clip(lower=1)
print(matches["kd_ratio"].describe())

# Player level distribution
print(tables["players"]["level"].describe())

# Top players by hours played
top_players = tables["players"].nlargest(10, "total_hours_played")[
    ["username", "level", "total_hours_played", "rank"]]
print(top_players)
```

## Common use cases

- **Leaderboard and ranking API testing**: populate leaderboards with thousands of players across realistic level and rank distributions to stress-test sorting and pagination
- **Churn prediction models**: generate players with session histories and frequency for training binary retention classifiers
- **Matchmaking algorithm development**: use match data with kills, deaths, and scores to prototype skill-based matchmaking without production logs
- **Game analytics dashboards**: seed BI tools with player activity data that produces sensible DAU/MAU and retention funnel metrics
- **Achievement system QA**: validate badge unlock logic against thousands of achievements across rarities and XP rewards
- **Anti-cheat detection training**: inject anomalous K/D ratios and progression patterns to develop detection rule classifiers

## Advanced: locale-aware generation

```python
# Japanese mobile game: "Japanese" selects the ja_JP locale
tables = misata.generate("Japanese mobile game with 5k players", rows=5000)

# German esports: "German" selects the de_DE locale
tables = misata.generate("German esports platform with 3k players and ranked matches", rows=3000)
```

## Advanced: quality-guaranteed generation

```python
tables = misata.generate(
    "Competitive gaming platform with 5k players",
    min_quality_score=85,
    smart_correlations=True,  # infers correlations between related numeric columns of a table
    rows=5000,
    seed=42,
)
```

## Related guides

- [Multi-table Synthetic Data](../guides/multi-table-synthetic-data.md)
- [Narrative Patterns](../guides/narrative-patterns.md)
- [Database Seeding in Python](../guides/database-seeding-python.md)
- [Faker vs SDV vs Misata](../guides/faker-vs-sdv-vs-misata.md)
