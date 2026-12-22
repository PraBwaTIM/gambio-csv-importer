"""Export normalized supplier records to Gambio-compatible CSV files and audit reports."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Sequence
import csv
import json

from .config import GambioFormatConfig
from .parser import SupplierRow

if TYPE_CHECKING:
    from .pipeline import ImportSummary


def _format_decimal(value: Decimal | None) -> str:
    if value is None:
        return ""
    return f"{value.quantize(Decimal('0.01'))}"


def export_gambio_products(
    articles: Sequence[SupplierRow],
    image_map: dict[str, list[str]],
    output_path: str | Path,
    config: GambioFormatConfig,
) -> Path:
    """Write Gambio article import CSV (semicolon-delimited UTF-8)."""
    dest = Path(output_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    lang = config.language_code

    cat_headers = [f"p_cat.{i}" for i in range(config.max_category_depth)]
    img_headers = ["p_image"] + [f"p_image.{i}" for i in range(1, config.max_additional_images + 1)]

    headers = [
        "XTSOL",
        "p_model",
        "p_stock",
        "p_weight",
        "p_status",
        "p_priceNoTax",
        "p_tax",
        "p_ean",
        "p_manufacturer",
        f"p_name.{lang}",
        f"p_shortdesc.{lang}",
        f"p_desc.{lang}",
        *cat_headers,
        *img_headers,
    ]

    with dest.open("w", encoding=config.encoding, newline="") as fh:
        writer = csv.writer(fh, delimiter=config.delimiter, lineterminator="\n")
        writer.writerow(headers)

        for item in articles:
            cats = list(item.categories[: config.max_category_depth])
            cats.extend([""] * (config.max_category_depth - len(cats)))

            max_imgs = 1 + config.max_additional_images
            imgs = list(image_map.get(item.sku, [])[:max_imgs])
            imgs.extend([""] * (max_imgs - len(imgs)))

            writer.writerow(
                [
                    "XTSOL",
                    item.sku,
                    "" if item.stock is None else item.stock,
                    _format_decimal(item.weight),
                    1 if item.active else 0,
                    _format_decimal(item.price),
                    config.default_tax_class_id,
                    item.ean,
                    item.manufacturer,
                    item.title,
                    item.short_description,
                    item.description,
                    *cats,
                    *imgs,
                ]
            )
    return dest


def export_gambio_variants(
    variants: Sequence[SupplierRow],
    image_map: dict[str, list[str]],
    output_path: str | Path,
    config: GambioFormatConfig,
) -> Path:
    """Write Gambio product variants/combinations import CSV."""
    dest = Path(output_path)
    dest.parent.mkdir(parents=True, exist_ok=True)

    headers = [
        "p_model",
        "combi_model",
        "combi_ean",
        "combi_quantity",
        "combi_weight",
        "combi_price",
        "property_name",
        "property_value",
        "combi_image",
        "combi_status",
    ]

    with dest.open("w", encoding=config.encoding, newline="") as fh:
        writer = csv.writer(fh, delimiter=config.delimiter, lineterminator="\n")
        writer.writerow(headers)

        for var in variants:
            imgs = image_map.get(var.sku, [])
            writer.writerow(
                [
                    var.parent_sku,
                    var.sku,
                    var.ean,
                    "" if var.stock is None else var.stock,
                    _format_decimal(var.weight),
                    _format_decimal(var.price),
                    var.variant_attribute,
                    var.variant_value,
                    imgs[0] if imgs else "",
                    1 if var.active else 0,
                ]
            )
    return dest


def export_reports(summary: ImportSummary, output_dir: str | Path) -> tuple[Path, Path]:
    """Write JSON and human-readable TXT audit reports into output_dir."""
    dest_dir = Path(output_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)

    json_path = dest_dir / "import_report.json"
    txt_path = dest_dir / "import_report.txt"

    payload = {
        "generated_at": summary.generated_at,
        "input_csv": summary.input_csv,
        "dry_run": summary.dry_run,
        "counts": {
            "total_rows": summary.total_rows,
            "valid_articles": summary.valid_articles,
            "valid_variants": summary.valid_variants,
            "rejected_rows": summary.rejected_rows,
            "images_downloaded": summary.images_downloaded,
            "images_cached": summary.images_cached,
            "images_failed": summary.images_failed,
        },
        "outputs": {
            "products_csv": summary.products_csv,
            "variants_csv": summary.variants_csv,
            "images_dir": summary.images_dir,
        },
        "issues": [
            {
                "severity": i.severity,
                "row_number": i.row_number,
                "sku": i.sku,
                "field": i.field,
                "message": i.message,
            }
            for i in summary.issues
        ],
        "failed_images": [
            {
                "sku": r.sku,
                "url": r.url,
                "error": r.error,
            }
            for r in summary.image_results
            if r.status == "failed"
        ],
    }
    json_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    lines = [
        "Gambio CSV Import Report",
        "=" * 40,
        f"Generated at:      {summary.generated_at}",
        f"Input CSV:         {summary.input_csv}",
        f"Mode:              {'DRY-RUN (no CSV/image writes)' if summary.dry_run else 'EXPORT'}",
        f"Total rows:        {summary.total_rows}",
        f"Valid articles:    {summary.valid_articles}",
        f"Valid variants:    {summary.valid_variants}",
        f"Rejected rows:     {summary.rejected_rows}",
        f"Images downloaded: {summary.images_downloaded}",
        f"Images cached:     {summary.images_cached}",
        f"Images failed:     {summary.images_failed}",
    ]
    if summary.products_csv:
        lines.append(f"Products CSV:      {summary.products_csv}")
    if summary.variants_csv:
        lines.append(f"Variants CSV:      {summary.variants_csv}")

    if summary.issues:
        lines.append("")
        lines.append("Validation Issues")
        lines.append("-" * 40)
        for issue in summary.issues:
            lines.append(
                f"[{issue.severity}] row {issue.row_number} SKU={issue.sku or '<empty>'} "
                f"({issue.field}): {issue.message}"
            )

    failed = [r for r in summary.image_results if r.status == "failed"]
    if failed:
        lines.append("")
        lines.append("Failed Image Downloads")
        lines.append("-" * 40)
        for res in failed:
            lines.append(f"- SKU={res.sku} | {res.url} | {res.error}")

    txt_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return json_path, txt_path
