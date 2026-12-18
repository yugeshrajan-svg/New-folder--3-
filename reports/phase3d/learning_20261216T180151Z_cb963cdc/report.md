# Phase 3D error analysis and model comparison

123 stored records. 300 evaluated predictions on 50 rounds.

Champion: Equal chances v1. 100 more evaluable rounds are needed before the next training.

Offline simulation on stored history. Past accuracy does not establish the probability of any future result.

## Accuracy on unseen rounds

| Model | Target | Rounds | Correct | Accuracy | 95% interval | Chance | p | Log loss | Chance log loss | Brier |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Champion at the time | Number | 50 | 6 | 12.0% | 5.6% to 23.8% | 10.0% | 0.768 | 2.3026 | 2.3026 | 0.9000 |
| Champion at the time | Exact colour | 50 | 24 | 48.0% | 34.8% to 61.5% | 40.0% | 0.312 | 1.2490 | 1.2490 | 0.6840 |
| Champion at the time | Big/Small | 50 | 23 | 46.0% | 33.0% to 59.6% | 50.0% | 0.672 | 0.6931 | 0.6931 | 0.5000 |
| Number frequency | Number | 50 | 7 | 14.0% | 7.0% to 26.2% | 10.0% | 0.460 | 2.3036 | 2.3026 | 0.9002 |
| Number frequency | Exact colour | 50 | 22 | 44.0% | 31.2% to 57.7% | 40.0% | 0.660 | 1.2495 | 1.2490 | 0.6834 |
| Number frequency | Big/Small | 50 | 24 | 48.0% | 34.8% to 61.5% | 50.0% | 0.888 | 0.6934 | 0.6931 | 0.5003 |
| Big/Small pattern | Number | 50 | 4 | 8.0% | 3.2% to 18.8% | 10.0% | 0.862 | 2.3044 | 2.3026 | 0.9004 |
| Big/Small pattern | Exact colour | 50 | 22 | 44.0% | 31.2% to 57.7% | 40.0% | 0.660 | 1.2490 | 1.2490 | 0.6832 |
| Big/Small pattern | Big/Small | 50 | 24 | 48.0% | 34.8% to 61.5% | 50.0% | 0.888 | 0.6934 | 0.6931 | 0.5003 |
| Markov, last number | Number | 50 | 7 | 14.0% | 7.0% to 26.2% | 10.0% | 0.460 | 2.3031 | 2.3026 | 0.9001 |
| Markov, last number | Exact colour | 50 | 22 | 44.0% | 31.2% to 57.7% | 40.0% | 0.660 | 1.2493 | 1.2490 | 0.6833 |
| Markov, last number | Big/Small | 50 | 24 | 48.0% | 34.8% to 61.5% | 50.0% | 0.888 | 0.6941 | 0.6931 | 0.5009 |
| Markov, last two numbers | Number | 50 | 7 | 14.0% | 7.0% to 26.2% | 10.0% | 0.460 | 2.3033 | 2.3026 | 0.9001 |
| Markov, last two numbers | Exact colour | 50 | 22 | 44.0% | 31.2% to 57.7% | 40.0% | 0.660 | 1.2491 | 1.2490 | 0.6833 |
| Markov, last two numbers | Big/Small | 50 | 24 | 48.0% | 34.8% to 61.5% | 50.0% | 0.888 | 0.6941 | 0.6931 | 0.5010 |
| Selected features | Number | 50 | 6 | 12.0% | 5.6% to 23.8% | 10.0% | 0.768 | 2.3026 | 2.3026 | 0.9000 |
| Selected features | Exact colour | 50 | 21 | 42.0% | 29.4% to 55.8% | 40.0% | 0.878 | 1.2489 | 1.2490 | 0.6840 |
| Selected features | Big/Small | 50 | 22 | 44.0% | 31.2% to 57.7% | 50.0% | 0.480 | 0.6932 | 0.6931 | 0.5000 |

## Reliability

| Model | Verdict | Detail |
| --- | --- | --- |
| Champion at the time | Reference: equal chances by definition | Every other model is measured against this one. |
| Number frequency | No better than equal chances so far | Over 50 unseen rounds it fitted the results 0.95 times as well as equal chances. 20 times would be clear evidence. |
| Big/Small pattern | No better than equal chances so far | Over 50 unseen rounds it fitted the results 0.91 times as well as equal chances. 20 times would be clear evidence. |
| Markov, last number | No better than equal chances so far | Over 50 unseen rounds it fitted the results 0.98 times as well as equal chances. 20 times would be clear evidence. |
| Markov, last two numbers | No better than equal chances so far | Over 50 unseen rounds it fitted the results 0.96 times as well as equal chances. 20 times would be clear evidence. |
| Selected features | No better than equal chances so far | Over 50 unseen rounds it fitted the results 1 times as well as equal chances. 20 times would be clear evidence. |

## Cycle 1: first training

Tested on 50 rounds, periods 20261216100051007 to 20261216100051073. Champion kept. On 50 rounds neither model had seen, the challenger fitted the results 0.91 times as well as the champion; 40 times is required.

### Equal chances v1

Measurable weaknesses: class imbalance. The number of misses is still what chance alone gives, so no learnable cause of individual misses was identified.

| Cause | Verdict | Evidence | Adjusted p |
| --- | --- | --- | --- |
| Incorrect pattern assumption | not applicable | This model assumes no pattern. | — |
| Overfitting | not applicable | This model learns nothing from the data. | — |
| Too few training records | not applicable | This model has nothing to fit. | — |
| Excessive or irrelevant features | not applicable | This model does not use the feature list. | — |
| Class imbalance | found | Never predicted: red+violet (came up 8 times). Naming only the most likely colour misses every rarer one. Numbers came up 2 to 8 times each (p = 0.66 for equal shares). | — |
| Missing periods | not enough data | 10 rounds in the test span could not be evaluated after missing periods. Comparing accuracy soon after a gap needs 20 rounds on each side; there are 10 and 40. | — |
| Distribution change | not found | Number shares differ by 22.3% between training and test rounds. | 0.863 |
| Poor probability calibration | not found | Average gap: number off by 2.0 points (a perfect model: 3.4); colour off by 8.0 points (a perfect model: 5.4); Big/Small off by 4.0 points (a perfect model: 5.4). | 0.896 |
| Random variation | explains the misses | Misses in 50 rounds: number 44 (39 to 49), colour 26 (22 to 38), Big/Small 27 (17 to 33). Chance alone keeps all three inside the ranges shown 95% of the time. The number of misses needs no other explanation, although the causes found above are real weaknesses. | — |

### Number frequency v1

Measurable weaknesses: too few training records, class imbalance. The number of misses is still what chance alone gives, so no learnable cause of individual misses was identified.

| Cause | Verdict | Evidence | Adjusted p |
| --- | --- | --- | --- |
| Incorrect pattern assumption | not found | Assumption: Numbers that came up more often stay more likely. The model expected to give the results 0.01 points more probability than equal chances; it gave -0.01. These rounds do not confirm the pattern. | 1 |
| Overfitting | possible | Compared with equal chances, log loss was 0.0101 better on the training rounds and 0.0010 worse on unseen ones. | 1 |
| Too few training records | found | 63 training rounds for 9 adjustable values; 90 is a reasonable minimum. | — |
| Excessive or irrelevant features | not applicable | This model does not use the feature list. | — |
| Class imbalance | found | Never predicted: green (came up 16 times), red+violet (came up 8 times). Naming only the most likely colour misses every rarer one. Numbers came up 2 to 8 times each (p = 0.66 for equal shares). | — |
| Missing periods | not enough data | 10 rounds in the test span could not be evaluated after missing periods. Comparing accuracy soon after a gap needs 20 rounds on each side; there are 10 and 40. | — |
| Distribution change | not found | Number shares differ by 22.3% between training and test rounds. | 1 |
| Poor probability calibration | not found | Average gap: number off by 3.7 points (a perfect model: 3.6); colour off by 3.5 points (a perfect model: 5.4); Big/Small off by 2.3 points (a perfect model: 5.5). | 1 |
| Random variation | explains the misses | Misses in 50 rounds: number 43 (39 to 49), colour 28 (22 to 38), Big/Small 26 (17 to 33). Chance alone keeps all three inside the ranges shown 95% of the time. The number of misses needs no other explanation, although the causes found above are real weaknesses. | — |

### Big/Small pattern v1

Measurable weaknesses: too few training records, class imbalance. The number of misses is still what chance alone gives, so no learnable cause of individual misses was identified.

| Cause | Verdict | Evidence | Adjusted p |
| --- | --- | --- | --- |
| Incorrect pattern assumption | not found | Assumption: The last three Big/Small results say something about the next number. The model expected to give the results 0.01 points more probability than equal chances; it gave -0.01. These rounds do not confirm the pattern. | 1 |
| Overfitting | possible | Compared with equal chances, log loss was 0.0190 better on the training rounds and 0.0018 worse on unseen ones. | 1 |
| Too few training records | found | 63 training rounds for 72 adjustable values; 720 is a reasonable minimum. | — |
| Excessive or irrelevant features | not applicable | This model does not use the feature list. | — |
| Class imbalance | found | Never predicted: green (came up 16 times), red+violet (came up 8 times). Naming only the most likely colour misses every rarer one. Numbers came up 2 to 8 times each (p = 0.66 for equal shares). | — |
| Missing periods | not enough data | 10 rounds in the test span could not be evaluated after missing periods. Comparing accuracy soon after a gap needs 20 rounds on each side; there are 10 and 40. | — |
| Distribution change | not found | Number shares differ by 22.3% between training and test rounds. | 1 |
| Poor probability calibration | not found | Average gap: number off by 6.2 points (a perfect model: 4.9); colour off by 5.8 points (a perfect model: 7.8); Big/Small off by 2.4 points (a perfect model: 7.8). | 1 |
| Random variation | explains the misses | Misses in 50 rounds: number 46 (39 to 49), colour 28 (22 to 38), Big/Small 26 (17 to 33). Chance alone keeps all three inside the ranges shown 95% of the time. The number of misses needs no other explanation, although the causes found above are real weaknesses. | — |

### Markov, last number v1

Measurable weaknesses: too few training records, class imbalance. The number of misses is still what chance alone gives, so no learnable cause of individual misses was identified.

| Cause | Verdict | Evidence | Adjusted p |
| --- | --- | --- | --- |
| Incorrect pattern assumption | not found | Assumption: The last number says something about the next one. The model expected to give the results 0.01 points more probability than equal chances; it gave +0.00. These rounds do not confirm the pattern. | 1 |
| Overfitting | possible | Compared with equal chances, log loss was 0.0194 better on the training rounds and 0.0005 worse on unseen ones. | 1 |
| Too few training records | found | 63 training rounds for 90 adjustable values; 900 is a reasonable minimum. | — |
| Excessive or irrelevant features | not applicable | This model does not use the feature list. | — |
| Class imbalance | found | Never predicted: green (came up 16 times), red+violet (came up 8 times). Naming only the most likely colour misses every rarer one. Numbers came up 2 to 8 times each (p = 0.66 for equal shares). | — |
| Missing periods | not enough data | 10 rounds in the test span could not be evaluated after missing periods. Comparing accuracy soon after a gap needs 20 rounds on each side; there are 10 and 40. | — |
| Distribution change | not found | Number shares differ by 22.3% between training and test rounds. | 1 |
| Poor probability calibration | not found | Average gap: number off by 3.6 points (a perfect model: 5.1); colour off by 4.0 points (a perfect model: 7.6); Big/Small off by 6.1 points (a perfect model: 7.8). | 1 |
| Random variation | explains the misses | Misses in 50 rounds: number 43 (39 to 49), colour 28 (22 to 38), Big/Small 26 (17 to 33). Chance alone keeps all three inside the ranges shown 95% of the time. The number of misses needs no other explanation, although the causes found above are real weaknesses. | — |

### Markov, last two numbers v1

Measurable weaknesses: too few training records, class imbalance. The number of misses is still what chance alone gives, so no learnable cause of individual misses was identified.

| Cause | Verdict | Evidence | Adjusted p |
| --- | --- | --- | --- |
| Incorrect pattern assumption | not found | Assumption: The last two numbers say something about the next one. The model expected to give the results 0.01 points more probability than equal chances; it gave +0.00. These rounds do not confirm the pattern. | 1 |
| Overfitting | possible | Compared with equal chances, log loss was 0.0284 better on the training rounds and 0.0007 worse on unseen ones. | 1 |
| Too few training records | found | 63 training rounds for 900 adjustable values; 9,000 is a reasonable minimum. | — |
| Excessive or irrelevant features | not applicable | This model does not use the feature list. | — |
| Class imbalance | found | Never predicted: green (came up 16 times), red+violet (came up 8 times). Naming only the most likely colour misses every rarer one. Numbers came up 2 to 8 times each (p = 0.66 for equal shares). | — |
| Missing periods | not enough data | 10 rounds in the test span could not be evaluated after missing periods. Comparing accuracy soon after a gap needs 20 rounds on each side; there are 10 and 40. | — |
| Distribution change | not found | Number shares differ by 22.3% between training and test rounds. | 1 |
| Poor probability calibration | not found | Average gap: number off by 3.6 points (a perfect model: 5.1); colour off by 8.9 points (a perfect model: 7.7); Big/Small off by 8.1 points (a perfect model: 7.9). | 1 |
| Random variation | explains the misses | Misses in 50 rounds: number 43 (39 to 49), colour 28 (22 to 38), Big/Small 26 (17 to 33). Chance alone keeps all three inside the ranges shown 95% of the time. The number of misses needs no other explanation, although the causes found above are real weaknesses. | — |

### Selected features v1

Measurable weaknesses: too few training records, excessive or irrelevant features, class imbalance. The number of misses is still what chance alone gives, so no learnable cause of individual misses was identified.

| Cause | Verdict | Evidence | Adjusted p |
| --- | --- | --- | --- |
| Incorrect pattern assumption | not found | Assumption: A few features chosen from the catalogue say something about the next number. The model expected to give the results 0.00 points more probability than equal chances; it gave +0.00. These rounds do not confirm the pattern. | 1 |
| Overfitting | possible | Compared with equal chances, log loss was 0.0048 better on the training rounds and 0.0000 worse on unseen ones. | 1 |
| Too few training records | found | 63 training rounds for 27 adjustable values; 270 is a reasonable minimum. | — |
| Excessive or irrelevant features | found | 2 chosen from 134 columns. The strongest has p = 0.79 after allowing for that many tries. Earlier parts of the training rounds led to 4 different features; 0 of them were chosen every time. | — |
| Class imbalance | found | Never predicted: red+violet (came up 8 times). Naming only the most likely colour misses every rarer one. Numbers came up 2 to 8 times each (p = 0.66 for equal shares). | — |
| Missing periods | not enough data | 10 rounds in the test span could not be evaluated after missing periods. Comparing accuracy soon after a gap needs 20 rounds on each side; there are 10 and 40. | — |
| Distribution change | not found | Number shares differ by 22.3% between training and test rounds. | 1 |
| Poor probability calibration | not found | Average gap: number off by 1.9 points (a perfect model: 5.0); colour off by 10.9 points (a perfect model: 7.7); Big/Small off by 6.0 points (a perfect model: 7.7). | 1 |
| Random variation | explains the misses | Misses in 50 rounds: number 44 (39 to 49), colour 29 (22 to 38), Big/Small 28 (17 to 33). Chance alone keeps all three inside the ranges shown 95% of the time. The number of misses needs no other explanation, although the causes found above are real weaknesses. | — |

## Model types

98 rounds can be used for the next training.

| Model type | Group | Minimum rounds | Status | Note |
| --- | --- | --- | --- | --- |
| Equal chances | Statistical | 0 | active | Always trained. |
| Number frequency | Statistical | 0 | active | Always trained. |
| Big/Small pattern | Statistical | 0 | active | Always trained. |
| Markov, last number | Markov chain | 0 | active | Always trained. |
| Markov, last two numbers | Markov chain | 0 | active | Always trained. |
| Selected features | Linear | 0 | active | Always trained. |
| Bayesian averaging | Bayesian | 300 | waiting for data | Needs 202 more training rounds. |
| Online learning | Online | 600 | waiting for data | Needs 502 more training rounds. |
| Logistic regression | Linear | 600 | waiting for data | Needs 502 more training rounds. |
| Random Forest | Trees | 2000 | waiting for data | Needs 1,902 more training rounds. |
| Extra Trees | Trees | 2000 | waiting for data | Needs 1,902 more training rounds. |
| Gradient Boosting | Boosting | 2000 | waiting for data | Needs 1,902 more training rounds. |
| XGBoost | Boosting | 3000 | waiting for data | Needs 2,902 more training rounds. |
| LightGBM | Boosting | 3000 | waiting for data | Needs 2,902 more training rounds. |
| CatBoost | Boosting | 3000 | waiting for data | Needs 2,902 more training rounds. |
| GRU network | Neural network | 6000 | waiting for data | Needs 5,902 more training rounds. |
| LSTM network | Neural network | 6000 | waiting for data | Needs 5,902 more training rounds. |
| Weighted ensemble | Ensemble | 600 | waiting for data | Needs 502 more training rounds. |
| Stacking ensemble | Ensemble | 2000 | waiting for data | Needs 1,902 more training rounds. |

## What chance alone scores

| Definition | Always naming | Accuracy | Log loss | Brier |
| --- | --- | --- | --- | --- |
| Number | any label | 10.0% | 2.3026 | 0.9000 |
| Exact colour | red or green | 40.0% | 1.1935 | 0.6600 |
| Exact colour | red+violet | 10.0% | 1.1935 | 0.6600 |
| Exact colour | green+violet | 10.0% | 1.1935 | 0.6600 |
| Big/Small | any label | 50.0% | 0.6931 | 0.5000 |
| Result includes red | yes to red | 50.0% | 0.6931 | 0.2500 |
| Result includes green | yes to green | 50.0% | 0.6931 | 0.2500 |
| Result includes violet | yes to violet | 20.0% | 0.5004 | 0.1600 |

## Recommended research improvements

1. Import 100 more rounds in unbroken runs. Every training needs rounds that no earlier decision has used.
2. Fill the 35 missing periods if the source still has them. Each gap restarts the history; 25 of 123 stored rounds have too little history to evaluate.
3. Treat accuracy as provisional until about 1,856 rounds are evaluated. That many are needed to notice number accuracy rising from 10% to 12.0%; 50 are evaluated now.
4. Keep the strongest smoothing for every trained model. Overfitting: possible in 5 of 6 models.
5. Do not trust flexible models yet: every trained model. Too few training records: found in 5 of 6 models.
6. Do not add features; the chosen ones are no better than chance picks. Excessive or irrelevant features: found in 1 of 6 models.
7. Judge colour by its probabilities, not only by hits. Class imbalance: found in 6 of 6 models.
8. Do not add more complex models yet. No model has shown an improvement on unseen rounds that chance cannot explain.

## Training history

| Time (UTC) | Event | Model | Details |
| --- | --- | --- | --- |
| 2026-12-16T17:55:09.274342+00:00 | Champion kept | Equal chances v1 | Champion kept. On 50 rounds neither model had seen, the challenger fitted the results 0.91 times as well as the champion; 40 times is required. |
| 2026-12-16T17:55:09.141633+00:00 | Training started | Big/Small pattern v1 | first training |
| 2026-12-16T17:55:09.138604+00:00 | First champion | Equal chances v1 | Every other model has to beat equal chances first. |
