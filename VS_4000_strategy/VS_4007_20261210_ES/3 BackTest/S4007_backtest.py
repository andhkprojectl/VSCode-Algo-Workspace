"""
S4007_backtest.py
=================
Backtest and research ML-gate pipeline for VS_4000_strategy/VS_4007_20261210_ES.

Design : VS_0001_docs/VS_4007_design.md (FR-4007-3)
Tasks  : VS_0001_docs/TASKS/VS_4007_task.md (T2.1-T2.3)

Pipeline:
  1. Load bars for [startDate, endDate] (empty = DB min/max) + warmupDays.
  2. Reference run (`reference_base`): Strategy-section parameters, no ML gate.
     Supplies PRD section 4 baseline acceptance verdict.
  3. Phase A: entry parameter grid (exit fixed to Strategy values), deterministic
     ranking (qualified minTrades -> Sharpe -> net -> win_rate), keep topK.
  4. Phase B: exit/risk grid over topK Phase-A candidates.
  5. Phase C (ML gate, research only): signal-bar features, label pnl > 0,
     purged expanding walk-forward (RF and/or LR), gate_search_fast threshold
     sweep, targets relative to reference_base.
  6. Final run: re-simulate winning config with selected ML gate, refit final
     model on all samples, save joblib bundle + CSV/HTML outputs to outputFolder.

Import-safe: no DB connection and no execution at import time.
"""

from __future__ import annotations

import argparse
import copy
import importlib.util
import itertools
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

# ---------------------------------------------------------------------------
# Import strategy module without modifying sys.path globally
# ---------------------------------------------------------------------------
_STRATEGY_DIR = Path(__file__).resolve().parents[1]
_ROOT = _STRATEGY_DIR.parents[1]
_STRAT_PATH = _STRATEGY_DIR / '2 Strategy' / 'S4007_strategy.py'


def _load_strategy_module():
    name = 'S4007_strategy'
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, _STRAT_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


S = _load_strategy_module()

DEFAULT_OUT_DIR = (
    r"C:\Project\ProjectLife\VSCode Algo Workspace DataFile"
    r"\VS_4007_20261210_ES\backTestResult"
)
FEATURE_VERSION = 'S4007_v2'
S4007_FEATURES = (
    'krsi', 'dkrsi_1', 'dkrsi_3', 'rsi14', 'macd_hist', 'macd_hist_atr',
    'lr_slope', 'lr_slope_atr', 'atr15_pct', 'atr_vol_ratio', 'kf_dist_atr',
    'bar_range_atr', 'body_atr', 'tod_sin', 'tod_cos', 'dow_sin', 'dow_cos',
)
SHARED_THRESH_GRID = [0.0] + np.round(np.arange(0.30, 0.7001, 0.025), 4).tolist()
DIR_THRESH_GRID = np.round(np.arange(0.30, 0.7501, 0.05), 4).tolist()


def loadBacktestConfig(config_path=None) -> dict:
    return S.loadConfig(config_path).get('Backtest Test') or {}


# ===========================================================================
# Ranking and ML helpers (pure functions, unit-testable)
# ===========================================================================
def rank_key(metrics: dict, min_trades: int = 100, rejected: int = 0) -> tuple:
    """Deterministic ranking (design FR-4007-3.2):
    qualified (>= minTrades) first, solvent/positive-net (net > 0 and DD < 100%)
    ahead of losing/insolvent runs, then Sharpe, net, win_rate, fewer rejected."""
    nt = int(metrics.get('trades', 0))
    qual = 1 if nt >= int(min_trades) else 0
    net = float(metrics.get('net', metrics.get('net_profit', 0.0)))
    dd = float(metrics.get('max_dd', metrics.get('max_drawdown_pct', 0.0)))
    solvent = 1 if (net > 0.0 and dd < 100.0) else 0
    return (
        qual,
        solvent,
        round(float(metrics.get('sharpe', 0.0)), 10),
        round(net, 6),
        round(float(metrics.get('win_rate', 0.0)), 6),
        -int(rejected),
    )


def build_s4007_features(df: pd.DataFrame, cache: S.IndicatorCache, params: dict,
                         use_general: bool = False) -> pd.DataFrame:
    """Causal signal-bar feature matrix aligned to df.index."""
    p = params
    kf = cache.kf(p['kfQ'], p['kfR'])
    krsi = cache.krsi(p['krsiPeriod'], p['kfQ'], p['kfR'])
    rsi14 = cache.rsi(int(p.get('exitRsiPeriod', 14)))
    macd_h = cache.macd_hist(p['macdFast'], p['macdSlow'], p['macdSignal'])
    lr_sl = cache.lr_slope(p['lrPeriod'])
    atr15 = cache.atr(p['atrPeriod'], p['atrMode'])
    atr_sma = cache.atr_sma(p['atrPeriod'], p['atrMode'], int(p.get('volSmaPeriod') or 200))
    C, H, L, O = cache.C, cache.H, cache.L, cache.O
    idx = cache.index
    dkrsi = np.concatenate([[np.nan], np.diff(krsi)])
    dkrsi3 = np.concatenate([[np.nan] * 3, krsi[3:] - krsi[:-3]]) if len(krsi) > 3 else np.full(len(krsi), np.nan)
    with np.errstate(divide='ignore', invalid='ignore'):
        atr_safe = np.where(atr15 > 0, atr15, np.nan)
        atr_pct = atr15 / C
        atr_vol_ratio = (atr15 / np.where(atr_sma > 0, atr_sma, np.nan)
                         if atr_sma is not None else np.ones(len(C)))
        kf_dist_atr = (C - kf) / atr_safe
        bar_range_atr = (H - L) / atr_safe
        body_atr = (C - O) / atr_safe
        macd_hist_atr = macd_h / atr_safe
        lr_slope_atr = lr_sl / atr_safe
    mod = (idx.hour.to_numpy() * 60 + idx.minute.to_numpy()).astype(float)
    ang_t = 2.0 * np.pi * mod / 1440.0
    dow = idx.dayofweek.to_numpy(dtype=float)
    ang_d = 2.0 * np.pi * dow / 7.0
    feats = pd.DataFrame({
        'krsi': krsi,
        'dkrsi_1': dkrsi,
        'dkrsi_3': dkrsi3,
        'rsi14': rsi14,
        'macd_hist': macd_h,
        'macd_hist_atr': macd_hist_atr,
        'lr_slope': lr_sl,
        'lr_slope_atr': lr_slope_atr,
        'atr15_pct': atr_pct,
        'atr_vol_ratio': atr_vol_ratio,
        'kf_dist_atr': kf_dist_atr,
        'bar_range_atr': bar_range_atr,
        'body_atr': body_atr,
        'tod_sin': np.sin(ang_t),
        'tod_cos': np.cos(ang_t),
        'dow_sin': np.sin(ang_d),
        'dow_cos': np.cos(ang_d),
    }, index=idx)
    if use_general:
        gen_path = (_ROOT / 'VS_0006_dataFunc' / 'VS_6006_FeatureEngineering'
                    / 'F6006_GeneralFeature_2_glm.py')
        if gen_path.exists():
            spec = importlib.util.spec_from_file_location('F6006_GeneralFeature_2_glm', gen_path)
            gmod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(gmod)
            low_df = df.rename(columns={
                'Open': 'open', 'High': 'high', 'Low': 'low',
                'Close': 'close', 'Volume': 'volume',
            })
            gen = gmod.ESFeatureEngineer(low_df).build_all()
            gen = gen.drop(columns=[c for c in gen.columns if c in feats.columns], errors='ignore')
            feats = pd.concat([feats, gen], axis=1)
    return feats


def build_samples(trades: pd.DataFrame, feats: pd.DataFrame,
                  col_nan_max: float = 0.30):
    """Select signal-bar feature rows for each trade and label pnl > 0 as 1.
    Drops columns with > col_nan_max NaN, then rows with any remaining NaN.
    Returns (X DataFrame, y ndarray, meta DataFrame, kept_trade_idx ndarray)."""
    if len(trades) == 0:
        return pd.DataFrame(), np.array([], dtype=int), pd.DataFrame(), np.array([], dtype=int)
    sig_bars = trades['signal_bar'].to_numpy(dtype=int)
    raw = feats.iloc[sig_bars].copy()
    raw.index = np.arange(len(trades))
    raw = raw.replace([np.inf, -np.inf], np.nan)
    nan_frac = raw.isna().mean(axis=0)
    keep_cols = nan_frac[nan_frac <= col_nan_max].index.tolist()
    raw = raw[keep_cols]
    valid_mask = raw.notna().all(axis=1).to_numpy()
    kept_idx = np.flatnonzero(valid_mask)
    X = raw.iloc[kept_idx].reset_index(drop=True)
    y = (trades['pnl'].to_numpy(dtype=float)[kept_idx] > 0).astype(int)
    meta = trades.iloc[kept_idx][['signal_bar', 'entry_bar', 'exit_bar',
                                  'direction', 'pnl']].reset_index(drop=True)
    return X, y, meta, kept_idx


def _make_model(model_type: str, seed: int = 42, n_jobs: int = 1):
    if model_type == 'rf':
        return RandomForestClassifier(
            n_estimators=400, max_depth=6, min_samples_leaf=5,
            class_weight='balanced', random_state=int(seed), n_jobs=int(n_jobs),
        )
    if model_type == 'lr':
        return Pipeline([
            ('scaler', StandardScaler()),
            ('clf', LogisticRegression(
                C=1.0, class_weight='balanced', max_iter=1000,
                random_state=int(seed),
            )),
        ])
    raise ValueError(f"unsupported mlModel {model_type!r}; use 'rf' or 'lr'")


def purged_walk_forward(X: pd.DataFrame, y: np.ndarray, meta: pd.DataFrame,
                        n_folds: int = 5, min_train: int = 30, seed: int = 42,
                        model_type: str = 'rf', n_jobs: int = 1) -> dict:
    """Expanding past-only chronological walk-forward with label-horizon purge.
    Fold k trains strictly on earlier samples with
      exit_bar < first_test_entry_bar - purge_gap
    where purge_gap = max(exit_bar - entry_bar) + 10.
    Folds with < min_train samples or single-class training targets are skipped
    and keep p_oos = NaN (not vetoed)."""
    n = len(X)
    p_oos = np.full(n, np.nan, dtype=float)
    if n == 0 or X.shape[1] == 0:
        return {'p_oos': p_oos, 'folds': [], 'oos_auc': float('nan'), 'purge_gap': 0}
    entry_bars = meta['entry_bar'].to_numpy(dtype=int)
    exit_bars = meta['exit_bar'].to_numpy(dtype=int)
    purge_gap = int(np.max(exit_bars - entry_bars)) + 10
    fold_bounds = np.array_split(np.arange(n), max(2, int(n_folds)))
    fold_rows = []
    for fk, te_idx in enumerate(fold_bounds):
        if len(te_idx) == 0:
            continue
        first_te_entry = int(entry_bars[te_idx[0]])
        cutoff = first_te_entry - purge_gap
        tr_idx = np.flatnonzero((np.arange(n) < te_idx[0]) & (exit_bars < cutoff))
        rec = {
            'fold': fk + 1, 'train_n': int(len(tr_idx)), 'test_n': int(len(te_idx)),
            'first_test_entry_bar': first_te_entry, 'purge_cutoff_bar': cutoff,
            'auc': float('nan'), 'skipped': False,
        }
        if len(tr_idx) < int(min_train) or len(np.unique(y[tr_idx])) < 2:
            rec['skipped'] = True
            fold_rows.append(rec)
            continue
        mdl = _make_model(model_type, seed=seed + fk, n_jobs=n_jobs)
        mdl.fit(X.iloc[tr_idx], y[tr_idx])
        probs = mdl.predict_proba(X.iloc[te_idx])[:, 1]
        p_oos[te_idx] = probs
        if len(np.unique(y[te_idx])) == 2:
            rec['auc'] = float(roc_auc_score(y[te_idx], probs))
        fold_rows.append(rec)
    valid = ~np.isnan(p_oos)
    oos_auc = float(roc_auc_score(y[valid], p_oos[valid])) \
        if valid.sum() >= 2 and len(np.unique(y[valid])) == 2 else float('nan')
    return {'p_oos': p_oos, 'folds': fold_rows, 'oos_auc': oos_auc, 'purge_gap': purge_gap}


def gate_search_fast(pnl: np.ndarray, is_long: np.ndarray, p_oos: np.ndarray,
                     init_capital: float, span_years: float, rf_annual: float,
                     ref_sharpe: float, ref_trades: int,
                     target_sharpe_inc: float = 0.15,
                     target_min_ratio: float = 0.50,
                     shared_grid=None, direction_grid=None) -> dict:
    """Sweep probability thresholds using trade-list arithmetic only (no
    re-simulation). NaN probabilities are never vetoed. Equality (p >= th) is
    accepted."""
    pnl = np.asarray(pnl, dtype=float)
    is_long = np.asarray(is_long, dtype=bool)
    p_oos = np.asarray(p_oos, dtype=float)
    shared_grid = SHARED_THRESH_GRID if shared_grid is None else shared_grid
    direction_grid = DIR_THRESH_GRID if direction_grid is None else direction_grid
    tgt_sharpe = ref_sharpe * (1.0 + float(target_sharpe_inc)) if ref_sharpe > 0 else ref_sharpe + float(target_sharpe_inc)
    min_kept = max(1, int(np.ceil(ref_trades * float(target_min_ratio)))) if ref_trades > 0 else 1

    candidates = [(t, t) for t in shared_grid]
    for tl in direction_grid:
        for ts in direction_grid:
            if (tl, ts) not in candidates:
                candidates.append((tl, ts))

    best = None
    nan_mask = np.isnan(p_oos)
    for tl, ts in candidates:
        keep = nan_mask | np.where(is_long, p_oos >= tl, p_oos >= ts)
        kp = pnl[keep]
        nk = int(len(kp))
        net = float(kp.sum()) if nk else 0.0
        wr = float((kp > 0).sum() / nk * 100.0) if nk else 0.0
        # Fast trade-level annualized Sharpe approximation for threshold sweep
        sh = _trade_sharpe(kp, init_capital, span_years, rf_annual) if nk >= 2 else 0.0
        met_sh = sh >= tgt_sharpe
        met_tr = nk >= min_kept
        key = (1 if (met_sh and met_tr) else 0,
               (1 if met_sh else 0) + (1 if met_tr else 0),
               round(sh, 10), round(net, 6), round(wr, 6), nk)
        if best is None or key > best['_key']:
            best = {
                'threshold_long': float(tl), 'threshold_short': float(ts),
                'kept_trades': nk, 'vetoed_trades': int(len(pnl) - nk),
                'net': net, 'win_rate': wr, 'approx_sharpe': sh,
                'met_sharpe': met_sh, 'met_trades': met_tr, '_key': key,
            }
    if best is None:
        return {'threshold_long': 0.5, 'threshold_short': 0.5, 'kept_trades': len(pnl),
                'vetoed_trades': 0, 'net': float(pnl.sum()), 'win_rate': 0.0,
                'approx_sharpe': 0.0, 'met_sharpe': False, 'met_trades': False}
    best.pop('_key', None)
    return best


def _trade_sharpe(pnl: np.ndarray, init_capital: float, span_years: float,
                  rf_annual: float) -> float:
    if len(pnl) < 2 or span_years <= 0:
        return 0.0
    eq = init_capital + np.concatenate([[0.0], np.cumsum(pnl)])
    rets = np.diff(eq) / np.where(eq[:-1] > 0, eq[:-1], np.nan)
    rets = rets[np.isfinite(rets)]
    if len(rets) < 2:
        return 0.0
    tpy = len(rets) / max(span_years, 1e-9)
    ex = rets - rf_annual / tpy
    sd = ex.std(ddof=1)
    if sd <= 0:
        return 0.0
    return float(ex.mean() / sd * np.sqrt(tpy))


# ===========================================================================
# Parallel worker context (read-only; never mutates shared strategy class)
# ===========================================================================
_WORKER_CTX = {}


def _worker_init(df, base_params, sig_lo, last, n_days):
    _WORKER_CTX['df'] = df
    _WORKER_CTX['cache'] = S.IndicatorCache(df)
    _WORKER_CTX['base'] = dict(base_params)
    _WORKER_CTX['sig_lo'] = int(sig_lo)
    _WORKER_CTX['last'] = int(last)
    _WORKER_CTX['n_days'] = int(n_days)


def _eval_candidate_with_ctx(overrides: dict, ctx: dict) -> dict:
    p = dict(ctx['base'])
    p.update(overrides)
    if int(p['xBars']) >= int(p['nBars']):
        return {'params': overrides, 'skipped': True,
                'metrics': {'trades': 0, 'wins': 0, 'win_rate': 0.0, 'net': 0.0,
                            'net_pct': 0.0, 'sharpe': 0.0, 'max_dd': 0.0,
                            'trades_per_day': 0.0}}
    cache = ctx['cache']
    buy, short = S.build_signals(cache, p)
    atr = cache.atr(p['atrPeriod'], p['atrMode'])
    osc = S.exit_oscillator(cache, p)
    wl = cache.week_last()
    comm = (float(p['commissionPerTrade']) * int(p['positionSize'])
            if int(p['commissionType']) == 2 else float(p['commissionPerTrade']))
    raw = S.simulate_core(
        cache.O, cache.H, cache.L, cache.C, atr, buy, short, osc, wl,
        n_bars=int(p['nBars']), x_bars=int(p['xBars']),
        stop_mult=float(p['stopAtrMult']),
        profit_mult=(float(p['profitAtrMult']) if p['profitAtrMult'] else None),
        exit_mode=p['exitMode'], rsi_buffer=float(p.get('exitRsiBuffer') or 0.0),
        flatten_week=bool(p['flattenAtWeekClose']),
        sig_lo=ctx['sig_lo'], last=ctx['last'],
    )
    m = S.quick_metrics(
        raw, cache.C, cache.index, ctx['sig_lo'], ctx['last'],
        float(p['initCapital']), float(p['pointValue']), int(p['positionSize']),
        comm, float(p['riskFreeAnnual']), n_days=ctx['n_days'],
    )
    return {'params': overrides, 'skipped': False, 'metrics': m}


def _worker_eval(overrides: dict) -> dict:
    return _eval_candidate_with_ctx(overrides, _WORKER_CTX)


def _resolve_njobs(n_jobs) -> int:
    if n_jobs in (None, '', 0):
        return min(8, os.cpu_count() or 1)
    return max(1, int(n_jobs))


def evaluate_grid(jobs: list[dict], df: pd.DataFrame, base_params: dict,
                  sig_lo: int, last: int, n_days: int, n_jobs: int = 1,
                  cache: S.IndicatorCache = None) -> list[dict]:
    """Evaluate candidate parameter overrides sequentially or in parallel.
    Preserves job order so sequential and parallel outputs are identical."""
    nj = _resolve_njobs(n_jobs)
    if nj == 1 or len(jobs) <= 4:
        ctx = {
            'df': df, 'cache': cache if cache is not None else S.IndicatorCache(df),
            'base': dict(base_params), 'sig_lo': int(sig_lo), 'last': int(last),
            'n_days': int(n_days),
        }
        return [_eval_candidate_with_ctx(j, ctx) for j in jobs]
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    with ProcessPoolExecutor(
        max_workers=min(nj, len(jobs)),
        initializer=_worker_init,
        initargs=(df, base_params, sig_lo, last, n_days),
    ) as ex:
        return list(ex.map(_worker_eval, jobs, chunksize=max(1, len(jobs) // (nj * 2))))


# ===========================================================================
# Grid builders
# ===========================================================================
def build_phase_a_jobs(bt_cfg: dict) -> list[dict]:
    modes = bt_cfg.get('entryModeGrid') or ['KML']
    trigs = bt_cfg.get('krsiTriggerGrid') or ['K4']
    periods = bt_cfg.get('krsiPeriodGrid') or [28]
    qs = bt_cfg.get('kfQGrid') or [0.05]
    rs = bt_cfg.get('kfRGrid') or [1.0]
    lows = bt_cfg.get('krsiLowGrid') or [35]
    macds = bt_cfg.get('macdGrid') or [[24, 52, 18]]
    lrs = bt_cfg.get('lrPeriodGrid') or [30]
    min_atrs = bt_cfg.get('minAtrGrid')          # None = keep Strategy.minAtr
    max_atrs = bt_cfg.get('maxAtrGrid')          # None = keep Strategy.maxAtr
    max_kfds = bt_cfg.get('maxKfDistAtrGrid')    # None = keep Strategy.maxKfDistAtr
    vol_ratios = bt_cfg.get('volRatioMinGrid')   # None = keep Strategy.volRatioMin
    sl_atrs = bt_cfg.get('lrMinSlopeAtrGrid')    # None = keep Strategy.lrMinSlopeAtr

    ma_list = [None] if not min_atrs else list(min_atrs)
    xa_list = [None] if not max_atrs else list(max_atrs)
    kd_list = [None] if not max_kfds else list(max_kfds)
    vr_list = [None] if not vol_ratios else list(vol_ratios)
    sa_list = [None] if not sl_atrs else list(sl_atrs)

    seen = set()
    jobs = []
    for mode in modes:
        mode_trigs = [mode] if mode in S.TRIGGERS else trigs
        for trig in mode_trigs:
            lvl_list = lows if trig in ('K1', 'K4') else [lows[0]]
            m_list = macds if mode in ('KM', 'KML') else [macds[0]]
            l_list = lrs if mode in ('KL', 'KML') else [lrs[0]]
            s_list = sa_list if mode in ('KL', 'KML') else [sa_list[0]]
            for per, q, r, low, mc, lr, ma, xa, kd, vr, sa in itertools.product(
                periods, qs, rs, lvl_list, m_list, l_list,
                ma_list, xa_list, kd_list, vr_list, s_list
            ):
                if ma is not None and xa is not None and float(xa) > 0 and float(xa) < float(ma):
                    continue
                ov = {
                    'entryMode': mode, 'krsiTrigger': trig,
                    'krsiPeriod': int(per), 'kfQ': float(q), 'kfR': float(r),
                    'krsiLow': float(low), 'krsiHigh': float(100.0 - float(low)),
                    'macdFast': int(mc[0]), 'macdSlow': int(mc[1]), 'macdSignal': int(mc[2]),
                    'lrPeriod': int(lr),
                }
                if ma is not None:
                    ov['minAtr'] = float(ma)
                if xa is not None:
                    ov['maxAtr'] = float(xa)
                if kd is not None:
                    ov['maxKfDistAtr'] = float(kd)
                if vr is not None:
                    ov['volRatioMin'] = float(vr)
                if sa is not None:
                    ov['lrMinSlopeAtr'] = float(sa)
                key = tuple(sorted(ov.items()))
                if key not in seen:
                    seen.add(key)
                    jobs.append(ov)
    return jobs


def build_phase_b_jobs(top_entries: list[dict], bt_cfg: dict) -> list[dict]:
    exits = bt_cfg.get('exitModeGrid') or ['E0', 'E1', 'E2', 'E3']
    xs = bt_cfg.get('xBarsGrid') or [8, 12, 16]
    ns = bt_cfg.get('nBarsGrid') or [30, 40, 50, 60]
    stops = bt_cfg.get('stopAtrMultGrid') or [1.5, 2.0]
    profits = bt_cfg.get('profitAtrMultGrid')
    if profits is None:
        profits = [None, 2.5, 3.5]
    bufs = bt_cfg.get('exitRsiBufferGrid')       # None = keep Strategy.exitRsiBuffer
    buf_list = [None] if not bufs else list(bufs)

    seen = set()
    jobs = []
    for entry_ov in top_entries:
        for em, xb, nb, sm, pm in itertools.product(exits, xs, ns, stops, profits):
            if em == 'E0' and xb != xs[0]:
                continue
            if int(xb) >= int(nb):
                continue
            em_bufs = buf_list if em == 'E3' else [None]
            for bf in em_bufs:
                ov = dict(entry_ov)
                ov.update({
                    'exitMode': em, 'xBars': int(xb), 'nBars': int(nb),
                    'stopAtrMult': float(sm),
                    'profitAtrMult': (float(pm) if pm is not None else None),
                })
                if bf is not None:
                    ov['exitRsiBuffer'] = float(bf)
                key = tuple(sorted(ov.items()))
                if key not in seen:
                    seen.add(key)
                    jobs.append(ov)
    return jobs


# ===========================================================================
# Backtest orchestrator
# ===========================================================================
class S4007Backtest:
    def __init__(self, config_path=None, df: pd.DataFrame = None):
        self.config_path = config_path
        self.full_cfg = S.loadConfig(config_path)
        if self.full_cfg:
            S.validateConfig(self.full_cfg)
        self.st_cfg = self.full_cfg.get('Strategy') or {}
        self.bt_cfg = self.full_cfg.get('Backtest Test') or {}
        self.st = S.strategyS4007()
        self.st.applyStrategyConfig(self.st_cfg)
        for k in ('symbolName', 'tableName', 'initCapital', 'commissionPerTrade', 'positionSize'):
            if k in self.bt_cfg and self.bt_cfg[k] not in (None, ''):
                setattr(self.st, k, self.bt_cfg[k])
        self._injected_df = df
        self.timings = {}

    def _load(self):
        t0 = time.perf_counter()
        if self._injected_df is not None:
            df = self._injected_df.copy()
            start_dt = df.index[0]
            end_dt = df.index[-1]
        else:
            ticker = self.bt_cfg.get('symbolName') or self.st.symbolName
            table = self.bt_cfg.get('tableName') or self.st.tableName
            lo_db, hi_db = S.get_db_range(ticker, table)
            start_s = self.bt_cfg.get('startDate') or lo_db
            end_s = self.bt_cfg.get('endDate') or hi_db
            start_dt = pd.Timestamp(start_s)
            end_dt = pd.Timestamp(end_s)
            wu_days = int(self.st.warmupDays or 10)
            fetch_start = max(pd.Timestamp(lo_db), start_dt - pd.Timedelta(days=wu_days))
            df = S.load_data_from_db(ticker, str(fetch_start), str(end_dt), table)
        if len(df) == 0:
            raise ValueError('No bars loaded for S4007 backtest window')
        sig_lo = int(df.index.searchsorted(start_dt, side='left'))
        sig_lo = max(sig_lo, int(self.st.warmupBars))
        last = len(df) - 1
        self.timings['db_load_sec'] = time.perf_counter() - t0
        return df, sig_lo, last, start_dt, end_dt

    def _run_params(self, df, cache, params, sig_lo, last, veto=None):
        st = self.st
        snap = st.snapshotParams()
        try:
            st.setParams(**params)
            sig = st.prepare(df)
            raw = st.simulate_raw(sig, sig_lo=sig_lo, last=last, veto=veto)
            trades = S.trades_to_frame(raw, sig.index, cache.H, cache.L,
                                       float(st.pointValue), int(st.positionSize),
                                       st.commission)
            eq_arr = S.equity_from_trades(cache.C, raw, sig_lo, last,
                                          float(st.initCapital), float(st.pointValue),
                                          int(st.positionSize), st.commission)
            eq = pd.Series(eq_arr, index=sig.index[sig_lo:last + 1], name='equity')
            stats = st.computeStats(trades, eq)
            return sig, trades, eq, stats
        finally:
            st.restoreParams(snap)

    def run(self, write_files: bool = True) -> dict:
        snap = self.st.snapshotParams()
        try:
            return self._run_body(write_files=write_files)
        finally:
            self.st.restoreParams(snap)

    def _run_body(self, write_files: bool) -> dict:
        df, sig_lo, last, start_dt, end_dt = self._load()
        t_prep = time.perf_counter()
        cache = S.IndicatorCache(df)
        n_days = len(S.trading_days(df.index[sig_lo:last + 1]))
        base_params = self.st.params()
        ref_sig, ref_trades, ref_eq, ref_stats = self._run_params(
            df, cache, base_params, sig_lo, last
        )
        verdict = S.acceptance_verdict(ref_stats, min_trades=100, wr_threshold=65.0)
        self.timings['prepare_and_ref_sec'] = time.perf_counter() - t_prep

        min_trades = int(self.bt_cfg.get('minTrades', 100))
        top_k = int(self.bt_cfg.get('topK', 5))
        n_jobs = _resolve_njobs(self.bt_cfg.get('nJobs', 1))

        # Phase A
        t_a = time.perf_counter()
        jobs_a = build_phase_a_jobs(self.bt_cfg)
        res_a = evaluate_grid(jobs_a, df, base_params, sig_lo, last, n_days,
                              n_jobs=n_jobs, cache=cache)
        res_a.sort(key=lambda r: rank_key(r['metrics'], min_trades=min_trades), reverse=True)
        top_a = [r['params'] for r in res_a[:top_k]]
        self.timings['phase_a_sec'] = time.perf_counter() - t_a

        # Phase B
        t_b = time.perf_counter()
        jobs_b = build_phase_b_jobs(top_a, self.bt_cfg)
        res_b = evaluate_grid(jobs_b, df, base_params, sig_lo, last, n_days,
                              n_jobs=n_jobs, cache=cache)
        res_b.sort(key=lambda r: rank_key(r['metrics'], min_trades=min_trades), reverse=True)
        best_b = res_b[0] if res_b else {'params': {}, 'metrics': ref_stats}
        best_base_params = dict(base_params)
        best_base_params.update(best_b['params'])
        best_sig, best_trades, best_eq, best_stats = self._run_params(
            df, cache, best_base_params, sig_lo, last
        )
        self.timings['phase_b_sec'] = time.perf_counter() - t_b

        # Phase C: ML gate (RF and/or LR)
        t_c = time.perf_counter()
        ml_models = self.bt_cfg.get('mlModels') or ['rf', 'lr']
        ml_top_k = int(self.bt_cfg.get('mlTopK', min(3, len(res_b) or 1)))
        n_folds = int(self.bt_cfg.get('nFolds', 5))
        min_train = int(self.bt_cfg.get('minTrain', 30))
        seed = int(self.bt_cfg.get('seed', 42))
        use_gen = bool(self.bt_cfg.get('useGeneralFeatures', False))
        tgt_sh_inc = float(self.bt_cfg.get('targetSharpeIncrease', 0.15))
        tgt_tr_rat = float(self.bt_cfg.get('targetMinTradesRatio', 0.50))
        span_years = max((df.index[last] - df.index[sig_lo]).total_seconds()
                         / (365.25 * 86400.0), 1e-9)

        ml_results = {}
        ml_candidates = res_b[:ml_top_k] if res_b else [{'params': {}}]
        for mtype in ml_models:
            best_for_model = None
            for cand in ml_candidates:
                cp = dict(base_params)
                cp.update(cand['params'])
                _, c_trades, _, _ = self._run_params(df, cache, cp, sig_lo, last)
                if len(c_trades) == 0:
                    continue
                feats = build_s4007_features(df, cache, cp, use_general=use_gen)
                X, y, meta, kept_idx = build_samples(c_trades, feats)
                pwf = purged_walk_forward(X, y, meta, n_folds=n_folds,
                                          min_train=min_train, seed=seed,
                                          model_type=mtype, n_jobs=1)
                full_p = np.full(len(c_trades), np.nan)
                if len(kept_idx):
                    full_p[kept_idx] = pwf['p_oos']
                is_long = (c_trades['direction'] == 'LONG').to_numpy()
                gate = gate_search_fast(
                    c_trades['pnl'].to_numpy(dtype=float), is_long, full_p,
                    float(self.st.initCapital), span_years, float(self.st.riskFreeAnnual),
                    float(ref_stats['sharpe']), int(ref_stats['trades']),
                    target_sharpe_inc=tgt_sh_inc, target_min_ratio=tgt_tr_rat,
                )
                veto = np.zeros(len(df), dtype=bool)
                for i_t, row in c_trades.iterrows():
                    pv = full_p[i_t]
                    if np.isnan(pv):
                        continue
                    th = gate['threshold_long'] if row['direction'] == 'LONG' else gate['threshold_short']
                    if pv < th:
                        veto[int(row['signal_bar'])] = True
                e_sig, e_trades, e_eq, e_stats = self._run_params(
                    df, cache, cp, sig_lo, last, veto=veto
                )
                rk = rank_key(e_stats, min_trades=min_trades,
                              rejected=int(len(c_trades) - len(e_trades)))
                entry = {
                    'model_type': mtype, 'params': cp, 'gate': gate, 'pwf': pwf,
                    'X': X, 'y': y, 'feature_names': list(X.columns),
                    'sig': e_sig, 'trades': e_trades, 'eq': e_eq, 'stats': e_stats,
                    '_rk': rk,
                }
                if best_for_model is None or rk > best_for_model['_rk']:
                    best_for_model = entry
            if best_for_model is not None:
                ml_results[mtype] = best_for_model

        # Pick winning enhanced model across mlModels
        winning_ml = None
        for mtype, rec in ml_results.items():
            if winning_ml is None or rec['_rk'] > winning_ml['_rk']:
                winning_ml = rec

        def _fit_bundle(rec):
            if rec is None or len(rec['X']) < 2 or len(np.unique(rec['y'])) != 2:
                return None, None
            mdl = _make_model(rec['model_type'], seed=seed, n_jobs=1)
            mdl.fit(rec['X'], rec['y'])
            if rec['model_type'] == 'rf':
                imps = mdl.feature_importances_
            else:
                imps = np.abs(mdl.named_steps['clf'].coef_[0])
            imp_df = pd.DataFrame({
                'feature': rec['feature_names'],
                'importance': imps,
            }).sort_values('importance', ascending=False).reset_index(drop=True)
            bundle = {
                'model': mdl,
                'modelType': rec['model_type'],
                'feature_names': list(rec['feature_names']),
                'threshold_long': float(rec['gate']['threshold_long']),
                'threshold_short': float(rec['gate']['threshold_short']),
                'best_params': dict(rec['params']),
                'useGeneralFeatures': bool(use_gen),
                'symbol': self.st.symbolName,
                'timeFrame': self.st.timeFrame,
                'trainingStart': str(start_dt),
                'trainingEnd': str(end_dt),
                'createdAt': datetime.now().isoformat(timespec='seconds'),
                'entryPriceMode': self.st.entryPriceMode,
                'featureVersion': FEATURE_VERSION,
                'oos_auc': rec['pwf']['oos_auc'],
                'folds': rec['pwf']['folds'],
            }
            return bundle, imp_df

        final_bundle, imp_df = _fit_bundle(winning_ml)
        feat_imp_df = (imp_df if imp_df is not None
                       else pd.DataFrame(columns=['feature', 'importance']))
        rf_rec = ml_results.get('rf')
        if winning_ml is not None and winning_ml['model_type'] == 'rf':
            rf_bundle = final_bundle
        else:
            rf_bundle, _ = _fit_bundle(rf_rec)
        self.timings['phase_c_ml_sec'] = time.perf_counter() - t_c

        result = {
            'verdict': verdict,
            'ref_stats': ref_stats, 'ref_trades': ref_trades, 'ref_eq': ref_eq,
            'best_base_params': best_base_params, 'best_stats': best_stats,
            'best_trades': best_trades, 'best_eq': best_eq,
            'phase_a': res_a, 'phase_b': res_b,
            'ml_results': ml_results, 'winning_ml': winning_ml,
            'bundle': final_bundle, 'rf_bundle': rf_bundle,
            'feature_importance': feat_imp_df,
            'timings': self.timings,
        }
        if write_files:
            t_out = time.perf_counter()
            out_dir = Path(self.bt_cfg.get('outputFolder') or DEFAULT_OUT_DIR)
            result['output_files'] = self._write_outputs(
                out_dir, result, ref_sig, best_sig
            )
            self.timings['output_sec'] = time.perf_counter() - t_out
            self._print_summary(result)
        return result

    def _write_outputs(self, out_dir: Path, res: dict, ref_sig: pd.DataFrame,
                       best_sig: pd.DataFrame) -> dict:
        out_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime('%Y%m%d_%H%M%S')
        files = {}

        # 1. S4007_results.csv (long format)
        rows = []
        def _add(sec, d):
            for k, v in d.items():
                rows.append({'section': sec, 'metric': k, 'value': v})

        _add('verdict', {'baseline_acceptance': res['verdict']})
        _add('reference_base', res['ref_stats'])
        _add('best_base', res['best_stats'])
        for mtype, rec in res['ml_results'].items():
            _add(f'enhanced_{mtype}', rec['stats'])
            _add(f'enhanced_{mtype}_meta', {
                'threshold_long': rec['gate']['threshold_long'],
                'threshold_short': rec['gate']['threshold_short'],
                'oos_auc': rec['pwf']['oos_auc'],
                'samples': len(rec['X']),
                'features': len(rec['feature_names']),
                'folds': len(rec['pwf']['folds']),
                'met_sharpe': rec['gate']['met_sharpe'],
                'met_trades': rec['gate']['met_trades'],
            })
        _add('best_params', res['best_base_params'])
        p_res = out_dir / 'S4007_results.csv'
        pd.DataFrame(rows).to_csv(p_res, index=False)
        files['results'] = str(p_res)

        # 2. Phase A & B search tables
        def _flat(items):
            out = []
            for r in items:
                d = dict(r['params'])
                d.update(r['metrics'])
                out.append(d)
            return pd.DataFrame(out)

        p_a = out_dir / 'S4007_search_phaseA.csv'
        _flat(res['phase_a']).to_csv(p_a, index=False)
        files['phase_a'] = str(p_a)

        p_b = out_dir / 'S4007_search_phaseB.csv'
        _flat(res['phase_b']).to_csv(p_b, index=False)
        files['phase_b'] = str(p_b)

        # 3. Model PKL + feature importance
        p_imp = out_dir / 'S4007_feature_importance.csv'
        res['feature_importance'].to_csv(p_imp, index=False)
        files['feature_importance'] = str(p_imp)

        if res['bundle'] is not None:
            p_mdl = out_dir / 'S4007_model.pkl'
            joblib.dump(res['bundle'], p_mdl)
            files['model'] = str(p_mdl)
        if res.get('rf_bundle') is not None:
            p_rf_mdl = out_dir / 'S4007_rf_model.pkl'
            joblib.dump(res['rf_bundle'], p_rf_mdl)
            files['rf_model'] = str(p_rf_mdl)

        # 4. Trades, explore, HTML
        chosen = res['winning_ml'] if res['winning_ml'] is not None else {
            'sig': best_sig, 'trades': res['best_trades'], 'eq': res['best_eq'],
            'stats': res['best_stats'], 'model_type': 'none',
        }
        p_tr = out_dir / f'S4007_{ts}_trades.csv'
        chosen['trades'].to_csv(p_tr, index=False)
        files['trades'] = str(p_tr)

        p_exp = out_dir / f'S4007_{ts}_explore.csv'
        exp_sig = chosen['sig'][['Open', 'High', 'Low', 'Close', 'Volume',
                                 'krsi', 'rsi14', 'macd_hist', 'lr_slope',
                                 'atr15', 'buy00', 'short00']].copy()
        exp_sig['signal'] = self.st.signals(chosen['sig'], chosen['trades'])['signal']
        exp_sig.to_csv(p_exp)
        files['explore'] = str(p_exp)

        p_html = out_dir / f'S4007_{ts}.html'
        p_html.write_text(self._build_html(res, chosen), encoding='utf-8')
        files['html'] = str(p_html)
        return files

    def _build_html(self, res: dict, chosen: dict) -> str:
        def _tbl(title, stats):
            tr = ''.join(f'<tr><td>{k}</td><td>{v}</td></tr>' for k, v in stats.items())
            return f'<h3>{title}</h3><table border="1" cellpadding="4">{tr}</table>'

        parts = [
            '<html><head><meta charset="utf-8"><title>S4007 Backtest</title></head><body>',
            f'<h1>S4007 Backtest Report — Baseline Verdict: {res["verdict"]}</h1>',
            S.equity_chart_svg(res['ref_eq'], title='Reference Base Equity'),
            S.equity_chart_svg(res['best_eq'], title='Best Base Equity'),
            S.equity_chart_svg(chosen['eq'], title=f'Enhanced ({chosen.get("model_type","none")}) Equity'),
            _tbl('Reference Base (Acceptance)', res['ref_stats']),
            _tbl('Best Base (Research)', res['best_stats']),
            _tbl(f'Enhanced ({chosen.get("model_type","none")}) (Research)', chosen['stats']),
            '</body></html>',
        ]
        return '\n'.join(parts)

    def _print_summary(self, res: dict):
        print('\n=== S4007 Backtest Summary ===')
        print(f"Baseline PRD §4 Verdict : {res['verdict']}")
        for label, st in [('reference_base', res['ref_stats']),
                          ('best_base', res['best_stats'])]:
            print(f"  {label:16s} trades={st['trades']:4d} wr={st['win_rate']:5.1f}% "
                  f"net={st['net_profit']:9.2f} ({st['net_profit_pct']:5.2f}%) "
                  f"gross={st['gross_profit_before_commission']:9.2f} "
                  f"sharpe={st['sharpe']:5.2f} dd={st['max_drawdown_pct']:5.2f}%")
        for mtype, rec in res['ml_results'].items():
            st = rec['stats']
            print(f"  enhanced_{mtype:7s} trades={st['trades']:4d} wr={st['win_rate']:5.1f}% "
                  f"net={st['net_profit']:9.2f} ({st['net_profit_pct']:5.2f}%) "
                  f"sharpe={st['sharpe']:5.2f} dd={st['max_drawdown_pct']:5.2f}% "
                  f"auc={rec['pwf']['oos_auc']:.3f}")
        print('Timings (s):', {k: round(v, 3) for k, v in res['timings'].items()})


def main(argv=None):
    ap = argparse.ArgumentParser(description='S4007 backtest and ML gate search')
    ap.add_argument('--config', default=None, help='path to S4007 config.yaml')
    args = ap.parse_args(argv)
    bt = S4007Backtest(config_path=args.config)
    bt.run(write_files=True)


if __name__ == '__main__':
    main()
