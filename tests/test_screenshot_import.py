import subprocess
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from wingo_ai_research.csv_import import CSVImportError
from wingo_ai_research.screenshot_import import (
    OCRUnavailable,
    extract_screenshot,
    find_tesseract,
    parse_screenshot_text,
)

NOW = datetime(2026, 12, 16, tzinfo=UTC)


def test_plain_ocr_rows_keep_size_colour_and_provenance():
    report = parse_screenshot_text(
        "Period Number Color Big/Small\n000123 5 green+violet Big\n000124 2 small red",
        source_name="capture.png",
        collection_timestamp=NOW,
    )
    assert report.is_valid
    assert report.total_rows == 2
    assert report.records[0].period_id == "000123"
    assert report.records[0].timestamp_kind == "collection"
    assert report.records[0].data_source == "capture.png"
    assert report.records[1].colour == "red"


def test_explicit_timestamp_and_combined_colour_words():
    report = parse_screenshot_text(
        "123 0 red violet small 2026-12-16T09:00:00+05:30", collection_timestamp=NOW
    )
    assert report.is_valid
    assert report.records[0].colour == "red+violet"
    assert report.records[0].timestamp_kind == "event"
    assert report.records[0].timestamp.hour == 3


def test_ocr_spaced_colour_combination_remains_explicit():
    report = parse_screenshot_text("123 0 red + violet small", collection_timestamp=NOW)
    assert report.is_valid
    assert report.records[0].colour == "red+violet"


def test_ocr_ambiguities_remain_visible_issues_and_are_never_corrected_automatically():
    report = parse_screenshot_text(
        "Header with unrelated text\nOO123 5 green big\n"
        "123 S green big\n124 2 small\n125 2 red big",
        collection_timestamp=NOW,
    )
    assert report.invalid_rows == 4
    assert report.valid_rows == 1
    assert report.records[0].period_id == "125"


def test_screenshot_review_csv_accepts_metadata_and_no_time():
    report = parse_screenshot_text(
        "period_id,number,colour,size\n001,5,green+violet,big", collection_timestamp=NOW
    )
    assert report.is_valid
    assert report.records[0].timestamp == NOW


@pytest.mark.parametrize("text", ["", "  \n", "Period Number Color Big/Small"])
def test_empty_review_has_actionable_error(text):
    with pytest.raises(CSVImportError):
        parse_screenshot_text(text)


def test_ocr_engine_is_optional_and_missing_config_is_actionable(tmp_path):
    with pytest.raises(OCRUnavailable, match="configured Tesseract"):
        find_tesseract(tmp_path / "missing-engine.exe")


def test_ocr_subprocess_is_local_bounded_and_returns_review_draft(monkeypatch, tmp_path):
    image = tmp_path / "capture.png"
    engine = tmp_path / "tesseract.exe"
    engine.touch()
    monkeypatch.setattr("wingo_ai_research.screenshot_import._check_image", lambda path: None)
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(returncode=0, stdout="123 5 green big", stderr="")

    monkeypatch.setattr("wingo_ai_research.screenshot_import.subprocess.run", run)
    draft = extract_screenshot(image, executable=engine)
    assert draft.text == "123 5 green big"
    assert "Review" in draft.notes[0]
    assert calls[0][0][1:3] == [str(image.resolve()), "stdout"]
    assert calls[0][1]["timeout"] == 45
    assert "shell" not in calls[0][1]
    assert not list(tmp_path.glob("*.sqlite3"))


def test_ocr_timeout_and_engine_failure_are_graceful(monkeypatch, tmp_path):
    engine = tmp_path / "tesseract.exe"
    engine.touch()
    monkeypatch.setattr("wingo_ai_research.screenshot_import._check_image", lambda path: None)

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("tesseract", 45)

    monkeypatch.setattr("wingo_ai_research.screenshot_import.subprocess.run", timeout)
    with pytest.raises(CSVImportError, match="timed out"):
        extract_screenshot(tmp_path / "image.png", executable=engine)
    monkeypatch.setattr(
        "wingo_ai_research.screenshot_import.subprocess.run",
        lambda *args, **kwargs: SimpleNamespace(returncode=1, stdout="", stderr="bad image"),
    )
    with pytest.raises(CSVImportError, match="bad image"):
        extract_screenshot(tmp_path / "image.png", executable=engine)


def test_fake_image_rejected_before_ocr_launch(tmp_path):
    path = tmp_path / "fake.png"
    path.write_bytes(b"not an image")
    with pytest.raises(CSVImportError, match="not a recognized"):
        extract_screenshot(path)
