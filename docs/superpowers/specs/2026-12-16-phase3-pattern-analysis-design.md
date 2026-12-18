# Phase 3 · Section 1 — Pattern analysis (approved 2026-12-16)

**Why:** describe the recorded history in more depth before any prediction model exists, and test every
apparent pattern instead of assuming it. Patterns are research hypotheses, never prediction rules.

**Goals:** rolling windows (5, 10, 20, 50, 100, 500) of number/colour/size frequencies and hot/cold numbers;
ABAB, AABB, ABB, ABBB, repeating sequences, dragon streaks, mirror patterns; first- and second-order Markov
chains with transition matrices; Bayesian analysis; autocorrelation; entropy; distribution drift; a Pattern
Analysis tab; CSV and report export; a `pattern-analysis` command.

**Non-goals:** trained models, forecasts, staking advice, changes to the database or to Phase 1/2 results.

## Constraints

- Separated segments are never treated as consecutive rounds. Anything order-based stays inside a segment.
- A window is the last N *recorded* results. It is labelled **incomplete** when fewer than N exist, and
  labelled when it **spans missing periods** (or a source change), with the counts.
- Read-only: the analysis never writes to SQLite. Existing screens, reports and tests stay unchanged.
- Runtime dependencies stay PySide6 + numpy + scipy (pandas/sklearn are excluded from the packaged app).

## Approaches

1. **Separate Phase 3 modules on top of `SequenceReport` (chosen):** reuses the tested gap rules, leaves
   Phase 2 output byte-for-byte alone.
2. Extend `statistics.py`: less new code, but changes the Phase 2 report and its saved runs.
3. pandas rolling operations: short, but pandas is not shipped in the app and ignores gaps by default.

## Definitions

| Term | Definition |
| --- | --- |
| ABAB, AABB, ABB, ABBB | A and B differ; overlapping occurrences all count, so each ABBB also contains an ABB |
| Dragon streak | Maximal run of one label, length >= 5 (adjustable). 0 is "red+violet", so it ends a "red" run |
| Mirror pattern | Reads the same both ways and is not all one label; widths 3–6 (ABA, ABBA, ...) |
| Repeating sequence | Sequences of width 3–6 seen at least twice; plus blocks of 3 or 4 repeated back to back |
| Markov order k | Next label given the previous k labels in the same segment; unseen contexts are null, not guessed |
| Bayesian | Dirichlet(1) prior, 95% credible intervals, Bayes factors against the reference distribution |
| Memory check | Orders 0, 1 and 2 compared with each context starting from the overall shares; a flat start found "memory" in pure noise |
| Reference | Equal chance for each number; colour and size derived from the declared standard-0-9 rules |
| Drift | Latest window vs all earlier records, plus a scan for the strongest single change point |

## Testing the patterns

Each pattern count, longest streak, autocorrelation and Markov statistic is compared with seeded random
reorderings *within* each segment; drift uses reorderings of the whole history because it compares
distributions, not order. All tests share one Holm adjustment, as in Phase 2. The wording is "consistent
with chance" or "unusual in this sample · unverified hypothesis"; nothing is called a prediction.

## Left to the builder

File layout, table layout, minimum-support limits, number of reorderings.
