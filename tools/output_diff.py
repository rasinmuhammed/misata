"""List the specs whose generated output differs from another revision.

Every spec Misata ships is generated and fingerprinted twice: once with the
library as it stands in this checkout and once with the library at a base
revision, checked out into a temporary worktree. A spec is "changed" when
``misata.fingerprint(tables)["__all__"]`` differs between the two.

The specs are the golden cases (``benchmarks/golden.py``), the conformance
suites (gauntlet, warren, ledger, borough), the sentence templates pinned by
``tools/snapshot_goldens.py`` at each of its seeds, every Misata YAML spec
under ``examples/`` and every Python example there that exposes a
``build()`` returning tables. Spec definitions always come from this checkout, in both
runs; only the library code under test differs, so a difference is
attributable to the library and never to an edited spec. A spec this
checkout defines with features the base library lacks is reported as an
error on the base side.

    python tools/output_diff.py --base origin/main

The output is a Markdown list, changed specs first. The exit status is 0
whatever the result; a run that cannot compare at all prints why.
"""
from __future__ import annotations

import argparse
import contextlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import warnings
from collections.abc import Callable, Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SLOW_SECONDS = 60.0
SUITES = ("gauntlet", "warren", "ledger", "borough")

Spec = tuple[str, Callable[[], dict]]


# --- runner: executed once per tree, with that tree's library on the path ---

def _yaml_spec(path: Path) -> Callable[[], dict]:
    def run() -> dict:
        import misata
        from misata.yaml_schema import load_schema_file

        return misata.generate_from_schema(load_schema_file(path))
    return run


def _is_misata_spec(path: Path) -> bool:
    """True for a YAML mapping that declares ``tables``; other YAML is tooling config."""
    import yaml

    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return False
    return isinstance(data, dict) and "tables" in data


def _template_spec(sentence: str, seed: int) -> Callable[[], dict]:
    def run() -> dict:
        snapshot = _load_module("snapshot_goldens", ROOT / "tools" / "snapshot_goldens.py")
        import misata

        with snapshot.fixed_clock():
            return misata.generate(sentence, rows=snapshot.ROWS, seed=seed)
    return run


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _tables_of(result: object) -> dict:
    """The DataFrames a ``build()`` returned, keyed by name or position.

    A build that returns plain data instead (a JSON bundle) is fingerprinted
    as one table holding its canonical JSON.
    """
    import pandas as pd

    def frames(value: object) -> dict | None:
        if isinstance(value, dict) and value and all(isinstance(v, pd.DataFrame) for v in value.values()):
            return value
        return None

    if (found := frames(result)) is not None:
        return found
    if isinstance(result, tuple):
        for item in result:
            if (found := frames(item)) is not None:
                return found
        positional = {f"frame_{i}": item for i, item in enumerate(result) if isinstance(item, pd.DataFrame)}
        if positional:
            return positional
    return {"json": pd.DataFrame({"json": [json.dumps(result, sort_keys=True, default=str)]})}


def _python_example(path: Path) -> Callable[[], dict]:
    def run() -> dict:
        if str(path.parent) not in sys.path:
            sys.path.insert(0, str(path.parent))
        module = _load_module(f"_example_{path.stem}", path)
        return _tables_of(module.build())
    return run


def _builds_tables(path: Path) -> bool:
    """True for an example module that defines a top-level ``build()``."""
    return "\ndef build(" in path.read_text(encoding="utf-8")


def _discover() -> tuple[list[Spec], list[str]]:
    """Every spec to fingerprint, and the YAML files skipped as not specs."""
    import misata
    from benchmarks import golden

    specs: list[Spec] = [(f"golden/{name}", fn) for name, fn in golden.CASES.items()]
    for suite in SUITES:
        module = __import__(f"benchmarks.{suite}", fromlist=["build_schema"])
        specs.append((f"suite/{suite}",
                      lambda m=module: misata.generate_from_schema(m.build_schema())))
    snapshot = _load_module("snapshot_goldens", ROOT / "tools" / "snapshot_goldens.py")
    specs += [(f"template/{domain}/seed{seed}", _template_spec(sentence, seed))
              for domain, sentence in snapshot.SENTENCES.items() for seed in snapshot.SEEDS]
    skipped: list[str] = []
    examples = ROOT / "examples"
    for path in sorted([*examples.rglob("*.yaml"), *examples.rglob("*.yml")]):
        rel = path.relative_to(ROOT).as_posix()
        if _is_misata_spec(path):
            specs.append((f"example/{rel}", _yaml_spec(path)))
        else:
            skipped.append(rel)
    for path in sorted(examples.glob("*.py")):
        if _builds_tables(path):
            specs.append((f"example/{path.relative_to(ROOT).as_posix()}", _python_example(path)))
    return specs, skipped


def _fingerprint_one(fn: Callable[[], dict]) -> dict[str, object]:
    import misata

    started = time.perf_counter()
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            fp = misata.fingerprint(fn())["__all__"]
        return {"fp": fp, "secs": round(time.perf_counter() - started, 1)}
    except Exception as exc:  # noqa: BLE001 - a spec that cannot generate is reported, not fatal
        message = (str(exc).strip().splitlines() or [""])[0]
        return {"error": f"{type(exc).__name__}: {message}"[:200],
                "secs": round(time.perf_counter() - started, 1)}


def emit() -> int:
    """Fingerprint every spec with the importable ``misata`` and print JSON.

    ``misata`` is imported first, from ``PYTHONPATH`` (the tree under test);
    this checkout then goes to the front of the path, so ``benchmarks`` and
    the examples come from it whichever tree supplies the library.
    """
    import misata

    sys.path.insert(0, str(ROOT))
    import benchmarks

    # Generation chatter goes to stderr so stdout carries only the JSON.
    real_stdout = sys.stdout
    sys.stdout = sys.stderr
    try:
        specs, skipped = _discover()
        results = {name: _fingerprint_one(fn) for name, fn in specs}
    finally:
        sys.stdout = real_stdout
    json.dump({"library": str(Path(misata.__file__).resolve().parent),
               "specs": str(Path(benchmarks.__file__).resolve().parent),
               "results": results, "skipped": skipped}, sys.stdout)
    return 0


# --- driver: one subprocess per tree, then the comparison ---

def _run_tree(tree: Path) -> dict:
    env = dict(os.environ, PYTHONPATH=str(tree), PYTHONHASHSEED="0")
    proc = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--emit"],
                          env=env, capture_output=True, text=True, cwd=str(tree), check=False)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip().splitlines()[-1] if proc.stderr.strip()
                           else f"exit {proc.returncode}")
    payload = json.loads(proc.stdout)
    if Path(payload["library"]).parent.resolve() != tree.resolve():
        raise RuntimeError(f"imported misata from {payload['library']}, not {tree}")
    if Path(payload["specs"]).parent.resolve() != ROOT:
        raise RuntimeError(f"imported the specs from {payload['specs']}, not {ROOT}")
    return payload


@contextlib.contextmanager
def _base_tree(ref: str) -> Iterator[Path]:
    """A detached worktree of ``ref``, removed on exit."""
    parent = tempfile.mkdtemp(prefix="misata-base-")
    tree = Path(parent) / "tree"
    try:
        subprocess.run(["git", "-C", str(ROOT), "worktree", "add", "--detach", str(tree), ref],
                       check=True, capture_output=True, text=True)
    except BaseException:
        shutil.rmtree(parent, ignore_errors=True)
        raise
    try:
        yield tree
    finally:
        subprocess.run(["git", "-C", str(ROOT), "worktree", "remove", "--force", str(tree)],
                       capture_output=True, text=True, check=False)
        with contextlib.suppress(OSError):
            os.rmdir(parent)


def _classify(base: dict, head: dict) -> tuple[str, str]:
    """(status, detail) for one spec; status is changed, error or unchanged."""
    errors = [f"error on {side}: {res['error']}"
              for side, res in (("base", base), ("branch", head)) if "error" in res]
    if errors:
        return "error", "; ".join(errors)
    slow = max(base["secs"], head["secs"])
    note = f" (slow: {slow:.0f}s)" if slow > SLOW_SECONDS else ""
    if base["fp"] != head["fp"]:
        return "changed", f"`{base['fp'][:12]}` -> `{head['fp'][:12]}`{note}"
    return "unchanged", note.strip()


def render(ref: str, base: dict, head: dict) -> str:
    rows = {"changed": [], "error": [], "unchanged": []}
    for name in head["results"]:
        status, detail = _classify(base["results"][name], head["results"][name])
        rows[status].append(f"- `{name}`" + (f": {detail}" if detail else ""))
    total = sum(len(v) for v in rows.values())
    summary = (f"{total} specs checked: {len(rows['changed'])} changed, "
               f"{len(rows['error'])} errored, {len(rows['unchanged'])} unchanged.")
    lines = [f"# Output changes against `{ref}`", "", summary, ""]
    for title, key in (("Changed", "changed"), ("Errors", "error"), ("Unchanged", "unchanged")):
        if rows[key]:
            lines += [f"## {title}", *rows[key], ""]
    if head["skipped"]:
        lines += ["## Skipped (YAML that is not a Misata spec)",
                  *[f"- `{p}`" for p in head["skipped"]], ""]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--base", default="origin/main", help="git revision to compare against")
    ap.add_argument("--emit", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if args.emit:
        return emit()
    try:
        with _base_tree(args.base) as tree:
            base = _run_tree(tree)
        head = _run_tree(ROOT)
        print(render(args.base, base, head))
    except Exception as exc:  # noqa: BLE001 - the contract is to report and exit 0
        detail = str(getattr(exc, "stderr", None) or exc).strip().splitlines()
        print(f"output_diff failed: {type(exc).__name__}: {detail[-1] if detail else ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
