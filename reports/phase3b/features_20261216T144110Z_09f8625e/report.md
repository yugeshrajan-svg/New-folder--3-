# Phase 3B feature research

> These checks describe past records. A link marked unusual is a research hypothesis to confirm on new records, not a prediction rule, and 'consistent with chance' does not prove the results are random.

Stored records: **123** in unbroken runs of 20, 30, 23, 11, 39. Missing periods: **35**. No feature crosses a missing period or a source change. Order comes from period IDs; event times are unverified.

## Generated features

**618** features for each record, using windows of 5, 10, 20, 50, 100, 500. A feature is blank until enough past results exist; nothing is estimated.

| Group | Content | Features |
| --- | --- | --- |
| previous results | The last 1 to 10 results | 60 |
| rolling shares | Share of each label in the window | 114 |
| recurrence | Rounds since each number appeared | 66 |
| transitions | Which labels followed which in the window | 126 |
| pattern rates | How often each pattern occurred in the window | 108 |
| distribution | Entropy, average, spread and variety | 36 |
| hot cold | Highest and lowest number counts | 36 |
| streaks | Current and longest streaks | 72 |

## Training sets

| Past results | Rows | Features | Note | Exported |
| --- | --- | --- | --- | --- |
| 5 | 98 | 123 | Far fewer rows than features: a fitted model would mostly learn noise. | yes |
| 10 | 73 | 229 | Far fewer rows than features: a fitted model would mostly learn noise. | yes |
| 20 | 32 | 305 | Far fewer rows than features: a fitted model would mostly learn noise. | yes |
| 50 | 0 | 381 | Empty: needs an unbroken run of 51; the longest unbroken run is 39. | no rows |
| 100 | 0 | 457 | Empty: needs an unbroken run of 101; the longest unbroken run is 39. | no rows |
| 500 | 0 | 533 | Empty: needs an unbroken run of 501; the longest unbroken run is 39. | no rows |

Rows have no blanks. Features and outcomes are in separate files whose rows line up.

## Colour streaks

Exact-colour streaks need the identical label, so red+violet ends a red streak. Membership streaks need the colour to be part of each result, so red+violet continues both a red and a violet streak.
Number 0 includes red and violet; number 5 includes green and violet.

| Definition | Longest streak | Latest streak |
| --- | --- | --- |
| Exact colour (identical label) | 5 | red+violet x1 |
| Includes red | 7 | 3 |
| Includes green | 5 | — |
| Includes violet | 2 | 1 |

## Shares with 95% confidence intervals

| Field | Label | Count | Share | 95% interval | All labels together | Expected |
| --- | --- | --- | --- | --- | --- | --- |
| number | 0 | 12 | 9.8% | 5.7% to 16.3% | 4.5% to 19.9% | 10.0% |
| number | 1 | 11 | 8.9% | 5.1% to 15.3% | 4.0% to 18.8% | 10.0% |
| number | 2 | 11 | 8.9% | 5.1% to 15.3% | 4.0% to 18.8% | 10.0% |
| number | 3 | 13 | 10.6% | 6.3% to 17.2% | 5.0% to 20.9% | 10.0% |
| number | 4 | 11 | 8.9% | 5.1% to 15.3% | 4.0% to 18.8% | 10.0% |
| number | 5 | 13 | 10.6% | 6.3% to 17.2% | 5.0% to 20.9% | 10.0% |
| number | 6 | 19 | 15.4% | 10.1% to 22.9% | 8.4% to 26.6% | 10.0% |
| number | 7 | 6 | 4.9% | 2.3% to 10.2% | 1.7% to 13.5% | 10.0% |
| number | 8 | 18 | 14.6% | 9.5% to 21.9% | 7.8% to 25.7% | 10.0% |
| number | 9 | 9 | 7.3% | 3.9% to 13.3% | 3.0% to 16.8% | 10.0% |
| exact colour | red | 59 | 48.0% | 39.3% to 56.7% | 36.8% to 59.4% | 40.0% |
| exact colour | green | 39 | 31.7% | 24.1% to 40.4% | 22.1% to 43.2% | 40.0% |
| exact colour | violet | 0 | 0.0% | 0.0% to 3.0% | 0.0% to 5.1% | 0.0% |
| exact colour | red+violet | 12 | 9.8% | 5.7% to 16.3% | 4.8% to 18.8% | 10.0% |
| exact colour | green+violet | 13 | 10.6% | 6.3% to 17.2% | 5.3% to 19.8% | 10.0% |
| colour membership | red | 71 | 57.7% | 48.9% to 66.1% | 47.0% to 67.8% | 50.0% |
| colour membership | green | 52 | 42.3% | 33.9% to 51.1% | 32.2% to 53.0% | 50.0% |
| colour membership | violet | 25 | 20.3% | 14.2% to 28.3% | 13.1% to 30.2% | 20.0% |
| size | small | 58 | 47.2% | 38.6% to 55.9% | 37.4% to 57.2% | 50.0% |
| size | big | 65 | 52.8% | 44.1% to 61.4% | 42.8% to 62.6% | 50.0% |

'Expected' assumes every number is equally likely and is not a verified game rule. 'Outside' compares it with the 'all labels together' interval.

## Standard tests (Phase 2 and Phase 3A)

| From | Field | Test | p | Adjusted p | Result |
| --- | --- | --- | --- | --- | --- |
| Phase 2 | number | Number uniformity chi-square test | 0.282 | 0.847 | consistent with chance |
| Phase 2 | size | Big/Small exact binomial test | 0.589 | 1 | consistent with chance |
| Phase 2 | size | Gap-aware conditional binary runs test | 0.778 | 1 | consistent with chance |
| Phase 3A | number | Strongest link at any lag up to 10 | 0.833 | 1 | consistent with chance |
| Phase 3A | number | Next depends on last result | 0.299 | 1 | consistent with chance |
| Phase 3A | number | Next depends on last two | 0.775 | 1 | consistent with chance |
| Phase 3A | colour | Strongest link at any lag up to 10 | 0.941 | 1 | consistent with chance |
| Phase 3A | colour | Next depends on last result | 0.091 | 1 | consistent with chance |
| Phase 3A | colour | Next depends on last two | 0.641 | 1 | consistent with chance |
| Phase 3A | size | Strongest link at any lag up to 10 | 0.708 | 1 | consistent with chance |
| Phase 3A | size | Next depends on last result | 0.548 | 1 | consistent with chance |
| Phase 3A | size | Next depends on last two | 0.973 | 1 | consistent with chance |

## Random baseline

| Outcome | Correct | Accuracy | 95% interval | Chance rate |
| --- | --- | --- | --- | --- |
| number | 6 of 73 | 8.2% | 3.8% to 16.8% | 10.0% |
| colour | 14 of 73 | 19.2% | 11.8% to 29.7% | 25.0% |
| size | 38 of 73 | 52.1% | 40.8% to 63.1% | 50.0% |

Random guesses, not added to the stored prediction ledger. Any later method must beat this range on new records, not on the records used to develop it.

## Does any feature relate to the next result?

2,639 feature and outcome pairs on 73 rows with 10 past results: 0 unusual after adjusting for all pairs. Without that adjustment 149 would have looked unusual, against about 132 expected from chance alone.

Strongest links:

| Feature | Outcome | Correlation | p | Adjusted p | Result |
| --- | --- | --- | --- | --- | --- |
| rate_ABBB_exact_colour_w10 | next number is 3 | +0.366 | 0.001 | 0.771 | consistent with chance |
| longest_streak_member_violet_w10 | next number is 9 | +0.419 | 0.002 | 0.852 | consistent with chance |
| share_number_4_w10 | next is Big | -0.262 | 0.004 | 0.924 | consistent with chance |
| lag_5_number | next includes green | +0.336 | 0.004 | 0.985 | consistent with chance |
| lag_5_number | next includes red | -0.336 | 0.004 | 0.985 | consistent with chance |
| hot_ties_w10 | next number is 8 | +0.284 | 0.005 | 0.992 | consistent with chance |
| share_number_7_w10 | next number is 3 | -0.313 | 0.004 | 0.993 | consistent with chance |
| last_number_previous_gap_w10 | next number is 1 | -0.330 | 0.004 | 0.994 | consistent with chance |
| lag_10_size | next includes violet | -0.356 | 0.005 | 0.998 | consistent with chance |
| lag_10_size | next number is 5 | -0.352 | 0.002 | 0.998 | consistent with chance |

Each comparison used 999 reorderings of the same results inside each unbroken run, with every feature rebuilt each time.

## Recent feature updates

| Finished (UTC) | Cause | Status | New | Recalculated | Duplicates rejected |
| --- | --- | --- | --- | --- | --- |
| 2026-12-16T14:41:06+00:00 | research | updated | 123 | 0 | 0 |

## Warnings

- Phase 2 tests, Phase 3A tests and the feature screen are each held to a 5% chance of any false alarm, so up to 15% across all three.
- Numeric period order is an explicit unverified proxy for event chronology. Collection timestamps are not event times; source event order needs verification.
- 4 nonconsecutive observed transition(s) split the history; no streak, pattern, transition, or lag crosses these boundaries.
- 73 rows for 229 features: a model fitted to this set would mostly learn noise.
