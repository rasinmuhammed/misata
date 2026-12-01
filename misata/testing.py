"""
Pytest integration for Misata.

The pytest plugin (``misata_pytest``, registered when misata is installed)
is the way to get data in tests: ``@pytest.mark.misata(...)`` with the
``misata_tables``, ``misata_sqlite``, ``misata_duckdb``, ``misata_db`` and
``misata_snapshot`` fixtures. The factories here, ``misata_fixture`` and
``misata_schema_fixture``, are deprecated wrappers over the same code, kept
for suites written against them.

Built-in fixtures (import directly)::

    from misata.testing import misata_generate, misata_parse

    def test_parsing(misata_parse):
        schema = misata_parse("A fintech with 1k customers")
        assert schema.domain == "fintech"
"""

import warnings
from typing import Any, Callable, Dict, Optional, Set, cast

try:
    import pytest
    _PYTEST_AVAILABLE = True
except ImportError:
    _PYTEST_AVAILABLE = False

#: Deprecated factories already warned about in this process.
_WARNED: Set[str] = set()


def _deprecated(name: str, replacement: str) -> None:
    """Warn once per process that ``name`` is deprecated in favour of ``replacement``."""
    if name in _WARNED:
        return
    from misata.errors import MisataDeprecationWarning

    warnings.warn(f"misata.testing.{name} is deprecated; {replacement}",
                  MisataDeprecationWarning, stacklevel=3)
    _WARNED.add(name)


def _require_pytest() -> None:
    if not _PYTEST_AVAILABLE:
        raise ImportError(
            "pytest is required to use misata.testing. "
            "Install it with: pip install pytest"
        )


def misata_fixture(
    story: str,
    rows: int = 1000,
    seed: int = 42,
    smart_correlations: bool = False,
    min_quality_score: Optional[float] = None,
    max_retries: int = 3,
) -> Callable:
    """Create a pytest fixture that generates Misata synthetic tables.

    Deprecated: mark the test with ``@pytest.mark.misata(story=..., rows=...,
    seed=...)`` and use the ``misata_tables`` fixture, which the plugin
    registers in every suite. This factory builds its tables through the same
    plugin code, shared once per process; ``smart_correlations`` and
    ``min_quality_score`` generate separately, as before.

    Args:
        story:             Plain-English description of the dataset.
        rows:              Row count for the primary table (default 1000).
        seed:              Random seed for reproducibility (default 42).
        smart_correlations: Auto-infer Pearson correlations between related
                           numeric columns (default False).
        min_quality_score: Retry generation until FidelityChecker score meets
                           this threshold (0-100). None = no retry (default).
        max_retries:       Maximum retry attempts if min_quality_score is set.

    Returns:
        A pytest fixture function; assign it to a module-level variable.
    """
    _require_pytest()
    _deprecated("misata_fixture", "mark the test with @pytest.mark.misata(story=..., rows=..., "
                                  "seed=...) and use the misata_tables fixture")

    @pytest.fixture(name=None, scope="function")
    def _fixture() -> Dict[str, Any]:
        if smart_correlations or min_quality_score is not None:
            import misata
            return misata.generate(story, rows=rows, seed=seed,
                                   smart_correlations=smart_correlations,
                                   min_quality_score=min_quality_score,
                                   max_retries=max_retries)
        from misata_pytest._data import generated

        _, tables = generated({"story": story, "rows": rows, "seed": seed})
        return {name: df.copy() for name, df in tables.items()}

    return cast(Callable[..., Any], _fixture)


def misata_schema_fixture(
    story: str,
    rows: int = 1000,
) -> Callable:
    """Create a pytest fixture that returns a SchemaConfig (no data generated).

    Deprecated: use the ``misata_parse`` fixture (``misata_parse(story,
    rows=...)``). The schema is built by the plugin's own story reader.
    """
    _require_pytest()
    _deprecated("misata_schema_fixture", "use the misata_parse fixture: "
                                         "misata_parse(story, rows=...)")

    @pytest.fixture(name=None, scope="function")
    def _fixture() -> Any:
        from misata_pytest._data import schema_for

        return schema_for({"story": story, "rows": rows})

    return cast(Callable[..., Any], _fixture)


if _PYTEST_AVAILABLE:
    @pytest.fixture
    def misata_generate():
        """Pytest fixture providing a pre-configured ``misata.generate`` callable.

        Use when you want to generate different datasets within the same test
        without declaring a separate fixture per dataset.

        Example::

            def test_multi_domain(misata_generate):
                saas = misata_generate("A SaaS company", rows=100, seed=1)
                fintech = misata_generate("A fintech company", rows=100, seed=2)
                assert "users" in saas
                assert "customers" in fintech
        """
        import misata
        return misata.generate

    @pytest.fixture
    def misata_parse():
        """Pytest fixture providing ``misata.parse`` for schema inspection tests.

        Example::

            def test_saas_domain(misata_parse):
                schema = misata_parse("A SaaS company with 5k users")
                assert schema.domain == "saas"
                assert any(t.name == "users" for t in schema.tables)
        """
        import misata
        return misata.parse

    @pytest.fixture
    def misata_preview():
        """Pytest fixture providing ``misata.experimental.preview`` for DetectionReport tests.

        Example::

            def test_fintech_detection(misata_preview):
                report = misata_preview("A fintech with fraud detection")
                assert report.domain == "fintech"
                assert report.domain_confidence in ("high", "low")
        """
        from misata.experimental import preview
        return preview
