# Phase 3 Pattern Analysis Implementation Plan

> Executed inline in one session, test-first. No commits unless the project owner asks for them.

**Goal:** Gap-aware pattern analysis with a desktop tab, CSV/report export and a CLI command.

**Architecture:** Pure functions over the existing `SequenceReport`; one orchestrator returns a JSON-safe
dict that the CLI, exporter and UI all read. Nothing in Phase 2 modules changes except wiring.

**Tech Stack:** Python >= 3.11, numpy, scipy, PySide6, pytest(-qt), ruff (line length 100)

**Spec:** `docs/superpowers/specs/2026-12-16-phase3-pattern-analysis-design.md`

## Global Constraints

- Window sizes exactly 5, 10, 20, 50, 100, 500, plus all history.
- Never connect segments; never write to SQLite; no pandas/sklearn/xgboost imports.
- Seed default 1729. All 373 existing tests keep passing unmodified.

## Review Focus

- Empty or one-record database: every section reports "not enough data"; nothing crashes.
- Period IDs up to 64 digits and leading zeros: integer gaps never overflow numpy or CSV text.
- History imported after an analysis: the tab says the analysis is out of date.
- Mistyped `--db`: an error, not a new empty database.
- Standalone "violet" labels, or labels that break the standard rules: no colour reference is assumed.

### Task 1: `pattern_windows.py` (tests: `tests/test_pattern_windows.py`)
- `WINDOW_SIZES`, `colour_space(records)`, `reference_distribution(field, records) -> dict | None`
- `window_view(sequence, size: int | None) -> WindowView` with `.status` dict and `.segments` clipped to it
- `summarize_window(view) -> dict` and `rolling_rows(sequence, sizes) -> Iterator[dict]`
- [x] Tests: complete/incomplete/spanning labels, clipped segments, ties, rolling row equals direct summary

### Task 2: `pattern_sequences.py` (tests: `tests/test_pattern_sequences.py`)
- `encode(segments, field, labels) -> Encoded(codes, segment_ids)`; `shape_counts`, `mirror_counts`,
  `block_repeat_counts`, `longest_runs`, each taking a `(permutations, n)` matrix so observed and shuffled
  data use the same code
- `repeating_sequences(...)`, `dragon_streaks(...)`
- [x] Tests: hand-counted examples, brute-force comparison on random data with gaps, nothing crosses a gap

### Task 3: `pattern_models.py` (tests: `tests/test_pattern_models.py`)
- `markov_chain(segments, field, labels, order)`, `bayesian_labels`, `markov_order_evidence`,
  `autocorrelation`, `entropy_summary`, `drift_analysis`
- [x] Tests: hand-computed matrices, closed-form Bayes factors, entropy identities, planted drift is found

### Task 4: `pattern_analysis.py` (tests: `tests/test_pattern_analysis.py`)
- `analyze_patterns(records, *, order, seed, permutations, dragon_length) -> dict` with Holm register
- [x] Tests: deterministic, JSON-safe, planted alternation rejected, shuffled noise not, Review Focus cases

### Task 5: `pattern_report.py` + CLI (tests: `tests/test_pattern_report.py`)
- `export_patterns(report, sequence, directory)`, `run_pattern_analysis(repository, ...)`
- `pattern-analysis --db --output-dir --order --seed --permutations --dragon-length`
- [x] Tests: files exist, labels are in the CSVs, database bytes unchanged, missing database refused

### Task 6: `ui/pattern_tab.py` + `main_window.py` wiring (tests: `tests/test_pattern_ui.py`)
- [x] Tests: window selector relabels, export works, stale notice, busy state disables controls

### Task 7 (done): Real-data run, full regression, README and VALIDATION updates
