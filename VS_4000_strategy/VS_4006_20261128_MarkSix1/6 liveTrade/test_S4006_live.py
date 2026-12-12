import csv
import io
import sys
from pathlib import Path

import pytest


LIVE_FOLDER = Path(__file__).resolve().parent
sys.path.insert(0, str(LIVE_FOLDER))

from S4006_live import main


class FakeStrategy:
    def __init__(self, configPath=None):
        self.configPath = configPath

    def predict(self, drawId, outputNum, n):
        assert drawId == "2026125N"
        assert outputNum == 8
        assert n == 2
        rows = [
            {"rank": rank, "numbers": ",".join(str(value + rank) for value in range(1, 9)), "ensemble_score": -rank}
            for rank in range(1, 3)
        ]
        return rows, {"targetDrawId": drawId, "historyDraws": 100}


class FailingStrategy(FakeStrategy):
    def predict(self, drawId, outputNum, n):
        raise RuntimeError("database unavailable")


def testMainWritesExactPredictionCsv(capsys):
    result = main(
        ["--draw_id", "2026125N", "--output_num", "8", "-n", "2"],
        strategyFactory=FakeStrategy,
    )
    captured = capsys.readouterr()
    assert result == 0
    rows = list(csv.DictReader(io.StringIO(captured.out)))
    assert len(rows) == 2
    assert list(rows[0]) == ["rank", "numbers", "ensemble_score"]
    assert "2026125N" in captured.err


def testMainReturnsNonZeroOnFailure(capsys):
    result = main(
        ["--draw_id", "2026125N", "--output_num", "8", "-n", "2"],
        strategyFactory=FailingStrategy,
    )
    captured = capsys.readouterr()
    assert result == 1
    assert captured.out == ""
    assert "database unavailable" in captured.err


@pytest.mark.parametrize("rows", ["0", "-1"])
def testMainRejectsNonPositiveRowCount(rows):
    with pytest.raises(SystemExit):
        main(["--draw_id", "2026125N", "--output_num", "8", "-n", rows], strategyFactory=FakeStrategy)
