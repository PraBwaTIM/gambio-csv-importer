"""Resilient concurrent product image downloader with retries and integrity checks."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence
import logging
import os
import re
import time

import requests

from .config import ImageConfig
from .parser import SupplierRow

logger = logging.getLogger(__name__)

_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9_-]+")
_TRANSIENT_STATUS_CODES = {429, 500, 502, 503, 504}
_KNOWN_EXTENSIONS = (".jpg", ".png", ".webp", ".gif")


@dataclass(frozen=True, slots=True)
class ImageDownloadResult:
    """Outcome record for a single product image URL download attempt."""

    sku: str
    url: str
    local_filename: str
    status: str  # "downloaded" | "cached" | "failed"
    bytes_written: int = 0
    error: str = ""


def detect_image_extension(data: bytes) -> str | None:
    """Detect image file format strictly from magic-byte signatures."""
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


def sanitize_sku_for_filename(sku: str) -> str:
    cleaned = _SAFE_NAME_RE.sub("_", sku.strip()).strip("_").lower()
    return cleaned or "item"


def build_image_filename(sku: str, index: int, ext: str) -> str:
    """Generate a deterministic, filesystem-safe filename for Gambio product images."""
    safe_sku = sanitize_sku_for_filename(sku)
    normalized_ext = ext if ext.startswith(".") else f".{ext}"
    return f"{safe_sku}_{index:02d}{normalized_ext.lower()}"


def _find_cached_file(image_dir: Path, sku: str, index: int) -> Path | None:
    safe_sku = sanitize_sku_for_filename(sku)
    for ext in _KNOWN_EXTENSIONS:
        candidate = image_dir / f"{safe_sku}_{index:02d}{ext}"
        if candidate.is_file() and candidate.stat().st_size > 0:
            return candidate
    return None


def _download_single_image(
    sku: str,
    index: int,
    url: str,
    image_dir: Path,
    config: ImageConfig,
) -> tuple[int, ImageDownloadResult]:
    if not config.overwrite:
        cached = _find_cached_file(image_dir, sku, index)
        if cached is not None:
            logger.debug("Using cached image %s for SKU %s", cached.name, sku)
            return index, ImageDownloadResult(
                sku=sku,
                url=url,
                local_filename=cached.name,
                status="cached",
                bytes_written=cached.stat().st_size,
            )

    last_error = ""
    allowed_types = set(config.allowed_content_types)

    for attempt in range(config.max_retries + 1):
        try:
            with requests.get(
                url,
                stream=True,
                timeout=config.timeout_seconds,
                headers={"User-Agent": "GambioCSVImporter/1.0"},
            ) as response:
                status_code = response.status_code
                if status_code >= 400:
                    last_error = f"HTTP {status_code}"
                    if status_code in _TRANSIENT_STATUS_CODES and attempt < config.max_retries:
                        logger.warning(
                            "Transient error (%s) for %s [SKU=%s], retry %d/%d",
                            last_error,
                            url,
                            sku,
                            attempt + 1,
                            config.max_retries,
                        )
                        time.sleep(config.retry_backoff_seconds * (2 ** attempt))
                        continue
                    logger.warning("Failed to download image %s [SKU=%s]: %s", url, sku, last_error)
                    return index, ImageDownloadResult(sku=sku, url=url, local_filename="", status="failed", error=last_error)

                content_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                if content_type and allowed_types and content_type not in allowed_types:
                    err = f"Disallowed Content-Type: {content_type!r}"
                    logger.warning("Rejected image %s [SKU=%s]: %s", url, sku, err)
                    return index, ImageDownloadResult(sku=sku, url=url, local_filename="", status="failed", error=err)

                buf = bytearray()
                for chunk in response.iter_content(chunk_size=16384):
                    if not chunk:
                        continue
                    buf.extend(chunk)
                    if len(buf) > config.max_size_bytes:
                        err = f"Image exceeds max_size_bytes ({config.max_size_bytes})"
                        logger.warning("Rejected oversized image %s [SKU=%s]: %s", url, sku, err)
                        return index, ImageDownloadResult(sku=sku, url=url, local_filename="", status="failed", error=err)

                raw_bytes = bytes(buf)
                ext = detect_image_extension(raw_bytes)
                if ext is None:
                    err = "Invalid or unrecognized image binary header"
                    logger.warning("Rejected invalid image %s [SKU=%s]: %s", url, sku, err)
                    return index, ImageDownloadResult(sku=sku, url=url, local_filename="", status="failed", error=err)

                filename = build_image_filename(sku, index, ext)
                target_path = image_dir / filename
                tmp_path = image_dir / f".{filename}.part"
                tmp_path.write_bytes(raw_bytes)
                os.replace(tmp_path, target_path)

                logger.info("Downloaded %s -> %s (%d bytes)", url, filename, len(raw_bytes))
                return index, ImageDownloadResult(
                    sku=sku,
                    url=url,
                    local_filename=filename,
                    status="downloaded",
                    bytes_written=len(raw_bytes),
                )
        except (requests.Timeout, requests.ConnectionError, requests.RequestException, OSError) as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            if attempt < config.max_retries:
                logger.warning(
                    "Network error (%s) for %s [SKU=%s], retry %d/%d",
                    last_error,
                    url,
                    sku,
                    attempt + 1,
                    config.max_retries,
                )
                time.sleep(config.retry_backoff_seconds * (2 ** attempt))
                continue
            logger.warning("Failed to download image %s [SKU=%s]: %s", url, sku, last_error)
            return index, ImageDownloadResult(sku=sku, url=url, local_filename="", status="failed", error=last_error)

    return index, ImageDownloadResult(sku=sku, url=url, local_filename="", status="failed", error=last_error or "Unknown error")


def download_catalog_images(
    rows: Sequence[SupplierRow],
    image_dir: str | Path,
    config: ImageConfig,
) -> tuple[dict[str, list[str]], list[ImageDownloadResult]]:
    """Download all product/variant images concurrently without failing on broken URLs."""
    dest = Path(image_dir)
    dest.mkdir(parents=True, exist_ok=True)

    tasks: list[tuple[str, int, str]] = []
    for row in rows:
        for idx, url in enumerate(row.image_urls, start=1):
            tasks.append((row.sku, idx, url))

    if not tasks:
        return {}, []

    per_sku: dict[str, list[tuple[int, str]]] = {}
    results: list[ImageDownloadResult] = []

    with ThreadPoolExecutor(max_workers=config.max_workers) as executor:
        future_map = {
            executor.submit(_download_single_image, sku, idx, url, dest, config): (sku, idx, url)
            for sku, idx, url in tasks
        }
        for future in as_completed(future_map):
            sku, idx, url = future_map[future]
            try:
                res_idx, outcome = future.result()
            except Exception as exc:  # pragma: no cover - defensive guard
                logger.warning("Unexpected download error for %s [SKU=%s]: %s", url, sku, exc)
                outcome = ImageDownloadResult(sku=sku, url=url, local_filename="", status="failed", error=str(exc))
                res_idx = idx
            results.append(outcome)
            if outcome.local_filename:
                per_sku.setdefault(sku, []).append((res_idx, outcome.local_filename))

    # Preserve original image order per SKU.
    image_map: dict[str, list[str]] = {
        sku: [fname for _, fname in sorted(entries, key=lambda pair: pair[0])]
        for sku, entries in per_sku.items()
    }
    results.sort(key=lambda r: (r.sku, r.url))
    return image_map, results
