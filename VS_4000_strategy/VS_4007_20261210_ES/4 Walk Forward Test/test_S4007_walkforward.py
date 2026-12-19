"""Offline tests for S4007_walkforward.py (TASKS VS_4007 T2.6). No DB access."""

import importlib.util
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

_HERE = Path(__file__).resolve().parent
_STRAT_DIR = _HERE.parent


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


S = _load('S4007_strategy', _STRAT_DIR / '2 Strategy' / 'S4007_strategy.py')
WF = _load('S4007_walkforward', _HERE / 'S4007_walkforward.py')


def _synth_multiweek(n_days=25, seed=23, start='2026-10-05 00:00'):
    rng = np.random.default_rng(seed)
    idx = pd.date_range(start, periods=n_days * 1440, freq='1min')
    idx = idx[~(idx.hour == 17)]
    idx = idx[~((idx.dayofweek == 5) | ((idx.dayofweek == 6) & (idx.hour < 18))
                | ((idx.dayofweek == 4) & (idx.hour >= 17)))]
    m = len(idx)
    c = 5000.0 + np.cumsum(rng.normal(0.0, 1.0, m))
    o = np.concatenate([[c[0]], c[:-1]]) + rng.normal(0.0, 0.15, m)
    h = np.maximum(o, c) + np.abs(rng.normal(0.0, 0.5, m))
    l = np.minimum(o, c) - np.abs(rng.normal(0.0, 0.5, m))
    return pd.DataFrame({'Open': o, 'High': h, 'Low': l, 'Close': c,
                         'Volume': np.ones(m)}, index=idx)


def _write_wf_cfg(tmp_path, end_is_oos=1, oos_days=1, oos_step=1):
    cfg = {
        'Strategy': {
            'symbolName': 'ES', 'timeFrame': '1min', 'tableName': 'ticker1Min',
            'initCapital': 40000.0, 'commissionPerTrade': 14.50, 'commissionType': 1,
            'positionSize': 1, 'pointValue': 50.0, 'riskFreeAnnual': 0.03,
            'warmupBars': 100, 'entryMode': 'K2', 'krsiTrigger': 'K2',
            'exitMode': 'E2', 'xBars': 8, 'nBars': 30, 'stopAtrMult': 2.0,
            'profitAtrMult': None,
        },
        'WalkForward Test': {
            'symbolName': 'ES', 'tableName': 'ticker1Min',
            'analysisStart': '2026-10-12 00:00:00',
            'analysisEnd': '2026-10-29 23:59:59',
            'iisDays': 4, 'oosDays': oos_days, 'oosStepDays': oos_step,
            'rollingWindow': True, 'endDateIsOOS': end_is_oos,
            'calibDays': 8, 'gateSelectDays': 3,
            'gateWrGrid': [0.0, 40.0, 50.0], 'gateMinTaken': 1,
            'minIsTrades': 2, 'winRateTarget': 60.0,
            'lookbackBars': 300, 'warmupDays': 5,
            'param1': {'name': 'nBars', 'grid': [30, 40]},
            'param2': {'name': 'stopAtrMult', 'grid': [1.5, 2.0]},
            'outputFolder': str(tmp_path / 'wf_out'),
        },
    }
    p = tmp_path / 'wf_cfg.yaml'
    p.write_text(yaml.safe_dump(cfg), encoding='utf-8')
    return p


def test_oos_step_less_than_oos_days_rejected(tmp_path):
    p = _write_wf_cfg(tmp_path, oos_days=2, oos_step=1)
    with pytest.raises(ValueError, match='oosStepDays'):
        WF.S4007WalkForward(config_path=p)


def test_iis_strictly_before_oos_and_non_overlapping(tmp_path):
    df = _synth_multiweek(28, seed=31)
    p = _write_wf_cfg(tmp_path, end_is_oos=1, oos_days=1, oos_step=1)
    wf = WF.S4007WalkForward(config_path=p, df=df)
    res = wf.run(write_files=True)
    rdf = res['results']
    assert len(rdf) > 0
    seen_oos = set()
    for row in rdf.itertuples(index=False):
        assert row.iis_end < row.oos_start
        assert row.oos_start not in seen_oos
        seen_oos.add(row.oos_start)
    for k in ('results', 'trades', 'gate', 'params', 'summary', 'html'):
        assert Path(res['output_files'][k]).exists()


def test_end_date_is_oos_zero_appends_blank_next_day_row(tmp_path):
    df = _synth_multiweek(28, seed=37)
    p = _write_wf_cfg(tmp_path, end_is_oos=0, oos_days=1, oos_step=1)
    wf = WF.S4007WalkForward(config_path=p, df=df)
    res = wf.run(write_files=False)
    rdf = res['results']
    last_row = rdf.iloc[-1]
    assert last_row['oos_start'] == '' and last_row['oos_end'] == ''
    assert last_row['nBars'] in (30, 40)
    assert last_row['stopAtrMult'] in (1.5, 2.0)
    assert isinstance(bool(last_row['taken']), bool)
    assert np.isnan(last_row['oos_trades'])
    assert np.isnan(last_row['oos_net'])
    # Aggregate count must exclude the blank row
    assert res['summary']['completed_folds'] == len(rdf) - 1


def test_cached_and_uncached_window_simulation_bit_identical(tmp_path):
    df = _synth_multiweek(20, seed=41)
    p = _write_wf_cfg(tmp_path, end_is_oos=1)
    wf = WF.S4007WalkForward(config_path=p, df=df)
    wf._load()
    d0 = wf.analysis_days[2]
    d1 = wf.analysis_days[5]
    t_c, eq_c, m_c = wf._simulate_window(d0, d1, 30, 1.5, use_cache=True)
    # Run again to hit cache
    t_c2, eq_c2, m_c2 = wf._simulate_window(d0, d1, 30, 1.5, use_cache=True)
    t_u, eq_u, m_u = wf._simulate_window(d0, d1, 30, 1.5, use_cache=False)
    assert t_c == t_c2 == t_u
    np.testing.assert_array_equal(eq_c.to_numpy(), eq_u.to_numpy())
    assert m_c == m_c2 == m_u
