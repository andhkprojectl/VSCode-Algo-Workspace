"""Offline tests for S4007_backtest.py (TASKS VS_4007 T2.6). No DB access."""

import importlib.util
import sys
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import pytest
import yaml

_HERE = Path(__file__).resolve().parent
_STRAT_DIR = _HERE.parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
import S4007_backtest as BT

S = BT.S


def _synth_cme(n_mins=14000, seed=17, start='2026-11-02 18:00'):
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


def test_purged_walk_forward_enforces_label_horizon_purge():
    rng = np.random.default_rng(42)
    n = 120
    entry = np.arange(100, 100 + n * 25, 25)
    hold = rng.integers(5, 35, size=n)
    exit_b = entry + hold
    X = pd.DataFrame(rng.normal(size=(n, 5)), columns=[f'f{i}' for i in range(5)])
    y = rng.integers(0, 2, size=n)
    meta = pd.DataFrame({
        'signal_bar': entry - 1, 'entry_bar': entry, 'exit_bar': exit_b,
        'direction': np.where(rng.random(n) > 0.5, 'LONG', 'SHORT'),
        'pnl': np.where(y == 1, 100.0, -80.0),
    })
    expected_gap = int(np.max(exit_b - entry)) + 10
    for mtype in ('rf', 'lr'):
        res = BT.purged_walk_forward(X, y, meta, n_folds=5, min_train=15,
                                     seed=42, model_type=mtype, n_jobs=1)
        assert res['purge_gap'] == expected_gap
        assert len(res['p_oos']) == n
        # Fold 1 has no prior training samples -> skipped, p_oos NaN
        assert res['folds'][0]['skipped'] is True
        fold_bounds = np.array_split(np.arange(n), 5)
        for fk, te_idx in enumerate(fold_bounds):
            f_rec = res['folds'][fk]
            first_te = int(entry[te_idx[0]])
            assert f_rec['purge_cutoff_bar'] == first_te - expected_gap
            # Verify every eligible training sample strictly precedes cutoff
            tr_idx = np.flatnonzero((np.arange(n) < te_idx[0]) & (exit_b < f_rec['purge_cutoff_bar']))
            assert f_rec['train_n'] == len(tr_idx)
            if len(tr_idx):
                assert (exit_b[tr_idx] < first_te - expected_gap).all()
        # Later folds should have real OOS probabilities
        assert np.isfinite(res['p_oos'][fold_bounds[-1]]).all()


def test_gate_search_fast_matches_exact_threshold_arithmetic_and_resim():
    pnl = np.array([200.0, -150.0, 180.0, -120.0, 250.0, -100.0, 150.0, 120.0])
    is_long = np.array([True, True, False, False, True, False, True, False])
    p_oos = np.array([0.75, 0.25, 0.70, 0.20, 0.65, 0.30, np.nan, 0.60])
    gate = BT.gate_search_fast(
        pnl, is_long, p_oos, init_capital=40000.0, span_years=0.1,
        rf_annual=0.03, ref_sharpe=0.5, ref_trades=8,
        target_sharpe_inc=0.15, target_min_ratio=0.50,
    )
    tl, ts = gate['threshold_long'], gate['threshold_short']
    # Recompute exact mask manually (NaN kept, >= accepted)
    keep = np.isnan(p_oos) | np.where(is_long, p_oos >= tl, p_oos >= ts)
    assert gate['kept_trades'] == int(keep.sum())
    assert gate['vetoed_trades'] == int((~keep).sum())
    assert gate['net'] == pytest.approx(float(pnl[keep].sum()))
    # Verify veto drops those entries on synthetic simulation
    df = _synth_cme(6000, seed=9)
    st = S.strategyS4007(warmupBars=100, entryMode='K2', exitMode='E0', nBars=20)
    sig = st.prepare(df)
    tr_base, _ = st.simulate(sig)
    assert len(tr_base) >= 4
    veto = np.zeros(len(df), dtype=bool)
    vetoed_sig_bar = int(tr_base.iloc[0]['signal_bar'])
    veto[vetoed_sig_bar] = True
    tr_veto, _ = st.simulate(sig, veto=veto)
    assert vetoed_sig_bar not in set(tr_veto['signal_bar'].tolist())


def test_parallel_and_sequential_grid_identical():
    df = _synth_cme(6000, seed=5)
    base = S.strategyS4007(warmupBars=100, entryMode='K2').params()
    jobs = [
        {'nBars': 30, 'stopAtrMult': 1.5},
        {'nBars': 30, 'stopAtrMult': 2.0},
        {'nBars': 40, 'stopAtrMult': 1.5},
        {'nBars': 40, 'stopAtrMult': 2.0},
        {'nBars': 50, 'stopAtrMult': 1.5},
        {'nBars': 50, 'stopAtrMult': 2.0},
    ]
    n_days = len(S.trading_days(df.index[100:]))
    seq = BT.evaluate_grid(jobs, df, base, 100, len(df) - 1, n_days, n_jobs=1)
    par = BT.evaluate_grid(jobs, df, base, 100, len(df) - 1, n_days, n_jobs=2)
    assert len(seq) == len(par)
    for r1, r2 in zip(seq, par):
        assert r1['params'] == r2['params']
        for k, v in r1['metrics'].items():
            assert v == pytest.approx(r2['metrics'][k], rel=0, abs=1e-12)


def test_backtest_end_to_end_outputs_and_param_restore(tmp_path):
    df = _synth_cme(14000, seed=19)
    cfg = {
        'Strategy': {
            'symbolName': 'ES', 'timeFrame': '1min', 'tableName': 'ticker1Min',
            'initCapital': 40000.0, 'commissionPerTrade': 14.50, 'commissionType': 1,
            'positionSize': 1, 'pointValue': 50.0, 'riskFreeAnnual': 0.03,
            'warmupBars': 100, 'entryMode': 'K2', 'krsiTrigger': 'K2',
            'exitMode': 'E2', 'xBars': 8, 'nBars': 30, 'stopAtrMult': 2.0,
            'profitAtrMult': None,
        },
        'Backtest Test': {
            'symbolName': 'ES', 'tableName': 'ticker1Min',
            'initCapital': 40000.0, 'commissionPerTrade': 14.50, 'positionSize': 1,
            'entryModeGrid': ['K2'], 'krsiTriggerGrid': ['K2'],
            'krsiPeriodGrid': [14], 'kfQGrid': [0.05], 'kfRGrid': [1.0],
            'krsiLowGrid': [30], 'macdGrid': [[12, 26, 9]], 'lrPeriodGrid': [20],
            'exitModeGrid': ['E1', 'E2'], 'xBarsGrid': [8], 'nBarsGrid': [30, 40],
            'stopAtrMultGrid': [2.0], 'profitAtrMultGrid': [None],
            'topK': 1, 'minTrades': 5, 'mlModels': ['rf', 'lr'], 'mlTopK': 1,
            'useGeneralFeatures': False, 'nFolds': 3, 'minTrain': 5, 'seed': 42,
            'nJobs': 1, 'outputFolder': str(tmp_path / 'bt_out'),
        },
    }
    cfg_path = tmp_path / 'cfg.yaml'
    cfg_path.write_text(yaml.safe_dump(cfg), encoding='utf-8')
    bt = BT.S4007Backtest(config_path=cfg_path, df=df)
    orig_nbars = bt.st.nBars
    res = bt.run(write_files=True)
    assert bt.st.nBars == orig_nbars
    out_files = res['output_files']
    for k in ('results', 'phase_a', 'phase_b', 'feature_importance', 'trades', 'explore', 'html'):
        assert Path(out_files[k]).exists()
    if 'model' in out_files:
        bundle = joblib.load(out_files['model'])
        for mk in ('model', 'modelType', 'feature_names', 'threshold_long',
                   'threshold_short', 'best_params', 'symbol', 'timeFrame',
                   'trainingStart', 'trainingEnd', 'createdAt', 'entryPriceMode',
                   'featureVersion'):
            assert mk in bundle


def test_rank_key_prefers_solvent_profitable_over_bankrupt_high_sharpe():
    good = {'trades': 200, 'net': 15000.0, 'max_dd': 14.0, 'sharpe': 1.8, 'win_rate': 38.0}
    bankrupt = {'trades': 8000, 'net': -120000.0, 'max_dd': 310.0, 'sharpe': 2.7, 'win_rate': 37.0}
    stats_fmt = {'trades': 200, 'net_profit': 15000.0, 'max_drawdown_pct': 14.0,
                 'sharpe': 1.8, 'win_rate': 38.0}
    assert BT.rank_key(good, min_trades=100) > BT.rank_key(bankrupt, min_trades=100)
    assert BT.rank_key(good, min_trades=100) == BT.rank_key(stats_fmt, min_trades=100)

