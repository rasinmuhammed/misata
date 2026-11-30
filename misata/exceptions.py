"""Misata's exception classes under their original import path, and ``warn``.

The classes are defined in :mod:`misata.errors`; this module re-exports the
same objects so ``from misata.exceptions import ...`` keeps working.
``warn`` emits a Misata warning attributed to the caller's own code.
"""

import os
import sys
import warnings
from typing import Type

from misata.errors import (
    MisataError,
    MisataWarning,
    MisataDeprecationWarning,
    ConformanceWarning,
    MisataInterpretationWarning,
    MisataInterpretationError,
    SchemaError,
    SchemaValidationError,
    SchemaParseError,
    RelationshipError,
    GenerationError,
    ColumnGenerationError,
    ConstraintError,
    CircularDependencyError,
    ReferentialIntegrityError,
    LLMError,
    LLMConnectionError,
    LLMParseError,
    LLMQuotaError,
    ConfigurationError,
    MissingAPIKeyError,
    ExportError,
    FileWriteError,
    InvalidOutputFormatError,
)

__all__ = [
    "MisataError",
    "MisataWarning",
    "MisataDeprecationWarning",
    "ConformanceWarning",
    "MisataInterpretationWarning",
    "MisataInterpretationError",
    "SchemaError",
    "SchemaValidationError",
    "SchemaParseError",
    "RelationshipError",
    "GenerationError",
    "ColumnGenerationError",
    "ConstraintError",
    "CircularDependencyError",
    "ReferentialIntegrityError",
    "LLMError",
    "LLMConnectionError",
    "LLMParseError",
    "LLMQuotaError",
    "ConfigurationError",
    "MissingAPIKeyError",
    "ExportError",
    "FileWriteError",
    "InvalidOutputFormatError",
    "warn",
]

_PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__)) + os.sep


def warn(message: str, category: Type[MisataWarning] = MisataWarning) -> None:
    """Emit a Misata warning attributed to the first frame outside the package.

    Generation runs several layers deep, so a fixed ``stacklevel`` would name
    an engine module. Walking out of the package names the user's own call to
    ``generate`` or ``generate_from_schema`` instead, which is the line a
    warning filter or a traceback should point at.
    """
    level = 2
    frame = sys._getframe(1)
    while frame.f_back is not None and frame.f_code.co_filename.startswith(_PACKAGE_DIR):
        frame = frame.f_back
        level += 1
    warnings.warn(message, category, stacklevel=level)
