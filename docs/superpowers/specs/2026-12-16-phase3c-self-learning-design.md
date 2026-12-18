# Phase 3C — Automatic feedback, error analysis and self-learning foundation (requested 2026-12-16)

**Why:** record every simulated prediction before its result is revealed, explain failures honestly, and let
models improve only when independent later data shows a real improvement. Historical research only.

## Rules

- A prediction is committed to the database before the matching result is read. The result is added
  afterwards, in a separate row that the database checks against the stored history.
- Predictions, results, models, runs, reports and events can only be added. The database refuses changes,
  deletions and `INSERT OR REPLACE` (which skips delete triggers by default, so it has its own guard).
- Nothing bridges a missing period. Training may pool separate runs of records, but every input of a row
  comes from its own unbroken run.
- Number probabilities are the model's output. Exact colour, red/green/violet membership and Big/Small are
  sums of them, so the four views can never contradict each other.
- The equal-chances model is the first champion. Every other model has to beat it.

## Where data lives

New `learning_*` tables in the history database, so evaluations are part of every backup. The core schema
stays at version 2. The Phase 3B feature file stays separate because it can be rebuilt; evaluations cannot.

| Table | Content |
| --- | --- |
| `learning_models` | Family, version, settings, chosen features, training dataset version, checkpoint and its hash |
| `learning_runs` | One training cycle: test rounds, champion, challenger, tuning scores, dataset version |
| `learning_predictions` | Period, model, input snapshot, probabilities, predicted labels, time |
| `learning_results` | Actual labels, correct or not, per-prediction error details, time |
| `learning_reports` | Error analysis of each finished cycle |
| `learning_events` | Training history: triggers, promotions, retained champions, rollbacks, interruptions |
| `learning_evaluations` | View that joins a prediction with its result |

Checkpoints are JSON with a SHA-256 hash. No pickled code is stored or loaded.

## Training cycle

1. **Split by time.** The newest unused rounds are the test block (50 to 1,000). Everything earlier is for
   training. A round that decided one cycle is never used to decide another.
2. **Tune** each model family on earlier data only, with expanding folds. The simplest setting within one
   standard error of the best wins.
3. **Choose one challenger** from the training data, the same way.
4. **Simulate** the test block round by round for the champion, the challenger and the other families.
5. **Decide.** The challenger is promoted only if all three hold on the test block:
   - its probabilities fit the results at least `1/a` times as well as the champion's;
   - the average log-loss gain is at least 0.01 per round;
   - the lower confidence bound of that gain is above zero.

   `a` is 0.05 / (k(k+1)) for the k-th cycle, so the allowance adds up to at most 5% over all cycles.
6. **Watch.** As results arrive, the champion and its predecessor are both scored. The predecessor returns as
   soon as it fits the results 20 times as well, or if the champion's checkpoint fails its hash check.

An interrupted simulation continues from the last stored round after a restart.

## Models

Equal chances, number frequency, Big/Small pattern, Markov order 1 and 2, and a regularised softmax on
selected features. All use numpy and scipy, already shipped with the app. Random Forest, XGBoost and
ensembles remain planned; the registry lists them and accepts them without changes to the rest.

**Feature selection** ranks every feature usable at the chosen amount of history (all 618 at 500 past
results) inside each training fold, drops near duplicates, and allows at most one feature per 20 rows.

## Approaches considered

1. **Fixed checkpoints tested on fresh data (chosen).** What was tested is exactly what is used.
2. Refit before every round: adapts faster, but no tested version would ever be the one in use.
3. Reuse one hold-out for every comparison: simple, but after enough tries something wins by luck.

## Retraining triggers

100 new rounds, or 50 when the number distribution changed or the champion does worse than its own
probabilities predict. A trigger is checked after each import and app refresh.

## Error analysis

Each cause has a measurement and a verdict: found, possible, not found, not enough data or not applicable.
Tests are Holm-adjusted together. A single miss is never given a cause; only its conditions are stored.
What remains is compared with the number of misses chance alone produces.

## Interface

An **Error analysis** button in the header opens its own window. Training runs in the background without
blocking imports. Commands: `self-learning`, `learning-status`, `error-analysis`.
