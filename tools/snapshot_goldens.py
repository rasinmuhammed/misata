"""Record and check the goldens that pin generated rows and the command line.

    python tools/snapshot_goldens.py --write   # regenerate both goldens
    python tools/snapshot_goldens.py --check   # exit 1 and list every difference

``tests/golden/templates.json`` holds, for one sentence per story domain the
parser recognises, ``misata.fingerprint(tables)["__all__"]`` at each seed in
``SEEDS``. ``tests/golden/cli_surface.json`` holds, for every command path
under ``misata``, the command's help and every parameter's declaration.
``tests/test_template_fingerprints.py`` and ``tests/test_cli_surface.py``
compare against them one domain, seed or command at a time.
"""

from __future__ import annotations

import argparse
import contextlib
import enum
import inspect
import json
import sys
import warnings
from collections.abc import Iterator
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
GOLDEN_DIR = ROOT / "tests" / "golden"
TEMPLATES_GOLDEN = GOLDEN_DIR / "templates.json"
CLI_GOLDEN = GOLDEN_DIR / "cli_surface.json"

SEEDS = (42, 7)
ROWS = 200

# Sentence templates read no clock: their dates end by a fixed reference date.
# The clock is still held at one instant while recording and checking, so a
# template that read it would show up as a difference rather than as drift.
CLOCK = "2026-06-15T12:00:00"

#: One sentence per domain, each worded so the parser reads that domain.
SENTENCES = {
    "saas": "A SaaS company with subscriptions and churn",
    "ecommerce": "An ecommerce store with customers, products and orders",
    "pharma": "A pharma research team logging timesheets for clinical trials",
    "fintech": "A fintech app with wallets, payments and transactions",
    "healthcare": "A hospital with patients, doctors and appointments",
    "marketplace": "A freelance marketplace with sellers, buyers and gigs",
    "logistics": "A logistics company with a fleet of drivers, shipping routes and warehouses",
    "hr": "An HR system with employees, payroll and hiring",
    "social": "A social media network with followers, likes and a feed",
    "realestate": "A real estate agency with property listings and mortgages",
    "fooddelivery": "A food delivery app with restaurants, menu items and couriers",
    "edtech": "An edtech learning platform with courses, students and enrollments",
    "gaming": "A gaming company with players, matches and achievements",
    "crm": "A CRM with contacts, deals and a sales pipeline",
    "crypto": "A crypto exchange with wallets, tokens and on-chain trades",
    "insurance": "An insurance company with policyholders, premiums and claims",
    "travel": "A travel site with hotel bookings, flights and reservations",
    "streaming": "A streaming service with subscribers, episodes and watch history",
}


# --- templates -------------------------------------------------------------

@contextlib.contextmanager
def fixed_clock(instant: str = CLOCK) -> Iterator[None]:
    """Hold the clock at ``instant`` for the duration of the block.

    ``pandas.Timestamp.now`` and the ``datetime.now``, ``datetime.today`` and
    ``date.today`` that every loaded ``misata`` module imported all answer
    ``instant``.
    """
    import datetime as dt

    import pandas as pd

    frozen = pd.Timestamp(instant)
    original = pd.Timestamp.__dict__["now"]

    def now(cls: type, tz: Any = None) -> pd.Timestamp:
        return frozen if tz is None else frozen.tz_localize(tz)

    class FrozenDateTime(dt.datetime):
        @classmethod
        def now(cls, tz: Any = None) -> dt.datetime:  # type: ignore[override]
            moment = frozen.to_pydatetime()
            return moment if tz is None else moment.replace(tzinfo=tz)

        @classmethod
        def today(cls) -> dt.datetime:  # type: ignore[override]
            return frozen.to_pydatetime()

    class FrozenDate(dt.date):
        @classmethod
        def today(cls) -> dt.date:  # type: ignore[override]
            return frozen.date()

    swapped = []
    for name, module in list(sys.modules.items()):
        if not (name == "misata" or name.startswith("misata.")) or module is None:
            continue
        for attr, stand_in in (("datetime", FrozenDateTime), ("date", FrozenDate)):
            original_attr = module.__dict__.get(attr)
            if original_attr is getattr(dt, attr):
                swapped.append((module, attr, original_attr))
                setattr(module, attr, stand_in)
    pd.Timestamp.now = classmethod(now)
    try:
        yield
    finally:
        pd.Timestamp.now = original
        for module, attr, original_attr in swapped:
            setattr(module, attr, original_attr)


def detected_domain(sentence: str) -> str | None:
    """The domain the story parser reads ``sentence`` as."""
    from misata.story_parser import StoryParser

    parser = StoryParser()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        parser.parse(sentence, default_rows=ROWS)
    return parser.detected_domain


def template_fingerprint(sentence: str, seed: int, rows: int = ROWS, clock: str = CLOCK) -> str:
    """``misata.fingerprint(...)["__all__"]`` of the tables ``sentence`` generates with the clock at ``clock``."""
    import misata

    with fixed_clock(clock), warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tables = misata.generate(sentence, rows=rows, seed=seed)
    return misata.fingerprint(tables)["__all__"]


def template_snapshot() -> dict[str, Any]:
    domains = {}
    for domain, sentence in SENTENCES.items():
        read_as = detected_domain(sentence)
        if read_as != domain:
            raise SystemExit(f"{sentence!r} reads as {read_as!r}, not {domain!r}")
        domains[domain] = {
            "sentence": sentence,
            "fingerprints": {str(seed): template_fingerprint(sentence, seed) for seed in SEEDS},
        }
    return {"rows": ROWS, "clock": CLOCK, "domains": domains}


# --- command line ------------------------------------------------------------

def _plain(value: Any) -> Any:
    """``value`` as JSON-stable data; click's unset-default marker becomes ``None``."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, enum.Enum):
        return None if type(value).__name__ == "Sentinel" else _plain(value.value)
    return repr(value)


def _parameter(param: Any) -> dict[str, Any]:
    return {
        "name": param.name,
        "kind": param.param_type_name,
        "opts": list(param.opts),
        "secondary_opts": list(param.secondary_opts),
        "type": param.type.name,
        "type_info": _plain(param.type.to_info_dict()),
        "default": _plain(param.default),
        "required": param.required,
        "multiple": param.multiple,
        "nargs": param.nargs,
        "is_flag": getattr(param, "is_flag", False),
        "count": getattr(param, "count", False),
        "hidden": getattr(param, "hidden", False),
        "help": _docstring(getattr(param, "help", None)),
        "envvar": _plain(param.envvar),
    }


def _docstring(text: str | None) -> str | None:
    """Help text without the indentation its docstring carried.

    Python 3.13 strips docstring indentation at compile time and earlier
    versions keep it, so the raw text differs by interpreter while the help
    Click renders does not.
    """
    return inspect.cleandoc(text) if isinstance(text, str) else text


def _command(command: Any) -> dict[str, Any]:
    return {
        "help": _docstring(command.help),
        "short_help": _docstring(command.short_help),
        "epilog": _docstring(command.epilog),
        "hidden": command.hidden,
        "deprecated": _plain(command.deprecated),
        "params": [_parameter(p) for p in command.params],
    }


def _walk(command: Any, path: str, parent: Any) -> Iterator[tuple[str, Any]]:
    import click

    ctx = click.Context(command, info_name=path.rsplit(" ", 1)[-1], parent=parent)
    yield path, command
    if isinstance(command, click.Group):
        for name in command.list_commands(ctx):
            yield from _walk(command.get_command(ctx, name), f"{path} {name}", ctx)


def cli_surface() -> dict[str, dict[str, Any]]:
    """Every command path under ``misata`` and its declared surface."""
    from misata.cli import main

    return {path: _command(command) for path, command in _walk(main, "misata", None)}


def describe_command_change(path: str, before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    """One line per field of ``path`` or of one of its parameters that differs."""
    lines = [f"{path}: {key}: {before.get(key)!r} -> {after.get(key)!r}"
             for key in sorted(set(before) | set(after))
             if key != "params" and before.get(key) != after.get(key)]
    old = {p["name"]: p for p in before.get("params", [])}
    new = {p["name"]: p for p in after.get("params", [])}
    for name in sorted(set(old) | set(new)):
        if name not in new:
            lines.append(f"{path}: parameter {name} removed")
        elif name not in old:
            lines.append(f"{path}: parameter {name} added")
        else:
            lines += [f"{path}: {name}.{key}: {old[name].get(key)!r} -> {new[name].get(key)!r}"
                      for key in sorted(set(old[name]) | set(new[name]))
                      if old[name].get(key) != new[name].get(key)]
    if not lines and [p["name"] for p in before.get("params", [])] != list(new):
        lines.append(f"{path}: parameter order changed")
    return lines


# --- golden files -------------------------------------------------------------

def _dump(data: Any) -> str:
    return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _template_differences(golden: dict[str, Any], current: dict[str, Any]) -> list[str]:
    if {k: golden.get(k) for k in ("rows", "clock")} != {k: current[k] for k in ("rows", "clock")}:
        return ["templates: rows or clock differ from the golden; rewrite it"]
    lines = []
    for domain in sorted(set(golden["domains"]) | set(current["domains"])):
        was, now = golden["domains"].get(domain), current["domains"].get(domain)
        if was is None or now is None:
            lines.append(f"templates: {domain} {'added' if was is None else 'removed'}")
            continue
        lines += [f"templates: {domain} seed {seed}: {was['fingerprints'].get(seed)} -> {fp}"
                  for seed, fp in now["fingerprints"].items() if was["fingerprints"].get(seed) != fp]
    return lines


def _cli_differences(golden: dict[str, Any], current: dict[str, Any]) -> list[str]:
    lines = []
    for path in sorted(set(golden) | set(current)):
        if path not in current:
            lines.append(f"{path}: command removed")
        elif path not in golden:
            lines.append(f"{path}: command added")
        else:
            lines += describe_command_change(path, golden[path], current[path])
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true", help="regenerate both goldens")
    mode.add_argument("--check", action="store_true", help="exit 1 when either golden differs")
    args = parser.parse_args(argv)

    # Round-trip through JSON so the comparison sees exactly what the file holds.
    templates = json.loads(_dump(template_snapshot()))
    surface = json.loads(_dump(cli_surface()))
    if args.write:
        GOLDEN_DIR.mkdir(parents=True, exist_ok=True)
        TEMPLATES_GOLDEN.write_text(_dump(templates), encoding="utf-8")
        CLI_GOLDEN.write_text(_dump(surface), encoding="utf-8")
        print(f"wrote {TEMPLATES_GOLDEN.relative_to(ROOT)} and {CLI_GOLDEN.relative_to(ROOT)}")
        return 0

    differences = []
    for golden_path, current, compare in ((TEMPLATES_GOLDEN, templates, _template_differences),
                                          (CLI_GOLDEN, surface, _cli_differences)):
        if not golden_path.exists():
            differences.append(f"{golden_path.relative_to(ROOT)} is missing; run --write")
            continue
        differences += compare(json.loads(golden_path.read_text(encoding="utf-8")), current)
    print("\n".join(differences) if differences else "goldens match")
    return 1 if differences else 0


if __name__ == "__main__":
    sys.exit(main())
