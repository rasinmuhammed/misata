"""How ``misata generate --story`` reports and enforces the sentence's claims."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Any

import pandas as pd

from misata import interpretation
from misata.feasibility import Conflict, InfeasibleSchema
from misata.interpretation import Claim, Interpretation
from misata.schema import SchemaConfig

_SCHEMA_REMEDY = "declare it in a misata.yaml schema, where a declaration holds exactly"
_RATE_REMEDY = "state an overall rate, or declare rate_curves in a misata.yaml schema"
_PHRASE_REMEDY = ("declare it in a misata.yaml schema, or rephrase it as a count, rate or "
                  "attribute the sentence path reads")


def _remedy(claim: Claim) -> str:
    """What to change so that ``claim`` holds."""
    if "rate_curves" in (claim.reason or ""):
        return _RATE_REMEDY
    if claim.kind == "unrecognized":
        return _PHRASE_REMEDY
    return _SCHEMA_REMEDY


def interpretation_conflicts(report: Interpretation) -> list[Conflict]:
    """One conflict per claim of ``report`` that was not honoured."""
    return [
        Conflict(kind="interpretation", where=report.located(claim),
                 declarations=[claim.text], arithmetic=claim.reason or claim.kind,
                 remedy=_remedy(claim))
        for claim in report.not_honored
    ]


def refuse_unhonoured(report: Interpretation) -> None:
    """Raise :class:`InfeasibleSchema` when ``report`` has a claim that was not honoured."""
    conflicts = interpretation_conflicts(report)
    if conflicts:
        n = len(conflicts)
        phrases = "1 phrase in the sentence was" if n == 1 else f"{n} phrases in the sentence were"
        raise InfeasibleSchema(conflicts, headline=f"{phrases} not honoured")


class SentenceCheck:
    """The sentence's interpretation and how the generated rows are held to it.

    ``report`` starts as the parse-time interpretation and becomes the measured
    one once rows exist. In strict mode the rows are held in memory until they
    have been measured, so a contradicted claim refuses the run before any file
    is written; otherwise the written files are read back after generation.
    """

    def __init__(self, parsed: Interpretation, schema: SchemaConfig, strict: bool) -> None:
        self.report = parsed
        self.strict = strict
        self._schema = schema
        self._tables = sorted({c.table for c in parsed.claims if c.table})

    def vet(self, tables: dict[str, pd.DataFrame]) -> None:
        """Measure the claims against ``tables``; in strict mode refuse any that fail."""
        self.report = interpretation.measure(self.report, tables, self._schema)
        if self.strict:
            refuse_unhonoured(self.report)

    def vet_written(self, sink: Any) -> None:
        """Measure the claims against the rows a sink has written."""
        self.vet({name: sink.read(name) for name in self._tables if name in sink.rows})

    def vet_held(self, batches: Iterable[tuple[str, pd.DataFrame]]
                 ) -> Iterator[tuple[str, pd.DataFrame]]:
        """Collect every batch, measure the claims against them, then replay the batches."""
        held = list(batches)
        parts: dict[str, list[pd.DataFrame]] = {}
        for name, batch in held:
            if name in self._tables:
                parts.setdefault(name, []).append(batch)
        self.vet({name: pd.concat(frames, ignore_index=True) for name, frames in parts.items()})
        return iter(held)


def parsed_interpretation(parser: Any, strict: bool) -> Interpretation:
    """The parse-time interpretation; in strict mode, refuses one with unhonoured claims."""
    parsed: Interpretation = parser.interpretation()
    if strict:
        refuse_unhonoured(parsed)
    return parsed
