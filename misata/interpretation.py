"""Report on how a plain-English sentence was interpreted.

``misata.generate`` turns a sentence into a schema. Each phrase of the sentence
either becomes a declaration that holds in the data, becomes one that is
approximated, or is not applied at all. This module holds the immutable
records that describe those outcomes and the ``GenerationResult`` that carries
them next to the generated tables.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from typing import Any, Dict, Iterable, Literal, Mapping, Optional, Tuple

import pandas as pd

ClaimKind = Literal["count", "rate", "target", "attribute", "qualitative", "period", "unrecognized"]
ClaimStatus = Literal["honored", "interpreted", "not_honored"]


@dataclass(frozen=True)
class Claim:
    """One phrase of the sentence and what became of it.

    ``span`` is the half-open character range of ``text`` within the sentence.
    ``declaration`` names the schema declaration the phrase produced, ``stated``
    is the value the sentence asked for and ``actual`` the value the data
    carries. ``reason`` explains a claim that was not honoured.
    """

    text: str
    span: Tuple[int, int]
    kind: ClaimKind
    status: ClaimStatus
    declaration: Optional[str] = None
    table: Optional[str] = None
    column: Optional[str] = None
    stated: Optional[float | str] = None
    actual: Optional[float | str] = None
    reason: Optional[str] = None


@dataclass(frozen=True)
class Default:
    """A choice made without the sentence asking for it."""

    table: str
    column: Optional[str]
    value: str


@dataclass(frozen=True)
class Interpretation:
    """Every claim and default behind one generated dataset."""

    sentence: str
    claims: Tuple[Claim, ...]
    defaults: Tuple[Default, ...]

    @property
    def declared(self) -> Tuple[Claim, ...]:
        """Claims that hold exactly as written."""
        return tuple(c for c in self.claims if c.status == "honored")

    @property
    def interpreted(self) -> Tuple[Claim, ...]:
        """Claims applied with a reading or approximation of the phrase."""
        return tuple(c for c in self.claims if c.status == "interpreted")

    @property
    def not_honored(self) -> Tuple[Claim, ...]:
        """Claims that had no effect on the data."""
        return tuple(c for c in self.claims if c.status == "not_honored")

    def located(self, claim: Claim) -> str:
        """The sentence with carets underneath the claim's span.

        Newlines and tabs are shown as single spaces so each character keeps
        one column and the carets stay aligned.
        """
        start, end = claim.span
        text = self.sentence.translate({ord("\n"): " ", ord("\t"): " ", ord("\r"): " "})
        return f"{text}\n{' ' * start}{'^' * max(end - start, 1)}"

    def summary(self) -> str:
        """A readable account of what was declared, assumed and not honoured."""
        sections = []

        applied = [*self.declared, *self.interpreted]
        if applied:
            lines = ["Declared from the sentence:"]
            for c in applied:
                line = f"  {c.text!r}"
                if c.declaration:
                    line += f" -> {c.declaration}"
                if c.stated is not None and c.actual is not None:
                    line += f" ({c.stated} → {c.actual})"
                lines.append(line)
            sections.append("\n".join(lines))

        if self.defaults:
            lines = ["Assumed:"]
            for d in self.defaults:
                where = f"{d.table}.{d.column}" if d.column else d.table
                lines.append(f"  {where}: {d.value}")
            sections.append("\n".join(lines))

        if self.not_honored:
            lines = ["Not honoured:"]
            for c in self.not_honored:
                located = self.located(c).replace("\n", "\n    ")
                lines.append(f"    {located}")
                lines.append(f"    {c.reason or c.kind}")
            sections.append("\n".join(lines))

        return "\n\n".join(sections)

    def to_dict(self) -> Dict[str, Any]:
        """A JSON-serialisable form of the report."""
        claims = []
        for c in self.claims:
            entry = asdict(c)
            entry["span"] = list(c.span)
            claims.append(entry)
        return {
            "sentence": self.sentence,
            "claims": claims,
            "defaults": [asdict(d) for d in self.defaults],
        }

    def with_claims(self, claims: Iterable[Claim]) -> Interpretation:
        """A copy of this report with its claims replaced."""
        return replace(self, claims=tuple(claims))


class GenerationResult(Dict[str, pd.DataFrame]):
    """The tables ``misata.generate`` produced, plus how the sentence was read.

    Behaves as a plain ``dict`` of table name to DataFrame. ``report`` is the
    ``Interpretation``; it is not carried into ``dict(result)``.
    """

    report: Interpretation

    def __init__(self, tables: Mapping[str, pd.DataFrame], report: Interpretation):
        super().__init__(tables)
        self.report = report

    def __str__(self) -> str:
        lines = [f"{name}: {len(df)} rows" for name, df in self.items()]
        summary = self.report.summary()
        return "\n".join(lines) + (f"\n\n{summary}" if summary else "")

    def __reduce__(self) -> Tuple[Any, ...]:
        return (GenerationResult, (dict(self), self.report))

    def __copy__(self) -> GenerationResult:
        return GenerationResult(self, self.report)
