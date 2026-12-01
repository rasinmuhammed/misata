"""``spec_version`` declares which version of the misata.yaml format a file is written in."""

from __future__ import annotations

import json

import pytest
import yaml

import misata
from misata import _schemas
from misata.attestation import spec_reference
from misata.compat import from_dict_schema
from misata.errors import SchemaValidationError
from misata.yaml_schema import (
    SUPPORTED_SPEC_VERSIONS,
    load_schema,
    load_schema_file,
    load_yaml_schema,
    save_yaml_schema,
)

jsonschema = pytest.importorskip("jsonschema")

BODY = """\
tables:
  people:
    rows: 20
    columns:
      person_id: {type: int, unique: true}
      city: {type: text, text_type: city}
"""


def _write(tmp_path, text, name="people.yaml"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def _validator():
    return jsonschema.Draft202012Validator(_schemas.load("misata.schema.json"))


def test_version_one_is_the_only_supported_version():
    assert SUPPORTED_SPEC_VERSIONS == (1,)


def test_a_file_declaring_version_one_loads(tmp_path):
    path = _write(tmp_path, "spec_version: 1\nname: people\nseed: 3\n" + BODY)
    assert load_yaml_schema(path).spec_version == 1
    assert list(_validator().iter_errors(yaml.safe_load(path.read_text()))) == []


@pytest.mark.parametrize("loader", [load_yaml_schema, load_schema_file, load_schema])
def test_an_unknown_version_is_refused_naming_the_supported_ones(tmp_path, loader):
    path = _write(tmp_path, "spec_version: 2\nname: people\n" + BODY)
    with pytest.raises(SchemaValidationError) as caught:
        loader(path)
    assert "spec_version 2" in str(caught.value)
    assert "1" in str(caught.value).replace("spec_version 2", "")


def test_the_schema_refuses_an_unknown_version(tmp_path):
    document = yaml.safe_load("spec_version: 2\n" + BODY)
    pointers = [list(e.absolute_path) for e in _validator().iter_errors(document)]
    assert ["spec_version"] in pointers


@pytest.mark.parametrize("value", [2, 0, "1", True, 1.0])
def test_only_the_integer_one_is_accepted(tmp_path, value):
    path = _write(tmp_path, f"spec_version: {json.dumps(value)}\n" + BODY)
    with pytest.raises(SchemaValidationError, match="spec_version"):
        load_yaml_schema(path)


def test_a_dict_schema_with_an_unknown_dunder_version_is_refused():
    flat = {"__spec_version__": 2,
            "people": {"person_id": {"type": "int", "unique": True}}}
    with pytest.raises(SchemaValidationError, match="spec_version 2"):
        from_dict_schema(flat)


def test_a_dict_envelope_with_an_unknown_version_is_refused():
    envelope = {"spec_version": 2, **yaml.safe_load(BODY)}
    with pytest.raises(SchemaValidationError, match="spec_version 2"):
        misata.generate_from_schema(envelope)
    with pytest.raises(SchemaValidationError, match="spec_version 2"):
        from_dict_schema(envelope)


def test_a_dict_schema_declaring_version_one_loads():
    envelope = {"spec_version": 1, **yaml.safe_load(BODY)}
    assert from_dict_schema(envelope).spec_version == 1
    flat = {"__spec_version__": 1, "people": {"person_id": {"type": "int", "unique": True}}}
    assert from_dict_schema(flat).spec_version == 1


def test_a_schema_dump_with_an_unknown_version_is_refused(tmp_path):
    schema = load_yaml_schema(_write(tmp_path, BODY))
    dump = schema.model_dump(mode="json")
    dump["spec_version"] = 2
    path = _write(tmp_path, json.dumps(dump), name="schema.solved.json")
    with pytest.raises(SchemaValidationError, match="spec_version 2"):
        load_schema_file(path)


def test_a_file_without_a_name_validates_and_takes_its_stem(tmp_path):
    path = _write(tmp_path, BODY, name="crm.yaml")
    assert list(_validator().iter_errors(yaml.safe_load(BODY))) == []
    assert load_yaml_schema(path).name == "crm"


def test_declaring_version_one_changes_neither_data_nor_digest(tmp_path):
    bare = load_yaml_schema(_write(tmp_path, "name: people\nseed: 3\n" + BODY))
    versioned = load_yaml_schema(
        _write(tmp_path, "spec_version: 1\nname: people\nseed: 3\n" + BODY, name="v.yaml"))
    assert (misata.fingerprint(misata.generate_from_schema(bare))["__all__"]
            == misata.fingerprint(misata.generate_from_schema(versioned))["__all__"])
    assert (spec_reference(bare, None)["digest"] == spec_reference(versioned, None)["digest"])
    assert "spec_version" not in json.loads(bare.spec_json())


def test_saving_writes_no_version_for_the_default(tmp_path):
    schema = load_yaml_schema(_write(tmp_path, "spec_version: 1\nname: people\n" + BODY))
    saved = save_yaml_schema(schema, tmp_path / "out.yaml")
    assert "spec_version" not in yaml.safe_load(saved.read_text())
    assert load_yaml_schema(saved).spec_version == 1
