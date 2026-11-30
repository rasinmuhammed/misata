"""The digest of a schema's canonical JSON stays stable for schemas that bind no rules.

Attestation records it as the Statement's ``spec`` when no spec file is
given, and evalpack records it as ``spec_sha256``, so a schema that did not
change must keep its digest when ``SchemaConfig`` gains an optional field.
The pinned values were computed by the release before ``rules`` existed.
"""

from pathlib import Path

import pytest

from misata.attestation import spec_reference
from misata.schema import RuleBinding
from misata.yaml_schema import load_yaml_schema

ROOT = Path(__file__).resolve().parents[1]

#: spec file -> sha256 of the canonical (sorted, compact) schema JSON.
CANONICAL = {
    "examples/dbt/misata.yaml":
        "903a9a064800503be06e5c9e0180da9b4d67fbb41532238f5406eb4648d14a79",
    "examples/usecases/ledgers-that-reconcile/misata.yaml":
        "009d656152d913883dbe02ec7a8dde8bf05d33c397ba9a92c401d3680dadc575",
    "examples/usecases/fraud-aml/misata.yaml":
        "43194fef8bebfeb87445e3c892309b7012241dd46189f34dd0d985b509d12828",
    "examples/usecases/demo-tenant/misata.yaml":
        "ddd8bb356f6309fde1d19b0f100d4ffaf8744119d1f460b887236109d4bb89b8",
}
#: sha256 of evalpack's ``spec_sha256`` for the dbt example.
EVALPACK_DBT = "69599fc0b1e065497548d997c000320e62e3ed65ce17111f2eac1142e608c5da"


def _digest(schema) -> str:
    return spec_reference(schema, None)["digest"]["sha256"]


@pytest.mark.parametrize("spec", sorted(CANONICAL))
def test_attestation_spec_digest_is_unchanged_without_rules(spec):
    assert _digest(load_yaml_schema(ROOT / spec)) == CANONICAL[spec]


def test_evalpack_spec_digest_is_unchanged_without_rules(tmp_path):
    import json

    from misata.evalpack import build_evalpack

    pytest.importorskip("duckdb")
    build_evalpack(load_yaml_schema(ROOT / "examples/dbt/misata.yaml"), tmp_path)
    manifest = json.loads((tmp_path / "manifest.json").read_text())
    assert manifest["spec_sha256"] == EVALPACK_DBT


def test_a_bound_rule_is_part_of_the_digest():
    schema = load_yaml_schema(ROOT / "examples/dbt/misata.yaml")
    schema.rules.append(RuleBinding(rule="insurance.paid_le_claimed"))
    assert _digest(schema) != CANONICAL["examples/dbt/misata.yaml"]
    assert '"rules":[{' in schema.spec_json().replace(" ", "")


def test_a_lifecycle_end_is_part_of_the_digest():
    schema = load_yaml_schema(ROOT / "examples/usecases/demo-tenant/misata.yaml")
    schema.lifecycles[0].end = "2024-12-31"
    assert _digest(schema) != CANONICAL["examples/usecases/demo-tenant/misata.yaml"]


#: A degradation schema without sensor floors or ceilings, and its digest as
#: computed by the release before they existed.
DEGRADATION = {
    "name": "fleet", "seed": 2020,
    "tables": {"readings": {"rows": 10, "columns": {
        "quality": {"type": "categorical", "choices": ["L", "M", "H"]}}}},
    "degradations": [{"table": "readings", "units": 40, "life_mean": 150, "life_std": 30,
                      "life_min": 60, "life_max": 300,
                      "responses": [{"column": "vib", "baseline": 0.8, "at_failure": 5.2,
                                     "shape": "exponential", "noise": 0.05}]}],
}
DEGRADATION_DIGEST = "d5b49d277ac6b2dd35ab5bf3d3f73ac93d0aeb215ebf6fc3770427ff6c14bcba"


def test_a_degradation_digest_is_unchanged_without_sensor_bounds():
    from misata.compat import from_dict_schema

    assert _digest(from_dict_schema(DEGRADATION)) == DEGRADATION_DIGEST


def test_a_sensor_floor_is_part_of_the_digest():
    import copy

    from misata.compat import from_dict_schema

    spec = copy.deepcopy(DEGRADATION)
    spec["degradations"][0]["responses"][0]["floor"] = 0.0
    assert _digest(from_dict_schema(spec)) != DEGRADATION_DIGEST
