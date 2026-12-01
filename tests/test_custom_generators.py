"""Custom generators read the rows generated so far, the parents' and their ancestors'."""

from __future__ import annotations

import numpy as np

import misata


def test_a_custom_generator_reads_its_grandparents_columns():
    schema = misata.compat.from_dict_schema({
        "__seed__": 3,
        "customers": {"__rows__": 50, "customer_id": {"type": "integer", "primary_key": True},
                      "salary": {"type": "float", "min": 3000, "max": 9000, "decimals": 2}},
        "accounts": {"__rows__": 80, "account_id": {"type": "integer", "primary_key": True},
                     "customer_id": {"type": "foreign_key",
                                     "foreign_key": {"table": "customers", "column": "customer_id"}}},
        "credits": {"__rows__": 300, "credit_id": {"type": "integer", "primary_key": True},
                    "account_id": {"type": "foreign_key",
                                   "foreign_key": {"table": "accounts", "column": "account_id"}},
                    "amount": {"type": "float"}},
    })

    def salary(ctx):
        customer = ctx.parent("account_id")["customer_id"].to_numpy()
        pay = ctx.tables["customers"].set_index("customer_id")["salary"]
        return pay.reindex(customer).to_numpy()

    tables = misata.generate_from_schema(schema, custom_generators={"credits": {"amount": salary}})
    joined = (tables["credits"].merge(tables["accounts"], on="account_id")
              .merge(tables["customers"], on="customer_id"))
    assert np.allclose(joined.amount, joined.salary)
