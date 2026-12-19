import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import liveTrade


def strategy_dir(tmp_path, strategy_id):
    path = tmp_path / f"VS_{strategy_id[1:]}_20260827_ES" / "6 liveTrade"
    path.mkdir(parents=True)
    return path


def test_s4003_explicitly_selects_live_rf(tmp_path, monkeypatch):
    monkeypatch.setattr(liveTrade, "STRATEGY_ROOT", tmp_path)
    mode_dir = strategy_dir(tmp_path, "S4003")
    base = mode_dir / "S4003_live.py"
    rf = mode_dir / "S4003_liveRF.py"
    base.write_text("# base\n")
    rf.write_text("# rf\n")

    assert liveTrade.findStrategyProgram("s4003") == rf


def test_s4003_missing_rf_errors_without_base_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(liveTrade, "STRATEGY_ROOT", tmp_path)
    mode_dir = strategy_dir(tmp_path, "S4003")
    (mode_dir / "S4003_live.py").write_text("# base\n")

    with pytest.raises(FileNotFoundError, match="will not be used as a fallback"):
        liveTrade.findStrategyProgram("S4003")


def test_s4007_explicitly_selects_live_rf(tmp_path, monkeypatch):
    monkeypatch.setattr(liveTrade, "STRATEGY_ROOT", tmp_path)
    mode_dir = strategy_dir(tmp_path, "S4007")
    rf = mode_dir / "S4007_liveRF.py"
    rf.write_text("# s4007 rf\n")

    assert liveTrade.findStrategyProgram("s4007") == rf


def test_s4007_missing_rf_errors_without_base_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(liveTrade, "STRATEGY_ROOT", tmp_path)
    mode_dir = strategy_dir(tmp_path, "S4007")
    (mode_dir / "S4007_live.py").write_text("# base\n")

    with pytest.raises(FileNotFoundError, match="will not be used as a fallback"):
        liveTrade.findStrategyProgram("S4007")


def test_other_strategy_resolution_is_unchanged(tmp_path, monkeypatch):
    monkeypatch.setattr(liveTrade, "STRATEGY_ROOT", tmp_path)
    mode_dir = strategy_dir(tmp_path, "S4004")
    expected = mode_dir / "S4004_live.py"
    expected.write_text("# other base\n")

    assert liveTrade.findStrategyProgram("4004") == expected


def test_main_runs_rf_and_forwards_extra_arguments(tmp_path, monkeypatch):
    monkeypatch.setattr(liveTrade, "STRATEGY_ROOT", tmp_path)
    monkeypatch.setattr(liveTrade, "ROOT", tmp_path)
    mode_dir = strategy_dir(tmp_path, "S4003")
    rf = mode_dir / "S4003_liveRF.py"
    rf.write_text("# rf\n")
    calls = []

    def run(command, cwd):
        calls.append((command, cwd))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(liveTrade.subprocess, "run", run)
    monkeypatch.setattr(sys, "argv", [
        "liveTrade.py", "--strategy", "S4003", "--config", "custom.yaml"])

    with pytest.raises(SystemExit) as result:
        liveTrade.main()

    assert result.value.code == 0
    assert calls == [([sys.executable, str(rf), "--config", "custom.yaml"], tmp_path)]


def test_main_relaunches_with_project_python(tmp_path, monkeypatch):
    monkeypatch.setattr(liveTrade, "STRATEGY_ROOT", tmp_path)
    monkeypatch.setattr(liveTrade, "ROOT", tmp_path)
    project_python = tmp_path / ".venv" / "Scripts" / "python.exe"
    project_python.parent.mkdir(parents=True)
    project_python.write_text("")
    monkeypatch.setattr(sys, "executable", str(tmp_path / "global-python.exe"))
    monkeypatch.setattr(sys, "argv", [
        "liveTrade.py", "--strategy", "S4003", "--config", "custom.yaml"])
    calls = []

    def run(command, cwd):
        calls.append((command, cwd))
        return SimpleNamespace(returncode=7)

    monkeypatch.setattr(liveTrade.subprocess, "run", run)

    with pytest.raises(SystemExit) as result:
        liveTrade.main()

    assert result.value.code == 7
    assert calls == [([
        str(project_python), str(Path(liveTrade.__file__).resolve()),
        "--strategy", "S4003", "--config", "custom.yaml"], tmp_path)]


def test_main_with_project_python_does_not_relaunch(tmp_path, monkeypatch):
    monkeypatch.setattr(liveTrade, "STRATEGY_ROOT", tmp_path)
    monkeypatch.setattr(liveTrade, "ROOT", tmp_path)
    project_python = tmp_path / ".venv" / "Scripts" / "python.exe"
    project_python.parent.mkdir(parents=True)
    project_python.write_text("")
    mode_dir = strategy_dir(tmp_path, "S4003")
    rf = mode_dir / "S4003_liveRF.py"
    rf.write_text("# rf\n")
    monkeypatch.setattr(sys, "executable", str(project_python))
    monkeypatch.setattr(sys, "argv", ["liveTrade.py", "--strategy", "S4003"])
    calls = []

    def run(command, cwd):
        calls.append((command, cwd))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(liveTrade.subprocess, "run", run)

    with pytest.raises(SystemExit) as result:
        liveTrade.main()

    assert result.value.code == 0
    assert calls == [([str(project_python), str(rf)], tmp_path)]
