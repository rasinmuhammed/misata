---
title: "Synthetic Data by Industry: 18 Story Domains"
description: "The 18 business domains Misata detects from a sentence, from SaaS and fintech to healthcare, logistics and streaming, with the tables and relationships each one generates."
---

# Supported Domains

Misata detects your domain from the story and applies a pre-built schema with realistic FK relationships, domain-calibrated distributions, and semantic column types. Every domain generates data that passes referential integrity checks out of the box.

**How detection works:** each domain has a set of trigger keywords. The domain whose keywords appear most in the story wins. The literal domain name (e.g. `"saas"`, `"fintech"`) scores +5 points, always enough to override ambiguous keyword matches.

---

## SaaS

**Trigger keywords:** `saas`, `subscription`, `mrr`, `arr`, `churn`

**Tables:** `users`, `subscriptions`

| Table | Key columns |
|:--|:--|
| `users` | `user_id`, `email`, `name`, `signup_date`, `country`, `churned` |
| `subscriptions` | `subscription_id`, `user_id`, `plan`, `start_date`, `mrr`, `status`, `billing_cycle` |

**Distributions:** MRR is lognormal within each plan (free 0, starter around 50, pro around 150, enterprise around 670). Churn rate is read from the story and applied exactly; every subscription of a churned user is `cancelled`, and no other is. Plan split: free 40%, starter 30%, pro 25%, enterprise 5%. Billing cycle: monthly 35%, annual 65%.

**Narrative support:** MRR outcome curves, monthly anchors, quarterly patterns, multipliers, and named events all work on the `subscriptions.mrr` column.

```python
import misata

# Basic
tables = misata.generate("A SaaS company with 5k users and 20% churn")

# With narrative curve
tables = misata.generate(
    "SaaS startup: MRR $50k in Jan, Q3 slump, doubled by year end",
    rows=5000, seed=42
)
print(tables["subscriptions"][["mrr", "start_date"]].head())
```

---

## Ecommerce

**Trigger keywords:** `ecommerce`, `e-commerce`, `orders`, `cart`, `store`, `retail`, `shop`

**Tables:** `customers`, `products`, `orders`

| Table | Key columns |
|:--|:--|
| `customers` | `customer_id`, `email`, `name`, `signup_date`, `country` |
| `products` | `product_id`, `name`, `category`, `price`, `stock_count`, `rating` |
| `orders` | `order_id`, `customer_id`, `product_id`, `quantity`, `order_date`, `amount`, `status`, `payment_method` |

**Distributions:** Order amounts lognormal (median near $88, long right tail). Order status: completed 72%, shipped 12%, pending 8%, returned 5%, cancelled 3%. Every order references a real customer and product.

**Narrative support:** Revenue and order volume curves. Named events (Black Friday, Christmas) are especially effective here.

```python
tables = misata.generate(
    "Ecommerce store with 10k customers: Black Friday spike, Christmas peak, Q1 slump",
    rows=10_000, seed=42
)
```

---

## Fintech

**Trigger keywords:** `fintech`, `transactions`, `payments`, `wallet`, `banking`, `loans`, `credit`, `fraud`

**Tables:** `customers`, `accounts`, `transactions`, `daily_balances`, `statements`, `fees`

| Table | Key columns |
|:--|:--|
| `customers` | `customer_id`, `first_name`, `last_name`, `email`, `credit_score`, `country`, `created_at` |
| `accounts` | `account_id`, `customer_id`, `account_type`, `opened_at`, `account_side`, `opening_balance`, `overdraft_opt_in`, `balance`, `status`, `inactive_since`, `closed_at` |
| `transactions` | `transaction_id`, `transaction_date`, `account_id`, `account_type`, `account_side`, `transaction_type`, `amount`, `direction`, `channel`, `is_recurring`, `signed_amount`, `overdraft_eligible`, `status`, `is_fraud` |
| `daily_balances` | `account_id`, `balance_date`, `opening_balance`, `credits`, `debits`, `closing_balance` |
| `statements` | `account_id`, `period`, `opening_balance`, `credits`, `debits`, `closing_balance` |
| `fees` | `fee_id`, `account_id`, `transaction_id`, `fee_date`, `fee_type`, `amount` |

**Distributions:** Credit scores normal around 680 (σ=80). Fraud rate ~2% (configurable: `"3% fraud rate"`). Opening balances lognormal by account type; an account opened since 2022 starts from a first deposit. Transactions follow the account type: checking accounts buy by card, withdraw cash, transfer and receive deposits; savings accounts receive deposits and interest and transfer out; investment accounts transfer in and out; credit accounts buy and are paid down. Amounts are lognormal by type: card purchases in tens of dollars, deposits in the hundreds to thousands.

**Books that reconcile:** an account is `active`, goes quiet (`dormant`, `inactive_since`) and may then close (`closed_at`); it transacts only between `opened_at` and `inactive_since`. Every completed transaction posts its `signed_amount` (the amount with the sign its direction and account side give it) to `daily_balances` and `statements`, and `accounts.balance` is the opening balance plus everything posted. A debit that takes a checking account below zero is charged a $35 overdraft fee (at most three a day) when it is eligible: not a one-time card or ATM transaction, or the account opted in (Regulation E). The template binds the seven `banking` rules and the attestation certifies each by name, with `accounting.opening_equals_prior_closing` for both ledgers.

```python
tables = misata.generate(
    "Brazilian fintech with 2k customers, R$ transactions, CPF IDs, 3% fraud rate",
    rows=2000, seed=42
)
print(tables["customers"][["first_name", "credit_score", "country"]].head())
print(tables["transactions"][["amount", "is_fraud", "transaction_date"]].head())
```

---

## Healthcare

**Trigger keywords:** `healthcare`, `health`, `patients`, `doctors`, `hospital`, `clinic`, `appointments`, `medical`

**Tables:** `doctors`, `patients`, `appointments`, `encounters`, `claims`

| Table | Key columns |
|:--|:--|
| `doctors` | `doctor_id`, `first_name`, `last_name`, `specialty`, `years_experience` |
| `patients` | `patient_id`, `first_name`, `last_name`, `age`, `gender`, `blood_type`, `registered_at` |
| `appointments` | `appointment_id`, `patient_id`, `doctor_id`, `appointment_date`, `status`, `duration_minutes`, `type` |
| `encounters` | `encounter_id`, `patient_id`, `doctor_id`, `encounter_type`, `admitted_at`, `status`, `discharged_at` |
| `claims` | `claim_id`, `encounter_id`, `encounter_type`, `submitted_at`, `decided_at`, `outcome`, `amount_billed`, `allowed_ratio`, `amount_allowed` |

Encounters are outpatient (62%), emergency (23%) or inpatient (15%) and last as long as their type does: a median of an hour and a half, four and a half hours and three and a half days. A patient still in the hospital when the data ends is `admitted`, with no `discharged_at`. Encounters arrive at the hours their care is given (clinics in weekday office hours, the emergency department round the clock). Claims bill every discharged encounter, about one in six twice, one to thirty days after discharge and never after the data ends, are paid or denied three to sixty days later (inpatient claims are denied most often) or `pending` if that falls after the data ends, and are charged by type (a median of about $300, $3,200 and $42,000). The payer allows a share of the charges, nothing on a denial. The template binds `healthcare.claim_after_discharge`, `healthcare.outcome_after_submission` and `healthcare.admitted_has_no_discharge`.

**Distributions:** Blood types match real ABO/Rh frequencies (O+ 37.4%, A+ 35.7%, B+ 8.5%, …). Patient ages centred on chronic-care population (μ=52, σ=18). No-show rate ~15%. Doctor specialties drawn from realistic distribution (internal medicine, cardiology, orthopedics, …).

```python
tables = misata.generate("A hospital with 500 patients and 50 doctors", rows=500, seed=42)
print(tables["patients"][["blood_type", "gender"]].value_counts().head())
```

---

## Marketplace

**Trigger keywords:** `marketplace`, `gig`, `freelance`, `sellers`, `buyers`, `listings`

**Tables:** `sellers`, `buyers`, `listings`, `orders`

| Table | Key columns |
|:--|:--|
| `sellers` | `seller_id`, `name`, `rating`, `total_sales`, `joined_at`, `verified` |
| `buyers` | `buyer_id`, `name`, `email`, `joined_at`, `country` |
| `listings` | `listing_id`, `seller_id`, `title`, `category`, `price`, `status`, `created_at` |
| `orders` | `order_id`, `buyer_id`, `listing_id`, `amount`, `status`, `ordered_at` |

**Distributions:** Seller ratings beta-distributed (skewed toward 4–5 stars). Listing prices lognormal. Order completion rate ~85%. Seller volume follows power-law (few top sellers, many occasional ones).

```python
tables = misata.generate("A freelance marketplace with 500 sellers and 2000 buyers")
```

---

## Logistics

**Trigger keywords:** `logistics`, `shipping`, `delivery`, `fleet`, `warehouse`, `supply chain`, `routes`, `drivers`

**Tables:** `drivers`, `routes`, `vehicles`, `shipments`

| Table | Key columns |
|:--|:--|
| `drivers` | `driver_id`, `first_name`, `last_name`, `license_class`, `years_experience`, `status` |
| `routes` | `route_id`, `origin_city`, `destination_city`, `distance_km`, `estimated_hours` |
| `vehicles` | `vehicle_id`, `driver_id`, `vehicle_type`, `capacity_kg`, `year`, `status` |
| `shipments` | `shipment_id`, `driver_id`, `route_id`, `weight_kg`, `status`, `shipped_at`, `delivered_at`, `cost` |

**Distributions:** Delivery times lognormal. On-time rate ~88%. Route distances lognormal. Driver ratings beta-distributed (4.0–5.0 range). A vehicle's `capacity_kg` follows its `vehicle_type`, from a motorcycle's tens of kilograms to a semi's twenty-odd tonnes.

```python
tables = misata.generate("A logistics company with 200 drivers and 50k shipments")
```

---

## HR / Workforce

**Trigger keywords:** `hr`, `human resources`, `employees`, `payroll`, `workforce`, `hiring`, `headcount`, `salaries`, `onboarding`

**Tables:** `departments`, `employees`, `payroll`

| Table | Key columns |
|:--|:--|
| `departments` | `department_id`, `name`, `headcount_budget`, `location` |
| `employees` | `employee_id`, `first_name`, `last_name`, `email`, `date_of_birth`, `department_id`, `role`, `salary`, `hire_date`, `tenure_years`, `status`, `performance_score` |
| `payroll` | `payroll_id`, `employee_id`, `period_start`, `gross_pay`, `tax_rate`, `tax_withheld`, `net_pay`, `pay_type` |

**Coherence rules:** `hire_date` is always after `date_of_birth + 18 years` and never in the future. `tenure_years` is derived from `hire_date` on the same row, no separate random distribution. `tax_withheld = gross_pay × tax_rate` and `net_pay = gross_pay − tax_withheld` are formula-consistent row by row. Every employee has payroll, and none of it starts before their `hire_date`.

**Distributions:** Salary lognormal by seniority (junior ~$65k, mid ~$95k, senior ~$140k, lead ~$180k). Tax rate Beta(3, 7) clipped to 18–40%.

```python
tables = misata.generate(
    "A tech company with 1000 employees, payroll, and 4 departments",
    rows=1000, seed=42
)
# tenure_years derived from hire_date: no employees have negative tenure
print(tables["employees"][["role", "salary", "tenure_years"]].describe())
```

---

## Social Media

**Trigger keywords:** `social media`, `instagram`, `tiktok`, `twitter`, `feed`, `followers`, `likes`, `influencer`, `content creator`, `reels`

**Tables:** `follows`, `reactions`, `users`, `posts`, `comments`

| Table | Key columns |
|:--|:--|
| `follows` | `follow_id`, `follower_id`, `followee_id`, `followed_at`, `is_mutual` |
| `reactions` | `reaction_id`, `post_id`, `user_id`, `reaction_type`, `reacted_at` |
| `users` | `user_id`, `username`, `display_name`, `email`, `bio`, `account_type`, `follower_count`, `following_count`, `post_count`, `verified`, `joined_date`, `is_active` |
| `posts` | `post_id`, `user_id`, `content_type`, `caption`, `like_count`, `comment_count`, `share_count`, `view_count`, `engagement_rate`, `hashtag_count`, `posted_at`, `is_sponsored` |
| `comments` | `comment_id`, `post_id`, `user_id`, `commented_at`, `body`, `like_count`, `parent_comment_id`, `is_reply` |

**Coherence rules:** every follower, followee, reacting user and commenter is a real user. A reply's `parent_comment_id` is an earlier comment on the same post, `is_reply` is true exactly when it is set, and a comment comes after its post.

**Distributions:** Follower counts follow a Pareto (power-law), a small fraction of accounts captures most reach. Engagement rates beta-distributed (~1–5%). Captions are realistic social media text with hashtags and emoji, not lorem ipsum.

```python
tables = misata.generate("A social media app with 10k users, posts and comments")
```

---

## Real Estate

**Trigger keywords:** `real estate`, `realty`, `housing`, `mortgage`, `homes for sale`, `property listing`

**Tables:** `agents`, `properties`, `transactions`

| Table | Key columns |
|:--|:--|
| `agents` | `agent_id`, `first_name`, `last_name`, `email`, `years_experience`, `rating`, `total_sales`, `agency` |
| `properties` | `property_id`, `agent_id`, `property_type`, `bedrooms`, `bathrooms`, `sqft`, `list_price`, `city`, `state`, `listed_date`, `status` |
| `transactions` | `transaction_id`, `property_id`, `sale_price`, `days_on_market`, `close_date`, `commission_pct`, `financing_type` |

**Distributions:** Home prices lognormal (US median ~$410k, heavy right tail). Days-on-market lognormal (median ~23 days). Agent ratings beta-distributed (skewed toward 4–5). ~60% of listings close.

```python
tables = misata.generate("A real estate agency with 500 properties and 50 agents")
print(tables["properties"][["list_price", "bedrooms", "sqft"]].describe())
```

---

## Pharma / Research

**Trigger keywords:** `pharma`, `research`, `clinical`, `trials`, `timesheet`

**Tables:** `clients`, `employees`, `research_projects`, `timesheets`

| Table | Key columns |
|:--|:--|
| `clients` | `client_id`, `company`, `country` |
| `employees` | `employee_id`, `name`, `role`, `hire_date`, `hourly_rate` |
| `research_projects` | `project_id`, `client_id`, `project_name`, `phase`, `start_date`, `status`, `total_hours`, `revenue_usd` |
| `timesheets` | `entry_id`, `employee_id`, `project_id`, `date`, `hours`, `billed_usd` |

```python
tables = misata.generate("A pharma research company with 200 employees and clinical trials")
```

---

## Food Delivery

**Trigger keywords:** `food delivery`, `ubereats`, `doordash`, `grubhub`, `restaurant delivery`, `meal delivery`, `takeout`, `restaurants`, `menu items`

**Tables:** `restaurants`, `couriers`, `customers`, `orders`, `order_items`

| Table | Key columns |
|:--|:--|
| `restaurants` | `restaurant_id`, `name`, `cuisine_type`, `city`, `rating`, `delivery_fee`, `min_order`, `avg_prep_minutes`, `is_active`, `joined_date` |
| `couriers` | `courier_id`, `first_name`, `last_name`, `vehicle_type`, `rating`, `total_deliveries`, `status`, `joined_date` |
| `customers` | `customer_id`, `first_name`, `last_name`, `email`, `city`, `signup_date`, `total_orders`, `is_premium` |
| `orders` | `order_id`, `customer_id`, `restaurant_id`, `courier_id`, `status`, `subtotal`, `delivery_fee`, `tip_rate`, `tip_amount`, `payment_method`, `placed_at`, `delivery_minutes`, `delivered_at`, `customer_rating` |
| `order_items` | `item_id`, `order_id`, `item_name`, `category`, `quantity`, `unit_price`, `line_total`, `special_instructions` |

**Coherence rules:** `delivered_at` is set on delivered orders only, `delivery_minutes` after `placed_at`, so no delivery is instant or negative. Cuisines drawn from realistic distribution (pizza, sushi, burgers, indian, chinese, …).

```python
tables = misata.generate(
    "A food delivery app with 500 restaurants, 2k customers, and 1k couriers"
)
```

---

## EdTech

**Trigger keywords:** `edtech`, `e-learning`, `lms`, `courses`, `students`, `instructors`, `lessons`, `enrollments`, `quizzes`, `learning platform`

**Tables:** `students`, `enrollments`, `quiz_attempts`, `instructors`, `courses`

| Table | Key columns |
|:--|:--|
| `students` | `student_id`, `first_name`, `last_name`, `email`, `country`, `signup_date`, `is_premium`, `total_courses_enrolled` |
| `enrollments` | `enrollment_id`, `student_id`, `course_id`, `enrolled_at`, `status`, `progress_pct`, `completed_at`, `certificate_issued`, `rating_given` |
| `quiz_attempts` | `attempt_id`, `enrollment_id`, `quiz_number`, `score_pct`, `passed`, `time_taken_minutes`, `attempted_at` |
| `instructors` | `instructor_id`, `first_name`, `last_name`, `email`, `expertise`, `rating`, `total_courses`, `joined_date` |
| `courses` | `course_id`, `instructor_id`, `title`, `category`, `level`, `price`, `duration_hours`, `num_lessons`, `rating`, `enrolled_count`, `is_free`, `published_at` |

**Coherence rules:** a completed enrollment has `progress_pct` 100, a `completed_at` and, usually, a certificate; any other enrollment is short of 100% and has neither.

**Narrative support:** none yet. The EdTech template declares no outcome curve, so a seasonal phrase such as `back to school surge` is reported as not honoured, with the reason that a trend needs an outcome curve.

```python
tables = misata.generate(
    "An edtech platform with 5k students and 200 courses"
)
```

---

## Gaming

**Trigger keywords:** `gaming`, `game`, `players`, `leaderboard`, `achievements`, `quests`, `guilds`, `matches`, `sessions`, `levels`, `esports`, `rpg`

**Tables:** `sessions`, `achievements`, `players`, `matches`

| Table | Key columns |
|:--|:--|
| `sessions` | `session_id`, `player_id`, `started_at`, `duration_minutes`, `device`, `region` |
| `achievements` | `achievement_id`, `player_id`, `achievement_name`, `rarity`, `xp_reward`, `unlocked_at` |
| `players` | `player_id`, `username`, `email`, `country`, `level`, `rank`, `total_matches`, `win_rate`, `total_hours_played`, `account_type`, `is_banned`, `registered_at` |
| `matches` | `match_id`, `player_id`, `game_mode`, `result`, `duration_minutes`, `kills`, `deaths`, `assists`, `score`, `xp_earned`, `played_at` |

**Distributions:** Player levels follow a right-skewed lognormal (most players are low-level). XP follows Pareto. K/D ratio beta-distributed around 1.0.

```python
tables = misata.generate("A gaming platform with 10k players, matches, and leaderboards")
```

---

## CRM

**Trigger keywords:** `crm`, `salesforce`, `hubspot`, `contacts`, `deals`, `pipeline`, `leads`, `opportunities`, `sales pipeline`

**Tables:** `companies`, `contacts`, `deals`, `activities`

| Table | Key columns |
|:--|:--|
| `companies` | `company_id`, `name`, `industry`, `size`, `country`, `website`, `annual_revenue`, `created_at` |
| `contacts` | `contact_id`, `company_id`, `first_name`, `last_name`, `email`, `job_title`, `phone`, `lead_source`, `lifecycle_stage`, `created_at`, `last_activity_at` |
| `deals` | `deal_id`, `contact_id`, `company_id`, `name`, `stage`, `amount`, `probability`, `created_at`, `close_date`, `owner` |
| `activities` | `activity_id`, `deal_id`, `type`, `outcome`, `duration_minutes`, `notes`, `occurred_at` |

**Coherence rules:** a deal is with its contact's company.

**Distributions:** Deal values lognormal (median ~$25k). Pipeline stages: prospecting 35%, qualification 25%, proposal 20%, negotiation 12%, closed-won 8%. Activity types: email 40%, call 30%, meeting 20%, demo 10%.

```python
tables = misata.generate("A CRM with 500 companies, contacts, deals pipeline, and activities")
print(tables["deals"][["stage", "amount", "probability"]].groupby("stage").mean())
```

---

## Crypto / Web3

**Trigger keywords:** `crypto`, `blockchain`, `web3`, `defi`, `nft`, `ethereum`, `bitcoin`, `solana`, `smart contract`, `dex`, `dao`

**Tables:** `wallets`, `tokens`, `transactions`, `token_prices`

| Table | Key columns |
|:--|:--|
| `wallets` | `wallet_id`, `address`, `chain`, `wallet_type`, `eth_balance`, `usd_balance`, `is_defi_active`, `created_at` |
| `tokens` | `token_id`, `symbol`, `name`, `category`, `market_cap`, `listed_at` |
| `transactions` | `txn_id`, `from_wallet`, `token_id`, `txn_type`, `amount`, `usd_value`, `gas_fee_usd`, `status`, `block_number`, `txn_at` |
| `token_prices` | `price_id`, `token_id`, `price_usd`, `volume_24h`, `market_cap`, `pct_change_24h`, `recorded_at` |

**Distributions:** Wallet addresses are hex-format (40 chars, `0x` prefix). A token's `name` and `category` are the ones its `symbol` stands for (ETH is Ethereum, a layer1). Gas fees lognormal. Token prices lognormal with high variance. Transaction types: transfer 35%, swap 28%, stake 12%, unstake 8%, bridge 7%, mint 4%, burn 4%, claim 2%.

```python
tables = misata.generate(
    "A crypto trading platform with wallets, blockchain transactions, and token prices",
    rows=2000, seed=42
)
print(tables["wallets"][["chain", "usd_balance"]].groupby("chain").describe())
```

---

## Insurance

**Trigger keywords:** `insurance`, `policy`, `claim`, `premium`, `coverage`, `underwriting`, `actuary`, `policyholder`

**Tables:** `customers`, `payments`, `policies`, `claims`

| Table | Key columns |
|:--|:--|
| `customers` | `customer_id`, `first_name`, `last_name`, `email`, `date_of_birth`, `gender`, `credit_score`, `state`, `customer_since` |
| `payments` | `payment_id`, `policy_id`, `amount`, `method`, `status`, `paid_at` |
| `policies` | `policy_id`, `customer_id`, `policy_type`, `status`, `premium_monthly`, `coverage_amount`, `deductible`, `risk_score`, `start_date`, `end_date` |
| `claims` | `claim_id`, `policy_id`, `claim_type`, `status`, `amount_claimed`, `settlement_ratio`, `amount_paid`, `is_fraudulent`, `filed_at`, `resolved_at` |

**Distributions:** Premiums lognormal by policy type (auto ~$1.2k/yr, home ~$1.5k/yr, life ~$800/yr). Claim rate ~8% of active policies. Coverage amounts lognormal (heavy right tail).

```python
tables = misata.generate("An insurance company with 2k customers, policies, and claims")
print(tables["claims"][["status", "amount_claimed"]].groupby("status").describe())
```

---

## Travel

**Trigger keywords:** `travel`, `hotel`, `flights`, `bookings`, `airline`, `airbnb`, `booking.com`, `expedia`, `hospitality`, `reservations`, `trips`

**Tables:** `users`, `hotels`, `bookings`, `reviews`, `flights`

| Table | Key columns |
|:--|:--|
| `users` | `user_id`, `first_name`, `last_name`, `email`, `phone`, `country`, `loyalty_tier`, `points_balance`, `signup_at` |
| `hotels` | `hotel_id`, `name`, `city`, `country`, `star_rating`, `price_per_night`, `review_score`, `total_rooms` |
| `bookings` | `booking_id`, `user_id`, `booking_type`, `status`, `total_price`, `currency`, `num_travelers`, `booked_at`, `travel_date`, `cancellation_reason` |
| `reviews` | `review_id`, `booking_id`, `rating`, `title`, `body`, `helpful_votes`, `posted_at` |
| `flights` | `flight_id`, `origin`, `destination`, `airline`, `cabin`, `price`, `duration_minutes`, `departure_at`, `seats_total`, `load_factor`, `seats_booked` |

**Coherence rules:** `cancellation_reason` is set on cancelled bookings and only on them. `travel_date` is always after `booked_at`. A flight's `seats_booked` never exceeds its `seats_total`, and its `destination` is never its `origin`; airport codes are realistic IATA format. Reviews are of confirmed or completed hotel and package bookings.

```python
tables = misata.generate(
    "A travel booking platform with 5k users, hotels, and flights",
    rows=5000, seed=42
)
# cancellation_reason is only non-null for cancelled bookings
cancelled = tables["bookings"][tables["bookings"]["status"] == "cancelled"]
print(cancelled["cancellation_reason"].value_counts())
```

---

## Streaming

**Trigger keywords:** `streaming`, `netflix`, `spotify`, `watch history`, `content library`, `subscribers`, `watchlist`, `episodes`, `series`, `vod`, `ott`

**Tables:** `subscribers`, `content`, `watch_history`, `ratings`

| Table | Key columns |
|:--|:--|
| `subscribers` | `subscriber_id`, `first_name`, `last_name`, `email`, `plan`, `country`, `signup_at`, `last_active_at`, `is_churned`, `churned_at` |
| `content` | `content_id`, `title`, `type`, `genre`, `language`, `release_year`, `duration_minutes`, `rating_mpaa`, `imdb_score`, `added_at` |
| `watch_history` | `history_id`, `subscriber_id`, `content_id`, `started_at`, `watch_duration_minutes`, `completed`, `device` |
| `ratings` | `rating_id`, `subscriber_id`, `content_id`, `stars`, `rated_at` |

**Coherence rules:** `churned_at` is `null` for active subscribers (`is_churned = false`). Content types: series 55%, movie 35%, documentary 10%. Watch completion rate ~65% for movies, ~45% per episode for series.

```python
tables = misata.generate(
    "A Netflix-like streaming service with 10k subscribers and a content library"
)
# churned_at is null for all active subscribers
active = tables["subscribers"][~tables["subscribers"]["is_churned"]]
assert active["churned_at"].isna().all()
```

---

## No match → generic table

If no domain keyword is detected, Misata emits a warning and generates a single generic table with inferred columns. A `DetectionReport` is returned with `domain_confidence: "none"` and an actionable warning message.

```python
report = misata.experimental.preview("quarterly sales data by region")
# ⚠ No domain detected, domain_confidence: "none"
# warnings: ["No domain detected. Falling back to a generic single-table schema..."]
```

**Fix options:**
1. Add a domain keyword: `"quarterly sales data by region, fintech"` or `"ecommerce quarterly sales by region"`
2. Use `LLMSchemaGenerator` for fully open-ended stories
3. Author a `misata.yaml` directly for complete control

---

## Combining domains with narrative curves

Every domain supports outcome curves on its primary metric column:

| Domain | Curve column | Table |
|:--|:--|:--|
| SaaS | `mrr` | `subscriptions` |
| Ecommerce | `amount` | `orders` |
| Fintech | `amount` | `transactions` |
| Healthcare | `duration_minutes` | `appointments` |
| HR | `gross_pay` | `payroll` |
| Marketplace | `amount` | `orders` |
| Logistics | `cost` | `shipments` |
| Real estate | `sale_price` | `transactions` |

```python
# SaaS with a full growth narrative
tables = misata.generate(
    "SaaS company with 5k users: MRR from $50k in Jan, doubled by December",
    rows=5000, seed=42
)
```

[Full narrative patterns reference →](generation/story.md#narrative-growth-curves)
