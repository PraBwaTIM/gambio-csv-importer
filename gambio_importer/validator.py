"""Validation rules for supplier catalog data before image download and export."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from urllib.parse import urlparse

from .parser import ParsedCatalog, SupplierRow, ValidationIssue


@dataclass(slots=True)
class ValidationResult:
    """Validated catalog split into importable items and rejected rows."""

    valid_articles: list[SupplierRow] = field(default_factory=list)
    valid_variants: list[SupplierRow] = field(default_factory=list)
    rejected_rows: list[SupplierRow] = field(default_factory=list)
    issues: list[ValidationIssue] = field(default_factory=list)


def is_valid_http_url(url: str) -> bool:
    """Return True only for http/https URLs containing a network location."""
    parsed = urlparse(url)
    return parsed.scheme.lower() in {"http", "https"} and bool(parsed.netloc)


def _filter_image_urls(row: SupplierRow, issues: list[ValidationIssue]) -> SupplierRow:
    kept: list[str] = []
    for url in row.image_urls:
        if is_valid_http_url(url):
            kept.append(url)
        else:
            issues.append(
                ValidationIssue(
                    "WARNING",
                    row.row_number,
                    row.sku,
                    "image_urls",
                    f"Skipping malformed image URL: {url!r}",
                )
            )
    if len(kept) == len(row.image_urls):
        return row
    return replace(row, image_urls=tuple(kept))


def validate_catalog(catalog: ParsedCatalog) -> ValidationResult:
    """Validate required fields, numeric bounds, SKU uniqueness, and variant links."""
    result = ValidationResult(issues=list(catalog.parse_errors))
    seen_skus: set[str] = set()
    valid_article_skus: set[str] = set()

    # Validate parent/standalone articles first so variant parent checks are accurate.
    for row in catalog.articles:
        row_has_error = False
        if not row.sku:
            result.issues.append(ValidationIssue("ERROR", row.row_number, "", "sku", "Missing required SKU."))
            row_has_error = True
        elif row.sku in seen_skus:
            result.issues.append(
                ValidationIssue("ERROR", row.row_number, row.sku, "sku", f"Duplicate SKU ignored: {row.sku!r}")
            )
            row_has_error = True

        if not row.title:
            result.issues.append(
                ValidationIssue("ERROR", row.row_number, row.sku, "title", "Missing required product title.")
            )
            row_has_error = True

        if row.price is None:
            result.issues.append(
                ValidationIssue("ERROR", row.row_number, row.sku, "price", "Missing or invalid required price.")
            )
            row_has_error = True
        elif row.price < 0:
            result.issues.append(
                ValidationIssue("ERROR", row.row_number, row.sku, "price", f"Negative price rejected: {row.price}")
            )
            row_has_error = True

        if row.stock is not None and row.stock < 0:
            result.issues.append(
                ValidationIssue("ERROR", row.row_number, row.sku, "stock", f"Negative stock rejected: {row.stock}")
            )
            row_has_error = True

        if row_has_error:
            result.rejected_rows.append(row)
            continue

        seen_skus.add(row.sku)
        valid_article_skus.add(row.sku)
        cleaned = _filter_image_urls(row, result.issues)
        result.valid_articles.append(cleaned)

    # Validate variants referencing parent articles.
    for row in catalog.variants:
        row_has_error = False
        if not row.sku:
            result.issues.append(ValidationIssue("ERROR", row.row_number, "", "sku", "Missing required variant SKU."))
            row_has_error = True
        elif row.sku in seen_skus:
            result.issues.append(
                ValidationIssue("ERROR", row.row_number, row.sku, "sku", f"Duplicate SKU ignored: {row.sku!r}")
            )
            row_has_error = True

        if row.parent_sku not in valid_article_skus:
            result.issues.append(
                ValidationIssue(
                    "ERROR",
                    row.row_number,
                    row.sku,
                    "parent_sku",
                    f"Parent SKU {row.parent_sku!r} not found among valid articles.",
                )
            )
            row_has_error = True

        if not row.variant_attribute or not row.variant_value:
            result.issues.append(
                ValidationIssue(
                    "ERROR",
                    row.row_number,
                    row.sku,
                    "variant",
                    "Both variant_attribute and variant_value are required for variants.",
                )
            )
            row_has_error = True

        if row.raw_price and row.price is None:
            result.issues.append(
                ValidationIssue("ERROR", row.row_number, row.sku, "price", f"Invalid variant price: {row.raw_price!r}")
            )
            row_has_error = True
        elif row.price is not None and row.price < 0:
            result.issues.append(
                ValidationIssue("ERROR", row.row_number, row.sku, "price", f"Negative variant price: {row.price}")
            )
            row_has_error = True

        if row.stock is not None and row.stock < 0:
            result.issues.append(
                ValidationIssue("ERROR", row.row_number, row.sku, "stock", f"Negative variant stock: {row.stock}")
            )
            row_has_error = True

        if row_has_error:
            result.rejected_rows.append(row)
            continue

        seen_skus.add(row.sku)
        cleaned = _filter_image_urls(row, result.issues)
        result.valid_variants.append(cleaned)

    return result
