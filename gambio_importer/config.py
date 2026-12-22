"""TOML configuration loading and validation for the Gambio CSV importer."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
import tomllib

VALID_LOG_LEVELS: tuple[str, ...] = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


@dataclass(frozen=True, slots=True)
class SourceConfig:
    delimiter: str = ";"
    encoding: str = "utf-8-sig"
    category_separator: str = ">"
    image_url_separator: str = "|"


@dataclass(frozen=True, slots=True)
class ColumnMapping:
    sku: str = "sku"
    parent_sku: str = "parent_sku"
    title: str = "title"
    short_description: str = "short_description"
    description: str = "description"
    price: str = "price"
    stock: str = "stock"
    weight: str = "weight"
    ean: str = "ean"
    manufacturer: str = "manufacturer"
    categories: str = "categories"
    image_urls: str = "image_urls"
    variant_attribute: str = "variant_attribute"
    variant_value: str = "variant_value"
    active: str = "active"


@dataclass(frozen=True, slots=True)
class GambioFormatConfig:
    delimiter: str = ";"
    encoding: str = "utf-8"
    language_code: str = "de"
    max_category_depth: int = 4
    max_additional_images: int = 5
    default_tax_class_id: int = 1
    default_status: int = 1
    products_filename: str = "gambio_products.csv"
    variants_filename: str = "gambio_variants.csv"


@dataclass(frozen=True, slots=True)
class ImageConfig:
    output_dir: str = "images"
    timeout_seconds: float = 10.0
    max_retries: int = 2
    retry_backoff_seconds: float = 0.5
    max_workers: int = 4
    max_size_bytes: int = 10 * 1024 * 1024
    overwrite: bool = False
    allowed_content_types: tuple[str, ...] = (
        "image/jpeg",
        "image/png",
        "image/webp",
        "image/gif",
    )


@dataclass(frozen=True, slots=True)
class ImporterConfig:
    source: SourceConfig = field(default_factory=SourceConfig)
    columns: ColumnMapping = field(default_factory=ColumnMapping)
    gambio: GambioFormatConfig = field(default_factory=GambioFormatConfig)
    images: ImageConfig = field(default_factory=ImageConfig)
    log_level: str = "INFO"

    def __post_init__(self) -> None:
        normalized_level = self.log_level.upper()
        if normalized_level not in VALID_LOG_LEVELS:
            raise ValueError(
                f"Invalid log_level {self.log_level!r}; expected one of {', '.join(VALID_LOG_LEVELS)}."
            )
        object.__setattr__(self, "log_level", normalized_level)

        if not self.columns.sku.strip():
            raise ValueError("columns.sku must be a non-empty column name.")
        if not self.columns.title.strip():
            raise ValueError("columns.title must be a non-empty column name.")
        if not self.columns.price.strip():
            raise ValueError("columns.price must be a non-empty column name.")
        if self.gambio.max_category_depth < 1:
            raise ValueError("gambio.max_category_depth must be >= 1.")
        if self.gambio.max_additional_images < 0:
            raise ValueError("gambio.max_additional_images must be >= 0.")
        if self.images.timeout_seconds <= 0:
            raise ValueError("images.timeout_seconds must be > 0.")
        if self.images.max_retries < 0:
            raise ValueError("images.max_retries must be >= 0.")
        if self.images.retry_backoff_seconds < 0:
            raise ValueError("images.retry_backoff_seconds must be >= 0.")
        if self.images.max_workers < 1:
            raise ValueError("images.max_workers must be >= 1.")
        if self.images.max_size_bytes <= 0:
            raise ValueError("images.max_size_bytes must be > 0.")

    def with_log_level(self, log_level: str | None) -> ImporterConfig:
        if log_level is None:
            return self
        return replace(self, log_level=log_level)


def _merge_section(cls: type, raw: object) -> object:
    if raw is None:
        return cls()
    if not isinstance(raw, dict):
        raise ValueError(f"Section for {cls.__name__} must be a TOML table.")
    defaults = cls()
    kwargs: dict[str, object] = {}
    for field_name in defaults.__dataclass_fields__:
        if field_name in raw:
            value = raw[field_name]
            if field_name == "allowed_content_types":
                if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
                    raise ValueError("images.allowed_content_types must be a list of strings.")
                value = tuple(x.strip().lower() for x in value if x.strip())
            kwargs[field_name] = value
    return cls(**kwargs)


def load_config(config_path: str | Path | None = None) -> ImporterConfig:
    """Load importer settings from a TOML file, or return defaults if omitted."""
    if config_path is None:
        return ImporterConfig()

    path = Path(config_path)
    if not path.is_file():
        raise FileNotFoundError(f"Config file not found: {path}")

    with path.open("rb") as fh:
        raw_data = tomllib.load(fh)

    logging_section = raw_data.get("logging", {})
    if not isinstance(logging_section, dict):
        raise ValueError("Section [logging] must be a TOML table.")
    log_level = logging_section.get("level", "INFO")
    if not isinstance(log_level, str):
        raise ValueError("logging.level must be a string.")

    return ImporterConfig(
        source=_merge_section(SourceConfig, raw_data.get("source")),  # type: ignore[arg-type]
        columns=_merge_section(ColumnMapping, raw_data.get("columns")),  # type: ignore[arg-type]
        gambio=_merge_section(GambioFormatConfig, raw_data.get("gambio")),  # type: ignore[arg-type]
        images=_merge_section(ImageConfig, raw_data.get("images")),  # type: ignore[arg-type]
        log_level=log_level,
    )
