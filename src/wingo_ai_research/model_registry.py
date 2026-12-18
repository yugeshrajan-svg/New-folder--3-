"""Which advanced models exist, what they need, and how far they may be tuned.

Every model type has a minimum number of training rounds. Below it the type is
listed but never trained. The minimum only allows a model to be tried; an
independent test still decides whether it is ever used.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from importlib import import_module
from importlib.util import find_spec

from . import advanced_models as models
from .feature_selection import MAX_FEATURES, ROWS_PER_INPUT
from .learning_models import FAMILIES, FEATURE_MODEL, Family

# Dimension name -> choices, from simplest to most flexible.
Space = dict[str, tuple]
NEUTRAL = (
    "selection",
    "window",
    "calibration",
    "balance",
)  # alternatives, not more or less flexible
_INSTALL = {
    "sklearn": "scikit-learn",
    "xgboost": "xgboost",
    "lightgbm": "lightgbm",
    "catboost": "catboost",
}


@dataclass(frozen=True, slots=True)
class AdvancedFamily(Family):
    group: str = ""
    minimum_rounds: int = 0
    space: Callable[[int], Space] = lambda rows: {}
    library: str | None = None  # needed for training
    predict_library: bool = False  # also needed for prediction
    gpu: bool = False
    update: Callable | None = None  # continue an earlier version with new rounds only

    def can_train(self) -> bool:
        return self.library is None or installed(self.library)

    def can_predict(self) -> bool:
        return not self.predict_library or loads(self.library)


@cache
def installed(library: str) -> bool:
    """Quick check that does not load the library."""
    return find_spec(library) is not None


@cache
def loads(library: str) -> bool:
    """Whether the library really starts, for example with its system files present."""
    if not installed(library):
        return False
    try:
        import_module(library)
    except Exception:  # each library reports a missing system file in its own way
        return False
    return True


def _up_to(choices: tuple, limit: float) -> tuple:
    return tuple(choice for choice in choices if choice <= limit) or choices[:1]


def _windows(rows: int, minimum: int) -> tuple:
    """All rounds, or only the latest ones when that still leaves enough."""
    return (0, *(size for size in (5000, 3000, 2000, 1000, 500) if minimum <= size < 0.8 * rows))


def _features(rows: int) -> tuple:
    return _up_to((3, 5, 10, 20, 40), min(MAX_FEATURES, rows // ROWS_PER_INPUT))


def _depth(rows: int) -> tuple:
    return _up_to((1, 2, 3, 4), 2 if rows < 4000 else 3 if rows < 8000 else 4)


_LEAVES = (0.05, 0.03, 0.02, 0.01)


def _selected(space: Callable[[int], Space], minimum: int, *extra: str) -> Callable[[int], Space]:
    def complete(rows: int) -> Space:
        return {
            "features": _features(rows),
            **space(rows),
            "selection": (
                "f_test",
                "mutual_information",
                *(("importance", "rfe") if installed("sklearn") else ()),
                *extra,
            ),
            "balance": ("natural", "tempered"),
            "window": _windows(rows, minimum),
        }

    return complete


def _forest_space(rows: int) -> Space:
    return {"depth": _depth(rows), "leaf_share": _LEAVES, "trees": (100, 200)}


def _boost_space(rows: int) -> Space:
    return {
        "depth": _depth(rows),
        "rounds": (20, 40, 80, 160) if rows >= 4000 else (20, 40, 80),
        "rate": (0.02, 0.05, 0.1),
        "penalty": (100, 30, 10, 3),
        "leaf_share": _LEAVES,
    }


def _sklearn_boost_space(rows: int) -> Space:
    space = _boost_space(rows)
    return {
        **{name: space[name] for name in ("depth", "rate", "leaf_share")},
        "rounds": (10, 20, 40),
    }


def _catboost_space(rows: int) -> Space:
    return {name: value for name, value in _boost_space(rows).items() if name != "leaf_share"}


def _recurrent_space(minimum: int) -> Callable[[int], Space]:
    return lambda rows: {
        "hidden": _up_to((4, 8, 16), rows / 600),
        "epochs": (2, 5, 10, 20),
        "decay": (0.01, 0.003, 0.001),
        "window": _windows(rows, minimum),
    }


def _count(state: dict) -> int:
    return state["parameters"]


def _tree_family(name, title, assumption, train, chances, minimum, space, library, **more):
    return AdvancedFamily(
        name,
        title,
        assumption,
        (),
        models.feature_fit(train),
        models.feature_predict(chances),
        _count,
        group="Trees" if "Forest" in title or "Trees" in title else "Boosting",
        minimum_rounds=minimum,
        space=_selected(space, minimum),
        library=library,
        **more,
    )


def _recurrent_family(cell: str, title: str) -> AdvancedFamily:
    return AdvancedFamily(
        cell,
        title,
        "The order of the last ten numbers says something about the next one.",
        (),
        models.recurrent_fit(cell),
        models.recurrent_predict(cell),
        _count,
        group="Neural network",
        minimum_rounds=6000,
        space=_recurrent_space(6000),
    )


def _ensemble(name: str, title: str, assumption: str, combine, minimum: int) -> AdvancedFamily:
    return AdvancedFamily(
        name,
        title,
        assumption,
        (),
        None,
        combine,
        lambda state: len(state["weights"]),
        group="Ensemble",
        minimum_rounds=minimum,
    )


_JOINT = "Selected features act together, not one by one."
WEIGHTED, STACKING = "weighted_ensemble", "stacking_ensemble"
# From simplest to most flexible; near-equal scores are settled in this order.
ADVANCED: dict[str, AdvancedFamily] = {
    family.name: family
    for family in (
        AdvancedFamily(
            "bayesian",
            "Bayesian averaging",
            "One of several memory lengths fits the history best.",
            (),
            models.fit_bayesian,
            models.predict_bayesian,
            _count,
            group="Bayesian",
            minimum_rounds=300,
            space=lambda rows: {"strength": (300, 100, 30, 10), "window": _windows(rows, 300)},
        ),
        AdvancedFamily(
            "online",
            "Online learning",
            "Links between recent numbers and the next one can be learned round by round.",
            (),
            models.fit_online,
            models.predict_online,
            _count,
            group="Online",
            minimum_rounds=600,
            space=lambda rows: {
                "memory": (1, 2, 3),
                "rate": (0.01, 0.03, 0.1, 0.3),
                "window": _windows(rows, 600),
            },
            update=models.update_online,
        ),
        AdvancedFamily(
            "logistic_regression",
            "Logistic regression",
            "Selected features each add a fixed amount to the chance of a number.",
            (),
            models.feature_fit(models.train_logistic),
            models.feature_predict(models.logistic_chances),
            _count,
            group="Linear",
            minimum_rounds=600,
            space=_selected(
                lambda rows: {"freedom": (0.0001, 0.001, 0.01, 0.1)}, 600, "components"
            ),
            library="sklearn",
        ),
        _tree_family(
            "random_forest",
            "Random Forest",
            _JOINT,
            models.forest_trainer("RandomForestClassifier"),
            models.forest_chances,
            2000,
            _forest_space,
            "sklearn",
        ),
        _tree_family(
            "extra_trees",
            "Extra Trees",
            _JOINT,
            models.forest_trainer("ExtraTreesClassifier"),
            models.forest_chances,
            2000,
            _forest_space,
            "sklearn",
        ),
        _tree_family(
            "gradient_boosting",
            "Gradient Boosting",
            _JOINT,
            models.train_gradient_boosting,
            models.gradient_boosting_chances,
            2000,
            _sklearn_boost_space,
            "sklearn",
        ),
        _tree_family(
            "xgboost",
            "XGBoost",
            _JOINT,
            models.train_xgboost,
            models.xgboost_chances,
            3000,
            _boost_space,
            "xgboost",
            predict_library=True,
            gpu=True,
        ),
        _tree_family(
            "lightgbm",
            "LightGBM",
            _JOINT,
            models.train_lightgbm,
            models.lightgbm_chances,
            3000,
            _boost_space,
            "lightgbm",
            predict_library=True,
        ),
        _tree_family(
            "catboost",
            "CatBoost",
            _JOINT,
            models.train_catboost,
            models.catboost_chances,
            3000,
            _catboost_space,
            "catboost",
            predict_library=True,
            gpu=True,
        ),
        _recurrent_family("gru", "GRU network"),
        _recurrent_family("lstm", "LSTM network"),
        _ensemble(
            WEIGHTED,
            "Weighted ensemble",
            "Models that predicted best lately deserve the most weight.",
            models.weighted_chances,
            600,
        ),
        _ensemble(
            STACKING,
            "Stacking ensemble",
            "A second model can learn how far to trust each model.",
            models.stacked_chances,
            2000,
        ),
    )
}
ENSEMBLES = (WEIGHTED, STACKING)
_GROUPS = {"markov_1": "Markov chain", "markov_2": "Markov chain", FEATURE_MODEL: "Linear"}


def active_families(training_rounds: int) -> list[AdvancedFamily]:
    """Single models that may be trained now; ensembles are built from their results."""
    return [
        family
        for family in ADVANCED.values()
        if family.name not in ENSEMBLES
        and training_rounds >= family.minimum_rounds
        and family.can_train()
    ]


def registry_status(training_rounds: int) -> list[dict]:
    """Every model type with its group, requirement and whether it may be trained."""
    rows = [
        {
            "name": family.name,
            "title": family.title,
            "group": _GROUPS.get(family.name, "Statistical"),
            "minimum_rounds": 0,
            "gpu": False,
            "status": "active",
            "note": "Always trained.",
        }
        for family in FAMILIES.values()
    ]
    for family in ADVANCED.values():
        missing = max(family.minimum_rounds - training_rounds, 0)
        if not family.can_train():
            status = "not installed"
            note = f"Needs the package {_INSTALL[family.library]}."
            if missing:
                note += f" Also needs {missing:,} more training rounds."
        elif missing:
            status, note = "waiting for data", f"Needs {missing:,} more training rounds."
        else:
            status, note = "active", "Trained in the next cycle."
        rows.append(
            {
                "name": family.name,
                "title": family.title,
                "group": family.group,
                "minimum_rounds": family.minimum_rounds,
                "gpu": family.gpu,
                "status": status,
                "note": note,
            }
        )
    return rows


@cache
def gpu_available() -> bool:
    """Detect a visible NVIDIA GPU and a backend that can use it."""
    import shutil
    import subprocess

    command = shutil.which("nvidia-smi")
    if command is None:
        return False
    try:
        listing = subprocess.check_output(
            [command, "-L"],
            text=True,
            timeout=2,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return False
    if "UUID: GPU-" not in listing:
        return False
    if loads("xgboost"):
        import xgboost

        if xgboost.build_info().get("USE_CUDA"):
            return True
    if loads("catboost"):
        from catboost.utils import get_gpu_device_count

        try:
            return get_gpu_device_count() > 0
        except RuntimeError:
            return False
    return False
