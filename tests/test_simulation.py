from datetime import UTC, datetime

from wingo_ai_research.database import HistoryRepository
from wingo_ai_research.integration import HistoryBatch, HistoryReceiver, SourceAuthorization
from wingo_ai_research.simulation import GAME, NAME, SOURCE, SyntheticHistory, simulation_database


def test_simulator_cadence_switch_and_restart_keep_periods_stable(tmp_path):
    recorded = HistoryRepository(tmp_path / "history.sqlite3")
    recorded.initialize()
    simulated = HistoryRepository(simulation_database(recorded.path))
    simulated.initialize()
    receiver = HistoryReceiver(simulated, SourceAuthorization(SOURCE, NAME, True, GAME))
    now = [0]
    feed = SyntheticHistory(simulated, clock=lambda: now[0])

    initial = feed.snapshot()
    assert initial["interval"] == 30 and initial["latest"] == "000109"
    assert initial["rows"][0][0] == "000101"
    assert simulated.count_records() == 0

    now[0] = 29
    assert feed.snapshot()["latest"] == "000109"
    now[0] = 30
    assert feed.snapshot()["latest"] == "000110"
    feed.set_interval(1)
    assert feed.snapshot()["interval"] == 1
    now[0] = 33
    assert feed.snapshot()["latest"] == "000113"
    assert feed.snapshot()["rows"] == initial["rows"]

    def collect(rows, identity):
        fields = ("period_id", "number", "colour", "size", "completed", "game_id")
        batch = HistoryBatch(
            [dict(zip(fields, row, strict=True)) for row in rows],
            datetime.now(UTC),
            batch_id=identity,
        )
        return receiver.receive(batch, desktop_schedules=True)

    assert collect(initial["rows"], "first").insertion.inserted == 8
    remaining = feed.snapshot()
    assert [row[0] for row in remaining["rows"]] == [f"{i:06d}" for i in range(109, 114)]

    now[0] = 40
    reopened = SyntheticHistory(simulated, 1, clock=lambda: now[0])
    assert reopened.snapshot() == remaining
    assert collect(remaining["rows"], "remaining").insertion.inserted == 5
    assert not reopened.snapshot()["backlog"]
    now[0] = 41
    assert reopened.snapshot()["latest"] == "000114"
    assert simulated.status().missing_periods == recorded.count_records() == 0
