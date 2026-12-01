
"""
Tests for Business Rule Constraints.
"""

import pandas as pd
import pytest

from misata.schema import Column, Constraint, SchemaConfig, Table
from misata.simulator import DataSimulator


class TestConstraints:
    """Tests for business rule constraint enforcement."""
    
    def generate_and_collect(self, simulator):
        """Helper to consume generator and collect all data."""
        data = {}
        for table_name, batch_df in simulator.generate_all():
            if table_name in data:
                data[table_name] = pd.concat([data[table_name], batch_df], ignore_index=True)
            else:
                data[table_name] = batch_df
        return data

    @pytest.fixture
    def max_hours_schema(self):
        """Schema with max hours per employee per day constraint."""
        return SchemaConfig(
            name="TimesheetConstraintTest",
            seed=42,
            tables=[
                Table(
                    name="timesheets", 
                    row_count=100,
                    constraints=[
                        Constraint(
                            name="max_daily_hours",
                            type="max_per_group",
                            group_by=["employee_id", "date"],
                            column="hours",
                            value=8.0,
                            action="cap"
                        )
                    ]
                ),
            ],
            columns={
                "timesheets": [
                    Column(name="id", type="int", distribution_params={"min": 1, "max": 1000}),
                    Column(name="employee_id", type="int", distribution_params={"min": 1, "max": 10}),
                    Column(name="date", type="date", distribution_params={"start": "2024-01-01", "end": "2024-01-10"}),
                    Column(name="hours", type="float", distribution_params={"min": 1.0, "max": 12.0}),  # Intentionally can exceed 8
                ]
            },
            relationships=[]
        )

    @pytest.fixture
    def sum_limit_schema(self):
        """Schema with sum limit constraint (total hours per day)."""
        return SchemaConfig(
            name="SumLimitTest",
            seed=42,
            tables=[
                Table(
                    name="timesheets", 
                    row_count=50,
                    constraints=[
                        Constraint(
                            name="max_total_daily_hours",
                            type="sum_limit",
                            group_by=["employee_id", "date"],
                            column="hours",
                            value=8.0,
                            action="cap"
                        )
                    ]
                ),
            ],
            columns={
                "timesheets": [
                    Column(name="id", type="int", distribution_params={"min": 1, "max": 1000}),
                    Column(name="employee_id", type="int", distribution_params={"min": 1, "max": 5}),
                    Column(name="date", type="date", distribution_params={"start": "2024-01-01", "end": "2024-01-05"}),
                    Column(name="hours", type="float", distribution_params={"min": 1.0, "max": 6.0}),
                ]
            },
            relationships=[]
        )

    def test_max_per_group_constraint(self, max_hours_schema):
        """
        Verify that hours are capped at 8 per employee per day.
        """
        simulator = DataSimulator(max_hours_schema)
        data = self.generate_and_collect(simulator)
        
        timesheets = data["timesheets"]
        
        # Check max value per group
        max_hours = timesheets.groupby(["employee_id", "date"])["hours"].max()
        
        print(f"Max hours per group:\n{max_hours.head(10)}")
        
        # All should be <= 8
        assert max_hours.max() <= 8.0

    def test_sum_limit_constraint(self, sum_limit_schema):
        """
        Verify that total hours per employee per day <= 8.
        """
        simulator = DataSimulator(sum_limit_schema)
        data = self.generate_and_collect(simulator)
        
        timesheets = data["timesheets"]
        
        # Check sum per group
        total_hours = timesheets.groupby(["employee_id", "date"])["hours"].sum()
        
        print(f"Total hours per group:\n{total_hours.head(10)}")
        
        # All should be <= 8
        assert total_hours.max() <= 8.0


class TestInequalityConstraint:
    """Tests for InequalityConstraint."""

    def _df(self):
        return pd.DataFrame({
            "price": [10.0, 5.0, 20.0, 3.0],
            "cost":  [15.0, 2.0, 18.0, 4.0],   # rows 0 and 3 violate price > cost
        })

    def test_apply_fixes_violations(self):
        from misata.constraints import InequalityConstraint
        df = self._df()
        c = InequalityConstraint("price", ">", "cost")
        result = c.apply(df)
        assert (result["price"] > result["cost"]).all()

    def test_validate_passes_after_apply(self):
        from misata.constraints import InequalityConstraint
        df = self._df()
        c = InequalityConstraint("price", ">", "cost")
        assert c.validate(c.apply(df))

    def test_validate_fails_on_violations(self):
        from misata.constraints import InequalityConstraint
        df = self._df()
        c = InequalityConstraint("price", ">", "cost")
        assert not c.validate(df)

    def test_missing_column_is_noop(self):
        from misata.constraints import InequalityConstraint
        df = pd.DataFrame({"price": [1.0, 2.0]})
        c = InequalityConstraint("price", ">", "missing_col")
        result = c.apply(df)
        assert result.equals(df)

    def test_less_than_operator(self):
        from misata.constraints import InequalityConstraint
        df = pd.DataFrame({"discount": [0.5, 0.1, 0.9], "max_discount": [0.3, 0.2, 0.8]})
        c = InequalityConstraint("discount", "<", "max_discount")
        result = c.apply(df)
        assert (result["discount"] < result["max_discount"]).all()

    def test_from_schema_constraint_inequality(self):
        from misata.constraints import ConstraintEngine
        from misata.schema import Constraint
        sc = Constraint(
            name="p_gt_c", type="inequality",
            column_a="price", operator=">", column_b="cost"
        )
        c = ConstraintEngine.from_schema_constraint(sc)
        from misata.constraints import InequalityConstraint
        assert isinstance(c, InequalityConstraint)


class TestColumnRangeConstraint:
    """Tests for ColumnRangeConstraint."""

    def _df(self):
        return pd.DataFrame({
            "min_price": [5.0,  10.0, 20.0],
            "max_price": [50.0, 80.0, 60.0],
            "price":     [3.0,  55.0, 40.0],   # row 0 below min, row 1 above max
        })

    def test_apply_clips_below_min(self):
        from misata.constraints import ColumnRangeConstraint
        df = self._df()
        c = ColumnRangeConstraint("price", "min_price", "max_price")
        result = c.apply(df)
        assert (result["price"] >= result["min_price"]).all()

    def test_apply_clips_above_max(self):
        from misata.constraints import ColumnRangeConstraint
        df = self._df()
        c = ColumnRangeConstraint("price", "min_price", "max_price")
        result = c.apply(df)
        assert (result["price"] <= result["max_price"]).all()

    def test_validate_passes_after_apply(self):
        from misata.constraints import ColumnRangeConstraint
        df = self._df()
        c = ColumnRangeConstraint("price", "min_price", "max_price")
        assert c.validate(c.apply(df))

    def test_validate_fails_on_violations(self):
        from misata.constraints import ColumnRangeConstraint
        df = self._df()
        c = ColumnRangeConstraint("price", "min_price", "max_price")
        assert not c.validate(df)

    def test_missing_column_is_noop(self):
        from misata.constraints import ColumnRangeConstraint
        df = pd.DataFrame({"price": [10.0], "min_price": [5.0]})
        c = ColumnRangeConstraint("price", "min_price", "max_price")  # max_price missing
        result = c.apply(df)
        assert result.equals(df)

    def test_from_schema_constraint_col_range(self):
        from misata.constraints import ConstraintEngine, ColumnRangeConstraint
        from misata.schema import Constraint
        sc = Constraint(
            name="price_range", type="col_range",
            column="price", low_column="min_price", high_column="max_price"
        )
        c = ConstraintEngine.from_schema_constraint(sc)
        assert isinstance(c, ColumnRangeConstraint)


class TestGenerationIntegratedConstraints:
    """Inequality/col_range constraints enforced through the real generation path.

    Regression cover for the gap where these constraint types existed on the
    Constraint model but were never applied during generation (only the standalone
    misata.constraints toolkit knew about them, and it was not wired into the
    simulator). These also assert the dict-schema passthrough in from_dict_schema.
    """

    def test_inequality_drop_removes_violating_rows_dates(self):
        import misata
        schema = {
            "visits": {
                "__rows__": 200,
                "__constraints__": [
                    {"type": "inequality", "column_a": "visit_date", "operator": ">=",
                     "column_b": "enroll_date", "action": "drop"}
                ],
                "visit_id": {"type": "integer", "primary_key": True},
                "enroll_date": {"type": "date", "min_date": "2023-06-01", "max_date": "2023-08-01"},
                "visit_date": {"type": "date", "min_date": "2023-01-01", "max_date": "2023-12-31"},
            }
        }
        cfg = misata.compat.from_dict_schema(schema, row_count=200, seed=7)
        df = misata.generate_from_schema(cfg)["visits"]
        vd = pd.to_datetime(df["visit_date"])
        ed = pd.to_datetime(df["enroll_date"])
        assert (vd >= ed).all()
        assert len(df) < 200  # some rows dropped

    def test_inequality_cap_keeps_all_rows_dates(self):
        import misata
        schema = {
            "visits": {
                "__rows__": 200,
                "__constraints__": [
                    {"type": "inequality", "column_a": "visit_date", "operator": ">=",
                     "column_b": "enroll_date", "action": "cap"}
                ],
                "visit_id": {"type": "integer", "primary_key": True},
                "enroll_date": {"type": "date", "min_date": "2023-06-01", "max_date": "2023-08-01"},
                "visit_date": {"type": "date", "min_date": "2023-01-01", "max_date": "2023-12-31"},
            }
        }
        cfg = misata.compat.from_dict_schema(schema, row_count=200, seed=7)
        df = misata.generate_from_schema(cfg)["visits"]
        vd = pd.to_datetime(df["visit_date"])
        ed = pd.to_datetime(df["enroll_date"])
        assert (vd >= ed).all()
        assert len(df) == 200  # nothing dropped

    def test_col_range_clips_middle_column(self):
        import misata
        schema = {
            "sales": {
                "__rows__": 150,
                "__constraints__": [
                    {"type": "col_range", "low_column": "cost", "column": "price",
                     "high_column": "list_price", "action": "cap"}
                ],
                "sale_id": {"type": "integer", "primary_key": True},
                "cost": {"type": "float", "distribution": "normal", "mean": 50, "std": 10},
                "price": {"type": "float", "distribution": "normal", "mean": 70, "std": 30},
                "list_price": {"type": "float", "distribution": "normal", "mean": 120, "std": 15},
            }
        }
        cfg = misata.compat.from_dict_schema(schema, row_count=150, seed=3)
        df = misata.generate_from_schema(cfg)["sales"]
        assert ((df["price"] >= df["cost"]) & (df["price"] <= df["list_price"])).all()

    def test_constraint_without_name_is_auto_named(self):
        import misata
        schema = {
            "t": {
                "__rows__": 10,
                "__constraints__": [
                    {"type": "inequality", "column_a": "b", "operator": ">=", "column_b": "a"}
                ],
                "id": {"type": "integer", "primary_key": True},
                "a": {"type": "integer", "min": 1, "max": 5},
                "b": {"type": "integer", "min": 1, "max": 5},
            }
        }
        cfg = misata.compat.from_dict_schema(schema, row_count=10, seed=1)
        constraints = cfg.get_table("t").constraints
        assert len(constraints) == 1
        assert constraints[0].name  # auto-filled, non-empty

    def test_correlations_passthrough_enforced(self):
        import misata
        schema = {
            "people": {
                "__rows__": 200,
                "__correlations__": [{"col_a": "bmi", "col_b": "sbp", "r": 0.6}],
                "person_id": {"type": "integer", "primary_key": True},
                "bmi": {"type": "float", "distribution": "normal", "mean": 28, "std": 5},
                "sbp": {"type": "float", "distribution": "normal", "mean": 125, "std": 15},
            }
        }
        cfg = misata.compat.from_dict_schema(schema, row_count=200, seed=7)
        assert cfg.get_table("people").correlations  # landed on the Table
        df = misata.generate_from_schema(cfg)["people"]
        r = float(df["bmi"].corr(df["sbp"]))
        assert 0.45 <= r <= 0.75  # Iman-Conover lands near the 0.6 target


def test_a_sum_limit_holds_to_the_last_bit():
    from misata.schema import Constraint

    frame = pd.DataFrame({"employee_id": [1, 1, 1],
                          "hours": [4.07692555740627, 2.9183877713094173, 5.986049678946055]})
    assert (frame["hours"] * (8 / frame["hours"].sum())).sum() > 8
    rule = Constraint(name="cap", type="sum_limit", group_by=["employee_id"],
                      column="hours", value=8.0)
    capped = DataSimulator._apply_sum_limit(frame.copy(), rule)
    assert capped["hours"].sum() <= 8.0
    assert capped["hours"].sum() == pytest.approx(8.0)
