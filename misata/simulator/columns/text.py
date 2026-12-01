"""Text columns: vocabularies, patterns, semantic generators and the free-text fallback."""

import re
from typing import Any, Dict, Optional, Tuple

import numpy as np
import pandas as pd

from misata.exceptions import ConformanceWarning, warn
from misata.schema import Column
from misata.simulator._host import SimulatorHost

# Simulator text_type -> RealisticTextGenerator semantic type. The realistic
# generator draws from the domain capsule (vocab seeds and the Kaggle-enriched
# asset store), so these types get real, diverse, domain-appropriate values.
_REALISTIC_TYPE_MAP = {
    "name":                   "name",
    "email":                  "email",
    "company":                "company_name",
    "first_name":             "first_name",
    "last_name":              "last_name",
    "job":                    "job_title",
    "city":                   "city",
    "state":                  "state",
    "country":                "country",
    "username":               "username",
    "product_name":           "product_name",
    "description":            "product_description",
    "bio":                    "bio",
    "caption":                "caption",
    "restaurant_name":        "restaurant_name",
    "menu_item":              "menu_item",
    "comment_body":           "comment_body",
    "research_project_name":  "research_project_name",
    "latitude":               "latitude",
    "longitude":              "longitude",
    "postal_code":            "postal_code",
    "review":                 "review",
    "short_review_title":     "short_review_title",
    "support_ticket":         "support_ticket",
    "email_body":             "email_body",
    "phone":                  "phone_number",
    "phone_number":           "phone_number",
    "national_id":            "national_id",
    "emirates_id":            "emirates_id",
    "ssn":                    "national_id",
    "cpf":                    "national_id",
    "aadhaar":                "national_id",
    "nid":                    "national_id",
    "ticket_subject":         "ticket_subject",
    "ticket_body":            "support_ticket",
    "resolution_notes":       "resolution_notes",
    "transaction_memo":       "transaction_memo",
    "statement_descriptor":   "transaction_memo",
    "transaction_description":"transaction_memo",
    "error_message":          "error_message",
    "log_message":            "error_message",
    "clinical_notes":         "clinical_notes",
    "chief_complaint":        "chief_complaint",
    "discharge_instructions": "discharge_instructions",
    "delivery_instructions":  "delivery_instructions",
    "return_reason":          "return_reason",
    "churn_reason":           "churn_reason",
    "audit_reason":           "audit_reason",
    "customer_feedback":      "customer_feedback",
    "feedback":               "customer_feedback",
    "notes":                  "notes",
}

# Free-text types served by the legacy pool sampler rather than the
# semantic generator.
_LEGACY_ONLY = {"sentence", "word", "address", "phone", "url"}


def _leaks(expanded: str) -> bool:
    """Whether a pattern expansion still holds regex syntax the expander does not support."""
    return bool(re.search(r"[+*|(){}\\]|\[|\]", expanded))


def _placeholder_json(column: Column, size: int) -> np.ndarray:
    """A fixed JSON document per row, numbered when the column is unique."""
    if column.unique:
        return np.array([f'{{"id": {i+1}, "status": "active"}}' for i in range(size)])
    return np.array(['{"status": "active", "source": "system"}' for _ in range(size)])


def _declared_semantic(column: Column, params: Dict[str, Any]) -> Tuple[Any, Any]:
    """The explicit ``semantic`` of a column and the text type it declares.

    ``subtype`` is the spelling the benchmarks and several examples use. It
    is absent from the published JSON schema, so it is accepted as a synonym
    rather than left to fall through to free text.
    """
    explicit = (getattr(column, "semantic", None)
                or params.get("semantic"))
    declared = (explicit
                or params.get("text_type") or params.get("subtype"))
    return explicit, declared


class TextColumns(SimulatorHost):
    """Text columns."""

    def _generate_text(self, table_name: str, column: Column, size: int,
                       table_data: Optional[pd.DataFrame], params: Dict[str, Any]) -> Any:
        """Text, from the most specific source that applies.

        In order: fixed formats (uuid, json), reference-table labels,
        capsule vocabularies, declared patterns, the unique-text fallback,
        smart pools, the semantic generator, then the legacy free-text pools.
        """
        text_type = params.get("text_type", "sentence")
        _explicit_semantic, declared = _declared_semantic(column, params)
        # A text type guessed from the column's name gives way to a declared
        # pattern: `emirates_id` reads like a key, its pattern says otherwise.
        guessed = bool(params.get("_text_type_is_default")) and not _explicit_semantic
        if declared == "uuid" and not (guessed and "pattern" in params):
            return self._random_uuids(column, size)
        if text_type == "json" or declared == "json":
            return _placeholder_json(column, size)

        vocabulary = self._vocabulary_text(table_name, column, size, table_data, params)
        if vocabulary is not None:
            return vocabulary

        text_strategy = self._text_strategy_for(table_name, column.name)
        # For unique text columns, generate exactly `size` distinct values.
        # A column the semantic layer recognises (sku, label, a region's
        # name) is generated by that layer instead and made unique at the
        # end of the table; sending it to the unique fallback filled
        # UNIQUE sku columns with sentences.
        if column.unique:
            _spec = self.realistic_text._infer_semantic(column.name, table_name)
            _own_unique = text_type in ("uuid", "json", "email", "url", "phone", "address")
            _recognised = (_spec not in (None, "", "sentence", "name", "notes")
                           or bool(text_strategy))
            if _own_unique or not _recognised:
                return self._generate_unique_text(text_type, size)

        # Smart value generation - check for domain-specific content
        smart_generate = params.get("smart_generate", False) or self.smart_mode
        if smart_generate:
            smart = self._smart_text(table_name, column, size, params)
            if smart is not None:
                return smart

        declared, semantic = self._text_semantic(table_name, column, params, text_type,
                                                 text_strategy)
        # Route to RealisticTextGenerator for known types OR any unrecognised
        # type that is not a legacy free-text type (sentence, word, etc.)
        if semantic or text_type not in _LEGACY_ONLY:
            self.realistic_text.parent_context = self._parent_text_context(
                table_name, table_data, size)
            try:
                return self.realistic_text.generate(
                    column_name=column.name,
                    table_name=table_name,
                    size=size,
                    semantic_type=semantic,  # None → _infer_semantic uses column name
                    table_data=table_data,
                    semantic_declared=bool(declared),
                )
            finally:
                self.realistic_text.parent_context = None

        return self._legacy_text(text_type, size)

    def _vocabulary_text(self, table_name: str, column: Column, size: int,
                         table_data: Optional[pd.DataFrame],
                         params: Dict[str, Any]) -> Optional[Any]:
        """Values from a lookup-table pool, a capsule vocabulary or a declared pattern, or None."""
        # Lookup-table label columns resolve against reference pools FIRST,
        # unconditionally — no downstream path may fill surge_event_types.
        # event_type with business sentences.
        if "text_type" not in params:
            _ref_vals = self.realistic_text._reference_table_labels(
                column.name, table_name, size
            )
            if _ref_vals is not None:
                return _ref_vals
        # Conditional capsule vocab first: a brand→model map beats the
        # flat pool because it keeps each row's pair coherent.
        _cond = self._capsule_conditional_for_column(column.name, table_data, size)
        if _cond is not None:
            return _cond
        # User capsule vocabularies keyed by this column's name take top
        # priority: a capsule that defines "species" drives any species
        # column. Built-in fallback vocab (misata-defaults) never
        # short-circuits here.
        capsule_vocab = self._capsule_vocab_for_column(column.name)
        if capsule_vocab is not None:
            return self.rng.choice(capsule_vocab, size=size)
        if "pattern" in params:
            return self._patterned_text(column, params, size)
        return None

    def _patterned_text(self, column: Column, params: Dict[str, Any],
                        size: int) -> Optional[np.ndarray]:
        """Codes expanded from the declared ``pattern``, or None when it uses unsupported syntax.

        ``pattern: "REC-\\d{5}"`` expands via the locale-pack pattern syntax
        (\\d, #, ?, [A-Z], literals, {n} repeats). A list draws one pattern per
        row, optionally weighted by ``pattern_weights``; this is how mimic
        reproduces columns whose codes come in several shapes (Titanic
        tickets: "A/5 21171" next to "349207"). A pattern whose expansion
        still looks like a regex, such as an LLM-emitted "Et+( Sj+){1,2}",
        would leak raw into every row, so it is dropped with a warning and
        the semantic path, which knows what the column should hold, takes over.
        """
        pats = params["pattern"]
        if isinstance(pats, (list, tuple)):
            pats = [str(p) for p in pats if str(p)] or [""]
            weights = params.get("pattern_weights")
            w = None
            if weights is not None and len(weights) == len(pats):
                arr = np.asarray(weights, dtype=float)
                if arr.sum() > 0:
                    w = arr / arr.sum()
            if any(_leaks(self.realistic_text._expand_pattern(p)) for p in pats):
                warn(
                    f"Column '{column.name}': pattern uses unsupported "
                    f"regex syntax; ignoring it and using semantic "
                    f"generation instead.",
                    ConformanceWarning,
                )
                return None
            idx = self.rng.choice(len(pats), size=size, p=w)
            return np.array([
                self.realistic_text._expand_pattern(pats[i]) for i in idx
            ])
        _sample = self.realistic_text._expand_pattern(str(pats))
        if _leaks(_sample):
            warn(
                f"Column '{column.name}': pattern "
                f"{str(pats)[:40]!r} uses unsupported regex "
                f"syntax; ignoring it and using semantic "
                f"generation instead.",
                ConformanceWarning,
            )
            return None
        return np.array([
            self.realistic_text._expand_pattern(str(pats))
            for _ in range(size)
        ])

    def _smart_text(self, table_name: str, column: Column, size: int,
                    params: Dict[str, Any]) -> Optional[Any]:
        """Values from the smart generator's pool for this column, or None when it has none."""
        # Lookup-table label columns resolve against the reference
        # pools FIRST — the legacy text path must never fill a
        # surge_event_types.event_type with business sentences.
        _ref_vals = self.realistic_text._reference_table_labels(
            column.name, table_name, size
        )
        if _ref_vals is not None:
            return _ref_vals
        smart_gen = self._get_smart_gen()
        # Specific semantic routes (blood_type, lab_test, department,
        # medication, …) must beat the generic smart-pool layer — a
        # hospital's departments are Cardiology/Oncology, not the
        # office pool the generic layer serves.
        _specific = self.realistic_text._infer_semantic(column.name, table_name)
        if _specific not in (None, "", "name", "category_label", "sentence"):
            smart_gen = None
        if not smart_gen:
            return None
        # Check for explicit domain hint or auto-detect
        domain_hint = params.get("domain_hint")
        context = params.get("context", "")

        # Create cache key for this column's pool
        pool_key = f"{table_name}.{column.name}"

        if pool_key not in self._smart_pools:
            pool = smart_gen.get_pool(
                column_name=column.name,
                table_name=table_name,
                domain_hint=domain_hint,
                context=context,
                size=100,
                use_llm=self.use_llm,
            )
            if pool:
                self._smart_pools[pool_key] = np.array(pool)

        if pool_key in self._smart_pools:
            pool = self._smart_pools[pool_key]
            values = self.rng.choice(pool, size=size)
            return values
        return None

    def _text_semantic(self, table_name: str, column: Column, params: Dict[str, Any],
                       text_type: str, text_strategy: Optional[str]) -> Tuple[Any, Any]:
        """The declared text type that stands and the semantic type to generate.

        An explicitly declared type always wins; name-based inference
        (``text_strategy``) only fills the gap when the schema says nothing.
        Unknown declared types pass through as-is so the full semantic
        vocabulary is reachable from dict schemas. An explicit
        ``Column.semantic`` outranks everything: it is the only signal a human
        actually stated, and a declaration is honoured or refused, never
        quietly replaced by inference.
        """
        _explicit_semantic, declared = _declared_semantic(column, params)
        # A text_type the dict path guessed from the column name is not a
        # declaration and must not suppress domain inference. Only a GUESSED
        # text_type is discarded: the dict path guesses text_type='name' from
        # any column ending in _name, and that guess must not take
        # `semantic: vessel_name` with it.
        if params.get("_text_type_is_default") and not _explicit_semantic:
            declared = None
        # A "name" column on a lookup table (regions, teams, warehouses)
        # is that entity's name, not a person's: the guess from the
        # column name loses to what the table says.
        if (declared == "name" and not _explicit_semantic
                and column.name.lower() in ("name", "label")):
            _topic = self.realistic_text._infer_semantic(column.name, table_name)
            if _topic not in (None, "", "name", "person_name", "category_label", "company_name",
                              "product_name"):
                declared = _topic
        _legacy_declared = declared in ("sentence", "word", "address", "phone", "url")
        if _legacy_declared:
            declared = None  # legacy free-text types: handled below
        semantic = (
            (_REALISTIC_TYPE_MAP.get(declared, declared) if declared else None)
            or text_strategy
            or _REALISTIC_TYPE_MAP.get(text_type)
        )
        # When no text_type was declared and the semantic map didn't fire,
        # try column-name inference so columns like "industry", "event_name",
        # "sector" get category labels instead of falling to business-note sentences.
        # "description" is _infer_semantic's own catch-all — skip it here so
        # truly generic columns (notes, feedback, details) stay on the sentence path.
        if not declared and not _legacy_declared and not semantic:
            _name_inferred = self.realistic_text._infer_semantic(column.name, table_name)
            if _name_inferred and _name_inferred != "description":
                semantic = _name_inferred
        return declared, semantic

    def _legacy_text(self, text_type: str, size: int) -> Any:
        """Legacy pool sampler for free-text types (sentence, word, address, phone, url)."""
        _pool_size = min(max(size * 5, 200), self.TEXT_POOL_SIZE)
        _lf = self._locale_faker
        _addr_fn = (_lf.address if _lf else None) or self.text_gen.full_address
        _phone_fn = (_lf.phone_number if _lf else None) or self.text_gen.phone_number
        # "sentence" is free-text notes from the seeded business-note
        # grammar, which composes thousands of distinct human-looking
        # sentences.
        _note_fn = lambda: str(self.realistic_text.microtext.notes(1)[0])  # noqa: E731
        _LEGACY_GEN_MAP = {
            "sentence": (_note_fn,               "text_sentence"),
            "word":     (self.text_gen.word,     "text_word"),
            "address":  (_addr_fn,               f"text_address_{self.locale}"),
            "phone":    (_phone_fn,               f"text_phone_{self.locale}"),
            "url":      (self.text_gen.url,       "text_url"),
        }
        gen_fn, pool_key = _LEGACY_GEN_MAP.get(text_type, (_note_fn, "text_sentence"))
        if gen_fn is _note_fn:
            # Free-text fallback: the notes grammar, drawn per row rather
            # than from a fixed pool that repeats once the table outgrows it.
            from misata import textkit
            return textkit.render("note", self.rng, size)
        if pool_key not in self._text_pools:
            self._text_pools[pool_key] = np.array([gen_fn() for _ in range(_pool_size)])
        elif len(self._text_pools[pool_key]) < size:
            extra = [gen_fn() for _ in range(_pool_size - len(self._text_pools[pool_key]))]
            self._text_pools[pool_key] = np.concatenate([self._text_pools[pool_key], extra])
        values = self.rng.choice(self._text_pools[pool_key], size=size)
        return values
