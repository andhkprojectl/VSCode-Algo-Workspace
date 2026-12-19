"""
S4007_walkforward.py
====================
Rolling IIS/OOS walk-forward test with calibration OOS-day gate for
VS_4000_strategy/VS_4007_20261210_ES.

Design : VS_0001_docs/VS_4007_design.md (FR-4007-4)
Tasks  : VS_0001_docs/TASKS/VS_4007_task.md (T2.4-T2.5)

Key invariants (PRD FR-4):
  - IIS/OOS/step count ET trading days with bars in DB; IIS ends strictly
    before the OOS day; oosStepDays >= oosDays so OOS windows never overlap.
  - Calibration (`calibDays` calendar days from analysisStart) ends strictly
    before the first OOS day and never touches real OOS data.
  - Each calibration mini-OOS day's IS-best configuration and simulation is
    computed once and reused across every `gateWrGrid` candidate.
  - Window slices retain `lookbackBars` warm-up rows, cache per-window arrays
    once, and zero pre-window entry signals; cached and uncached simulation
    are bit-identical.
  - `endDateIsOOS=0` appends a final blank-OOS-date row with next-day
    selected parameters and `gate_take` (no OOS metrics).

Import-safe: no DB connection and no execution at import time.
"""

from __future__ import annotations

import argparse
import importlib.util
import itertools
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

_STRATEGY_DIR = Path(__file__).resolve().parents[1]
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
    r"\VS_4007_20261210_ES\walkForwardTestResult"
)


def loadWalkForwardConfig(config_path=None) -> dict:
    return S.loadConfig(config_path).get('WalkForward Test') or {}


def window_metrics(trades: list, point_value: float, contracts: int,
                   commission: float) -> dict:
    n = len(trades)
    pnls = [S.trade_pnl(t, point_value, contracts, commission) for t in trades]
    wins = sum(1 for v in pnls if v > 0)
    net = float(sum(pnls))
    wr = wins / n * 100.0 if n else 0.0
    return {'trades': n, 'wins': wins, 'win_rate': wr, 'net': net}


def _param_needs_reprepare(p1_name: str, p2_name: str) -> bool:
    entry_keys = {
        'entryMode', 'krsiTrigger', 'krsiPeriod', 'kfQ', 'kfR',
        'krsiLow', 'krsiHigh', 'krsiSignalPeriod', 'krsiMidCap',
        'macdFast', 'macdSlow', 'macdSignal', 'lrPeriod', 'lrMinSlope',
        'lrMinSlopeAtr', 'minAtr', 'maxAtr', 'maxKfDistAtr',
        'volSmaPeriod', 'volRatioMin',
    }
    return (p1_name in entry_keys) or (p2_name in entry_keys)


class S4007WalkForward:
    def __init__(self, ticker=None, config_path=None, df: pd.DataFrame = None):
        self.config_path = config_path
        self.full_cfg = S.loadConfig(config_path)
        if self.full_cfg:
            S.validateConfig(self.full_cfg)
        self.st_cfg = self.full_cfg.get('Strategy') or {}
        self.wf_cfg = self.full_cfg.get('WalkForward Test') or {}
        self.st = S.strategyS4007()
        self.st.applyStrategyConfig(self.st_cfg)

        self.ticker = ticker or self.wf_cfg.get('symbolName') or self.st.symbolName
        self.table = self.wf_cfg.get('tableName') or self.st.tableName
        if 'commissionPerTrade' in self.wf_cfg and self.wf_cfg['commissionPerTrade'] is not None:
            self.st.commissionPerTrade = float(self.wf_cfg['commissionPerTrade'])
        self.st.symbolName = self.ticker
        self.st.tableName = self.table

        self.iis_days = int(self.wf_cfg.get('iisDays', 20))
        self.oos_days = int(self.wf_cfg.get('oosDays', 1))
        self.oos_step_days = int(self.wf_cfg.get('oosStepDays', 1))
        if self.oos_step_days < self.oos_days:
            raise ValueError(
                f"WalkForward Test.oosStepDays={self.oos_step_days} must be >= oosDays={self.oos_days}"
            )
        self.end_date_is_oos = int(self.wf_cfg.get('endDateIsOOS', 1))
        self.calib_days = int(self.wf_cfg.get('calibDays', 28))
        self.gate_select_days = int(self.wf_cfg.get('gateSelectDays', 5))
        self.gate_wr_grid = [float(x) for x in (self.wf_cfg.get('gateWrGrid')
                                                or [0.0, 40.0, 45.0, 50.0, 55.0, 60.0])]
        self.gate_min_taken = int(self.wf_cfg.get('gateMinTaken', 3))
        self.min_is_trades = int(self.wf_cfg.get('minIsTrades', 5))
        self.win_rate_target = float(self.wf_cfg.get('winRateTarget', 60.0))
        self.lookback_bars = int(self.wf_cfg.get('lookbackBars', 1000))
        self.warmup_days = int(self.wf_cfg.get('warmupDays', self.st.warmupDays or 10))
        self.output_folder = Path(self.wf_cfg.get('outputFolder') or DEFAULT_OUT_DIR)

        p1 = self.wf_cfg.get('param1') or {'name': 'nBars', 'grid': [30, 40, 50, 60]}
        p2 = self.wf_cfg.get('param2') or {'name': 'stopAtrMult', 'grid': [1.5, 2.0]}
        self.p1_name = p1['name']
        self.p1_grid = list(p1['grid'])
        self.p2_name = p2['name']
        self.p2_grid = list(p2['grid'])
        self.param_pairs = list(itertools.product(self.p1_grid, self.p2_grid))
        self._reprepare = _param_needs_reprepare(self.p1_name, self.p2_name)

        self._injected_df = df
        self._win_cache = {}
        self.timings = {}

    # ---- data & window cache ---------------------------------------------
    def _load(self):
        t0 = time.perf_counter()
        if self._injected_df is not None:
            df = self._injected_df.copy()
            a_start = pd.Timestamp(self.wf_cfg['analysisStart']) \
                if self.wf_cfg.get('analysisStart') else df.index[0]
            a_end = pd.Timestamp(self.wf_cfg['analysisEnd']) \
                if self.wf_cfg.get('analysisEnd') else df.index[-1]
        else:
            lo_db, hi_db = S.get_db_range(self.ticker, self.table)
            a_start = pd.Timestamp(self.wf_cfg.get('analysisStart') or lo_db)
            a_end = pd.Timestamp(self.wf_cfg.get('analysisEnd') or hi_db)
            fetch_start = max(pd.Timestamp(lo_db), a_start - pd.Timedelta(days=self.warmup_days))
            df = S.load_data_from_db(self.ticker, str(fetch_start), str(a_end), self.table)
        self.timings['db_fetch_sec'] = time.perf_counter() - t0
        if len(df) == 0:
            raise ValueError('No bars loaded for S4007 walk-forward')

        t1 = time.perf_counter()
        self.df = df
        self.cache = S.IndicatorCache(df)
        self.base_params = self.st.params()
        self.base_buy, self.base_short = S.build_signals(self.cache, self.base_params)
        self.base_atr = self.cache.atr(self.base_params['atrPeriod'], self.base_params['atrMode'])
        self.base_osc = S.exit_oscillator(self.cache, self.base_params)
        self.base_wl = self.cache.week_last()

        # Trading days inside [a_start, a_end]
        in_span = (df.index >= a_start) & (df.index <= a_end)
        self.all_days = S.trading_days(df.index)
        self.analysis_days = S.trading_days(df.index[in_span])
        if not self.analysis_days:
            raise ValueError('No trading days inside analysisStart..analysisEnd')

        calib_end_dt = a_start + pd.Timedelta(days=self.calib_days)
        self.calib_days_list = [d for d in self.analysis_days if d < calib_end_dt]
        self.oos_days_list = [d for d in self.analysis_days if d >= calib_end_dt]
        self.analysis_start = a_start
        self.analysis_end = a_end
        self._win_cache.clear()
        self.timings['prepare_sec'] = time.perf_counter() - t1

    def _window_slice(self, start_day: pd.Timestamp, end_day: pd.Timestamp,
                      use_cache: bool = True) -> dict:
        """Return cached arrays covering lookbackBars before start_day through
        end_day (inclusive of the full calendar day). Pre-window entry signals
        are zeroed via `sig_lo`."""
        key = (start_day, end_day)
        if use_cache and key in self._win_cache:
            return self._win_cache[key]
        idx = self.cache.index
        day_end = end_day + pd.Timedelta(days=1) - pd.Timedelta(microseconds=1)
        pos_start = int(idx.searchsorted(start_day, side='left'))
        pos_end = int(idx.searchsorted(day_end, side='right')) - 1
        if pos_end < pos_start:
            w = {'empty': True, 'pos_start': pos_start, 'pos_end': pos_end}
            if use_cache:
                self._win_cache[key] = w
            return w
        lb = max(0, pos_start - self.lookback_bars)
        sig_lo = pos_start - lb
        last = pos_end - lb
        w = {
            'empty': False,
            'lb': lb, 'pos_start': pos_start, 'pos_end': pos_end,
            'sig_lo': sig_lo, 'last': last,
            'O': self.cache.O[lb:pos_end + 1],
            'H': self.cache.H[lb:pos_end + 1],
            'L': self.cache.L[lb:pos_end + 1],
            'C': self.cache.C[lb:pos_end + 1],
            'atr': self.base_atr[lb:pos_end + 1],
            'wl': self.base_wl[lb:pos_end + 1],
            'buy': self.base_buy[lb:pos_end + 1],
            'short': self.base_short[lb:pos_end + 1],
            'osc': self.base_osc[lb:pos_end + 1] if self.base_osc is not None else None,
            'index': idx[lb:pos_end + 1],
            'win_index': idx[pos_start:pos_end + 1],
            'n_days': len(S.trading_days(idx[pos_start:pos_end + 1])),
        }
        if use_cache:
            self._win_cache[key] = w
        return w

    def _simulate_window(self, start_day: pd.Timestamp, end_day: pd.Timestamp,
                         v1, v2, use_cache: bool = True):
        """Simulate (v1, v2) over [start_day, end_day]; returns (trades, equity Series, metrics)."""
        w = self._window_slice(start_day, end_day, use_cache=use_cache)
        if w['empty']:
            empty_eq = pd.Series(dtype=float, name='equity')
            return [], empty_eq, {'trades': 0, 'wins': 0, 'win_rate': 0.0, 'net': 0.0,
                                  'net_pct': 0.0, 'sharpe': 0.0, 'max_dd': 0.0,
                                  'trades_per_day': 0.0}
        p = dict(self.base_params)
        p[self.p1_name] = v1
        p[self.p2_name] = v2
        if int(p['xBars']) >= int(p['nBars']):
            eq = pd.Series(np.full(len(w['win_index']), float(p['initCapital'])),
                           index=w['win_index'], name='equity')
            return [], eq, {'trades': 0, 'wins': 0, 'win_rate': 0.0, 'net': 0.0,
                            'net_pct': 0.0, 'sharpe': 0.0, 'max_dd': 0.0,
                            'trades_per_day': 0.0}
        if self._reprepare:
            b, s = S.build_signals(self.cache, p)
            buy = b[w['lb']:w['pos_end'] + 1]
            short = s[w['lb']:w['pos_end'] + 1]
            osc_full = S.exit_oscillator(self.cache, p)
            osc = osc_full[w['lb']:w['pos_end'] + 1] if osc_full is not None else None
        else:
            buy, short = w['buy'], w['short']
            if self.p1_name == 'exitMode' or self.p2_name == 'exitMode':
                osc_full = S.exit_oscillator(self.cache, p)
                osc = osc_full[w['lb']:w['pos_end'] + 1] if osc_full is not None else None
            else:
                osc = w['osc']

        raw = S.simulate_core(
            w['O'], w['H'], w['L'], w['C'], w['atr'], buy, short, osc, w['wl'],
            n_bars=int(p['nBars']), x_bars=int(p['xBars']),
            stop_mult=float(p['stopAtrMult']),
            profit_mult=(float(p['profitAtrMult']) if p['profitAtrMult'] else None),
            exit_mode=p['exitMode'], rsi_buffer=float(p.get('exitRsiBuffer') or 0.0),
            flatten_week=bool(p['flattenAtWeekClose']),
            sig_lo=w['sig_lo'], last=w['last'],
        )
        comm = (float(p['commissionPerTrade']) * int(p['positionSize'])
                if int(p['commissionType']) == 2 else float(p['commissionPerTrade']))
        eq_arr = S.equity_from_trades(
            w['C'], raw, w['sig_lo'], w['last'],
            float(p['initCapital']), float(p['pointValue']), int(p['positionSize']), comm,
        )
        eq = pd.Series(eq_arr, index=w['win_index'], name='equity')
        m = S.quick_metrics(
            raw, w['C'], w['index'], w['sig_lo'], w['last'],
            float(p['initCapital']), float(p['pointValue']), int(p['positionSize']),
            comm, float(p['riskFreeAnnual']), n_days=w['n_days'],
        )
        # Convert local indices to global indices for trade inspection
        lb = w['lb']
        trades = [(s + lb, F + lb, X + lb, d, entry, px, stop, target, a, reason)
                  for (s, F, X, d, entry, px, stop, target, a, reason) in raw]
        return trades, eq, m

    # ---- IIS selection ---------------------------------------------------
    def _iis_window_for(self, target_day: pd.Timestamp):
        """Return (iis_start_day, iis_end_day) counting iisDays trading days
        strictly before target_day."""
        prior = [d for d in self.all_days if d < target_day]
        if not prior:
            return None, None
        sub = prior[-self.iis_days:]
        return sub[0], sub[-1]

    def _is_best_cfg(self, target_day: pd.Timestamp):
        """Select best (v1, v2) on IIS strictly before target_day.
        Ranked by Sharpe -> win_rate -> net among configs with >= minIsTrades;
        fallback by (trades, win_rate, net) with is_fallback=True."""
        s_day, e_day = self._iis_window_for(target_day)
        if s_day is None:
            v1, v2 = self.param_pairs[0]
            return v1, v2, {'trades': 0, 'wins': 0, 'win_rate': 0.0, 'net': 0.0,
                            'sharpe': 0.0, 'is_fallback': True,
                            'iis_start': '', 'iis_end': ''}
        rows = []
        for v1, v2 in self.param_pairs:
            _, _, m = self._simulate_window(s_day, e_day, v1, v2)
            rows.append((v1, v2, m))
        qual = [r for r in rows if r[2]['trades'] >= self.min_is_trades]
        if qual:
            qual.sort(key=lambda r: (1 if r[2]['net'] > 0 else 0,
                                     round(r[2]['sharpe'], 10),
                                     round(r[2]['net'], 6),
                                     round(r[2]['win_rate'], 6)), reverse=True)
            v1, v2, m = qual[0]
            fb = False
        else:
            rows.sort(key=lambda r: (r[2]['trades'],
                                     round(r[2]['win_rate'], 6),
                                     round(r[2]['net'], 6)), reverse=True)
            v1, v2, m = rows[0]
            fb = True
        info = dict(m)
        info['is_fallback'] = fb
        info['iis_start'] = str(s_day.date())
        info['iis_end'] = str(e_day.date())
        return v1, v2, info

    # ---- Calibration & gate selection ------------------------------------
    def calibrate_and_select_gate(self):
        t0 = time.perf_counter()
        param_rows = []
        if self.calib_days_list:
            c0, c1 = self.calib_days_list[0], self.calib_days_list[-1]
            for v1, v2 in self.param_pairs:
                _, _, m = self._simulate_window(c0, c1, v1, v2)
                param_rows.append({self.p1_name: v1, self.p2_name: v2, **m})
        self.timings['calibration_grid_sec'] = time.perf_counter() - t0

        t1 = time.perf_counter()
        # Mini-OOS days are the last `gateSelectDays` days of calibration (strictly before real OOS)
        mini_days = self.calib_days_list[-self.gate_select_days:] if self.calib_days_list else []
        mini_eval = []
        for d in mini_days:
            v1, v2, is_m = self._is_best_cfg(d)
            tr, _, oos_m = self._simulate_window(d, d, v1, v2)
            mini_eval.append({'day': d, 'v1': v1, 'v2': v2, 'is': is_m, 'oos': oos_m})

        gate_rows = []
        best_gate = self.gate_wr_grid[0]
        best_key = None
        for g in self.gate_wr_grid:
            taken = [e for e in mini_eval
                     if e['is']['win_rate'] >= g and e['is']['net'] > 0]
            n_taken = len(taken)
            tot_tr = sum(e['oos']['trades'] for e in taken)
            tot_wins = sum(e['oos']['wins'] for e in taken)
            tot_net = float(sum(e['oos']['net'] for e in taken))
            wr = tot_wins / tot_tr * 100.0 if tot_tr else 0.0
            viable = n_taken >= self.gate_min_taken
            gate_rows.append({
                'gate_wr': g, 'mini_days': len(mini_eval), 'taken_days': n_taken,
                'viable': viable, 'oos_trades': tot_tr, 'oos_wins': tot_wins,
                'oos_win_rate': wr, 'oos_net': tot_net,
            })
            key = (1 if viable else 0, round(tot_net, 6), round(wr, 6), -g)
            if best_key is None or key > best_key:
                best_key = key
                best_gate = g
        self.timings['gate_select_sec'] = time.perf_counter() - t1
        return pd.DataFrame(param_rows), pd.DataFrame(gate_rows), float(best_gate)

    # ---- Rolling walk-forward evaluation ---------------------------------
    def evaluate_folds(self, selected_gate: float):
        t0 = time.perf_counter()
        fold_rows = []
        all_trades = []
        eq_segments = []
        cum_pnl = 0.0
        init_cap = float(self.st.initCapital)

        i = 0
        n_oos = len(self.oos_days_list)
        while i < n_oos:
            oos_slice = self.oos_days_list[i:i + self.oos_days]
            oos_start, oos_end = oos_slice[0], oos_slice[-1]
            v1, v2, is_m = self._is_best_cfg(oos_start)
            taken = bool(is_m['win_rate'] >= selected_gate and is_m['net'] > 0)
            if taken:
                tr, eq, oos_m = self._simulate_window(oos_start, oos_end, v1, v2)
                # Shift segment equity by cumulative realized P&L so far
                seg = eq + cum_pnl
                cum_pnl += oos_m['net']
                all_trades.extend(tr)
            else:
                w = self._window_slice(oos_start, oos_end)
                seg = pd.Series(np.full(len(w['win_index']), init_cap + cum_pnl),
                                index=w['win_index'], name='equity') if not w['empty'] else pd.Series(dtype=float)
                oos_m = {'trades': 0, 'wins': 0, 'win_rate': 0.0, 'net': 0.0,
                         'sharpe': 0.0, 'max_dd': 0.0}
            if len(seg):
                eq_segments.append(seg)
            fold_rows.append({
                'oos_start': str(oos_start.date()), 'oos_end': str(oos_end.date()),
                'iis_start': is_m['iis_start'], 'iis_end': is_m['iis_end'],
                self.p1_name: v1, self.p2_name: v2,
                'is_trades': is_m['trades'], 'is_win_rate': is_m['win_rate'],
                'is_net': is_m['net'], 'is_sharpe': is_m['sharpe'],
                'is_fallback': is_m['is_fallback'],
                'taken': taken,
                'oos_trades': oos_m['trades'], 'oos_wins': oos_m['wins'],
                'oos_win_rate': oos_m['win_rate'], 'oos_net': oos_m['net'],
            })
            i += self.oos_step_days

        # endDateIsOOS == 0 -> append final blank-OOS row with next-day params
        next_day_info = None
        if self.end_date_is_oos == 0 and self.analysis_days:
            # IIS ends at analysis_days[-1], so pass a sentinel strictly after it
            sentinel = self.analysis_days[-1] + pd.Timedelta(days=1)
            v1, v2, is_m = self._is_best_cfg(sentinel)
            gate_take = bool(is_m['win_rate'] >= selected_gate and is_m['net'] > 0)
            next_day_info = {
                'oos_start': '', 'oos_end': '',
                'iis_start': is_m['iis_start'], 'iis_end': is_m['iis_end'],
                self.p1_name: v1, self.p2_name: v2,
                'is_trades': is_m['trades'], 'is_win_rate': is_m['win_rate'],
                'is_net': is_m['net'], 'is_sharpe': is_m['sharpe'],
                'is_fallback': is_m['is_fallback'],
                'taken': gate_take,
                'oos_trades': np.nan, 'oos_wins': np.nan,
                'oos_win_rate': np.nan, 'oos_net': np.nan,
            }
            fold_rows.append(next_day_info)

        oos_eq = pd.concat(eq_segments) if eq_segments else pd.Series(dtype=float, name='equity')
        oos_eq = oos_eq[~oos_eq.index.duplicated(keep='last')]
        trades_df = S.trades_to_frame(
            all_trades, self.cache.index, self.cache.H, self.cache.L,
            float(self.st.pointValue), int(self.st.positionSize), self.st.commission,
        )
        # Pooled OOS metrics (exclude blank next-day row)
        completed = [r for r in fold_rows if r['oos_start'] != '']
        tot_trades = int(sum(r['oos_trades'] for r in completed))
        tot_wins = int(sum(r['oos_wins'] for r in completed))
        tot_net = float(sum(r['oos_net'] for r in completed))
        pooled_wr = tot_wins / tot_trades * 100.0 if tot_trades else 0.0
        net_pct = tot_net / init_cap * 100.0
        sharpe = S.sharpe_from_equity(oos_eq.to_numpy(dtype=float), oos_eq.index,
                                      float(self.st.riskFreeAnnual)) \
            if (len(oos_eq) >= 3 and tot_trades > 0) else 0.0
        max_dd = S.max_drawdown_pct(oos_eq.to_numpy(dtype=float)) if len(oos_eq) else 0.0
        wf_verdict = 'PASS' if (tot_trades > 0 and pooled_wr >= self.win_rate_target) else 'MISS'
        prd_verdict = S.acceptance_verdict(
            {'trades': tot_trades, 'sharpe': sharpe, 'net_profit_pct': net_pct,
             'win_rate': pooled_wr},
            min_trades=100, wr_threshold=self.win_rate_target,
        )
        summary = {
            'ticker': self.ticker,
            'analysis_start': str(self.analysis_start),
            'analysis_end': str(self.analysis_end),
            'end_date_is_oos': self.end_date_is_oos,
            'selected_gate_wr': selected_gate,
            'completed_folds': len(completed),
            'taken_folds': sum(1 for r in completed if r['taken']),
            'gated_out_folds': sum(1 for r in completed if not r['taken']),
            'oos_trades': tot_trades, 'oos_wins': tot_wins,
            'oos_win_rate': pooled_wr, 'oos_net': tot_net,
            'oos_net_pct': net_pct, 'oos_sharpe': sharpe,
            'oos_max_drawdown_pct': max_dd,
            'win_rate_target': self.win_rate_target,
            'wf_verdict': wf_verdict,
            'prd_acceptance_verdict': prd_verdict,
        }
        self.timings['rolling_eval_sec'] = time.perf_counter() - t0
        return pd.DataFrame(fold_rows), trades_df, oos_eq, summary, next_day_info

    # ---- Orchestration & outputs -----------------------------------------
    def run(self, write_files: bool = True) -> dict:
        snap = self.st.snapshotParams()
        try:
            self._load()
            params_df, gate_df, selected_gate = self.calibrate_and_select_gate()
            results_df, trades_df, oos_eq, summary, next_day = self.evaluate_folds(selected_gate)
            res = {
                'params': params_df, 'gate': gate_df, 'selected_gate': selected_gate,
                'results': results_df, 'trades': trades_df, 'equity': oos_eq,
                'summary': summary, 'next_day': next_day, 'timings': self.timings,
            }
            if write_files:
                t0 = time.perf_counter()
                res['output_files'] = self._write_outputs(res)
                self.timings['output_sec'] = time.perf_counter() - t0
                self._print_summary(res)
            return res
        finally:
            self.st.restoreParams(snap)

    def _write_outputs(self, res: dict) -> dict:
        out = self.output_folder
        out.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime('%Y%m%d_%H%M%S')
        files = {}
        for key, fname, df in [
            ('results', 'S4007_walkforward_results.csv', res['results']),
            ('trades', 'S4007_walkforward_trades.csv', res['trades']),
            ('gate', 'S4007_walkforward_gate.csv', res['gate']),
            ('params', 'S4007_walkforward_params.csv', res['params']),
        ]:
            p = out / fname
            df.to_csv(p, index=False)
            files[key] = str(p)
        p_sum = out / 'S4007_walkforward_summary.csv'
        pd.DataFrame([{'metric': k, 'value': v} for k, v in res['summary'].items()]).to_csv(
            p_sum, index=False
        )
        files['summary'] = str(p_sum)

        p_html = out / f'S4007_walkforward_{ts}.html'
        p_html.write_text(self._build_html(res), encoding='utf-8')
        files['html'] = str(p_html)
        return files

    def _build_html(self, res: dict) -> str:
        s = res['summary']
        sum_rows = ''.join(f'<tr><td>{k}</td><td>{v}</td></tr>' for k, v in s.items())
        next_html = ''
        if res['next_day'] is not None:
            nd = res['next_day']
            next_html = (f'<h3>Next Trading Day Parameters</h3><p>'
                         f'{self.p1_name}={nd[self.p1_name]}, '
                         f'{self.p2_name}={nd[self.p2_name]}, '
                         f'gate_take={nd["taken"]}</p>')
        elif len(res['results']):
            last_r = res['results'].iloc[-1]
            next_html = (f'<h3>Latest Selected Parameters</h3><p>'
                         f'{self.p1_name}={last_r[self.p1_name]}, '
                         f'{self.p2_name}={last_r[self.p2_name]}, '
                         f'taken={last_r["taken"]}</p>')
        return '\n'.join([
            '<html><head><meta charset="utf-8"><title>S4007 Walk-Forward</title></head><body>',
            f'<h1>S4007 Walk-Forward — WF Verdict: {s["wf_verdict"]} | PRD §4: {s["prd_acceptance_verdict"]}</h1>',
            next_html,
            S.equity_chart_svg(res['equity'], title='Concatenated OOS Equity'),
            f'<h3>Aggregate Summary</h3><table border="1" cellpadding="4">{sum_rows}</table>',
            '<h3>Gate Selection (Calibration)</h3>',
            res['gate'].to_html(index=False, border=1),
            '<h3>Per-OOS-Day Results</h3>',
            res['results'].to_html(index=False, border=1),
            '</body></html>',
        ])

    def _print_summary(self, res: dict):
        s = res['summary']
        print('\n=== S4007 Walk-Forward Summary ===')
        print(f"Folds: {s['completed_folds']} (taken={s['taken_folds']}, gated={s['gated_out_folds']}) | "
              f"Gate WR >= {s['selected_gate_wr']:.1f}%")
        print(f"OOS trades={s['oos_trades']} wr={s['oos_win_rate']:.2f}% "
              f"net={s['oos_net']:.2f} ({s['oos_net_pct']:.2f}%) "
              f"sharpe={s['oos_sharpe']:.2f} dd={s['oos_max_drawdown_pct']:.2f}%")
        print(f"WF Verdict: {s['wf_verdict']} | PRD §4 Acceptance: {s['prd_acceptance_verdict']}")
        print('Timings (s):', {k: round(v, 3) for k, v in res['timings'].items()})


def main(argv=None):
    ap = argparse.ArgumentParser(description='S4007 rolling walk-forward test')
    ap.add_argument('--ticker', default=None, help='symbol name, e.g. ES')
    ap.add_argument('--config', default=None, help='path to S4007 config.yaml')
    args = ap.parse_args(argv)
    wf = S4007WalkForward(ticker=args.ticker, config_path=args.config)
    wf.run(write_files=True)


if __name__ == '__main__':
    main()
