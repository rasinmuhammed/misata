"""A parent total is inferred from its line items only when it is a genuine total.

A tip, a tax, a fee or a discount on an order is a component of the bill,
not the sum of its lines. Inference leaves those, and any column with its
own formula or roll-up, as declared. The food-delivery template prices its
lines as quantity times unit price, sums them into the subtotal and draws
the tip as a share of the subtotal.
"""

from __future__ import annotations

import warnings

import numpy as np
import pytest

import misata
from misata.rollups import infer_rollups
from misata.schema import Column, Relationship, SchemaConfig, Table

_COMPONENTS = ["tip_amount", "tax_amount", "delivery_fee_amount", "discount_amount",
               "shipping_amount", "refund_amount", "deposit_amount", "service_fee_total",
               "tax_total", "amount_paid", "balance_amount", "credit_amount",
               "commission_amount", "gratuity_amount", "surcharge_amount", "vat_amount",
               "unit_amount", "freight_total", "insurance_amount", "interest_amount"]
_TOTALS = ["subtotal", "sub_total", "total", "grand_total", "order_total", "total_amount",
           "order_amount", "gross_amount", "amount"]


def _config(parent_columns: list[Column]) -> SchemaConfig:
    return SchemaConfig(
        name="shop",
        tables=[Table(name="orders", row_count=10), Table(name="order_items", row_count=30)],
        columns={
            "orders": [Column(name="order_id", type="int", unique=True), *parent_columns],
            "order_items": [Column(name="item_id", type="int", unique=True),
                            Column(name="order_id", type="foreign_key"),
                            Column(name="line_total", type="float")]},
        relationships=[Relationship(parent_table="orders", child_table="order_items",
                                    parent_key="order_id", child_key="order_id")])


@pytest.mark.parametrize("name", _COMPONENTS)
def test_a_bill_component_is_not_a_line_item_total(name: str):
    assert infer_rollups(_config([Column(name=name, type="float")])) == []


@pytest.mark.parametrize("name", _TOTALS)
def test_a_genuine_total_sums_its_line_items(name: str):
    [spec] = infer_rollups(_config([Column(name=name, type="float")]))
    assert (spec.target_column, spec.from_table, spec.column) == (name, "order_items",
                                                                    "line_total")


def test_a_formula_column_keeps_its_formula():
    column = Column(name="order_total", type="float",
                    distribution_params={"formula": "subtotal + tax"})
    assert infer_rollups(_config([column])) == []


@pytest.fixture(scope="module", params=[42, 7])
def food(request):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return misata.generate("A food delivery app with restaurants, menu items and couriers",
                               rows=2000, seed=request.param)


def test_lines_are_quantity_times_unit_price(food):
    items = food["order_items"]
    assert np.allclose(items["line_total"], (items["quantity"] * items["unit_price"]).round(2))


def test_subtotal_is_the_sum_of_its_lines(food):
    orders, items = food["orders"], food["order_items"]
    lines = items.groupby("order_id")["line_total"].sum()
    assert orders["order_id"].isin(lines.index).all()
    assert np.allclose(orders["subtotal"], lines.reindex(orders["order_id"]).to_numpy())
    assert (orders["subtotal"] > 0).all()


def test_tip_is_a_share_of_the_subtotal(food):
    orders = food["orders"]
    share = orders["tip_amount"] / orders["subtotal"]
    assert (share >= 0).all() and (share <= 0.2501).all()
    assert 0.09 <= share.median() <= 0.16
    assert (orders["tip_amount"] != orders["subtotal"]).all()


def test_a_per_unit_price_is_not_summed_into_a_total():
    config = _config([Column(name="subtotal", type="float")])
    config.columns["order_items"] = [
        Column(name="item_id", type="int", unique=True),
        Column(name="order_id", type="foreign_key"),
        Column(name="quantity", type="int"),
        Column(name="unit_price", type="float")]
    assert infer_rollups(config) == []


def test_a_resized_parent_grows_the_lines_it_owes():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tables = misata.generate("A food delivery app with 200 restaurants and an average of "
                                 "30 orders per restaurant", rows=1000, seed=42)
    orders, items = tables["orders"], tables["order_items"]
    assert len(orders) == 6000
    assert orders["order_id"].isin(items["order_id"]).all()


def test_the_interpretation_names_the_lines_a_resize_grew():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tables = misata.generate("A food delivery app with 200 restaurants and an average of "
                                 "30 orders per restaurant", rows=1000, seed=42)
    notes = [d for d in tables.report.defaults
             if d.table == "order_items" and d.column is None and "grown with orders" in d.value]
    assert len(notes) == 1
    assert notes[0].value.startswith(f"{len(tables['order_items'])} rows")
