# Phase 3 pattern analysis

> Historical patterns are research hypotheses about this sample, not verified prediction rules. 'Consistent with chance' does not prove randomness, and 'unusual' would need confirming on new records before meaning anything about future rounds.

Stored records: **123** in **5** unbroken segments (lengths 20, 30, 23, 11, 39). Missing periods: **35**. Segments are never joined.

Tested: **54** patterns. Unusual after adjustment: **0**. Not enough data: **0**. 4999 random reorderings, seed 1729.

## Windows (latest records)

| Window | Status | Hot | Cold | Small / Big |
| --- | --- | --- | --- | --- |
| 5 | Complete · 5 of 5 records · no missing periods | 0 (2x) | 1 3 4 6 8 9 (0x) | 3 / 2 |
| 10 | Complete · 10 of 10 records · no missing periods | 0 5 6 (2x) | 3 8 9 (0x) | 5 / 5 |
| 20 | Complete · 20 of 20 records · no missing periods | 0 (4x) | 4 8 9 (1x) | 11 / 9 |
| 50 | Complete · 50 of 50 records · SPANS 4 MISSING PERIODS in 1 break | 0 6 (8x) | 7 (2x) | 27 / 23 |
| 100 | Complete · 100 of 100 records · SPANS 16 MISSING PERIODS in 3 breaks | 6 (18x) | 7 (4x) | 47 / 53 |
| 500 | INCOMPLETE · 123 of 500 records · SPANS 35 MISSING PERIODS in 4 breaks | 6 (19x) | 7 (6x) | 58 / 65 |
| all | All history · 123 records · SPANS 35 MISSING PERIODS in 4 breaks | 6 (19x) | 7 (6x) | 58 / 65 |

Hot and cold are past counts. In short windows most numbers tie or appear once.

## Patterns compared with chance

Chance values come from reordering the same records inside each segment. Drift rows reorder the whole history because they compare label shares, not adjacent rounds.

| Field | Pattern | Observed | Chance average | Chance 95% | Adjusted p | Result |
| --- | --- | --- | --- | --- | --- | --- |
| number | ABAB count | 2 | 0.96 | 0 to 4 | 1 | consistent with chance |
| number | AABB count | 0 | 0.96 | 0 to 3 | 1 | consistent with chance |
| number | ABB count | 8 | 10.10 | 5 to 16 | 1 | consistent with chance |
| number | ABBB count | 0 | 1.04 | 0 to 3 | 1 | consistent with chance |
| number | ABCABC count | 0 | 0.08 | 0 to 1 | 1 | consistent with chance |
| number | ABCDABCD count | 0 | 0.01 | 0 to 0 | 1 | consistent with chance |
| number | Mirror ABA count | 15 | 10.17 | 5 to 16 | 1 | consistent with chance |
| number | Mirror ABBA count | 1 | 0.93 | 0 to 3 | 1 | consistent with chance |
| number | Mirror 5 wide count | 1 | 1.01 | 0 to 3 | 1 | consistent with chance |
| number | Mirror 6 wide count | 0 | 0.09 | 0 to 1 | 1 | consistent with chance |
| number | Longest streak | 2 | 2.79 | 2 to 4 | 1 | consistent with chance |
| number | Strongest link at any lag up to 10 | 1.36 | 1.83 | 0.99 to 2.90 | 1 | consistent with chance |
| number | Next depends on last result | 102.21 | 96.36 | 74.71 to 119.49 | 1 | consistent with chance |
| number | Next depends on last two | 374.94 | 382.76 | 362.80 to 402.58 | 1 | consistent with chance |
| number | Latest 20 differ from earlier records | 5.83 | 10.44 | 2.87 to 20.73 | 1 | consistent with chance |
| number | Latest 50 differ from earlier records | 7.55 | 9.67 | 2.92 to 20.38 | 1 | consistent with chance |
| number | Latest 100 differ from earlier records | 15.34 | 10.25 | 2.88 to 20.63 | 1 | consistent with chance |
| number | Label shares change at some point | 17.95 | 17.71 | 9.93 to 28.96 | 1 | consistent with chance |
| colour | ABAB count | 8 | 5.98 | 1 to 13 | 1 | consistent with chance |
| colour | AABB count | 4 | 6.02 | 2 to 11 | 1 | consistent with chance |
| colour | ABB count | 23 | 23.06 | 18 to 29 | 1 | consistent with chance |
| colour | ABBB count | 5 | 8.63 | 5 to 13 | 1 | consistent with chance |
| colour | ABCABC count | 1 | 2.55 | 0 to 7 | 1 | consistent with chance |
| colour | ABCDABCD count | 0 | 0.82 | 0 to 4 | 1 | consistent with chance |
| colour | Mirror ABA count | 30 | 23.02 | 14 to 33 | 1 | consistent with chance |
| colour | Mirror ABBA count | 6 | 5.91 | 2 to 11 | 1 | consistent with chance |
| colour | Mirror 5 wide count | 8 | 9.16 | 4 to 15 | 1 | consistent with chance |
| colour | Mirror 6 wide count | 1 | 2.60 | 0 to 6 | 1 | consistent with chance |
| colour | Longest streak | 5 | 5.71 | 4 to 8 | 1 | consistent with chance |
| colour | Strongest link at any lag up to 10 | 0.73 | 1.22 | 0.69 to 1.99 | 1 | consistent with chance |
| colour | Next depends on last result | 15.68 | 9.85 | 3.00 to 19.37 | 1 | consistent with chance |
| colour | Next depends on last two | 40.38 | 43.56 | 29.98 to 59.78 | 1 | consistent with chance |
| colour | Latest 20 differ from earlier records | 3.09 | 3.31 | 0.13 to 10.00 | 1 | consistent with chance |
| colour | Latest 50 differ from earlier records | 5.16 | 3.16 | 0.24 to 9.56 | 1 | consistent with chance |
| colour | Latest 100 differ from earlier records | 1.30 | 3.27 | 0.21 to 9.70 | 1 | consistent with chance |
| colour | Label shares change at some point | 8.32 | 7.83 | 2.95 to 15.67 | 1 | consistent with chance |
| size | ABAB count | 13 | 14.04 | 5 to 25 | 1 | consistent with chance |
| size | AABB count | 8 | 14.05 | 8 to 21 | 1 | consistent with chance |
| size | ABB count | 28 | 28.78 | 23 to 34 | 1 | consistent with chance |
| size | ABBB count | 13 | 13.53 | 9 to 18 | 1 | consistent with chance |
| size | ABCABC count | 16 | 9.23 | 2 to 19 | 1 | consistent with chance |
| size | ABCDABCD count | 5 | 3.98 | 0 to 11 | 1 | consistent with chance |
| size | Mirror ABA count | 31 | 28.76 | 18 to 41 | 1 | consistent with chance |
| size | Mirror ABBA count | 14 | 13.97 | 7 to 21 | 1 | consistent with chance |
| size | Mirror 5 wide count | 21 | 19.51 | 12 to 28 | 1 | consistent with chance |
| size | Mirror 6 wide count | 8 | 9.34 | 4 to 15 | 1 | consistent with chance |
| size | Longest streak | 7 | 6.46 | 4 to 10 | 1 | consistent with chance |
| size | Strongest link at any lag up to 10 | 1.55 | 1.85 | 0.99 to 2.96 | 1 | consistent with chance |
| size | Next depends on last result | 0.37 | 1.04 | 0.00 to 5.13 | 1 | consistent with chance |
| size | Next depends on last two | 0.25 | 3.12 | 0.25 to 9.48 | 1 | consistent with chance |
| size | Latest 20 differ from earlier records | 0.59 | 1.04 | 0.04 to 5.08 | 1 | consistent with chance |
| size | Latest 50 differ from earlier records | 1.59 | 1.02 | 0.02 to 5.61 | 1 | consistent with chance |
| size | Latest 100 differ from earlier records | 0.01 | 1.03 | 0.01 to 5.24 | 1 | consistent with chance |
| size | Label shares change at some point | 2.78 | 3.72 | 0.89 to 9.93 | 1 | consistent with chance |

## Dragon streaks (length 5 or more)

| Field | Value | Length | From | To | Cut off by a gap or the end |
| --- | --- | --- | --- | --- | --- |
| colour | red | 5 | 20261216100050924 | 20261216100050928 | no |
| size | big | 7 | 20261216100050969 | 20261216100050975 | no |
| size | small | 5 | 20261216100050979 | 20261216100050983 | no |
| size | big | 6 | 20261216100051007 | 20261216100051012 | no |
| size | small | 5 | 20261216100051054 | 20261216100051058 | no |

## Markov chains

| Field | Memory | Transitions | Previous-label cases seen | Well supported |
| --- | --- | --- | --- | --- |
| number | last result | 118 | 10 of 10 | 0 |
| number | last two results | 113 | 64 of 100 | 0 |
| colour | last result | 118 | 4 of 4 | 2 |
| colour | last two results | 113 | 13 of 16 | 1 |
| size | last result | 118 | 2 of 2 | 2 |
| size | last two results | 113 | 4 of 4 | 4 |

- number: moderate evidence for no memory.
- colour: strong evidence for no memory.
- size: strong evidence for no memory.

Full matrices are in markov_transitions.csv. Unseen cases are blank, not estimated.

## Bayesian analysis

| Field | Label | Count | Estimated share | 95% interval | Reference |
| --- | --- | --- | --- | --- | --- |
| number | 0 | 12 | 9.8% | 5.3% to 15.3% | 10% |
| number | 1 | 11 | 9.0% | 4.8% to 14.4% | 10% |
| number | 2 | 11 | 9.0% | 4.8% to 14.4% | 10% |
| number | 3 | 13 | 10.5% | 5.9% to 16.3% | 10% |
| number | 4 | 11 | 9.0% | 4.8% to 14.4% | 10% |
| number | 5 | 13 | 10.5% | 5.9% to 16.3% | 10% |
| number | 6 | 19 | 15.0% | 9.5% to 21.6% | 10% |
| number | 7 | 6 | 5.3% | 2.2% to 9.6% | 10% |
| number | 8 | 18 | 14.3% | 8.9% to 20.7% | 10% |
| number | 9 | 9 | 7.5% | 3.7% to 12.5% | 10% |
| colour | red | 59 | 47.2% | 38.7% to 55.9% | 40% |
| colour | green | 39 | 31.5% | 23.7% to 39.8% | 40% |
| colour | red+violet | 12 | 10.2% | 5.6% to 16.0% | 10% |
| colour | green+violet | 13 | 11.0% | 6.2% to 17.0% | 10% |
| size | small | 58 | 47.2% | 38.5% to 55.9% | 50% |
| size | big | 65 | 52.8% | 44.1% to 61.5% | 50% |

- number: strong evidence for the reference (Bayes factor 1,281.975).
- colour: strong evidence for the reference (Bayes factor 47.060).
- size: moderate evidence for the reference (Bayes factor 7.306).

## Entropy (all history, bits)

| Field | Entropy | Bias-corrected | Reference | Maximum | After last result |
| --- | --- | --- | --- | --- | --- |
| number | 3.258 | 3.311 | 3.322 | 3.322 | 2.621 |
| colour | 1.704 | 1.722 | 1.722 | 2 | 1.625 |
| size | 0.998 | 1 | 1 | 1 | 0.994 |

'After last result' always looks lower in small samples. The 'Next depends on last result' rows above show whether the drop is more than chance.

## Warnings

- Numeric period order is an explicit unverified proxy for event chronology. Collection timestamps are not event times; source event order needs verification.
- 4 nonconsecutive observed transition(s) split the history; no streak, pattern, transition, or lag crosses these boundaries.
