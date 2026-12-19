"""Offline tests for S4007_strategy.py (TASKS VS_4007 T1.6). No DB access."""

import importlib.util
import math
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

_HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location('S4007_strategy', _HERE / 'S4007_strategy.py')
S = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(S)


# ---------------------------------------------------------------- helpers
def _bars(n, start='2026-12-01 09:30', o=None, h=None, l=None, c=None):
    idx = pd.date_range(start, periods=n, freq='1min')
    c = np.full(n, 100.0) if c is None else np.asarray(c, float)
    o = c.copy() if o is None else np.asarray(o, float)
    h = np.maximum(o, c) + 0.25 if h is None else np.asarray(h, float)
    l = np.minimum(o, c) - 0.25 if l is None else np.asarray(l, float)
    return pd.DataFrame({'Open': o, 'High': h, 'Low': l, 'Close': c,
                         'Volume': np.ones(n)}, index=idx)


def _random_walk(n=6000, seed=1, start='2026-11-30 18:00'):
    rng = np.random.default_rng(seed)
    idx = pd.date_range(start, periods=n, freq='1min')
    # drop 17:00-17:59 maintenance and weekend bars to mimic CME
    idx = idx[~((idx.hour == 17))]
    idx = idx[~((idx.dayofweek == 5) | ((idx.dayofweek == 6) & (idx.hour < 18))
                | ((idx.dayofweek == 4) & (idx.hour >= 17)))]
    m = len(idx)
    c = 5000 + np.cumsum(rng.normal(0, 1.0, m))
    o = np.concatenate([[c[0]], c[:-1]]) + rng.normal(0, 0.2, m)
    h = np.maximum(o, c) + np.abs(rng.normal(0, 0.5, m))
    l = np.minimum(o, c) - np.abs(rng.normal(0, 0.5, m))
    return pd.DataFrame({'Open': o, 'High': h, 'Low': l, 'Close': c,
                         'Volume': np.ones(m)}, index=idx)


def _sim(O, H, L, C, buy=(), short=(), osc=None, week_last=(), atr=1.0, **kw):
    n = len(C)
    b = np.zeros(n, bool)
    s = np.zeros(n, bool)
    wl = np.zeros(n, bool)
    b[list(buy)] = True
    s[list(short)] = True
    wl[list(week_last)] = True
    a = np.full(n, float(atr))
    args = dict(n_bars=10, x_bars=2, stop_mult=2.0, profit_mult=None, exit_mode='E0',
                flatten_week=True)
    args.update(kw)
    return S.simulate_core(np.asarray(O, float), np.asarray(H, float), np.asarray(L, float),
                           np.asarray(C, float), a, b, s, osc, wl, **args)


FLAT = 100.0


def _flat(n):
    return [FLAT] * n, [FLAT + 0.5] * n, [FLAT - 0.5] * n, [FLAT] * n


# ---------------------------------------------------------------- indicators
def test_kalman_is_causal_and_prefix_invariant():
    c = 5000 + np.cumsum(np.random.default_rng(0).normal(0, 1, 3000))
    full = S.kalman_filter(c, 0.05, 1.0)
    for cut in (1, 2, 10, 57, 500, 2999):
        part = S.kalman_filter(c[:cut], 0.05, 1.0)
        np.testing.assert_allclose(part, full[:cut], rtol=0, atol=1e-9)


def test_kalman_matches_reference_loop():
    c = 100 + np.cumsum(np.random.default_rng(3).normal(0, 1, 400))
    q, r = 0.1, 1.0
    x, P = c[0], 1.0
    ref = [x]
    for v in c[1:]:
        P += q
        K = P / (P + r)
        x = x + K * (v - x)
        P = (1 - K) * P
        ref.append(x)
    np.testing.assert_allclose(S.kalman_filter(c, q, r), ref, atol=1e-9)


def test_wilder_rsi_matches_reference_loop():
    c = 100 + np.cumsum(np.random.default_rng(5).normal(0, 1, 300))
    p = 14
    d = np.diff(c)
    g, lo = np.clip(d, 0, None), np.clip(-d, 0, None)
    ag, al = g[:p].mean(), lo[:p].mean()
    ref = np.full(len(c), np.nan)
    ref[p] = 100 - 100 / (1 + ag / al)
    for i in range(p, len(d)):
        ag = (ag * (p - 1) + g[i]) / p
        al = (al * (p - 1) + lo[i]) / p
        ref[i + 1] = 100 - 100 / (1 + ag / al)
    np.testing.assert_allclose(S.wilder_rsi(c, p), ref, atol=1e-9, equal_nan=True)


def test_atr_constant_range_and_lr_slope_linear():
    n = 60
    c = np.full(n, 100.0)
    atr = S.wilder_atr(c + 1, c - 1, c, 15)
    assert np.isnan(atr[13]) and atr[14] == pytest.approx(2.0) and atr[-1] == pytest.approx(2.0)
    y = 3.0 + 0.5 * np.arange(100)
    sl = S.lin_reg_slope(y, 20)
    assert np.isnan(sl[18]) and np.allclose(sl[19:], 0.5)


def test_entry_window_boundaries():
    ts = pd.DatetimeIndex(['2026-12-07 17:59', '2026-12-07 18:00', '2026-12-08 03:00',
                           '2026-12-11 16:59', '2026-12-11 17:00', '2026-12-12 10:00',
                           '2026-12-13 19:00', '2026-12-14 10:00'])
    m = S.entry_window_mask(ts)  # Mon 18:00 -> Fri 17:00
    assert m.tolist() == [False, True, True, True, False, False, False, False]
    m2 = S.entry_window_mask(ts, no_entry_min=5)
    assert m2[3] == False  # Fri 16:59 blocked by 5-minute guard


def test_week_last_flags():
    ts = pd.DatetimeIndex(['2026-12-11 16:58', '2026-12-11 16:59', '2026-12-13 18:00',
                           '2026-12-13 18:01'])
    assert S.week_last_flags(ts).tolist() == [False, True, False, False]


# ---------------------------------------------------------------- engine
def test_next_bar_open_entry_and_nbar_exit():
    O, H, L, C = _flat(10)
    O[1] = 101.0
    O[4] = 103.0
    H = [max(o, h) for o, h in zip(O, H)]
    tr = _sim(O, H, L, C, buy=[0], n_bars=3)
    s, F, X, d, entry, px, *_rest, reason = tr[0]
    assert (s, F, X, d, reason) == (0, 1, 4, 1, 'NBAR')
    assert entry == 101.0 and px == 103.0
    assert X - F == 3  # bars held == nBars


def test_same_bar_stop_allowed():
    O, H, L, C = _flat(6)
    L[1] = 97.0  # entry 100, stop 98
    tr = _sim(O, H, L, C, buy=[0])
    assert tr[0][2] == 1 and tr[0][9] == 'STOP' and tr[0][5] == 98.0


def test_stop_beats_profit_and_gap_fill():
    O, H, L, C = _flat(6)
    H[2], L[2] = 103.0, 97.0
    tr = _sim(O, H, L, C, buy=[0], profit_mult=2.0)
    assert tr[0][9] == 'STOP' and tr[0][5] == 98.0
    O, H, L, C = _flat(6)
    O[3], L[3], H[3] = 96.0, 95.5, 96.5          # gap through stop 98
    tr = _sim(O, H, L, C, buy=[0])
    assert tr[0][9] == 'STOP' and tr[0][5] == 96.0 and tr[0][2] == 3


def test_profit_take_long_and_short():
    O, H, L, C = _flat(6)
    H[2] = 102.5
    tr = _sim(O, H, L, C, buy=[0], profit_mult=2.0)
    assert tr[0][9] == 'PROFIT' and tr[0][5] == 102.0
    O, H, L, C = _flat(6)
    L[3] = 97.5
    tr = _sim(O, H, L, C, short=[0], profit_mult=2.0)
    assert tr[0][9] == 'PROFIT' and tr[0][5] == 98.0 and tr[0][3] == -1


def test_rsi_trail_ratchet_long_and_short():
    O, H, L, C = _flat(12)
    osc = np.array([50, 51, 49, 55, 56, 54, 60, 60, 60, 60, 60, 60], float)
    # x_bars=2: first compare at bar 2 (49 <= 50 -> exit)
    tr = _sim(O, H, L, C, buy=[0], osc=osc, exit_mode='E1', x_bars=2)
    assert tr[0][9] == 'RSI_TRAIL' and tr[0][2] == 3
    # x_bars=3: bar3 55>50 ref=55, bar4 56 ref=56, bar5 54<=56 exit at Open[6]
    tr = _sim(O, H, L, C, buy=[0], osc=osc, exit_mode='E1', x_bars=3)
    assert tr[0][9] == 'RSI_TRAIL' and tr[0][2] == 6
    osc_s = 100 - osc
    tr = _sim(O, H, L, C, short=[0], osc=osc_s, exit_mode='E2', x_bars=3)
    assert tr[0][9] == 'RSI_TRAIL' and tr[0][2] == 6 and tr[0][3] == -1


def test_reversal_produces_two_trades():
    O, H, L, C = _flat(12)
    tr = _sim(O, H, L, C, buy=[0], short=[3], n_bars=8)
    assert len(tr) == 2
    assert tr[0][9] == 'REVERSAL' and tr[0][2] == 4 and tr[0][3] == 1
    assert tr[1][0] == 3 and tr[1][1] == 4 and tr[1][3] == -1


def test_same_direction_signal_ignored():
    O, H, L, C = _flat(12)
    tr = _sim(O, H, L, C, buy=[0, 2, 3], n_bars=5)
    assert tr[0][9] == 'NBAR' and tr[0][2] == 6
    assert all(t[0] != 2 and t[0] != 3 for t in tr)


def test_week_close_flatten_and_end_of_data():
    O, H, L, C = _flat(10)
    C[3] = 100.75
    tr = _sim(O, H, L, C, buy=[0], week_last=[3])
    assert tr[0][9] == 'WEEK_CLOSE' and tr[0][2] == 3 and tr[0][5] == 100.75
    tr = _sim(O, H, L, C, buy=[0], week_last=[3], flatten_week=False, n_bars=40)
    assert tr[0][9] == 'END_OF_DATA' and tr[0][2] == 9


def test_commission_and_equity_arithmetic():
    O, H, L, C = _flat(10)
    O[4] = 102.0
    H[4] = 102.5
    tr = _sim(O, H, L, C, buy=[0], n_bars=3)
    pnl = S.trade_pnl(tr[0], 50.0, 1, 14.5)
    assert pnl == pytest.approx(2.0 * 50 - 14.5)
    eq = S.equity_from_trades(np.asarray(C, float), tr, 0, 9, 40000.0, 50.0, 1, 14.5)
    assert eq[-1] == pytest.approx(40000.0 + pnl)


def test_holding_never_exceeds_nbars_on_random_data():
    df = _random_walk(8000, seed=7)
    st = S.strategyS4007(warmupBars=200, entryMode='K2', exitMode='E0', nBars=30,
                         stopAtrMult=50.0, flattenAtWeekClose=False)
    sig = st.prepare(df)
    trades, eq = st.simulate(sig)
    assert len(trades) > 10
    assert (trades['bars_held'] <= 30).all()
    assert eq.iloc[-1] == pytest.approx(40000.0 + trades['pnl'].sum())


def test_session_filter_blocks_weekend_and_pre_monday_entries():
    df = _random_walk(12000, seed=11)
    st = S.strategyS4007(warmupBars=100, entryMode='K2')
    sig = st.prepare(df)
    trades, _ = st.simulate(sig)
    assert len(trades) > 0
    et = pd.DatetimeIndex(trades['entry_time'])
    mow = et.dayofweek * 1440 + et.hour * 60 + et.minute
    assert ((mow >= 18 * 60) & (mow < 4 * 1440 + 17 * 60)).all()
    assert not (et.dayofweek >= 5).any()


def test_signals_are_shifted_and_class_outputs():
    df = _random_walk(6000, seed=2)
    st = S.strategyS4007(warmupBars=100, entryMode='K1')
    sig = st.prepare(df)
    assert (sig['buySig'].to_numpy()[1:] == sig['buy00'].to_numpy()[:-1]).all()
    trades, eq = st.simulate(sig)
    if len(trades):
        t = trades.iloc[0]
        assert t['entry_bar'] == t['signal_bar'] + 1
        assert t['entry_price'] == df['Open'].iloc[t['entry_bar']]
        assert t['atr15'] == pytest.approx(sig['atr15'].iloc[t['signal_bar']])
    flags = st.signals(sig, trades)
    assert set(flags['signal'].unique()) <= {'BUY', 'SELL', 'SHORT', 'COVER', 'HOLD'}
    stats = st.computeStats(trades, eq)
    assert stats['trades'] == len(trades)
    assert S.acceptance_verdict({'trades': 10}) == 'INSUFFICIENT SAMPLE'


def test_all_entry_modes_run():
    df = _random_walk(5000, seed=4)
    cache = S.IndicatorCache(df)
    base = S.strategyS4007().params()
    base['warmupBars'] = 100
    for mode in S.ENTRY_MODES:
        for trig in S.TRIGGERS:
            p = dict(base, entryMode=mode, krsiTrigger=trig)
            b, s = S.build_signals(cache, p)
            assert not (b & s).any()


# ---------------------------------------------------------------- config
def test_config_file_is_valid_and_validation_errors():
    cfg = S.loadConfig()
    assert cfg, 'config.yaml missing'
    S.validateConfig(cfg)
    assert cfg['Strategy']['initCapital'] == 40000.0
    with pytest.raises(ValueError, match='nBars'):
        S.validateConfig({'Strategy': {'nBars': 61}})
    with pytest.raises(ValueError, match='profitAtrMult'):
        S.validateConfig({'Strategy': {'profitAtrMult': 4.0}})
    with pytest.raises(ValueError, match='xBars'):
        S.validateConfig({'Strategy': {'xBars': 40, 'nBars': 40}})
    with pytest.raises(ValueError, match='entryMode'):
        S.validateConfig({'Strategy': {'entryMode': 'ZZ'}})
    with pytest.raises(ValueError, match='oosStepDays'):
        S.validateConfig({'WalkForward Test': {'oosDays': 2, 'oosStepDays': 1}})
    with pytest.raises(ValueError, match='nBars'):
        S.validateConfig({'Backtest Test': {'nBarsGrid': [30, 70]}})


def test_params_snapshot_restore():
    st = S.strategyS4007()
    st.snapshotParams()
    st.setParams(nBars=55, exitMode='E1')
    st.restoreParams()
    assert st.nBars == 40 and st.exitMode == 'E2'
    with pytest.raises(KeyError):
        st.setParams(bogus=1)


def test_insolvent_equity_does_not_invert_sharpe_positive():
    idx = pd.date_range('2026-01-01', periods=500, freq='1min')
    # Monotonically losing curve dropping from +40,000 down to -80,000
    eq = np.linspace(40000.0, -80000.0, 500) + np.sin(np.arange(500)) * 50.0
    sh = S.sharpe_from_equity(eq, idx, rf_annual=0.03)
    assert sh < 0.0


def test_e3_buffered_rsi_trail_and_k4_regime_filters():
    O, H, L, C = _flat(12)
    # osc peaks at 60 on bar 3, drops to 55 on bar 4 (diff 5 < buffer 8 -> hold),
    # then drops to 50 on bar 5 (diff 10 >= buffer 8 -> exit at Open[6])
    osc = np.array([50, 52, 54, 60, 55, 50, 50, 50, 50, 50, 50, 50], float)
    tr = _sim(O, H, L, C, buy=[0], osc=osc, exit_mode='E3', x_bars=2, rsi_buffer=8.0)
    assert tr[0][9] == 'RSI_TRAIL' and tr[0][2] == 6

    df = _random_walk(5000, seed=14)
    st = S.strategyS4007(
        warmupBars=100, entryMode='KML', krsiTrigger='K4', krsiPeriod=21,
        krsiLow=35, krsiHigh=65, lrPeriod=30, lrMinSlopeAtr=0.02,
        minAtr=0.5, volSmaPeriod=100, volRatioMin=1.05, exitMode='E0', nBars=50,
    )
    sig = st.prepare(df)
    trades, _ = st.simulate(sig)
    for row in trades.itertuples(index=False):
        assert sig['atr15'].iloc[row.signal_bar] >= 0.5


def test_max_atr_and_max_kf_dist_filters_and_validation():
    with pytest.raises(ValueError, match='maxAtr'):
        S.validateConfig({'Strategy': {'minAtr': 3.0, 'maxAtr': 2.0}})
    df = _random_walk(5000, seed=14)
    st = S.strategyS4007(
        warmupBars=100, entryMode='KML', krsiTrigger='K4', krsiPeriod=21,
        krsiLow=35, krsiHigh=65, lrPeriod=30, lrMinSlopeAtr=0.02,
        minAtr=0.4, maxAtr=1.5, maxKfDistAtr=1.8,
        volSmaPeriod=100, volRatioMin=1.0, exitMode='E0', nBars=60,
        profitAtrMult=3.5,
    )
    sig = st.prepare(df)
    trades, _ = st.simulate(sig)
    for row in trades.itertuples(index=False):
        a = sig['atr15'].iloc[row.signal_bar]
        kfd = abs(sig['Close'].iloc[row.signal_bar] - sig['kf_close'].iloc[row.signal_bar])
        assert 0.4 <= a <= 1.5
        assert kfd <= 1.8 * a + 1e-9


