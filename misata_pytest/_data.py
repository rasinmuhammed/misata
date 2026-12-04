"""The data a ``@pytest.mark.misata`` marker names, built once per session.

A marker names a schema (a file, a dict or a ``SchemaConfig``) or a story,
with optional ``seed``, ``rows`` and ``overrides``. Every form resolves to a
``SchemaConfig`` of its own, never the caller's object, and the same
arguments are generated once per process.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Tuple

import pytest

#: Marker keywords, and the one positional argument (the schema).
MARKER_KEYS = ("schema", "story", "seed", "rows", "overrides")

_CACHE: Dict[Tuple, Tuple[Any, Dict[str, Any]]] = {}


def marker_kwargs(request: Any) -> Dict[str, Any]:
    """The test's marker arguments, with a relative schema path made absolute."""
    marker = request.node.get_closest_marker("misata")
    if marker is None:
        raise pytest.UsageError(
            f"{request.node.nodeid} uses a misata fixture but has no "
            f"@pytest.mark.misata(schema=... or story=...) marker")
    kwargs = dict(marker.kwargs)
    unknown = sorted(set(kwargs) - set(MARKER_KEYS))
    if unknown:
        raise pytest.UsageError(f"@pytest.mark.misata does not take {', '.join(unknown)}; "
                                f"it takes {', '.join(MARKER_KEYS)}")
    if marker.args and "schema" not in kwargs and "story" not in kwargs:
        kwargs["schema"] = marker.args[0]
    schema = kwargs.get("schema")
    if isinstance(schema, (str, bytes)) or hasattr(schema, "__fspath__"):
        kwargs["schema"] = _schema_path(schema, request)
    if not kwargs.get("schema") and not kwargs.get("story"):
        raise pytest.UsageError("@pytest.mark.misata needs schema= or story=")
    return kwargs


def _schema_path(schema_arg: Any, request: Any) -> Path:
    """A relative schema path, found beside the test file first, then at the rootdir."""
    path = Path(schema_arg)
    if path.is_absolute():
        return path
    beside = Path(request.node.path).parent / path
    return beside if beside.exists() else Path(request.config.rootpath) / path


def cache_key(kwargs: Mapping[str, Any]) -> Tuple:
    """A hashable key for marker arguments; a SchemaConfig is keyed by its content."""
    def freeze(value: Any) -> Any:
        if isinstance(value, Mapping):
            return tuple(sorted((str(k), freeze(v)) for k, v in value.items()))
        if isinstance(value, (list, tuple)):
            return tuple(freeze(v) for v in value)
        if isinstance(value, Path):
            return str(value)
        if hasattr(value, "spec_json"):
            return ("schema", hashlib.sha256(value.spec_json().encode()).hexdigest())
        return value if isinstance(value, (str, int, float, bool, type(None))) else repr(value)
    key: Tuple = freeze(dict(kwargs))
    return key


def schema_for(kwargs: Mapping[str, Any]) -> Any:
    """The SchemaConfig the marker arguments describe, a fresh object every call."""
    rows: Optional[int] = kwargs.get("rows")
    if kwargs.get("story"):
        from misata.story_parser import StoryParser

        schema = StoryParser().parse(kwargs["story"], default_rows=rows or 100)
    else:
        from misata.yaml_schema import load_schema

        source = kwargs["schema"]
        # A SchemaConfig the caller passed is copied, so the test never changes it.
        schema = (source.model_copy(deep=True) if hasattr(source, "spec_json")
                  else load_schema(source))
        if rows is not None:
            for table in schema.tables:
                table.row_count = int(rows)
    apply_overrides(schema, kwargs.get("overrides") or {})
    if kwargs.get("seed") is not None:
        schema.seed = int(kwargs["seed"])
    elif schema.seed is None:
        schema.seed = 42
    return schema


def apply_overrides(schema: Any, overrides: Mapping[str, Any]) -> None:
    """Merge ``{table: {"rows": n, "columns": {column: {field: value}}}}`` into ``schema``.

    A column field the model defines (``type``, ``nullable``, ``unique``,
    ``description``, ``semantic``) is set on the column; any other key is a
    generation parameter (``choices``, ``min``, ``null_rate``, ...). A table
    or column the schema does not have is refused, never ignored.
    """
    from misata.schema import Column

    for table_name, changes in overrides.items():
        table = schema.get_table(table_name)
        if table is None:
            raise pytest.UsageError(f"overrides names table {table_name!r}, which the "
                                    f"schema does not have")
        unknown = sorted(set(changes) - {"rows", "columns"})
        if unknown:
            raise pytest.UsageError(f"overrides for {table_name!r} take rows and columns, "
                                    f"not {', '.join(unknown)}")
        if "rows" in changes:
            table.row_count = int(changes["rows"])
        columns = schema.columns.get(table_name, [])
        for column_name, fields in (changes.get("columns") or {}).items():
            index = next((i for i, c in enumerate(columns) if c.name == column_name), None)
            if index is None:
                raise pytest.UsageError(f"overrides names column {table_name}.{column_name}, "
                                        f"which the schema does not have")
            data = columns[index].model_dump()
            params = dict(data.pop("distribution_params") or {})
            for key, value in fields.items():
                if key in Column.model_fields and key != "distribution_params":
                    data[key] = value
                else:
                    params[key] = value
            columns[index] = Column(**data, distribution_params=params)


def generated(kwargs: Mapping[str, Any]) -> Tuple[Any, Dict[str, Any]]:
    """``(schema, tables)`` for the marker arguments, generated once per process."""
    key = cache_key(kwargs)
    if key not in _CACHE:
        import misata

        schema = schema_for(kwargs)
        _CACHE[key] = (schema, dict(misata.generate_from_schema(schema)))
    return _CACHE[key]
