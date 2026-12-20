import http.client
import json
from datetime import UTC, datetime

from wingo_ai_research.backup import BackupError
from wingo_ai_research.ui.main_window import MainWindow


def ready(qtbot, tmp_path):
    window = MainWindow(tmp_path / "ui.sqlite3")
    qtbot.addWidget(window)
    qtbot.waitUntil(lambda: not window._busy, timeout=10_000)
    return window


def test_four_column_import_updates_collection_dashboard_and_export(qtbot, tmp_path):
    window = ready(qtbot, tmp_path)
    source = tmp_path / "history.csv"
    source.write_text(
        "period,number,colour,size\n001,1,Green,Small\n003,8,Red,Big\n", encoding="utf-8"
    )
    window.validate_path(source)
    qtbot.waitUntil(lambda: not window._busy, timeout=10_000)
    assert "2 rows have collection time only" in window.preview_summary.text()
    window.commit()
    qtbot.waitUntil(lambda: not window._busy, timeout=10_000)
    assert window.new_record_count.text() == "2"
    assert window.latest_period.text() == "003"
    assert window.gap_count.text() == "1"
    assert window.history.item(0, 5).text() == "collection"
    assert window.history.item(0, 7).text() == "history.csv"
    export = tmp_path / "export.csv"
    window.export_path(export)
    qtbot.waitUntil(lambda: not window._busy, timeout=10_000)
    assert export.is_file()
    assert "Exported 2" in window.notice.text()


def test_backup_failure_does_not_hide_readable_database(qtbot, tmp_path, monkeypatch):
    window = ready(qtbot, tmp_path)

    def broken_backup():
        raise BackupError("injected backup failure")

    monkeypatch.setattr(window.service, "ensure_daily_backup", broken_backup)
    window.refresh()
    qtbot.waitUntil(lambda: not window._busy, timeout=10_000)
    assert window.database_state.text() == "Ready"
    assert "injected backup failure" in window.backup_status.text()


def test_paired_local_collection_persists_and_stops(qtbot, tmp_path):
    window = ready(qtbot, tmp_path)
    window.authorized_url.setText("https://example.test/history#game1")
    window.collection_port.setText("0")
    assert not window.start_button.isEnabled()
    window.permission.setChecked(True)
    window.start_collection()
    bridge = window._bridge
    assert bridge is not None
    assert bridge.status["running"]
    try:
        from urllib.parse import urlsplit

        address = urlsplit(bridge.address)
        connection = http.client.HTTPConnection(address.hostname, address.port, timeout=10)
        body = json.dumps(
            {
                "source_url": "https://example.test/history#game1",
                "collected_at": datetime.now(UTC).isoformat(),
                "rows": [{"period_id": "0008", "number": "8", "colour": "red", "size": "big"}],
            }
        )
        connection.request(
            "POST",
            "/collect",
            body=body,
            headers={
                "Origin": "chrome-extension://" + "a" * 32,
                "Authorization": f"Bearer {bridge.token}",
                "Content-Type": "application/json",
            },
        )
        response = connection.getresponse()
        response.read()
        connection.close()
        assert response.status == 200
        qtbot.waitUntil(
            lambda: window.new_record_count.text() == "1" and not window._busy, timeout=10_000
        )
        record = window.repository.fetch_records()[0]
        assert record.data_source == "https://example.test/history"
        assert record.timestamp_kind == "collection"
        window.stop_collection()
        assert not bridge.status["running"]
        assert window.collection_token.text() == ""
        assert "Stopped" in window.collection_status.text()
    finally:
        window.stop_collection()


def test_late_accepted_batch_keeps_stopped_status(qtbot, tmp_path):
    window = ready(qtbot, tmp_path)
    outcome = window.service.collect_rows(
        [{"period": "1", "number": "1", "colour": "green", "size": "small"}],
        source_name="test",
        collection_timestamp=datetime.now(UTC),
    )
    window._collection_arrived(outcome)
    qtbot.waitUntil(lambda: not window._busy, timeout=10_000)
    assert "Stopped" in window.collection_status.text()
    assert window.new_record_count.text() == "1"


def test_cannot_restart_while_old_batch_is_finishing(qtbot, tmp_path):
    window = ready(qtbot, tmp_path)
    window.permission.setChecked(True)
    window.authorized_url.setText("https://example.test/history")
    window._collection_inflight.set()
    window._poll_collection()
    assert not window.start_button.isEnabled()
    window.start_collection()
    assert window._bridge is None
    window._collection_inflight.clear()
    window._poll_collection()
    assert window.start_button.isEnabled()


def test_healthy_receiver_contact_is_distinct_from_successful_collection(qtbot, tmp_path):
    from urllib.parse import urlsplit

    window = ready(qtbot, tmp_path)
    window.authorized_url.setText("https://example.test/history")
    window.collection_port.setText("0")
    window.permission.setChecked(True)
    window.start_collection()
    bridge = window._bridge
    try:
        address = urlsplit(bridge.address)
        connection = http.client.HTTPConnection(address.hostname, address.port, timeout=10)
        connection.request(
            "POST",
            "/health",
            body='{"version":1}',
            headers={
                "Origin": "chrome-extension://" + "a" * 32,
                "Authorization": f"Bearer {bridge.token}",
                "Content-Type": "application/json",
            },
        )
        response = connection.getresponse()
        status = json.loads(response.read())
        connection.close()
        assert response.status == 200 and status["batches"] == 0
        window._poll_collection()
        assert "no collection yet" in window.session_panel.connection.text()
        assert window.repository.count_records() == 0
    finally:
        window.stop_collection()
