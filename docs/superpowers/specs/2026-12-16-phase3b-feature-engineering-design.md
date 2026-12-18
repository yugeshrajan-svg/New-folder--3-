# Phase 3B — Automatic feature engineering and statistical research (requested 2026-12-16)

**Why:** give later phases trustworthy, past-only inputs that stay current on their own, and find out with
proper controls whether any of them relates to the next result. Historical research only; no model is trained.

## Rules

- A feature for a result reads only earlier results in the same unbroken segment. A missing period, source
  change or period reversal restarts the history.
- A feature that needs N past results is blank until N exist. Nothing is filled in or estimated.
- A training set for "N past results" has only rows with that much history and only features that need no
  more than that, so it never contains blanks. Sets: 5, 10, 20, 50, 100, 500.
- The list of features and labels is fixed in code and never depends on the data.
- The main database keeps its schema. Features live in `<database>.features.sqlite3` beside it: derived data
  that can be deleted and rebuilt, and that does not multiply the size of every backup.

## Approaches

1. **Fixed catalogue, separate store, signature per row (chosen).** Each row stores a hash of every result
   before it in its segment; its own outcome is left out. Only rows whose hash changed are recalculated,
   which also covers late records that fill a gap.
2. Recalculate everything on demand: simple, but no update log and slow on long histories.
3. Extra tables in the main database: every backup would carry several kilobytes per record of derived data.

## Features (each window: 5, 10, 20, 50, 100, 500)

| Group | Content |
| --- | --- |
| Previous results | Last 1–10 numbers, exact colours, Big/Small, and red/green/violet membership |
| Rolling shares | Share of each number, exact colour, colour membership, and Big |
| Recurrence | Rounds since each number appeared; gap before the latest number's previous appearance |
| Transitions | Big/Small pair shares; how often each label followed the current latest label |
| Pattern rates | ABAB, AABB, ABB, ABBB, mirror ABA and ABBA, for number, exact colour and Big/Small |
| Distribution | Entropy for each field; mean, spread and count of distinct numbers |
| Hot and cold | Highest and lowest counts, ties, and whether the latest number is hot or cold |
| Streaks | Current and longest, separately for number, Big/Small, exact colour and each membership |

Windowed recurrence and current-streak features are capped at the window, so a smaller window repeats a
larger one. Each training set keeps only its largest window for those two.

## Colour

Exact colour has separate labels, so red then red+violet ends an exact streak. Membership asks "is red part
of the result?", so the same pair continues a red streak. Names always say `exact_colour` or `member_red`.

## Verification

Reused: Phase 2 chi-square, binomial and runs tests with Holm; Phase 3A independence tests; the Phase 2
random baseline. New: Wilson confidence intervals, and a screen of every feature against every next outcome.
The screen reorders results inside each segment, **rebuilds all features each time**, and compares with the
strongest link found in each reordering. That corrects for testing thousands of pairs.

## Automatic updates

Every import that adds records refreshes the store and writes a log entry. A failed refresh never undoes or
hides a saved import. Opening or refreshing the app catches up on anything missed.

## Interface

A **Feature research** button in the header opens its own window. The seven existing tabs and the size of
the main window stay as they were. Commands: `update-features`, `feature-log`, `feature-research`.
