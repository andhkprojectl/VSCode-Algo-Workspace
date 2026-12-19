"""
S4007_lookAhead.py
==================
Look-ahead bias verification for VS_4000_strategy/VS_4007_20261210_ES.

Design : VS_0001_docs/VS_4007_design.md (FR-4007-5)
Tasks  : VS_0001_docs/TASKS/VS_4007_task.md (T3.1, T7.4)

Checks (using reference_base Strategy parameters, no ML gate):
  1. Truncation test: recompute prepare(df[:cut+1]) at up to maxTruncationTests
     sampled cut points (even spacing + baseline signal bars) and compare the
     last truncationCompareBars rows of every indicator/signal column against
     the full-history run (tol=1e-9).
  2. Shift / entry-price test: buySig[t] == buy00[t-1], shortSig[t] == short00[t-1],
     entry_bar == signal_bar + 1, entry_price == Open[entry_bar], and trade atr15
     equals signal-bar atr15.
  3. Kalman causality test: forward Kalman state at bar t is unchanged when
     bars after t are removed.
  4. Truncated trade replay: re-simulate the first maxPrevBarTradesChecked
     trades on df[:exit_bar+1] and verify exact trade parity.

Import-safe: no DB connection and no execution at import time.
"""

from __future__ import annotations

import argparse
import importlib.util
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
    r"\VS_4007_20261210_ES\lookAheadTestResult"
)
FLOAT_COLS = ('kf_close', 'krsi', 'rsi14', 'macd_hist', 'lr_slope', 'atr15')
BOOL_COLS = ('buy00', 'short00', 'buySig', 'shortSig')


def loadLookAheadConfig(config_path=None) -> dict:
    return S.loadConfig(config_path).get('LookAhead Test') or {}


def run_lookahead_checks(df: pd.DataFrame, st: S.strategyS4007, *,
                         sig_lo: int = 0,
                         max_truncation_tests: int = 200,
                         truncation_compare_bars: int = 50,
                         min_test_bar_index: int = 1000,
                         max_prev_bar_trades: int = 25,
                         prepare_fn=None,
                         tol: float = 1e-9) -> dict:
    """Execute all 4 look-ahead checks on df with strategy instance `st`.
    Optional `prepare_fn(df_slice)` allows tests to inject a deliberate leak."""
    prep = prepare_fn if prepare_fn is not None else st.prepare
    n = len(df)
    full_sig = prep(df)
    cache_full = S.IndicatorCache(df)
    raw_full = st.simulate_raw(full_sig, sig_lo=sig_lo, last=n - 1)
    trades_full = S.trades_to_frame(
        raw_full, full_sig.index, cache_full.H, cache_full.L,
        float(st.pointValue), int(st.positionSize), st.commission,
    )

    # ------------------------------------------------------------------
    # 1. Truncation test
    # ------------------------------------------------------------------
    min_idx = min(max(int(min_test_bar_index), sig_lo), max(n - 1, 0))
    sig_bars = np.flatnonzero(
        full_sig['buy00'].to_numpy(bool) | full_sig['short00'].to_numpy(bool)
    )
    sig_bars = sig_bars[sig_bars >= min_idx]
    max_t = max(1, int(max_truncation_tests))
    even_n = max(1, max_t // 2)
    even_cuts = (np.linspace(min_idx, n - 1, min(even_n, max(1, n - min_idx)), dtype=int)
                 if n > min_idx else np.array([], dtype=int))
    if len(sig_bars) > max_t - len(even_cuts):
        step = max(1, len(sig_bars) // max(1, max_t - len(even_cuts)))
        sig_sample = sig_bars[::step][:max(0, max_t - len(even_cuts))]
    else:
        sig_sample = sig_bars
    cuts = sorted(set(int(x) for x in np.concatenate([even_cuts, sig_sample])))[:max_t]

    trunc_mismatches = []
    cmp_bars = max(1, int(truncation_compare_bars))
    for cut in cuts:
        sub_df = df.iloc[:cut + 1]
        st_sub = S.strategyS4007(**st.params())
        sub_sig = prepare_fn(sub_df) if prepare_fn is not None else st_sub.prepare(sub_df)
        lo = max(0, cut + 1 - cmp_bars)
        for col in FLOAT_COLS:
            if col not in full_sig.columns or col not in sub_sig.columns:
                continue
            a = full_sig[col].iloc[lo:cut + 1].to_numpy(dtype=float)
            b = sub_sig[col].iloc[lo:cut + 1].to_numpy(dtype=float)
            both_nan = np.isnan(a) & np.isnan(b)
            diff = np.where(both_nan, 0.0, np.abs(a - b))
            if np.any(np.isnan(diff)) or float(np.max(diff)) > tol:
                trunc_mismatches.append({
                    'cut': cut, 'time': str(df.index[cut]), 'column': col,
                    'max_diff': float(np.nanmax(diff)) if np.isfinite(diff).any() else float('inf'),
                })
                break
        if len(trunc_mismatches) >= 10:
            break
        for col in BOOL_COLS:
            if col not in full_sig.columns or col not in sub_sig.columns:
                continue
            a = full_sig[col].iloc[lo:cut + 1].to_numpy(dtype=bool)
            b = sub_sig[col].iloc[lo:cut + 1].to_numpy(dtype=bool)
            if not np.array_equal(a, b):
                trunc_mismatches.append({
                    'cut': cut, 'time': str(df.index[cut]), 'column': col,
                    'max_diff': 1.0,
                })
                break
        if len(trunc_mismatches) >= 10:
            break
    chk_trunc = {
        'name': 'truncation_test',
        'passed': len(trunc_mismatches) == 0,
        'tested_cuts': len(cuts),
        'mismatches': len(trunc_mismatches),
        'details': trunc_mismatches[:5],
    }

    # ------------------------------------------------------------------
    # 2. Shift & entry-price test
    # ------------------------------------------------------------------
    shift_errs = []
    if n > 1:
        if not np.array_equal(full_sig['buySig'].to_numpy(bool)[1:],
                              full_sig['buy00'].to_numpy(bool)[:-1]):
            shift_errs.append('buySig[1:] != buy00[:-1]')
        if not np.array_equal(full_sig['shortSig'].to_numpy(bool)[1:],
                              full_sig['short00'].to_numpy(bool)[:-1]):
            shift_errs.append('shortSig[1:] != short00[:-1]')
    for row in trades_full.itertuples(index=False):
        if row.entry_bar != row.signal_bar + 1:
            shift_errs.append(f'entry_bar {row.entry_bar} != signal_bar+1 ({row.signal_bar+1})')
            break
        if abs(row.entry_price - float(df['Open'].iloc[row.entry_bar])) > tol:
            shift_errs.append(f'entry_price mismatch at bar {row.entry_bar}')
            break
        if abs(row.atr15 - float(full_sig['atr15'].iloc[row.signal_bar])) > tol:
            shift_errs.append(f'atr15 mismatch at signal_bar {row.signal_bar}')
            break
    chk_shift = {
        'name': 'shift_and_entry_price_test',
        'passed': len(shift_errs) == 0,
        'trades_checked': int(len(trades_full)),
        'errors': shift_errs,
    }

    # ------------------------------------------------------------------
    # 3. Kalman causality test
    # ------------------------------------------------------------------
    C = df['Close'].to_numpy(dtype=float)
    kf_full = S.kalman_filter(C, float(st.kfQ), float(st.kfR))
    kf_cuts = cuts[:min(25, len(cuts))] if cuts else ([n // 2] if n > 2 else [])
    kf_errs = []
    for cut in kf_cuts:
        kf_sub = S.kalman_filter(C[:cut + 1], float(st.kfQ), float(st.kfR))
        diff = float(np.max(np.abs(kf_sub - kf_full[:cut + 1])))
        if diff > tol:
            kf_errs.append({'cut': cut, 'max_diff': diff})
            break
    chk_kf = {
        'name': 'kalman_causality_test',
        'passed': len(kf_errs) == 0,
        'tested_cuts': len(kf_cuts),
        'errors': kf_errs,
    }

    # ------------------------------------------------------------------
    # 4. Truncated trade replay
    # ------------------------------------------------------------------
    replay_errs = []
    n_rep = min(int(max_prev_bar_trades), len(trades_full))
    for i in range(n_rep):
        t = trades_full.iloc[i]
        end_b = int(t['exit_bar'])
        sub_df = df.iloc[:end_b + 1]
        st_sub = S.strategyS4007(**st.params())
        sub_sig = prepare_fn(sub_df) if prepare_fn is not None else st_sub.prepare(sub_df)
        sub_raw = st_sub.simulate_raw(sub_sig, sig_lo=sig_lo, last=end_b)
        if i >= len(sub_raw):
            replay_errs.append({'trade_idx': i, 'error': 'trade missing in truncated replay'})
            break
        sr = sub_raw[i]
        orig_dir = 1 if t['direction'] == 'LONG' else -1
        # If the original trade exited at Open[end_b] (NBAR/RSI_TRAIL/REVERSAL),
        # truncating at end_b still sees Open[end_b] so all fields must match.
        if (sr[0] != int(t['signal_bar']) or sr[1] != int(t['entry_bar'])
                or sr[2] != end_b or sr[3] != orig_dir
                or abs(sr[4] - float(t['entry_price'])) > tol
                or abs(sr[5] - float(t['exit_price'])) > tol
                or sr[9] != str(t['exit_reason'])):
            replay_errs.append({
                'trade_idx': i, 'expected': (int(t['signal_bar']), int(t['entry_bar']),
                                              end_b, orig_dir, str(t['exit_reason'])),
                'actual': (sr[0], sr[1], sr[2], sr[3], sr[9]),
            })
            break
    chk_replay = {
        'name': 'truncated_trade_replay',
        'passed': len(replay_errs) == 0,
        'trades_replayed': n_rep,
        'errors': replay_errs,
    }

    checks = [chk_trunc, chk_shift, chk_kf, chk_replay]
    verdict = 'CLEAN' if all(c['passed'] for c in checks) else 'LEAK'
    return {
        'verdict': verdict,
        'bars': n,
        'baseline_trades': int(len(trades_full)),
        'checks': checks,
    }


class S4007LookAhead:
    def __init__(self, config_path=None, df: pd.DataFrame = None):
        self.config_path = config_path
        self.full_cfg = S.loadConfig(config_path)
        if self.full_cfg:
            S.validateConfig(self.full_cfg)
        self.st_cfg = self.full_cfg.get('Strategy') or {}
        self.la_cfg = self.full_cfg.get('LookAhead Test') or {}
        self.st = S.strategyS4007()
        self.st.applyStrategyConfig(self.st_cfg)
        self._injected_df = df

    def _load(self):
        if self._injected_df is not None:
            df = self._injected_df.copy()
            s_dt, e_dt = df.index[0], df.index[-1]
        else:
            ticker = self.la_cfg.get('symbolName') or self.st.symbolName
            table = self.la_cfg.get('tableName') or self.st.tableName
            lo_db, hi_db = S.get_db_range(ticker, table)
            s_dt = pd.Timestamp(self.la_cfg.get('startDate') or lo_db)
            e_dt = pd.Timestamp(self.la_cfg.get('endDate') or hi_db)
            wu_days = int(self.st.warmupDays or 10)
            fetch_start = max(pd.Timestamp(lo_db), s_dt - pd.Timedelta(days=wu_days))
            df = S.load_data_from_db(ticker, str(fetch_start), str(e_dt), table)
        if len(df) == 0:
            raise ValueError('No bars loaded for S4007 look-ahead test')
        sig_lo = max(int(df.index.searchsorted(s_dt, side='left')), int(self.st.warmupBars))
        return df, sig_lo, s_dt, e_dt

    def run(self, write_files: bool = True, prepare_fn=None) -> dict:
        t0 = time.perf_counter()
        df, sig_lo, s_dt, e_dt = self._load()
        res = run_lookahead_checks(
            df, self.st, sig_lo=sig_lo,
            max_truncation_tests=int(self.la_cfg.get('maxTruncationTests', 200)),
            truncation_compare_bars=int(self.la_cfg.get('truncationCompareBars', 50)),
            min_test_bar_index=int(self.la_cfg.get('minTestBarIndex', 1000)),
            max_prev_bar_trades=int(self.la_cfg.get('maxPrevBarTradesChecked', 25)),
            prepare_fn=prepare_fn,
        )
        res['start'] = str(s_dt)
        res['end'] = str(e_dt)
        res['elapsed_sec'] = round(time.perf_counter() - t0, 3)
        if write_files:
            out_dir = Path(self.la_cfg.get('outputFolder') or DEFAULT_OUT_DIR)
            res['output_files'] = self._write_outputs(out_dir, res)
            print(f"\n=== S4007 Look-Ahead Summary ===")
            print(f"Window : {res['start']} .. {res['end']} ({res['bars']} bars, {res['baseline_trades']} baseline trades)")
            print(f"Verdict: {res['verdict']} (elapsed {res['elapsed_sec']}s)")
            for c in res['checks']:
                print(f"  {c['name']:28s}: {'PASS' if c['passed'] else 'FAIL'} | {c}")
        return res

    def _write_outputs(self, out_dir: Path, res: dict) -> dict:
        out_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime('%Y%m%d_%H%M%S')
        rows = [
            {'check': 'overall', 'status': res['verdict'],
             'detail': f"window={res['start']}..{res['end']}, trades={res['baseline_trades']}"}
        ]
        for c in res['checks']:
            rows.append({
                'check': c['name'],
                'status': 'PASS' if c['passed'] else 'FAIL',
                'detail': str({k: v for k, v in c.items() if k not in ('name', 'passed')}),
            })
        p_csv = out_dir / 'S4007_lookAhead_summary.csv'
        pd.DataFrame(rows).to_csv(p_csv, index=False)

        tr_html = ''.join(
            f"<tr><td>{r['check']}</td><td><b>{r['status']}</b></td><td>{r['detail']}</td></tr>"
            for r in rows
        )
        html = '\n'.join([
            '<html><head><meta charset="utf-8"><title>S4007 Look-Ahead Test</title></head><body>',
            f'<h1>S4007 Look-Ahead Test — Verdict: {res["verdict"]}</h1>',
            f'<p>Window: {res["start"]} .. {res["end"]} | Bars: {res["bars"]} | '
            f'Baseline trades: {res["baseline_trades"]} | Elapsed: {res["elapsed_sec"]}s</p>',
            f'<table border="1" cellpadding="5"><tr><th>Check</th><th>Status</th><th>Details</th></tr>{tr_html}</table>',
            '</body></html>',
        ])
        p_html = out_dir / f'S4007_lookAhead_{ts}.html'
        p_html.write_text(html, encoding='utf-8')
        return {'summary_csv': str(p_csv), 'html': str(p_html)}


def main(argv=None):
    ap = argparse.ArgumentParser(description='S4007 look-ahead bias test')
    ap.add_argument('--config', default=None, help='path to S4007 config.yaml')
    args = ap.parse_args(argv)
    la = S4007LookAhead(config_path=args.config)
    res = la.run(write_files=True)
    if res['verdict'] != 'CLEAN':
        sys.exit(1)


if __name__ == '__main__':
    main()
