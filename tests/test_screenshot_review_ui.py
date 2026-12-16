from PySide6.QtGui import QImage

from wingo_ai_research.ui.screenshot_review import ScreenshotReview


def test_manual_review_works_when_local_ocr_is_unavailable(qtbot, tmp_path, monkeypatch):
    image = QImage(320, 80, QImage.Format.Format_RGB32)
    image.fill(0xFFFFFF)
    path = tmp_path / "history.png"
    assert image.save(str(path))

    def no_engine(*args, **kwargs):
        raise ValueError("Local Tesseract is unavailable")

    monkeypatch.setattr("wingo_ai_research.ui.screenshot_review.extract_screenshot", no_engine)
    review = ScreenshotReview(path)
    qtbot.addWidget(review)
    review.run_ocr()
    qtbot.waitUntil(lambda: not review._busy, timeout=10_000)
    assert "transcribe rows manually" in review.status.text()
    review.editor.setPlainText("period_id,number,colour,size\n0002,8,red,big\n")
    review.validate_review()
    assert review.report.valid_rows == 1
    assert review.report.records[0].timestamp_kind == "collection"
    assert review.report.records[0].data_source == "history.png"
    assert not list(tmp_path.glob("*.sqlite3"))
