"""Command-line interface for the Gambio supplier CSV importer."""

from __future__ import annotations

import argparse
import logging
import sys
from typing import Sequence

from .config import load_config
from .pipeline import run_import

logger = logging.getLogger(__name__)


def _configure_logging(level_name: str) -> None:
    level = getattr(logging, level_name.upper(), logging.INFO)
    root = logging.getLogger()
    root.setLevel(level)
    if not root.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
        root.addHandler(handler)
    else:
        for handler in root.handlers:
            handler.setLevel(level)


def _add_common_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", default=None, help="Path to TOML configuration file.")
    parser.add_argument(
        "--output-dir",
        default="output",
        help="Directory for generated Gambio CSVs, downloaded images, and reports (default: output).",
    )
    parser.add_argument(
        "--log-level",
        default=None,
        choices=("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"),
        type=str.upper,
        help="Logging level override.",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="import_gambio.py",
        description="ETL tool to validate supplier CSVs, download product images, and export Gambio import CSVs.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    run_parser = subparsers.add_parser("run", help="Run the full CSV import pipeline.")
    _add_common_options(run_parser)
    run_parser.add_argument("input_csv", help="Path to the supplier CSV file.")
    run_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate and emit reports without downloading images or writing Gambio CSVs.",
    )
    run_parser.add_argument(
        "--skip-images",
        action="store_true",
        help="Export Gambio CSVs without downloading product images.",
    )

    val_parser = subparsers.add_parser("validate", help="Dry-run shortcut to validate a supplier CSV.")
    _add_common_options(val_parser)
    val_parser.add_argument("input_csv", help="Path to the supplier CSV file.")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        config = load_config(args.config).with_log_level(args.log_level)
    except (FileNotFoundError, ValueError, OSError) as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    _configure_logging(config.log_level)

    dry_run = args.command == "validate" or getattr(args, "dry_run", False)
    skip_images = getattr(args, "skip_images", False)

    try:
        summary = run_import(
            args.input_csv,
            args.output_dir,
            config,
            dry_run=dry_run,
            skip_images=skip_images,
        )
    except (FileNotFoundError, ValueError) as exc:
        logger.error("%s", exc)
        return 1
    except Exception as exc:  # pragma: no cover - defensive top-level guard
        logger.exception("Unexpected error: %s", exc)
        return 1

    print(
        f"Done ({'dry-run' if summary.dry_run else 'export'}): "
        f"{summary.total_rows} rows | "
        f"{summary.valid_articles} articles | "
        f"{summary.valid_variants} variants | "
        f"{summary.rejected_rows} rejected | "
        f"images: {summary.images_downloaded} ok, {summary.images_cached} cached, {summary.images_failed} failed"
    )
    return 0
