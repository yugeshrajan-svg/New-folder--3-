# Phase 4E historical receiver

Use this interface for completed history that the source permits you to collect. The receiver never fetches or navigates a website. Training uses offline simulations on recorded history.

## Pairing and transport

The desktop starts a listener on `127.0.0.1`. Choose the exact authorized HTTPS page, a Game ID for this database, and a Source ID for the adapter. Leaving Source ID blank in the desktop generates a stable identifier from the authorized URL. Game IDs and Source IDs use 1–128 ASCII letters, digits, periods, underscores, colons or hyphens and start with a letter or digit.

A request needs the loopback address and port in its Host header, a Chrome extension Origin, and `Authorization: Bearer <session token>`. The first authenticated request pins the extension origin for that session. Tokens are regenerated when the desktop starts a new listener and are never written to SQLite. The desktop keeps only the URL without query or fragment as the source label.

`GET /health` provides the current connection state, protocol version, paired game and source IDs, and a SHA-256 fingerprint of the exact authorized page. `POST /collect` accepts UTF-8 JSON with a Content-Length. It limits each upload to 5,000 rows and 2 MiB. The Chrome worker uses a read-only `POST /health` probe under the same authentication checks. A busy listener returns HTTP 503 so the sender can retry. With the repository status provider, the authenticated status response also gives `database_count`, `latest_completed_period`, `missing_periods`, and `last_successful_sync` for the paired source. Large gap counts are serialized as decimal strings if a JavaScript number could lose precision. The bundled legacy upload shape of `source_url`, `collected_at` and `rows` still works. Phase 5A pairs the Chrome client to this versioned protocol when the desktop has a Game ID.

## Version 1 upload

Send the paired identifiers and a stable batch ID with the existing result fields.

```json
{
  "version": 1,
  "game_id": "game-1",
  "source_id": "history-table",
  "batch_id": "sync-0001",
  "source_url": "https://example.test/history",
  "collected_at": "2026-12-16T09:00:00+05:30",
  "rows": [
    {
      "period_id": "000123",
      "number": 5,
      "colour": "green+violet",
      "size": "big",
      "completed": true
    }
  ]
}
```

A period ID is best sent as text to preserve leading zeros and digit strings beyond JavaScript's exact integer range. `collected_at` must include a timezone offset. An optional `timestamp` field describes the event time. Without it the app records the time as collection provenance. A row marked incomplete is rejected. A structurally valid batch can synchronize valid rows while reporting rejected rows. A batch with no valid completed rows receives HTTP 422. Conflicting outcomes are logged alongside their stored result and leave the stored result intact.

The success response contains `ok`, `version`, `batch_id`, `replayed` and import `counts`. Retry the same batch ID with the same rows, order and collection time if the response is lost. SQLite commits the data and receipt together. A matching retry returns the original counts with `replayed: true` and creates no second import or conflict. Changing the content under an accepted ID receives HTTP 409. The same rule holds after restarting the app and pairing with a new token. Legacy batches still deduplicate by period and outcome. They have no persisted batch ID.

## Data and recovery

Use a separate SQLite file for each game. Multiple authorized sources may contribute to a game. The first named-game synchronization binds the database to that game. Existing untagged rows are kept as recorded. The operator is responsible for pairing the correct game with a database that already holds legacy history. Receiver receipts and provenance are additive SQLite tables and are included in database backups. Standard history CSVs retain their existing format.

The app verifies SQLite integrity when opening a collection session, checks numeric gaps, and refreshes the existing feature and descriptive statistics store after writes. The training controller checks eligibility in the background on the desktop. The local Python entry point is `HistoryReceiver.receive(HistoryBatch(...))`. Following an interruption after a save, the desktop refresh or a batch retry can rebuild derived history. The listener stays stopped after restart until the operator explicitly starts and pairs it.
