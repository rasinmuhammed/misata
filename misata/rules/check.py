"""Checking bound domain rules against any data folder.

``check`` runs rules over a folder of CSV, JSON Lines or Parquet files, or a
``data.duckdb`` file, whoever wrote it. The rules come from a bindings file
(``{rules: [...]}``, as ``bindings_document`` writes), from a ``misata.yaml``
(every rule it binds) or from bindings in memory. Because the folder carries
no schema, a bindings file names every join as explicit column pairs.

A binding that names a table or column the folder lacks is refused before
any rule runs, as a misspelt name would otherwise check nothing. Each rule
is then ``passed``, ``failed`` with a few violating rows in a fixed order, or
``not_exercised`` when nothing in the folder falls under it. An unexercised
rule is a warning unless ``require_exercised`` makes it fail, and a check in
which no rule applies to any row does not pass. Nothing is written into the
folder unless ``attest`` asks for the certificate ``misata attest`` writes.

    report = misata.check("exports/", "rules.yaml")
    print(report.summary())
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml
from pydantic import ValidationError

from misata.rules.evaluate import RuleOutcome
from misata.rules.model import RuleError
from misata.schema import RuleBinding

if TYPE_CHECKING:  # pragma: no cover
    from misata.attestation import Attestation
    from misata.rules.render import RenderedRule

__all__ = ["CheckReport", "check", "load_bindings"]

BindingsSource = str | Path | Mapping[str, Any] | Sequence[RuleBinding | Mapping[str, Any]]

#: The ``spec`` name recorded for bindings given in memory rather than as a file.
IN_MEMORY_SPEC = "rules.json"
#: Indentation of the example rows under each rule in ``CheckReport.summary``.
EXAMPLE_INDENT = " " * 6


# --------------------------------------------------------------------------- #
# Bindings
# --------------------------------------------------------------------------- #

def _binding(entry: Any) -> RuleBinding:
    """One rule binding from a built binding or a mapping as a bindings file writes it."""
    if isinstance(entry, RuleBinding):
        return entry
    if not isinstance(entry, Mapping):
        raise RuleError(f"a rule binding is a mapping with 'rule' and 'roles', got {entry!r}")
    try:
        binding: RuleBinding = RuleBinding.model_validate(dict(entry))
    except ValidationError as exc:
        error = exc.errors()[0]
        where = ".".join(str(part) for part in error["loc"])
        raise RuleError(f"rule binding {entry.get('rule', '<unnamed>')!r}: "
                        f"{where}: {error['msg']}") from exc
    return binding


def _schema_bindings(path: Path) -> list[RuleBinding]:
    """Every rule a schema file binds, joins completed from its relationships."""
    from misata.rules.binding import bound_rules
    from misata.yaml_schema import load_schema_file

    try:
        schema = load_schema_file(path)
    except ValueError as exc:
        raise RuleError(str(exc)) from exc
    return bound_rules(schema)


def _document_rules(document: Mapping[str, Any]) -> list[Any]:
    """The ``rules`` list of a bindings document; refused when it has none."""
    rules = document.get("rules")
    if not isinstance(rules, list):
        raise RuleError("a bindings document is a mapping with 'rules', a list of rule "
                        "bindings")
    return rules


def _file_bindings(path: Path) -> list[RuleBinding]:
    """The bindings a bindings file lists, or those a schema file binds."""
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError) as exc:
        raise RuleError(f"cannot read bindings: {exc}") from exc
    if isinstance(raw, dict) and "tables" in raw:
        return _schema_bindings(path)
    if not isinstance(raw, dict) or not isinstance(raw.get("rules"), list):
        raise RuleError("a bindings file is a mapping with 'rules', a list of rule bindings, "
                        "or a schema with 'tables'")
    return [_binding(entry) for entry in raw["rules"]]


def _validated(binding: RuleBinding) -> RuleBinding:
    """``binding``, once its rule resolves, every join role names keys and it renders."""
    from misata.rules.loader import get_rule
    from misata.rules.render import render

    rule = get_rule(binding.rule, binding.version)
    for role, spec in rule.roles.items():
        if spec.kind == "join" and role not in binding.roles:
            raise RuleError(f"rule {rule.key}: join role {role!r} has no keys; a data folder "
                            f"carries no relationships, so bind it as "
                            f"{{keys: [[<{spec.from_} column>, <{spec.to} column>]]}}")
    render(rule, binding)
    return binding


def load_bindings(source: BindingsSource) -> list[RuleBinding]:
    """The rule bindings ``source`` holds, each checked against its rule.

    ``source`` is a bindings file (``{rules: [...]}``), a schema file such as
    ``misata.yaml`` (every rule it binds, joins completed from its
    relationships, implied rules included) or bindings in memory: a list of
    ``RuleBinding`` objects or mappings, or a bindings document, a mapping
    whose ``rules`` is that list.

    Raises:
        RuleError: the file is not a bindings file or schema, a binding is
            malformed, names an unknown rule or version, leaves a join role
            without ``keys`` (the message names the role), or does not fit
            its rule's roles and params. A file's errors open with its path.
        OSError: the file cannot be read.
    """
    if isinstance(source, Mapping):
        return [_validated(_binding(entry)) for entry in _document_rules(source)]
    if not isinstance(source, (str, Path)):
        return [_validated(_binding(entry)) for entry in source]
    path = Path(source)
    try:
        return [_validated(binding) for binding in _file_bindings(path)]
    except RuleError as exc:
        raise RuleError(f"{path}: {exc}") from exc


def _spec(source: BindingsSource, bindings: Sequence[RuleBinding]) -> dict[str, Any]:
    """The certificate's ``spec``: the bindings file's digest, else the bindings' canonical JSON."""
    from misata.attestation_verify import sha256_file
    from misata.rules.binding import bindings_document

    if isinstance(source, (str, Path)):
        path = Path(source)
        return {"name": path.name, "digest": {"sha256": sha256_file(path)}}
    canonical = json.dumps(bindings_document(bindings), sort_keys=True, separators=(",", ":"))
    return {"name": IN_MEMORY_SPEC,
            "digest": {"sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest()}}


# --------------------------------------------------------------------------- #
# Evaluation
# --------------------------------------------------------------------------- #

def _certified(bindings: Sequence[RuleBinding]) -> list[RenderedRule]:
    """Each binding rendered against the rule and version it names, under its certificate id."""
    from misata.rules.loader import get_rule
    from misata.rules.render import certified, render

    return certified([render(get_rule(binding.rule, binding.version), binding)
                      for binding in bindings])


def _sources(directory: Path, rendered: Sequence[RenderedRule]) -> list[tuple[Path, list[str]]]:
    """The files holding the tables the rules bind, found as ``attest`` finds them.

    Each table is named once, its first spelling kept, as DuckDB resolves
    names without regard to case; a table the folder lacks is left out.
    """
    from misata.attestation import _table_sources

    names: dict[str, str] = {}
    for table in (table for item in rendered for table in item.tables):
        names.setdefault(table.lower(), table)
    return _table_sources(directory, list(names.values()), required=False)


def _evaluate(con: Any, rendered: RenderedRule, examples: int) -> RuleOutcome:
    """One bound rule's outcome on ``con``; a query DuckDB cannot run is a ``RuleError``."""
    import duckdb

    from misata.rules.evaluate import evaluate_rendered

    try:
        return evaluate_rendered(con, rendered, examples=examples)
    except duckdb.Error as exc:
        raise RuleError(f"rule {rendered.rule.key} on {rendered.table} cannot run on the "
                        f"data: {exc}") from exc


def _listed(names: Sequence[str]) -> str:
    return ", ".join(names)


def _absence(item: str, directory: Path, present: Mapping[str, Sequence[str]]) -> str:
    """``item`` (``table t`` or ``column t.c``) as not found, with what the data holds instead."""
    from misata.attestation import available_tables

    kind, _, name = item.partition(" ")
    if kind == "table":
        tables = available_tables(directory)
        held = f"the data holds tables {_listed(tables)}" if tables else "the data holds no table"
        return f"{item} not found; {held}"
    table = name.rsplit(".", 1)[0]
    return f"{item} not found; {table} has columns {_listed(present.get(table.lower(), []))}"


def _refuse_absent_names(con: Any, directory: Path, rendered: Sequence[RenderedRule]) -> None:
    """Refuse bindings naming a table or column the data lacks, each named with what exists.

    A rule bound to a name the data does not hold would check nothing, so a
    misspelt binding reads as a binding error rather than an unexercised rule.

    Raises:
        RuleError: listing every such binding by position and rule.
    """
    from misata.rules.evaluate import data_columns, missing_bindings

    present = data_columns(con)
    problems = []
    for index, item in enumerate(rendered, start=1):
        missing = missing_bindings(con, item, present)
        if missing:
            found = "; ".join(_absence(name, directory, present) for name in missing)
            problems.append(f"binding {index} (rule {item.rule.key} on {item.table}): {found}")
    if problems:
        raise RuleError("the bindings name data the folder does not hold: "
                        + " | ".join(problems))


def _outcomes(directory: Path, sources: Sequence[tuple[Path, list[str]]],
              rendered: Sequence[RenderedRule], examples: int) -> list[RuleOutcome]:
    """Every rule's outcome on one connection that reads the files as ``verify.py`` does.

    Raises:
        ValueError: DuckDB cannot read a data file; its message names the file.
        RuleError: a binding names a table or column the data lacks.
    """
    import duckdb

    from misata.attestation_verify import connect

    subjects = [{"name": path.relative_to(directory).as_posix(), "annotations": {"tables": held}}
                for path, held in sources]
    try:
        con = connect(directory, subjects)
    except duckdb.Error as exc:
        raise ValueError(f"cannot read the data in {directory}: {exc}") from exc
    try:
        _refuse_absent_names(con, directory, rendered)
        return [_evaluate(con, item, examples) for item in rendered]
    finally:
        con.close()


def _count(rendered: RenderedRule, label: str, invariant: Mapping[str, Any]) -> int:
    """The count a certified query observed; one DuckDB could not run is a ``RuleError``."""
    observed = str(invariant["observed"])
    if observed == "null":
        return 0
    try:
        return int(observed)
    except ValueError:
        raise RuleError(f"rule {rendered.rule.key} on {rendered.table} cannot run on the "
                        f"data: its {label} query observed {observed}") from None


def _certified_outcome(con: Any, rendered: RenderedRule, entry: Mapping[str, Any],
                       violations: Mapping[str, Any] | None, examples: int) -> RuleOutcome:
    """The outcome a certificate's rule entry records, with a failing rule's example rows."""
    from misata.rules.evaluate import violating_rows

    rule = rendered.rule
    exercised = entry["exercised"]
    outcome = RuleOutcome(
        rule_id=rule.id, version=rule.version, title=rule.title,
        statement=rule.statement.strip(), citation=rule.citation, table=rendered.table,
        source=rendered.binding.source, status=entry["status"], reason=entry["reason"],
        exercised=None if exercised is None else _count(rendered, "exercised", exercised),
        violations=None if violations is None else _count(rendered, "violations", violations),
        rendered=rendered)
    if outcome.status == "failed":
        outcome.examples = violating_rows(con, rendered, examples)
    return outcome


@dataclass
class _CertifiedOutcomes:
    """Builds the report's outcomes from the rules a certificate checks, on its connection.

    The certificate evaluates every rule once; this reads the outcome of each
    from its entry, refusing first any binding that names data the folder
    lacks, so that nothing is written for it.
    """

    directory: Path
    examples: int
    outcomes: list[RuleOutcome] | None = None

    def __call__(self, con: Any, results: Sequence[tuple[RenderedRule, Mapping[str, Any],
                                                         Mapping[str, Any] | None]]) -> None:
        _refuse_absent_names(con, self.directory, [rendered for rendered, _, _ in results])
        self.outcomes = [_certified_outcome(con, rendered, entry, violations, self.examples)
                         for rendered, entry, violations in results]


# --------------------------------------------------------------------------- #
# The report
# --------------------------------------------------------------------------- #

def _value_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


@dataclass
class CheckReport:
    """The outcome of :func:`check`: one ``RuleOutcome`` per bound rule, in binding order.

    ``attestation`` is the certificate written into the folder when ``check``
    was asked to attest, and ``None`` otherwise.
    """

    directory: Path
    outcomes: list[RuleOutcome]
    require_exercised: bool
    attestation: Attestation | None = None

    @property
    def failed(self) -> list[RuleOutcome]:
        """The rules some row breaks."""
        return [outcome for outcome in self.outcomes if outcome.status == "failed"]

    @property
    def not_exercised(self) -> list[RuleOutcome]:
        """The rules that apply to no row of the data."""
        return [outcome for outcome in self.outcomes if outcome.status == "not_exercised"]

    @property
    def exercised_any(self) -> bool:
        """Whether some rule applies to at least one row, so the check tested something."""
        return any(outcome.status != "not_exercised" for outcome in self.outcomes)

    @property
    def passed(self) -> bool:
        """Whether the check holds: some rule is exercised and no rule fails.

        Under ``require_exercised`` an unexercised rule also fails it, and a
        certificate written alongside must pass.
        """
        if not self.exercised_any or self.failed:
            return False
        if self.require_exercised and self.not_exercised:
            return False
        return self.attestation is None or self.attestation.passed

    def _verdict(self, outcome: RuleOutcome) -> str:
        if outcome.status == "passed":
            return "PASS"
        if outcome.status == "failed" or self.require_exercised:
            return "FAIL"
        return "WARN"

    def _lines(self, outcome: RuleOutcome) -> list[str]:
        detail = (f"violations {outcome.violations} of {outcome.exercised}"
                  if outcome.violations is not None else f"not exercised: {outcome.reason}")
        lines = [(f"{self._verdict(outcome)}  {outcome.title}  "
                  f"[{outcome.rule_id}@{outcome.version} on {outcome.table}]  {detail}")]
        for row in outcome.to_dict()["examples"]:
            lines.append(EXAMPLE_INDENT + ", ".join(f"{name}={_value_text(value)}"
                                                    for name, value in row.items()))
        return lines

    def _counts(self) -> dict[str, int]:
        return {status: sum(1 for outcome in self.outcomes if outcome.status == status)
                for status in ("passed", "failed", "not_exercised")}

    def summary(self) -> str:
        """One line per rule, its violating example rows indented beneath, then the totals."""
        lines = [line for outcome in self.outcomes for line in self._lines(outcome)]
        counts = self._counts()
        lines.append(f"{len(self.outcomes)} rule(s) on {self.directory}: {counts['passed']} "
                     f"passed, {counts['failed']} failed, {counts['not_exercised']} not "
                     f"exercised")
        if not self.exercised_any:
            lines.append("FAIL  no rule applies to any row of the data, so nothing was checked")
        if self.attestation is not None:
            files = self.attestation.files
            where = f" ({files['statement']})" if "statement" in files else ""
            lines.append(f"certificate: {self.attestation.statement['predicate']['result']}"
                         f"{where}")
        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        """The report as plain JSON values: the verdict, counts and every rule's outcome."""
        attestation = None
        if self.attestation is not None:
            attestation = {"result": self.attestation.statement["predicate"]["result"],
                           "files": {name: str(path)
                                     for name, path in self.attestation.files.items()}}
        return {
            "directory": str(self.directory),
            "passed": self.passed,
            "require_exercised": self.require_exercised,
            "counts": self._counts(),
            "rules": [outcome.to_dict() for outcome in self.outcomes],
            "attestation": attestation,
        }


def check(data_dir: str | Path, rules: BindingsSource, *,
          require_exercised: bool = False, attest: bool = False,
          examples: int = 5) -> CheckReport:
    """Run bound domain rules over a data folder and report each one.

    Args:
        data_dir: A folder holding ``<table>.csv``, ``.jsonl`` or ``.parquet``
            files, ``<table>/`` folders of Parquet parts (directly or under
            ``tables/``), or a ``data.duckdb`` file.
        rules: A bindings file, a schema file such as ``misata.yaml``, or
            bindings in memory; see :func:`load_bindings`.
        require_exercised: Fail a rule the folder gives no row to check,
            instead of only warning about it.
        attest: Also write the certificate ``misata attest`` writes, with
            ``verify.py``, into the folder. Its ``spec`` is the bindings
            file's digest, or the digest of the bindings' canonical JSON.
        examples: How many violating rows to keep for each failing rule.

    Raises:
        NotADirectoryError: ``data_dir`` is not a folder.
        RuleError: the bindings cannot be read, bind no rule or name a table
            or column the folder lacks (the message names the binding and
            what the folder holds), or a rule's query cannot run on the data
            or does not return one count.
        OSError: the bindings file cannot be read.
        ValueError: a data file cannot be read; the message names it.
    """
    directory = Path(data_dir)
    if not directory.is_dir():
        raise NotADirectoryError(f"{directory} is not a folder")
    bindings = load_bindings(rules)
    if not bindings:
        raise RuleError("the bindings given bind no rule; list at least one")
    rendered = _certified(bindings)
    sources = _sources(directory, rendered)
    if not attest:
        return CheckReport(directory=directory, require_exercised=require_exercised,
                           outcomes=_outcomes(directory, sources, rendered, examples))
    return _attested(directory, sources, bindings, _spec(rules, bindings),
                     require_exercised=require_exercised, examples=examples)


def _attested(directory: Path, sources: Sequence[tuple[Path, list[str]]],
              bindings: Sequence[RuleBinding], spec: dict[str, Any], *,
              require_exercised: bool, examples: int) -> CheckReport:
    """The report read from the certificate written into ``directory``: one evaluation per rule."""
    from misata.attestation import AttestationError, _certify

    tables = list(dict.fromkeys(name for _, held in sources for name in held))
    collect = _CertifiedOutcomes(directory, examples)
    try:
        attestation = _certify(directory, tables, [], bindings, spec=spec, seed=None,
                               require_exercised=require_exercised, write=True,
                               script_name="verify.py", observe=collect)
    except AttestationError as exc:
        raise ValueError(str(exc)) from exc
    return CheckReport(directory=directory, outcomes=collect.outcomes or [],
                       require_exercised=require_exercised, attestation=attestation)

