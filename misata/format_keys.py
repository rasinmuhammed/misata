"""The keys a schema document may hold at each level, and the refusal of any other.

The published JSON Schema (``spec/misata.schema.json``) is the list of keys the
misata.yaml format defines for the document, its tables, columns and
relationships; a declaration entry may hold the fields of its model. A key that
is none of these is refused, with the closest known key as a suggestion, so a
misspelt declaration fails loudly instead of loading as though it were absent.

Keys starting with ``x-`` are extensions: the author's own metadata, accepted
at every level and never read.
"""

from __future__ import annotations

import difflib
import typing
from functools import lru_cache
from typing import Any, Dict, FrozenSet, Iterable, List, Mapping, Optional, Sequence

from pydantic import BaseModel

EXTENSION_PREFIX = "x-"

#: List-valued document keys that hold structure rather than declarations.
_STRUCTURE = frozenset({"tables", "relationships"})


def is_extension(key: Any) -> bool:
    """Whether ``key`` is an extension key, which every level accepts and ignores."""
    return isinstance(key, str) and key.startswith(EXTENSION_PREFIX)


def without_extensions(mapping: Mapping[str, Any]) -> Mapping[str, Any]:
    """``mapping`` without its extension keys; the mapping itself when it has none."""
    if not any(is_extension(key) for key in mapping):
        return mapping
    return {key: value for key, value in mapping.items() if not is_extension(key)}


@lru_cache(maxsize=None)
def _definitions() -> Dict[str, FrozenSet[str]]:
    from misata import _schemas

    schema = _schemas.load("misata.schema.json")
    defs = schema["$defs"]
    relationship = next(form for form in defs["relationship"]["oneOf"]
                        if form.get("type") == "object")
    return {
        "document": frozenset(schema["properties"]),
        "table": frozenset(defs["table"]["properties"]),
        "column": frozenset(defs["column"]["properties"]),
        "relationship": frozenset(relationship["properties"]),
    }


def document_keys() -> FrozenSet[str]:
    """The top-level keys of a misata.yaml document."""
    return _definitions()["document"]


def table_keys() -> FrozenSet[str]:
    """The keys of a table block."""
    return _definitions()["table"]


def column_keys() -> FrozenSet[str]:
    """The keys of a column definition."""
    return _definitions()["column"]


def relationship_keys() -> FrozenSet[str]:
    """The keys of a relationship written as a mapping."""
    return _definitions()["relationship"]


@lru_cache(maxsize=None)
def declaration_fields() -> Dict[str, FrozenSet[str]]:
    """Each list-valued declaration key, mapped to the fields its entries may hold."""
    from misata.schema import SchemaConfig

    fields: Dict[str, FrozenSet[str]] = {}
    for key, info in SchemaConfig.model_fields.items():
        if typing.get_origin(info.annotation) is not list:
            continue
        (model,) = typing.get_args(info.annotation)
        if (key in document_keys() and key not in _STRUCTURE
                and isinstance(model, type) and issubclass(model, BaseModel)):
            fields[key] = model_keys(model)
    return fields


def model_keys(model: type) -> FrozenSet[str]:
    """The fields of a pydantic model, the keys a mapping building it may hold."""
    return frozenset(getattr(model, "model_fields"))


def unknown_keys(mapping: Any, known: Iterable[str], where: str,
                 notes: Optional[Mapping[str, str]] = None) -> List[str]:
    """One problem per key of ``mapping`` outside ``known``, each naming where it is.

    ``where`` is the dotted path of the mapping, or empty for the top level.
    ``notes`` replaces the suggestion for keys whose right place is elsewhere.
    """
    if not isinstance(mapping, Mapping):
        return []
    allowed = frozenset(known)
    problems = []
    for key in mapping:
        if key in allowed or is_extension(key):
            continue
        place = f"{where}: unknown key {key!r}" if where else f"unknown key {key!r} at the top level"
        note = (notes or {}).get(key)
        hint = difflib.get_close_matches(str(key), sorted(allowed), n=1, cutoff=0.6)
        if note:
            place += f"; {note}"
        elif hint:
            place += f"; did you mean {hint[0]!r}?"
        problems.append(place)
    return problems


def refuse(problems: Sequence[str], source: Optional[str] = None) -> None:
    """Raise one :class:`SchemaValidationError` listing every problem, if there are any."""
    if not problems:
        return
    from misata.errors import SchemaValidationError

    prefix = f"{source}: " if source else ""
    raise SchemaValidationError(issues=[f"{prefix}{problem}" for problem in problems])
