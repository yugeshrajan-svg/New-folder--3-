"""Optional local screenshot OCR and an explicit, editable review boundary."""

from __future__ import annotations

import csv
import io
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime, tzinfo
from pathlib import Path

from .csv_import import CSVImportError, CSVValidationReport
from .importers import (
    CORE_COLUMNS,
    _csv_rows,
    _report_from_rows,
    canonical_header,
)

MAX_IMAGE_BYTES = 25 * 1024 * 1024
MAX_IMAGE_PIXELS = 50_000_000
MAX_REVIEW_BYTES = 1024 * 1024


class OCRUnavailable(CSVImportError):
    """The optional local OCR engine is unavailable; manual review still works."""


@dataclass(frozen=True)
class OCRDraft:
    text: str
    engine: str
    notes: tuple[str, ...] = (
        "OCR can misread digits and labels. Review and correct every candidate before import.",
        "Use period_id, number, colour and size. A missing event time is marked collection time.",
        "Colour dots without text require manual transcription; colours are never inferred.",
    )


def find_tesseract(executable: str | Path | None = None) -> Path:
    """Locate a local Tesseract installation without downloading or starting a service."""
    if executable is not None:
        explicit = Path(executable).expanduser()
        located = str(explicit) if explicit.is_file() else shutil.which(str(executable))
        if not located:
            raise OCRUnavailable(
                "The configured Tesseract executable was not found. Choose its installed "
                "tesseract.exe or transcribe the screenshot in the review editor."
            )
        return Path(located).resolve()
    located = shutil.which("tesseract")
    if located:
        return Path(located).resolve()
    for base in (os.environ.get("PROGRAMFILES"), os.environ.get("LOCALAPPDATA")):
        if base:
            candidate = Path(base) / "Tesseract-OCR" / "tesseract.exe"
            if candidate.is_file():
                return candidate.resolve()
    raise OCRUnavailable(
        "Local OCR is not installed. Install the free Tesseract engine with English data "
        "and add it to PATH, or manually transcribe the image in the review editor. "
        "No screenshot has been uploaded or imported."
    )


def _check_image(path: Path) -> None:
    if path.suffix.casefold() not in {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff"}:
        raise CSVImportError("Screenshots must be PNG, JPEG, BMP or TIFF images")
    try:
        if path.stat().st_size > MAX_IMAGE_BYTES:
            raise CSVImportError("Screenshot exceeds the 25 MiB limit")
        with path.open("rb") as handle:
            signature = handle.read(8)
    except OSError as exc:
        raise CSVImportError(f"Cannot read screenshot: {exc}") from exc
    signatures = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"BM", b"II*\x00", b"MM\x00*")
    if not any(signature.startswith(prefix) for prefix in signatures):
        raise CSVImportError("The selected file is not a recognized screenshot image")
    # Read metadata without decoding the complete image or opening a GUI.
    try:
        from PySide6.QtGui import QImageReader

        reader = QImageReader(str(path))
        dimensions = reader.size()
        if not dimensions.isValid():
            raise CSVImportError("Screenshot image is damaged or unsupported")
        if dimensions.width() * dimensions.height() > MAX_IMAGE_PIXELS:
            raise CSVImportError("Screenshot exceeds the 50-million-pixel limit")
    except ImportError as exc:
        raise CSVImportError(
            "Install the project's PySide6 dependency to inspect screenshots"
        ) from exc


def extract_screenshot(
    path: str | Path,
    executable: str | Path | None = None,
) -> OCRDraft:
    """Return OCR text for human review; this operation never imports records."""
    image_path = Path(path).expanduser().resolve()
    _check_image(image_path)
    engine = find_tesseract(executable)
    try:
        completed = subprocess.run(
            [str(engine), str(image_path), "stdout", "-l", "eng", "--psm", "6"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=45,
            check=False,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except subprocess.TimeoutExpired as exc:
        raise CSVImportError(
            "Local OCR timed out after 45 seconds; crop or transcribe the image"
        ) from exc
    except OSError as exc:
        raise OCRUnavailable(f"Could not run local OCR: {exc}") from exc
    if completed.returncode:
        details = completed.stderr.strip()[:1500]
        raise CSVImportError(f"Local OCR failed (exit {completed.returncode}): {details}")
    text = completed.stdout.strip()
    if not text:
        raise CSVImportError("No text was recognized. Transcribe the image in the review editor.")
    if len(text.encode("utf-8")) > MAX_REVIEW_BYTES:
        raise CSVImportError("OCR text exceeds the 1 MiB review limit; crop the screenshot")
    return OCRDraft(text=text, engine=str(engine))


def _plain_ocr_rows(text: str):
    for line_number, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line:
            continue
        tokens = [token for token in re.split(r"\s+|\s*\|\s*", line) if token]
        canonical = {canonical_header(token) for token in tokens}
        if {"period_id", "number", "colour"}.issubset(canonical) and (
            "size" in canonical or {"big", "small"}.issubset(canonical)
        ):
            continue
        row = {}
        error = None
        if len(tokens) < 4 or re.fullmatch(r"[0-9]{1,64}", tokens[0]) is None:
            error = "Use one historical row per line: period_id number colour size"
        elif re.fullmatch(r"[0-9]", tokens[1]) is None:
            error = "The second field must be a single result digit from 0 to 9"
        else:
            row = {"period_id": tokens[0], "number": tokens[1]}
            remaining = tokens[2:]
            sizes = [token for token in remaining if token.casefold() in {"small", "big"}]
            if len(sizes) != 1:
                error = "An explicit small or big label is required exactly once"
            else:
                row["size"] = sizes[0]
                remaining.remove(sizes[0])
                # The optional ISO timestamp is recognized only after explicit labels.
                timestamp = next(
                    (
                        index
                        for index, token in enumerate(remaining)
                        if re.match(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", token)
                    ),
                    None,
                )
                if timestamp is not None:
                    row["timestamp"] = " ".join(remaining[timestamp:])
                    remaining = remaining[:timestamp]
                row["colour"] = "+".join(token for token in remaining if token != "+")
                if not remaining:
                    error = "An explicit colour label is required; colour dots need manual review"
        yield line_number, row, error


def parse_screenshot_text(
    text: str,
    *,
    source_name: str = "screenshot",
    naive_timezone: str | tzinfo = "UTC",
    collection_timestamp: datetime | None = None,
) -> CSVValidationReport:
    """Validate reviewed CSV/TSV or explicit whitespace-separated historical rows.

    Whitespace rows require period ID then result digit. Colour and big/small
    labels can appear in either order, optionally followed by an ISO timestamp.
    Unrecognized lines become visible issues rather than being silently dropped.
    """
    if not isinstance(text, str) or not text.strip():
        raise CSVImportError("Enter reviewed historical rows before validation")
    if len(text.encode("utf-8")) > MAX_REVIEW_BYTES:
        raise CSVImportError("Screenshot review text exceeds the 1 MiB limit")
    first = next(line for line in text.splitlines() if line.strip())
    has_delimited_header = False
    for delimiter in (",", ";", "\t"):
        try:
            header = next(csv.reader(io.StringIO(first), delimiter=delimiter, strict=True))
        except (csv.Error, StopIteration):
            continue
        if set(CORE_COLUMNS).issubset(map(canonical_header, header)):
            has_delimited_header = True
            break
    rows = _csv_rows(text) if has_delimited_header else _plain_ocr_rows(text)
    report = _report_from_rows(
        rows,
        source_name=source_name,
        naive_timezone=naive_timezone,
        collection_timestamp=collection_timestamp,
        max_rows=10_000,
        max_issues=1_000,
    )
    if report.total_rows == 0:
        raise CSVImportError(
            "No historical rows were found. Enter period, number, colour and size."
        )
    return report
