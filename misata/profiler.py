"""
CSV/DataFrame profiler — infers column distributions and generates a
matching SchemaConfig so Misata can produce synthetic twins. A twin learns
its marginals and correlations from the real rows, so it is not anonymous:
rare values and small groups can come back as they were.

Usage::

    from misata.experimental import mimic
    tables = mimic("customers.csv", rows=50_000)

    # or multi-table from a folder
    tables = mimic(["orders.csv", "customers.csv"], rows=10_000)
"""
from __future__ import annotations

import re
import warnings
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Union, cast

import numpy as np
import pandas as pd

if TYPE_CHECKING:
    from misata.schema import Column, SchemaConfig


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_URL_RE   = re.compile(r"^https?://")
_PHONE_RE = re.compile(r"^[\+\d\(\)\-\s\.]{7,20}$")

_NAME_HINTS    = {"name", "first_name", "last_name", "full_name", "fname", "lname"}
_EMAIL_HINTS   = {"email", "email_address", "e_mail"}
_PHONE_HINTS   = {"phone", "mobile", "cell", "telephone", "contact"}
_CITY_HINTS    = {"city", "town", "municipality"}
_STATE_HINTS   = {"state", "province", "region"}
_COUNTRY_HINTS = {"country", "nation", "country_code"}
_USERNAME_HINTS = {"username", "user_name", "handle", "screen_name", "login"}
_COMPANY_HINTS = {"company", "organization", "employer", "brand", "firm"}
_LAT_HINTS     = {"lat", "latitude"}
_LON_HINTS     = {"lon", "lng", "longitude"}
_ZIP_HINTS     = {"zip", "postal", "postcode", "zip_code", "postal_code"}
_NATIONAL_ID_HINTS = {"ssn", "national_id", "nationalid", "tax_id", "taxid", "cpf",
                      "aadhaar", "aadhar", "nid", "nin", "sin"}


def _sample_non_null(series: pd.Series, n: int = 200) -> pd.Series:
    s = series.dropna()
    return s.sample(min(n, len(s))) if len(s) > 0 else s


def _is_email(series: pd.Series) -> bool:
    sample = _sample_non_null(series.astype(str))
    if len(sample) == 0:
        return False
    return cast(bool, (sample.str.match(_EMAIL_RE)).mean() > 0.8)


def _is_url(series: pd.Series) -> bool:
    sample = _sample_non_null(series.astype(str))
    return len(sample) > 0 and (sample.str.match(_URL_RE)).mean() > 0.7


def _is_phone(series: pd.Series) -> bool:
    """Phone-shaped values with a phone's digit count.

    The character class alone also matches identifiers written with dashes:
    a US SSN (123-45-6789) has nine digits, a phone number ten to fifteen.
    """
    sample = _sample_non_null(series.astype(str))
    if len(sample) == 0:
        return False
    digits = sample.str.count(r"\d")
    return cast(bool, (sample.str.match(_PHONE_RE) & digits.between(10, 15)).mean() > 0.7)


def _detect_text_semantic(col_name: str, series: pd.Series) -> str:
    name = col_name.lower().strip()
    if name in _EMAIL_HINTS or _is_email(series):
        return "email"
    if name in _USERNAME_HINTS:
        return "username"
    if name in _COMPANY_HINTS:
        return "company"
    if name in _NAME_HINTS or "name" in name:
        return "name"
    if name in _CITY_HINTS:
        return "city"
    if name in _STATE_HINTS:
        return "state"
    if name in _COUNTRY_HINTS:
        return "country"
    if name in _LAT_HINTS:
        return "latitude"
    if name in _LON_HINTS:
        return "longitude"
    if name in _ZIP_HINTS:
        return "postal_code"
    if name in _NATIONAL_ID_HINTS:
        return "national_id"
    if _is_url(series):
        return "url"
    if _is_phone(series):
        return "phone"
    return "description"


_CODE_CHARSET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ./_-]*$")


def _looks_like_code(series: pd.Series) -> bool:
    """Alphanumeric identifier columns: ticket numbers, cabin codes, SKUs.

    Short tokens, identifier charset, mostly containing digits, at most one
    space. These must never fall through to prose text generation — a Cabin
    column full of marketing sentences is the loudest fake-data tell there is.
    """
    sample = _sample_non_null(series.astype(str)).str.strip()
    if len(sample) < 5:
        return False
    return cast(bool, (
        (sample.str.len().between(1, 16)).mean() > 0.9
        and sample.str.match(_CODE_CHARSET_RE).mean() > 0.9
        and sample.str.contains(r"\d").mean() > 0.6
        and (sample.str.count(" ") <= 1).mean() > 0.9
    ))


def _shape_of(value: str) -> str:
    """Collapse a code into its character-class skeleton: C85 → 'Ldd'."""
    out = []
    for ch in value:
        if ch.isdigit():
            out.append("d")
        elif ch.isalpha():
            out.append("L" if ch.isupper() else "l")
        else:
            out.append(ch)
    return "".join(out)


def _shape_to_pattern(shape: str) -> str:
    """Turn a skeleton into the engine's pattern syntax: 'Ldd' → '[A-Z]\\d{2}'."""
    out = ""
    i = 0
    while i < len(shape):
        ch = shape[i]
        j = i
        while j < len(shape) and shape[j] == ch:
            j += 1
        n = j - i
        rep = f"{{{n}}}" if n > 1 else ""
        if ch == "d":
            out += r"\d" + rep
        elif ch == "L":
            out += "[A-Z]" + rep
        elif ch == "l":
            out += "[a-z]" + rep
        else:
            literal = ("\\" + ch) if ch in "[]{}\\" else ch
            out += literal * n
        i = j
    return out


def _infer_code_patterns(series: pd.Series, top_n: int = 5) -> Dict[str, Any]:
    """Most frequent code shapes as weighted engine patterns."""
    sample = _sample_non_null(series.astype(str), 500).str.strip()
    shapes = sample.map(_shape_of).value_counts(normalize=True).head(top_n)
    total = float(shapes.sum())
    return {
        "pattern": [_shape_to_pattern(s) for s in shapes.index],
        "pattern_weights": [round(float(p) / total, 6) for p in shapes.values],
    }


# A fitted parametric distribution whose KS distance to the real column exceeds
# this is rejected in favour of empirical (inverse-CDF) sampling.
_PARAMETRIC_KS_TOLERANCE = 0.05
# Number of quantile control points stored for an empirical column. These are
# aggregate statistics (a downsampled CDF), not raw rows.
_EMPIRICAL_QUANTILES = 101


def _parametric_ks(s: pd.Series, params: Dict[str, Any]) -> float:
    """KS distance between the real column and a draw from the fitted params."""
    try:
        from scipy.stats import ks_2samp
    except ImportError:
        return 0.0  # scipy always present, but never block fitting on its absence

    n = min(len(s), 5000)
    rng = np.random.default_rng(0)
    dist = params.get("distribution")
    if dist == "lognormal":
        draw = rng.lognormal(params["mu"], params["sigma"], n)
    elif dist == "normal":
        draw = rng.normal(params["mean"], params["std"], n)
    elif dist == "uniform":
        draw = rng.uniform(params["min"], params["max"], n)
    else:
        return 1.0
    draw = np.clip(draw, params.get("min", draw.min()), params.get("max", draw.max()))
    return float(ks_2samp(s.values, draw).statistic)


def _empirical_params(s: pd.Series, is_int: bool, decimals: int) -> Dict[str, Any]:
    """Store a downsampled empirical CDF for inverse-transform sampling."""
    n_q = min(_EMPIRICAL_QUANTILES, max(2, s.nunique()))
    qs = np.linspace(0.0, 1.0, n_q)
    qv = np.quantile(s.values, qs)
    if is_int:
        qv = np.round(qv).astype(int).tolist()
    else:
        qv = [round(float(v), decimals) for v in qv]
    return {
        "distribution": "empirical",
        "quantiles": qv,
        "min": int(qv[0]) if is_int else round(float(s.min()), decimals),
        "max": int(qv[-1]) if is_int else round(float(s.max()), decimals),
        "decimals": decimals,
    }


def _fit_numeric(series: pd.Series, is_int: bool) -> Dict[str, Any]:
    s = series.dropna().astype(float)
    if len(s) == 0:
        return {"distribution": "uniform", "min": 0, "max": 100}

    mn, mx = float(s.min()), float(s.max())
    mean, std = float(s.mean()), float(s.std())
    decimals = 0 if is_int else _infer_decimals(s)

    # Truly-constant column (one value, or zero spread): emit a fixed value.
    # NOTE: do not use an absolute std threshold here — small-magnitude columns
    # (e.g. error metrics in [0, 0.05]) have tiny std yet are far from constant.
    if s.nunique() <= 1 or (mx - mn) < 1e-12:
        lo = int(round(mn)) if is_int else round(mn, decimals)
        hi = (lo + 1) if is_int else lo
        return {"distribution": "uniform", "min": lo, "max": hi, "decimals": decimals}

    # Choose a parametric distribution: lognormal if all-positive and right-skewed,
    # otherwise normal.
    if mn > 0 and s.skew() > 1.0:
        log_s = np.log(s)
        mu    = float(log_s.mean())
        sigma = float(log_s.std())
        params: Dict[str, Any] = {
            "distribution": "lognormal",
            "mu": round(mu, 4),
            "sigma": round(max(sigma, 0.01), 4),
            "min": round(mn, 6),
            "max": round(mx, 6),
        }
    else:
        params = {
            "distribution": "normal",
            "mean": round(mean, 6),
            "std": round(std, 6),
            "min": round(mn, 6),
            "max": round(mx, 6),
        }

    # If the parametric fit does not match the real column closely, fall back to
    # empirical inverse-CDF sampling, which reproduces any shape. This rescues
    # heavy-skew, multimodal, and bounded-spike columns no textbook fit captures.
    if _parametric_ks(s, params) > _PARAMETRIC_KS_TOLERANCE:
        return _empirical_params(s, is_int, decimals)

    if is_int:
        params["decimals"] = 0
        params["min"] = int(params["min"])
        params["max"] = int(params["max"])
    else:
        params["decimals"] = decimals
    return params


def _infer_decimals(s: pd.Series) -> int:
    sample = s.dropna().head(100).astype(str)
    dots = sample[sample.str.contains(".", regex=False)]
    if dots.empty:
        return 0
    return int(dots.str.split(".").str[1].str.len().median())


def _fit_categorical(series: pd.Series) -> Dict[str, Any]:
    counts = series.dropna().value_counts(normalize=True)
    choices = [str(c) for c in counts.index.tolist()[:50]]
    probs   = counts.values[:50].tolist()
    # Re-normalize in case we truncated
    total = sum(probs)
    probs = [round(p / total, 6) for p in probs]
    return {"choices": choices, "probabilities": probs}


def _fit_date(series: pd.Series) -> Dict[str, Any]:
    s = pd.to_datetime(series, errors="coerce").dropna()
    if len(s) == 0:
        return {"start": "2020-01-01", "end": "2024-12-31"}
    return {
        "start": s.min().strftime("%Y-%m-%d"),
        "end":   s.max().strftime("%Y-%m-%d"),
    }


def _is_date_col(series: pd.Series) -> bool:
    if pd.api.types.is_datetime64_any_dtype(series):
        return True
    # Numeric columns are never dates; skip the parse (and its noisy warning).
    if pd.api.types.is_numeric_dtype(series):
        return False
    sample = _sample_non_null(series.astype(str), 50)
    if len(sample) == 0:
        return False
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        parsed = pd.to_datetime(sample, errors="coerce")
    return cast(bool, parsed.notna().mean() > 0.7)


def _cardinality_ratio(series: pd.Series) -> float:
    n = len(series.dropna())
    return series.nunique() / n if n > 0 else 1.0


def _eta_squared(df: pd.DataFrame, num_col: str, cat_col: str) -> float:
    """Share of a numeric column's variance explained by a categorical column.

    One-way ANOVA eta-squared in [0, 1]: 0 means the category tells you nothing
    about the number, 1 means it tells you everything.
    """
    sub = df[[cat_col, num_col]].dropna()
    y = pd.to_numeric(sub[num_col], errors="coerce")
    sub = sub.assign(_y=y).dropna(subset=["_y"])
    if len(sub) < 10:
        return 0.0
    grand = sub["_y"].mean()
    ss_total = float(((sub["_y"] - grand) ** 2).sum())
    if ss_total < 1e-12:
        return 0.0
    ss_between = 0.0
    for _, grp in sub.groupby(cat_col):
        ss_between += len(grp) * (grp["_y"].mean() - grand) ** 2
    return float(ss_between / ss_total)


def _conditional_numeric_params(
    df: pd.DataFrame, num_col: str, cat_col: str, is_int: bool, decimals: int
) -> Dict[str, Any]:
    """Build a depends_on/mapping spec: a numeric distribution per category value."""
    mapping: Dict[str, Any] = {}
    sub = df[[cat_col, num_col]].dropna()
    for key, grp in sub.groupby(cat_col):
        vals = pd.to_numeric(grp[num_col], errors="coerce").dropna().astype(float)
        if len(vals) < 2:
            mapping[str(key)] = {"value": round(float(vals.mean()) if len(vals) else 0.0, decimals)}
            continue
        entry: Dict[str, Any] = {
            "mean": round(float(vals.mean()), decimals),
            "std": round(max(float(vals.std()), 10 ** (-decimals) if decimals else 1e-6), decimals),
            "min": round(float(vals.min()), decimals),
            "max": round(float(vals.max()), decimals),
            "decimals": 0 if is_int else decimals,
        }
        mapping[str(key)] = entry
    overall = pd.to_numeric(df[num_col], errors="coerce").dropna().astype(float)
    default = {
        "mean": round(float(overall.mean()), decimals),
        "std": round(max(float(overall.std()), 1e-6), decimals),
    }
    return {
        "depends_on": cat_col,
        "mapping": mapping,
        "default": default,
        "decimals": 0 if is_int else decimals,
        "quantize": False,
    }


def _detect_conditionals(
    df: pd.DataFrame,
    numeric_cols: List[str],
    categorical_cols: List[str],
    eta_threshold: float = 0.25,
) -> Dict[str, str]:
    """Map each numeric column to the categorical that best explains it (if any).

    A numeric column is made conditional on a categorical when that category
    explains a large share of its variance (e.g. income by plan tier). This
    captures group-level structure that a single marginal cannot.
    """
    result: Dict[str, str] = {}
    for num in numeric_cols:
        best_cat, best_eta = None, eta_threshold
        for cat in categorical_cols:
            if df[cat].nunique() > 15 or df[cat].nunique() < 2:
                continue
            eta = _eta_squared(df, num, cat)
            if eta > best_eta:
                best_cat, best_eta = cat, eta
        if best_cat is not None:
            result[num] = best_cat
    return result


def _detect_correlations(
    df: pd.DataFrame,
    numeric_cols: List[str],
    threshold: float = 0.15,
    max_pairs: int = 60,
) -> List[Dict[str, Any]]:
    """Detect pairwise correlations among continuous numeric columns.

    Returns specs in the ``Table.correlations`` format
    (``[{"col_a", "col_b", "r"}]``) which the simulator reproduces via
    Iman-Conover. Pearson is used because that is the target the engine
    optimises; rank structure (Spearman) is preserved even more closely.

    Only pairs with ``|r| >= threshold`` are emitted, so noise correlations
    do not over-specify the target matrix (which would force nearest-PD
    repair and blur the strong, real relationships).
    """
    cols = [c for c in numeric_cols if c in df.columns]
    if len(cols) < 2:
        return []

    numeric = df[cols].apply(pd.to_numeric, errors="coerce")
    # Drop columns that are entirely NaN or constant — no correlation to learn.
    usable = [c for c in cols if numeric[c].notna().sum() > 2 and numeric[c].std() > 0]
    if len(usable) < 2:
        return []

    corr = numeric[usable].corr(method="pearson", numeric_only=True)

    pairs: List[Dict[str, Any]] = []
    for i, a in enumerate(usable):
        for b in usable[i + 1:]:
            r = corr.loc[a, b]
            if pd.isna(r) or abs(r) < threshold:
                continue
            pairs.append({"col_a": a, "col_b": b, "r": round(float(r), 4)})

    # Keep the strongest relationships first; cap to avoid over-specifying the
    # correlation matrix on very wide tables.
    pairs.sort(key=lambda p: abs(p["r"]), reverse=True)
    return pairs[:max_pairs]


# ---------------------------------------------------------------------------
# Core profiler
# ---------------------------------------------------------------------------

class DataProfiler:
    """
    Analyzes a DataFrame and produces a Misata ``SchemaConfig`` that mirrors
    its statistical properties.

    The schema carries values from the data: category labels verbatim with
    their frequencies, numeric ranges, and quantiles of a downsampled
    empirical CDF. Generated rows can therefore repeat real values, so a
    profile is not anonymous.

    The profiler:
    - Detects column types (numeric, categorical, date, boolean, text)
    - Fits the best distribution for each numeric column
    - Captures category frequencies for low-cardinality columns
    - Infers date ranges
    - Detects semantic types for text (email, name, city, …)
    """

    # Columns with cardinality below this fraction are treated as categorical
    CATEGORICAL_RATIO = 0.05
    # Absolute cardinality ceiling before switching to text
    CATEGORICAL_MAX   = 200

    def profile(self, df: pd.DataFrame, table_name: str = "table") -> "SchemaConfig":
        """Return a SchemaConfig that statistically mirrors *df*."""
        from misata.schema import Table, SchemaConfig

        columns: List[Column] = []
        by_name: Dict[str, Column] = {}
        continuous_numeric: List[str] = []
        categorical_cols: List[str] = []
        for col_name in df.columns:
            series = df[col_name]
            col_def = self._profile_column(col_name, series)
            columns.append(col_def)
            by_name[col_name] = col_def
            if self._is_continuous_numeric(col_def):
                continuous_numeric.append(col_name)
            elif col_def.type == "categorical":
                categorical_cols.append(col_name)

        # Conditional structure: when a low-cardinality categorical explains most
        # of a numeric column's variance (income by plan tier, salary by title),
        # generate that numeric per-category instead of from one global marginal.
        conditionals = _detect_conditionals(df, continuous_numeric, categorical_cols)
        for num_col, cat_col in conditionals.items():
            cdef = by_name[num_col]
            is_int = cdef.type == "int"
            decimals = int((cdef.distribution_params or {}).get("decimals", 0 if is_int else 2))
            cdef.distribution_params = _conditional_numeric_params(df, num_col, cat_col, is_int, decimals)
            # A conditionally-generated column is excluded from the correlation
            # pass: Iman-Conover reorders whole columns and would scramble the
            # per-group structure we just imposed.
            if num_col in continuous_numeric:
                continuous_numeric.remove(num_col)

        # Joint structure: detect the correlation matrix among the remaining
        # continuous numeric columns. Reproduced via Iman-Conover at gen time.
        correlations = _detect_correlations(df, continuous_numeric)

        # Column ordering: a conditional column must be generated after the
        # categorical it depends on, so move dependents after their parents.
        if conditionals:
            dependents = set(conditionals.keys())
            ordered = [c for c in columns if c.name not in dependents]
            ordered += [by_name[n] for n in conditionals if n in by_name]
            columns = ordered

        return SchemaConfig(
            name=f"{table_name} (mimic)",
            description=f"Synthetic twin of {table_name} — {len(df)} source rows",
            domain="generic",
            tables=[Table(name=table_name, row_count=len(df), correlations=correlations)],
            columns={table_name: columns},
            relationships=[],
            events=[],
        )

    @staticmethod
    def _is_continuous_numeric(col_def: "Column") -> bool:
        """True for int/float columns fitted to a continuous distribution.

        Excludes low-cardinality numerics that were profiled as categorical
        (they carry ``choices``); correlating those via rank reordering is
        meaningless and would pollute the target matrix.
        """
        if col_def.type not in ("int", "float"):
            return False
        return "choices" not in (col_def.distribution_params or {})

    def _profile_column(self, col_name: str, series: pd.Series) -> "Column":
        from misata.schema import Column

        null_rate = series.isna().mean()
        params: Dict[str, Any] = {}

        # --- boolean ---
        if pd.api.types.is_bool_dtype(series):
            p = float(series.dropna().mean())
            return Column(name=col_name, type="boolean",
                          distribution_params={"probability": round(p, 4)})

        non_null = series.dropna()

        # --- date ---
        if _is_date_col(series):
            params = _fit_date(series)
            ts = pd.to_datetime(series, errors="coerce").dropna()
            if getattr(ts.dt, "tz", None) is not None:
                ts = ts.dt.tz_localize(None)
            # A column whose values carry a time of day is a timestamp, and
            # its daily and weekly rhythm is part of what makes it real.
            # Profiling it as a calendar date dropped the time entirely:
            # every mimicked purchase landed at midnight.
            has_time = len(ts) and float(
                ((ts.dt.hour != 0) | (ts.dt.minute != 0) | (ts.dt.second != 0)).mean()) > 0.05
            if len(ts) >= 50:
                wd = np.bincount(ts.dt.day_of_week, minlength=7) / len(ts)
                params["weekday_weights"] = [round(float(x), 5) for x in wd]
            if has_time:
                if len(ts) >= 50:
                    hw = np.bincount(ts.dt.hour, minlength=24) / len(ts)
                    params["hour_weights"] = [round(float(x), 5) for x in hw]
                return Column(name=col_name, type="datetime", distribution_params=params)
            return Column(name=col_name, type="date", distribution_params=params)

        # --- numeric ---
        if pd.api.types.is_numeric_dtype(series):
            is_int = pd.api.types.is_integer_dtype(series) or (
                non_null.dropna().apply(lambda x: x == int(x)).all()
                if len(non_null) > 0 else False
            )
            n_unique = series.nunique()
            ratio = _cardinality_ratio(series)

            # Low-cardinality numeric → categorical
            if n_unique <= 20 and ratio < self.CATEGORICAL_RATIO:
                params = _fit_categorical(series)
                params["choices"] = [int(c) if is_int else float(c) for c in params["choices"]]
                col_type = "int" if is_int else "float"
                col = Column(name=col_name, type=col_type, distribution_params=params)
            else:
                params = _fit_numeric(series, is_int)
                # The fitted distribution (including decimals) is the ground
                # truth from real data; semantic quantization (charm prices,
                # duration grids) would distort it — a mimicked Fare of 7.25
                # must not become 7.00.
                params["quantize"] = False
                col_type = "int" if is_int else "float"
                col = Column(name=col_name, type=col_type, distribution_params=params)
            return col

        # --- text / object ---
        series_str = series.astype(str)
        n_unique = series.nunique()
        ratio = _cardinality_ratio(series)

        # Low-cardinality string → categorical
        if n_unique <= self.CATEGORICAL_MAX and ratio < self.CATEGORICAL_RATIO:
            params = _fit_categorical(series)
            col = Column(name=col_name, type="categorical", distribution_params=params)
        else:
            # High-cardinality text — detect semantic type
            semantic = _detect_text_semantic(col_name, series_str)
            if semantic == "description" and _looks_like_code(non_null):
                # No semantic match + identifier shape → reproduce the codes
                # structurally (Ticket "A/5 21171" stays a ticket, not prose).
                params = _infer_code_patterns(non_null)
            else:
                params = {"text_type": semantic}
            col = Column(name=col_name, type="text", distribution_params=params)

        if null_rate > 0.005:
            params["null_rate"] = round(float(null_rate), 4)

        return col


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def mimic(
    source: Union[str, Path, pd.DataFrame, List[Union[str, Path, pd.DataFrame]]],
    rows: Optional[int] = None,
    seed: Optional[int] = None,
    table_name: str = "table",
) -> Dict[str, pd.DataFrame]:
    """
    Generate a synthetic twin of a CSV file or DataFrame.

    The twin is fitted to the real rows and is not a privacy guarantee.

    Misata analyzes every column's statistical fingerprint — distribution
    shape, cardinality, value range, semantic type — and produces a fresh
    dataset with the original's structure, distributions and correlations.
    Category values and the sample's quantiles are reused, so the twin is not
    anonymous; see docs/guides/mimic.md.

    Parameters
    ----------
    source:
        A CSV path, ``pd.DataFrame``, or a list of either for multi-table
        mimicry.  For a list, each item becomes its own table; table names
        are inferred from file names or ``"table_0"``, ``"table_1"``, etc.
    rows:
        How many rows to generate.  Defaults to the same count as the source.
    seed:
        Random seed for reproducibility.
    table_name:
        Table name used when *source* is a single DataFrame (not a path).

    Returns
    -------
    Dict[str, pd.DataFrame]
        One DataFrame per table, keyed by table name.

    Examples
    --------
    Basic usage::

        import misata
        tables = misata.experimental.mimic("customers.csv")

    Scale up to 100 k rows::

        tables = misata.experimental.mimic("customers.csv", rows=100_000)

    Mimic a DataFrame you already have in memory::

        import pandas as pd
        df = pd.read_csv("orders.csv")
        synthetic = misata.experimental.mimic(df, rows=50_000)

    Multi-table — keeps relationships implicit::

        tables = misata.experimental.mimic(["customers.csv", "orders.csv"])
        # tables["customers"], tables["orders"]
    """
    from misata.simulator import DataSimulator

    profiler = DataProfiler()

    # Normalise input to list of (name, DataFrame)
    sources: List[tuple[str, pd.DataFrame]] = []
    if isinstance(source, (str, Path)):
        p = Path(source)
        sources = [(p.stem, pd.read_csv(p))]
    elif isinstance(source, pd.DataFrame):
        sources = [(table_name, source)]
    elif isinstance(source, list):
        for idx, item in enumerate(source):
            if isinstance(item, (str, Path)):
                p = Path(item)
                sources.append((p.stem, pd.read_csv(p)))
            elif isinstance(item, pd.DataFrame):
                sources.append((f"table_{idx}", item))
            else:
                raise TypeError(f"Unsupported source type: {type(item)}")
    else:
        raise TypeError(f"Unsupported source type: {type(source)}")

    results: Dict[str, pd.DataFrame] = {}
    for tname, df in sources:
        n_rows = rows if rows is not None else len(df)
        schema = profiler.profile(df, table_name=tname)
        # Override row count while preserving everything else the profiler
        # learned (notably the detected correlations on the Table).
        existing = schema.tables[0]
        object.__setattr__(
            existing, "row_count", n_rows
        ) if hasattr(existing, "row_count") else None
        sim = DataSimulator(schema)
        if seed is not None:
            sim.rng = np.random.default_rng(seed)
        # generate_all yields one batch per batch_size rows; concatenate them so
        # row requests larger than the batch size are not silently truncated.
        for out_name, out_df in sim.generate_all():
            if out_name in results:
                results[out_name] = pd.concat([results[out_name], out_df], ignore_index=True)
            else:
                results[out_name] = out_df

    return results
