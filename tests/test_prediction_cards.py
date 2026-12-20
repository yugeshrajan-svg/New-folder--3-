from datetime import UTC, datetime, timedelta

from wingo_ai_research.prediction_view import prediction_payload
from wingo_ai_research.ui.prediction_cards import PredictionCards


def estimate(number=0, *, seconds=30):
    return {
        "period_id": "20261220000000001",
        "predicted_number": number,
        "expires_at": (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat(),
    }


def test_cards_show_matching_zero_colour_size_and_period_at_compact_width(qtbot):
    cards = PredictionCards()
    qtbot.addWidget(cards)
    cards.resize(330, 160)
    cards.display("20261220000000000", estimate())
    cards.show()
    assert cards.values["number"].text() == "0"
    assert cards.values["colour"].text() == "Red + Violet"
    assert cards.values["size"].text() == "Small"
    for target in cards.values:
        assert cards.values[target].isVisible()
        assert cards.periods[target].toolTip() == "Upcoming period 20261220000000001"


def test_all_cards_expire_even_without_a_successful_database_refresh(qtbot):
    cards = PredictionCards()
    qtbot.addWidget(cards)
    cards.display("20261220000000000", estimate(seconds=0.5))
    assert cards.values["number"].text() == "0"
    qtbot.waitUntil(
        lambda: all(field.text() == "No estimate" for field in cards.values.values()),
        timeout=3000,
    )


def test_payload_rejects_wrong_period_invalid_number_and_expired_estimates():
    latest = "20261220000000000"
    for value in (
        estimate(seconds=-1),
        estimate(True),
        estimate(10),
        {**estimate(), "period_id": latest},
        {**estimate(), "expires_at": "bad"},
    ):
        assert prediction_payload(latest, value)["state"] == "waiting"
    assert prediction_payload(latest, estimate(5))["colour"] == "green+violet"
