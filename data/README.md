# Prediction database snapshot

Snapshot of the WinGo AI Research databases, taken 2026-12-31 from
`%LOCALAPPDATA%\WinGo AI Research\` with SQLite's online backup (read-only, while the app was running).
All three files passed `PRAGMA quick_check`.

| File | Contents |
|---|---|
| `history.sqlite3.gz` | 2,903 results, 20,156 learning predictions + outcomes, 89 model versions, 9,720 preview forecasts, 456 live Bayesian rows, 6,770 research sessions |
| `history.features.sqlite3.gz` | 2,903 feature rows |
| `history.training.sqlite3.gz` | 13 training jobs, 1,262 optimisation trials, 147 tuning rows |

SHA-256 of the `.gz` files:

```
6912533a6f50ae32759ff5966678ef25606b5a3144a35358c88d70284c2e203a  history.sqlite3.gz
3e7e78a5a32a98d8d3c2a08bb13dea3895e39888825ded136a231bcfb8db9082  history.features.sqlite3.gz
0068ee5efeaf4b605a17b9899024ec4ab8dda61f8c39711d53bc4586660803a3  history.training.sqlite3.gz
```

## Unpack

```bash
gunzip -k data/*.gz
```

The unpacked `.sqlite3` files are ignored by `.gitignore`, so they won't be committed by accident.
Don't copy them over the live files while the app is running.
