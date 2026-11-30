"""Documented entry points whose signatures may still change.

Everything here works and is tested; what is not settled is the shape of the
call. A minor release may rename a parameter or change a return type here,
with a note in the changelog, while ``misata.__all__`` stays fixed::

    import misata.experimental as mx

    twin = mx.mimic("orders.csv", seed=42)
    result = mx.solve(schema, runner, targets)

Names are imported the first time they are read, so importing this module
costs no more than ``import misata``.
"""

import importlib
from typing import Any, List

from misata._tiers import EXPERIMENTAL

__all__ = sorted(EXPERIMENTAL)


def __getattr__(name: str) -> Any:
    """Import an experimental name the first time it is read."""
    target = EXPERIMENTAL.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module, attribute = target
    value = getattr(importlib.import_module(module), attribute)
    globals()[name] = value
    return value


def __dir__() -> List[str]:
    return sorted(set(globals()) | set(__all__))
