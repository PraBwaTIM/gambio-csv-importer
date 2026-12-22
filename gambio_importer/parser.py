"""Supplier CSV parsing and field normalization."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
import csv
import re

from .config import ImporterConfig

_CURRENCY_CLEAN_RE = re.compile(r"[^\d,.\-+]")
_TRUE_VALUES = {"1", "true", "yes", "ja", "y", "active", "aktiv", "on"}
_FALSE_VALUES = {"0", "false", "no", "nein", "n", "inactive", "inaktiv", "off"}


@dataclass(frozen=True, slots=True)
class ValidationIssue:
    """Single validation or parsing issue tied to a source row."""

    severity: str  # "ERROR" | "WARNING"
    row_number: int
    sku: str
    field: str
    message: str


@dataclass(frozen=True, slots=True)
class SupplierRow:
    """Normalized representation of a single supplier CSV record."""

    row_number: int
    sku: str
    parent_sku: str
    title: str
    short_description: str
    description: str
    price: Decimal | None
    stock: int | None
    weight: Decimal | None
    ean: str
    manufacturer: str
    categories: tuple[str, ...]
    image_urls: tuple[str, ...]
    variant_attribute: str
    variant_value: str
    active: bool
    raw_price: str = ""
    raw_stock: str = ""
    raw_weight: str = ""

    @property
    def is_variant(self) -> bool:
        return bool(self.parent_sku) and self.parent_sku != self.sku


@dataclass(slots=True)
class ParsedCatalog:
    """All rows parsed from the supplier CSV, split into articles and variants."""

    articles: list[SupplierRow] = field(default_factory=list)
    variants: list[SupplierRow] = field(default_factory=list)
    all_rows: list[SupplierRow] = field(default_factory=list)
    parse_errors: list[ValidationIssue] = field(default_factory=list)


def parse_decimal(raw: str) -> Decimal | None:
    """Parse German ('1.249,90 €', '49,90') or English ('1,249.90', '49.90') decimals."""
    text = raw.strip()
    if not text:
        return None
    cleaned = _CURRENCY_CLEAN_RE.sub("", text)
    if not cleaned:
        return None

    if "," in cleaned and "." in cleaned:
        # The rightmost separator is the decimal point.
        if cleaned.rfind(",") > cleaned.rfind("."):
            normalized = cleaned.replace(".", "").replace(",", ".")
        else:
            normalized = cleaned.replace(",", "")
    elif "," in cleaned:
        parts = cleaned.split(",")
        if len(parts) == 2 and len(parts[1]) in (1, 2, 3, 4):
            normalized = cleaned.replace(",", ".")
        else:
            normalized = cleaned.replace(",", "")
    else:
        normalized = cleaned

    try:
        return Decimal(normalized)
    except InvalidOperation:
        return None


def parse_int(raw: str) -> int | None:
    """Parse integer stock quantities safely."""
    text = raw.strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        dec = parse_decimal(text)
        if dec is not None and dec == int(dec):
            return int(dec)
        return None


def parse_bool(raw: str, default: bool = True) -> bool:
    """Parse boolean active flags in German or English."""
    text = raw.strip().lower()
    if not text:
        return default
    if text in _TRUE_VALUES:
        return True
    if text in _FALSE_VALUES:
        return False
    return default


def parse_categories(raw: str, separator: str = ">") -> tuple[str, ...]:
    """Split hierarchical category paths into clean trimmed segments."""
    if not raw.strip():
        return ()
    return tuple(part.strip() for part in raw.split(separator) if part.strip())


def parse_image_urls(raw: str, separator: str = "|") -> tuple[str, ...]:
    """Split and deduplicate image URLs while preserving declaration order."""
    if not raw.strip():
        return ()
    seen: set[str] = set()
    urls: list[str] = []
    for part in raw.split(separator):
        url = part.strip()
        if url and url not in seen:
            seen.add(url)
            urls.append(url)
    return tuple(urls)


def _get_cell(row: dict[str, str | None], col_name: str) -> str:
    value = row.get(col_name)
    return value.strip() if isinstance(value, str) else ""


def parse_supplier_csv(csv_path: str | Path, config: ImporterConfig) -> ParsedCatalog:
    """Read and normalize a supplier CSV file into a ParsedCatalog."""
    path = Path(csv_path)
    if not path.is_file():
        raise FileNotFoundError(f"Supplier CSV file not found: {path}")

    cols = config.columns
    src = config.source
    catalog = ParsedCatalog()

    with path.open("r", encoding=src.encoding, newline="") as fh:
        reader = csv.DictReader(fh, delimiter=src.delimiter)
        if not reader.fieldnames:
            raise ValueError(f"Supplier CSV has no header row: {path}")

        for row_number, raw_row in enumerate(reader, start=2):
            if not raw_row or all(not (v or "").strip() for v in raw_row.values() if isinstance(v, str)):
                continue

            sku = _get_cell(raw_row, cols.sku)
            parent_sku = _get_cell(raw_row, cols.parent_sku)
            raw_price = _get_cell(raw_row, cols.price)
            raw_stock = _get_cell(raw_row, cols.stock)
            raw_weight = _get_cell(raw_row, cols.weight)

            price = parse_decimal(raw_price)
            stock = parse_int(raw_stock)
            weight = parse_decimal(raw_weight)

            if raw_price and price is None:
                catalog.parse_errors.append(
                    ValidationIssue("ERROR", row_number, sku, "price", f"Invalid decimal price: {raw_price!r}")
                )
            if raw_stock and stock is None:
                catalog.parse_errors.append(
                    ValidationIssue("ERROR", row_number, sku, "stock", f"Invalid integer stock: {raw_stock!r}")
                )
            if raw_weight and weight is None:
                catalog.parse_errors.append(
                    ValidationIssue("WARNING", row_number, sku, "weight", f"Invalid weight ignored: {raw_weight!r}")
                )

            item = SupplierRow(
                row_number=row_number,
                sku=sku,
                parent_sku=parent_sku,
                title=_get_cell(raw_row, cols.title),
                short_description=_get_cell(raw_row, cols.short_description),
                description=_get_cell(raw_row, cols.description),
                price=price,
                stock=stock,
                weight=weight,
                ean=_get_cell(raw_row, cols.ean),
                manufacturer=_get_cell(raw_row, cols.manufacturer),
                categories=parse_categories(_get_cell(raw_row, cols.categories), src.category_separator),
                image_urls=parse_image_urls(_get_cell(raw_row, cols.image_urls), src.image_url_separator),
                variant_attribute=_get_cell(raw_row, cols.variant_attribute),
                variant_value=_get_cell(raw_row, cols.variant_value),
                active=parse_bool(_get_cell(raw_row, cols.active), default=bool(config.gambio.default_status)),
                raw_price=raw_price,
                raw_stock=raw_stock,
                raw_weight=raw_weight,
            )

            catalog.all_rows.append(item)
            if item.is_variant:
                catalog.variants.append(item)
            else:
                catalog.articles.append(item)

    return catalog
