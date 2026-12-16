import json
from datetime import UTC, datetime

import pytest

from wingo_ai_research.csv_import import CSVImportError, parse_csv
from wingo_ai_research.importers import parse_data, parse_rows

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)


def row(**overrides):
    return {
        "period_id": "000123",
        "number": 5,
        "colour": "green+violet",
        "size": "big",
        **overrides,
    }


def write(tmp_path, name, content):
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return path


def test_csv_without_event_time_has_explicit_collection_provenance(tmp_path):
    path = write(
        tmp_path, "history.csv", "Period,Number,Color,Big/Small\n000123,5,green+violet,big\n"
    )
    report = parse_data(path, collection_timestamp=NOW)
    assert report.is_valid
    result = report.records[0]
    assert result.period_id == "000123"
    assert result.timestamp == NOW
    assert result.collection_timestamp == NOW
    assert result.timestamp_kind == "collection"
    assert result.data_source == "history.csv"
    with pytest.raises(CSVImportError, match="timestamp"):
        parse_csv(path)  # Phase 1's stricter public contract remains intact.


@pytest.mark.parametrize("wrapper", [False, True])
def test_json_aliases_and_explicit_event_time(tmp_path, wrapper):
    rows = [
        {
            "period": "000123",
            "number": 2,
            "color": "RED",
            "big_small": "SMALL",
            "timestamp": "2026-12-16T09:00:00+05:30",
            "completed": True,
        }
    ]
    path = write(tmp_path, "history.json", json.dumps({"results": rows} if wrapper else rows))
    report = parse_data(path, collection_timestamp=NOW)
    assert report.is_valid
    assert report.records[0].timestamp.hour == 3
    assert report.records[0].timestamp.minute == 30
    assert report.records[0].timestamp_kind == "event"
    assert report.records[0].collection_timestamp == NOW


def test_json_provenance_round_trip(tmp_path):
    rows = [
        row(
            timestamp=NOW.isoformat(),
            collection_timestamp="2026-12-16T14:00:00Z",
            data_source="https://example.test/history",
            timestamp_kind="collection",
        )
    ]
    report = parse_data(write(tmp_path, "export.json", json.dumps(rows)))
    assert report.records[0].timestamp_kind == "collection"
    assert report.records[0].data_source == "https://example.test/history"
    assert report.records[0].collection_timestamp.hour == 14


def test_missing_event_time_uses_provided_historical_collection_time():
    report = parse_rows(
        [row(collection_timestamp="2026-12-16T10:00:00Z")],
        source_name="archive",
        collection_timestamp=NOW,
    )
    assert report.records[0].timestamp.hour == 10
    assert report.records[0].timestamp == report.records[0].collection_timestamp
    assert report.records[0].timestamp_kind == "collection"


@pytest.mark.parametrize("value", [True, False, 1.5, None, [], {}])
def test_json_invalid_number_types_are_rejected(tmp_path, value):
    report = parse_data(write(tmp_path, "bad.json", json.dumps([row(number=value)])))
    assert report.invalid_rows == 1
    assert not report.records


@pytest.mark.parametrize("status", [False, "pending", "running", "", 1, None])
def test_uncompleted_rows_are_not_importable(status):
    report = parse_rows([row(status=status)], source_name="history", collection_timestamp=NOW)
    assert report.invalid_rows == 1
    assert "completed" in report.issues[0].message


def test_completed_rows_require_all_result_fields():
    report = parse_rows([{"period": "001", "number": 3, "completed": True}], source_name="web")
    assert report.invalid_rows == 1
    assert {issue.field for issue in report.issues} == {"colour", "size"}


def test_json_alias_collision_rejected_as_row_issue(tmp_path):
    report = parse_data(write(tmp_path, "bad.json", json.dumps([row(period="999")])))
    assert report.invalid_rows == 1
    assert "Duplicate fields" in report.issues[0].message


@pytest.mark.parametrize(
    "content",
    [
        '[{"period": "1", "period": "2"}]',
        '[{"number": NaN}]',
        '{"history": []}',
        '{"results": {}}',
        "[",
    ],
)
def test_structural_json_errors_are_fatal(tmp_path, content):
    with pytest.raises(CSVImportError):
        parse_data(write(tmp_path, "bad.json", content))


def test_static_html_table_excludes_script_content(tmp_path):
    text = """<html><script>fetch('/private');document.write('99');</script>
    <table><tr><th>Period</th><th>Number</th><th>Colour</th><th>Big/Small</th></tr>
    <tr><td>000123</td><td>5</td><td><span>green</span>+violet</td><td>Big</td></tr>
    <tr><th>Period</th><th>Number</th><th>Colour</th><th>Big/Small</th></tr>
    <tr><td>000124</td><td>2</td><td>red</td><td>Small</td></tr></table></html>"""
    report = parse_data(write(tmp_path, "history.html", text), collection_timestamp=NOW)
    assert report.is_valid
    assert len(report.records) == 2
    assert report.records[0].colour == "green+violet"
    assert report.records[0].timestamp_kind == "collection"


def test_html_missing_static_table_is_actionable(tmp_path):
    with pytest.raises(CSVImportError, match="No static HTML table"):
        parse_data(write(tmp_path, "dynamic.html", "<html><div id='history'></div></html>"))


def test_html_malformed_cells_are_invalid_rows(tmp_path):
    report = parse_data(
        write(
            tmp_path,
            "history.htm",
            """
    <table><tr><th>Period</th><th>Number</th><th>Colour</th><th>Size</th></tr>
    <tr><td>001</td><td>3</td><td>green</td></tr></table>""",
        )
    )
    assert report.invalid_rows == 1
    assert "Cell count" in report.issues[0].message


def test_truncated_html_cannot_silently_drop_rows(tmp_path):
    with pytest.raises(CSVImportError, match="incomplete or malformed"):
        parse_data(
            write(
                tmp_path,
                "truncated.html",
                """
        <table><tr><th>Period</th><th>Number</th><th>Colour</th><th>Size</th></tr>
        <tr><td>001</td><td>3</td><td>green</td><td>small</td></tr>
        <tr><td>002</td><td>5</td>""",
            )
        )


@pytest.mark.parametrize("delimiter", [",", ";", "\t"])
def test_csv_delimiters_export_metadata_and_blank_records(tmp_path, delimiter):
    text = (
        "period_id,number,colour,size,timestamp,collection_timestamp,data_source,timestamp_kind\n"
        "\n000123,5,green+violet,big,2026-12-16T00:00:00Z,2026-12-16T01:00:00Z,archive,event\n"
    )
    report = parse_data(write(tmp_path, "export.csv", text.replace(",", delimiter)))
    assert report.total_rows == 1
    assert report.records[0].collection_timestamp.hour == 1
    assert report.records[0].data_source == "archive"


def test_csv_alias_collisions_and_malformed_syntax_are_fatal(tmp_path):
    with pytest.raises(CSVImportError, match="duplicate"):
        parse_data(write(tmp_path, "bad.csv", "period,period_id,number,colour,size\n"))
    with pytest.raises(CSVImportError, match="Invalid CSV"):
        parse_data(write(tmp_path, "bad.csv", 'period,number,colour,size\n"001,1,green,small\n'))


def test_limits_and_issue_truncation_are_enforced(tmp_path):
    report = parse_rows([row(number=99), row(number=99)], source_name="test", max_issues=1)
    assert report.invalid_rows == 2
    assert len(report.issues) == 1
    assert report.issues_truncated
    with pytest.raises(CSVImportError, match="row limit"):
        parse_rows([row(), row()], source_name="test", max_rows=1)
    with pytest.raises(CSVImportError, match="byte limit"):
        parse_data(write(tmp_path, "big.json", "[]"), max_bytes=1)


def test_collection_timestamp_must_be_aware_and_metadata_must_be_valid():
    with pytest.raises(ValueError, match="timezone-aware"):
        parse_rows([row()], source_name="test", collection_timestamp=datetime(2026, 1, 1))
    report = parse_rows([row(collection_timestamp="invalid")], source_name="test")
    assert report.invalid_rows == 1
    assert report.issues[0].field == "collection_timestamp"
    report = parse_rows([row(timestamp_kind="event")], source_name="test")
    assert report.invalid_rows == 1
    report = parse_rows([row(data_source=[])], source_name="test")
    assert report.invalid_rows == 1


def test_unsupported_extension_utf8_and_nul_rejected(tmp_path):
    with pytest.raises(CSVImportError, match="Supported"):
        parse_data(write(tmp_path, "bad.exe", "anything"))
    with pytest.raises(CSVImportError, match="NUL"):
        parse_data(write(tmp_path, "bad.json", "[\x00]"))
    path = tmp_path / "bad.csv"
    path.write_bytes(b"\xff")
    with pytest.raises(CSVImportError, match="UTF-8"):
        parse_data(path)


def test_json_rows_report_nonobjects_and_large_periods_without_float_coercion(tmp_path):
    period = "9" * 64
    report = parse_data(write(tmp_path, "large.json", json.dumps([row(period_id=period), None])))
    assert report.records[0].period_id == period
    assert report.invalid_rows == 1
