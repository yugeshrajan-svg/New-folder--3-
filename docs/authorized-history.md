# Authorized WinGo history imports

The WinGo 30-second page at `bdgin9.com` could not be retrieved during the permission check. Public searches did not establish an authorized export method or permission for automated collection. The separate history workspace is ready to receive a CSV that you have permission to acquire and use. Keep the original export and the operator's permission or export evidence with the manifest.

## Prepare the CSV and manifest

Use completed records and keep period IDs as text when preparing the file. Copy the recorded number, colour, Big/Small and event time. Use the event time as published, including its offset where available. If the source publishes a local time without an offset, record the source's timezone in the manifest. A row marked pending is rejected.

```csv
period_id,number,colour,size,timestamp
```

On macOS, `shasum -a 256 /path/to/export.csv` prints the file's SHA-256. Record it with the source and collection details. The example shows placeholders for an actual authorized export.

```json
{
  "source_url": "https://bdgin9.com/#/saasLottery/WinGo?gameCode=WinGo_30S&lottery=WinGo",
  "game_id": "WinGo_30S",
  "collected_at": "<actual export acquisition time in ISO 8601 with offset>",
  "sha256": "<SHA-256 of the CSV bytes>",
  "authorization_reference": "<reference to the operator's permission or official export evidence>"
}
```

Add `"timezone": "<source IANA timezone>"` if the CSV uses local timestamps. The app verifies the file against the manifest's hash, checks the records and game metadata, and records the batch receipt. Website authorization and the accuracy of the origin declaration require the supplied source evidence. A matching hash establishes file integrity.

## Import and inspect

From the project directory, use the Python environment with WinGo's dependencies installed.

```sh
PYTHONPATH=src python -m wingo_ai_research import-authorized /path/to/export.csv \
  --provenance /path/to/export.provenance.json --db data/authentic/wingo-30s.sqlite3
```

The first verified batch binds the history database to its game. Reimporting the same file reuses its receipt. Later exports reject duplicate period results and log conflicting values while retaining the stored result. The command reports the record count, latest completed period, and potential missing periods. Gap detection uses consecutive numeric period IDs. Review date or session resets against the export.

To inspect the same database in the Mac app from the project directory, run:

```sh
open -n -a "$PWD/dist/simulator/WinGo AI Research.app" \
  --args gui --db "$PWD/data/authentic/wingo-30s.sqlite3"
```

**Stored history** displays the event timestamp normalized to UTC, collection time, and source. **Historical analysis** reads the selected database. The simulation uses its own `.simulation.sqlite3` database.
