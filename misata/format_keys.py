"""The keys a schema document may hold, and the refusal of any other.

The published JSON Schema (``spec/misata.schema.json``) decides which keys
each mapping of a misata.yaml document may hold. :func:`check_document` walks a
document alongside the schema: wherever the schema closes an object
(``additionalProperties: false``) a key it does not list is refused, with the
closest listed key as a suggestion, so a misspelt declaration fails loudly
instead of loading as though it were absent. Every problem in the document is
reported in one :class:`~misata.errors.SchemaValidationError`.

Keys starting with ``x-`` are extensions: the author's own metadata. Every
closed object accepts them, and :func:`check_document` removes them before the
document is read. In a mapping keyed by name (``tables``, ``columns``) a key is
a name, so a table or column called ``x-ray`` is kept.

The dict schema dialect is checked by the same walk, over the schema with its
own spellings added by :func:`extended_schema`.
"""

from __future__ import annotations

import copy
import difflib
import typing
from functools import lru_cache
from typing import Any, Callable, Dict, FrozenSet, List, Mapping, Optional, Sequence, Tuple

from pydantic import BaseModel

EXTENSION_PREFIX = "x-"
EXTENSION_PATTERN = "^x-"

#: Keys whose right place is not where they were written, with where it is.
KEY_NOTES: Dict[str, str] = {
    "noise": "noise applies to the whole dataset and is declared at the top level, as `noise:`",
    "__noise__": "noise applies to the whole dataset and is declared at the top level, "
                 "as `__noise__`",
}

#: List-valued document keys that hold structure rather than declarations.
_STRUCTURE = frozenset({"tables", "relationships"})


def is_extension(key: Any) -> bool:
    """Whether ``key`` is an extension key, which every closed object accepts and ignores."""
    return isinstance(key, str) and key.startswith(EXTENSION_PREFIX)


@lru_cache(maxsize=None)
def published_schema() -> Dict[str, Any]:
    """The published misata.yaml JSON Schema."""
    from misata import _schemas

    return _schemas.load("misata.schema.json")


def _at(root: Mapping[str, Any], pointer: str) -> Any:
    node: Any = root
    for part in pointer.lstrip("#").strip("/").split("/"):
        if part:
            node = node[int(part)] if isinstance(node, list) else node[part]
    return node


def resolve(root: Mapping[str, Any], node: Mapping[str, Any]) -> Mapping[str, Any]:
    """``node`` with its ``$ref`` chain followed within ``root``."""
    for _ in range(32):
        if "$ref" not in node:
            break
        node = _at(root, str(node["$ref"]))
    return node


def _admits(node: Mapping[str, Any], kind: str) -> bool:
    declared = node.get("type")
    types = declared if isinstance(declared, list) else [declared] if declared else []
    if kind == "object":
        return "object" in types or (not types and ("properties" in node
                                                    or "additionalProperties" in node))
    return "array" in types or (not types and "items" in node)


def branch(root: Mapping[str, Any], node: Mapping[str, Any], kind: str) -> Mapping[str, Any]:
    """The part of ``node`` describing a value of ``kind``, ``object`` or ``array``.

    A ``oneOf`` or ``anyOf`` resolves to its first branch admitting the kind; a
    node admitting no such value describes nothing to check.
    """
    node = resolve(root, node)
    if _admits(node, kind):
        return node
    for combinator in ("oneOf", "anyOf"):
        for option in node.get(combinator) or []:
            chosen = branch(root, option, kind)
            if chosen:
                return chosen
    return {}


def unknown_key_message(where: str, key: Any, known: Sequence[str]) -> str:
    """The refusal of ``key`` at ``where``, with the closest of ``known`` as a suggestion."""
    place = f"{where}: unknown key {key!r}" if where else f"unknown key {key!r} at the top level"
    note = KEY_NOTES.get(str(key))
    if note:
        return f"{place}; {note}"
    hint = difflib.get_close_matches(str(key), sorted(known), n=1, cutoff=0.6)
    return f"{place}; did you mean {hint[0]!r}?" if hint else place


def _path(where: str, key: Any) -> str:
    return f"{where}.{key}" if where else str(key)


class _Walk:
    """One walk of a document alongside a schema, collecting every problem."""

    def __init__(self, root: Mapping[str, Any], display: Callable[[str], str]) -> None:
        self.root = root
        self.display = display
        self.problems: List[str] = []

    def value(self, value: Any, node: Mapping[str, Any], where: str) -> Any:
        if isinstance(value, Mapping):
            return self.mapping(value, branch(self.root, node, "object"), where)
        if isinstance(value, list):
            items = branch(self.root, node, "array").get("items")
            if not isinstance(items, Mapping):
                return value
            checked = [self.value(item, items, f"{where}[{i}]") for i, item in enumerate(value)]
            same = all(a is b for a, b in zip(checked, value, strict=True))
            return value if same else checked
        return value

    def mapping(self, value: Mapping[str, Any], node: Mapping[str, Any], where: str) -> Any:
        """``value`` checked against the object ``node``: listed keys recurse, names
        recurse into ``additionalProperties``, and a closed object refuses the rest."""
        properties: Mapping[str, Any] = node.get("properties") or {}
        extra = node.get("additionalProperties", True)
        closed = extra is False
        out: Dict[str, Any] = {}
        changed = False
        for key, item in value.items():
            if key in properties:
                checked = self.value(item, properties[key], _path(where, key))
            elif isinstance(extra, Mapping):
                checked = self.value(item, extra, _path(where, key))
            elif closed and is_extension(key):
                changed = True
                continue
            else:
                if closed:
                    self.problems.append(unknown_key_message(self.display(where), key, list(properties)))
                checked = item
            changed = changed or checked is not item
            out[key] = checked
        return out if changed else value


def check_document(document: Mapping[str, Any], *, source: Optional[str] = None,
                   schema: Optional[Mapping[str, Any]] = None,
                   display: Optional[Callable[[str], str]] = None) -> Any:
    """``document`` without its extension keys, after refusing every unknown key.

    ``schema`` defaults to the published misata.yaml schema, ``source`` names
    the file in the error, and ``display`` rewrites each location the error
    names. ``document`` itself is returned when it holds no extension key.

    Raises:
        SchemaValidationError: listing every unknown key, where it is and the
            closest known key.
    """
    root = schema if schema is not None else published_schema()
    walk = _Walk(root, display or (lambda where: where))
    checked = walk.mapping(document, resolve(root, root), "")
    refuse(walk.problems, source)
    return checked


def refuse(problems: Sequence[str], source: Optional[str] = None) -> None:
    """Raise one :class:`SchemaValidationError` listing every problem, if there are any."""
    if not problems:
        return
    from misata.errors import SchemaValidationError

    prefix = f"{source}: " if source else ""
    raise SchemaValidationError(issues=[f"{prefix}{problem}" for problem in problems])


def extended_schema(additions: Sequence[Tuple[str, Mapping[str, Any]]]) -> Dict[str, Any]:
    """The published schema with further properties added to the objects it names.

    Each addition is a JSON pointer to an object of the schema and the
    properties to add to it. The published schema itself is left unchanged.
    """
    root = copy.deepcopy(published_schema())
    for pointer, properties in additions:
        _at(root, pointer).setdefault("properties", {}).update(properties)
    return root


def _object_keys(pointer: str) -> FrozenSet[str]:
    root = published_schema()
    return frozenset(branch(root, _at(root, pointer), "object").get("properties") or {})


def document_keys() -> FrozenSet[str]:
    """The top-level keys of a misata.yaml document."""
    return _object_keys("#")


def table_keys() -> FrozenSet[str]:
    """The keys of a table block."""
    return _object_keys("#/$defs/table")


def column_keys() -> FrozenSet[str]:
    """The keys of a column definition."""
    return _object_keys("#/$defs/column")


def relationship_keys() -> FrozenSet[str]:
    """The keys of a relationship written as a mapping."""
    return _object_keys("#/$defs/relationship")


def model_keys(model: type) -> FrozenSet[str]:
    """The fields of a pydantic model, the keys a mapping building it may hold."""
    return frozenset(getattr(model, "model_fields"))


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


def _annotated_problems(item: Any, annotation: Any, where: str) -> List[str]:
    """The problems of ``item``, a value of the field type ``annotation``."""
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return model_problems(item, annotation, where)
    origin, args = typing.get_origin(annotation), typing.get_args(annotation)
    if origin in (list, List) and isinstance(item, list) and args:
        return [problem for i, value in enumerate(item)
                for problem in _annotated_problems(value, args[0], f"{where}[{i}]")]
    if origin in (dict, Dict) and isinstance(item, Mapping) and len(args) == 2:
        return [problem for name, value in item.items()
                for problem in _annotated_problems(value, args[1], _path(where, name))]
    for arg in args if origin is not None and origin not in (list, dict) else ():
        problems = _annotated_problems(item, arg, where)
        if problems:
            return problems
    return []


def model_problems(value: Any, model: type, where: str = "") -> List[str]:
    """One problem per key of ``value``, and of every mapping nested in it, that the
    pydantic ``model`` building it does not define."""
    if not isinstance(value, Mapping):
        return []
    fields = getattr(model, "model_fields")
    problems = [unknown_key_message(where, key, list(fields))
                for key in value if key not in fields and not is_extension(key)]
    for key, item in value.items():
        if key in fields:
            problems.extend(_annotated_problems(item, fields[key].annotation, _path(where, key)))
    return problems
