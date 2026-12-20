"""One public view of a fresh number estimate and its standard-profile labels."""

from __future__ import annotations

from datetime import UTC, datetime

from .dataset_audit import expected_labels
from .feature_engine import MAX_LAG
from .learning_models import EQUAL_CHANCES
from .round_estimates import next_period


def prediction_payload(latest: str | None, estimate: dict | None) -> dict:
    period = next_period(latest) if latest else None
    result = dict(
        period_id=period,
        number=None,
        colour=None,
        size=None,
        expires_at=None,
        state="waiting",
    )
    if period is None or not estimate or estimate.get("period_id") != period:
        return result
    number = estimate.get("predicted_number")
    if type(number) is not int or not 0 <= number <= 9:
        return result
    try:
        expires = datetime.fromisoformat(estimate["expires_at"])
        if expires.tzinfo is None or expires <= datetime.now(UTC):
            return result
    except (KeyError, TypeError, ValueError):
        return result
    colour, size = expected_labels(number)
    return dict(
        period_id=period,
        number=number,
        colour=colour,
        size=size,
        expires_at=expires.isoformat(),
        state="ready",
    )


def waiting_reason(snapshot) -> str:
    if snapshot.consecutive < MAX_LAG:
        return f"Waiting for {MAX_LAG} consecutive rounds."
    if not snapshot.champion_id:
        return snapshot.next_trigger
    if snapshot.champion_id.rpartition("-v")[0] == EQUAL_CHANCES:
        return "No tested pattern has beaten equal chances reliably."
    if not snapshot.verification.get("verified"):
        return "The model history needs verification."
    return "No clear top number from a fresh collection."
