"""Automated pytest suite for the Gambio supplier CSV ETL importer."""

from __future__ import annotations

import csv
import json
import subprocess
import sys
import threading
import time
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from gambio_importer.config import ImageConfig, ImporterConfig, load_config
from gambio_importer.image_downloader import detect_image_extension, download_catalog_images
from gambio_importer.parser import (
    SupplierRow,
    parse_categories,
    parse_decimal,
    parse_image_urls,
    parse_supplier_csv,
)
from gambio_importer.pipeline import run_import
from gambio_importer.validator import validate_catalog

# Minimal valid PNG and JPEG headers for binary integrity checks.
VALID_PNG = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    b"\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)
VALID_JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"


@pytest.fixture()
def image_server() -> tuple[str, dict[str, int]]:
    """Spin up a local HTTP server simulating valid, flaky, 404, fake-HTML, and slow image URLs."""
    hits: dict[str, int] = {}
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            with lock:
                hits[self.path] = hits.get(self.path, 0) + 1
                count = hits[self.path]

            if self.path == "/valid.png":
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(VALID_PNG)))
                self.end_headers()
                self.wfile.write(VALID_PNG)
            elif self.path == "/valid.jpg":
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(VALID_JPEG)))
                self.end_headers()
                self.wfile.write(VALID_JPEG)
            elif self.path == "/flaky.png":
                if count == 1:
                    self.send_response(500)
                    self.end_headers()
                    self.wfile.write(b"temporary error")
                else:
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Content-Length", str(len(VALID_PNG)))
                    self.end_headers()
                    self.wfile.write(VALID_PNG)
            elif self.path == "/html_fake.jpg":
                body = b"<html><body>Not an image</body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/bad_magic.png":
                body = b"definitely not png bytes"
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/slow.png":
                time.sleep(0.8)
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.end_headers()
                self.wfile.write(VALID_PNG)
            else:
                self.send_response(404)
                self.end_headers()
                self.wfile.write(b"not found")

        def log_message(self, format: str, *args: object) -> None:
            return  # Keep pytest output clean.

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}", hits
    finally:
        server.shutdown()
        server.server_close()


def test_price_and_category_parsing() -> None:
    assert parse_decimal("1.249,90 €") == Decimal("1249.90")
    assert parse_decimal("49,90") == Decimal("49.90")
    assert parse_decimal("1,249.90") == Decimal("1249.90")
    assert parse_decimal("19.99") == Decimal("19.99")
    assert parse_decimal("") is None
    assert parse_decimal("invalid") is None

    assert parse_categories("Elektronik > Audio > Kopfhörer", ">") == (
        "Elektronik",
        "Audio",
        "Kopfhörer",
    )
    assert parse_image_urls("https://a/1.jpg | https://a/2.png | https://a/1.jpg", "|") == (
        "https://a/1.jpg",
        "https://a/2.png",
    )
    assert detect_image_extension(VALID_PNG) == ".png"
    assert detect_image_extension(VALID_JPEG) == ".jpg"
    assert detect_image_extension(b"<html>fake</html>") is None


def test_validation_rules_and_duplicate_sku_handling() -> None:
    config = load_config(PROJECT_ROOT / "config.example.toml")
    catalog = parse_supplier_csv(PROJECT_ROOT / "examples" / "supplier_sample.csv", config)
    result = validate_catalog(catalog)

    assert [a.sku for a in result.valid_articles] == ["ART-1001", "ART-1002"]
    assert [v.sku for v in result.valid_variants] == ["ART-1001-BLK", "ART-1001-SLV"]
    assert len(result.rejected_rows) == 3  # duplicate ART-1002, missing title ART-1003, orphan ORPHAN-1

    # Malformed ftp:// URL should be filtered with WARNING while keeping ART-1001 valid.
    art1 = result.valid_articles[0]
    assert art1.image_urls == ("https://example.invalid/art1001_main.jpg",)
    warnings = [i for i in result.issues if i.severity == "WARNING" and i.sku == "ART-1001"]
    assert len(warnings) == 1
    assert "ftp://bad-protocol.example" in warnings[0].message

    errors = [i for i in result.issues if i.severity == "ERROR"]
    assert any("Duplicate SKU" in e.message and e.sku == "ART-1002" for e in errors)
    assert any("title" == e.field and e.sku == "ART-1003" for e in errors)
    assert any("Parent SKU" in e.message and e.sku == "ORPHAN-1" for e in errors)


def test_image_downloader_with_local_http_server(
    tmp_path: Path, image_server: tuple[str, dict[str, int]]
) -> None:
    base_url, hits = image_server
    img_dir = tmp_path / "images"
    img_cfg = ImageConfig(
        timeout_seconds=0.3,
        max_retries=2,
        retry_backoff_seconds=0.05,
        max_workers=3,
        overwrite=False,
    )

    row = SupplierRow(
        row_number=2,
        sku="SKU-100",
        parent_sku="",
        title="Test Item",
        short_description="",
        description="",
        price=Decimal("10.00"),
        stock=5,
        weight=Decimal("0.50"),
        ean="",
        manufacturer="",
        categories=(),
        image_urls=(
            f"{base_url}/valid.png",
            f"{base_url}/valid.jpg",
            f"{base_url}/flaky.png",
            f"{base_url}/missing.jpg",
            f"{base_url}/html_fake.jpg",
            f"{base_url}/bad_magic.png",
            f"{base_url}/slow.png",
        ),
        variant_attribute="",
        variant_value="",
        active=True,
    )

    image_map, results = download_catalog_images([row], img_dir, img_cfg)
    assert image_map["SKU-100"] == ["sku-100_01.png", "sku-100_02.jpg", "sku-100_03.png"]
    assert hits["/flaky.png"] == 2  # Failed once (500), succeeded on retry (200).

    by_url = {r.url: r for r in results}
    assert by_url[f"{base_url}/valid.png"].status == "downloaded"
    assert by_url[f"{base_url}/valid.jpg"].status == "downloaded"
    assert by_url[f"{base_url}/flaky.png"].status == "downloaded"
    assert by_url[f"{base_url}/missing.jpg"].status == "failed"
    assert "404" in by_url[f"{base_url}/missing.jpg"].error
    assert by_url[f"{base_url}/html_fake.jpg"].status == "failed"
    assert by_url[f"{base_url}/bad_magic.png"].status == "failed"
    assert by_url[f"{base_url}/slow.png"].status == "failed"

    # Re-run with overwrite=False should serve cached files without hitting /valid.png again.
    prev_valid_hits = hits["/valid.png"]
    row_cached = SupplierRow(
        **{**{f: getattr(row, f) for f in row.__dataclass_fields__}, "image_urls": (f"{base_url}/valid.png",)}
    )
    image_map2, results2 = download_catalog_images([row_cached], img_dir, img_cfg)
    assert image_map2["SKU-100"] == ["sku-100_01.png"]
    assert results2[0].status == "cached"
    assert hits["/valid.png"] == prev_valid_hits


def test_full_pipeline_exports_gambio_csvs_and_reports(
    tmp_path: Path, image_server: tuple[str, dict[str, int]]
) -> None:
    base_url, _ = image_server
    src_csv = tmp_path / "supplier.csv"
    src_csv.write_text(
        "sku;parent_sku;title;short_description;description;price;stock;weight;ean;manufacturer;categories;image_urls;variant_attribute;variant_value;active\n"
        f"P-1;;Kopfhörer;Kurztext;Beschreibung;99,90 €;12;0,3;4001;BrandA;Elektronik > Audio;{base_url}/valid.png|{base_url}/missing.jpg;;;ja\n"
        f"P-1-ROT;P-1;;;;99,90 €;6;0,3;4002;BrandA;;{base_url}/valid.jpg;Farbe;Rot;1\n",
        encoding="utf-8-sig",
    )

    out_dir = tmp_path / "export"
    config = ImporterConfig(
        images=ImageConfig(timeout_seconds=1.0, max_retries=1, retry_backoff_seconds=0.02, max_workers=2)
    )
    summary = run_import(src_csv, out_dir, config)

    assert summary.valid_articles == 1
    assert summary.valid_variants == 1
    assert summary.rejected_rows == 0
    assert summary.images_downloaded == 2
    assert summary.images_failed == 1

    # Verify Gambio products CSV structure and mapped values.
    prod_csv = out_dir / "gambio_products.csv"
    assert prod_csv.is_file()
    with prod_csv.open("r", encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh, delimiter=";"))
    assert len(rows) == 1
    assert rows[0]["XTSOL"] == "XTSOL"
    assert rows[0]["p_model"] == "P-1"
    assert rows[0]["p_priceNoTax"] == "99.90"
    assert rows[0]["p_cat.0"] == "Elektronik"
    assert rows[0]["p_cat.1"] == "Audio"
    assert rows[0]["p_image"] == "p-1_01.png"
    assert (out_dir / "images" / "p-1_01.png").is_file()

    # Verify Gambio variants CSV.
    var_csv = out_dir / "gambio_variants.csv"
    assert var_csv.is_file()
    with var_csv.open("r", encoding="utf-8", newline="") as fh:
        vrows = list(csv.DictReader(fh, delimiter=";"))
    assert len(vrows) == 1
    assert vrows[0]["p_model"] == "P-1"
    assert vrows[0]["combi_model"] == "P-1-ROT"
    assert vrows[0]["property_name"] == "Farbe"
    assert vrows[0]["property_value"] == "Rot"
    assert vrows[0]["combi_image"] == "p-1-rot_01.jpg"
    assert (out_dir / "images" / "p-1-rot_01.jpg").is_file()

    # Verify audit reports include failed image URL.
    report_data = json.loads((out_dir / "import_report.json").read_text(encoding="utf-8"))
    assert report_data["counts"]["images_failed"] == 1
    assert len(report_data["failed_images"]) == 1
    assert "missing.jpg" in report_data["failed_images"][0]["url"]
    assert "Failed Image Downloads" in (out_dir / "import_report.txt").read_text(encoding="utf-8")


def test_dry_run_mode_writes_only_reports(tmp_path: Path) -> None:
    out_dir = tmp_path / "dry_out"
    config = load_config(PROJECT_ROOT / "config.example.toml")
    summary = run_import(PROJECT_ROOT / "examples" / "supplier_sample.csv", out_dir, config, dry_run=True)

    assert summary.dry_run is True
    assert summary.valid_articles == 2
    assert summary.valid_variants == 2
    assert summary.rejected_rows == 3
    assert (out_dir / "import_report.json").is_file()
    assert (out_dir / "import_report.txt").is_file()
    assert not (out_dir / "gambio_products.csv").exists()
    assert not (out_dir / "gambio_variants.csv").exists()
    assert not (out_dir / "images").exists()


def test_cli_validate_and_run_on_sample_csv(tmp_path: Path) -> None:
    script = PROJECT_ROOT / "import_gambio.py"
    cfg = PROJECT_ROOT / "config.example.toml"
    sample = PROJECT_ROOT / "examples" / "supplier_sample.csv"

    val_dir = tmp_path / "cli_val"
    res_val = subprocess.run(
        [sys.executable, str(script), "validate", str(sample), "--config", str(cfg), "--output-dir", str(val_dir)],
        capture_output=True,
        text=True,
        check=True,
        cwd=str(PROJECT_ROOT),
    )
    assert "Done (dry-run):" in res_val.stdout
    assert "2 articles | 2 variants | 3 rejected" in res_val.stdout
    assert (val_dir / "import_report.json").is_file()

    run_dir = tmp_path / "cli_run"
    res_run = subprocess.run(
        [
            sys.executable,
            str(script),
            "run",
            str(sample),
            "--config",
            str(cfg),
            "--output-dir",
            str(run_dir),
            "--skip-images",
        ],
        capture_output=True,
        text=True,
        check=True,
        cwd=str(PROJECT_ROOT),
    )
    assert "Done (export):" in res_run.stdout
    assert (run_dir / "gambio_products.csv").is_file()
    assert (run_dir / "gambio_variants.csv").is_file()
    assert (run_dir / "import_report.txt").is_file()
