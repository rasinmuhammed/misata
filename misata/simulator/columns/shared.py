"""Column generation shared by every type.

:class:`SharedColumns` holds the public ``generate_column`` entry and what
the per-type generators lean on: custom generator calls, nested JSON and
array values, stratified ``profiles``, unique text and integers, smart
value pools and numeric quantization.
"""

import zlib
from typing import Any, Dict, Optional

import numpy as np
import pandas as pd

from misata.exceptions import warn
from misata.schema import Column
from misata.simulator._helpers import _truncate_text
from misata.simulator._host import SimulatorHost


class SharedColumns(SimulatorHost):
    """Column generation shared by the per-type generators."""

    def _sample_unique_ints(self, low: int, high: int, count: int) -> np.ndarray:
        """Draw `count` distinct integers from [low, high] without materializing
        the range. Collision probability is negligible because callers only use
        this when the range is at least 4x the requested count."""
        seen = np.array([], dtype=np.int64)
        while len(seen) < count:
            draw = self.rng.integers(
                low, high + 1, size=int((count - len(seen)) * 1.1) + 16
            )
            seen = np.unique(np.concatenate([seen, draw]))
        self.rng.shuffle(seen)  # np.unique sorts; restore randomness
        return seen[:count]

    def _generate_unique_text(self, text_type: str, size: int) -> np.ndarray:
        """Generate exactly `size` distinct text values for a unique column."""
        import uuid as _uuid

        _note_fn = lambda: str(self.realistic_text.microtext.notes(1)[0])  # noqa: E731
        _uuid_fn = lambda: str(_uuid.UUID(bytes=self.rng.bytes(16), version=4))  # noqa: E731
        _json_fn = lambda: '{"status": "active"}'  # noqa: E731
        method_map = {
            "uuid":       _uuid_fn,
            "json":       _json_fn,
            "name":       self.text_gen.name,
            "email":      self.text_gen.email,
            "company":    self.text_gen.company,
            "address":    self.text_gen.full_address,
            "phone":      self.text_gen.phone_number,
            "url":        self.text_gen.url,
            "sentence":   _note_fn,
            "word":       self.text_gen.word,
        }
        gen_fn = method_map.get(text_type, _note_fn)
        seen: set = set()
        results: list = []
        max_attempts = size * 10
        attempts = 0
        while len(results) < size and attempts < max_attempts:
            val = gen_fn()
            if val not in seen:
                seen.add(val)
                results.append(val)
            attempts += 1
        # If we still need more (pool exhausted), append with suffix
        while len(results) < size:
            results.append(f"{gen_fn()}_{len(results)}")
        return np.array(results)

    def _get_smart_gen(self):
        """Lazy initialize SmartValueGenerator."""
        if self._smart_gen is None:
            try:
                from misata.smart_values import SmartValueGenerator
                self._smart_gen = SmartValueGenerator(seed=self.config.seed)
            except Exception as exc:  # noqa: BLE001 - smart values are optional; generation warns and continues
                warn(f"Smart value generation unavailable: {exc}")
                self._smart_gen = None
        return self._smart_gen

    def _quantize_numeric(
        self,
        values: np.ndarray,
        table_name: str,
        column: Column,
        params: Dict[str, Any],
    ) -> np.ndarray:
        """Post-draw quantization: human-chosen quantities land on the values
        humans actually choose (slot-grid durations, charm prices, integer
        ages). Skipped when the column declares explicit choices/probabilities
        and opted out per column with ``quantize: False``."""
        if params.get("quantize") is False:
            return values
        if "choices" in params or params.get("probabilities") is not None or "formula" in params:
            return values

        from misata.quantization import apply_quantization, classify_quantization

        domain = getattr(self.config, "domain", None) or getattr(
            self._get_realism_config(), "domain_hint", None
        )
        profile = classify_quantization(column.name, table_name, domain)
        if profile is None:
            return values
        # Explicit decimals already define this percentage's precision.
        if profile == "percentage" and "decimals" in params:
            return values

        # Per-column stream: quantization never perturbs the main RNG sequence,
        # so adding/removing it leaves every other column's draws unchanged.
        quant_seed = zlib.crc32(
            f"quantize:{table_name}.{column.name}".encode()
        ) ^ (self.config.seed or 0)
        quant_rng = np.random.default_rng(quant_seed)

        arr = np.asarray(values)
        was_integer = np.issubdtype(arr.dtype, np.integer)
        out = apply_quantization(arr, profile, quant_rng)
        if "min" in params:
            out = np.maximum(out, params["min"])
        if "max" in params:
            out = np.minimum(out, params["max"])
        return out.astype(int) if was_integer else out

    def generate_column(
        self,
        table_name: str,
        column: Column,
        size: int,
        table_data: Optional[pd.DataFrame] = None,
    ) -> np.ndarray:
        """Generate a column, then hold a declared `unique` to its word.

        The text branch checks `column.unique` last, after four earlier returns
        (reference pools, conditional vocabularies, capsule vocabularies,
        patterns) that each ignore it. A capsule pool has a finite number of
        company names, so a unique column drawing from one collides as soon as
        the row count approaches the pool size, and Postgres rejects the insert.

        Enforcing it here rather than at those four sites is deliberate: this is
        the one function every column passes through, so a branch added later
        cannot route around the guarantee.

        A declared ``max_length`` (``VARCHAR(n)``, imported from DDL) is held
        here for the same reason: a value one character too long is a rejected
        insert, whichever branch produced it.
        """
        values = self._generate_column_raw(table_name, column, size, table_data)
        if column.name in self._lifecycle_timestamps(table_name):
            # The lifecycle writes these over the finished table. Until then
            # they are empty, so no pass reacts to placeholder dates; the draw
            # above still runs, keeping every other column's values unchanged.
            return np.full(size, np.datetime64("NaT", "ns"), dtype="datetime64[ns]")
        max_len = (column.distribution_params or {}).get("max_length")
        if max_len and column.type in ("text", "categorical") and len(values):
            values = _truncate_text(values, int(max_len))
        return values

    def _enforce_unique_text(self, table_name: str, column: Column,
                             values: np.ndarray) -> np.ndarray:
        """Disambiguate repeats in a column declared unique.

        Numeric columns have their own uniqueness machinery; this covers the
        text-shaped ones. Values are tracked across batches, because a table
        generated in several passes must be unique over the whole table, not
        within each chunk.
        """
        if not column.unique or values is None or len(values) == 0:
            return values
        if values.dtype.kind not in ("O", "U", "S"):
            return values

        seen = self._unique_text_seen.setdefault((table_name, column.name), set())
        out = list(values)
        is_uuid = (column.type == "uuid" or
                   column.distribution_params.get("text_type") == "uuid" or
                   getattr(column, "semantic", None) == "uuid")
        max_len = column.distribution_params.get("max_length")
        pattern = column.distribution_params.get("pattern")
        pattern = pattern if isinstance(pattern, str) else None

        def fit(base: str, suffix: str) -> str:
            # A disambiguating suffix must not push the value past its
            # declared width (VARCHAR(12) rejects "CUS-64120992 2").
            if max_len and len(base) + len(suffix) > int(max_len):
                base = base[: max(0, int(max_len) - len(suffix))]
            return base + suffix

        for i, val in enumerate(out):
            if val is None or (isinstance(val, float) and pd.isna(val)):
                continue
            text = str(val)
            if text not in seen:
                seen.add(text)
                continue
            # Suffix the repeat, or draw a fresh UUID or code. A collided code
            # gets another code of the same shape rather than " 2" appended,
            # which is not a code at all.
            fresh = (self._fresh_pattern_value(pattern, seen)
                     if pattern is not None and not is_uuid else None)
            if is_uuid:
                import uuid as _uuid
                candidate = str(_uuid.UUID(bytes=self.rng.bytes(16), version=4))
                while candidate in seen:
                    candidate = str(_uuid.UUID(bytes=self.rng.bytes(16), version=4))
            elif fresh is not None:
                candidate = fresh
            elif "@" in text:
                n = 2
                local, _, domain = text.partition("@")
                candidate = fit(local, f"{n}@{domain}")
                while candidate in seen:
                    n += 1
                    candidate = fit(local, f"{n}@{domain}")
            else:
                n = 2
                candidate = fit(text, f" {n}")
                while candidate in seen:
                    n += 1
                    candidate = fit(text, f" {n}")
            seen.add(candidate)
            out[i] = candidate
        return np.array(out, dtype=object)

    @staticmethod
    def _inner_column(name: str, spec: Any) -> Column:
        """A field or item spec as a Column, in YAML or dict-schema spelling."""
        from misata.compat import resolve_column_type
        if isinstance(spec, str):
            spec = {"type": spec}
        spec = dict(spec or {})
        raw = str(spec.pop("type", "text"))
        col_type = resolve_column_type(raw, where=f"field {name!r}")
        choices = spec.pop("enum", None) or spec.pop("choices", None)
        if choices:
            col_type = "categorical"
            spec["choices"] = list(choices)
        if raw in ("email", "phone", "url", "uuid") and col_type == "text":
            spec.setdefault("text_type", raw)
        for k in ("nullable", "unique", "description"):
            spec.pop(k, None)
        return Column(name=name, type=col_type, distribution_params=spec)

    def _generate_nested(self, table_name: str, column: Column, size: int,
                         table_data: Optional[pd.DataFrame]) -> list:
        """Python values (dicts or lists) for a json/array column."""
        params = column.distribution_params or {}

        def py(values) -> list:
            arr = np.asarray(values, dtype=object)
            out = []
            for v in arr:
                if isinstance(v, np.generic):
                    v = v.item()
                if isinstance(v, (pd.Timestamp, np.datetime64)):
                    v = pd.Timestamp(v).isoformat()
                if isinstance(v, float) and np.isnan(v):
                    v = None
                out.append(v)
            return out

        def decode(col: Column, values) -> list:
            # A nested json/array field comes back as JSON text; keep it a value.
            if col.type in ("json", "array"):
                import json as _json
                return [_json.loads(v) for v in values]
            return py(values)

        if column.type == "array":
            item = self._inner_column(params.get("item_name", f"{column.name}_item"),
                                      params.get("items", {"type": "text"}))
            lo = int(params.get("min_items", params.get("length", 0 if "max_items" in params else 1)))
            hi = int(params.get("max_items", params.get("length", max(lo, 3))))
            if lo < 0 or hi < lo:
                raise ValueError(f"{table_name}.{column.name}: need 0 <= min_items <= max_items")
            lengths = self.rng.integers(lo, hi + 1, size=size)
            total = int(lengths.sum())
            flat = decode(item, self.generate_column(table_name, item, total) if total else [])
            unique = bool(params.get("unique_items"))
            out, i = [], 0
            for n in lengths:
                chunk = flat[i:i + n]
                if unique:   # drop repeats, keep first-seen order
                    chunk = list({repr(v): v for v in chunk}.values())
                if params.get("sorted"):   # login times, version histories
                    chunk = sorted(chunk, key=lambda v: (v is None, v))
                out.append(chunk)
                i += n
            return out

        fields = params.get("fields") or {}
        if not fields:
            raise ValueError(
                f"{table_name}.{column.name} is type json but declares no fields; "
                f"give it fields: {{name: spec, ...}}")
        optional = set(params.get("optional") or [])
        opt_rate = float(params.get("optional_rate", 0.3))
        cols = {name: decode(self._inner_column(name, spec),
                             self.generate_column(table_name, self._inner_column(name, spec), size))
                for name, spec in fields.items()}
        drop = {name: self.rng.random(size) < opt_rate for name in optional if name in cols}
        rows = []
        for r in range(size):
            obj = {}
            for name, vals in cols.items():
                if name in drop and drop[name][r]:
                    continue
                obj[name] = vals[r]
            rows.append(obj)
        return rows

    def _call_custom_generator(self, fn, table_name: str, column: Column, size: int,
                               table_data: Optional[pd.DataFrame]) -> np.ndarray:
        """Run a user generator. Three calling conventions:

        - ``fn(ctx)``: one parameter, a :class:`misata.plugins.GenContext`
          (rows so far, aligned parent rows, a seeded rng). The recommended form.
        - ``fn(partial_df, context_tables)``: vectorised, the original form.
        - ``fn(row, col_name, context_tables)``: one scalar per row.
        """
        import inspect as _inspect
        import zlib as _zlib
        partial_df = table_data if table_data is not None else pd.DataFrame()
        try:
            nparams = len(_inspect.signature(fn).parameters)
        except (TypeError, ValueError):
            nparams = 2
        where = f"{table_name}.{column.name}"

        if nparams == 1:
            from misata.plugins import GenContext
            key = (table_name, column.name)
            calls = self.__dict__.setdefault("_custom_calls", {})
            batch = calls.get(key, 0)
            calls[key] = batch + 1
            seed = [int(self.config.seed or 0) & 0xFFFFFFFF,
                    _zlib.crc32(f"{table_name}.{column.name}".encode()), batch]
            ctx = GenContext(table=table_name, column=column.name, size=size,
                             rows=partial_df.reset_index(drop=True),
                             rng=np.random.default_rng(seed),
                             params=dict(column.distribution_params or {}),
                             tables=self.context,
                             _relationships=list(self.config.relationships))
            result = fn(ctx)
        elif nparams >= 3:
            if partial_df.empty:
                # The first column of a table has no row to pass; call once
                # per row with an empty one rather than returning zeros.
                result = [fn(pd.Series(dtype=object), column.name, self.context)
                          for _ in range(size)]
            else:
                result = partial_df.apply(
                    lambda row: fn(row, column.name, self.context), axis=1)
        else:
            result = fn(partial_df, self.context)

        if isinstance(result, pd.Series):
            result = result.to_numpy()
        arr = np.asarray(result)
        if arr.ndim == 0:
            raise ValueError(f"generator for {where} returned a scalar; return {size} values")
        if len(arr) != size:
            raise ValueError(
                f"generator for {where} returned {len(arr)} values for a batch of {size}")
        return arr

    def _fresh_pattern_value(self, pattern: str, seen: set, tries: int = 50) -> Optional[str]:
        """A pattern expansion not yet in ``seen``, or None if the pattern's
        space looks exhausted."""
        for _ in range(tries):
            cand = self.realistic_text._expand_pattern(pattern)
            if cand not in seen:
                return cand
        return None

    def _generate_column_with_profiles(
        self,
        column: Column,
        profiles: list,
        base_params: dict,
        table_data: pd.DataFrame,
        size: int,
    ) -> np.ndarray:
        """Generate values from different distributions per subgroup.

        Each profile carries a ``when`` expression (evaluated with
        ``DataFrame.eval``) and any distribution params that override the
        column's top-level params for matching rows.  Rows that match no
        profile fall back to the base distribution.
        """
        result = np.empty(size, dtype=object)
        result[:] = np.nan
        remaining = np.ones(size, dtype=bool)

        for profile in profiles:
            when = profile.get("when", "")
            if when:
                try:
                    mask = table_data.eval(when).values.astype(bool)
                except Exception:  # noqa: BLE001 - pandas eval of a user expression can raise anything
                    mask = np.zeros(size, dtype=bool)
            else:
                mask = np.ones(size, dtype=bool)

            mask = mask & remaining
            n = int(mask.sum())
            if n == 0:
                continue

            # Build a temporary column spec merging base params with profile overrides
            merged = {**base_params, **{k: v for k, v in profile.items() if k != "when"}}
            merged.pop("profiles", None)
            from misata.schema import Column as _Col
            temp_col = _Col(
                name=column.name,
                type=column.type,
                distribution_params=merged,
                unique=False,
            )
            vals = self.generate_column(column.name + "__profile__", temp_col, n, table_data[mask].reset_index(drop=True))
            result[mask] = vals
            remaining = remaining & ~mask

        # Fallback for unmatched rows
        n_rem = int(remaining.sum())
        if n_rem > 0:
            fallback_params = {k: v for k, v in base_params.items() if k != "profiles"}
            from misata.schema import Column as _Col
            fallback_col = _Col(
                name=column.name,
                type=column.type,
                distribution_params=fallback_params,
                unique=False,
            )
            vals = self.generate_column(column.name + "__fallback__", fallback_col, n_rem)
            result[remaining] = vals

        # Cast to a sensible dtype
        try:
            if column.type in ("int",):
                return result.astype(float).astype("Int64")
            elif column.type in ("float",):
                return result.astype(float)
            elif column.type == "boolean":
                return result.astype(bool)
        except (TypeError, ValueError, OverflowError):
            pass
        return result
