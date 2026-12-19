"""Wrapper resolution tests for S4007 (TASKS VS_4007 T4.1). No DB access."""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import backtest
import liveTrade
import lookAhead
import monteCarlo
import walkforward


def test_all_four_non_live_wrappers_resolve_s4007():
    bt = backtest.findStrategyProgram('S4007')
    wf = walkforward.findStrategyProgram('s4007')
    la = lookAhead.findStrategyProgram('S4007')
    mc = monteCarlo.findStrategyProgram('4007')
    assert bt.name == 'S4007_backtest.py' and bt.exists()
    assert wf.name == 'S4007_walkforward.py' and wf.exists()
    assert la.name == 'S4007_lookAhead.py' and la.exists()
    assert mc.name == 'S4007_monteCarlo.py' and mc.exists()


def test_livetrade_wrapper_resolves_s4007_live_rf():
    lv = liveTrade.findStrategyProgram('S4007')
    assert lv.name == 'S4007_liveRF.py' and lv.exists()


def test_all_five_wrappers_main_forward_extra_args(monkeypatch):
    for mod, name, expected_prog in [
        (backtest, 'backtest.py', backtest.findStrategyProgram('S4007')),
        (walkforward, 'walkforward.py', walkforward.findStrategyProgram('S4007')),
        (lookAhead, 'lookAhead.py', lookAhead.findStrategyProgram('S4007')),
        (monteCarlo, 'monteCarlo.py', monteCarlo.findStrategyProgram('S4007')),
        (liveTrade, 'liveTrade.py', liveTrade.findStrategyProgram('S4007')),
    ]:
        calls = []

        def fake_run(cmd, cwd):
            calls.append((cmd, cwd))
            return SimpleNamespace(returncode=0)

        monkeypatch.setattr(mod.subprocess, 'run', fake_run)
        if mod is liveTrade:
            monkeypatch.setattr(liveTrade, 'findProjectPython', lambda: None)
        monkeypatch.setattr(sys, 'argv', [name, '--strategy', 'S4007', '--config', 'custom.yaml'])
        with pytest.raises(SystemExit) as res:
            mod.main()
        assert res.value.code == 0
        assert calls == [([sys.executable, str(expected_prog), '--config', 'custom.yaml'], mod.ROOT)]
