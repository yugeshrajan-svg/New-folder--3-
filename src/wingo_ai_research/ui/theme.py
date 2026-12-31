"""Shared colours, type scale and QSS for the desktop app's dark/light themes."""

from __future__ import annotations

SPACING_XS = 4
SPACING_SM = 8
SPACING_MD = 12
SPACING_LG = 20

FONT_FAMILY = "Segoe UI, -apple-system, Helvetica Neue, Arial, sans-serif"

_DARK = {
    "bg": "#15181f",
    "surface": "#1c212b",
    "surface_alt": "#242a36",
    "border": "#323a48",
    "text": "#e7ebf2",
    "muted": "#8ea0b8",
    "accent": "#4f8cff",
    "accent_text": "#ffffff",
    "good": "#53c28b",
    "warn": "#e9b96d",
    "bad": "#e0637a",
    "nav_active": "#2a3444",
}

_LIGHT = {
    "bg": "#f3f5f8",
    "surface": "#ffffff",
    "surface_alt": "#eef1f6",
    "border": "#d6dce4",
    "text": "#1b2330",
    "muted": "#5c6b80",
    "accent": "#2f6fe0",
    "accent_text": "#ffffff",
    "good": "#2f8f5b",
    "warn": "#a36a1d",
    "bad": "#c23a53",
    "nav_active": "#e3ebfb",
}


def palette(dark: bool = True) -> dict:
    return _DARK if dark else _LIGHT


def stylesheet(dark: bool = True) -> str:
    c = palette(dark)
    return f"""
    * {{
        font-family: {FONT_FAMILY};
        color: {c["text"]};
    }}
    QMainWindow, QDialog, QWidget#navShell {{
        background: {c["bg"]};
    }}
    QWidget {{
        background: transparent;
    }}
    QLabel#title {{
        font-size: 16px;
        font-weight: 600;
    }}
    QLabel#modeBadge {{
        background: {c["surface_alt"]};
        border: 1px solid {c["border"]};
        border-radius: 4px;
        padding: 2px 8px;
        font-size: 10px;
        color: {c["muted"]};
        letter-spacing: 1px;
    }}
    QLabel#muted {{
        color: {c["muted"]};
        font-size: 11px;
    }}
    QLabel#eyebrow {{
        color: {c["muted"]};
        font-size: 10px;
        letter-spacing: 1px;
    }}
    QLabel#sectionTitle {{
        font-size: 13px;
        font-weight: 600;
        color: {c["text"]};
    }}
    QLabel#metricSmall {{
        font-size: 15px;
        font-weight: 600;
    }}
    QLabel#resultDetail {{
        font-size: 20px;
        font-weight: 600;
    }}
    QFrame#card, QFrame#predictionCard, QFrame#collectionSetup, QScrollArea {{
        background: {c["surface"]};
        border: 1px solid {c["border"]};
        border-radius: 8px;
    }}
    QFrame#predictionCard {{
        padding: 2px;
    }}
    QLabel#predictionHeading {{
        color: {c["muted"]};
        font-size: 10px;
        letter-spacing: 1px;
    }}
    QLabel#predictionValue {{
        font-size: 18px;
        font-weight: 600;
    }}
    QLabel#predictionCaption {{
        color: {c["muted"]};
        font-size: 10px;
    }}
    QTabWidget::pane {{
        border: 1px solid {c["border"]};
        border-radius: 6px;
        background: {c["surface"]};
    }}
    QTabBar::tab {{
        background: transparent;
        color: {c["muted"]};
        padding: 6px 14px;
        border: none;
    }}
    QTabBar::tab:selected {{
        color: {c["text"]};
        border-bottom: 2px solid {c["accent"]};
    }}
    QPushButton {{
        background: {c["surface_alt"]};
        border: 1px solid {c["border"]};
        border-radius: 6px;
        padding: 6px 12px;
    }}
    QPushButton:hover {{
        border-color: {c["accent"]};
    }}
    QPushButton#primary {{
        background: {c["accent"]};
        color: {c["accent_text"]};
        border: none;
        font-weight: 600;
    }}
    QPushButton#navButton {{
        text-align: left;
        border: none;
        border-radius: 6px;
        padding: 10px 14px;
        background: transparent;
        color: {c["muted"]};
        font-size: 13px;
    }}
    QPushButton#navButton:hover {{
        background: {c["surface_alt"]};
        color: {c["text"]};
    }}
    QPushButton#navButton:checked {{
        background: {c["nav_active"]};
        color: {c["text"]};
        font-weight: 600;
    }}
    QWidget#navRail {{
        background: {c["surface"]};
        border-right: 1px solid {c["border"]};
    }}
    QLineEdit, QComboBox, QPlainTextEdit {{
        background: {c["surface"]};
        border: 1px solid {c["border"]};
        border-radius: 6px;
        padding: 4px 6px;
    }}
    QTableWidget {{
        background: {c["surface"]};
        gridline-color: {c["border"]};
        border: 1px solid {c["border"]};
        border-radius: 6px;
    }}
    QHeaderView::section {{
        background: {c["surface_alt"]};
        color: {c["muted"]};
        border: none;
        border-bottom: 1px solid {c["border"]};
        padding: 4px 6px;
        font-size: 11px;
    }}
    QCheckBox, QRadioButton {{
        spacing: 6px;
    }}
    """


def apply_theme(app, dark: bool = True) -> None:
    app.setStyleSheet(stylesheet(dark))
