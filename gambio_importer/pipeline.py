"""End-to-end ETL orchestration pipeline for Gambio supplier CSV imports."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
import logging

from .config import ImporterConfig
from .gambio_exporter import export_gambio_products, export_gambio_variants, export_reports
from .image_downloader import ImageDownloadResult, download_catalog_images
from .parser import ValidationIssue, parse_supplier_csv
from .validator import validate_catalog

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class ImportSummary:
    """Aggregated result of a full ETL or dry-run validation pass."""

    generated_at: str
    input_csv: str
    dry_run: bool
    total_rows: int
    valid_articles: int
    valid_variants: int
    rejected_rows: int
    images_downloaded: int = 0
    images_cached: int = 0
    images_failed: int = 0
    products_csv: str = ""
    variants_csv: str = ""
    images_dir: str = ""
    issues: list[ValidationIssue] = field(default_factory=list)
    image_results: list[ImageDownloadResult] = field(default_factory=list)


def run_import(
    input_csv: str | Path,
    output_dir: str | Path,
    config: ImporterConfig,
    *,
    dry_run: bool = False,
    skip_images: bool = False,
) -> ImportSummary:
    """Execute parse -> validate -> image download -> Gambio CSV export -> audit reports."""
    src_path = Path(input_csv).resolve()
    out_dir = Path(output_dir).resolve()

    logger.info("Parsing supplier CSV: %s", src_path)
    catalog = parse_supplier_csv(src_path, config)

    logger.info("Validating %d row(s)...", len(catalog.all_rows))
    validation = validate_catalog(catalog)

    image_map: dict[str, list[str]] = {}
    image_results: list[ImageDownloadResult] = []
    images_dir_str = ""

    if not dry_run and not skip_images:
        images_dir = out_dir / config.images.output_dir
        images_dir_str = str(images_dir)
        all_valid = [*validation.valid_articles, *validation.valid_variants]
        logger.info("Downloading images for %d valid item(s) into %s", len(all_valid), images_dir)
        image_map, image_results = download_catalog_images(all_valid, images_dir, config.images)
    elif skip_images:
        logger.info("Skipping image downloads (--skip-images).")
    else:
        logger.info("Dry-run mode: skipping image downloads and Gambio CSV exports.")

    products_csv_str = ""
    variants_csv_str = ""
    if not dry_run:
        prod_path = export_gambio_products(
            validation.valid_articles,
            image_map,
            out_dir / config.gambio.products_filename,
            config.gambio,
        )
        var_path = export_gambio_variants(
            validation.valid_variants,
            image_map,
            out_dir / config.gambio.variants_filename,
            config.gambio,
        )
        products_csv_str = str(prod_path)
        variants_csv_str = str(var_path)
        logger.info("Exported products CSV: %s", prod_path)
        logger.info("Exported variants CSV: %s", var_path)

    summary = ImportSummary(
        generated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        input_csv=str(src_path),
        dry_run=dry_run,
        total_rows=len(catalog.all_rows),
        valid_articles=len(validation.valid_articles),
        valid_variants=len(validation.valid_variants),
        rejected_rows=len(validation.rejected_rows),
        images_downloaded=sum(1 for r in image_results if r.status == "downloaded"),
        images_cached=sum(1 for r in image_results if r.status == "cached"),
        images_failed=sum(1 for r in image_results if r.status == "failed"),
        products_csv=products_csv_str,
        variants_csv=variants_csv_str,
        images_dir=images_dir_str,
        issues=validation.issues,
        image_results=image_results,
    )

    json_report, txt_report = export_reports(summary, out_dir)
    logger.info("Audit reports written: %s, %s", json_report, txt_report)
    return summary
