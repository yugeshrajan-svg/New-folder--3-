"""Visible history updates must not repeatedly autosize the entire table."""

import pytest
from PySide6.QtWidgets import QHeaderView, QStyledItemDelegate

from wingo_ai_research.ui.main_window import _fill, _table


class CountingDelegate(QStyledItemDelegate):
    def __init__(self, parent):
        super().__init__(parent)
        self.calls = 0

    def sizeHint(self, option, index):
        self.calls += 1
        return super().sizeHint(option, index)


@pytest.mark.parametrize("row_count", [80, 500])
def test_refresh_with_geometry_observers_has_linear_sizing_work(qtbot, row_count):
    table = _table(["Period", "Number", "Colour", "Size", "Timestamp", "Source"])
    qtbot.addWidget(table)
    table.resize(700, 400)
    delegate = CountingDelegate(table)
    table.setItemDelegate(delegate)
    table.show()
    qtbot.wait(20)
    header = table.horizontalHeader()
    # Accessibility/layout consumers ask for geometry during dataChanged, as
    # observed in the stalled Windows executable's QTableView::visualRect stack.
    table.model().dataChanged.connect(lambda *_: header.length())
    rows = [(str(i), "7", "green", "big", "2026-12-20 00:00:00", "recorded history")
            for i in range(row_count)]
    delegate.calls = 0
    _fill(table, rows)
    header.length()
    assert delegate.calls < len(rows) * table.columnCount() * 12
    assert table.rowCount() == len(rows)
    assert table.item(row_count - 1, 0).text() == str(row_count - 1)
    assert table.updatesEnabled()
    assert header.sectionResizeMode(0) == QHeaderView.ResizeMode.ResizeToContents


def test_failed_refresh_restores_update_sort_and_resize_settings(qtbot):
    table = _table(["Period", "Value"])
    qtbot.addWidget(table)
    header = table.horizontalHeader()
    header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
    table.setSortingEnabled(True)

    class Broken:
        def __str__(self):
            raise ValueError("Controlled formatting failure")

    with pytest.raises(ValueError, match="Controlled"):
        _fill(table, [("1", Broken())])
    assert table.updatesEnabled()
    assert table.isSortingEnabled()
    assert header.sectionResizeMode(0) == QHeaderView.ResizeMode.ResizeToContents
    assert header.sectionResizeMode(1) == QHeaderView.ResizeMode.Interactive
