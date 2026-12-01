"""
Base generator interface and factory for Misata.

Provides abstract base class for all generators and a factory
pattern for creating generators based on column type.
"""

from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional, Type

import numpy as np

from misata.exceptions import ColumnGenerationError


class BaseGenerator(ABC):
    """Abstract base class for all data generators.

    Each instance owns its own ``np.random.Generator`` so that concurrent
    callers (threads, Spark executors) cannot corrupt each other's RNG state.
    """

    def __init__(self, seed: Optional[int] = None) -> None:
        self._rng = np.random.default_rng(seed)

    @abstractmethod
    def generate(self, size: int, params: Dict[str, Any]) -> np.ndarray:
        """Generate an array of values.
        
        Args:
            size: Number of values to generate
            params: Distribution parameters specific to this generator
            
        Returns:
            numpy array of generated values
            
        Raises:
            ColumnGenerationError: If generation fails
        """
        pass
    
    def validate_params(self, params: Dict[str, Any]) -> None:
        """Validate parameters before generation.
        
        Override this method to add custom validation.
        
        Args:
            params: Parameters to validate
            
        Raises:
            ColumnGenerationError: If validation fails
        """
        pass
    
    def inject_nulls(
        self, 
        values: np.ndarray, 
        null_rate: float = 0.0,
        rng: Optional[np.random.Generator] = None
    ) -> np.ndarray:
        """Inject null values into generated data.
        
        Args:
            values: Generated values array
            null_rate: Fraction of values to make null (0.0 to 1.0)
            rng: Random number generator for reproducibility
            
        Returns:
            Array with nulls injected (converted to object dtype if needed)
        """
        if null_rate <= 0:
            return values
        
        if rng is None:
            rng = self._rng
            
        mask = rng.random(len(values)) < null_rate
        
        # Convert to object dtype to support None values
        result = values.astype(object)
        result[mask] = None
        
        return result
    
    def inject_outliers(
        self,
        values: np.ndarray,
        outlier_rate: float = 0.0,
        multiplier: float = 3.0,
        rng: Optional[np.random.Generator] = None
    ) -> np.ndarray:
        """Inject outlier values into numeric data.
        
        Args:
            values: Generated numeric values
            outlier_rate: Fraction of values to make outliers (0.0 to 1.0)
            multiplier: How many std devs to offset outliers
            rng: Random number generator for reproducibility
            
        Returns:
            Array with outliers injected
        """
        if outlier_rate <= 0 or not np.issubdtype(values.dtype, np.number):
            return values
            
        if rng is None:
            rng = self._rng
            
        mask = rng.random(len(values)) < outlier_rate
        n_outliers = mask.sum()
        
        if n_outliers == 0:
            return values
            
        mean = np.mean(values)
        std = np.std(values)
        
        if std == 0:
            std = 1.0  # Avoid division by zero
        
        # Generate outliers at mean ± multiplier * std
        outlier_values = mean + rng.choice([-1, 1], n_outliers) * multiplier * std
        
        result = values.copy()
        result[mask] = outlier_values
        
        return result
    
    def post_process(
        self,
        values: np.ndarray,
        params: Dict[str, Any],
        rng: Optional[np.random.Generator] = None
    ) -> np.ndarray:
        """Apply post-processing: nulls, outliers, etc.
        
        Args:
            values: Generated values
            params: Parameters including null_rate, outlier_rate
            rng: Random number generator
            
        Returns:
            Post-processed values
        """
        null_rate = params.get("null_rate", 0.0)
        outlier_rate = params.get("outlier_rate", 0.0)
        
        # Apply outliers first (on numeric data)
        if outlier_rate > 0:
            values = self.inject_outliers(values, outlier_rate, rng=rng)
        
        # Apply nulls last
        if null_rate > 0:
            values = self.inject_nulls(values, null_rate, rng=rng)
        
        return values


class IntegerGenerator(BaseGenerator):
    """Generator for integer values with various distributions."""
    
    def generate(self, size: int, params: Dict[str, Any]) -> np.ndarray:
        distribution = params.get("distribution", "uniform")
        
        if distribution == "sequence":
            start = params.get("start", 1)
            return np.arange(start, start + size)
        
        elif distribution == "uniform":
            min_val = params.get("min", 0)
            max_val = params.get("max", 100)
            return self._rng.integers(min_val, max_val + 1, size)

        elif distribution == "normal":
            mean = params.get("mean", 50)
            std = params.get("std", 10)
            return np.clip(self._rng.normal(mean, std, size).astype(int), 0, None)

        elif distribution == "poisson":
            lam = params.get("lambda", 5)
            return self._rng.poisson(lam, size)

        elif distribution == "binomial":
            n = params.get("n", 10)
            p = params.get("p", 0.5)
            return self._rng.binomial(n, p, size)
        
        else:
            raise ColumnGenerationError(
                f"Unknown integer distribution: {distribution}",
                column_type="int",
                suggestion="Use 'uniform', 'normal', 'poisson', 'binomial', or 'sequence'"
            )


class FloatGenerator(BaseGenerator):
    """Generator for floating-point values with various distributions."""
    
    def generate(self, size: int, params: Dict[str, Any]) -> np.ndarray:
        distribution = params.get("distribution", "uniform")
        decimals = params.get("decimals", 2)
        
        if distribution == "uniform":
            min_val = params.get("min", 0.0)
            max_val = params.get("max", 100.0)
            values = self._rng.uniform(min_val, max_val, size)

        elif distribution == "normal":
            mean = params.get("mean", 50.0)
            std = params.get("std", 10.0)
            values = self._rng.normal(mean, std, size)

        elif distribution == "exponential":
            scale = params.get("scale", 1.0)
            values = self._rng.exponential(scale, size)

        elif distribution == "lognormal":
            mean = params.get("mean", 0.0)
            sigma = params.get("sigma", 1.0)
            values = self._rng.lognormal(mean, sigma, size)

        elif distribution == "beta":
            a = params.get("a", 2.0)
            b = params.get("b", 5.0)
            min_val = params.get("min", 0.0)
            max_val = params.get("max", 1.0)
            raw = self._rng.beta(a, b, size)
            values = min_val + raw * (max_val - min_val)
        
        else:
            raise ColumnGenerationError(
                f"Unknown float distribution: {distribution}",
                column_type="float",
                suggestion="Use 'uniform', 'normal', 'exponential', 'lognormal', or 'beta'"
            )
        
        return np.round(values, decimals)


class BooleanGenerator(BaseGenerator):
    """Generator for boolean values."""
    
    def generate(self, size: int, params: Dict[str, Any]) -> np.ndarray:
        probability = params.get("probability", 0.5)
        return self._rng.random(size) < probability


class CategoricalGenerator(BaseGenerator):
    """Generator for categorical values with optional weights."""
    
    def generate(self, size: int, params: Dict[str, Any]) -> np.ndarray:
        choices = params.get("choices", [])
        if not choices:
            raise ColumnGenerationError(
                "No choices provided for categorical column",
                column_type="categorical",
                suggestion="Add 'choices' parameter with list of values"
            )
        
        weights = params.get("weights")
        if weights:
            if len(weights) != len(choices):
                raise ColumnGenerationError(
                    f"Weights length ({len(weights)}) doesn't match choices length ({len(choices)})",
                    column_type="categorical",
                    suggestion="Ensure weights and choices have the same length"
                )
            # Normalize weights
            weights = np.array(weights) / sum(weights)
        
        return self._rng.choice(choices, size=size, p=weights)


class DateGenerator(BaseGenerator):
    """Generator for date values."""
    
    def generate(self, size: int, params: Dict[str, Any]) -> np.ndarray:
        import pandas as pd
        
        start = params.get("start", "2020-01-01")
        end = params.get("end", "2024-12-31")
        distribution = params.get("distribution", "uniform")
        
        start_ts = pd.Timestamp(start).value // 10**9
        end_ts = pd.Timestamp(end).value // 10**9
        
        if distribution == "uniform":
            timestamps = self._rng.integers(start_ts, end_ts, size)
        elif distribution == "recent":
            u = self._rng.exponential(0.3, size)
            u = np.clip(u / u.max(), 0, 1)
            timestamps = (start_ts + (end_ts - start_ts) * u).astype(int)
        else:
            timestamps = self._rng.integers(start_ts, end_ts, size)
        
        return pd.to_datetime(timestamps, unit='s').strftime('%Y-%m-%d').values


class TextGenerator(BaseGenerator):
    """Generator for text values using Faker with locale support.

    Pass ``locale="de_DE"`` (or any BCP-47 code in ``LOCALE_PACKS``) to get
    locale-appropriate names, addresses, phone numbers, cities, etc.

    Example::

        gen = TextGenerator(locale="pt_BR")
        gen.generate(5, {"text_type": "name"})
        # → array of Brazilian names from Faker("pt_BR")
    """

    def __init__(self, locale: str = "en_US", seed: Optional[int] = None):
        super().__init__(seed)
        self._locale = locale
        self._faker = self._build_faker(locale)

    @staticmethod
    def _build_faker(locale: str):
        try:
            from misata.locales.registry import LocaleRegistry
            return LocaleRegistry.global_instance().get_faker(locale)
        except ImportError:
            try:
                from faker import Faker
                return Faker(locale)
            except Exception:  # noqa: BLE001 - faker is optional and may reject any locale
                return None

    def set_locale(self, locale: str) -> None:
        """Switch to a different locale (rebuilds Faker if needed)."""
        if locale != self._locale:
            self._locale = locale
            self._faker = self._build_faker(locale)

    # ── locale-aware extras ──────────────────────────────────────────────────

    def _expand_pattern(self, pattern: str) -> str:
        """Expand a simple regex pattern into a random matching string.

        Handles the subset used in locale patterns:
        ``\\d{n}``, ``[A-Z]{n}``, ``[A-Z\\d]{n}``, literal chars, spaces.
        Falls back to a digit string if the pattern is too complex.
        """
        import re as _re
        import string as _string

        result = []
        i = 0
        while i < len(pattern):
            # Escaped shorthand: \d, \w
            if pattern[i] == "\\" and i + 1 < len(pattern):
                ch = pattern[i + 1]
                if ch in ("d", "w"):
                    pool_chars = (
                        _string.digits if ch == "d"
                        else _string.ascii_letters + _string.digits + "_"
                    )
                    i += 2
                    m = _re.match(r"\{(\d+)(?:,(\d+))?\}", pattern[i:])
                    if m:
                        lo = int(m.group(1))
                        hi = int(m.group(2)) if m.group(2) else lo
                        count = int(self._rng.integers(lo, hi + 1))
                        i += len(m.group(0))
                    else:
                        count = 1
                    result.append("".join(self._rng.choice(list(pool_chars), size=count)))
                    continue

            # Character class: [A-Z] [A-Z\d] [\d] etc.
            if pattern[i] == "[":
                end = pattern.index("]", i)
                cls_str = pattern[i + 1:end]
                pool: list = []
                j = 0
                while j < len(cls_str):
                    if cls_str[j] == "\\" and j + 1 < len(cls_str):
                        if cls_str[j + 1] == "d":
                            pool.extend(list(_string.digits))
                        j += 2
                    elif j + 2 < len(cls_str) and cls_str[j + 1] == "-":
                        pool.extend([chr(c) for c in range(ord(cls_str[j]), ord(cls_str[j + 2]) + 1)])
                        j += 3
                    else:
                        pool.append(cls_str[j])
                        j += 1
                i = end + 1
                # Optional quantifier {n} or {n,m}
                m = _re.match(r"\{(\d+)(?:,(\d+))?\}", pattern[i:])
                if m:
                    lo = int(m.group(1))
                    hi = int(m.group(2)) if m.group(2) else lo
                    count = int(self._rng.integers(lo, hi + 1))
                    i += len(m.group(0))
                else:
                    count = 1
                result.append("".join(self._rng.choice(pool, size=count)))
                continue

            # Literal char followed by optional {n}
            ch = pattern[i]
            i += 1
            m = _re.match(r"\{(\d+)(?:,(\d+))?\}", pattern[i:])
            if m:
                lo = int(m.group(1))
                hi = int(m.group(2)) if m.group(2) else lo
                count = int(self._rng.integers(lo, hi + 1))
                i += len(m.group(0))
            else:
                count = 1
            result.append(ch * count)

        return "".join(result)

    def _national_id(self, size: int) -> np.ndarray:
        """Generate national ID strings based on the current locale's pattern."""
        try:
            from misata.locales.registry import LocaleRegistry
            pack = LocaleRegistry.global_instance().get_pack(self._locale)
            pattern = pack.national_id_pattern
        except (ImportError, AttributeError):
            pattern = r"\d{9}"
        try:
            return np.array([self._expand_pattern(pattern) for _ in range(size)])
        except (ValueError, IndexError):
            return np.array([f"ID-{i:08d}" for i in range(size)])

    def _postcode(self, size: int) -> np.ndarray:
        try:
            from misata.locales.registry import LocaleRegistry
            pack = LocaleRegistry.global_instance().get_pack(self._locale)
            pattern = pack.postcode_pattern
        except (ImportError, AttributeError):
            pattern = r"\d{5}"
        try:
            return np.array([self._expand_pattern(pattern) for _ in range(size)])
        except (ValueError, IndexError):
            if self._faker:
                return np.array([self._faker.postcode() for _ in range(size)])
            return np.array([f"{i:05d}" for i in range(size)])

    def _locale_city(self, size: int) -> np.ndarray:
        """Return cities weighted toward the locale's top_cities list."""
        try:
            from misata.locales.registry import LocaleRegistry
            pack = LocaleRegistry.global_instance().get_pack(self._locale)
            if pack.top_cities:
                return self._rng.choice(pack.top_cities, size=size)
        except (ImportError, AttributeError, ValueError):
            pass
        if self._faker:
            return np.array([self._faker.city() for _ in range(size)])
        return np.array([f"City_{i}" for i in range(size)])

    # ── main generate ────────────────────────────────────────────────────────

    def generate(self, size: int, params: Dict[str, Any]) -> np.ndarray:
        text_type = params.get("text_type", params.get("distribution", "uuid"))

        if text_type in ("uuid", "text"):
            import uuid
            return np.array([str(uuid.uuid4()) for _ in range(size)])

        # Locale-specific generators
        if text_type in ("national_id", "ssn", "cpf", "aadhaar", "nid"):
            return self._national_id(size)

        if text_type in ("postcode", "postal_code", "zip", "zip_code"):
            return self._postcode(size)

        if text_type == "city":
            return self._locale_city(size)

        if self._faker is None:
            return np.array([f"text_{i}" for i in range(size)])

        faker_methods = {
            "name": self._faker.name,
            "fake.name": self._faker.name,
            "first_name": self._faker.first_name,
            "last_name": self._faker.last_name,
            "email": self._faker.email,
            "fake.email": self._faker.email,
            "address": self._faker.address,
            "fake.address": self._faker.address,
            "company": self._faker.company,
            "fake.company": self._faker.company,
            "phone": self._faker.phone_number,
            "phone_number": self._faker.phone_number,
            "fake.phone": self._faker.phone_number,
            "country": self._faker.country,
            "job": self._faker.job,
            "sentence": self._faker.sentence,
            "paragraph": self._faker.paragraph,
            "url": self._faker.url,
            "domain": self._faker.domain_name,
            "username": self._faker.user_name,
            "password": self._faker.password,
            "color": self._faker.color_name,
            "currency_code": self._faker.currency_code,
        }

        method = faker_methods.get(text_type)
        if method:
            return np.array([method() for _ in range(size)])

        # Default to locale-appropriate name
        return np.array([self._faker.name() for _ in range(size)])


class ForeignKeyGenerator(BaseGenerator):
    """Generator for foreign key references."""
    
    def __init__(self, parent_ids: Optional[np.ndarray] = None, seed: Optional[int] = None):
        super().__init__(seed)
        self.parent_ids = parent_ids
    
    def set_parent_ids(self, parent_ids: np.ndarray) -> None:
        """Set the valid parent IDs for foreign key generation."""
        self.parent_ids = parent_ids
    
    def generate(self, size: int, params: Dict[str, Any]) -> np.ndarray:
        if self.parent_ids is None or len(self.parent_ids) == 0:
            raise ColumnGenerationError(
                "No parent IDs available for foreign key generation",
                column_type="foreign_key",
                suggestion="Ensure parent table is generated before child table"
            )
        
        return self._rng.choice(self.parent_ids, size=size)


# ============ Generator Factory ============

class GeneratorFactory:
    """Factory for creating generators based on column type.
    
    Example:
        factory = GeneratorFactory()
        gen = factory.get_generator("int")
        values = gen.generate(1000, {"min": 1, "max": 100})
    """
    
    _generators: Dict[str, Type[BaseGenerator]] = {
        "int": IntegerGenerator,
        "integer": IntegerGenerator,
        "float": FloatGenerator,
        "double": FloatGenerator,
        "decimal": FloatGenerator,
        "boolean": BooleanGenerator,
        "bool": BooleanGenerator,
        "categorical": CategoricalGenerator,
        "category": CategoricalGenerator,
        "date": DateGenerator,
        "datetime": DateGenerator,
        "text": TextGenerator,
        "string": TextGenerator,
        "varchar": TextGenerator,
        "foreign_key": ForeignKeyGenerator,
        "fk": ForeignKeyGenerator,
    }
    
    @classmethod
    def register(cls, column_type: str, generator_class: Type[BaseGenerator]) -> None:
        """Register a custom generator for a column type."""
        cls._generators[column_type.lower()] = generator_class

    @classmethod
    def get_generator(cls, column_type: str, seed: Optional[int] = None) -> BaseGenerator:
        """Return a fresh generator instance for the given column type.

        A new instance is created on every call so each caller owns its own
        ``_rng``, seeded by ``seed``, making concurrent use from multiple
        threads safe.
        """
        column_type = column_type.lower()
        if column_type not in cls._generators:
            raise ColumnGenerationError(
                f"Unsupported column type: {column_type}",
                column_type=column_type,
                suggestion=f"Supported types: {', '.join(cls._generators.keys())}"
            )
        return cls._generators[column_type](seed=seed)
    
    @classmethod
    def create_foreign_key_generator(cls, parent_ids: np.ndarray) -> ForeignKeyGenerator:
        """Create a foreign key generator with parent IDs.
        
        Args:
            parent_ids: Array of valid parent IDs
            
        Returns:
            Configured ForeignKeyGenerator
        """
        gen = ForeignKeyGenerator(parent_ids)
        return gen


class ConditionalCategoricalGenerator(BaseGenerator):
    """Generator for categorical values that depend on another column.
    
    Use this for hierarchical data like state/country, department/role.
    
    Example:
        lookup = {
            "USA": ["California", "Texas", "New York"],
            "UK": ["England", "Scotland", "Wales"],
            "Germany": ["Bavaria", "Berlin", "Hamburg"],
        }
        gen = ConditionalCategoricalGenerator(lookup, "country")
        states = gen.generate(1000, {"parent_values": country_column})
    """
    
    def __init__(
        self, 
        lookup: Dict[str, List[str]], 
        parent_column: str,
        default_values: Optional[List[str]] = None,
        seed: Optional[int] = None,
    ):
        """Initialize conditional generator.
        
        Args:
            lookup: Mapping from parent value to list of child values
            parent_column: Name of the parent column
            default_values: Values to use if parent not in lookup
            seed: Seed of the generator's own stream
        """
        super().__init__(seed)
        self.lookup = lookup
        self.parent_column = parent_column
        self.default_values = default_values or (list(lookup.values())[0] if lookup else ["Unknown"])
    
    def generate(self, size: int, params: Dict[str, Any]) -> np.ndarray:
        """Generate values conditioned on parent column.
        
        Args:
            size: Number of values to generate
            params: Must include 'parent_values' array
            
        Returns:
            Array of generated values
        """
        parent_values = params.get("parent_values")
        
        if parent_values is None:
            # No parent values, use uniform random from all possible values
            all_values = []
            for values in self.lookup.values():
                all_values.extend(values)
            if not all_values:
                all_values = self.default_values
            return self._rng.choice(all_values, size=size)
        
        # Convert to array if needed
        parent_values = np.asarray(parent_values)
        
        if len(parent_values) != size:
            raise ColumnGenerationError(
                f"Parent values length ({len(parent_values)}) doesn't match size ({size})",
                column_type="conditional_categorical",
                suggestion="Ensure parent column is generated first"
            )
        
        # Generate conditional values
        result = np.empty(size, dtype=object)
        for i, parent in enumerate(parent_values):
            choices = self.lookup.get(str(parent), self.default_values)
            result[i] = self._rng.choice(choices)
        
        return result


# ============ Built-in Lookup Tables ============

CONDITIONAL_LOOKUPS = {
    "country_to_state": {
        "USA": ["California", "Texas", "New York", "Florida", "Illinois", "Pennsylvania", "Ohio", "Georgia", "Michigan", "North Carolina"],
        "UK": ["England", "Scotland", "Wales", "Northern Ireland"],
        "Germany": ["Bavaria", "Berlin", "Hamburg", "Hesse", "North Rhine-Westphalia", "Baden-Württemberg"],
        "France": ["Île-de-France", "Provence", "Normandy", "Brittany", "Alsace"],
        "Canada": ["Ontario", "Quebec", "British Columbia", "Alberta", "Manitoba"],
        "Australia": ["New South Wales", "Victoria", "Queensland", "Western Australia", "South Australia"],
        "India": ["Maharashtra", "Karnataka", "Tamil Nadu", "Delhi", "Gujarat", "Uttar Pradesh"],
        "Japan": ["Tokyo", "Osaka", "Kyoto", "Hokkaido", "Okinawa"],
    },
    "department_to_role": {
        "Engineering": ["Software Engineer", "Senior Engineer", "Staff Engineer", "Principal Engineer", "Engineering Manager"],
        "Product": ["Product Manager", "Senior PM", "Product Director", "VP Product", "Product Analyst"],
        "Design": ["UX Designer", "UI Designer", "Product Designer", "Design Lead", "Design Director"],
        "Sales": ["Sales Rep", "Account Executive", "Sales Manager", "Sales Director", "VP Sales"],
        "Marketing": ["Marketing Manager", "Content Strategist", "Growth Manager", "Marketing Director", "CMO"],
        "HR": ["HR Manager", "Recruiter", "HR Director", "People Partner", "VP People"],
        "Finance": ["Financial Analyst", "Accountant", "Controller", "Finance Director", "CFO"],
    },
    "category_to_subcategory": {
        "Electronics": ["Smartphones", "Laptops", "Tablets", "Accessories", "Wearables"],
        "Clothing": ["Men's Apparel", "Women's Apparel", "Kids", "Shoes", "Accessories"],
        "Home & Garden": ["Furniture", "Decor", "Kitchen", "Outdoor", "Bedding"],
        "Sports": ["Fitness", "Outdoor Sports", "Team Sports", "Water Sports", "Winter Sports"],
        "Books": ["Fiction", "Non-Fiction", "Academic", "Children's", "Comics"],
    },
    "industry_to_company_type": {
        "Technology": ["SaaS", "Consumer Tech", "Enterprise Software", "AI/ML", "Cybersecurity"],
        "Healthcare": ["Hospital", "Pharmaceutical", "Biotech", "Medical Device", "Health Insurance"],
        "Finance": ["Bank", "Investment Firm", "Insurance", "Fintech", "Credit Union"],
        "Retail": ["E-commerce", "Brick & Mortar", "Wholesale", "Specialty Retail", "Marketplace"],
        "Manufacturing": ["Automotive", "Electronics", "Consumer Goods", "Industrial", "Aerospace"],
    },
}


def create_conditional_generator(
    lookup_name: str,
    parent_column: str
) -> ConditionalCategoricalGenerator:
    """Create a conditional generator from built-in lookup tables.
    
    Args:
        lookup_name: Name of the lookup (e.g., "country_to_state")
        parent_column: Name of the parent column
        
    Returns:
        Configured ConditionalCategoricalGenerator
    """
    if lookup_name not in CONDITIONAL_LOOKUPS:
        available = ", ".join(CONDITIONAL_LOOKUPS.keys())
        raise ColumnGenerationError(
            f"Unknown lookup: {lookup_name}",
            column_type="conditional_categorical",
            suggestion=f"Available lookups: {available}"
        )
    
    return ConditionalCategoricalGenerator(
        lookup=CONDITIONAL_LOOKUPS[lookup_name],
        parent_column=parent_column
    )
