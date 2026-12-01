---
title: "Generate Social Media Synthetic Data in Python"
description: Generate realistic social media synthetic datasets in Python, users, posts, follows, reactions, and comments with Pareto follower distributions, realistic captions, and engagement rate distributions. No real user data required.
---

# Generate Social Media Synthetic Data in Python

Social media data has a signature structure that random generators get completely wrong: follower counts are heavy-tailed (a tiny fraction of accounts captures most of the reach), engagement rates are beta-distributed around 2%, and captions include hashtags and contextual text, not lorem ipsum. Misata generates a five-table social platform dataset that looks like it came from a real app: users with realistic follower/following counts, posts by content type, a follows graph, reactions, and comments with replies.

```python
import misata

tables = misata.generate("A social media app with 2k users, posts and comments", rows=2000, seed=42)
print(list(tables.keys()))   # ['users', 'posts', 'follows', 'reactions', 'comments']
print(tables["users"][["follower_count", "following_count", "post_count"]].describe())
```

## What Misata generates

Five tables: `users` → `posts` → `reactions`/`comments`, plus a `follows` graph of who follows whom. Every post references a real user, every reaction and comment a real post and a real user, and every follow a real follower and a real followee. A reply answers an earlier comment on the same post.

### Tables and columns

| Table | Columns |
|:--|:--|
| `follows` | `follow_id`, `follower_id`, `followee_id`, `followed_at`, `is_mutual` |
| `reactions` | `reaction_id`, `post_id`, `user_id`, `reaction_type`, `reacted_at` |
| `users` | `user_id`, `username`, `display_name`, `email`, `bio`, `account_type`, `follower_count`, `following_count`, `post_count`, `verified`, `joined_date`, `is_active` |
| `posts` | `post_id`, `user_id`, `content_type`, `caption`, `like_count`, `comment_count`, `share_count`, `view_count`, `engagement_rate`, `hashtag_count`, `posted_at`, `is_sponsored` |
| `comments` | `comment_id`, `post_id`, `user_id`, `commented_at`, `body`, `like_count`, `parent_comment_id`, `is_reply` |

### Realistic distributions

- **`follower_count`** is lognormal: most accounts have a few hundred followers, a small elite has hundreds of thousands, and the top 5% hold most of all followers
- **`engagement_rate`** is beta-distributed with a median near 1.8%, matching real influencer benchmarks
- **`verified`** is rare (~3% of accounts), consistent with real platform verification sparsity
- **`content_type`:** photo 34%, video 25%, reel 20%, story 12%, text 6%, carousel 4%
- **Comments:** a comment comes within a month of its post, most within a day or two. The first comment on a post answers the post; later ones mostly reply to an earlier comment on the same post, which `parent_comment_id` names, and `is_reply` is true exactly when it is set. The certificate `misata.attest` writes checks that each parent is on the same post and no later than its reply
- **`reaction_type`:** like 65%, love 18%, haha 7%, wow 5%, sad 3%, angry 2%

## Quick start

```python
import misata
import numpy as np

tables = misata.generate("A social media app with 2k users and influencer content", rows=2000, seed=42)

# Heavy tail check: top 5% of accounts
followers = tables["users"]["follower_count"].sort_values(ascending=False)
top5 = followers.head(len(followers) // 20).sum() / followers.sum()
print(f"Top 5% accounts hold {top5:.0%} of all followers")

# Verified account stats
verified = tables["users"][tables["users"]["verified"]]
print(f"Verification rate: {len(verified)/len(tables['users']):.1%}")
print(verified["follower_count"].describe())
```

## Common use cases

- **Content recommendation model training**: generate user-post interaction data (`reactions`, `comments`) for training collaborative filtering and interest models
- **Social graph analytics**: use the `follows` table to prototype graph algorithms, community detection, and influencer identification
- **Moderation and trust and safety tooling**: generate comments and posts at scale to test content classification and flagging pipelines
- **Creator analytics dashboards**: build engagement rate, reach, and growth analytics before real creator data is available
- **Feed ranking algorithm testing**: validate chronological and ranked feed logic against realistic like/comment/share distributions
- **A/B test framework validation**: generate user cohorts with varied follower counts and engagement rates for experiment design testing

## Advanced: locale-aware generation

```python
# Indian social platform: "Indian" selects the hi_IN locale
tables = misata.generate("Indian social media platform with 2k users", rows=2000)

# Spanish social app: "Spanish" selects the es_ES locale
tables = misata.generate("Spanish social media app with 2k users", rows=2000)
```

## Advanced: quality-guaranteed generation

```python
tables = misata.generate(
    "Social media app with 2k users",
    min_quality_score=85,
    smart_correlations=True,  # infers correlations between related numeric columns of a table
    rows=2000,
    seed=42,
)
```

## Related guides

- [Multi-table Synthetic Data](../guides/multi-table-synthetic-data.md)
- [Narrative Patterns](../guides/narrative-patterns.md)
- [Database Seeding in Python](../guides/database-seeding-python.md)
- [Faker vs SDV vs Misata](../guides/faker-vs-sdv-vs-misata.md)
