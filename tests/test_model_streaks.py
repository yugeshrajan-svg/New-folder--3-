from wingo_ai_research.model_streaks import Observation, describe
from wingo_ai_research.research_preview import wrong_streaks


def test_gaps_checkpoint_changes_and_trailing_runs():
    sample = [
        Observation(str(p), model, 1, "family", False, (hit, hit, hit), True)
        for p, model, hit in [
            (1, "v1", False),
            (2, "v1", False),
            (4, "v1", False),
            (5, "v2", False),
            (6, "v2", True),
            (7, "v2", True),
        ]
    ]
    result = describe(sample, 1)
    assert result["incorrect_distribution"] == {1: 2, 2: 1}
    assert result["correct_distribution"] == {2: 1}
    assert (result["evaluated"], result["accuracy"]) == (6, 2 / 6)
    assert (result["current"], result["current_length"]) == ("correct", 2)
    assert result["incorrect_average"] == 4 / 3
    assert describe([], 0)["current"] is None
    history = [dict(period_id=str(i), number_correct=0) for i in (1, 2, 3)]
    history.append(dict(period_id="5", number_correct=1))
    assert wrong_streaks(history, "number")["maximum"] == 3
