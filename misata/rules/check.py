"""Checking bound domain rules against any data folder.

``check`` runs rules over a folder of CSV, JSON Lines or Parquet files, or a
``data.duckdb`` file, whoever wrote it. The rules come from a bindings file
(``{rules: [...]}``, as ``bindings_document`` writes), from a ``misata.yaml``
(every rule it binds) or from bindings in memory. Because the folder carries
no schema, a bindings file names every join as explicit column pairs.

Each rule is ``passed``, ``failed`` with a few violating rows in a fixed
order, or ``not_exercised`` when the folder lacks a bound table or column or
nothing in it falls under the rule. An unexercised rule is a warning unless
``require_exercised`` makes it fail. Nothing is written into the folder
unless ``attest`` asks for the certificate ``misata attest`` writes.

    report = misata.check("exports/", "rules.yaml")
    print(report.summary())
"""

from __future__ import annotations

import dataclasses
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

BindingsSource = str | Path | Sequence[RuleBinding | Mapping[str, Any]]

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
        raise RuleError(f"{path}: {exc}") from exc
    return bound_rules(schema)


def _file_bindings(path: Path) -> list[RuleBinding]:
    """The bindings a bindings file lists, or those a schema file binds."""
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError) as exc:
        raise RuleError(f"{path}: cannot read bindings: {exc}") from exc
    if isinstance(raw, dict) and "tables" in raw:
        return _schema_bindings(path)
    if not isinstance(raw, dict) or not isinstance(raw.get("rules"), list):
        raise RuleError(f"{path}: a bindings file is a mapping with 'rules', a list of rule "
                        f"bindings, or a schema with 'tables'")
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
    relationships, implied rules included) or bindings in memory, as
    ``RuleBinding`` objects or mappings.

    Raises:
        RuleError: the file is not a bindings file or schema, a binding is
            malformed, names an unknown rule or version, leaves a join role
            without ``keys`` (the message names the role), or does not fit
            its rule's roles and params.
        OSError: the file cannot be read.
    """
    if isinstance(source, (str, Path)):
        bindings = _file_bindings(Path(source))
    else:
        bindings = [_binding(entry) for entry in source]
    return [_validated(binding) for binding in bindings]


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

def _rendered(binding: RuleBinding) -> RenderedRule:
    """``binding`` rendered against the rule and version it names."""
    from misata.rules.loader import get_rule
    from misata.rules.render import render

    return render(get_rule(binding.rule, binding.version), binding)


def _held_tables(directory: Path, rendered: Sequence[RenderedRule]) -> list[str]:
    """The folder's tables the rules bind, matched by name without regard to case.

    An exact match wins; otherwise a table whose name differs only in case is
    taken, as DuckDB resolves identifiers that way.
    """
    from misata.attestation import available_tables

    available = available_tables(directory)
    folded = {name.lower(): name for name in reversed(available)}
    held: set[str] = set()
    for table in (table for item in rendered for table in item.tables):
        match = table if table in available else folded.get(table.lower())
        if match is not None:
            held.add(match)
    return sorted(held)


def _absent(con: Any, rendered: RenderedRule) -> list[str]:
    """The bound tables the folder lacks, then the bound columns its tables lack."""
    present: dict[str, set[str]] = {}
    rows = con.execute("SELECT table_name, column_name FROM information_schema.columns").fetchall()
    for table, column in rows:
        present.setdefault(str(table).lower(), set()).add(str(column).lower())
    tables = [f"table {table}" for table in rendered.tables if table.lower() not in present]
    columns = [f"column {table}.{column}" for table, column in rendered.columns
               if table.lower() in present and column.lower() not in present[table.lower()]]
    return tables + columns


def _evaluate(con: Any, rendered: RenderedRule, examples: int) -> RuleOutcome:
    """One bound rule's outcome on ``con``, naming what the folder lacks when it does."""
    from misata.rules.evaluate import evaluate_rule

    outcome = evaluate_rule(con, rendered.rule, rendered.binding, examples=examples)
    absent = _absent(con, rendered)
    if absent:
        outcome = dataclasses.replace(outcome, reason=", ".join(f"{item} not found"
                                                                for item in absent))
    return outcome


def _outcomes(directory: Path, tables: list[str], rendered: Sequence[RenderedRule],
              examples: int) -> list[RuleOutcome]:
    """Every rule's outcome on one connection that reads the tables as ``verify.py`` does."""
    from misata.attestation import _table_sources
    from misata.attestation_verify import connect

    subjects = [{"name": path.relative_to(directory).as_posix(), "annotations": {"tables": held}}
                for path, held in _table_sources(directory, tables)]
    con = connect(directory, subjects)
    try:
        return [_evaluate(con, item, examples) for item in rendered]
    finally:
        con.close()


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
        """The rules the folder lacks a table or column for, or that apply to no row."""
        return [outcome for outcome in self.outcomes if outcome.status == "not_exercised"]

    @property
    def passed(self) -> bool:
        """No rule fails, none is unexercised when ``require_exercised``, and any certificate passes."""
        if self.failed or (self.require_exercised and self.not_exercised):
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
        RuleError: the bindings cannot be read or bind no rule, or a rule's
            query does not return one count.
        OSError: the bindings file cannot be read.
        duckdb.Error: a data file cannot be read, or a rule's query cannot
            run on the columns the folder holds.
    """
    from misata.attestation import _certify

    directory = Path(data_dir)
    if not directory.is_dir():
        raise NotADirectoryError(f"{directory} is not a folder")
    bindings = load_bindings(rules)
    if not bindings:
        raise RuleError("the bindings given bind no rule; list at least one")
    rendered = [_rendered(binding) for binding in bindings]
    tables = _held_tables(directory, rendered)
    report = CheckReport(directory=directory, require_exercised=require_exercised,
                         outcomes=_outcomes(directory, tables, rendered, examples))
    if attest:
        report.attestation = _certify(directory, tables, [], bindings,
                                      spec=_spec(rules, bindings), seed=None,
                                      require_exercised=require_exercised, write=True,
                                      script_name="verify.py")
    return report

