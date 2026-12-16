import pytest

from wingo_ai_research.csv_import import CSVImportError, parse_csv

HEADER = "period_id,number,colour,size,timestamp\n"
GOOD = "0001,5,green,big,2026-01-01T00:00:00Z\n"


def write_csv(tmp_path, content, *, encoding="utf-8"):
    path = tmp_path / "history.csv"
    path.write_text(content, encoding=encoding)
    return path


def test_valid_csv_preserves_values_and_duplicates_for_repository(tmp_path):
    report = parse_csv(write_csv(tmp_path, HEADER + GOOD + GOOD))
    assert report.is_valid
    assert (report.total_rows, report.valid_rows, report.invalid_rows) == (2, 2, 0)
    assert report.records[0].period_id == "0001"
    assert report.records[0] == report.records[1]


@pytest.mark.parametrize("delimiter", [",", ";", "\t"])
def test_bom_aliases_case_whitespace_and_extra_columns(tmp_path, delimiter):
    content = (
        " Period ID , Number , Color , Size , DateTime ,note\n"
        "0002,0,PURPLE,SMALL,2026-01-01 05:30:00+05:30,manual\n"
    )
    path = write_csv(tmp_path, content.replace(",", delimiter), encoding="utf-8-sig")
    report = parse_csv(path)
    assert report.is_valid
    assert report.records[0].colour == "violet"
    assert report.records[0].timestamp.hour == 0


def test_invalid_rows_report_all_fields_and_valid_rows_remain_available(tmp_path):
    report = parse_csv(write_csv(tmp_path, HEADER + GOOD + "0002,10,blue,large,invalid\n"))
    assert not report.is_valid
    assert (report.total_rows, report.valid_rows, report.invalid_rows) == (2, 1, 1)
    assert {issue.field for issue in report.issues} == {"number", "colour", "size", "timestamp"}
    assert {issue.row_number for issue in report.issues} == {3}


def test_issue_cap_does_not_hide_invalid_rows(tmp_path):
    report = parse_csv(
        write_csv(tmp_path, HEADER + "2,99,blue,big,invalid\n3,99,red,big,invalid\n"), max_issues=1
    )
    assert len(report.issues) == 1
    assert report.invalid_rows == 2
    assert report.issues_truncated
    assert not report.is_valid


@pytest.mark.parametrize(
    "header",
    [
        "period_id,period,number,colour,size,timestamp\n",
        "period_id,number,colour,color,size,timestamp\n",
        "period_id,number,colour,size,timestamp,time\n",
        "period_id,number,colour,size,timestamp,NOTE,note\n",
    ],
)
def test_duplicate_header_aliases_rejected_before_overwrite(tmp_path, header):
    with pytest.raises(CSVImportError, match="duplicate"):
        parse_csv(write_csv(tmp_path, header))


@pytest.mark.parametrize(
    "data",
    [
        "0002,2,red,small,2026-01-01T00:01:00Z,extra\n",
        "0002,2,red,small\n",
    ],
)
def test_mismatched_cells_are_invalid_rows(tmp_path, data):
    report = parse_csv(write_csv(tmp_path, HEADER + data))
    assert not report.is_valid
    assert report.invalid_rows == 1
    assert report.issues[0].field == "row"


def test_blank_rows_and_leading_blank_lines_preserve_issue_line_numbers(tmp_path):
    report = parse_csv(
        write_csv(
            tmp_path,
            "\n\n" + HEADER + "\n  \n,,,,\n" + GOOD + "2,99,green,big,2026-01-01T00:00:00Z\n",
        )
    )
    assert report.total_rows == 2
    assert report.valid_rows == 1
    assert report.issues[0].row_number == 8


def test_quoted_multiline_extra_column_is_supported(tmp_path):
    content = HEADER.rstrip() + ',note\n0001,5,green,big,2026-01-01T00:00:00Z,"line 1\nline 2"\n'
    assert parse_csv(write_csv(tmp_path, content)).is_valid


def test_naive_timestamp_assumptions_are_counted_only_for_valid_records(tmp_path):
    content = (
        HEADER + GOOD + "2,1,green,small,2026-01-01 00:01:00\n3,99,green,big,2026-01-01 00:02:00\n"
    )
    report = parse_csv(write_csv(tmp_path, content))
    assert report.naive_timestamp_rows == 1
    assert report.invalid_rows == 1


@pytest.mark.parametrize(
    "content,message",
    [
        ("", "empty"),
        ("\n  \n", "empty"),
        ("number,colour,size,timestamp\n", "missing required"),
        ("period_id,number,colour,size,timestamp,\n", "empty column"),
        (HEADER + '"unterminated,1,red,small,date\n', "Invalid CSV"),
        (HEADER + GOOD + "\x00", "NUL"),
    ],
)
def test_unsafe_or_unreadable_csv_is_fatal(tmp_path, content, message):
    with pytest.raises(CSVImportError, match=message):
        parse_csv(write_csv(tmp_path, content))


def test_file_errors_and_encoding_errors_are_actionable(tmp_path):
    with pytest.raises(CSVImportError, match="Cannot read"):
        parse_csv(tmp_path / "absent.csv")
    path = tmp_path / "latin.csv"
    path.write_bytes(b"\xff\xfeinvalid")
    with pytest.raises(CSVImportError, match="UTF-8"):
        parse_csv(path)


def test_header_only_is_empty_valid_no_op(tmp_path):
    report = parse_csv(write_csv(tmp_path, HEADER))
    assert report.is_valid and report.total_rows == 0 and not report.records


def test_resource_limits_fail_the_entire_parse(tmp_path):
    path = write_csv(tmp_path, HEADER + GOOD + GOOD)
    with pytest.raises(CSVImportError, match="row limit"):
        parse_csv(path, max_rows=1)
    with pytest.raises(CSVImportError, match="size limit"):
        parse_csv(path, max_bytes=10)


@pytest.mark.parametrize("name,value", [("max_rows", 0), ("max_issues", -1), ("max_bytes", True)])
def test_invalid_limit_configuration(tmp_path, name, value):
    with pytest.raises(ValueError, match=name):
        parse_csv(write_csv(tmp_path, HEADER), **{name: value})
