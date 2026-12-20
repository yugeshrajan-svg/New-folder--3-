# Phase 3B feature research

> These checks describe past records. A link marked unusual is a research hypothesis to confirm on new records, not a prediction rule, and 'consistent with chance' does not prove the results are random.

Stored records: **60** in unbroken runs of 30, 30. Missing periods: **10**. No feature crosses a missing period or a source change. Order comes from period IDs; event times are unverified.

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
| 5 | 50 | 123 | Far fewer rows than features: a fitted model would mostly learn noise. | yes |
| 10 | 40 | 229 | Far fewer rows than features: a fitted model would mostly learn noise. | yes |
| 20 | 20 | 305 | Far fewer rows than features: a fitted model would mostly learn noise. | yes |
| 50 | 0 | 381 | Empty: needs an unbroken run of 51; the longest unbroken run is 30. | no rows |
| 100 | 0 | 457 | Empty: needs an unbroken run of 101; the longest unbroken run is 30. | no rows |
| 500 | 0 | 533 | Empty: needs an unbroken run of 501; the longest unbroken run is 30. | no rows |

Rows have no blanks. Features and outcomes are in separate files whose rows line up.

## Colour streaks

Exact-colour streaks need the identical label, so red+violet ends a red streak. Membership streaks need the colour to be part of each result, so red+violet continues both a red and a violet streak.
Number 0 includes red and violet; number 5 includes green and violet.

| Definition | Longest streak | Latest streak |
| --- | --- | --- |
| Exact colour (identical label) | 4 | red x1 |
| Includes red | 5 | 1 |
| Includes green | 4 | — |
| Includes violet | 1 | — |

## Shares with 95% confidence intervals

| Field | Label | Count | Share | 95% interval | All labels together | Expected |
| --- | --- | --- | --- | --- | --- | --- |
| number | 0 | 5 | 8.3% | 3.6% to 18.1% | 2.6% to 23.8% | 10.0% |
| number | 1 | 7 | 11.7% | 5.8% to 22.2% | 4.3% to 27.9% | 10.0% |
| number | 2 | 5 | 8.3% | 3.6% to 18.1% | 2.6% to 23.8% | 10.0% |
| number | 3 | 11 | 18.3% | 10.6% to 29.9% | 8.3% to 35.7% | 10.0% |
| number | 4 | 8 | 13.3% | 6.9% to 24.2% | 5.3% to 29.9% | 10.0% |
| number | 5 | 4 | 6.7% | 2.6% to 15.9% | 1.8% to 21.6% | 10.0% |
| number | 6 | 5 | 8.3% | 3.6% to 18.1% | 2.6% to 23.8% | 10.0% |
| number | 7 | 3 | 5.0% | 1.7% to 13.7% | 1.1% to 19.3% | 10.0% |
| number | 8 | 8 | 13.3% | 6.9% to 24.2% | 5.3% to 29.9% | 10.0% |
| number | 9 | 4 | 6.7% | 2.6% to 15.9% | 1.8% to 21.6% | 10.0% |
| exact colour | red | 26 | 43.3% | 31.6% to 55.9% | 28.3% to 59.6% | 40.0% |
| exact colour | green | 25 | 41.7% | 30.1% to 54.3% | 26.9% to 58.1% | 40.0% |
| exact colour | violet | 0 | 0.0% | 0.0% to 6.0% | 0.0% to 10.0% | 0.0% |
| exact colour | red+violet | 5 | 8.3% | 3.6% to 18.1% | 2.8% to 22.1% | 10.0% |
| exact colour | green+violet | 4 | 6.7% | 2.6% to 15.9% | 2.0% to 20.0% | 10.0% |
| colour membership | red | 31 | 51.7% | 39.3% to 63.8% | 36.8% to 66.3% | 50.0% |
| colour membership | green | 29 | 48.3% | 36.2% to 60.7% | 33.7% to 63.2% | 50.0% |
| colour membership | violet | 9 | 15.0% | 8.1% to 26.1% | 7.1% to 29.0% | 20.0% |
| size | small | 36 | 60.0% | 47.4% to 71.4% | 45.6% to 72.9% | 50.0% |
| size | big | 24 | 40.0% | 28.6% to 52.6% | 27.1% to 54.4% | 50.0% |

'Expected' assumes every number is equally likely and is not a verified game rule. 'Outside' compares it with the 'all labels together' interval.

## Standard tests (Phase 2 and Phase 3A)

| From | Field | Test | p | Adjusted p | Result |
| --- | --- | --- | --- | --- | --- |
| Phase 2 | number | Number uniformity chi-square test | — | — | not enough data |
| Phase 2 | size | Big/Small exact binomial test | 0.155 | 0.310 | consistent with chance |
| Phase 2 | size | Gap-aware conditional binary runs test | 0.275 | 0.310 | consistent with chance |
| Phase 3A | number | Strongest link at any lag up to 10 | 0.467 | 1 | consistent with chance |
| Phase 3A | number | Next depends on last result | 0.899 | 1 | consistent with chance |
| Phase 3A | number | Next depends on last two | 0.336 | 1 | consistent with chance |
| Phase 3A | colour | Strongest link at any lag up to 10 | 0.635 | 1 | consistent with chance |
| Phase 3A | colour | Next depends on last result | 0.611 | 1 | consistent with chance |
| Phase 3A | colour | Next depends on last two | 0.114 | 1 | consistent with chance |
| Phase 3A | size | Strongest link at any lag up to 10 | 0.680 | 1 | consistent with chance |
| Phase 3A | size | Next depends on last result | 0.157 | 1 | consistent with chance |
| Phase 3A | size | Next depends on last two | 0.470 | 1 | consistent with chance |

## Random baseline

| Outcome | Correct | Accuracy | 95% interval | Chance rate |
| --- | --- | --- | --- | --- |
| number | 7 of 50 | 14.0% | 7.0% to 26.2% | 10.0% |
| colour | 10 of 50 | 20.0% | 11.2% to 33.0% | 25.0% |
| size | 22 of 50 | 44.0% | 31.2% to 57.7% | 50.0% |

Random guesses, not added to the stored prediction ledger. Any later method must beat this range on new records, not on the records used to develop it.

## Does any feature relate to the next result?

819 feature and outcome pairs on 50 rows with 5 past results: 0 unusual after adjusting for all pairs. Without that adjustment 0 would have looked unusual, against about 41 expected from chance alone.

Strongest links:

| Feature | Outcome | Correlation | p | Adjusted p | Result |
| --- | --- | --- | --- | --- | --- |
| share_number_1_w5 | next number is 8 | +0.515 | 0.050 | 0.550 | consistent with chance |
| rounds_since_number_3_w5 | next is Big | -0.266 | 0.050 | 0.950 | consistent with chance |
| lag_2_number | next includes violet | -0.339 | 0.050 | 0.950 | consistent with chance |
| lag_4_exact_colour = green | next number is 3 | +0.204 | 0.100 | 1 | consistent with chance |
| after_last_exact_colour_red_w5 | next number is 1 | +0.173 | 0.050 | 1 | consistent with chance |
| lag_2_number | next number is 8 | +0.257 | 0.100 | 1 | consistent with chance |
| lag_3_exact_colour = green | next is Big | +0.425 | 0.050 | 1 | consistent with chance |
| lag_1_exact_colour = red | next number is 4 | -0.302 | 0.100 | 1 | consistent with chance |
| share_number_8_w5 | next number is 6 | -0.248 | 0.050 | 1 | consistent with chance |
| share_number_8_w5 | next is Big | -0.298 | 0.050 | 1 | consistent with chance |

Each comparison used 19 reorderings of the same results inside each unbroken run, with every feature rebuilt each time.

## Recent feature updates

| Finished (UTC) | Cause | Status | New | Recalculated | Duplicates rejected |
| --- | --- | --- | --- | --- | --- |
| 2026-12-19T22:35:21+00:00 | command | unchanged | 0 | 0 | 0 |
| 2026-12-19T22:35:21+00:00 | command | updated | 60 | 0 | 0 |

## Warnings

- Phase 2 tests, Phase 3A tests and the feature screen are each held to a 5% chance of any false alarm, so up to 15% across all three.
- Numeric period order is an explicit unverified proxy for event chronology. Collection timestamps are not event times; source event order needs verification.
- 1 nonconsecutive observed transition(s) split the history; no streak, pattern, transition, or lag crosses these boundaries.
- 19 reorderings are too few to flag any feature. Use at least 20.
- 50 rows for 123 features: a model fitted to this set would mostly learn noise.
