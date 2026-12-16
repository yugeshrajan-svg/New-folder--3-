"""Cross-module checks for preview, validation, and atomic SQLite imports."""

import csv
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from wingo_ai_research.csv_import import CSVImportError
from wingo_ai_research.database import HistoryRepository
from wingo_ai_research.service import ImportService, ValidationFailed


class ImportServiceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.database_path = self.root / "data" / "history.sqlite3"
        self.repository = HistoryRepository(self.database_path)
        self.service = ImportService(self.repository)

    def write_csv(self, rows, filename="history.csv"):
        path = self.root / filename
        with path.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["period_id", "number", "colour", "size", "timestamp"])
            writer.writerows(rows)
        return path

    @staticmethod
    def row(period="0001", number="1", timestamp="2026-12-16T01:00:00Z"):
        return [period, number, "green", "small", timestamp]

    def test_preview_does_not_create_database(self):
        path = self.write_csv([self.row()])
        preview = self.service.preview(path)
        self.assertEqual(len(preview.records), 1)
        self.assertFalse(self.database_path.exists())
        self.assertFalse(self.database_path.parent.exists())

    def test_invalid_default_import_writes_nothing_and_creates_no_database(self):
        path = self.write_csv([self.row(), self.row("0002", "12")])
        with self.assertRaises(ValidationFailed) as raised:
            self.service.import_csv(path)
        self.assertEqual(raised.exception.report.invalid_rows, 1)
        self.assertFalse(self.database_path.exists())
        self.assertFalse(self.database_path.parent.exists())

    def test_explicit_partial_import_writes_only_valid_records(self):
        path = self.write_csv([self.row(), self.row("0002", "12")])
        outcome = self.service.import_csv(path, allow_partial=True)
        self.assertEqual(outcome.validation.invalid_rows, 1)
        self.assertEqual(outcome.insertion.inserted, 1)
        self.assertEqual(self.repository.count_records(), 1)
        self.assertEqual(self.repository.fetch_records()[0].period_id, "0001")

    def test_duplicates_within_batch_and_across_imports_are_idempotent(self):
        path = self.write_csv([self.row(), self.row()])
        first = self.service.import_csv(path)
        second = self.service.import_csv(path)
        self.assertEqual((first.insertion.inserted, first.insertion.duplicates), (1, 1))
        self.assertEqual((second.insertion.inserted, second.insertion.duplicates), (0, 2))
        self.assertEqual(self.repository.count_records(), 1)

    def test_conflicting_period_does_not_overwrite_existing_result(self):
        self.service.import_csv(self.write_csv([self.row()], "first.csv"))
        conflict = self.service.import_csv(self.write_csv([self.row(number="3")], "conflict.csv"))
        self.assertEqual(conflict.insertion.conflicts, 1)
        self.assertEqual(conflict.insertion.inserted, 0)
        self.assertEqual(self.repository.fetch_records()[0].number, 1)

    def test_equivalent_timezone_offsets_are_duplicates(self):
        first = self.row(timestamp="2026-12-16T06:30:00+05:30")
        second = self.row(timestamp="2026-12-16T01:00:00Z")
        outcome = self.service.import_csv(self.write_csv([first, second]))
        self.assertEqual(outcome.insertion.inserted, 1)
        self.assertEqual(outcome.insertion.duplicates, 1)

    def test_invalid_followup_does_not_change_existing_database(self):
        self.service.import_csv(self.write_csv([self.row()], "valid.csv"))
        invalid = self.write_csv([self.row("0002"), self.row("0003", "bad")])
        with self.assertRaises(ValidationFailed):
            self.service.import_csv(invalid)
        self.assertEqual(self.repository.count_records(), 1)

    def test_malformed_headers_do_not_create_database(self):
        path = self.root / "malformed.csv"
        path.write_text("period,period_id,number\n1,1,3\n", encoding="utf-8")
        with self.assertRaises(CSVImportError):
            self.service.import_csv(path)
        self.assertFalse(self.database_path.exists())

    def test_database_failure_rolls_back_the_entire_import(self):
        self.repository.initialize()
        with closing(sqlite3.connect(self.database_path)) as connection:
            connection.execute(
                "CREATE TRIGGER reject_nine BEFORE INSERT ON results "
                "WHEN NEW.number = 9 BEGIN "
                "SELECT RAISE(ABORT, 'injected insert failure'); END"
            )
        path = self.write_csv([self.row("0001", "1"), self.row("0002", "9")])
        with self.assertRaises(sqlite3.DatabaseError):
            self.service.import_csv(path)
        self.assertEqual(self.repository.count_records(), 0)


if __name__ == "__main__":
    unittest.main()
