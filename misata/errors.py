"""Every exception and warning Misata raises, in one hierarchy.

``MisataError`` is the base of every error and ``MisataWarning`` the base of
every warning, so one ``except`` clause or one warning filter covers the
library. The module depends on the standard library only, which keeps it
cheap to import from anywhere, including code that never generates data.
Former homes (``misata.exceptions``, ``misata.validation``,
``misata.feasibility``, ``misata.attestation``, ``misata.publish``) re-export
the same class objects.
"""

from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence, Tuple, Union

if TYPE_CHECKING:
    from misata.feasibility import Conflict
    from misata.interpretation import Interpretation

__all__ = [
    "MisataError",
    "MisataWarning",
    "MisataDeprecationWarning",
    "ConformanceWarning",
    "MisataInterpretationWarning",
    "MisataInterpretationError",
    "SchemaError",
    "SchemaValidationError",
    "InfeasibleSchema",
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
    "AttestationError",
    "PublishRefused",
]


class MisataError(Exception):
    """Base exception for all Misata errors."""

    def __init__(self, message: str, details: Optional[Dict[str, Any]] = None):
        self.message = message
        self.details = details or {}
        super().__init__(self.message)

    def __str__(self) -> str:
        if self.details:
            return f"{self.message} | Details: {self.details}"
        return self.message


class MisataWarning(UserWarning):
    """Base category for every warning Misata emits.

    On its own it marks advice that leaves every declaration intact: a
    provider retry, an inferred relationship that was dropped, an optional
    dependency that is missing. ``warnings.simplefilter("error",
    misata.MisataWarning)`` turns all of them into exceptions.
    """


class MisataDeprecationWarning(DeprecationWarning, MisataWarning):
    """A name or option still works but has moved or will be removed.

    The message names the replacement. Being a ``DeprecationWarning``, it is
    shown by default only when triggered from ``__main__`` and under test
    runners; being a ``MisataWarning``, a filter on Misata's warnings covers it.
    """


class ConformanceWarning(MisataWarning):
    """Part of what was declared will not hold exactly as written.

    The declaration was skipped, met only partly, or met at a cost to another
    one: a period total that needs more rows than ``max_transactions_per_period``
    allows keeps its total and changes the row size; a share that cannot fit a
    column's bounds holds and pushes rows past them. The message names the
    declaration and what happened to it.
    ``warnings.simplefilter("error", misata.ConformanceWarning)`` is the
    setting for CI that should only fail on these.
    """


class MisataInterpretationWarning(MisataWarning):
    """A claim in a plain-English sentence was not honoured.

    Emitted for phrases the sentence parser recognised but could not apply, or
    could not map to any table or column. It is a sibling of
    ``ConformanceWarning``, so a filter on either one leaves the other alone.
    The message locates each phrase in the sentence;
    the full report is on ``SentenceResult.report``.
    """


class MisataInterpretationError(MisataError):
    """A sentence contains claims that were not honoured and strict mode is on.

    ``interpretation`` holds the complete report. ``str(error)`` locates every
    not-honoured claim in the sentence and gives the reason for each.
    """

    def __init__(self, interpretation: "Interpretation"):
        self.interpretation = interpretation
        blocks = [
            f"{interpretation.located(claim)}\n  {claim.reason or claim.kind}"
            for claim in interpretation.not_honored
        ]
        super().__init__("\n\n".join(blocks))

    def __reduce__(self) -> Tuple[Any, ...]:
        return (type(self), (self.interpretation,))


# ============ Schema Errors ============

class SchemaError(MisataError):
    """Base class for schema-related errors."""
    pass


class SchemaValidationError(SchemaError):
    """A schema fails Misata's checks and cannot be generated as written.

    A malformed field (a negative ``std``, ``min`` above ``max``) is rejected
    earlier, by ``SchemaConfig``'s own model validation, as a pydantic
    ``ValidationError``.

    Takes either one ``message`` (optionally located by ``field``, with the
    offending ``value`` and a ``suggestion``) or a list of ``issues`` found
    together, so every problem is reported at once rather than one run at a
    time. ``.issues`` is always the list of problems: the given list, or the
    one message.
    """

    def __init__(
        self,
        message: Union[str, Sequence[str], None] = None,
        field: Optional[str] = None,
        value: Optional[Any] = None,
        suggestion: Optional[str] = None,
        *,
        issues: Optional[Sequence[str]] = None,
    ):
        if issues is not None and message is not None:
            raise TypeError("pass either message or issues, not both")
        if message is None and issues is None:
            raise TypeError("SchemaValidationError needs a message or a list of issues")
        if issues is None and not isinstance(message, str):
            issues, message = message, None
        if issues is not None:
            self.issues: List[str] = list(issues)
            bullets = "\n".join(f"  • {issue}" for issue in self.issues)
            message = f"Schema has {len(self.issues)} issue(s):\n{bullets}"
        else:
            self.issues = [str(message)]
        self.field = field
        self.value = value
        self.suggestion = suggestion
        details: Dict[str, Any] = {}
        if field:
            details["field"] = field
        if value is not None:
            details["value"] = str(value)[:100]
        if suggestion:
            details["suggestion"] = suggestion
        super().__init__(str(message), details)

    def __str__(self) -> str:
        msg = self.message
        if self.field:
            msg = f"[{self.field}] {msg}"
        if self.suggestion:
            msg += f"\n  → Suggestion: {self.suggestion}"
        return msg


class InfeasibleSchema(SchemaValidationError):
    """Raised when declarations cannot all hold at once.

    Subclasses :class:`SchemaValidationError`, so callers already catching
    schema problems keep working. ``.conflicts`` carries every conflict found,
    not only the first, and ``.issues`` holds each one rendered as text.
    """

    def __init__(self, conflicts: List["Conflict"], *, headline: Optional[str] = None):
        """``headline`` replaces the opening line, which by default counts the clashing declarations."""
        self.conflicts = conflicts
        n = len(conflicts)
        body = "\n".join(f"  {i}. {c}" for i, c in enumerate(conflicts, 1))
        if headline is None:
            headline = f"{n} declaration{'s' if n != 1 else ''} cannot be satisfied together"
        super().__init__(f"{headline}:\n{body}")
        self.issues = [str(c) for c in conflicts]

    def __str__(self) -> str:
        return self.message


class SchemaParseError(SchemaError):
    """Raised when schema parsing fails (YAML, JSON, etc.)."""

    def __init__(self, message: str, source: Optional[str] = None, line: Optional[int] = None):
        self.source = source
        self.line = line
        details: Dict[str, Any] = {}
        if source:
            details["source"] = source
        if line:
            details["line"] = line
        super().__init__(message, details)


class RelationshipError(SchemaError):
    """Raised when relationship definition is invalid."""

    def __init__(
        self,
        message: str,
        parent_table: Optional[str] = None,
        child_table: Optional[str] = None,
    ):
        self.parent_table = parent_table
        self.child_table = child_table
        details: Dict[str, Any] = {}
        if parent_table:
            details["parent_table"] = parent_table
        if child_table:
            details["child_table"] = child_table
        super().__init__(message, details)


# ============ Generation Errors ============

class GenerationError(MisataError):
    """Base class for data generation errors."""
    pass


class ColumnGenerationError(GenerationError):
    """Raised when column generation fails."""

    def __init__(
        self,
        message: str,
        table: Optional[str] = None,
        column: Optional[str] = None,
        column_type: Optional[str] = None,
        suggestion: Optional[str] = None,
    ):
        self.table = table
        self.column = column
        self.column_type = column_type
        self.suggestion = suggestion
        details: Dict[str, Any] = {}
        if table:
            details["table"] = table
        if column:
            details["column"] = column
        if column_type:
            details["column_type"] = column_type
        super().__init__(message, details)

    def __str__(self) -> str:
        location = ""
        if self.table and self.column:
            location = f"[{self.table}.{self.column}] "
        elif self.table:
            location = f"[{self.table}] "
        msg = f"{location}{self.message}"
        if self.suggestion:
            msg += f"\n  → Suggestion: {self.suggestion}"
        return msg


class ConstraintError(GenerationError):
    """Raised when constraint application fails."""

    def __init__(
        self,
        message: str,
        constraint_type: Optional[str] = None,
        affected_columns: Optional[List[str]] = None,
    ):
        self.constraint_type = constraint_type
        self.affected_columns = affected_columns or []
        details: Dict[str, Any] = {}
        if constraint_type:
            details["constraint_type"] = constraint_type
        if affected_columns:
            details["affected_columns"] = affected_columns
        super().__init__(message, details)


class CircularDependencyError(GenerationError):
    """Raised when circular dependencies are detected in table relationships."""

    def __init__(self, message: str, tables: Optional[List[str]] = None):
        self.tables = tables or []
        details = {"tables": tables} if tables else {}
        super().__init__(message, details)


class ReferentialIntegrityError(GenerationError):
    """Raised when foreign key references cannot be satisfied."""

    def __init__(
        self,
        message: str,
        parent_table: Optional[str] = None,
        child_table: Optional[str] = None,
        missing_ids: Optional[int] = None,
    ):
        self.parent_table = parent_table
        self.child_table = child_table
        self.missing_ids = missing_ids
        details: Dict[str, Any] = {}
        if parent_table:
            details["parent_table"] = parent_table
        if child_table:
            details["child_table"] = child_table
        if missing_ids:
            details["missing_ids"] = missing_ids
        super().__init__(message, details)


# ============ LLM Errors ============

class LLMError(MisataError):
    """Base class for LLM-related errors."""
    pass


class LLMConnectionError(LLMError):
    """Raised when LLM API connection fails."""

    def __init__(self, message: str, provider: Optional[str] = None):
        self.provider = provider
        details = {"provider": provider} if provider else {}
        super().__init__(message, details)


class LLMParseError(LLMError):
    """Raised when LLM response cannot be parsed."""

    def __init__(self, message: str, raw_response: Optional[str] = None):
        self.raw_response = raw_response[:500] if raw_response else None
        details: Dict[str, Any] = {}
        if self.raw_response:
            details["raw_response_preview"] = self.raw_response
        super().__init__(message, details)


class LLMQuotaError(LLMError):
    """Raised when LLM API quota is exceeded."""

    def __init__(self, message: str, provider: Optional[str] = None, retry_after: Optional[int] = None):
        self.provider = provider
        self.retry_after = retry_after
        details: Dict[str, Any] = {}
        if provider:
            details["provider"] = provider
        if retry_after:
            details["retry_after_seconds"] = retry_after
        super().__init__(message, details)


# ============ Configuration Errors ============

class ConfigurationError(MisataError):
    """Raised when configuration is invalid."""
    pass


class MissingAPIKeyError(ConfigurationError):
    """Raised when required API key is missing."""

    def __init__(self, provider: str, env_var: str):
        self.provider = provider
        self.env_var = env_var
        message = f"API key for {provider} not found"
        suggestion = f"Set {env_var} environment variable or pass api_key parameter"
        details = {"provider": provider, "env_var": env_var, "suggestion": suggestion}
        super().__init__(message, details)


# ============ Export Errors ============

class ExportError(MisataError):
    """Base class for export-related errors."""
    pass


class FileWriteError(ExportError):
    """Raised when file writing fails."""

    def __init__(self, message: str, path: Optional[str] = None):
        self.path = path
        details = {"path": path} if path else {}
        super().__init__(message, details)


class InvalidOutputFormatError(ExportError):
    """Raised when export format is not supported."""

    def __init__(self, format: str, supported_formats: Optional[List[str]] = None):
        self.format = format
        self.supported_formats = supported_formats or ["csv", "parquet", "json"]
        message = f"Unsupported export format: {format}"
        details = {
            "format": format,
            "supported_formats": self.supported_formats,
        }
        super().__init__(message, details)


# ============ Verification and Publishing Errors ============

class AttestationError(MisataError):
    """The dataset cannot be attested: missing tables or nothing to check."""


class PublishRefused(MisataError):
    """The directory cannot be published as it stands.

    ``verification_failed`` is True when the data does not hold what its
    attestation says; False when something is missing or must be confirmed.
    """

    def __init__(self, message: str, *, verification_failed: bool = False):
        super().__init__(message)
        self.verification_failed = verification_failed
