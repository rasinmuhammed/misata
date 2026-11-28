"""List the specs whose generated output differs from another revision.

Every spec Misata ships is generated and fingerprinted twice: once with the
library as it stands in this checkout and once with the library at a base
revision, checked out into a temporary worktree. A spec is "changed" when
``misata.fingerprint(tables)["__all__"]`` differs between the two.

The specs are the golden cases (``benchmarks/golden.py``), the conformance
suites (gauntlet, warren, ledger, borough) and every Misata YAML spec under
``examples/``. Spec definitions always come from this checkout; only the
library code under test differs, so a difference is attributable to the
library and never to an edited spec.

    python tools/output_diff.py --base origin/main

The output is a Markdown list, changed specs first. The exit status is 0
whatever the result.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import subprocess
import sys
import tempfile
import time
import warnings
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Tuple

ROOT = Path(__file__).resolve().parent.parent
SLOW_SECONDS = 60.0
SUITES = ("gauntlet", "warren", "ledger", "borough")

Spec = Tuple[str, Callable[[], Dict]]


# --- runner: executed once per tree, with that tree's library on the path ---

def _yaml_spec(path: Path) -> Callable[[], Dict]:
    def run() -> Dict:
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


def _discover() -> Tuple[List[Spec], List[str]]:
    """Every spec to fingerprint, and the YAML files skipped as not specs."""
    import misata
    from benchmarks import golden

    specs: List[Spec] = [(f"golden/{name}", fn) for name, fn in golden.CASES.items()]
    for suite in SUITES:
        module = __import__(f"benchmarks.{suite}", fromlist=["build_schema"])
        specs.append((f"suite/{suite}",
                      lambda m=module: misata.generate_from_schema(m.build_schema())))
    skipped: List[str] = []
    examples = ROOT / "examples"
    for path in sorted([*examples.rglob("*.yaml"), *examples.rglob("*.yml")]):
        rel = path.relative_to(ROOT).as_posix()
        if _is_misata_spec(path):
            specs.append((f"example/{rel}", _yaml_spec(path)))
        else:
            skipped.append(rel)
    return specs, skipped


def _fingerprint_one(fn: Callable[[], Dict]) -> Dict[str, object]:
    import misata

    started = time.perf_counter()
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            fp = misata.fingerprint(fn())["__all__"]
        return {"fp": fp, "secs": round(time.perf_counter() - started, 1)}
    except Exception as exc:  # a spec that cannot generate is reported, not fatal
        message = (str(exc).strip().splitlines() or [""])[0]
        return {"error": f"{type(exc).__name__}: {message}"[:200],
                "secs": round(time.perf_counter() - started, 1)}


def emit() -> int:
    """Fingerprint every spec with the importable ``misata`` and print JSON."""
    os.environ.setdefault("PYTHONHASHSEED", "0")
    # The repo root supplies benchmarks/ only; appended so ``misata`` still
    # resolves from PYTHONPATH when a different tree is under test.
    sys.path.append(str(ROOT))
    import misata

    # Generation chatter goes to stderr so stdout carries only the JSON.
    real_stdout = sys.stdout
    sys.stdout = sys.stderr
    try:
        specs, skipped = _discover()
        results = {name: _fingerprint_one(fn) for name, fn in specs}
    finally:
        sys.stdout = real_stdout
    json.dump({"library": str(Path(misata.__file__).resolve().parent),
               "results": results, "skipped": skipped}, sys.stdout)
    return 0


# --- driver: one subprocess per tree, then the comparison ---

def _run_tree(tree: Path) -> Dict:
    env = dict(os.environ, PYTHONPATH=str(tree), PYTHONHASHSEED="0")
    proc = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--emit"],
                          env=env, capture_output=True, text=True, cwd=str(tree))
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip().splitlines()[-1] if proc.stderr.strip()
                           else f"exit {proc.returncode}")
    payload = json.loads(proc.stdout)
    if Path(payload["library"]).parent.resolve() != tree.resolve():
        raise RuntimeError(f"imported misata from {payload['library']}, not {tree}")
    return payload


@contextlib.contextmanager
def _base_tree(ref: str) -> Iterator[Path]:
    """A detached worktree of ``ref``, removed on exit."""
    parent = tempfile.mkdtemp(prefix="misata-base-")
    tree = Path(parent) / "tree"
    subprocess.run(["git", "-C", str(ROOT), "worktree", "add", "--detach", str(tree), ref],
                   check=True, capture_output=True, text=True)
    try:
        yield tree
    finally:
        subprocess.run(["git", "-C", str(ROOT), "worktree", "remove", "--force", str(tree)],
                       capture_output=True, text=True)
        with contextlib.suppress(OSError):
            os.rmdir(parent)


def _classify(name: str, base: Dict, head: Dict) -> Tuple[str, str]:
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


def render(ref: str, base: Dict, head: Dict) -> str:
    rows = {"changed": [], "error": [], "unchanged": []}
    for name in head["results"]:
        status, detail = _classify(name, base["results"][name], head["results"][name])
        rows[status].append(f"- `{name}`" + (f": {detail}" if detail else ""))
    total = sum(len(v) for v in rows.values())
    lines = [f"# Output changes against `{ref}`", "",
             f"{total} specs checked: {len(rows['changed'])} changed, "
             f"{len(rows['error'])} errored, {len(rows['unchanged'])} unchanged.", ""]
    for title, key in (("Changed", "changed"), ("Errors", "error"), ("Unchanged", "unchanged")):
        if rows[key]:
            lines += [f"## {title}", *rows[key], ""]
    if head["skipped"]:
        lines += ["## Skipped (YAML that is not a Misata spec)",
                  *[f"- `{p}`" for p in head["skipped"]], ""]
    return "\n".join(lines)


def main(argv: List[str] | None = None) -> int:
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
    except (RuntimeError, subprocess.CalledProcessError, json.JSONDecodeError) as exc:
        detail = getattr(exc, "stderr", None) or exc
        print(f"output_diff failed: {str(detail).strip().splitlines()[-1]}")
        return 0
    print(render(args.base, base, head))
    return 0


if __name__ == "__main__":
    sys.exit(main())
