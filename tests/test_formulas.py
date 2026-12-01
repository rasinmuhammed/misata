"""
Unit tests for formula engine.
"""

import numpy as np
import pandas as pd
import pytest

from misata.formulas import FormulaEngine, FormulaColumn, apply_formula_columns


class TestFormulaEngine:
    """Tests for FormulaEngine."""
    
    @pytest.fixture
    def sample_tables(self):
        """Sample tables for testing."""
        return {
            "exercises": pd.DataFrame({
                "id": [1, 2, 3],
                "name": ["Running", "Cycling", "Yoga"],
                "calories_per_minute": [10, 8, 3]
            }),
            "workouts": pd.DataFrame({
                "id": [1, 2, 3, 4],
                "exercise_id": [1, 2, 3, 1],
                "duration_minutes": [30, 45, 60, 20]
            })
        }
    
    def test_simple_arithmetic(self, sample_tables):
        """Test simple arithmetic formula."""
        engine = FormulaEngine(sample_tables)
        df = sample_tables["workouts"]
        
        result = engine.evaluate_with_lookups(df, "duration_minutes * 2")
        
        expected = np.array([60, 90, 120, 40])
        np.testing.assert_array_equal(result, expected)
    
    def test_cross_table_lookup(self, sample_tables):
        """Test @table.column cross-table lookup."""
        engine = FormulaEngine(sample_tables)
        df = sample_tables["workouts"]
        
        result = engine.evaluate_with_lookups(
            df, 
            "duration_minutes * @exercises.calories_per_minute",
            fk_mappings={"exercises": "exercise_id"}
        )
        
        # workout 1: 30 min * 10 cal/min = 300
        # workout 2: 45 min * 8 cal/min = 360
        # workout 3: 60 min * 3 cal/min = 180
        # workout 4: 20 min * 10 cal/min = 200
        expected = np.array([300, 360, 180, 200])
        np.testing.assert_array_equal(result, expected)
    
    def test_multiple_cross_table_refs(self, sample_tables):
        """Test formula with multiple cross-table references."""
        # Add products table
        sample_tables["products"] = pd.DataFrame({
            "id": [1, 2],
            "price": [10.0, 20.0],
            "discount": [0.1, 0.2]
        })
        
        sample_tables["order_items"] = pd.DataFrame({
            "id": [1, 2, 3],
            "product_id": [1, 2, 1],
            "quantity": [2, 1, 3]
        })
        
        engine = FormulaEngine(sample_tables)
        df = sample_tables["order_items"]
        
        # Calculate total price: quantity * price
        result = engine.evaluate_with_lookups(
            df,
            "quantity * @products.price",
            fk_mappings={"products": "product_id"}
        )
        
        expected = np.array([20.0, 20.0, 30.0])
        np.testing.assert_array_almost_equal(result, expected)


class TestFormulaColumn:
    """Tests for FormulaColumn class."""
    
    def test_formula_column_int_result(self):
        """Test FormulaColumn with int result type."""
        tables = {
            "data": pd.DataFrame({"value": [1.5, 2.7, 3.9]})
        }
        
        col = FormulaColumn(
            name="doubled",
            formula="value * 2",
            result_type="int"
        )
        
        result = col.evaluate(tables["data"], tables)
        
        assert result.dtype == int
        np.testing.assert_array_equal(result, [3, 5, 7])
    
    def test_formula_column_float_result(self):
        """Test FormulaColumn with float result type."""
        tables = {
            "data": pd.DataFrame({"value": [10, 20, 30]})
        }
        
        col = FormulaColumn(
            name="percent",
            formula="value / 100",
            result_type="float"
        )
        
        result = col.evaluate(tables["data"], tables)
        
        assert result.dtype == float
        np.testing.assert_array_almost_equal(result, [0.1, 0.2, 0.3])


class TestApplyFormulaColumns:
    """Tests for apply_formula_columns function."""
    
    def test_applies_multiple_formulas(self):
        """Test applying multiple formula columns."""
        tables = {
            "sales": pd.DataFrame({
                "quantity": [10, 20, 30],
                "unit_price": [5.0, 10.0, 15.0]
            })
        }
        
        formulas = [
            FormulaColumn("total", "quantity * unit_price", "float"),
            FormulaColumn("tax", "quantity * unit_price * 0.1", "float"),
        ]
        
        result = apply_formula_columns(tables["sales"], formulas, tables)
        
        assert "total" in result.columns
        assert "tax" in result.columns
        np.testing.assert_array_almost_equal(result["total"], [50, 200, 450])
        np.testing.assert_array_almost_equal(result["tax"], [5, 20, 45])


class TestFormulaEdgeCases:
    """Tests for edge cases in formula evaluation."""
    
    def test_empty_dataframe(self):
        """Test formula on empty dataframe."""
        tables = {
            "empty": pd.DataFrame({"value": []})
        }
        
        engine = FormulaEngine(tables)
        result = engine.evaluate_with_lookups(tables["empty"], "value * 2")
        
        assert len(result) == 0
    
    def test_missing_table_raises(self):
        """Test that referencing missing table raises error."""
        tables = {
            "data": pd.DataFrame({"id": [1, 2, 3]})
        }
        
        engine = FormulaEngine(tables)
        
        with pytest.raises(ValueError, match="not found"):
            engine.evaluate_with_lookups(tables["data"], "@nonexistent.value")



class TestParentLookup:
    """A lookup gives what mapping the key through a dict gives, for any key layout."""

    @staticmethod
    def _by_dict(table, key, column, foreign):
        return np.asarray(foreign.map(table.set_index(key)[column].to_dict()).fillna(0).values)

    @staticmethod
    def _parents():
        rng = np.random.default_rng(1)
        base = pd.DataFrame({"id": np.arange(1, 501), "v": rng.integers(0, 9, 500),
                             "f": rng.random(500), "s": rng.choice(["a", "b"], 500),
                             "t": pd.date_range("2024-01-01", periods=500, freq="h")})
        return {"consecutive": base, "gapped": base.assign(id=np.arange(1, 1001, 2)),
                "shuffled": base.sample(frac=1, random_state=3), "empty": base.iloc[:0],
                "repeated": base.assign(id=np.r_[np.arange(1, 500), 3]), "single": base.iloc[:1]}

    @staticmethod
    def _foreign():
        rng = np.random.default_rng(2)
        return {"int": pd.Series(rng.integers(-5, 520, 300)),
                "float_with_nan": pd.Series(np.where(rng.random(300) < 0.2, np.nan,
                                                     rng.integers(1, 510, 300))),
                "fractional": pd.Series(rng.integers(1, 500, 300) + 0.5),
                "string": pd.Series(rng.integers(1, 500, 300).astype(str)),
                "unsigned": pd.Series(rng.integers(1, 500, 300).astype(np.uint32)),
                "empty": pd.Series([], dtype=int)}

    @pytest.mark.filterwarnings("ignore::FutureWarning")
    @pytest.mark.parametrize("column", ["v", "f", "s", "t"])
    def test_every_layout_matches_the_dict_map(self, column):
        from misata.formulas import _lookup

        for parents in self._parents().values():
            for foreign in self._foreign().values():
                got = _lookup(parents, "id", column, foreign)
                want = self._by_dict(parents, "id", column, foreign)
                assert got.dtype == want.dtype
                pd.testing.assert_series_equal(pd.Series(got), pd.Series(want))

    def test_keys_rewritten_in_place_are_not_served_from_the_cache(self):
        from misata.formulas import _lookup

        parents = pd.DataFrame({"id": [5, 1, 3], "v": [50, 10, 30]})
        assert list(_lookup(parents, "id", "v", pd.Series([3, 5]))) == [30, 50]
        parents.loc[0, "id"] = 9
        assert list(_lookup(parents, "id", "v", pd.Series([9, 5]))) == [50, 0]


def test_a_whole_number_formula_fills_an_int_column_with_integers():
    import warnings

    import misata
    from misata.schema import Column, SchemaConfig, Table

    schema = SchemaConfig(
        name="flights", seed=3, tables=[Table(name="flights", row_count=200)], relationships=[],
        columns={"flights": [
            Column(name="seats", type="int", distribution_params={"choices": [150, 180, 220]}),
            Column(name="share", type="float", distribution_params={
                "distribution": "beta", "a": 8.0, "b": 2.0, "min": 0.35, "max": 1.0, "decimals": 3}),
            Column(name="booked", type="int", distribution_params={"formula": "floor(seats * share)"}),
            Column(name="half", type="int", distribution_params={"formula": "seats * share"}),
        ]})
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        flights = misata.generate_from_schema(schema)["flights"]
    assert flights["booked"].dtype.kind == "i"
    assert (flights["booked"] <= flights["seats"]).all()
    # A fractional result is not rounded away behind the declaration's back.
    assert flights["half"].dtype.kind == "f"


def test_durations_and_null_checks_in_a_formula():
    tables = {"orders": pd.DataFrame({
        "placed_at": pd.to_datetime(["2024-03-01 12:00", "2024-03-01 13:00", "2024-03-02 09:00"]),
        "minutes_taken": pd.array([35, None, 90], dtype="Int64")})}
    engine = FormulaEngine(tables)
    orders = tables["orders"]
    arrived = pd.Series(engine.evaluate_with_lookups(orders, "placed_at + minutes(minutes_taken)"))
    assert arrived[0] == pd.Timestamp("2024-03-01 12:35") and pd.isna(arrived[1])
    assert pd.Series(engine.evaluate_with_lookups(orders, "placed_at + hours(2) + days(1)"))[2] \
        == pd.Timestamp("2024-03-03 11:00")
    assert list(engine.evaluate_with_lookups(orders, "isnull(minutes_taken)")) == [False, True, False]
    assert list(engine.evaluate_with_lookups(orders, "notnull(minutes_taken)")) == [True, False, True]


def test_a_child_key_computed_by_formula_keeps_its_formula():
    """A deal's company read off its contact stays a formula, and stays a key of companies."""
    import warnings

    import misata
    from misata.schema import Column, Relationship, SchemaConfig, Table

    schema = SchemaConfig(
        name="crm", seed=5, tables=[Table(name="companies", row_count=20), Table(name="contacts", row_count=80),
                                    Table(name="deals", row_count=300)],
        columns={
            "companies": [Column(name="company_id", type="int", unique=True, distribution_params={"min": 1, "max": 21})],
            "contacts": [Column(name="contact_id", type="int", unique=True, distribution_params={"min": 1, "max": 81}),
                         Column(name="company_id", type="int")],
            "deals": [Column(name="deal_id", type="int", unique=True, distribution_params={"min": 1, "max": 301}),
                      Column(name="contact_id", type="int"),
                      Column(name="company_id", type="int", distribution_params={"formula": "@contacts.company_id"})],
        },
        relationships=[
            Relationship(parent_table="companies", child_table="contacts", parent_key="company_id", child_key="company_id"),
            Relationship(parent_table="contacts", child_table="deals", parent_key="contact_id", child_key="contact_id"),
            Relationship(parent_table="companies", child_table="deals", parent_key="company_id", child_key="company_id"),
        ])
    kinds = {c.name: c.type for c in schema.get_columns("deals")}
    assert kinds == {"deal_id": "int", "contact_id": "foreign_key", "company_id": "int"}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        t = misata.generate_from_schema(schema)
    deals = t["deals"].merge(t["contacts"], on="contact_id", suffixes=("", "_of_contact"))
    assert (deals["company_id"] == deals["company_id_of_contact"]).all()
    assert t["deals"]["company_id"].isin(t["companies"]["company_id"]).all()


def _crm_with(**relationship) -> "object":
    from misata.schema import Column, Relationship, SchemaConfig, Table

    return SchemaConfig(
        name="crm", seed=5, tables=[Table(name="companies", row_count=100),
                                    Table(name="contacts", row_count=150),
                                    Table(name="deals", row_count=400)],
        columns={
            "companies": [Column(name="company_id", type="int", unique=True,
                                 distribution_params={"min": 1, "max": 101}),
                          Column(name="founded", type="date",
                                 distribution_params={"start": "2020-01-01", "end": "2022-12-31"})],
            "contacts": [Column(name="contact_id", type="int", unique=True,
                                distribution_params={"min": 1, "max": 151}),
                         Column(name="company_id", type="int")],
            "deals": [Column(name="deal_id", type="int", unique=True,
                             distribution_params={"min": 1, "max": 401}),
                      Column(name="contact_id", type="int"),
                      Column(name="company_id", type="int",
                             distribution_params={"formula": "@contacts.company_id"}),
                      Column(name="opened", type="date",
                             distribution_params={"start": "2023-01-01", "end": "2023-12-31"})],
        },
        relationships=[
            Relationship(parent_table="companies", child_table="contacts",
                         parent_key="company_id", child_key="company_id"),
            Relationship(parent_table="contacts", child_table="deals",
                         parent_key="contact_id", child_key="contact_id"),
            Relationship(parent_table="companies", child_table="deals",
                         parent_key="company_id", child_key="company_id", **relationship),
        ])


@pytest.mark.parametrize("declared, named", [
    ({"min_children": 2}, "min_children=2"),
    ({"max_children": 3}, "max_children=3"),
    ({"partition_by": ["company_id"]}, "partition_by"),
    ({"parent_time": "founded", "child_time": "opened"}, "parent_time"),
    ({"filters": {"founded": "2021-01-01"}}, "filters"),
])
def test_a_formula_child_key_refuses_what_only_key_assignment_could_hold(declared, named):
    import misata
    from misata.errors import InfeasibleSchema
    from misata.feasibility import find_conflicts

    schema = _crm_with(**declared)
    conflicts = [c for c in find_conflicts(schema) if c.kind == "relationship_on_formula_key"]
    assert len(conflicts) == 1
    conflict = conflicts[0]
    assert conflict.where == "deals.company_id"
    assert any(named in d for d in conflict.declarations)
    assert "@contacts.company_id" in conflict.arithmetic
    assert "formula" in conflict.remedy
    with pytest.raises(InfeasibleSchema):
        misata.generate_from_schema(schema)


def test_a_formula_child_key_on_a_plain_relationship_is_legal():
    from misata.feasibility import find_conflicts

    assert not [c for c in find_conflicts(_crm_with())
                if c.kind == "relationship_on_formula_key"]
