"""Controls and status for the local offline research workflow."""

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


def _status_label(text: str, style: str = "") -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    if style:
        label.setObjectName(style)
    return label


class ResearchSessionPanel(QFrame):
    """Present session controls while the application owns workflow state."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("card")
        self._errors: dict[str, str] = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(15, 11, 15, 11)
        layout.setSpacing(8)

        header = QHBoxLayout()
        self.session = _status_label("Stopped", "sessionStatus")
        self.session.setWordWrap(False)
        header.addWidget(self.session)
        self.source = _status_label("", "muted")
        header.addWidget(self.source, 1)
        self.dashboard_button = QPushButton("Open floating dashboard")
        self.start_button = QPushButton("Start simulator")
        self.stop_button = QPushButton("Stop session")
        self.stop_button.setObjectName("stopSession")
        self.history_button = QPushButton("Recorded history")
        self.history_button.hide()
        self.setup_button = QPushButton("Set up Chrome")
        self.setup_button.setObjectName("primary")
        for button in (self.history_button, self.start_button, self.stop_button, self.setup_button):
            header.addWidget(button)
        layout.addLayout(header)

        self.details = QWidget()
        self.details.setObjectName("sessionDetails")
        states = QGridLayout(self.details)
        states.setContentsMargins(0, 5, 0, 0)
        states.setHorizontalSpacing(24)
        states.setVerticalSpacing(2)
        self.connection = _status_label("Stopped")
        self.database = _status_label("Opening SQLite…")
        self.training = _status_label("Checking saved state…")
        for column, (caption, value) in enumerate(
            (
                ("Connection", self.connection),
                ("Database", self.database),
                ("Training", self.training),
            )
        ):
            states.setColumnStretch(column, 1)
            states.addWidget(_status_label(caption, "muted"), 0, column)
            states.addWidget(value, 1, column, Qt.AlignmentFlag.AlignTop)
        self.automatic = QCheckBox("Automatic training")
        states.addWidget(self.automatic, 0, 3, 2, 1)
        layout.addWidget(self.details)

        notices = QHBoxLayout()
        self.error = _status_label("", "staleNotice")
        self.error.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        notices.addWidget(self.error, 1)
        self.dismiss_button = QPushButton("Dismiss")
        self.dismiss_button.clicked.connect(self.clear_errors)
        notices.addWidget(self.dismiss_button, alignment=Qt.AlignmentFlag.AlignTop)
        layout.addLayout(notices)
        self.clear_errors()
        self.set_session("Stopped", can_start=False, can_stop=False)

    def set_session(self, status: str, *, can_start: bool, can_stop: bool) -> None:
        self.session.setText(status)
        if self.session.property("active") != (status == "Active"):
            self.session.setProperty("active", status == "Active")
            self.session.style().unpolish(self.session)
            self.session.style().polish(self.session)
        self.start_button.setVisible(not can_stop or can_start)
        self.stop_button.setVisible(can_stop)
        self.start_button.setEnabled(can_start)
        self.stop_button.setEnabled(can_stop)

    def set_automatic(self, enabled: bool) -> None:
        with QSignalBlocker(self.automatic):
            self.automatic.setChecked(enabled)

    def set_error(self, kind: str, message: str) -> None:
        """Show one current problem per area. An empty message means it recovered."""
        if message:
            self._errors[kind] = message
        else:
            self._errors.pop(kind, None)
        self._show_errors()

    def clear_errors(self) -> None:
        self._errors.clear()
        self._show_errors()

    def _show_errors(self) -> None:
        self.error.setText("\n".join(self._errors.values()))
        self.error.setVisible(bool(self._errors))
        self.dismiss_button.setVisible(bool(self._errors))
