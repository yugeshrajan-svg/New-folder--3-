import hashlib

import pytest

from wingo_ai_research.dataset_audit import (
    audit_periods,
    check_classifications,
    describe_csv_columns,
    parse_snapshot,
    preserve_source,
)


def test_original_bytes_and_content_addressed_backup_are_preserved(tmp_path):
    original = tmp_path / "wingo_history.csv"
    content = b"\xef\xbb\xbfperiod,number,colour,size\r\n0001,5,Green + Violet,Big\r\n"
    original.write_bytes(content)
    saved = preserve_source(original, tmp_path / "backups")
    assert saved.sha256 == hashlib.sha256(content).hexdigest()
    assert original.read_bytes() == saved.backup_path.read_bytes() == content
    assert preserve_source(original, tmp_path / "backups") == saved
    report = parse_snapshot(saved)
    assert report.records[0].data_source == original.name
    assert report.records[0].period_id == "0001"
    assert describe_csv_columns(saved)["canonical_columns"] == [
        "period_id",
        "number",
        "colour",
        "size",
    ]


def test_corrupt_backup_is_rejected_without_overwriting_original(tmp_path):
    source = tmp_path / "history.csv"
    source.write_bytes(b"period,number,colour,size\n1,2,red,small\n")
    snapshot = preserve_source(source, tmp_path / "backup")
    snapshot.backup_path.write_bytes(b"corrupted")
    with pytest.raises(ValueError, match="checksum"):
        preserve_source(source, tmp_path / "backup")
    with pytest.raises(ValueError, match="changed"):
        parse_snapshot(snapshot)
    assert source.read_bytes().startswith(b"period,")


def test_classification_audit_is_explicit_and_does_not_rewrite_labels(tmp_path):
    source = tmp_path / "history.csv"
    text = "period,number,colour,size\n1,0,red+violet,small\n2,5,green+violet,big\n3,2,green,big\n"
    source.write_text(text, encoding="utf-8")
    parsed = parse_snapshot(preserve_source(source, tmp_path / "backup"))
    checked, audit = check_classifications(parsed)
    assert parsed.valid_rows == 3
    assert checked.valid_rows == 2
    assert checked.invalid_rows == 1
    assert audit["mismatched_rows"] == 1
    assert audit["profile_is_assumed_not_verified_for_source_website"]
    assert source.read_text(encoding="utf-8") == text


def test_duplicate_conflict_and_compact_gap_audit(tmp_path):
    source = tmp_path / "history.csv"
    source.write_text(
        "period,number,colour,size\n1,2,red,small\n1,2,red,small\n"
        "1,3,green,small\n3,8,red,big\n100000000000000000001,1,green,small\n",
        encoding="utf-8",
    )
    report = parse_snapshot(preserve_source(source, tmp_path / "backup"))
    audit = audit_periods(report.records)
    assert audit["duplicate_rows_within_file"] == 1
    assert audit["conflicting_rows_within_file"] == 1
    assert len(audit["missing_ranges"]) == 2
    assert audit["missing_ranges"][0] == {"start": "2", "end": "2", "count": 1}


def test_parsing_uses_preserved_snapshot_when_original_is_later_changed(tmp_path):
    source = tmp_path / "history.csv"
    source.write_text("period,number,colour,size\n1,2,red,small\n", encoding="utf-8")
    snapshot = preserve_source(source, tmp_path / "backup")
    source.write_text("period,number,colour,size\n1,8,red,big\n", encoding="utf-8")
    assert parse_snapshot(snapshot).records[0].number == 2
