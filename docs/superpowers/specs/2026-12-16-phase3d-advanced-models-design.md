# Phase 3D — Advanced models and training framework (requested 2026-12-16)

**Why:** let stronger model types compete as data grows, without letting complexity create false confidence.
Historical research only.

## Rules

- The Phase 3C promotion rule is unchanged: one challenger per cycle, tested on rounds nothing has used.
- A model type below its minimum number of training rounds is listed but never trained.
- Feature selection, scaling, tuning, calibration and ensemble weights use training rounds only.
- Every model outputs ten number probabilities; colour and Big/Small are sums of them.
- Modelling libraries are optional. Without one, its model types are "not installed" and the rest works.

## Parts

| Module | Task |
| --- | --- |
| `model_registry.py` | Model types, minimum data, allowed settings per data size, status |
| `feature_selection.py` | F test, mutual information, importance, components; learned on the rows given |
| `advanced_models.py`, `recurrent.py` | Training and prediction; checkpoints are JSON, never pickled code |
| `model_tuning.py` | Search, calibration, overfitting check, drift check, ensembles |
| `training_jobs.py` | Resource profiles, job status and finished tuning results beside the database |
| `training_worker.py` | Runs a cycle here or in its own process; follow, stop, recover |
| `integration.py` | Connection points for Phase 4 and Phase 5 |

## Decisions

- **No PyTorch.** It stops responding in one process with XGBoost or LightGBM on macOS and adds several
  hundred megabytes. The networks are small enough for NumPy and use PyTorch's equations.
- **Process, not thread,** once advanced models take part: native library faults stay outside the app. State
  travels through the job file, because the Windows app has no console output.
- **One calibration value per model.** More flexible calibration would itself overfit at these data sizes.
- **Retraining waits for 10% new rounds** (100 to 1,000). Retraining on nearly the same data finds nothing
  new, and every cycle makes the next promotion stricter.
- **Ensembles store their members by id and hash.** A changed member makes the ensemble unusable, which
  triggers the existing rollback.
- **Separate job file.** It can be deleted; models and predictions stay in the protected history database.

## Left for later

Scheduling beyond "after an import" (Phase 4), collection and the floating dashboard (Phase 5), Windows,
executable, graphics card and security verification (Phase 7).
