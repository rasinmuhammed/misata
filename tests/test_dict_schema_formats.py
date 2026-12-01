"""Regression tests for from_dict_schema input formats and Oracle curve-awareness.

Covers the three 0.8.1.15 fixes:
  1. YAML-style envelope ({"name", "seed", "tables", "relationships"}) unwrap —
     previously parsed "tables" as a table named tables and generated garbage.
  2. references: "parent.key" string on foreign_key columns — previously never
     created a Relationship, so validation rejected the README's own example.
  3. Oracle row-count check is curve-aware — previously oracle["passed"] was
     False on perfectly curve-conformant datasets.
"""
import pandas as pd
import pytest

import misata


ENVELOPE_SCHEMA = {
    "name": "shop",
    "seed": 7,
    "tables": {
        "customers": {"rows": 300, "columns": {
            "customer_id": {"type": "int", "unique": True},
            "total_spent": {"type": "float", "rollup": {
                "from_table": "orders", "fk": "customer_id",
                "agg": "sum", "column": "amount"}},
        }},
        "orders": {"rows": 2000, "columns": {
            "order_id": {"type": "int", "unique": True},
            "customer_id": {"type": "foreign_key",
                            "references": "customers.customer_id"},
            "amount": {"type": "float", "min": 1, "max": 500},
        }},
    },
}


class TestEnvelopeFormat:
    def test_envelope_unwraps_to_real_tables(self):
        schema = misata.compat.from_dict_schema(ENVELOPE_SCHEMA)
        assert sorted(t.name for t in schema.tables) == ["customers", "orders"]
        assert schema.name == "shop"
        assert schema.seed == 7

    def test_references_string_builds_relationship(self):
        schema = misata.compat.from_dict_schema(ENVELOPE_SCHEMA)
        rels = [(r.parent_table, r.child_table, r.parent_key, r.child_key)
                for r in schema.relationships]
        assert ("customers", "orders", "customer_id", "customer_id") in rels

    def test_envelope_generates_with_fk_integrity_and_rollup(self):
        schema = misata.compat.from_dict_schema(ENVELOPE_SCHEMA)
        tables = misata.generate_from_schema(schema)
        assert set(tables) == {"customers", "orders"}
        orders, cust = tables["orders"], tables["customers"]
        assert (~orders["customer_id"].isin(cust["customer_id"])).sum() == 0
        real = orders.groupby("customer_id")["amount"].sum()
        merged = cust.set_index("customer_id").join(real.rename("real"))
        merged["real"] = merged["real"].fillna(0)
        assert ((merged["total_spent"] - merged["real"]).abs() > 0.01).sum() == 0

    def test_envelope_relationships_arrow_string(self):
        schema = misata.compat.from_dict_schema({
            "tables": {
                "users": {"rows": 50, "columns": {
                    "user_id": {"type": "int", "unique": True}}},
                "orders": {"rows": 200, "columns": {
                    "order_id": {"type": "int", "unique": True},
                    "user_id": {"type": "foreign_key"},
                    "amount": {"type": "float", "min": 5, "max": 50}}},
            },
            "relationships": ["users.user_id → orders.user_id"],
        })
        assert len(schema.relationships) == 1
        tables = misata.generate_from_schema(schema)
        orphans = (~tables["orders"]["user_id"]
                   .isin(tables["users"]["user_id"])).sum()
        assert orphans == 0

    def test_flat_format_unchanged(self):
        schema = misata.compat.from_dict_schema({
            "users": {"id": {"type": "integer", "primary_key": True},
                      "email": {"type": "email"}},
            "posts": {"id": {"type": "integer", "primary_key": True},
                      "user_id": {"type": "integer",
                                  "foreign_key": {"table": "users", "column": "id"}}},
        }, row_count=100)
        tables = misata.generate_from_schema(schema)
        assert set(tables) == {"users", "posts"}

    def test_table_literally_named_tables_of_columns_stays_flat(self):
        # A real table named "tables" whose values are column defs must NOT
        # be mistaken for the envelope.
        schema = misata.compat.from_dict_schema({
            "tables": {"id": {"type": "integer", "primary_key": True},
                       "label": {"type": "string"}},
        }, row_count=20)
        assert [t.name for t in schema.tables] == ["tables"]


class TestOracleCurveAwareRowCount:
    def test_oracle_passes_on_conformant_curve_dataset(self):
        schema = misata.compat.from_dict_schema({
            "__outcome_curves__": [{
                "table": "orders", "column": "amount",
                "time_column": "order_date", "time_unit": "month",
                "value_mode": "absolute", "start_date": "2024-01-01",
                "avg_transaction_value": 120.0,
                "curve_points": [{"month": 1, "target_value": 50000.0},
                                 {"month": 12, "target_value": 200000.0}],
            }],
            "orders": {"__rows__": 5000,
                       "order_id": {"type": "integer", "primary_key": True},
                       "amount": {"type": "float", "min": 5, "max": 500},
                       "order_date": {"type": "date"}},
        }, seed=42)
        tables = misata.generate_from_schema(schema)
        oracle = misata.reporting.build_oracle_report(tables, schema, seed=42)
        assert oracle["passed"] is True
        check = oracle["guarantees"]["row_count_fulfillment"]["tables"]["orders"]
        assert check["row_count_derived_from_outcome_curve"] is True
        assert check["passed"] is True

    def test_non_curve_table_row_count_still_strict(self):
        schema = misata.compat.from_dict_schema({
            "users": {"__rows__": 100,
                      "id": {"type": "integer", "primary_key": True}},
        }, seed=1)
        tables = misata.generate_from_schema(schema)
        # Drop rows to force a row-count failure.
        tables["users"] = tables["users"].head(50)
        oracle = misata.reporting.build_oracle_report(tables, schema, seed=1)
        check = oracle["guarantees"]["row_count_fulfillment"]["tables"]["users"]
        assert check["passed"] is False
        assert "row_count_derived_from_outcome_curve" not in check


class TestAnalyzeGenerationBundle:
    def test_default_runs_all_reports_with_attribute_access(self):
        schema = misata.compat.from_dict_schema({
            "users": {"__rows__": 60,
                      "id": {"type": "integer", "primary_key": True},
                      "age": {"type": "integer", "min": 18, "max": 90}},
        }, seed=2)
        tables = misata.generate_from_schema(schema)
        bundle = misata.reporting.analyze_generation(tables, schema)
        assert set(bundle) == {"privacy", "fidelity", "data_card"}
        assert bundle.fidelity.overall_score >= 0
        assert bundle.privacy is bundle.privacy_report
        assert bundle.fidelity is bundle.fidelity_report
        with pytest.raises(AttributeError):
            _ = bundle.nonexistent_report

    def test_explicit_empty_list_runs_nothing(self):
        schema = misata.compat.from_dict_schema({
            "users": {"__rows__": 10,
                      "id": {"type": "integer", "primary_key": True}},
        }, seed=2)
        tables = misata.generate_from_schema(schema)
        assert dict(misata.reporting.analyze_generation(tables, schema, reports=[])) == {}


class TestReferenceTableRealism:
    """0.8.1.16: lookup tables get distinct, head-noun-appropriate labels
    (misata.studio field report: property_types.name was Premium/Essential,
    listing_statuses had duplicate labels)."""

    def _gen(self, schema_dict, seed=9):
        return misata.generate_from_schema(misata.compat.from_dict_schema(schema_dict, seed=seed))

    def test_property_types_get_property_labels(self):
        t = self._gen({
            "property_types": {"__rows__": 7,
                "id": {"type": "integer", "primary_key": True},
                "name": {"type": "string"}},
        })["property_types"]
        vals = set(t["name"])
        assert len(vals) == 7, "reference labels must be distinct"
        assert vals & {"House", "Apartment", "Condo", "Townhouse", "Villa",
                       "Studio", "Duplex", "Penthouse", "Cottage", "Land"}, vals

    def test_statuses_tables_distinct_domain_labels(self):
        tables = self._gen({
            "listing_statuses": {"__rows__": 5,
                "id": {"type": "integer", "primary_key": True},
                "status": {"type": "string"}},
            "order_statuses": {"__rows__": 6,
                "id": {"type": "integer", "primary_key": True},
                "status": {"type": "string"}},
        })
        for name in ("listing_statuses", "order_statuses"):
            vals = list(tables[name]["status"])
            assert len(set(vals)) == len(vals), f"{name} labels must be distinct: {vals}"
        assert set(tables["listing_statuses"]["status"]) <= {
            "Active", "Pending", "Sold", "Under Offer", "Withdrawn",
            "Expired", "Coming Soon", "Off Market"}

    def test_lookup_choices_distinct_even_with_probabilities(self):
        t = self._gen({
            "payment_methods": {"__rows__": 4,
                "id": {"type": "integer", "primary_key": True},
                "name": {"type": "categorical",
                         "choices": ["Card", "Cash", "Wire", "PayPal"],
                         "probabilities": [0.7, 0.1, 0.1, 0.1]}},
        })["payment_methods"]
        vals = list(t["name"])
        assert len(set(vals)) == 4, vals


class TestRelativeDefaultStd:
    """0.8.1.16: a mean without std must get a mean-scaled default, not a fixed
    20 (price mean=80000 rendered visually constant and correlation-dead)."""

    def test_float_mean_only_gets_scaled_spread(self):
        t = misata.generate_from_schema(misata.compat.from_dict_schema({
            "listings": {"__rows__": 4000,
                "id": {"type": "integer", "primary_key": True},
                "price": {"type": "float", "mean": 80000}},
        }, seed=3))["listings"]
        rel_spread = t["price"].std() / t["price"].mean()
        assert rel_spread > 0.10, f"relative spread {rel_spread:.4f} too tight"

    def test_correlations_deliver_on_mean_only_column(self):
        t = misata.generate_from_schema(misata.compat.from_dict_schema({
            "listings": {"__rows__": 6000,
                "__correlations__": [
                    {"col_a": "price", "col_b": "sqft", "r": 0.65},
                    {"col_a": "price", "col_b": "distance", "r": -0.45}],
                "id": {"type": "integer", "primary_key": True},
                "price": {"type": "float", "mean": 450000},
                "sqft": {"type": "integer", "min": 400, "max": 5000},
                "distance": {"type": "float", "min": 0.1, "max": 30}},
        }, seed=3))["listings"]
        c = t[["price", "sqft", "distance"]].corr()
        assert abs(c.loc["price", "sqft"] - 0.65) < 0.08
        assert abs(c.loc["price", "distance"] + 0.45) < 0.08

    def test_explicit_std_still_wins(self):
        t = misata.generate_from_schema(misata.compat.from_dict_schema({
            "x": {"__rows__": 3000,
                "id": {"type": "integer", "primary_key": True},
                "v": {"type": "float", "mean": 1000, "std": 10}},
        }, seed=4))["x"]
        assert 8 < t["v"].std() < 12


class TestB2BMarketplaceFieldReport:
    """0.8.1.17: fixes from the B2B-marketplace studio field report —
    buyer_segments got person names, supplier_sizes got company names,
    annual_gmv was constant 50000, and hq_city sat in the wrong hq_country."""

    def test_segments_and_sizes_get_labels_not_names(self):
        tables = misata.generate_from_schema(misata.compat.from_dict_schema({
            "buyer_segments": {"__rows__": 5,
                "id": {"type": "integer", "primary_key": True},
                "name": {"type": "string"}},
            "supplier_sizes": {"__rows__": 3,
                "id": {"type": "integer", "primary_key": True},
                "name": {"type": "string"}},
            "plan_tiers": {"__rows__": 4,
                "id": {"type": "integer", "primary_key": True},
                "name": {"type": "string"}},
        }, seed=11))
        segs = set(tables["buyer_segments"]["name"])
        assert segs <= {"Enterprise", "Mid-Market", "SMB", "Startup",
                        "Individual", "Government", "Non-Profit", "Education"}, segs
        sizes = set(tables["supplier_sizes"]["name"])
        assert sizes <= {"Micro", "Small", "Medium", "Large", "Enterprise"}, sizes
        tiers = set(tables["plan_tiers"]["name"])
        assert tiers <= {"Free", "Basic", "Pro", "Business", "Enterprise"}, tiers
        for tname in ("buyer_segments", "supplier_sizes", "plan_tiers"):
            vals = list(tables[tname].iloc[:, 1])
            assert len(set(vals)) == len(vals), f"{tname} labels must be distinct"

    def test_llm_spread_sanitizer(self):
        from misata.llm_parser import _sanitize_numeric_spread
        # min == max money column widens
        p = _sanitize_numeric_spread("annual_gmv", "float", {"min": 50000, "max": 50000})
        assert p["min"] < 50000 < p["max"]
        # degenerate std gets rescaled
        p = _sanitize_numeric_spread("annual_gmv", "float", {"mean": 50000, "std": 5})
        assert p["std"] == 12500.0
        # missing std gets mean-scaled default
        p = _sanitize_numeric_spread("order_value", "float", {"mean": 1200})
        assert p["std"] == 300.0
        # non-money and legit specs untouched
        assert _sanitize_numeric_spread("year_built", "int", {"mean": 1985, "std": 20}) \
            == {"mean": 1985, "std": 20}
        assert _sanitize_numeric_spread("price", "float", {"mean": 100, "std": 30}) \
            == {"mean": 100, "std": 30}

    def test_city_belongs_to_row_country(self):
        from misata.realism import COUNTRY_CITIES
        t = misata.generate_from_schema(misata.compat.from_dict_schema({
            "suppliers": {"__rows__": 200,
                "id": {"type": "integer", "primary_key": True},
                "hq_city": {"type": "string"},
                "hq_country": {"type": "string"}},
        }, seed=12))["suppliers"]
        bad = sum(
            1 for _, r in t.iterrows()
            if str(r["hq_country"]) in COUNTRY_CITIES
            and str(r["hq_city"]) not in COUNTRY_CITIES[str(r["hq_country"])]
        )
        assert bad == 0, f"{bad} rows have a city outside their country"


class TestHospitalFieldReport:
    """0.8.1.18: clinical columns must never hold business filler, and a
    hospital's departments are clinical (studio field report)."""

    def test_clinical_columns_get_medical_values(self):
        from misata.vocab_seeds import (
            BLOOD_TYPES, COMMON_DIAGNOSES, LAB_TESTS, MEDICATIONS,
            MEDICAL_DEPARTMENTS, MEDICAL_SPECIALTIES,
        )
        t = misata.generate_from_schema(misata.compat.from_dict_schema({
            "__domain__": "healthcare",
            "departments": {"__rows__": 6,
                "id": {"type": "integer", "primary_key": True},
                "name": {"type": "string"}},
            "doctors": {"__rows__": 5,
                "id": {"type": "integer", "primary_key": True},
                "specialty": {"type": "string"}},
            "patients": {"__rows__": 5,
                "id": {"type": "integer", "primary_key": True},
                "blood_type": {"type": "string"}},
            "admissions": {"__rows__": 5,
                "id": {"type": "integer", "primary_key": True},
                "diagnosis": {"type": "string"}},
            "lab_results": {"__rows__": 5,
                "id": {"type": "integer", "primary_key": True},
                "test_name": {"type": "string"}},
            "prescriptions": {"__rows__": 5,
                "id": {"type": "integer", "primary_key": True},
                "medication_name": {"type": "string"},
                "dosage": {"type": "string"}},
        }, seed=5))
        assert set(t["departments"]["name"]) <= set(MEDICAL_DEPARTMENTS)
        assert set(t["doctors"]["specialty"]) <= set(MEDICAL_SPECIALTIES)
        assert set(t["patients"]["blood_type"]) <= set(BLOOD_TYPES)
        assert set(t["admissions"]["diagnosis"]) <= set(COMMON_DIAGNOSES)
        assert set(t["lab_results"]["test_name"]) <= set(LAB_TESTS)
        assert set(t["prescriptions"]["medication_name"]) <= set(MEDICATIONS)
        assert all(" mg" in d for d in t["prescriptions"]["dosage"])


class TestMultiplierCurveDropped:
    """0.8.1.19: an LLM emitting surge multipliers (0.92–1.15) as absolute
    fare totals must have the curve dropped, not fail generation with 12
    infeasibility errors (ride-share field report)."""

    def test_multiplier_shaped_curve_is_dropped(self):
        import warnings as w
        from misata.llm_parser import LLMSchemaGenerator
        gen = LLMSchemaGenerator.__new__(LLMSchemaGenerator)  # skip API init
        schema_dict = {
            "name": "rides",
            "tables": [{"name": "trips", "row_count": 100}],
            "columns": {"trips": [
                {"name": "id", "type": "int", "unique": True},
                {"name": "fare_amount", "type": "float",
                 "distribution_params": {"min": 3.5, "max": 80}},
                {"name": "trip_date", "type": "date"},
            ]},
            "outcome_curves": [{
                "table": "trips", "column": "fare_amount",
                "time_column": "trip_date", "time_unit": "month",
                "value_mode": "absolute",
                "curve_points": [{"month": i + 1, "target_value": v}
                                 for i, v in enumerate(
                                     [0.92, 0.88, 0.95, 0.98, 1.02, 1.06])],
            }],
        }
        with w.catch_warnings(record=True) as caught:
            w.simplefilter("always")
            config = gen._parse_schema(schema_dict)
        assert config.outcome_curves == []
        assert any("multiplier" in str(x.message) for x in caught)
        # And generation now succeeds instead of raising 12 issues.
        tables = misata.generate_from_schema(config)
        assert len(tables["trips"]) > 0


class TestCardinalityRealism:
    """0.8.1.21: fact tables (2+ FKs) must not share their parents' row count
    (10k drivers / 10k riders / 10k trips field report)."""

    def test_uniform_rows_scale_fact_table(self):
        import warnings as w
        from misata.llm_parser import LLMSchemaGenerator
        gen = LLMSchemaGenerator.__new__(LLMSchemaGenerator)
        sd = {
            "name": "rides",
            "tables": [{"name": "drivers", "row_count": 1000},
                       {"name": "riders", "row_count": 1000},
                       {"name": "trips", "row_count": 1000}],
            "columns": {
                "drivers": [{"name": "id", "type": "int", "unique": True}],
                "riders": [{"name": "id", "type": "int", "unique": True}],
                "trips": [
                    {"name": "id", "type": "int", "unique": True},
                    {"name": "driver_id", "type": "foreign_key"},
                    {"name": "rider_id", "type": "foreign_key"},
                ],
            },
            "relationships": [
                {"parent_table": "drivers", "child_table": "trips",
                 "parent_key": "id", "child_key": "driver_id"},
                {"parent_table": "riders", "child_table": "trips",
                 "parent_key": "id", "child_key": "rider_id"},
            ],
        }
        with w.catch_warnings():
            w.simplefilter("ignore")
            config = gen._parse_schema(sd)
        rows = {t.name: t.row_count for t in config.tables}
        assert rows["trips"] == 10000, rows
        assert rows["drivers"] == 1000 and rows["riders"] == 1000


class TestRideShareFieldReportV3:
    """0.8.1.22: fuzzy head matching for reference pools + vehicle coherence
    (ride-share field report v3: surge_pricing_event_types got Team/Advanced,
    vehicles.model and license_plate got marketing sentences)."""

    def _gen(self, schema_dict, seed=11):
        return misata.generate_from_schema(misata.compat.from_dict_schema(schema_dict, seed=seed))

    def test_surge_pricing_event_types_use_surge_pool(self):
        t = self._gen({
            "surge_pricing_event_types": {"__rows__": 6,
                "id": {"type": "integer", "primary_key": True},
                "event_type": {"type": "string"}},
        })["surge_pricing_event_types"]
        vals = set(t["event_type"])
        assert vals <= {"High Demand", "Concert", "Sporting Event", "Bad Weather",
                        "Rush Hour", "Airport Peak", "Holiday", "Festival"}, vals

    def test_driver_statuses_use_driver_pool(self):
        t = self._gen({
            "driver_statuses": {"__rows__": 5,
                "id": {"type": "integer", "primary_key": True},
                "status": {"type": "string"}},
        })["driver_statuses"]
        vals = set(t["status"])
        assert vals <= {"Online", "Offline", "On Trip", "Available", "On Break",
                        "Pending Approval", "Suspended", "Deactivated"}, vals

    def test_vehicle_model_coheres_with_make_and_plate_is_code(self):
        import re as _re
        t = self._gen({
            "vehicles": {"__rows__": 200,
                "id": {"type": "integer", "primary_key": True},
                "make": {"type": "categorical",
                         "choices": ["Toyota", "Honda", "Tesla"]},
                "model": {"type": "string"},
                "license_plate": {"type": "string"}},
        })["vehicles"]
        from misata.vocab_seeds import VEHICLE_MODELS_BY_MAKE
        ok = sum(
            str(m) in VEHICLE_MODELS_BY_MAKE.get(str(mk).lower(), [])
            for mk, m in zip(t["make"], t["model"])
        )
        assert ok / len(t) > 0.9, f"only {ok}/{len(t)} models match their make"
        assert all(_re.fullmatch(r"[A-Z]{3}[- ]?\d{4}|\d[A-Z]{3}-\d{3}|\d{3}-[A-Z]{4}", str(p))
                   for p in t["license_plate"]), list(t["license_plate"][:5])

    def test_tier_fees_monotonic_with_rank(self):
        t = self._gen({
            "rider_membership_tiers": {"__rows__": 4,
                "id": {"type": "integer", "primary_key": True},
                "tier": {"type": "string"},
                "monthly_fee": {"type": "float", "min": 0, "max": 200}},
        })["rider_membership_tiers"]
        order = ["Free", "Basic", "Bronze", "Silver", "Gold", "Platinum", "Diamond", "Elite"]
        ranked = sorted(zip(t["tier"], t["monthly_fee"]), key=lambda p: order.index(p[0]))
        fees = [f for _, f in ranked]
        assert fees == sorted(fees), ranked

    def test_plan_price_and_limit_monotonic(self):
        t = self._gen({
            "subscription_plans": {"__rows__": 5,
                "id": {"type": "integer", "primary_key": True},
                "name": {"type": "categorical",
                         "choices": ["Free", "Basic", "Pro", "Business", "Enterprise"]},
                "price": {"type": "float", "min": 0, "max": 100},
                "api_limit": {"type": "integer", "min": 100, "max": 100000}},
        })["subscription_plans"]
        order = ["Free", "Basic", "Pro", "Business", "Enterprise"]
        ranked = sorted(zip(t["name"], t["price"], t["api_limit"]),
                        key=lambda p: order.index(p[0]))
        assert [p for _, p, _ in ranked] == sorted(p for _, p, _ in ranked), ranked
        assert [lim for _, _, lim in ranked] == sorted(lim for _, _, lim in ranked), ranked

    def test_temporal_gaps_compressed_and_duration_reconciled(self):
        import pandas as pd
        t = self._gen({
            "trips": {"__rows__": 800,
                "id": {"type": "integer", "primary_key": True},
                "request_time": {"type": "datetime", "min": "2025-01-01", "max": "2025-12-31"},
                "pickup_time": {"type": "datetime", "min": "2025-01-01", "max": "2025-12-31"},
                "dropoff_time": {"type": "datetime", "min": "2025-01-01", "max": "2025-12-31"},
                "trip_duration_minutes": {"type": "integer", "min": 5, "max": 55}},
        })["trips"]
        req = pd.to_datetime(t["request_time"])
        pu = pd.to_datetime(t["pickup_time"])
        do = pd.to_datetime(t["dropoff_time"])
        assert ((req <= pu) & (pu <= do)).all()
        wait_min = (pu - req).dt.total_seconds() / 60
        assert wait_min.max() <= 181, wait_min.max()
        ride_min = (do - pu).dt.total_seconds() / 60
        assert (abs(ride_min - t["trip_duration_minutes"]) < 0.02).all()

    def test_date_scale_spans_not_compressed(self):
        import pandas as pd
        t = self._gen({
            "leases": {"__rows__": 400,
                "id": {"type": "integer", "primary_key": True},
                "start_date": {"type": "date", "min": "2023-01-01", "max": "2024-12-31"},
                "end_date": {"type": "date", "min": "2023-06-01", "max": "2026-12-31"}},
        })["leases"]
        days = (pd.to_datetime(t["end_date"]) - pd.to_datetime(t["start_date"])).dt.days
        assert days.median() > 90, "lease spans must not be event-compressed"

    def test_fare_amount_derived_from_base_and_multiplier(self):
        import numpy as np
        t = self._gen({
            "trips": {"__rows__": 500,
                "id": {"type": "integer", "primary_key": True},
                "base_fare": {"type": "float", "min": 2.5, "max": 25},
                "surge_multiplier": {"type": "categorical",
                                     "choices": [1.0, 1.2, 1.5, 2.0, 3.0]},
                "fare_amount": {"type": "float", "min": 2, "max": 80},
                "tip_amount": {"type": "float", "min": 0, "max": 15}},
        })["trips"]
        calc = np.round(t["base_fare"].astype(float) * t["surge_multiplier"].astype(float), 2)
        assert (abs(t["fare_amount"] - calc) < 0.011).all()
        assert t["tip_amount"].std() > 1, "unrelated money columns must not be rewritten"


class TestSchemaContractPhase2:
    """0.8.1.22: the LLM value contract — schema-embedded vocabulary block,
    nested-columns hoist, state-machine FK label→id + inline_data extension,
    depends_on FK-id key coercion, lifetime_* rollup inference."""

    def _parse(self, sd):
        import warnings as w
        from misata.llm_parser import LLMSchemaGenerator
        gen = LLMSchemaGenerator.__new__(LLMSchemaGenerator)
        with w.catch_warnings():
            w.simplefilter("ignore")
            return gen._parse_schema(sd)

    def test_schema_vocabulary_block_feeds_text_columns(self):
        cfg = self._parse({
            "name": "Falconry",
            "vocabulary": {"species": ["Peregrine Falcon", "Harris Hawk",
                                       "Gyrfalcon", "Saker Falcon", "Goshawk"]},
            "tables": [{"name": "birds", "row_count": 200}],
            "columns": {"birds": [
                {"name": "id", "type": "int", "unique": True},
                {"name": "species", "type": "text"}]},
        })
        assert cfg.vocabularies and "species" in cfg.vocabularies
        t = misata.generate_from_schema(cfg)["birds"]
        assert set(t["species"].unique()) <= set(cfg.vocabularies["species"])

    def test_nested_table_columns_are_hoisted(self):
        cfg = self._parse({
            "name": "x",
            "tables": [{"name": "widgets", "row_count": 50, "columns": [
                {"name": "id", "type": "int", "unique": True},
                {"name": "size_cm", "type": "float", "distribution_params": {"min": 1, "max": 9}}]}],
        })
        assert len(cfg.columns.get("widgets", [])) == 2

    def test_state_machine_fk_label_resolves_and_extends_lookup(self):
        cfg = self._parse({
            "name": "rides",
            "tables": [
                {"name": "trip_statuses", "is_reference": True,
                 "inline_data": [{"id": 1, "status": "Requested"},
                                 {"id": 2, "status": "Completed"}]},
                {"name": "trips", "row_count": 2000,
                 "state_machine": {"state_column": "status_id",
                    "initial_state": "Requested",
                    "transitions": {"Requested": {"Completed": 0.9, "Cancelled": 0.1}}}},
            ],
            "columns": {"trips": [{"name": "id", "type": "int", "unique": True},
                                  {"name": "status_id", "type": "foreign_key"}]},
            "relationships": [{"parent_table": "trip_statuses", "child_table": "trips",
                               "parent_key": "id", "child_key": "status_id"}],
        })
        t = misata.generate_from_schema(cfg)
        trips, statuses = t["trips"], t["trip_statuses"]
        assert "Cancelled" in set(statuses["status"]), "missing state must be added"
        assert (~trips["status_id"].isin(statuses["id"])).sum() == 0, "no orphan FKs"
        labels = trips["status_id"].map(dict(zip(statuses["id"], statuses["status"])))
        assert {"Completed", "Cancelled"} <= set(labels.unique())

    def test_depends_on_with_fk_id_keys_coerces(self):
        cfg = self._parse({
            "name": "x",
            "tables": [
                {"name": "techniques", "is_reference": True,
                 "inline_data": [{"id": 1, "name": "A"}, {"id": 2, "name": "B"}]},
                {"name": "sessions", "row_count": 4000},
            ],
            "columns": {"sessions": [
                {"name": "id", "type": "int", "unique": True},
                {"name": "technique_id", "type": "foreign_key"},
                {"name": "success", "type": "boolean",
                 "distribution_params": {"depends_on": "technique_id",
                                         "mapping": {"1": 0.9, "2": 0.3}}}]},
            "relationships": [{"parent_table": "techniques", "child_table": "sessions",
                               "parent_key": "id", "child_key": "technique_id"}],
        })
        s = misata.generate_from_schema(cfg)["sessions"]
        by = s.groupby("technique_id")["success"].mean()
        assert by.loc[1] > 0.75 and by.loc[2] < 0.45, by.to_dict()

    def test_lifetime_count_rollup_inferred(self):
        cfg = self._parse({
            "name": "x",
            "tables": [
                {"name": "riders", "row_count": 300},
                {"name": "trips", "row_count": 3000},
            ],
            "columns": {
                "riders": [{"name": "id", "type": "int", "unique": True},
                           {"name": "lifetime_trips", "type": "int"}],
                "trips": [{"name": "id", "type": "int", "unique": True},
                          {"name": "rider_id", "type": "foreign_key"}]},
            "relationships": [{"parent_table": "riders", "child_table": "trips",
                               "parent_key": "id", "child_key": "rider_id"}],
        })
        t = misata.generate_from_schema(cfg)
        real = t["trips"].groupby("rider_id").size()
        merged = t["riders"].set_index("id")
        err = (merged["lifetime_trips"] - real.reindex(merged.index).fillna(0)).abs().max()
        assert err == 0, f"lifetime_trips must equal real trip count (max err {err})"

    def test_label_column_without_choices_warns(self):
        import warnings as w
        from misata.llm_parser import LLMSchemaGenerator
        gen = LLMSchemaGenerator.__new__(LLMSchemaGenerator)
        with w.catch_warnings(record=True) as ws:
            w.simplefilter("always")
            gen._parse_schema({
                "name": "x",
                "tables": [{"name": "repairs", "row_count": 100}],
                "columns": {"repairs": [
                    {"name": "id", "type": "int", "unique": True},
                    {"name": "repair_type", "type": "text"}]},
            })
        assert any("label column" in str(x.message) for x in ws)


class TestReleaseGate0_8_1_22:
    """0.8.1.22: engine hardening surfaced by the 5-domain release-gate audit —
    lognormal log-space mean disambiguation, malformed-choice sanitizer,
    dispatch temporal ordering."""

    def _parse(self, sd):
        import warnings as w
        from misata.llm_parser import LLMSchemaGenerator
        gen = LLMSchemaGenerator.__new__(LLMSchemaGenerator)
        with w.catch_warnings():
            w.simplefilter("ignore")
            return gen._parse_schema(sd)

    def test_lognormal_mu_sigma_helper(self):
        from misata.simulator import _lognormal_mu_sigma
        import math
        mu, sigma = _lognormal_mu_sigma(12.5, 0.6, 80000)
        assert mu == 12.5 and sigma == 0.6
        assert math.exp(mu) > 80000
        mu2, sigma2 = _lognormal_mu_sigma(100.0, 40.0, None)
        assert abs(math.exp(mu2) - 100.0) < 20

    def test_lognormal_small_mean_large_min_is_log_space(self):
        # The canonical real-estate example: mean 12.5, min 80000 used to clip
        # every row onto 80000. mean must be read as log-space mu.
        t = misata.generate_from_schema(misata.compat.from_dict_schema({
            "listings": {"__rows__": 5000,
                "id": {"type": "integer", "primary_key": True},
                "price": {"type": "float", "distribution": "lognormal",
                          "mean": 12.5, "std": 0.6, "min": 80000, "decimals": 0}},
        }, seed=3))["listings"]
        p = t["price"]
        assert p.nunique() > 1000, "prices must vary, not clip to min"
        assert 150_000 < p.median() < 500_000, f"median {p.median()}"

    def test_arithmetic_lognormal_still_works(self):
        # A normal arithmetic-mean lognormal (mean 100, no huge min) is untouched.
        t = misata.generate_from_schema(misata.compat.from_dict_schema({
            "x": {"__rows__": 5000, "id": {"type": "integer", "primary_key": True},
                  "v": {"type": "float", "distribution": "lognormal",
                        "mean": 100, "std": 40}},
        }, seed=4))["x"]
        assert 70 < t["v"].median() < 130, t["v"].median()

    def test_malformed_concatenated_choices_do_not_crash(self):
        # LLMs sometimes emit choices/probabilities collapsed into one token.
        cfg = self._parse({
            "name": "x",
            "tables": [{"name": "listings", "row_count": 500}],
            "columns": {"listings": [
                {"name": "id", "type": "int", "unique": True},
                {"name": "bedrooms", "type": "int", "distribution_params": {
                    "distribution": "categorical", "choices": [123456],
                    "probabilities": ["0.050.200.350.250.100.05"]}},
                {"name": "bathrooms", "type": "float", "distribution_params": {
                    "distribution": "categorical", "choices": ["1.01.52.02.53.0"],
                    "probabilities": ["0.150.250.350.200.05"]}}]},
        })
        t = misata.generate_from_schema(cfg)["listings"]  # must not raise
        assert t["bedrooms"].between(1, 6).all()
        assert t["bathrooms"].between(1.0, 3.5).all()

    def test_dispatch_arrival_chain_ordered(self):
        import pandas as pd
        t = misata.generate_from_schema(misata.compat.from_dict_schema({
            "missions": {"__rows__": 600,
                "id": {"type": "integer", "primary_key": True},
                "dispatch_date": {"type": "datetime", "min": "2024-01-01", "max": "2025-12-31"},
                "arrival_date": {"type": "datetime", "min": "2024-01-01", "max": "2025-12-31"}},
        }, seed=5))["missions"]
        assert (pd.to_datetime(t["arrival_date"]) >= pd.to_datetime(t["dispatch_date"])).all()


class TestFraudFieldReportEngine:
    """0.8.1.26: engine-side fixes from the credit-card fraud field report —
    unsupported regex patterns fall back to semantics, denormalized parent
    attributes agree, merchant/transaction pools, real MCC codes."""

    def _gen(self, sd, seed=9):
        return misata.generate_from_schema(misata.compat.from_dict_schema(sd, seed=seed))

    def test_unsupported_pattern_falls_back_to_semantic(self):
        t = self._gen({
            "merchants": {"__rows__": 100,
                "id": {"type": "integer", "primary_key": True},
                "merchant_name": {"type": "text",
                                  "pattern": "Et+( Sj+){1,2}"}},
        })["merchants"]
        import re as _re
        leaked = t["merchant_name"].astype(str).apply(
            lambda v: bool(_re.search(r"[+{}()\\]", v))).sum()
        assert leaked == 0, list(t["merchant_name"][:3])

    def test_supported_pattern_still_expands(self):
        import re as _re
        t = self._gen({
            "orders": {"__rows__": 50,
                "id": {"type": "integer", "primary_key": True},
                "ref": {"type": "text", "pattern": "ORD-\\d{5}"}},
        })["orders"]
        assert all(_re.fullmatch(r"ORD-\d{5}", str(v)) for v in t["ref"])

    def test_denormalized_parent_column_agrees(self):
        tables = self._gen({
            "merchants": {"__rows__": 40,
                "id": {"type": "integer", "primary_key": True},
                "merchant_city": {"type": "text", "text_type": "city"}},
            "transactions": {"__rows__": 2000,
                "id": {"type": "integer", "primary_key": True},
                "merchant_id": {"type": "integer",
                                "foreign_key": {"table": "merchants", "column": "id"}},
                "merchant_city": {"type": "text", "text_type": "city"}},
        })
        tx, m = tables["transactions"], tables["merchants"]
        j = tx.merge(m, left_on="merchant_id", right_on="id", suffixes=("", "_p"))
        agree = (j["merchant_city"] == j["merchant_city_p"]).mean()
        assert agree > 0.99, f"only {agree:.1%} agree"

    def test_merchant_categories_and_transaction_lookups(self):
        tables = self._gen({
            "merchant_categories": {"__rows__": 8,
                "id": {"type": "integer", "primary_key": True},
                "name": {"type": "string"}},
            "transaction_channels": {"__rows__": 5,
                "id": {"type": "integer", "primary_key": True},
                "name": {"type": "string"}},
            "transaction_statuses": {"__rows__": 5,
                "id": {"type": "integer", "primary_key": True},
                "status": {"type": "string"}},
        })
        assert set(tables["merchant_categories"]["name"]) <= {
            "Grocery", "Restaurants & Dining", "Fuel & Convenience",
            "Travel & Airlines", "Electronics", "Pharmacy & Health",
            "Entertainment", "Apparel & Accessories", "Utilities & Telecom",
            "Digital Goods"}
        assert set(tables["transaction_channels"]["name"]) <= {
            "Online", "In-store", "Contactless", "Phone Order",
            "Recurring", "ATM", "Mobile Wallet"}
        assert set(tables["transaction_statuses"]["status"]) <= {
            "Approved", "Declined", "Pending", "Settled",
            "Reversed", "Refunded", "Flagged for Review"}

    def test_mcc_codes_are_real(self):
        t = self._gen({
            "merchants": {"__rows__": 200,
                "id": {"type": "integer", "primary_key": True},
                "mcc_code": {"type": "string"}},
        })["merchants"]
        real = {"5411", "5812", "5814", "5541", "4111", "5912", "5999",
                "5311", "7011", "5732", "4899", "5942", "5651", "5945",
                "4121", "5813", "5921", "7832", "8011", "8062", "4816",
                "5967", "6011", "4814", "5122"}
        assert set(t["mcc_code"].astype(str)) <= real


class TestCurveBoundConflicts:
    """An exact per-period target that is infeasible under the column's declared
    min/max (target 100 for a month with hundreds of planned rows and min=50)
    must warn loudly, flag conformance_preview, and flag the Oracle — never
    violate the declared bound silently. Precedence: aggregate wins."""

    def _schema(self, seed=7):
        return misata.compat.from_dict_schema({
            "__outcome_curves__": [{
                "table": "orders", "column": "amount",
                "time_column": "order_date", "time_unit": "month",
                "value_mode": "absolute", "start_date": "2024-01-01",
                "curve_points": [{"month": 1, "target_value": 100.0},
                                 {"month": 2, "target_value": 120.0}],
            }],
            "orders": {"__rows__": 2000,
                       "order_id": {"type": "integer", "primary_key": True},
                       "amount": {"type": "float", "min": 50, "max": 500},
                       "order_date": {"type": "date"}},
        }, seed=seed)

    def test_infeasible_period_target_warns_and_names_the_sacrifice(self):
        schema = self._schema()
        with pytest.warns(UserWarning, match="infeasible under the declared min=50"):
            tables = misata.generate_from_schema(schema)
        # Precedence is documented behavior: the aggregate is hit exactly...
        orders = tables["orders"]
        ts = pd.to_datetime(orders["order_date"])
        jan_sum = orders.loc[ts.dt.month == 1, "amount"].sum()
        assert abs(jan_sum - 100.0) < 0.5
        # ...at the cost of the declared min bound.
        assert orders["amount"].min() < 50

    def test_conformance_preview_flags_bound_conflict(self):
        preview = misata.experimental.conformance_preview(self._schema())
        assert preview.bounds_respected is False
        assert preview.curves[0].bounds_respected is False
        assert any("takes\nprecedence" in w or "takes precedence" in w
                   for w in preview.warnings)
        assert preview.to_dict()["bounds_respected"] is False
        # AME itself is still achievable — only the marginal bound is lost.
        assert preview.ame_achievable is True

    def test_oracle_flags_bound_violation_without_failing_ame(self):
        import warnings as w
        schema = self._schema()
        with w.catch_warnings():
            w.simplefilter("ignore")
            tables = misata.generate_from_schema(schema)
        oracle = misata.reporting.build_oracle_report(tables, schema, seed=7)
        kpi = oracle["guarantees"]["kpi_conformance"]
        assert kpi["bounds_passed"] is False
        curve = kpi["outcome_curves"][0]
        assert curve["bounds_passed"] is False
        flagged = [p for p in curve["periods"] if not p["bounds_respected"]]
        assert flagged, "no period carries the bound-violation flag"
        assert flagged[0]["bound_violation"]["rows_below_min"] > 0
        # The aggregate target itself was still met (AME check unchanged).
        assert curve["passed"] is True

    def test_feasible_targets_keep_bounds_flag_clean(self):
        schema = misata.compat.from_dict_schema({
            "__outcome_curves__": [{
                "table": "orders", "column": "amount",
                "time_column": "order_date", "time_unit": "month",
                "value_mode": "absolute", "start_date": "2024-01-01",
                "avg_transaction_value": 120.0,
                "curve_points": [{"month": 1, "target_value": 50000.0},
                                 {"month": 2, "target_value": 60000.0}],
            }],
            "orders": {"__rows__": 1000,
                       "order_id": {"type": "integer", "primary_key": True},
                       "amount": {"type": "float", "min": 5, "max": 500},
                       "order_date": {"type": "date"}},
        }, seed=7)
        preview = misata.experimental.conformance_preview(schema)
        assert preview.bounds_respected is True
        assert preview.curves[0].bounds_respected is True


class TestSelfReferentialFkExcludesSelf:
    """employees.manager_id → employees.id must never assign a row as its own
    manager, while keeping referential integrity (ids only from the table)."""

    def _employees(self, rows, seed=11):
        schema = misata.compat.from_dict_schema({
            "employees": {"__rows__": rows,
                "id": {"type": "integer", "primary_key": True},
                "manager_id": {"type": "integer",
                               "foreign_key": {"table": "employees", "column": "id"}},
            }}, seed=seed)
        return misata.generate_from_schema(schema)["employees"]

    def test_no_row_is_its_own_manager(self):
        df = self._employees(500)
        managed = df.dropna(subset=["manager_id"])
        self_managed = (managed["manager_id"].astype("int64")
                        == managed["id"].astype("int64")).sum()
        assert self_managed == 0, f"{self_managed} rows are their own manager"

    def test_self_fk_keeps_referential_integrity(self):
        df = self._employees(300, seed=3)
        managed = df.dropna(subset=["manager_id"])
        assert set(managed["manager_id"].astype("int64")).issubset(
            set(df["id"].astype("int64")))

    def test_single_row_table_gets_null_manager(self):
        df = self._employees(1)
        assert len(df) == 1
        assert pd.isna(df["manager_id"].iloc[0])


class TestCurvePeriodLabels:
    """The period spelling the published JSON Schema requires must work.

    `curve_points[].period` is documented as a string label such as '2024-01',
    and the fact engine's sort key called int() on it. So the one spelling the
    schema demands was the one that crashed, with a bare ValueError raised from
    inside a sort comparator. `misata generate` died on the flagship feature and
    `misata lint` reported it as a warning.
    """

    def _schema(self, points):
        from misata.schema import Column, OutcomeCurve, SchemaConfig, Table
        return SchemaConfig(
            name="curve", seed=3,
            tables=[Table(name="orders", row_count=1200)],
            columns={"orders": [
                Column(name="order_id", type="int", unique=True,
                       distribution_params={"min": 1, "max": 99999}),
                Column(name="order_date", type="datetime",
                       distribution_params={"start": "2025-01-01",
                                            "end": "2025-03-31"}),
                Column(name="revenue", type="float",
                       distribution_params={"min": 1.0, "max": 5000.0}),
            ]},
            outcome_curves=[OutcomeCurve(
                table="orders", column="revenue", time_column="order_date",
                time_unit="month", pattern_type="custom", value_mode="absolute",
                curve_points=points)],
        )

    ISO = [{"period": "2025-01", "value": 100_000.0},
           {"period": "2025-02", "value": 120_000.0},
           {"period": "2025-03", "value": 90_000.0}]

    def test_iso_period_labels_generate(self):
        import misata
        tables = misata.generate_from_schema(self._schema(self.ISO))
        assert len(tables["orders"]) == 1200

    def test_iso_period_targets_hold_exactly(self):
        import misata
        import pandas as pd
        orders = misata.generate_from_schema(self._schema(self.ISO))["orders"]
        got = orders.groupby(
            pd.to_datetime(orders["order_date"]).dt.strftime("%Y-%m")
        )["revenue"].sum()
        for point in self.ISO:
            assert abs(got[point["period"]] - point["value"]) < 0.01, (
                f"{point['period']}: declared {point['value']}, got {got[point['period']]}")

    def test_points_out_of_order_are_sorted_not_crashed(self):
        """The crash was in a sort key, so the ordering path is the one to poke."""
        import misata
        shuffled = [self.ISO[2], self.ISO[0], self.ISO[1]]
        assert len(misata.generate_from_schema(self._schema(shuffled))["orders"]) == 1200

    def test_a_numeric_period_still_works(self):
        """Integer labels were the only spelling that used to work. Keep them."""
        import misata
        points = [{"period": 1, "value": 100_000.0},
                  {"period": 2, "value": 120_000.0}]
        assert len(misata.generate_from_schema(self._schema(points))["orders"]) == 1200

    def test_mixed_numeric_and_text_labels_do_not_raise_typeerror(self):
        """A key that is sometimes (int, int) and sometimes (int, str) blows up
        on the first comparison between them."""
        import misata
        points = [{"period": 1, "value": 100_000.0},
                  {"period": "2025-02", "value": 120_000.0}]
        misata.generate_from_schema(self._schema(points))


class TestADeclarationIsNeverSubstituted:
    """Honour it, or refuse it. Never quietly generate something else.

    Found by calling the live Studio API the way a user would. A column declared
    `{"type": "category", "categories": ["US","UK","DE"]}` came back holding
    Australia, Brazil and Japan, and the response said `ok: true` with
    `integrity.verified: true`. `category` is not a known type, so it fell
    through to text, and semantic inference then filled the column from its
    name. The values were plausible enough that nobody would look twice at
    country names in a country column.

    1,719 tests and three conformance suites missed it because they all speak
    the internal dialect. The API takes whatever a caller sends.
    """

    def _gen(self, spec, column="country", rows=30):
        import misata
        cfg = misata.compat.from_dict_schema({
            "t": {"__rows__": rows,
                  "id": {"type": "integer", "primary_key": True},
                  column: spec}})
        return misata.generate_from_schema(cfg)["t"][column]

    def test_a_near_miss_type_is_refused_with_the_right_suggestion(self):
        import pytest
        with pytest.raises(ValueError, match="categorical"):
            self._gen({"type": "category", "choices": ["US", "UK", "DE"]})

    def test_a_near_miss_key_is_refused_by_name(self):
        import pytest
        from misata.errors import SchemaValidationError
        with pytest.raises(SchemaValidationError, match="t.country: unknown key 'categories'"):
            self._gen({"type": "categorical", "categories": ["US", "UK", "DE"]})

    def test_an_invented_type_is_refused(self):
        import pytest
        with pytest.raises(ValueError, match="unknown column type"):
            self._gen({"type": "sparkle"})

    def test_the_correct_spelling_still_works(self):
        """The refusal must not become a regression on valid input."""
        vals = set(self._gen({"type": "categorical", "choices": ["US", "UK", "DE"]}))
        assert vals <= {"US", "UK", "DE"}

    def test_categorical_is_accepted_even_though_the_type_map_lacks_it(self):
        """`categorical` reaches the engine through the choices path rather than
        the type map, so a naive strictness check would have refused it."""
        from misata.compat import resolve_column_type
        assert resolve_column_type("categorical") == "categorical"

    def test_a_declaration_beats_the_semantics_of_the_column_name(self):
        """The mechanism that produced the country names: an explicit
        declaration must win over what the column is called."""
        for column, allowed in [("country", {"AA", "BB"}),
                                ("email", {"a@x.io", "b@x.io"}),
                                ("city", {"C1", "C2"}),
                                ("phone", {"P1", "P2"})]:
            vals = set(self._gen({"type": "categorical", "choices": sorted(allowed)},
                                 column=column))
            assert vals <= allowed, f"{column}: generated {vals - allowed}"


class TestTopLevelMetadataOnTheDictPath:
    """`name` and `seed` are published in the JSON Schema and honoured by the
    YAML loader. This path read `__name__` only and took the seed from its
    argument, so the same document produced a named dataset through one entry
    point and "Imported schema" through the other, with different bytes.
    """

    def _cfg(self, doc, **kw):
        import misata
        return misata.compat.from_dict_schema(doc, **kw)

    TABLE = {"__rows__": 5, "id": {"type": "integer", "primary_key": True}}

    def test_name_and_seed_are_read_from_the_document(self):
        cfg = self._cfg({"name": "sales", "seed": 7, "t": self.TABLE})
        assert cfg.name == "sales"
        assert cfg.seed == 7

    def test_an_explicit_argument_still_wins(self):
        cfg = self._cfg({"name": "sales", "seed": 7, "t": self.TABLE}, seed=99)
        assert cfg.seed == 99

    def test_the_default_survives_when_nothing_is_declared(self):
        assert self._cfg({"t": self.TABLE}).seed == 42

    def test_a_table_may_still_be_called_name_or_seed(self):
        """The test is the value, not the key: `name: "sales"` is metadata,
        `name: {...columns...}` is a table that happens to be called name."""
        cfg = self._cfg({"name": self.TABLE})
        assert [t.name for t in cfg.tables] == ["name"]
        assert cfg.name == "Imported schema"

        cfg = self._cfg({"seed": self.TABLE})
        assert [t.name for t in cfg.tables] == ["seed"]
        assert cfg.seed == 42

    def test_documented_metadata_does_not_warn_about_bad_tables(self):
        """Passing the documented keys warned "Skipping non-dict entry for
        table 'name'", which reads as the caller's mistake when they did
        exactly what the docs say."""
        import warnings
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            self._cfg({"name": "x", "seed": 1, "domain": "saas", "t": self.TABLE})
        assert not [w for w in caught if "Skipping" in str(w.message)]

    def test_a_genuinely_malformed_table_is_refused(self):
        from misata.errors import SchemaValidationError
        with pytest.raises(SchemaValidationError, match="unknown key 't' at the top level"):
            self._cfg({"t": "not a table"})


class TestForeignKeyDefaultColumnResolvesTheRealParentKey:
    """A live production incident, 2026-09-04: ``foreign_key: {"table": "x"}``
    with no explicit ``column`` used to default straight to the literal
    string "id". Correct for a schema built around an "id" convention,
    silently wrong for a parent table whose real primary key is named
    something else -- and every downstream `.set_index(rel.parent_key)` in
    the engine then raised `KeyError: "None of ['id'] are in the columns"`
    the first time it tried to resolve that relationship. Hit in production
    on misata.studio's public, no-login /engine/try-generate taster, right
    as a shared link sent a wave of first-time visitors at it -- one
    omitted FK column away from a broken first impression for every one of
    them. Traced to a normal user schema (canvas-built, default name
    "Imported schema") declaring a customer_id-keyed parent table and a
    plain ``foreign_key: {"table": "customers"}`` with no column."""

    def test_column_omitted_resolves_to_the_declared_primary_key(self):
        schema = misata.compat.from_dict_schema({
            "customers": {"__rows__": 20,
                "customer_id": {"type": "integer", "primary_key": True},
                "name": {"type": "string", "enum": ["A", "B", "C"]}},
            "orders": {"__rows__": 50,
                "id": {"type": "integer", "primary_key": True},
                "customer_ref": {"type": "integer",
                                  "foreign_key": {"table": "customers"}}},
        }, seed=1)
        rel = next(r for r in schema.relationships if r.child_table == "orders")
        assert rel.parent_key == "customer_id"

        tables = misata.generate_from_schema(schema)
        assert set(tables["orders"]["customer_ref"]).issubset(
            set(tables["customers"]["customer_id"])
        )

    def test_column_omitted_still_resolves_when_parent_key_really_is_id(self):
        # The pre-fix default happened to be right for an "id"-keyed parent;
        # this must keep working exactly as before.
        schema = misata.compat.from_dict_schema({
            "customers": {"__rows__": 20,
                "id": {"type": "integer", "primary_key": True},
                "name": {"type": "string", "enum": ["A", "B", "C"]}},
            "orders": {"__rows__": 50,
                "order_id": {"type": "integer", "primary_key": True},
                "customer_ref": {"type": "integer",
                                  "foreign_key": {"table": "customers"}}},
        }, seed=1)
        rel = next(r for r in schema.relationships if r.child_table == "orders")
        assert rel.parent_key == "id"
        tables = misata.generate_from_schema(schema)
        assert set(tables["orders"]["customer_ref"]).issubset(
            set(tables["customers"]["id"])
        )

    def test_explicit_column_still_wins_over_detection(self):
        schema = misata.compat.from_dict_schema({
            "customers": {"__rows__": 20,
                "customer_id": {"type": "integer", "primary_key": True},
                "legacy_id": {"type": "integer", "unique": True, "min": 1000, "max": 1019}},
            "orders": {"__rows__": 30,
                "id": {"type": "integer", "primary_key": True},
                "customer_ref": {"type": "integer",
                                  "foreign_key": {"table": "customers", "column": "legacy_id"}}},
        }, seed=1)
        rel = next(r for r in schema.relationships if r.child_table == "orders")
        assert rel.parent_key == "legacy_id"

    def test_nested_columns_form_parent_still_resolves_correctly(self):
        # The parent can be declared in the {"rows": N, "columns": {...}}
        # shape even when the child referencing it uses the flat shape --
        # _column_defs_of has to unwrap the PARENT specifically, not just
        # whichever shape the table currently being processed happens to use.
        schema = misata.compat.from_dict_schema({
            "customers": {"rows": 20, "columns": {
                "customer_id": {"type": "integer", "primary_key": True},
                "name": {"type": "string", "enum": ["A", "B"]},
            }},
            "orders": {"__rows__": 40,
                "id": {"type": "integer", "primary_key": True},
                "customer_ref": {"type": "integer",
                                  "foreign_key": {"table": "customers"}}},
        }, seed=1)
        rel = next(r for r in schema.relationships if r.child_table == "orders")
        assert rel.parent_key == "customer_id"


class TestTableScopedEnvelopeDirectivesAreHoisted:
    """`__correlations__` and `__constraints__` are documented nested inside
    the table they describe. Every other envelope directive
    (`__group_shares__`, `__waterfalls__`, `__lifecycles__`, ...) is read
    only from the schema's top level -- an inconsistency nowhere documented,
    and nesting one of them the __correlations__ way used to neither warn
    nor raise: it silently generated a completely different, wrong
    distribution. Found by checking the measured group shares against
    docs/reference/declarations.md's own worked example (0.5/0.3/0.2),
    which the misplaced form missed by double digits with zero warning."""

    def test_group_shares_nested_inside_its_table_still_hits_the_exact_split(self):
        schema = {
            "sales": {
                "__rows__": 900,
                "category": {"type": "string", "enum": ["Electronics", "Home", "Apparel"]},
                "revenue": {"type": "float", "min": 10, "max": 500},
                "__group_shares__": [{
                    "measure": "revenue", "group_column": "category",
                    "shares": {"Electronics": 0.5, "Home": 0.3, "Apparel": 0.2},
                }],
            }
        }
        tables = misata.generate_from_schema(misata.compat.from_dict_schema(schema, seed=1))
        df = tables["sales"]
        shares = (df.groupby("category")["revenue"].sum() / df["revenue"].sum()).round(3)
        assert shares["Electronics"] == pytest.approx(0.5, abs=0.01)
        assert shares["Home"] == pytest.approx(0.3, abs=0.01)
        assert shares["Apparel"] == pytest.approx(0.2, abs=0.01)

    def test_the_documented_top_level_placement_still_works_unchanged(self):
        schema = {
            "sales": {
                "__rows__": 900,
                "category": {"type": "string", "enum": ["Electronics", "Home", "Apparel"]},
                "revenue": {"type": "float", "min": 10, "max": 500},
            },
            "__group_shares__": [{
                "table": "sales", "measure": "revenue", "group_column": "category",
                "shares": {"Electronics": 0.5, "Home": 0.3, "Apparel": 0.2},
            }],
        }
        tables = misata.generate_from_schema(misata.compat.from_dict_schema(schema, seed=1))
        df = tables["sales"]
        shares = (df.groupby("category")["revenue"].sum() / df["revenue"].sum()).round(3)
        assert shares["Electronics"] == pytest.approx(0.5, abs=0.01)

    def test_lifecycle_nested_inside_its_table_resolves_without_a_table_key(self):
        schema = {
            "orders": {
                "__rows__": 500,
                "order_id": {"type": "integer", "primary_key": True},
                "status": {"type": "string"},
                "placed_at": {"type": "date"},
                "__lifecycles__": [{
                    "name": "order_flow", "state_column": "status", "start_column": "placed_at",
                    "states": [{"name": "placed"}, {"name": "paid"}, {"name": "shipped"},
                               {"name": "delivered"}, {"name": "refunded", "terminal": True}],
                    "transitions": [["placed", "paid"], ["paid", "shipped"],
                                    ["shipped", "delivered"], ["delivered", "refunded"]],
                    "initial": "placed",
                }],
            },
        }
        tables = misata.generate_from_schema(misata.compat.from_dict_schema(schema, seed=1))
        statuses = set(tables["orders"]["status"].unique())
        assert statuses <= {"placed", "paid", "shipped", "delivered", "refunded"}
        assert len(statuses) > 1

    def test_nested_directive_merges_with_a_top_level_one_for_a_different_table(self):
        schema = {
            "sales": {
                "__rows__": 300,
                "category": {"type": "string", "enum": ["A", "B"]},
                "revenue": {"type": "float", "min": 10, "max": 500},
                "__group_shares__": [{"measure": "revenue", "group_column": "category",
                                       "shares": {"A": 0.6, "B": 0.4}}],
            },
            "orders": {
                "__rows__": 300,
                "channel": {"type": "string", "enum": ["online", "retail"]},
                "amount": {"type": "float", "min": 10, "max": 500},
            },
            "__group_shares__": [{"table": "orders", "measure": "amount", "group_column": "channel",
                                   "shares": {"online": 0.8, "retail": 0.2}}],
        }
        tables = misata.generate_from_schema(misata.compat.from_dict_schema(schema, seed=1))
        sales = tables["sales"]
        sales_shares = (sales.groupby("category")["revenue"].sum() / sales["revenue"].sum()).round(2)
        assert sales_shares["A"] == pytest.approx(0.6, abs=0.02)
        orders = tables["orders"]
        order_shares = (orders.groupby("channel")["amount"].sum() / orders["amount"].sum()).round(2)
        assert order_shares["online"] == pytest.approx(0.8, abs=0.02)

    def test_plain_dict_direct_generate(self):
        raw_schema = {
            "name": "t", "seed": 1,
            "tables": {
                "users": {"rows": 10, "columns": {
                    "id": {"type": "int", "unique": True, "min": 1, "max": 50},
                }}
            }
        }
        tables = misata.generate_from_schema(raw_schema)
        assert "users" in tables
        assert len(tables["users"]) == 10

def test_generate_from_schema_takes_a_seed_without_changing_the_schema():
    import warnings

    import misata

    spec = {"orders": {"__rows__": 50, "amount": {"type": "float", "min": 1, "max": 100}},
            "__seed__": 3}
    schema = misata.compat.from_dict_schema(spec)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        seeded = misata.generate_from_schema(schema, seed=9)
        declared = misata.generate_from_schema(misata.compat.from_dict_schema({**spec, "__seed__": 9}))
        default = misata.generate_from_schema(schema)
    assert schema.seed == 3
    assert misata.fingerprint(seeded) == misata.fingerprint(declared)
    assert misata.fingerprint(seeded) != misata.fingerprint(default)


def test_generating_never_changes_the_callers_schema():
    import warnings

    import misata

    schema = misata.compat.from_dict_schema({
        "orders": {"__rows__": 200, "order_id": {"type": "integer", "unique": True,
                                                 "min": 1, "max": 200},
                   "status": {"type": "string"}, "placed_on": {"type": "date"}},
        "__seed__": 4,
    })
    before = schema.model_dump_json()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        misata.generate_from_schema(schema)
        list(misata.generate_stream(schema))
    assert schema.model_dump_json() == before
