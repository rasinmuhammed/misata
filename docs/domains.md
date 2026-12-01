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

**Tables:** `users`, `subscriptions`, `invoices`

| Table | Key columns |
|:--|:--|
| `users` | `user_id`, `name`, `email`, `plan`, `signup_date`, `country`, `is_active` |
| `subscriptions` | `subscription_id`, `user_id`, `plan`, `mrr`, `start_date`, `status`, `churned_at` |
| `invoices` | `invoice_id`, `subscription_id`, `amount`, `invoice_date`, `status` |

**Distributions:** MRR is lognormal (median ~$150/mo). Churn rate configurable from story. `churned_at` is only set for churned subscriptions. Plan distribution: free 55%, pro 30%, enterprise 15%.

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

**Tables:** `customers`, `products`, `orders`, `order_items`

| Table | Key columns |
|:--|:--|
| `customers` | `customer_id`, `name`, `email`, `city`, `country`, `signup_date`, `lifetime_value` |
| `products` | `product_id`, `name`, `category`, `price`, `cost`, `stock_count`, `rating` |
| `orders` | `order_id`, `customer_id`, `amount`, `status`, `ordered_at`, `shipped_at`, `delivered_at` |
| `order_items` | `item_id`, `order_id`, `product_id`, `quantity`, `unit_price`, `discount` |

**Distributions:** Order amounts lognormal (median ~$85). `shipped_at` is always after `ordered_at`; `delivered_at` always after `shipped_at`. ~88% of orders are delivered; ~8% returned.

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

**Tables:** `customers`, `accounts`, `transactions`, `fees`, `daily_balances`, `statements`

| Table | Key columns |
|:--|:--|
| `customers` | `customer_id`, `first_name`, `last_name`, `email`, `credit_score`, `country`, `created_at` |
| `accounts` | `account_id`, `customer_id`, `account_type`, `opened_at`, `account_side`, `opening_balance`, `overdraft_opt_in`, `balance`, `status`, `inactive_since`, `closed_at` |
| `transactions` | `transaction_id`, `transaction_date`, `account_id`, `account_type`, `account_side`, `transaction_type`, `amount`, `direction`, `channel`, `is_recurring`, `signed_amount`, `overdraft_eligible`, `status`, `is_fraud` |
| `fees` | `fee_id`, `account_id`, `transaction_id`, `fee_date`, `fee_type`, `amount` |
| `daily_balances` | `account_id`, `balance_date`, `opening_balance`, `credits`, `debits`, `closing_balance` |
| `statements` | `account_id`, `period`, `opening_balance`, `credits`, `debits`, `closing_balance` |

**Distributions:** Credit scores normal around 680 (σ=80). Fraud rate ~2% (configurable: `"3% fraud rate"`). Opening balances lognormal by account type; an account opened since 2022 starts from a first deposit. Transactions follow the account type: checking accounts buy by card, withdraw cash, transfer and receive deposits; savings accounts receive deposits and interest and transfer out; investment accounts transfer in and out; credit accounts buy and are paid down. Amounts are lognormal by type: card purchases in tens of dollars, deposits in the hundreds to thousands.

**Books that reconcile:** an account is `active`, goes quiet (`dormant`, `inactive_since`) and may then close (`closed_at`); it transacts only between `opened_at` and `inactive_since`. Every completed transaction posts its `signed_amount` (the amount with the sign its direction and account side give it) to `daily_balances` and `statements`, and `accounts.balance` is the opening balance plus everything posted. A debit that takes a checking account below zero is charged a $35 overdraft fee (at most three a day) when it is eligible: not a one-time card or ATM transaction, or the account opted in (Regulation E). The template binds the seven `banking` rules and the attestation certifies each by name, with `accounting.opening_equals_prior_closing` for both ledgers.

```python
tables = misata.generate(
    "Brazilian fintech with 2k customers, R$ transactions, CPF IDs, 3% fraud rate",
    rows=2000, seed=42
)
print(tables["customers"][["name", "credit_score", "country"]].head())
print(tables["transactions"][["amount", "is_fraud", "transaction_date"]].head())
```

---

## Healthcare

**Trigger keywords:** `healthcare`, `health`, `patients`, `doctors`, `hospital`, `clinic`, `appointments`, `medical`

**Tables:** `doctors`, `patients`, `appointments`, `encounters`, `claims`

| Table | Key columns |
|:--|:--|
| `doctors` | `doctor_id`, `name`, `specialty`, `department`, `years_experience`, `rating` |
| `patients` | `patient_id`, `name`, `date_of_birth`, `blood_type`, `gender`, `diagnosis`, `insurance_provider` |
| `appointments` | `appointment_id`, `patient_id`, `doctor_id`, `scheduled_at`, `duration_minutes`, `status`, `notes` |
| `encounters` | `encounter_id`, `patient_id`, `doctor_id`, `encounter_type`, `admitted_at`, `status`, `discharged_at` |
| `claims` | `claim_id`, `encounter_id`, `encounter_type`, `submitted_at`, `decided_at`, `outcome`, `amount_billed`, `allowed_ratio`, `amount_allowed` |

Encounters are outpatient (62%), emergency (23%) or inpatient (15%) and last as long as their type does: a median of an hour and a half, four and a half hours and three and a half days. A patient still in the hospital when the data ends is `admitted`, with no `discharged_at`. Encounters arrive at the hours their care is given (clinics in weekday office hours, the emergency department round the clock). Claims bill every discharged encounter, about one in six twice, one to thirty days after discharge and never after the data ends, are paid or denied three to sixty days later (inpatient claims are denied most often) or `pending` if that falls after the data ends, and are charged by type (a median of about $300, $3,200 and $42,000). The payer allows a share of the charges, nothing on a denial. The template binds `healthcare.claim_after_discharge`, `healthcare.outcome_after_submission` and `healthcare.admitted_has_no_discharge`.

**Distributions:** Blood types match real ABO/Rh frequencies (O+ 37.4%, A+ 35.7%, B+ 8.5%, …). Patient ages centred on chronic-care population (μ=52, σ=18). No-show rate ~15%. Doctor specialties drawn from realistic distribution (internal medicine, cardiology, orthopedics, …).

```python
tables = misata.generate("A hospital with 500 patients and 50 doctors", rows=500, seed=42)
print(tables["patients"][["blood_type", "diagnosis"]].value_counts().head())
```

---

## Marketplace

**Trigger keywords:** `marketplace`, `gig`, `freelance`, `sellers`, `buyers`, `listings`

**Tables:** `sellers`, `buyers`, `listings`, `orders`

| Table | Key columns |
|:--|:--|
| `sellers` | `seller_id`, `name`, `email`, `rating`, `total_sales`, `joined_at`, `country` |
| `buyers` | `buyer_id`, `name`, `email`, `total_spent`, `joined_at` |
| `listings` | `listing_id`, `seller_id`, `title`, `category`, `price`, `status`, `created_at` |
| `orders` | `order_id`, `buyer_id`, `listing_id`, `amount`, `status`, `created_at`, `completed_at` |

**Distributions:** Seller ratings beta-distributed (skewed toward 4–5 stars). Listing prices lognormal. Order completion rate ~85%. Seller volume follows power-law (few top sellers, many occasional ones).

```python
tables = misata.generate("A freelance marketplace with 500 sellers and 2000 buyers")
```

---

## Logistics

**Trigger keywords:** `logistics`, `shipping`, `delivery`, `fleet`, `warehouse`, `supply chain`, `routes`, `drivers`

**Tables:** `drivers`, `vehicles`, `routes`, `shipments`

| Table | Key columns |
|:--|:--|
| `drivers` | `driver_id`, `name`, `license_type`, `rating`, `hire_date`, `vehicle_id` |
| `vehicles` | `vehicle_id`, `driver_id`, `vehicle_type`, `capacity_kg`, `year`, `status` |
| `routes` | `route_id`, `origin`, `destination`, `distance_km`, `duration_hours`, `cost` |
| `shipments` | `shipment_id`, `route_id`, `driver_id`, `weight_kg`, `status`, `shipped_at`, `delivered_at` |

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
| `departments` | `department_id`, `name`, `head_count`, `budget`, `location` |
| `employees` | `employee_id`, `department_id`, `name`, `email`, `role`, `seniority`, `hire_date`, `date_of_birth`, `salary`, `tenure_years` |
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

**Tables:** `users`, `posts`, `follows`, `reactions`, `comments`

| Table | Key columns |
|:--|:--|
| `users` | `user_id`, `username`, `display_name`, `bio`, `follower_count`, `following_count`, `is_verified`, `joined_at` |
| `posts` | `post_id`, `user_id`, `caption`, `media_type`, `like_count`, `comment_count`, `share_count`, `posted_at` |
| `follows` | `follow_id`, `follower_id`, `followee_id`, `followed_at` |
| `reactions` | `reaction_id`, `post_id`, `user_id`, `type`, `reacted_at` |
| `comments` | `comment_id`, `post_id`, `user_id`, `commented_at`, `body`, `parent_comment_id`, `is_reply` |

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
| `agents` | `agent_id`, `name`, `email`, `agency`, `rating`, `listings_sold`, `years_experience` |
| `properties` | `property_id`, `agent_id`, `address`, `city`, `state`, `price`, `bedrooms`, `bathrooms`, `sqft`, `listing_date`, `status` |
| `transactions` | `transaction_id`, `property_id`, `buyer_name`, `sale_price`, `close_date`, `commission_rate`, `days_on_market` |

**Distributions:** Home prices lognormal (US median ~$410k, heavy right tail). Days-on-market lognormal (median ~23 days). Agent ratings beta-distributed (skewed toward 4–5). ~60% of listings close.

```python
tables = misata.generate("A real estate agency with 500 properties and 50 agents")
print(tables["properties"][["price", "bedrooms", "status"]].describe())
```

---

## Pharma / Research

**Trigger keywords:** `pharma`, `research`, `clinical`, `trials`, `timesheet`

**Tables:** `researchers`, `projects`, `trials`, `timesheets`

| Table | Key columns |
|:--|:--|
| `researchers` | `researcher_id`, `name`, `email`, `department`, `seniority`, `publications` |
| `projects` | `project_id`, `name`, `status`, `phase`, `budget`, `start_date`, `end_date` |
| `trials` | `trial_id`, `project_id`, `phase`, `participants`, `success_rate`, `duration_weeks` |
| `timesheets` | `timesheet_id`, `researcher_id`, `project_id`, `week_start`, `hours_logged`, `task_type` |

```python
tables = misata.generate("A pharma research company with 200 employees and clinical trials")
```

---

## Food Delivery

**Trigger keywords:** `food delivery`, `ubereats`, `doordash`, `grubhub`, `restaurant delivery`, `meal delivery`, `takeout`, `restaurants`, `menu items`

**Tables:** `restaurants`, `customers`, `couriers`, `orders`, `order_items`

| Table | Key columns |
|:--|:--|
| `restaurants` | `restaurant_id`, `name`, `cuisine`, `city`, `rating`, `avg_prep_time`, `is_active` |
| `customers` | `customer_id`, `name`, `email`, `phone`, `city`, `joined_at` |
| `couriers` | `courier_id`, `name`, `vehicle_type`, `rating`, `deliveries_completed` |
| `orders` | `order_id`, `customer_id`, `restaurant_id`, `courier_id`, `total_amount`, `delivery_fee`, `status`, `placed_at`, `delivered_at` |
| `order_items` | `item_id`, `order_id`, `name`, `quantity`, `unit_price` |

**Coherence rules:** `delivered_at` is set on delivered orders only, `delivery_minutes` after `placed_at`, so no delivery is instant or negative. Cuisines drawn from realistic distribution (pizza, sushi, burgers, indian, chinese, …).

```python
tables = misata.generate(
    "A food delivery app with 500 restaurants, 2k customers, and 1k couriers"
)
```

---

## EdTech

**Trigger keywords:** `edtech`, `e-learning`, `lms`, `courses`, `students`, `instructors`, `lessons`, `enrollments`, `quizzes`, `learning platform`

**Tables:** `instructors`, `courses`, `students`, `enrollments`, `quiz_attempts`

| Table | Key columns |
|:--|:--|
| `instructors` | `instructor_id`, `name`, `email`, `specialty`, `rating`, `courses_taught` |
| `courses` | `course_id`, `instructor_id`, `title`, `category`, `price`, `difficulty`, `duration_hours`, `rating` |
| `students` | `student_id`, `name`, `email`, `country`, `joined_at`, `total_courses_enrolled` |
| `enrollments` | `enrollment_id`, `student_id`, `course_id`, `enrolled_at`, `status`, `progress_pct`, `completed_at`, `certificate_issued` |
| `quiz_attempts` | `attempt_id`, `enrollment_id`, `quiz_name`, `score`, `passed`, `attempted_at` |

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

**Tables:** `players`, `matches`, `sessions`, `achievements`

| Table | Key columns |
|:--|:--|
| `players` | `player_id`, `username`, `level`, `xp`, `rank`, `country`, `joined_at`, `last_active` |
| `matches` | `match_id`, `game_mode`, `map`, `duration_seconds`, `winner_team`, `started_at` |
| `sessions` | `session_id`, `player_id`, `match_id`, `kills`, `deaths`, `assists`, `score`, `result` |
| `achievements` | `achievement_id`, `player_id`, `name`, `category`, `unlocked_at`, `points` |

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
| `companies` | `company_id`, `name`, `industry`, `size`, `country`, `revenue`, `website` |
| `contacts` | `contact_id`, `company_id`, `name`, `email`, `phone`, `title`, `lead_source`, `created_at` |
| `deals` | `deal_id`, `company_id`, `contact_id`, `name`, `amount`, `stage`, `probability`, `close_date`, `owner` |
| `activities` | `activity_id`, `deal_id`, `contact_id`, `type`, `subject`, `outcome`, `activity_date` |

**Coherence rules:** a deal's contact works at the deal's company, and every company has at least one contact.

**Distributions:** Deal values lognormal (median ~$25k). Pipeline stages: prospecting 35%, qualification 25%, proposal 20%, negotiation 12%, closed-won 8%. Activity types: email 40%, call 30%, meeting 20%, demo 10%.

```python
tables = misata.generate("A CRM with 500 companies, contacts, deals pipeline, and activities")
print(tables["deals"][["stage", "value", "probability"]].groupby("stage").mean())
```

---

## Crypto / Web3

**Trigger keywords:** `crypto`, `blockchain`, `web3`, `defi`, `nft`, `ethereum`, `bitcoin`, `solana`, `smart contract`, `dex`, `dao`

**Tables:** `wallets`, `tokens`, `transactions`, `token_prices`

| Table | Key columns |
|:--|:--|
| `wallets` | `wallet_id`, `address`, `chain`, `balance_usd`, `created_at`, `wallet_type` |
| `tokens` | `token_id`, `symbol`, `name`, `category`, `market_cap`, `listed_at` |
| `transactions` | `tx_id`, `wallet_id`, `token_id`, `tx_hash`, `type`, `amount`, `gas_fee`, `timestamp`, `status` |
| `token_prices` | `price_id`, `token_id`, `price_usd`, `volume_24h`, `market_cap`, `recorded_at` |

**Distributions:** Wallet addresses are hex-format (40 chars, `0x` prefix). A token's `name` and `category` are the ones its `symbol` stands for (ETH is Ethereum, a layer1). Gas fees lognormal. Token prices lognormal with high variance. Transaction types: transfer 60%, swap 25%, stake 10%, bridge 5%.

```python
tables = misata.generate(
    "A crypto trading platform with wallets, blockchain transactions, and token prices",
    rows=2000, seed=42
)
print(tables["wallets"][["chain", "balance_usd"]].groupby("chain").describe())
```

---

## Insurance

**Trigger keywords:** `insurance`, `policy`, `claim`, `premium`, `coverage`, `underwriting`, `actuary`, `policyholder`

**Tables:** `customers`, `policies`, `claims`, `payments`

| Table | Key columns |
|:--|:--|
| `customers` | `customer_id`, `name`, `email`, `date_of_birth`, `gender`, `state`, `credit_score` |
| `policies` | `policy_id`, `customer_id`, `type`, `premium`, `coverage_amount`, `start_date`, `end_date`, `status` |
| `claims` | `claim_id`, `policy_id`, `incident_date`, `claim_date`, `amount`, `status`, `description` |
| `payments` | `payment_id`, `policy_id`, `amount`, `payment_date`, `method`, `status` |

**Distributions:** Premiums lognormal by policy type (auto ~$1.2k/yr, home ~$1.5k/yr, life ~$800/yr). Claim rate ~8% of active policies. Coverage amounts lognormal (heavy right tail).

```python
tables = misata.generate("An insurance company with 2k customers, policies, and claims")
print(tables["claims"][["status", "amount"]].groupby("status").describe())
```

---

## Travel

**Trigger keywords:** `travel`, `hotel`, `flights`, `bookings`, `airline`, `airbnb`, `booking.com`, `expedia`, `hospitality`, `reservations`, `trips`

**Tables:** `users`, `hotels`, `flights`, `bookings`, `reviews`

| Table | Key columns |
|:--|:--|
| `users` | `user_id`, `first_name`, `last_name`, `email`, `country`, `loyalty_tier`, `signup_at` |
| `hotels` | `hotel_id`, `name`, `city`, `country`, `star_rating`, `price_per_night`, `total_rooms` |
| `flights` | `flight_id`, `origin`, `destination`, `airline`, `cabin`, `price`, `departure_at`, `seats_total`, `load_factor`, `seats_booked` |
| `bookings` | `booking_id`, `user_id`, `booking_type`, `status`, `total_price`, `booked_at`, `travel_date`, `cancellation_reason` |
| `reviews` | `review_id`, `booking_id`, `rating`, `title`, `body`, `posted_at` |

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
| `subscribers` | `subscriber_id`, `name`, `email`, `plan`, `country`, `joined_at`, `is_churned`, `churned_at` |
| `content` | `content_id`, `title`, `type`, `genre`, `release_year`, `duration_minutes`, `rating`, `language` |
| `watch_history` | `view_id`, `subscriber_id`, `content_id`, `watched_at`, `watch_duration_minutes`, `completed`, `device` |
| `ratings` | `rating_id`, `subscriber_id`, `content_id`, `score`, `rated_at` |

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
