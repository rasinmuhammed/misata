#!/usr/bin/env bash
# generate_seeds.sh — Regenerate the dbt seeds from the declared schema.
#
# misata.yaml declares the answer: monthly subscription revenue climbs from
# $50k to $200k, to the cent. misata dbt-known-answer writes those targets to
# seeds/expected_mrr.csv and tests/assert_expected_mrr.sql, which proves the
# dbt model reproduces them. Edit misata.yaml, then re-run this.

set -euo pipefail

echo "Generating dbt seeds with Misata (declared MRR curve)..."
echo ""

# --config makes generation deterministic and curve-conformant.
# users.csv and subscriptions.csv are (re)written into seeds/.
misata dbt-seed --config misata.yaml --seeds-dir seeds/ --force

# The answer key comes from the same declaration, never from copied numbers.
misata dbt-known-answer -c misata.yaml --declaration subscriptions.amount \
  --model monthly_mrr --column total_mrr --period-column subscription_month \
  --name expected_mrr

echo ""
echo "Seeds written. Now run:"
echo "  dbt seed && dbt run && dbt test"
echo ""
echo "dbt test runs assert_expected_mrr.sql: it fails if monthly_mrr does not"
echo "match seeds/expected_mrr.csv to the cent."
