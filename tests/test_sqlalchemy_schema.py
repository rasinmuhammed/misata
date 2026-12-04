"""SQLAlchemy models read through the same translator as DDL and live databases."""

import warnings

import pytest

sa = pytest.importorskip("sqlalchemy")

from misata.db import seed_database_sqlalchemy  # noqa: E402
from misata.introspect import schema_from_sqlalchemy  # noqa: E402

warnings.filterwarnings("ignore")


def _metadata():
    md = sa.MetaData()
    sa.Table("orders", md,
             sa.Column("order_id", sa.Integer, sa.Identity(), primary_key=True),
             sa.Column("status", sa.Enum("open", "shipped", name="status_t"), nullable=False),
             sa.Column("quantity", sa.Integer, nullable=False),
             sa.Column("total", sa.Numeric(8, 2), sa.Computed("quantity * 2")),
             sa.CheckConstraint("quantity BETWEEN 1 AND 9", name="qty_range"))
    sa.Table("order_items", md,
             sa.Column("order_id", sa.Integer, sa.ForeignKey("orders.order_id"), nullable=False),
             sa.Column("line_no", sa.Integer, nullable=False),
             sa.Column("code", sa.String(12), nullable=False),
             sa.PrimaryKeyConstraint("order_id", "line_no"),
             sa.CheckConstraint("code LIKE 'X%'", name="code_shape"))
    sa.Table("returns", md,
             sa.Column("return_id", sa.Integer, primary_key=True),
             sa.Column("order_id", sa.Integer, nullable=False),
             sa.Column("line_no", sa.Integer, nullable=False),
             sa.ForeignKeyConstraint(["order_id", "line_no"],
                                     ["order_items.order_id", "order_items.line_no"]))
    return md


def test_composite_and_check_constraints_are_read():
    schema = schema_from_sqlalchemy(_metadata(), default_rows=40)
    cols = {(t, c.name): c for t, cs in schema.columns.items() for c in cs}
    assert cols[("orders", "order_id")].computed == "identity"
    assert cols[("orders", "total")].computed == "generated"
    assert cols[("orders", "status")].distribution_params["choices"] == ["open", "shipped"]
    q = cols[("orders", "quantity")].distribution_params
    assert (q["min"], q["max"]) == (1, 9)
    items = schema.get_table("order_items")
    assert any(c.group_by == ["order_id", "line_no"] for c in items.constraints)
    keyed = {(r.child_table, r.child_key): r for r in schema.relationships}
    assert keyed[("returns", "line_no")].partition_by == ["order_id"]
    assert [i.expression for i in schema.report.untranslated] == ["code LIKE 'X%'"]


def test_seed_through_an_engine_honours_append_and_review(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'x.db'}")
    md = sa.MetaData()
    sa.Table("teams", md, sa.Column("team_id", sa.Integer, primary_key=True),
             sa.Column("name", sa.String(20), nullable=False))
    sa.Table("players", md, sa.Column("player_id", sa.Integer, primary_key=True),
             sa.Column("team_id", sa.Integer, sa.ForeignKey("teams.team_id"), nullable=False))
    md.create_all(engine)
    with engine.begin() as conn:
        conn.execute(sa.text("INSERT INTO teams VALUES (100, 'kept')"))
    schema = schema_from_sqlalchemy(md, default_rows=10)
    seen = []

    def review(batches):
        for table, batch in batches:
            seen.append(table)
            yield table, batch

    report = seed_database_sqlalchemy(schema, engine, append=True, review=review, use_llm=False)
    assert report.table_rows == {"players": 10}
    assert seen == ["players"]
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT DISTINCT team_id FROM players")).fetchall() == [(100,)]
