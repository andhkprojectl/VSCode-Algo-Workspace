"""
S4007_monteCarlo.py
===================
Monte Carlo simulation on the S4007 reference_base trade list.

Design : VS_0001_docs/VS_4007_design.md (FR-4007-5)
Tasks  : VS_0001_docs/TASKS/VS_4007_task.md (T3.2, T7.5)
PRD    : FR-5 & section 4 (95th-percentile max drawdown <= 20%)

Modes:
  - bootstrap : resample trade P&Ls with replacement (primary PRD acceptance)
  - shuffle   : random permutation without replacement (path-order risk)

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
    r"\VS_4007_20261210_ES\monteCarloResult"
)
PERCENTILES = (99, 95, 90, 75, 50)


def loadMonteCarloConfig(config_path=None) -> dict:
    return S.loadConfig(config_path).get('MonteCarlo Test') or {}


def simulate_monte_carlo(pnl: np.ndarray, *, init_capital: float = 40000.0,
                         num_runs: int = 5000, seed: int = 42,
                         span_years: float = 1.0, mode: str = 'bootstrap') -> dict:
    """Run `num_runs` Monte Carlo paths on trade P&L array `pnl`.
    mode: 'bootstrap' (with replacement) or 'shuffle' (permutation)."""
    pnl = np.asarray(pnl, dtype=float)
    n_trades = len(pnl)
    init = float(init_capital)
    runs = int(num_runs)
    rng = np.random.default_rng(int(seed))
    if n_trades == 0 or runs <= 0:
        return {
            'mode': mode, 'num_runs': runs, 'trades': n_trades,
            'prob_success_pct': 0.0, 'prob_ruin_pct': 0.0, 'prob_touch_ruin_pct': 0.0,
            'p95_max_dd_pct': 0.0, 'verdict': 'INSUFFICIENT SAMPLE',
            'final_equity_pcts': {}, 'annual_return_pcts': {}, 'max_dd_pcts': {},
            'fan_curves': None, 'max_dds': np.array([]),
        }

    if mode == 'bootstrap':
        idx = rng.integers(0, n_trades, size=(runs, n_trades))
        mat = pnl[idx]
    elif mode == 'shuffle':
        mat = np.empty((runs, n_trades), dtype=float)
        for r in range(runs):
            mat[r] = rng.permutation(pnl)
    else:
        raise ValueError(f"unsupported Monte Carlo mode {mode!r}; use 'bootstrap' or 'shuffle'")

    # Equity paths starting from init_capital at step 0
    eq = np.empty((runs, n_trades + 1), dtype=float)
    eq[:, 0] = init
    np.cumsum(mat, axis=1, out=eq[:, 1:])
    eq[:, 1:] += init

    finals = eq[:, -1]
    peaks = np.maximum.accumulate(eq, axis=1)
    with np.errstate(divide='ignore', invalid='ignore'):
        dd_mat = np.where(peaks > 0, (peaks - eq) / peaks * 100.0, 100.0)
    max_dds = np.max(dd_mat, axis=1)

    years = max(float(span_years), 1e-9)
    with np.errstate(invalid='ignore'):
        cagr = np.where(finals > 0, ((finals / init) ** (1.0 / years) - 1.0) * 100.0, -100.0)

    # PRD FR-5 definitions:
    # prob_success = share ending > init_capital
    # prob_ruin    = share ending <= 0
    prob_success = float(np.mean(finals > init) * 100.0)
    prob_ruin = float(np.mean(finals <= 0.0) * 100.0)
    prob_touch_ruin = float(np.mean(np.min(eq, axis=1) <= 0.0) * 100.0)

    fe_pcts = {p: float(np.percentile(finals, p)) for p in PERCENTILES}
    ar_pcts = {p: float(np.percentile(cagr, p)) for p in PERCENTILES}
    dd_pcts = {p: float(np.percentile(max_dds, p)) for p in PERCENTILES}
    p95_dd = dd_pcts[95]
    verdict = 'PASS' if p95_dd <= 20.0 else 'MISS'

    # Fan curves (5th, 25th, 50th, 75th, 95th percentiles across trades)
    step = max(1, (n_trades + 1) // 200)
    sub_eq = eq[:, ::step]
    fan = {q: np.percentile(sub_eq, q, axis=0) for q in (5, 25, 50, 75, 95)}
    return {
        'mode': mode, 'num_runs': runs, 'trades': n_trades,
        'init_capital': init,
        'prob_success_pct': prob_success,
        'prob_ruin_pct': prob_ruin,
        'prob_touch_ruin_pct': prob_touch_ruin,
        'p95_max_dd_pct': p95_dd,
        'verdict': verdict,
        'final_equity_pcts': fe_pcts,
        'annual_return_pcts': ar_pcts,
        'max_dd_pcts': dd_pcts,
        'fan_curves': fan,
        'max_dds': max_dds,
    }


def _fan_svg(fan: dict, title: str, width: int = 900, height: int = 260) -> str:
    if not fan:
        return '<p>(no fan data)</p>'
    lo = float(min(np.min(v) for v in fan.values()))
    hi = float(max(np.max(v) for v in fan.values()))
    span = hi - lo if hi > lo else 1.0
    pad = 35
    colors = {5: '#d62728', 25: '#ff7f0e', 50: '#1f77b4', 75: '#2ca02c', 95: '#17becf'}
    lines = []
    for q, arr in fan.items():
        xs = np.linspace(pad, width - 10, len(arr))
        ys = height - pad - (arr - lo) / span * (height - 2 * pad)
        pts = ' '.join(f'{x:.1f},{y:.1f}' for x, y in zip(xs, ys))
        sw = 2 if q == 50 else 1
        lines.append(f'<polyline fill="none" stroke="{colors[q]}" stroke-width="{sw}" points="{pts}"/>')
    return (f'<svg width="{width}" height="{height}" xmlns="http://www.w3.org/2000/svg" '
            f'style="background:#fff;border:1px solid #ccc">'
            f'<text x="{pad}" y="16" font-size="12">{title} (5/25/50/75/95 pct): {lo:,.0f} .. {hi:,.0f}</text>'
            + ''.join(lines) + '</svg>')


def _dd_hist_svg(max_dds: np.ndarray, title: str, width: int = 900, height: int = 220) -> str:
    if len(max_dds) == 0:
        return '<p>(no drawdown data)</p>'
    counts, edges = np.histogram(max_dds, bins=40)
    mx = max(int(counts.max()), 1)
    pad = 35
    bw = (width - pad - 10) / len(counts)
    bars = []
    for i, c in enumerate(counts):
        bh = c / mx * (height - 2 * pad)
        x = pad + i * bw
        y = height - pad - bh
        bars.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{max(bw-1,1):.1f}" height="{bh:.1f}" fill="#1f77b4"/>')
    return (f'<svg width="{width}" height="{height}" xmlns="http://www.w3.org/2000/svg" '
            f'style="background:#fff;border:1px solid #ccc">'
            f'<text x="{pad}" y="16" font-size="12">{title}: {edges[0]:.1f}% .. {edges[-1]:.1f}%</text>'
            + ''.join(bars) + '</svg>')


class S4007MonteCarlo:
    def __init__(self, config_path=None, df: pd.DataFrame = None):
        self.config_path = config_path
        self.full_cfg = S.loadConfig(config_path)
        if self.full_cfg:
            S.validateConfig(self.full_cfg)
        self.st_cfg = self.full_cfg.get('Strategy') or {}
        self.mc_cfg = self.full_cfg.get('MonteCarlo Test') or {}
        self.st = S.strategyS4007()
        self.st.applyStrategyConfig(self.st_cfg)
        if self.mc_cfg.get('initCapital') is not None:
            self.st.initCapital = float(self.mc_cfg['initCapital'])
        if self.mc_cfg.get('commissionPerTrade') is not None:
            self.st.commissionPerTrade = float(self.mc_cfg['commissionPerTrade'])
        self._injected_df = df

    def _load(self):
        if self._injected_df is not None:
            df = self._injected_df.copy()
            s_dt, e_dt = df.index[0], df.index[-1]
        else:
            ticker = self.mc_cfg.get('symbolName') or self.st.symbolName
            table = self.mc_cfg.get('tableName') or self.st.tableName
            lo_db, hi_db = S.get_db_range(ticker, table)
            s_dt = pd.Timestamp(self.mc_cfg.get('startDate') or lo_db)
            e_dt = pd.Timestamp(self.mc_cfg.get('endDate') or hi_db)
            wu_days = int(self.st.warmupDays or 10)
            fetch_start = max(pd.Timestamp(lo_db), s_dt - pd.Timedelta(days=wu_days))
            df = S.load_data_from_db(ticker, str(fetch_start), str(e_dt), table)
        if len(df) == 0:
            raise ValueError('No bars loaded for S4007 Monte Carlo test')
        sig_lo = max(int(df.index.searchsorted(s_dt, side='left')), int(self.st.warmupBars))
        return df, sig_lo, s_dt, e_dt

    def run(self, write_files: bool = True) -> dict:
        t0 = time.perf_counter()
        df, sig_lo, s_dt, e_dt = self._load()
        sig = self.st.prepare(df)
        cache = S.IndicatorCache(df)
        raw = self.st.simulate_raw(sig, sig_lo=sig_lo, last=len(df) - 1)
        trades = S.trades_to_frame(
            raw, sig.index, cache.H, cache.L,
            float(self.st.pointValue), int(self.st.positionSize), self.st.commission,
        )
        span_years = max((e_dt - s_dt).total_seconds() / (365.25 * 86400.0), 1e-9)
        pnl = trades['pnl'].to_numpy(dtype=float) if len(trades) else np.array([])
        num_runs = int(self.mc_cfg.get('numRuns', 5000))
        seed = int(self.mc_cfg.get('randomSeed', 42))
        init = float(self.st.initCapital)

        boot = simulate_monte_carlo(pnl, init_capital=init, num_runs=num_runs,
                                    seed=seed, span_years=span_years, mode='bootstrap')
        shuf = simulate_monte_carlo(pnl, init_capital=init, num_runs=num_runs,
                                    seed=seed, span_years=span_years, mode='shuffle')
        res = {
            'start': str(s_dt), 'end': str(e_dt), 'trades': int(len(trades)),
            'bootstrap': boot, 'shuffle': shuf,
            'verdict': boot['verdict'],
            'elapsed_sec': round(time.perf_counter() - t0, 3),
        }
        if write_files:
            out_dir = Path(self.mc_cfg.get('outputFolder') or DEFAULT_OUT_DIR)
            res['output_files'] = self._write_outputs(out_dir, res)
            print('\n=== S4007 Monte Carlo Summary ===')
            print(f"Window: {res['start']} .. {res['end']} | Baseline trades: {res['trades']} | Runs: {num_runs}")
            for label, m in (('bootstrap', boot), ('shuffle', shuf)):
                print(f"  {label:9s} P(success)={m['prob_success_pct']:.2f}% "
                      f"P(ruin)={m['prob_ruin_pct']:.2f}% "
                      f"95th_MaxDD={m['p95_max_dd_pct']:.2f}% "
                      f"50th_Final={m['final_equity_pcts'].get(50, 0):,.2f} "
                      f"Verdict={m['verdict']}")
        return res

    def _write_outputs(self, out_dir: Path, res: dict) -> dict:
        out_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime('%Y%m%d_%H%M%S')
        rows = []
        for label in ('bootstrap', 'shuffle'):
            m = res[label]
            rows.extend([
                {'mode': label, 'metric': 'verdict', 'value': m['verdict']},
                {'mode': label, 'metric': 'trades', 'value': m['trades']},
                {'mode': label, 'metric': 'num_runs', 'value': m['num_runs']},
                {'mode': label, 'metric': 'prob_success_pct', 'value': m['prob_success_pct']},
                {'mode': label, 'metric': 'prob_ruin_pct', 'value': m['prob_ruin_pct']},
                {'mode': label, 'metric': 'prob_touch_ruin_pct', 'value': m['prob_touch_ruin_pct']},
                {'mode': label, 'metric': 'p95_max_dd_pct', 'value': m['p95_max_dd_pct']},
            ])
            for p in PERCENTILES:
                rows.append({'mode': label, 'metric': f'final_equity_p{p}', 'value': m['final_equity_pcts'].get(p, 0.0)})
                rows.append({'mode': label, 'metric': f'annual_return_pct_p{p}', 'value': m['annual_return_pcts'].get(p, 0.0)})
                rows.append({'mode': label, 'metric': f'max_dd_pct_p{p}', 'value': m['max_dd_pcts'].get(p, 0.0)})
        p_csv = out_dir / 'S4007_monteCarlo_summary.csv'
        pd.DataFrame(rows).to_csv(p_csv, index=False)

        def _pct_tbl(label, m):
            trs = ''.join(
                f"<tr><td>{p}%</td><td>{m['final_equity_pcts'].get(p,0):,.2f}</td>"
                f"<td>{m['annual_return_pcts'].get(p,0):.2f}%</td>"
                f"<td>{m['max_dd_pcts'].get(p,0):.2f}%</td></tr>"
                for p in PERCENTILES
            )
            return (f"<h3>{label.title()} ({m['num_runs']} runs) — Verdict: {m['verdict']}</h3>"
                    f"<p>P(success): {m['prob_success_pct']:.2f}% | "
                    f"P(ruin, final&lt;=0): {m['prob_ruin_pct']:.2f}% | "
                    f"95th-pct Max DD: <b>{m['p95_max_dd_pct']:.2f}%</b> (threshold &lt;= 20%)</p>"
                    f"<table border='1' cellpadding='4'><tr><th>Percentile</th>"
                    f"<th>Final Equity</th><th>Annual Return</th><th>Max Drawdown</th></tr>{trs}</table>")

        html = '\n'.join([
            '<html><head><meta charset="utf-8"><title>S4007 Monte Carlo</title></head><body>',
            f'<h1>S4007 Monte Carlo — PRD §4 Verdict (Bootstrap): {res["verdict"]}</h1>',
            f'<p>Window: {res["start"]} .. {res["end"]} | Baseline trades: {res["trades"]}</p>',
            _pct_tbl('bootstrap', res['bootstrap']),
            _fan_svg(res['bootstrap']['fan_curves'], 'Bootstrap Equity Fan'),
            _dd_hist_svg(res['bootstrap']['max_dds'], 'Bootstrap Max Drawdown Distribution'),
            _pct_tbl('shuffle', res['shuffle']),
            _fan_svg(res['shuffle']['fan_curves'], 'Shuffle Equity Fan'),
            _dd_hist_svg(res['shuffle']['max_dds'], 'Shuffle Max Drawdown Distribution'),
            '</body></html>',
        ])
        p_html = out_dir / f'S4007_monteCarlo_{ts}.html'
        p_html.write_text(html, encoding='utf-8')
        return {'summary_csv': str(p_csv), 'html': str(p_html)}


def main(argv=None):
    ap = argparse.ArgumentParser(description='S4007 Monte Carlo simulation')
    ap.add_argument('--config', default=None, help='path to S4007 config.yaml')
    args = ap.parse_args(argv)
    mc = S4007MonteCarlo(config_path=args.config)
    mc.run(write_files=True)


if __name__ == '__main__':
    main()
