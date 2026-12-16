"""Local image/OCR review. A screenshot is never committed automatically."""

from datetime import UTC, datetime
from pathlib import Path

from PySide6.QtCore import Qt, QThreadPool, QTimer, Slot
from PySide6.QtGui import QImageReader, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from ..screenshot_import import extract_screenshot, parse_screenshot_text
from .tasks import Job


class ScreenshotReview(QDialog):
    def __init__(self, path: Path, *, naive_timezone: str = "UTC", parent=None):
        super().__init__(parent)
        if path.stat().st_size > 32 * 1024 * 1024:
            raise ValueError("Screenshot exceeds the 32 MiB review limit.")
        reader = QImageReader(str(path))
        size = reader.size()
        if not size.isValid() or size.width() * size.height() > 40_000_000:
            raise ValueError("Invalid image or screenshot exceeds the 40 megapixel review limit.")
        image = reader.read()
        if image.isNull():
            raise ValueError(f"Cannot open screenshot: {reader.errorString()}")
        self.path = path
        self.naive_timezone = naive_timezone
        self.collection_timestamp = datetime.now(UTC)
        self.report = None
        self._busy = False
        self._job = None
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(1)
        self.setWindowTitle(f"Review screenshot · {path.name}")
        self.resize(980, 700)
        layout = QVBoxLayout(self)
        instruction = QLabel(
            "Review every extracted row against the image. Correct the text before validation. "
            "Missing event times use this capture's collection time and are labeled accordingly."
        )
        instruction.setWordWrap(True)
        layout.addWidget(instruction)
        content = QHBoxLayout()
        preview = QLabel()
        preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        preview.setPixmap(
            QPixmap.fromImage(image).scaled(
                440,
                460,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )
        content.addWidget(preview, 1)
        self.editor = QPlainTextEdit("period_id,number,colour,size\n")
        self.editor.setPlaceholderText("CSV or rows such as: 202612160001 5 green+violet Big")
        content.addWidget(self.editor, 1)
        layout.addLayout(content, 1)
        engine_controls = QHBoxLayout()
        self.engine_path = QLineEdit()
        self.engine_path.setPlaceholderText("Optional full path to tesseract.exe")
        self.ocr_button = QPushButton("Run local OCR")
        self.ocr_button.clicked.connect(self.run_ocr)
        engine_controls.addWidget(self.engine_path)
        engine_controls.addWidget(self.ocr_button)
        layout.addLayout(engine_controls)
        self.status = QLabel("Local OCR is optional. You can transcribe the image into the editor.")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Validate reviewed text")
        self.buttons.accepted.connect(self.validate_review)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        QTimer.singleShot(0, self.run_ocr)

    @Slot()
    def run_ocr(self):
        if self._busy:
            return
        self._busy = True
        self.ocr_button.setEnabled(False)
        self.buttons.setEnabled(False)
        self.editor.setEnabled(False)
        self.status.setText("Running local OCR…")
        executable = self.engine_path.text().strip() or None
        job = Job(lambda: extract_screenshot(self.path, executable=executable))
        self._job = job
        job.signals.succeeded.connect(self._show_draft)
        job.signals.failed.connect(self._ocr_failed)
        job.signals.finished.connect(self._finished)
        self.pool.start(job)

    @Slot(object)
    def _show_draft(self, draft):
        self.editor.setPlainText(draft.text)
        self.status.setText(
            f"{draft.engine}. {' '.join(draft.notes)} Review and correct every row."
        )

    @Slot(str)
    def _ocr_failed(self, message):
        self.status.setText(f"{message} You can transcribe rows manually in the editor.")

    @Slot()
    def _finished(self):
        self._busy = False
        self._job = None
        self.ocr_button.setEnabled(True)
        self.buttons.setEnabled(True)
        self.editor.setEnabled(True)

    @Slot()
    def validate_review(self):
        if self._busy:
            return
        try:
            report = parse_screenshot_text(
                self.editor.toPlainText(),
                source_name=self.path.name,
                naive_timezone=self.naive_timezone,
                collection_timestamp=self.collection_timestamp,
            )
            if not report.total_rows:
                raise ValueError("No result rows found. Add or correct rows before validation.")
            self.report = report
            self.accept()
        except (ValueError, OSError) as exc:
            self.status.setText(str(exc))

    def reject(self):
        if not self._busy:
            super().reject()

    def closeEvent(self, event):
        if self._busy:
            event.ignore()
        else:
            event.accept()
