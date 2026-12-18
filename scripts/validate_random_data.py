"""Validate the Phase 3B features and checks on synthetic histories.

Pure noise shows how often the checks raise a false alarm. Histories with a
planted rule show whether a real signal would be found at the same size. All
histories use unbroken runs separated by missing periods, by default the same
run lengths as the project's imported history. Nothing here reads or writes
the application's own database.
"""

import argparse
import json
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from wingo_ai_research.database import HistoryRepository  # noqa: E402
from wingo_ai_research.dataset_audit import expected_labels  # noqa: E402
from wingo_ai_research.domain import ResultRecord  # noqa: E402
from wingo_ai_research.feature_engine import CATALOGUE, compute_features  # noqa: E402
from wingo_ai_research.feature_store import FeatureStore  # noqa: E402
from wingo_ai_research.feature_verification import (  # noqa: E402
    confidence_intervals,
    feature_screen,
    wilson_interval,
)
from wingo_ai_research.research_sequence import build_sequence  # noqa: E402


def noise(rng, size):
    return rng.integers(0, 10, size).tolist()


def alternating_size(rng, size, strength=0.8):
    """Big and Small switch with this probability instead of one half."""
    big, numbers = False, []
    for _ in range(size):
        big = not big if rng.random() < strength else big
        numbers.append(int(rng.integers(0, 5)) + 5 * big)
    return numbers


def repeated_number(rng, size, strength=0.4, lag=1):
    """A result copies the one ``lag`` rounds earlier with this probability."""
    numbers = []
    for index in range(size):
        copied = index >= lag and rng.random() < strength
        numbers.append(numbers[index - lag] if copied else int(rng.integers(0, 10)))
    return numbers


PLANTED = {
    "Big/Small alternates 80% of the time": alternating_size,
    "Number repeats the last result 40% of the time": repeated_number,
    "Number repeats the result 3 rounds back 50% of the time": partial(
        repeated_number, strength=0.5, lag=3
    ),
}


def periods(runs):
    found, start = [], 1
    for length in runs:
        found += range(start, start + length)
        start += length + 5
    return found


def records(numbers, period_ids):
    return [
        ResultRecord(
            str(period),
            number,
            *expected_labels(number),
            datetime(2026, 1, 1, tzinfo=UTC),
            data_source="synthetic",
            timestamp_kind="collection",
        )
        for number, period in zip(numbers, period_ids, strict=True)
    ]


def screened(job):
    name, seed, runs, level, reorderings = job
    generate = noise if name == "noise" else PLANTED[name]
    rng = np.random.default_rng([seed, len(name)])
    history = records(generate(rng, sum(runs)), periods(runs))
    result = feature_screen(
        build_sequence(history, order="period"), level=level, reorderings=reorderings, seed=seed
    )
    outside = {}
    for item in confidence_intervals(history):
        outside[item["field"]] = outside.get(item["field"], False) or not item["reference_inside"]
    return {
        "name": name,
        "flagged": result["unusual"] > 0,
        "pairs": result["pairs_tested"],
        "unadjusted": result["unadjusted_below_significance"],
        "outside": outside,
    }


def consistent(job):
    """Random import batches must give the same features as one full calculation."""
    seed, runs = job
    rng = np.random.default_rng([seed, 999])
    period_ids = periods(runs)
    history = records(noise(rng, len(period_ids)), period_ids)
    order = rng.permutation(len(history))
    with tempfile.TemporaryDirectory(prefix="wingo-validate-") as folder:
        repository = HistoryRepository(Path(folder) / "history.sqlite3")
        repository.initialize()
        store = FeatureStore(repository)
        for batch in np.array_split(order, 6):
            # One repeated record per batch: duplicates must change nothing.
            chosen = [history[index] for index in (*batch, batch[0])]
            repository.import_records(chosen, source_name="synthetic")
            if store.update().status != "updated":
                return {"same": False, "leak_free": False}
        stored = store.rows()
    same = leak_free = True
    for segment in build_sequence(history, order="period").segments:
        full = compute_features(segment)
        same &= all(
            np.array_equal(stored[row.period_id], values, equal_nan=True)
            for row, values in zip(segment, full, strict=True)
        )
        cut = int(rng.integers(0, len(segment)))
        changed = records(
            [row.number if i < cut else 9 - row.number for i, row in enumerate(segment)],
            [row.period_id for row in segment],
        )
        altered = compute_features(tuple(changed))
        leak_free &= np.array_equal(full[: cut + 1], altered[: cut + 1], equal_nan=True)
    return {"same": bool(same), "leak_free": bool(leak_free)}


def rate(count, total):
    return {
        "count": count,
        "of": total,
        "share": count / total,
        "interval_95": wilson_interval(count, total, 0.95),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--noise-histories", type=int, default=400)
    parser.add_argument("--planted-histories", type=int, default=100)
    parser.add_argument("--import-histories", type=int, default=50)
    parser.add_argument("--reorderings", type=int, default=199)
    parser.add_argument("--past-results", type=int, default=10)
    parser.add_argument("--runs", type=int, nargs="+", default=[20, 30, 23, 11, 39])
    parser.add_argument("--workers", type=int)
    parser.add_argument("--output", type=Path, help="Also save the result as JSON")
    args = parser.parse_args()
    runs = tuple(args.runs)
    jobs = [
        (name, seed, runs, args.past_results, args.reorderings)
        for name, count in (
            ("noise", args.noise_histories),
            *((name, args.planted_histories) for name in PLANTED),
        )
        for seed in range(count)
    ]
    with ProcessPoolExecutor(args.workers) as pool:
        results = list(pool.map(screened, jobs, chunksize=4))
        checks = list(pool.map(consistent, [(seed, runs) for seed in range(args.import_histories)]))
    random = [item for item in results if item["name"] == "noise"]
    alarms = rate(sum(item["flagged"] for item in random), len(random))
    report = {
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "settings": {
            "unbroken_runs": list(runs),
            "past_results": args.past_results,
            "reorderings": args.reorderings,
            "significance": 0.05,
        },
        "features_per_record": len(CATALOGUE),
        "noise": {
            "histories_with_any_false_alarm": alarms,
            "designed_limit": 0.05,
            "average_pairs_tested": float(np.mean([item["pairs"] for item in random])),
            "unadjusted_false_alarms_per_history": float(
                np.mean([item["unadjusted"] for item in random])
            ),
            "histories_with_a_share_outside_its_interval": {
                field: rate(sum(item["outside"][field] for item in random), len(random))
                for field in random[0]["outside"]
            },
        },
        "planted_signals_found": {
            name: rate(
                sum(item["flagged"] for item in results if item["name"] == name),
                args.planted_histories,
            )
            for name in PLANTED
        },
        "random_import_order": {
            "histories": len(checks),
            "same_as_full_calculation": sum(item["same"] for item in checks),
            "unchanged_by_future_results": sum(item["leak_free"] for item in checks),
        },
    }
    # The false-alarm rate fails only when it is clearly above the designed limit.
    report["passed"] = bool(
        alarms["interval_95"][0] <= 0.05
        and all(item["same"] and item["leak_free"] for item in checks)
    )
    text = json.dumps(report, indent=2) + "\n"
    print(text, end="")
    if args.output:
        args.output.write_text(text, encoding="utf-8")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
