"""``misata.errors`` is the one home of every exception and warning Misata raises."""

from __future__ import annotations

import json
import pickle
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

ERRORS = (
    "MisataError", "MisataWarning", "MisataDeprecationWarning", "SchemaError",
    "SchemaValidationError", "InfeasibleSchema", "ConformanceWarning", "AttestationError",
    "ColumnGenerationError", "ConfigurationError", "ExportError", "LLMError",
    "MisataInterpretationError", "MisataInterpretationWarning", "PublishRefused",
)


@pytest.mark.parametrize("name", ERRORS)
def test_every_error_lives_in_misata_errors(name):
    from misata import errors
    assert name in errors.__all__
    assert getattr(errors, name).__module__ == "misata.errors"


@pytest.mark.parametrize("module, names", [
    ("misata.exceptions", ("MisataError", "MisataWarning", "SchemaValidationError",
                           "ConformanceWarning", "MisataInterpretationError",
                           "MisataInterpretationWarning", "ColumnGenerationError")),
    ("misata.validation", ("SchemaValidationError",)),
    ("misata.feasibility", ("InfeasibleSchema",)),
    ("misata.attestation", ("AttestationError",)),
    ("misata.publish", ("PublishRefused",)),
])
def test_former_homes_re_export_the_same_objects(module, names):
    import importlib
    from misata import errors
    old = importlib.import_module(module)
    for name in names:
        assert getattr(old, name) is getattr(errors, name)


def test_one_schema_validation_error():
    from misata import errors, exceptions, validation
    assert validation.SchemaValidationError is exceptions.SchemaValidationError is errors.SchemaValidationError


def test_strict_refusal_is_caught_as_schema_validation_error():
    import misata
    from misata.errors import InfeasibleSchema, SchemaValidationError
    schema = {"tables": {"t": {"rows": 200, "columns": {
        "id": {"type": "int", "unique": True, "min": 1, "max": 50}}}}}
    with pytest.raises(SchemaValidationError):
        misata.generate_from_schema(schema, seed=1)
    assert issubclass(InfeasibleSchema, SchemaValidationError)


def test_issue_list_and_message_forms():
    from misata.errors import SchemaValidationError
    assert SchemaValidationError(["a", "b"]).issues == ["a", "b"]
    assert SchemaValidationError(issues=["a"]).issues == ["a"]
    assert SchemaValidationError("bad").issues == ["bad"]
    assert SchemaValidationError(message="bad", field="t.c").issues == ["bad"]


def test_issue_list_message_is_unchanged():
    from misata.errors import SchemaValidationError
    assert str(SchemaValidationError(["a", "b"])) == "Schema has 2 issue(s):\n  • a\n  • b"


def test_message_form_str_is_unchanged():
    from misata.errors import SchemaValidationError
    exc = SchemaValidationError("bad", field="t.c", value=3, suggestion="fix it")
    assert str(exc) == "[t.c] bad\n  → Suggestion: fix it"
    assert exc.details == {"field": "t.c", "value": "3", "suggestion": "fix it"}


def test_schema_validation_error_needs_a_message_or_issues():
    from misata.errors import SchemaValidationError
    with pytest.raises(TypeError):
        SchemaValidationError()
    with pytest.raises(TypeError):
        SchemaValidationError("bad", issues=["bad"])


def test_infeasible_schema_lists_each_conflict_as_an_issue():
    from misata.errors import InfeasibleSchema
    from misata.feasibility import Conflict
    conflict = Conflict("unique", "t.id", ["unique"], "200 rows > 50 values", "raise max")
    exc = InfeasibleSchema([conflict])
    assert exc.issues == [str(conflict)]
    assert str(exc).startswith("1 declaration cannot be satisfied together:\n")


def test_schema_validation_error_survives_pickling():
    from misata.errors import SchemaValidationError
    exc = pickle.loads(pickle.dumps(SchemaValidationError(["a", "b"])))
    assert exc.issues == ["a", "b"]
    assert str(exc) == "Schema has 2 issue(s):\n  • a\n  • b"


def test_deprecation_warning_is_both():
    from misata.errors import MisataDeprecationWarning, MisataWarning
    assert issubclass(MisataDeprecationWarning, DeprecationWarning)
    assert issubclass(MisataDeprecationWarning, MisataWarning)


def test_errors_module_imports_nothing_from_the_engine():
    code = ("import json, sys; before = set(sys.modules); import misata.errors; "
            "print(json.dumps(sorted(set(sys.modules) - before)))")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                          check=True, cwd=ROOT)
    loaded = {name for name in json.loads(done.stdout) if name.startswith("misata.")}
    # misata._tiers is the package's name table: literal data, no imports.
    assert loaded == {"misata.errors", "misata._tiers"}
