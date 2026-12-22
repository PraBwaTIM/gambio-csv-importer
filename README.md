# Gambio CSV-Import für Lieferanten (Python ETL)

Repeatable, configurable Python 3.11+ ETL pipeline that reads supplier CSV files, validates articles/categories/variants, downloads and verifies product images from URLs (with retries and zero crashes on broken links), and exports Gambio-compatible CSV import files plus audit reports.

## Features

- **Configurable supplier column mapping:** Adjust delimiters, encoding, category/image separators, and header names in `config.toml` without editing Python code.
- **Locale-aware normalization:** Handles both German (`1.249,90 €`, `49,90`) and English (`1,249.90`, `49.90`) decimal formats, boolean flags (`ja`/`nein`/`1`/`0`), multi-level categories (`Elektronik > Audio > Kopfhörer`), and pipe-separated image URLs.
- **Strict validation & idempotency:** Rejects rows missing required fields, negative prices/stocks, duplicate SKUs (keeps first occurrence), and orphan variants whose `parent_sku` does not exist — while filtering malformed image URLs with warnings instead of crashing.
- **Resilient image pipeline:** Concurrent downloader (`ThreadPoolExecutor`) with exponential-backoff retries on transient HTTP 5xx/429/network errors, `Content-Type` filtering, binary magic-byte header verification (rejects HTML error pages disguised as HTTP 200), size limit, atomic temp-file writes, and deterministic SKU-based filenames (`art-1001_01.jpg`). Cached files are reused automatically on re-runs.
- **Gambio CSV exports:**
  - `gambio_products.csv` (`XTSOL`, `p_model`, `p_stock`, `p_weight`, `p_status`, `p_priceNoTax`, `p_tax`, `p_ean`, `p_manufacturer`, `p_name.<lang>`, `p_shortdesc.<lang>`, `p_desc.<lang>`, `p_cat.0..N`, `p_image`, `p_image.1..M`)
  - `gambio_variants.csv` (`p_model`, `combi_model`, `combi_ean`, `combi_quantity`, `combi_weight`, `combi_price`, `property_name`, `property_value`, `combi_image`, `combi_status`)
- **Audit reports:** Every run writes `import_report.json` and `import_report.txt` listing row counts, validation errors/warnings, and failed image URLs.

## Project Structure

```text
gambio-csv-importer/
├── import_gambio.py              # CLI entry point
├── config.example.toml           # Configurable TOML mapping & downloader settings
├── requirements.txt              # Runtime (requests) + test (pytest) deps
├── README.md                     # Setup, mapping, usage, and testing guide
├── LICENSE                       # MIT License
├── gambio_importer/
│   ├── __init__.py
│   ├── config.py                 # TOML loader & validation
│   ├── parser.py                 # CSV parser & DE/EN normalizers
│   ├── validator.py              # SKU, required-field, variant, URL validation
│   ├── image_downloader.py       # Concurrent downloader + magic-byte checks
│   ├── gambio_exporter.py        # Gambio CSV writers + JSON/TXT audit reports
│   ├── pipeline.py               # Orchestration (parse -> validate -> images -> export)
│   └── cli.py                    # argparse CLI (`run`, `validate`)
├── examples/
│   └── supplier_sample.csv       # Sample German supplier CSV with edge cases
└── tests/
    └── test_gambio_importer.py   # Automated pytest suite
```

## Installation

Requires **Python 3.11+**.

```bash
python3 -m venv .venv
source .venv/bin/activate        # On Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

## Configuration

Copy the example config and adapt `[columns]` to match your supplier's CSV headers:

```bash
cp config.example.toml config.toml
```

| Section | Key | Default | Description |
| --- | --- | --- | --- |
| `[source]` | `delimiter` | `";"` | Supplier CSV delimiter |
| `[source]` | `encoding` | `"utf-8-sig"` | Supplier CSV encoding |
| `[source]` | `category_separator` | `">"` | Hierarchy separator for category paths |
| `[source]` | `image_url_separator` | `"\|"` | Separator for multiple image URLs per row |
| `[gambio]` | `language_code` | `"de"` | Suffix for `p_name.<lang>`, `p_desc.<lang>` |
| `[gambio]` | `max_category_depth` | `4` | Number of `p_cat.0..` columns |
| `[gambio]` | `max_additional_images` | `5` | Number of `p_image.1..` columns |
| `[images]` | `timeout_seconds` | `10.0` | Per-request HTTP timeout |
| `[images]` | `max_retries` | `2` | Retries on transient errors (5xx/429/network) |
| `[images]` | `max_workers` | `4` | Parallel image download threads |
| `[images]` | `overwrite` | `false` | Reuse existing local images when `false` |

## Usage

### 1. Dry-run validation (recommended first step)

Validates the CSV and generates `import_report.json` / `import_report.txt` without downloading images or writing Gambio CSVs:

```bash
python import_gambio.py validate examples/supplier_sample.csv --config config.toml --output-dir output_dry
```

### 2. Full export with image downloads

```bash
python import_gambio.py run supplier.csv --config config.toml --output-dir output
```

### 3. Export CSVs without downloading images

```bash
python import_gambio.py run supplier.csv --config config.toml --output-dir output --skip-images
```

### 4. Override log level

```bash
python import_gambio.py run supplier.csv --config config.toml --output-dir output --log-level DEBUG
```

## Output Files

Inside `--output-dir`:
- `gambio_products.csv` — main Gambio article import file (import via Gambio Admin → Artikel → Import/Export).
- `gambio_variants.csv` — product combinations/variants CSV.
- `images/` — downloaded images named deterministically by SKU (`<sku>_01.jpg`, `<sku>_02.png`, ...), ready to upload to `images/product_images/original_images/`.
- `import_report.json` / `import_report.txt` — complete audit log of valid/rejected rows, validation warnings, and failed image URLs.

## Running Tests

```bash
pytest -v
```

Tests verify DE/EN price & category parsing, SKU deduplication & variant validation, concurrent image downloads against a local HTTP server (valid PNG/JPEG, retry on HTTP 500, HTTP 404 failure, fake HTML/bad magic-byte rejection, timeout handling, caching), full pipeline Gambio CSV exports, dry-run mode, and CLI subprocess execution.

## Adapting to a New Supplier Feed

To use this pipeline with a new supplier CSV export:
1. Inspect a sample CSV (10–20 rows) and verify your Gambio shop version (4.x / GX4).
2. Update `[columns]` and tax/status defaults in `config.toml`.
3. Run `validate` first to confirm zero unexpected mapping errors before running the full import.
