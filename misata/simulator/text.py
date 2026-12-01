"""Capsule vocabularies, price bands and template text.

:class:`TextMixin` reads the domain capsule for column values: conditional
vocabularies that keep pairs coherent (a brand and its model), flat
vocabularies keyed by column name, price bands per category, and the
parent row's context that prose columns are written about. It also fills
user-declared sentence templates.
"""

import re
from typing import Any, Dict, List

import numpy as np
import pandas as pd

from misata.exceptions import ConformanceWarning, warn
from misata.simulator._helpers import _TEMPLATE_PLACEHOLDER_RE
from misata.simulator._host import SimulatorHost


class TextMixin(SimulatorHost):
    """Capsule and template text for :class:`~misata.simulator.DataSimulator`."""

    def _capsule_conditional_for_column(self, column_name: str, table_data, size: int):
        """Parent-conditioned capsule values for this column, else None.

        A capsule's conditional map ({"model": {"parent": "brand", "map":
        {"Rolex": ["Submariner", …]}}}) samples each row's value from the
        pool belonging to that row's parent value, so brand→model pairs stay
        coherent. Rows whose parent is unknown draw from the union pool.
        """
        capsule = self.domain_capsule
        if capsule is None or table_data is None or table_data.empty:
            return None
        spec = getattr(capsule, "conditional_vocabularies", {}).get(column_name.lower())
        if not spec or not isinstance(spec.get("map"), dict):
            return None
        parent_col = next(
            (c for c in table_data.columns if c.lower() == str(spec.get("parent", "")).lower()),
            None,
        )
        if parent_col is None:
            return None
        cmap = spec["map"]
        lower_map = {str(k).strip().lower(): v for k, v in cmap.items() if v}
        union = [v for vals in cmap.values() for v in vals]
        if not union:
            return None
        parents = table_data[parent_col].astype(str).values[:size]
        out = [
            self.rng.choice(lower_map.get(p.strip().lower(), union))
            for p in parents
        ]
        while len(out) < size:
            out.append(self.rng.choice(union))
        return np.array(out)

    def _capsule_price_band_for_column(self, column_name: str, table_data,
                                       size: int, params: Dict[str, Any]):
        """Per-row prices drawn inside the capsule's category band, else None.

        A capsule's price bands ({"price": {"parent": "category", "bands":
        {"Honey": [4, 25], "Laptops": [400, 3500]}}}) tie a price to the row's
        category: log-uniform inside the band (cheap-heavy, like real
        catalogs), most tags snapped to retail endings, never outside the
        band. Declared min/max intersect the band; rows with an unknown
        category draw from the union of all bands.
        """
        capsule = self.domain_capsule
        if capsule is None or table_data is None or table_data.empty:
            return None
        spec = getattr(capsule, "price_bands", {}).get(column_name.lower())
        if not spec or not isinstance(spec.get("bands"), dict):
            return None
        parent_col = next(
            (c for c in table_data.columns
             if c.lower() == str(spec.get("parent", "")).lower()),
            None,
        )
        if parent_col is None:
            return None
        bands = {str(k).strip().lower(): (float(v[0]), float(v[1]))
                 for k, v in spec["bands"].items()
                 if isinstance(v, (list, tuple)) and len(v) == 2}
        if not bands:
            return None
        union = (min(lo for lo, _ in bands.values()),
                 max(hi for _, hi in bands.values()))

        # Declared bounds intersect every band; an empty intersection means
        # the declaration contradicts the capsule, and the declaration wins.
        # Bounds invented by semantic fallback (a bare "price" column gets a
        # generic 0-1000) are not declarations and must not clip the band.
        if params.get("_semantic_default_bounds"):
            d_lo, d_hi = None, None
        else:
            d_lo, d_hi = params.get("min"), params.get("max")

        def _clip_band(lo: float, hi: float):
            if isinstance(d_lo, (int, float)):
                lo = max(lo, float(d_lo))
            if isinstance(d_hi, (int, float)):
                hi = min(hi, float(d_hi))
            return (lo, hi) if lo <= hi else None

        parents = table_data[parent_col].astype(str).str.strip().str.lower().values[:size]
        out = np.empty(size, dtype=float)
        decimals = int(params.get("decimals", 2) or 2)
        for value in np.unique(parents[:size]):
            mask = parents == value
            n = int(mask.sum())
            band = _clip_band(*bands.get(value, union))
            if band is None:
                return None
            lo, hi = band
            if hi <= lo:
                draws = np.full(n, lo)
            else:
                # Log-uniform: catalogs stack the cheap end of every band.
                draws = np.exp(self.rng.uniform(
                    np.log(max(lo, 0.01)), np.log(max(hi, 0.02)), n))
            if decimals >= 2 and hi - lo > 2:
                snap = self.rng.random(n) < 0.85
                endings = self.rng.choice([0.99, 0.95, 0.49, 0.00], size=n,
                                          p=[0.5, 0.14, 0.12, 0.24])
                draws = np.where(snap, np.floor(draws) + endings, draws)
            draws = np.clip(np.round(draws, decimals), lo, hi)
            out[mask] = draws
        if size > len(parents):
            lo, hi = _clip_band(*union) or union
            out[len(parents):] = np.round(
                np.exp(self.rng.uniform(np.log(max(lo, 0.01)),
                                        np.log(max(hi, 0.02)),
                                        size - len(parents))), decimals)
        return out

    def _capsule_vocab_for_column(self, column_name: str):
        """User-capsule vocabulary keyed by column name, else None.

        Only non-default provenance counts: built-in fallback pools must not
        hijack column-name matches.
        """
        capsule = self.domain_capsule
        if capsule is None:
            return None
        key = column_name.lower()
        values = capsule.vocabularies.get(key)
        if not values:
            return None
        provenances = capsule.provenance.get(key, [])
        if any(getattr(p, "source_name", "") != "misata-defaults" for p in provenances):
            return values
        return None

    _PROSE_NAME_RE = re.compile(
        r"(^|_)(description|desc|summary|body|subject|review|reviews|resolution|feedback|"
        r"comment|comments|bio|about|message|details|notes?|address|street)(_|$)|"
        r"^(review_title|review_text|ticket_title)$")

    _PRODUCT_TABLE_RE = re.compile(r"product|item|listing|catalog|sku|inventory|merchandise")

    #: Text types written from other columns of their row: a course title
    #: from its category and level, a show title from its genre, a hotel
    #: name from its city.
    _ROW_TEXT_TYPES = frozenset({"course_title", "show_title", "lodging_name"})

    def _prose_last(self, table_name: str, columns):
        """Generation order with prose after the columns it describes.

        A review is written about a rating, a ticket's subject about its
        category, priority and status, a product name about its category, an
        address in its row's city and country. Generating prose last gives
        each text generator the row it belongs to, whatever order the schema
        lists columns in. Output column order is unaffected, and anchored
        generation keeps every column's own random stream, so reordering
        changes no other column."""
        late, early = [], []
        is_product = bool(self._PRODUCT_TABLE_RE.search(table_name.lower()))
        for c in columns:
            p = c.distribution_params or {}
            n = c.name.lower()
            text_like = c.type == "text" and not p.get("choices") and not p.get("pattern")
            prose = bool(self._PROSE_NAME_RE.search(n))
            product_name = is_product and n in ("name", "title", "product_name", "item_name",
                                                "product_title", "listing_title")
            row_text = p.get("text_type") in self._ROW_TEXT_TYPES
            (late if text_like and (prose or product_name or row_text) else early).append(c)
        # Country before city before address: a city is drawn from its row's
        # country, so a bio or an address written later agrees with both.
        def geo_rank(c):
            n = c.name.lower()
            if n == "country" or n.endswith("_country"):
                return 0
            if n in ("state", "province", "region") or n.endswith("_state"):
                return 1
            return 2
        early = sorted(early, key=geo_rank)
        return early + late

    def _parent_text_context(self, table_name: str, table_data, size: int):
        """Each row's FK parent name and category, for prose that should name
        what it is about (a review naming its product)."""
        if table_data is None or getattr(table_data, "empty", True):
            return None
        for rel in self.config.relationships:
            if rel.child_table != table_name or rel.child_key not in table_data.columns:
                continue
            parent = self.context.get(rel.parent_table)
            if parent is None or rel.parent_key not in parent.columns:
                continue
            name_col = next((c for c in ("product_name", "name", "title", "item_name",
                                         "service_name", "plan_name", "listing_title")
                             if c in parent.columns), None)
            if name_col is None:
                continue
            idx = parent.drop_duplicates(rel.parent_key).set_index(rel.parent_key)
            keys = table_data[rel.child_key].values[:size]
            names = pd.Series(keys).map(idx[name_col]).tolist()
            cats = (pd.Series(keys).map(idx["category"]).tolist()
                    if "category" in idx.columns else None)
            names = ["" if v is None or (isinstance(v, float) and np.isnan(v)) else str(v)
                     for v in names]
            if sum(1 for v in names if v) < max(1, len(names) // 2):
                continue
            return {"name": names, "category": cats, "table": rel.parent_table}
        return None

    def _generate_template_text(self, column, params, table_data, size: int) -> np.ndarray:
        """Fill user-declared sentence templates per row.

        ``templates`` is a list of template strings, or a dict grouping
        template lists by the value of another column (``depends_on``; when
        absent, the grouping column is auto-detected as the table column
        whose values overlap the group keys). ``variables`` maps placeholder
        names to value pools. Placeholders without a pool are left intact
        and reported once, never guessed at.
        """
        tmpls = params.get("templates") or params.get("template")
        variables = {
            str(k).strip("{}").lower(): [str(v) for v in vs]
            for k, vs in (params.get("variables") or {}).items()
            if isinstance(vs, (list, tuple)) and vs
        }

        groups: Dict[str, List[str]] = {}
        if isinstance(tmpls, dict):
            groups = {
                str(k): ([v] if isinstance(v, str) else [t for t in v if isinstance(t, str)])
                for k, v in tmpls.items() if v
            }
            union = [t for ts in groups.values() for t in ts]
        elif isinstance(tmpls, str):
            union = [tmpls]
        else:
            union = [t for t in (tmpls or []) if isinstance(t, str)]
        if not union:
            return np.array([""] * size)

        parent_vals = None
        if groups and table_data is not None and not table_data.empty:
            parent_col = params.get("depends_on")
            if not (parent_col and parent_col in table_data.columns):
                # Auto-detect: the column whose values best overlap group keys.
                best, best_hits = None, 0
                for c in table_data.columns:
                    hits = len(set(table_data[c].astype(str).unique()) & set(groups))
                    if hits > best_hits:
                        best, best_hits = c, hits
                parent_col = best
            if parent_col:
                parent_vals = table_data[parent_col].astype(str).values

        missing: set = set()

        def _fill(match: "re.Match") -> str:
            pool = variables.get(match.group(1).lower())
            if pool is None:
                missing.add(match.group(1))
                return match.group(0)
            return pool[self.rng.integers(0, len(pool))]

        out = []
        for i in range(size):
            pool_t = union
            if parent_vals is not None and i < len(parent_vals):
                pool_t = groups.get(parent_vals[i]) or union
            t = pool_t[self.rng.integers(0, len(pool_t))]
            out.append(_TEMPLATE_PLACEHOLDER_RE.sub(_fill, t))
        if missing:
            warn(
                f"Column '{column.name}': no variable pool for placeholder(s) "
                f"{sorted(missing)}; left intact.",
                ConformanceWarning,
            )
        return np.array(out)
