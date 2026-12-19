"""
S4007_strategy.py
=================
Strategy class strategyS4007 for VS_4000_strategy/VS_4007_20261210_ES
(CME ES futures, 1-minute bars, Kalman-RSI entries).

Design : VS_0001_docs/VS_4007_design.md (FR-4007-2)
Tasks  : VS_0001_docs/TASKS/VS_4007_task.md (T1.1-T1.5)
Config : VS_4000_strategy/VS_4007_20261210_ES/config.yaml, section `Strategy`

Logic (all indicators causal; signal on completed bar t, fill at Open[t+1]):
  Entry families (entryMode)
    K1  Kalman RSI crosses above krsiLow (BUY) / below krsiHigh (SHORT)
    K2  Kalman RSI crosses 50
    K3  Kalman RSI crosses its EMA signal line (with krsiMidCap filter)
    K4  Kalman RSI momentum breakout above krsiHigh (BUY) / below krsiLow (SHORT)
    KM  trigger (krsiTrigger) AND MACD histogram confirm
    KL  trigger AND linear-regression slope confirm (absolute + ATR-normalized)
    KML trigger AND MACD AND slope
    Optional causal volatility & extension regime filter:
    minAtr <= atr15 <= maxAtr, atr15 > volRatioMin * SMA(atr15, volSmaPeriod),
    and |Close - kf_close| <= maxKfDistAtr * atr15.
  Exits
    stop-loss    entry -/+ stopAtrMult * atr15 (same bar allowed, gap fill)
    profit-take  entry +/- profitAtrMult * atr15 (optional, < 4)
    stop beats profit when both are touched in one bar
    max hold     signal bar + nBars -> exit at next Open (nBars <= 60)
    RSI trail    from signal bar + xBars: E1 rsi14 / E2 Kalman RSI /
                 E3 buffered Kalman-RSI peak ratchet (exitRsiBuffer) / E0 none
    reversal     opposite entry signal -> exit + new entry at the same Open
    week close   Friday last bar before the weekly close -> exit at Close
  Session: new entries only when the ENTRY bar is inside
           [weekOpenDay weekOpenTime, weekCloseDay weekCloseTime) ET.

Import-safe: no DB connection and no config access at import time.
"""

from __future__ import annotations

import copy
import math
import os
import re
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

try:  # scipy ships with scikit-learn; used for exact linear recursions
    from scipy.signal import lfilter as _lfilter
except Exception:  # pragma: no cover - fallback path
    _lfilter = None

ROOT = Path(__file__).resolve().parents[3]
STRATEGY_DIR = Path(__file__).resolve().parents[1]
CONFIG_PATH = STRATEGY_DIR / 'config.yaml'
STRATEGY_FOLDER_NAME = STRATEGY_DIR.name

ENTRY_MODES = ('K1', 'K2', 'K3', 'K4', 'KM', 'KL', 'KML')
TRIGGERS = ('K1', 'K2', 'K3', 'K4')
EXIT_MODES = ('E0', 'E1', 'E2', 'E3')
MAX_NBARS = 60
MAX_PROFIT_ATR_MULT = 4.0
DAY_INDEX = {'MON': 0, 'TUE': 1, 'WED': 2, 'THU': 3, 'FRI': 4, 'SAT': 5, 'SUN': 6}
EXIT_REASONS = ('STOP', 'PROFIT', 'NBAR', 'RSI_TRAIL', 'REVERSAL',
                'WEEK_CLOSE', 'END_OF_DATA')

_WEEK_S = 7 * 86400
_MONDAY_EPOCH_S = 4 * 86400        # 1970-01-05 00:00:00 (Monday)
_SESSION_SHIFT_S = 6 * 3600        # Sun 18:00 -> Mon 00:00


# ===========================================================================
# Config helpers
# ===========================================================================
def loadConfig(config_path=None) -> dict:
    """Whole S4007 config.yaml as a dict ({} when missing)."""
    p = Path(config_path) if config_path else CONFIG_PATH
    if not p.exists():
        return {}
    with open(p, 'r', encoding='utf-8') as f:
        return yaml.safe_load(f) or {}


def loadStrategyConfig(config_path=None) -> dict:
    """`Strategy` section of the S4007 config ({} when missing)."""
    return loadConfig(config_path).get('Strategy') or {}


def _as_list(v):
    if v is None:
        return []
    if isinstance(v, (list, tuple)):
        return list(v)
    return [v]


def validateConfig(cfg: dict) -> None:
    """Validate S4007 parameters (design FR-4007-6). Accepts a full config
    (sections) or a flat Strategy dict. Raises ValueError with an actionable
    message on the first group of problems found."""
    errors = []
    sections = cfg if any(isinstance(v, dict) for v in cfg.values()) else {'Strategy': cfg}
    st = sections.get('Strategy') or {}
    bt = sections.get('Backtest Test') or {}
    wf = sections.get('WalkForward Test') or {}
    lt = sections.get('Live Trade') or {}

    def _chk_nbars(name, vals):
        for v in vals:
            if v is None or int(v) != v or int(v) < 1 or int(v) > MAX_NBARS:
                errors.append(f"{name}={v!r}: nBars must be an integer in [1, {MAX_NBARS}]")

    def _chk_profit(name, vals):
        for v in vals:
            if v is None:
                continue
            if not (0 < float(v) < MAX_PROFIT_ATR_MULT):
                errors.append(f"{name}={v!r}: profitAtrMult must be null or in (0, {MAX_PROFIT_ATR_MULT})")

    def _chk_stop(name, vals):
        for v in vals:
            if v is None or float(v) <= 0:
                errors.append(f"{name}={v!r}: stopAtrMult must be > 0")

    def _chk_enum(name, vals, allowed):
        for v in vals:
            if v not in allowed:
                errors.append(f"{name}={v!r}: must be one of {list(allowed)}")

    if st:
        _chk_nbars('Strategy.nBars', [st.get('nBars', 40)])
        _chk_profit('Strategy.profitAtrMult', [st.get('profitAtrMult')])
        _chk_stop('Strategy.stopAtrMult', [st.get('stopAtrMult', 2.0)])
        _chk_enum('Strategy.entryMode', [st.get('entryMode', 'KM')], ENTRY_MODES)
        _chk_enum('Strategy.krsiTrigger', [st.get('krsiTrigger', 'K1')], TRIGGERS)
        _chk_enum('Strategy.exitMode', [st.get('exitMode', 'E2')], EXIT_MODES)
        xb, nb = st.get('xBars', 10), st.get('nBars', 40)
        if xb is not None and nb is not None and int(xb) >= int(nb):
            errors.append(f"Strategy.xBars={xb} must be < nBars={nb}")
        for nonneg in ('minAtr', 'maxAtr', 'volRatioMin', 'lrMinSlopeAtr',
                       'maxKfDistAtr', 'exitRsiBuffer'):
            if nonneg in st and st[nonneg] is not None and float(st[nonneg]) < 0:
                errors.append(f"Strategy.{nonneg}={st[nonneg]!r}: must be >= 0")
        min_a = float(st.get('minAtr') or 0.0)
        max_a = float(st.get('maxAtr') or 0.0)
        if min_a > 0.0 and max_a > 0.0 and max_a < min_a:
            errors.append(f"Strategy.maxAtr={max_a} must be >= minAtr={min_a}")
        for k in ('weekOpenDay', 'weekCloseDay'):
            if k in st and str(st[k])[:3].upper() not in DAY_INDEX:
                errors.append(f"Strategy.{k}={st[k]!r}: use Mon..Sun")
    if bt:
        _chk_nbars('Backtest Test.nBarsGrid', _as_list(bt.get('nBarsGrid')))
        _chk_profit('Backtest Test.profitAtrMultGrid', _as_list(bt.get('profitAtrMultGrid')))
        _chk_stop('Backtest Test.stopAtrMultGrid', _as_list(bt.get('stopAtrMultGrid')))
        _chk_enum('Backtest Test.entryModeGrid', _as_list(bt.get('entryModeGrid')), ENTRY_MODES)
        _chk_enum('Backtest Test.krsiTriggerGrid', _as_list(bt.get('krsiTriggerGrid')), TRIGGERS)
        _chk_enum('Backtest Test.exitModeGrid', _as_list(bt.get('exitModeGrid')), EXIT_MODES)
        nb_max = max([int(v) for v in _as_list(bt.get('nBarsGrid')) if v is not None] or [MAX_NBARS])
        for xb in _as_list(bt.get('xBarsGrid')):
            if int(xb) >= nb_max:
                errors.append(f"Backtest Test.xBarsGrid value {xb} must be < max nBars {nb_max}")
    if wf:
        od, sd = int(wf.get('oosDays', 1)), int(wf.get('oosStepDays', 1))
        if sd < od:
            errors.append(f"WalkForward Test.oosStepDays={sd} must be >= oosDays={od}")
        for key in ('param1', 'param2'):
            p = wf.get(key) or {}
            name, grid = p.get('name'), _as_list(p.get('grid'))
            if name == 'nBars':
                _chk_nbars(f'WalkForward Test.{key}.grid', grid)
            elif name == 'profitAtrMult':
                _chk_profit(f'WalkForward Test.{key}.grid', grid)
            elif name == 'stopAtrMult':
                _chk_stop(f'WalkForward Test.{key}.grid', grid)
    if lt:
        lb = lt.get('lookbackBars', 3000)
        if lb is None or int(lb) < 1000:
            errors.append(f"Live Trade.lookbackBars={lb!r}: must be >= 1000")
        t_out = lt.get('orderTimeoutSec', 300)
        if t_out is None or float(t_out) <= 0:
            errors.append(f"Live Trade.orderTimeoutSec={t_out!r}: must be > 0")
        for pos_key in ('tickSize', 'pointValue', 'positionSize'):
            if pos_key in lt:
                v = lt.get(pos_key)
                if v is None or float(v) <= 0:
                    errors.append(f"Live Trade.{pos_key}={v!r}: must be > 0")
        fcode = str(lt.get('futuContractCode') or '').strip().upper()
        if not re.match(r'^[A-Z]+\.[A-Z0-9_./-]+$', fcode):
            errors.append(
                f"Live Trade.futuContractCode={lt.get('futuContractCode')!r}: "
                "must be an exact full Futu code such as US.ES2703")
        if not str(lt.get('rfModelPath') or '').strip():
            errors.append("Live Trade.rfModelPath: must be a non-empty path")
        pmode = str(lt.get('futuPaperEntryMode', 'strict')).strip().lower()
        if pmode not in ('strict', 'day_emulated'):
            errors.append(
                f"Live Trade.futuPaperEntryMode={pmode!r}: must be 'strict' or 'day_emulated'")
        if bool(lt.get('liveTrade', False)) and pmode == 'day_emulated':
            errors.append(
                "Live Trade.futuPaperEntryMode='day_emulated' is only permitted "
                "when liveTrade=false (SIMULATE); REAL requires native STOP+GTC")
    if errors:
        raise ValueError("S4007 config invalid:\n  - " + "\n  - ".join(errors))


# ===========================================================================
# MariaDB helpers (lazy imports; credentials only from VS_0002_config/.env)
# ===========================================================================
def _load_db_env():
    from dotenv import load_dotenv
    for p in (ROOT / 'VS_0002_config' / '.env', Path.cwd() / 'VS_0002_config' / '.env'):
        if p.exists():
            load_dotenv(dotenv_path=p, override=False)
            return str(p)
    return None


def _db_connect():
    import mysql.connector
    _load_db_env()
    return mysql.connector.connect(
        host=os.getenv('DB_HOST', 'localhost'),
        port=int(os.getenv('DB_PORT', '3306')),
        user=os.getenv('DB_USER', 'ibUser1'),
        password=os.getenv('DB_PASSWORD', ''),
        database=os.getenv('DB_NAME', 'IBTradingDb'),
    )


def get_db_range(ticker='ES', table='ticker1Min'):
    """(min datetime1, max datetime1) for a ticker as strings."""
    conn = _db_connect()
    try:
        cur = conn.cursor()
        cur.execute(f"SELECT MIN(datetime1), MAX(datetime1) FROM {table} WHERE ticker = %s",
                    (ticker,))
        lo, hi = cur.fetchone()
        return str(lo), str(hi)
    finally:
        conn.close()


def load_data_from_db(ticker='ES', start_date=None, end_date=None,
                      table='ticker1Min') -> pd.DataFrame:
    """OHLCV bars (ET-naive DatetimeIndex, float Open/High/Low/Close/Volume)."""
    conn = _db_connect()
    try:
        cur = conn.cursor()
        sql = (f"SELECT datetime1, open, high, low, close, volume FROM {table} "
               "WHERE ticker = %s")
        args = [ticker]
        if start_date:
            sql += " AND datetime1 >= %s"
            args.append(str(start_date))
        if end_date:
            sql += " AND datetime1 <= %s"
            args.append(str(end_date))
        sql += " ORDER BY datetime1"
        cur.execute(sql, args)
        rows = cur.fetchall()
    finally:
        conn.close()
    df = pd.DataFrame(rows, columns=['datetime1', 'Open', 'High', 'Low', 'Close', 'Volume'])
    df['datetime1'] = pd.to_datetime(df['datetime1'])
    df = df.set_index('datetime1')
    df = df[~df.index.duplicated(keep='first')]
    for c in ['Open', 'High', 'Low', 'Close', 'Volume']:
        df[c] = df[c].astype(float)
    return df


def trading_days(index: pd.DatetimeIndex) -> list:
    """Sorted unique ET calendar dates (PRD FR-1 trading-day definition)."""
    return sorted(set(pd.DatetimeIndex(index).normalize()))


# ===========================================================================
# Indicators (causal, prefix-invariant)
# ===========================================================================
def _linear_recursion(x, a, y0):
    """y[i] = a*y[i-1] + (1-a)*x[i] with y[-1]=y0 (exact, sequential)."""
    x = np.asarray(x, dtype=float)
    if len(x) == 0:
        return x.copy()
    if _lfilter is not None:
        y, _ = _lfilter([1.0 - a], [1.0, -a], x, zi=[a * y0])
        return y
    y = np.empty_like(x)
    prev = y0
    for i, v in enumerate(x):
        prev = a * prev + (1.0 - a) * v
        y[i] = prev
    return y


def kalman_filter(close, q: float, r: float, p0: float = 1.0) -> np.ndarray:
    """Causal local-level Kalman filter (forward pass only, no smoother).
    Predict P=P+Q; update K=P/(P+R), x=x+K(c-x), P=(1-K)P; x0=c[0]."""
    c = np.asarray(close, dtype=float)
    n = len(c)
    out = np.full(n, np.nan)
    if n == 0:
        return out
    gains = []
    P = float(p0)
    for _ in range(1, n):
        P = P + q
        K = P / (P + r)
        P = (1.0 - K) * P
        gains.append(K)
        if len(gains) > 1 and abs(gains[-1] - gains[-2]) < 1e-15:
            break
    x = c[0]
    out[0] = x
    m = len(gains)
    for t in range(1, m + 1):
        x = x + gains[t - 1] * (c[t] - x)
        out[t] = x
    if m + 1 < n:
        K = gains[-1]
        out[m + 1:] = _linear_recursion(c[m + 1:], 1.0 - K, x)
    return out


def _wilder_smooth(v: np.ndarray, period: int) -> np.ndarray:
    v = np.asarray(v, dtype=float)
    n = len(v)
    out = np.full(n, np.nan)
    if n < period:
        return out
    seed = float(np.mean(v[:period]))
    out[period - 1] = seed
    if n > period:
        a = (period - 1.0) / period
        out[period:] = _linear_recursion(v[period:], a, seed)
    return out


def wilder_rsi(src, period: int = 14) -> np.ndarray:
    s = np.asarray(src, dtype=float)
    n = len(s)
    out = np.full(n, np.nan)
    valid = np.flatnonzero(~np.isnan(s))
    if len(valid) == 0:
        return out
    f = int(valid[0])
    d = np.diff(s[f:])
    if len(d) < period:
        return out
    g = np.where(d > 0, d, 0.0)
    lo = np.where(d < 0, -d, 0.0)
    ag = _wilder_smooth(g, period)
    al = _wilder_smooth(lo, period)
    with np.errstate(divide='ignore', invalid='ignore'):
        rsi = 100.0 - 100.0 / (1.0 + ag / al)
    rsi = np.where((al == 0) & (ag > 0), 100.0, rsi)
    rsi = np.where((al == 0) & (ag == 0), 50.0, rsi)
    rsi = np.where(np.isnan(ag), np.nan, rsi)
    out[f + 1:] = rsi
    return out


def wilder_atr(high, low, close, period: int = 15, mode: str = 'wilder') -> np.ndarray:
    h = np.asarray(high, dtype=float)
    lo = np.asarray(low, dtype=float)
    c = np.asarray(close, dtype=float)
    n = len(c)
    if n == 0:
        return np.full(0, np.nan)
    pc = np.concatenate([[np.nan], c[:-1]])
    tr = np.nanmax(np.vstack([h - lo, np.abs(h - pc), np.abs(lo - pc)]), axis=0)
    if mode == 'sma':
        return pd.Series(tr).rolling(period).mean().to_numpy()
    return _wilder_smooth(tr, period)


def ema(x, span: int) -> np.ndarray:
    x = np.asarray(x, dtype=float)
    if len(x) == 0 or span <= 0:
        return np.full(len(x), np.nan)
    a = 1.0 - 2.0 / (span + 1.0)
    return _linear_recursion(x, a, x[0])


def macd(close, fast=12, slow=26, signal=9):
    m = ema(close, fast) - ema(close, slow)
    s = ema(m, signal)
    return m, s, m - s


def lin_reg_slope(y, period: int) -> np.ndarray:
    """Least-squares slope (points/bar) of the last `period` values."""
    y = np.asarray(y, dtype=float)
    n = len(y)
    out = np.full(n, np.nan)
    if n < period or period < 2:
        return out
    t = np.arange(period, dtype=float)
    st, stt = t.sum(), (t * t).sum()
    denom = period * stt - st * st
    sty = np.convolve(y, t[::-1], mode='full')[period - 1:n]
    sy = np.convolve(y, np.ones(period), mode='full')[period - 1:n]
    out[period - 1:] = (period * sty - st * sy) / denom
    return out


def minute_of_week(index: pd.DatetimeIndex) -> np.ndarray:
    idx = pd.DatetimeIndex(index)
    return (idx.dayofweek.to_numpy() * 1440 + idx.hour.to_numpy() * 60
            + idx.minute.to_numpy()).astype(np.int64)


def week_last_flags(index: pd.DatetimeIndex, close_day: str = 'Fri',
                    close_time: str = '17:00') -> np.ndarray:
    """Causal week-close bar flag: True on the final 1-minute bar immediately
    preceding the weekly close (e.g. Friday 16:59 ET before Friday 17:00 ET).
    Depends only on each bar's own timestamp (never peeks at index[t+1])."""
    if len(index) == 0:
        return np.zeros(0, dtype=bool)
    mow = minute_of_week(index)
    c_mow = DAY_INDEX[str(close_day)[:3].upper()] * 1440 + _parse_hhmm(close_time)
    return mow == (c_mow - 1)


def _parse_hhmm(v) -> int:
    hh, mm = str(v).split(':')[:2]
    return int(hh) * 60 + int(mm)


def entry_window_mask(index: pd.DatetimeIndex, open_day='Mon', open_time='18:00',
                      close_day='Fri', close_time='17:00', no_entry_min=0) -> np.ndarray:
    """True where a bar may be an ENTRY bar (design FR-4007-2.7)."""
    mow = minute_of_week(index)
    o = DAY_INDEX[str(open_day)[:3].upper()] * 1440 + _parse_hhmm(open_time)
    c = DAY_INDEX[str(close_day)[:3].upper()] * 1440 + _parse_hhmm(close_time) - int(no_entry_min or 0)
    if o <= c:
        return (mow >= o) & (mow < c)
    return (mow >= o) | (mow < c)


# ===========================================================================
# Indicator cache (parameter-keyed, computed once per data set)
# ===========================================================================
class IndicatorCache:
    """Caches parameter-keyed indicator arrays for one OHLCV DataFrame."""

    def __init__(self, df: pd.DataFrame):
        self.index = pd.DatetimeIndex(df.index)
        self.O = df['Open'].to_numpy(dtype=float)
        self.H = df['High'].to_numpy(dtype=float)
        self.L = df['Low'].to_numpy(dtype=float)
        self.C = df['Close'].to_numpy(dtype=float)
        self.n = len(self.C)
        self._c = {}

    def _get(self, key, fn):
        if key not in self._c:
            self._c[key] = fn()
        return self._c[key]

    def kf(self, q, r):
        return self._get(('kf', float(q), float(r)), lambda: kalman_filter(self.C, q, r))

    def krsi(self, period, q, r):
        return self._get(('krsi', int(period), float(q), float(r)),
                         lambda: wilder_rsi(self.kf(q, r), int(period)))

    def krsi_sig(self, period, q, r, sig):
        return self._get(('krsi_sig', int(period), float(q), float(r), int(sig)),
                         lambda: _ema_valid(self.krsi(period, q, r), int(sig)))

    def rsi(self, period):
        return self._get(('rsi', int(period)), lambda: wilder_rsi(self.C, int(period)))

    def macd_hist(self, fast, slow, sig):
        return self._get(('macd', int(fast), int(slow), int(sig)),
                         lambda: macd(self.C, int(fast), int(slow), int(sig))[2])

    def lr_slope(self, period):
        return self._get(('lr', int(period)), lambda: lin_reg_slope(self.C, int(period)))

    def atr(self, period, mode='wilder'):
        return self._get(('atr', int(period), mode),
                         lambda: wilder_atr(self.H, self.L, self.C, int(period), mode))

    def atr_sma(self, atr_period, atr_mode, sma_period):
        sp = int(sma_period or 0)
        if sp <= 0:
            return None
        return self._get(
            ('atr_sma', int(atr_period), atr_mode, sp),
            lambda: pd.Series(self.atr(atr_period, atr_mode)).rolling(
                sp, min_periods=min(sp, 50)
            ).mean().to_numpy(),
        )

    def week_last(self):
        return self._get(('week_last',), lambda: week_last_flags(self.index))

    def entry_window(self, od, ot, cd, ct, ne):
        return self._get(('win', od, ot, cd, ct, int(ne or 0)),
                         lambda: entry_window_mask(self.index, od, ot, cd, ct, ne))


def _ema_valid(x, span):
    """EMA starting at the first non-NaN value (NaN before)."""
    x = np.asarray(x, dtype=float)
    out = np.full(len(x), np.nan)
    if span <= 0:
        return out
    v = np.flatnonzero(~np.isnan(x))
    if len(v) == 0:
        return out
    f = int(v[0])
    out[f:] = ema(x[f:], span)
    return out


# ===========================================================================
# Signals and simulation engine (pure functions, shared by all modes)
# ===========================================================================
def _cross_above(a, level):
    prev = np.concatenate([[np.nan], a[:-1]])
    lv = level if np.isscalar(level) else level
    lvp = level if np.isscalar(level) else np.concatenate([[np.nan], level[:-1]])
    return (prev < lvp) & (a >= lv)


def _cross_below(a, level):
    prev = np.concatenate([[np.nan], a[:-1]])
    lvp = level if np.isscalar(level) else np.concatenate([[np.nan], level[:-1]])
    return (prev > lvp) & (a <= level)


def build_raw_signals(cache: IndicatorCache, p: dict):
    """Raw buy00/short00 on the signal bar t (before session/warm-up masks)."""
    kr = cache.krsi(p['krsiPeriod'], p['kfQ'], p['kfR'])
    mode = p['entryMode']
    trig = mode if mode in TRIGGERS else p['krsiTrigger']
    if trig == 'K1':
        b = _cross_above(kr, float(p['krsiLow']))
        s = _cross_below(kr, float(p['krsiHigh']))
    elif trig == 'K2':
        b = _cross_above(kr, 50.0)
        s = _cross_below(kr, 50.0)
    elif trig == 'K4':
        b = _cross_above(kr, float(p['krsiHigh']))
        s = _cross_below(kr, float(p['krsiLow']))
    else:  # K3
        sp = int(p.get('krsiSignalPeriod') or 0)
        if sp <= 0:
            b = np.zeros(cache.n, dtype=bool)
            s = np.zeros(cache.n, dtype=bool)
        else:
            sig = cache.krsi_sig(p['krsiPeriod'], p['kfQ'], p['kfR'], sp)
            cap = float(p.get('krsiMidCap', 50))
            b = _cross_above(kr, sig) & (kr < cap)
            s = _cross_below(kr, sig) & (kr > 100.0 - cap)
    atr_arr = None
    if mode in ('KM', 'KML'):
        h = cache.macd_hist(p['macdFast'], p['macdSlow'], p['macdSignal'])
        b = b & (h > 0)
        s = s & (h < 0)
    if mode in ('KL', 'KML'):
        sl = cache.lr_slope(p['lrPeriod'])
        th_abs = float(p.get('lrMinSlope') or 0.0)
        th_atr = float(p.get('lrMinSlopeAtr') or 0.0)
        if th_atr > 0.0:
            atr_arr = cache.atr(p['atrPeriod'], p['atrMode'])
            th = np.maximum(th_abs, th_atr * atr_arr)
        else:
            th = th_abs
        b = b & (sl > th)
        s = s & (sl < -th)
    min_atr = float(p.get('minAtr') or 0.0)
    max_atr = float(p.get('maxAtr') or 0.0)
    max_kfd = float(p.get('maxKfDistAtr') or 0.0)
    vol_ratio = float(p.get('volRatioMin') or 0.0)
    vol_sma_p = int(p.get('volSmaPeriod') or 0)
    if (min_atr > 0.0 or max_atr > 0.0 or max_kfd > 0.0
            or (vol_ratio > 0.0 and vol_sma_p > 0)):
        if atr_arr is None:
            atr_arr = cache.atr(p['atrPeriod'], p['atrMode'])
        if min_atr > 0.0:
            v_ok = atr_arr >= min_atr
            b = b & v_ok
            s = s & v_ok
        if max_atr > 0.0:
            hi_ok = atr_arr <= max_atr
            b = b & hi_ok
            s = s & hi_ok
        if vol_ratio > 0.0 and vol_sma_p > 0:
            asma = cache.atr_sma(p['atrPeriod'], p['atrMode'], vol_sma_p)
            if asma is not None:
                vr_ok = atr_arr > (vol_ratio * asma)
                b = b & vr_ok
                s = s & vr_ok
        if max_kfd > 0.0:
            kf = cache.kf(p['kfQ'], p['kfR'])
            kfd_ok = np.abs(cache.C - kf) <= (max_kfd * atr_arr)
            b = b & kfd_ok
            s = s & kfd_ok
    both = b & s
    return b & ~both, s & ~both


def build_signals(cache: IndicatorCache, p: dict):
    """(buy, short) on the signal bar t, masked causally using bar t's own
    timestamp + 1 minute (never peeking at index[t+1]) and t >= warmupBars."""
    b, s = build_raw_signals(cache, p)
    ok = entry_window_mask(
        cache.index + pd.Timedelta(minutes=1),
        p['weekOpenDay'], p['weekOpenTime'], p['weekCloseDay'],
        p['weekCloseTime'], p.get('noEntryMinutesBeforeWeekClose', 0),
    )
    ok[:int(p.get('warmupBars', 0))] = False
    return b & ok, s & ok


def exit_oscillator(cache: IndicatorCache, p: dict):
    if p['exitMode'] == 'E1':
        return cache.rsi(int(p.get('exitRsiPeriod', 14)))
    if p['exitMode'] in ('E2', 'E3'):
        return cache.krsi(p['krsiPeriod'], p['kfQ'], p['kfR'])
    return None


def simulate_core(O, H, L, C, atr, buy, short, osc, week_last, *, n_bars, x_bars,
                  stop_mult, profit_mult, exit_mode, rsi_buffer=0.0,
                  flatten_week=True, sig_lo=0, last=None, veto=None,
                  simulate_stop_profit=True):
    """Event-driven trade engine (design FR-4007-2.3..2.6, FR-4007-7).

    buy/short : bool arrays on the SIGNAL bar (entry at s+1 Open).
    sig_lo    : first signal bar allowed to open a position.
    last      : last bar index of the data window (inclusive); open trades
                are closed at Close[last] with END_OF_DATA.
    veto      : optional bool array; True vetoes an entry signal at that bar.
    simulate_stop_profit : when False (live mode), OHLC stop/profit crossings
                do not close the trade or consume later NBAR/RSI_TRAIL exits.
    Returns a list of tuples
      (signal_bar, entry_bar, exit_bar, direction, entry_px, exit_px,
       stop, target, atr15, reason)
    """
    n = len(C)
    if last is None:
        last = n - 1
    if last <= 0:
        return []
    sig = buy | short
    if veto is not None:
        sig = sig & ~veto
    sig_idx = np.flatnonzero(sig[:last])          # s <= last-1 so s+1 <= last
    sig_idx = sig_idx[sig_idx >= sig_lo]
    buy_l = buy if veto is None else (buy & ~veto)
    short_l = short if veto is None else (short & ~veto)
    use_osc = exit_mode in ('E1', 'E2', 'E3') and osc is not None
    buf = float(rsi_buffer or 0.0) if exit_mode == 'E3' else 0.0
    trades = []
    next_free = sig_lo
    pending = None
    ns = len(sig_idx)
    while True:
        if pending is not None:
            s, d = pending
            pending = None
        else:
            j = int(np.searchsorted(sig_idx, next_free))
            if j >= ns:
                break
            s = int(sig_idx[j])
            d = 1 if buy_l[s] else -1
        F = s + 1
        if F > last:
            break
        a = atr[s]
        if not (a == a):          # NaN ATR -> cannot price the stop
            next_free = s + 1
            continue
        entry = O[F]
        stop = entry - d * stop_mult * a
        target = (entry + d * profit_mult * a) if profit_mult else None
        ref = osc[s] if use_osc else math.nan
        lim_n = s + n_bars
        lim_x = s + x_bars
        k = F
        while True:
            if simulate_stop_profit:
                if d == 1:
                    if L[k] <= stop:
                        px, X, reason = min(stop, O[k]), k, 'STOP'
                        break
                    if target is not None and H[k] >= target:
                        px, X, reason = max(target, O[k]), k, 'PROFIT'
                        break
                else:
                    if H[k] >= stop:
                        px, X, reason = max(stop, O[k]), k, 'STOP'
                        break
                    if target is not None and L[k] <= target:
                        px, X, reason = min(target, O[k]), k, 'PROFIT'
                        break
            if flatten_week and week_last[k]:
                px, X, reason = C[k], k, 'WEEK_CLOSE'
                break
            if k >= last:
                px, X, reason = C[k], k, 'END_OF_DATA'
                break
            reason = None
            if k >= lim_n:
                reason = 'NBAR'
            elif use_osc and k >= lim_x:
                cur = osc[k]
                if cur == cur:
                    if d == 1:
                        if cur > ref:
                            ref = cur
                        elif cur <= ref - buf:
                            reason = 'RSI_TRAIL'
                    else:
                        if cur < ref:
                            ref = cur
                        elif cur >= ref + buf:
                            reason = 'RSI_TRAIL'
            opp = short_l[k] if d == 1 else buy_l[k]
            if reason is not None or opp:
                px, X = O[k + 1], k + 1
                if reason is None:
                    reason = 'REVERSAL'
                if opp:
                    pending = (k, -d)
                break
            k += 1
        trades.append((s, F, X, d, entry, px, stop, target, a, reason))
        if reason == 'END_OF_DATA':
            break
        if reason in ('STOP', 'PROFIT'):
            next_free = X
        else:
            next_free = X if reason != 'WEEK_CLOSE' else X + 1
    return trades


def trade_pnl(tr, point_value, contracts, commission):
    return tr[3] * (tr[5] - tr[4]) * point_value * contracts - commission


def equity_from_trades(C, trades, lo, hi, init_capital, point_value, contracts,
                       commission) -> np.ndarray:
    """Bar-level mark-to-market equity for bars lo..hi (inclusive)."""
    m = point_value * contracts
    d = np.zeros(hi - lo + 1)
    for tr in trades:
        _, F, X, dr, entry, px = tr[:6]
        if F < lo or X > hi:
            continue
        if X == F:
            d[F - lo] += dr * (px - entry) * m - commission
            continue
        d[F - lo] += dr * (C[F] - entry) * m
        if X - 1 > F:
            d[F + 1 - lo:X - lo] += dr * (C[F + 1:X] - C[F:X - 1]) * m
        d[X - lo] += dr * (px - C[X - 1]) * m - commission
    return init_capital + np.cumsum(d)


def sharpe_from_equity(eq: np.ndarray, index: pd.DatetimeIndex, rf_annual=0.03) -> float:
    """PRD section 4 Sharpe: simple per-bar returns of bar-level equity,
    bars/year from wall-clock span (365.25 days), excess over rf_annual.
    If equity ever drops <= 0 (insolvent curve), normalize per-bar P&L changes
    by initial capital so post-ruin losses never invert to positive returns."""
    vals = np.asarray(eq, dtype=float)
    if len(vals) < 3:
        return 0.0
    if np.all(vals > 0):
        rets = np.diff(vals) / vals[:-1]
    else:
        rets = np.diff(vals) / max(float(vals[0]), 1.0)
    if len(rets) < 2 or np.std(rets, ddof=1) <= 0:
        return 0.0
    years = max((index[-1] - index[0]).total_seconds() / (365.25 * 86400.0), 1e-9)
    bpy = len(rets) / years
    ex = rets - rf_annual / bpy
    sd = ex.std(ddof=1)
    if sd <= 0:
        return 0.0
    return float(ex.mean() / sd * np.sqrt(bpy))


def max_drawdown_pct(eq) -> float:
    vals = np.asarray(eq, dtype=float)
    if len(vals) == 0:
        return 0.0
    peak = np.maximum.accumulate(vals)
    with np.errstate(invalid='ignore', divide='ignore'):
        dd = (peak - vals) / np.where(peak > 0, peak, np.nan)
    return float(np.nanmax(dd) * 100.0) if np.isfinite(dd).any() else 0.0


def quick_metrics(trades, C, index, lo, hi, init_capital, point_value, contracts,
                  commission, rf_annual, n_days=None) -> dict:
    """Fast metrics used by grid searches: trades, wins, win_rate, net,
    net_pct, sharpe, max_dd, trades_per_day."""
    pnl = [trade_pnl(t, point_value, contracts, commission) for t in trades]
    nt = len(pnl)
    wins = sum(1 for v in pnl if v > 0)
    net = float(sum(pnl))
    eq = equity_from_trades(C, trades, lo, hi, init_capital, point_value, contracts, commission)
    sh = sharpe_from_equity(eq, index[lo:hi + 1], rf_annual) if nt else 0.0
    if n_days is None:
        n_days = len(trading_days(index[lo:hi + 1]))
    return {
        'trades': nt, 'wins': wins,
        'win_rate': wins / nt * 100.0 if nt else 0.0,
        'net': net, 'net_pct': net / init_capital * 100.0,
        'sharpe': sh, 'max_dd': max_drawdown_pct(eq),
        'trades_per_day': nt / n_days if n_days else 0.0,
    }


TRADE_COLUMNS = ['signal_bar', 'entry_bar', 'exit_bar', 'signal_time', 'entry_time',
                 'exit_time', 'direction', 'entry_price', 'exit_price', 'stop', 'target',
                 'atr15', 'bars_held', 'pnl', 'cum_pnl', 'mae', 'mfe', 'exit_reason']


def trades_to_frame(trades, index, H, L, point_value, contracts, commission) -> pd.DataFrame:
    rows = []
    cum = 0.0
    for (s, F, X, d, entry, px, stop, target, a, reason) in trades:
        pnl = d * (px - entry) * point_value * contracts - commission
        cum += pnl
        hi = float(np.max(H[F:X + 1]))
        lo = float(np.min(L[F:X + 1]))
        if d == 1:
            mae, mfe = (lo - entry) * point_value, (hi - entry) * point_value
        else:
            mae, mfe = (entry - hi) * point_value, (entry - lo) * point_value
        rows.append({
            'signal_bar': s, 'entry_bar': F, 'exit_bar': X,
            'signal_time': index[s], 'entry_time': index[F], 'exit_time': index[X],
            'direction': 'LONG' if d == 1 else 'SHORT',
            'entry_price': entry, 'exit_price': px, 'stop': stop,
            'target': target if target is not None else np.nan, 'atr15': a,
            'bars_held': X - F, 'pnl': pnl, 'cum_pnl': cum, 'mae': mae, 'mfe': mfe,
            'exit_reason': reason,
        })
    return pd.DataFrame(rows, columns=TRADE_COLUMNS)


def equity_chart_svg(eq: pd.Series, width=900, height=260, title='Equity') -> str:
    """Small dependency-free SVG line chart of an equity series."""
    if eq is None or len(eq) < 2:
        return '<p>(no equity data)</p>'
    vals = np.asarray(eq, dtype=float)
    step = max(1, len(vals) // 2000)
    v = vals[::step]
    lo, hi = float(np.min(v)), float(np.max(v))
    span = hi - lo if hi > lo else 1.0
    pad = 30
    xs = np.linspace(pad, width - 10, len(v))
    ys = height - pad - (v - lo) / span * (height - 2 * pad)
    pts = ' '.join(f'{x:.1f},{y:.1f}' for x, y in zip(xs, ys))
    i0, i1 = eq.index[0], eq.index[-1]
    return (f'<svg width="{width}" height="{height}" xmlns="http://www.w3.org/2000/svg" '
            f'style="background:#fff;border:1px solid #ccc">'
            f'<text x="{pad}" y="16" font-size="12">{title}: {lo:,.0f} .. {hi:,.0f}</text>'
            f'<polyline fill="none" stroke="#1f77b4" stroke-width="1" points="{pts}"/>'
            f'<text x="{pad}" y="{height - 8}" font-size="10">{i0}</text>'
            f'<text x="{width - 160}" y="{height - 8}" font-size="10">{i1}</text></svg>')


# ===========================================================================
# Strategy class
# ===========================================================================
class strategyS4007:
    """ES 1-minute Kalman-RSI strategy (design FR-4007-2).

    Typical use:
        st = strategyS4007(); st.applyStrategyConfig(loadStrategyConfig())
        sig = st.prepare(df)
        trades, equity = st.simulate(sig)
        stats = st.computeStats(trades, equity)
    """

    # config key -> default (attribute names equal the config keys)
    DEFAULTS = {
        'symbolName': 'ES', 'tickerType': 'FU', 'futureExchange': 'CME',
        'timeFrame': '1min', 'tableName': 'ticker1Min',
        'initCapital': 40000.0, 'commissionPerTrade': 14.50, 'commissionType': 1,
        'positionSize': 1, 'pointValue': 50.0, 'tickSize': 0.25,
        'riskFreeAnnual': 0.03, 'entryPriceMode': 'market',
        'atrMode': 'wilder', 'atrPeriod': 15, 'warmupBars': 500, 'warmupDays': 10,
        'entryMode': 'KM', 'krsiTrigger': 'K1', 'krsiPeriod': 14,
        'kfQ': 0.05, 'kfR': 1.0, 'krsiLow': 30, 'krsiHigh': 70,
        'krsiSignalPeriod': 5, 'krsiMidCap': 50,
        'macdFast': 12, 'macdSlow': 26, 'macdSignal': 9,
        'lrPeriod': 20, 'lrMinSlope': 0.0, 'lrMinSlopeAtr': 0.0,
        'minAtr': 0.0, 'maxAtr': 0.0, 'maxKfDistAtr': 0.0,
        'volSmaPeriod': 200, 'volRatioMin': 0.0,
        'exitMode': 'E2', 'exitRsiPeriod': 14, 'exitRsiBuffer': 10.0,
        'xBars': 10, 'nBars': 40,
        'stopAtrMult': 2.0, 'profitAtrMult': None,
        'weekOpenDay': 'Mon', 'weekOpenTime': '18:00',
        'weekCloseDay': 'Fri', 'weekCloseTime': '17:00',
        'flattenAtWeekClose': True, 'noEntryMinutesBeforeWeekClose': 0,
        'startDate': '', 'endDate': '',
    }

    def __init__(self, symbolName=None, startDate=None, endDate=None, timeFrame=None,
                 positionSize=None, **params):
        for k, v in self.DEFAULTS.items():
            setattr(self, k, copy.deepcopy(v))
        for k, v in (('symbolName', symbolName), ('startDate', startDate),
                     ('endDate', endDate), ('timeFrame', timeFrame),
                     ('positionSize', positionSize)):
            if v is not None:
                setattr(self, k, v)
        self.setParams(**params)
        self._cache = None
        self._snapshot = None

    # ---- parameters -----------------------------------------------------
    def applyStrategyConfig(self, cfg: dict):
        cfg = dict(cfg or {})
        validateConfig({'Strategy': cfg}) if cfg else None
        for k, v in cfg.items():
            if k in self.DEFAULTS:
                setattr(self, k, v)
        return self

    def setParams(self, **params):
        for k, v in params.items():
            if k not in self.DEFAULTS:
                raise KeyError(f"unknown S4007 parameter {k!r}")
            setattr(self, k, v)
        return self

    def params(self) -> dict:
        return {k: getattr(self, k) for k in self.DEFAULTS}

    def snapshotParams(self):
        self._snapshot = copy.deepcopy(self.params())
        return self._snapshot

    def restoreParams(self, snap=None):
        snap = snap if snap is not None else self._snapshot
        if snap:
            for k, v in snap.items():
                setattr(self, k, v)

    @property
    def commission(self) -> float:
        c = float(self.commissionPerTrade)
        return c * int(self.positionSize) if int(self.commissionType) == 2 else c

    # ---- data / indicators ---------------------------------------------
    def cache_for(self, df: pd.DataFrame) -> IndicatorCache:
        if self._cache is None or self._cache.n != len(df) or not (
                len(df) == 0 or (self._cache.index[0] == df.index[0]
                                 and self._cache.index[-1] == df.index[-1])):
            self._cache = IndicatorCache(df)
        return self._cache

    def prepare(self, df: pd.DataFrame) -> pd.DataFrame:
        """Indicators + buy00/short00 (signal bar) + buySig/shortSig (entry bar)."""
        p = self.params()
        cache = self.cache_for(df)
        buy, short = build_signals(cache, p)
        out = df[['Open', 'High', 'Low', 'Close', 'Volume']].copy()
        out['kf_close'] = cache.kf(p['kfQ'], p['kfR'])
        out['krsi'] = cache.krsi(p['krsiPeriod'], p['kfQ'], p['kfR'])
        if int(p.get('krsiSignalPeriod') or 0) > 0:
            out['krsi_sig'] = cache.krsi_sig(p['krsiPeriod'], p['kfQ'], p['kfR'],
                                             p['krsiSignalPeriod'])
        out['rsi14'] = cache.rsi(int(p['exitRsiPeriod']))
        out['macd_hist'] = cache.macd_hist(p['macdFast'], p['macdSlow'], p['macdSignal'])
        out['lr_slope'] = cache.lr_slope(p['lrPeriod'])
        out['atr15'] = cache.atr(p['atrPeriod'], p['atrMode'])
        out['weekLast'] = cache.week_last()
        out['buy00'] = buy
        out['short00'] = short
        out['buySig'] = np.concatenate([[False], buy[:-1]]) if len(buy) else buy
        out['shortSig'] = np.concatenate([[False], short[:-1]]) if len(short) else short
        return out

    # ---- engine ----------------------------------------------------------
    def simulate_raw(self, sig: pd.DataFrame, sig_lo=0, last=None, veto=None,
                     simulate_stop_profit=True, **overrides):
        p = self.params()
        p.update(overrides)
        cache = self.cache_for(sig)
        osc = exit_oscillator(cache, p)
        return simulate_core(
            cache.O, cache.H, cache.L, cache.C, sig['atr15'].to_numpy(),
            sig['buy00'].to_numpy(dtype=bool), sig['short00'].to_numpy(dtype=bool),
            osc, sig['weekLast'].to_numpy(dtype=bool),
            n_bars=int(p['nBars']), x_bars=int(p['xBars']),
            stop_mult=float(p['stopAtrMult']),
            profit_mult=(float(p['profitAtrMult']) if p['profitAtrMult'] else None),
            exit_mode=p['exitMode'], rsi_buffer=float(p.get('exitRsiBuffer') or 0.0),
            flatten_week=bool(p['flattenAtWeekClose']),
            sig_lo=sig_lo, last=last, veto=veto,
            simulate_stop_profit=bool(simulate_stop_profit))

    def simulate(self, sig: pd.DataFrame = None, df: pd.DataFrame = None, veto=None,
                 simulate_stop_profit=True, **overrides):
        """Run the engine; returns (trades DataFrame, equity Series)."""
        if sig is None:
            sig = self.prepare(df)
        raw = self.simulate_raw(
            sig, veto=veto, simulate_stop_profit=simulate_stop_profit, **overrides)
        cache = self.cache_for(sig)
        trades = trades_to_frame(raw, sig.index, cache.H, cache.L, float(self.pointValue),
                                 int(self.positionSize), self.commission)
        eq = equity_from_trades(cache.C, raw, 0, len(sig) - 1, float(self.initCapital),
                                float(self.pointValue), int(self.positionSize),
                                self.commission) if len(sig) else np.array([])
        return trades, pd.Series(eq, index=sig.index, name='equity')

    def signals(self, sig: pd.DataFrame, trades: pd.DataFrame = None) -> pd.DataFrame:
        """Per-bar BUY/SELL/SHORT/COVER/HOLD flags from the simulated path.
        Entry flags sit on the signal bar; exit flags on the decision bar."""
        if trades is None:
            trades, _ = self.simulate(sig)
        n = len(sig)
        out = pd.DataFrame(False, index=sig.index, columns=['BUY', 'SELL', 'SHORT', 'COVER'])
        for t in trades.itertuples(index=False):
            exit_dec = t.exit_bar if t.exit_reason in ('STOP', 'PROFIT', 'WEEK_CLOSE',
                                                       'END_OF_DATA') else t.exit_bar - 1
            if t.direction == 'LONG':
                out.iat[t.signal_bar, 0] = True
                out.iat[min(exit_dec, n - 1), 1] = True
            else:
                out.iat[t.signal_bar, 2] = True
                out.iat[min(exit_dec, n - 1), 3] = True
        sigcol = np.full(n, 'HOLD', dtype=object)
        for col in ('SELL', 'COVER', 'BUY', 'SHORT'):   # entries win on reversal bars
            sigcol[out[col].to_numpy()] = col
        out['signal'] = sigcol
        return out

    # ---- statistics ----------------------------------------------------------
    def computeStats(self, trades: pd.DataFrame, equity: pd.Series) -> dict:
        init = float(self.initCapital)
        nt = len(trades)
        pnl = trades['pnl'].to_numpy(dtype=float) if nt else np.array([])
        wins = pnl[pnl > 0]
        losses = pnl[pnl < 0]
        net = float(pnl.sum())
        days = len(trading_days(equity.index)) if len(equity) else 0
        span_years = ((equity.index[-1] - equity.index[0]).total_seconds()
                      / (365.25 * 86400.0)) if len(equity) > 1 else 0.0
        final = float(equity.iloc[-1]) if len(equity) else init
        cagr = ((final / init) ** (1.0 / span_years) - 1.0) * 100.0 \
            if span_years > 0 and final > 0 else 0.0
        vals = equity.to_numpy(dtype=float) if len(equity) else np.array([])
        sortino = 0.0
        if len(vals) > 2:
            rets = (np.diff(vals) / vals[:-1] if np.all(vals > 0)
                    else np.diff(vals) / max(init, 1.0))
            bpy = len(rets) / max(span_years, 1e-9)
            ex = rets - float(self.riskFreeAnnual) / bpy
            dn = ex[ex < 0]
            if len(dn) > 1 and dn.std(ddof=1) > 0:
                sortino = float(ex.mean() / np.sqrt(np.mean(dn ** 2)) * np.sqrt(bpy))
        bars_in = int(trades['bars_held'].sum() + nt) if nt else 0
        gross = float(pnl.sum() + nt * self.commission)
        return {
            'start': str(equity.index[0]) if len(equity) else '',
            'end': str(equity.index[-1]) if len(equity) else '',
            'bars': len(equity), 'trading_days': days,
            'initial_capital': init, 'final_equity': final,
            'net_profit': net, 'gross_profit_before_commission': gross,
            'net_profit_pct': net / init * 100.0, 'annual_return_pct': cagr,
            'trades': nt, 'wins': int(len(wins)), 'losses': int(len(losses)),
            'win_rate': len(wins) / nt * 100.0 if nt else 0.0,
            'profit_factor': float(wins.sum() / -losses.sum()) if len(losses) and losses.sum() < 0 else float('inf') if len(wins) else 0.0,
            'avg_win': float(wins.mean()) if len(wins) else 0.0,
            'avg_loss': float(losses.mean()) if len(losses) else 0.0,
            'avg_trade': net / nt if nt else 0.0,
            'max_drawdown_pct': max_drawdown_pct(vals) if len(vals) else 0.0,
            'sharpe': sharpe_from_equity(vals, equity.index, float(self.riskFreeAnnual)) if nt else 0.0,
            'sortino': sortino,
            'trades_per_day': nt / days if days else 0.0,
            'exposure_pct': bars_in / len(equity) * 100.0 if len(equity) else 0.0,
            'long_trades': int((trades['direction'] == 'LONG').sum()) if nt else 0,
            'short_trades': int((trades['direction'] == 'SHORT').sum()) if nt else 0,
        }

    # ---- convenience -------------------------------------------------------------
    def run(self, df: pd.DataFrame):
        sig = self.prepare(df)
        trades, eq = self.simulate(sig)
        return sig, trades, eq, self.computeStats(trades, eq)


def acceptance_verdict(stats: dict, min_trades=100, wr_threshold=65.0) -> str:
    """PRD section 4: PASS / MISS / INSUFFICIENT SAMPLE."""
    if stats.get('trades', 0) < min_trades:
        return 'INSUFFICIENT SAMPLE'
    ok = stats.get('sharpe', 0.0) > 1.0 and (
        stats.get('net_profit_pct', 0.0) >= 15.0 or stats.get('win_rate', 0.0) >= wr_threshold)
    return 'PASS' if ok else 'MISS'
