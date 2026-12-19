"""Offline tests for S4007_lookAhead.py and S4007_monteCarlo.py (TASKS VS_4007 T3.3). No DB access."""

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
LA = _load('S4007_lookAhead', _HERE / 'S4007_lookAhead.py')
MC = _load('S4007_monteCarlo', _HERE / 'S4007_monteCarlo.py')


def _synth_cme(n_mins=7000, seed=53, start='2026-11-02 18:00'):
    rng = np.random.default_rng(seed)
    idx = pd.date_range(start, periods=n_mins, freq='1min')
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


def test_lookahead_clean_on_strategy_s4007(tmp_path):
    df = _synth_cme(7000, seed=53)
    cfg = {
        'Strategy': {
            'symbolName': 'ES', 'timeFrame': '1min', 'tableName': 'ticker1Min',
            'initCapital': 40000.0, 'commissionPerTrade': 14.50, 'commissionType': 1,
            'positionSize': 1, 'pointValue': 50.0, 'riskFreeAnnual': 0.03,
            'warmupBars': 100, 'entryMode': 'KML', 'krsiTrigger': 'K4',
            'krsiPeriod': 21, 'kfQ': 0.05, 'krsiLow': 35, 'krsiHigh': 65,
            'lrPeriod': 20, 'lrMinSlopeAtr': 0.01, 'minAtr': 0.0, 'volRatioMin': 0.0,
            'exitMode': 'E0', 'xBars': 10, 'nBars': 40, 'stopAtrMult': 2.0,
            'profitAtrMult': None,
        },
        'LookAhead Test': {
            'maxTruncationTests': 20, 'truncationCompareBars': 30,
            'minTestBarIndex': 300, 'maxPrevBarTradesChecked': 10,
            'outputFolder': str(tmp_path / 'la_out'),
        },
    }
    p = tmp_path / 'la.yaml'
    p.write_text(yaml.safe_dump(cfg), encoding='utf-8')
    la = LA.S4007LookAhead(config_path=p, df=df)
    res = la.run(write_files=True)
    assert res['verdict'] == 'CLEAN'
    assert all(c['passed'] for c in res['checks'])
    assert Path(res['output_files']['html']).exists()
    assert Path(res['output_files']['summary_csv']).exists()


def test_lookahead_detects_deliberate_shift_minus_one_leak():
    df = _synth_cme(3000, seed=59)
    st = S.strategyS4007(warmupBars=100, entryMode='K2', exitMode='E0', nBars=30)

    def leaky_prepare(sub_df):
        sig = st.prepare(sub_df)
        # Deliberate future leak: peek 1 bar ahead into Close
        sig['kf_close'] = sub_df['Close'].shift(-1).fillna(sub_df['Close'])
        return sig

    res = LA.run_lookahead_checks(
        df, st, sig_lo=100, max_truncation_tests=10,
        truncation_compare_bars=20, min_test_bar_index=300,
        max_prev_bar_trades=5, prepare_fn=leaky_prepare,
    )
    assert res['verdict'] == 'LEAK'
    assert res['checks'][0]['passed'] is False


def test_monte_carlo_reproducible_and_outputs(tmp_path):
    pnl = np.array([400.0, -200.0, 500.0, -150.0, 350.0, -180.0] * 25)
    r1 = MC.simulate_monte_carlo(pnl, init_capital=40000.0, num_runs=500, seed=42, mode='bootstrap')
    r2 = MC.simulate_monte_carlo(pnl, init_capital=40000.0, num_runs=500, seed=42, mode='bootstrap')
    assert r1['p95_max_dd_pct'] == r2['p95_max_dd_pct']
    assert r1['prob_success_pct'] > 95.0
    assert r1['prob_ruin_pct'] == 0.0
    assert r1['verdict'] == 'PASS'

    # Severe losing trades must fail with high drawdown and ruin
    bad = np.full(100, -600.0)
    rb = MC.simulate_monte_carlo(bad, init_capital=40000.0, num_runs=100, seed=42, mode='bootstrap')
    assert rb['prob_ruin_pct'] == 100.0 and rb['verdict'] == 'MISS'

    # End-to-end HTML + CSV output check
    df = _synth_cme(5000, seed=61)
    cfg = {
        'Strategy': {
            'symbolName': 'ES', 'timeFrame': '1min', 'tableName': 'ticker1Min',
            'initCapital': 40000.0, 'commissionPerTrade': 14.50, 'commissionType': 1,
            'positionSize': 1, 'pointValue': 50.0, 'riskFreeAnnual': 0.03,
            'warmupBars': 100, 'entryMode': 'K2', 'exitMode': 'E0', 'nBars': 30,
            'stopAtrMult': 2.0, 'profitAtrMult': None,
        },
        'MonteCarlo Test': {
            'numRuns': 300, 'randomSeed': 42, 'initCapital': 40000.0,
            'commissionPerTrade': 14.50, 'outputFolder': str(tmp_path / 'mc_out'),
        },
    }
    p = tmp_path / 'mc.yaml'
    p.write_text(yaml.safe_dump(cfg), encoding='utf-8')
    res = MC.S4007MonteCarlo(config_path=p, df=df).run(write_files=True)
    assert Path(res['output_files']['html']).exists()
    assert Path(res['output_files']['summary_csv']).exists()
