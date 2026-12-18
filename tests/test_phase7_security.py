"""Phase 7F security checks found by the static scan."""

import sqlite3

from wingo_ai_research.database import HistoryRepository
from wingo_ai_research.diagnostics import diagnostics


def test_diagnostics_count_tables_with_any_name(tmp_path):
    """A damaged or foreign file can hold a table whose name contains a quote."""
    repository = HistoryRepository(tmp_path / "history.sqlite3")
    repository.initialize()
    with sqlite3.connect(repository.path) as connection:
        connection.execute('CREATE TABLE "odd"" name" (value)')
        connection.execute('INSERT INTO "odd"" name" VALUES (1), (2)')
    connection.close()

    sizes = diagnostics(repository)["database"]["tables"]

    assert sizes['odd" name'] == 2
