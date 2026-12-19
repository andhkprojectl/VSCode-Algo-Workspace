"""Offline unit & integration tests for 6 liveTrade/S4007_liveRF.py (T8.7).

Uses fake IB + fake Futu AutoTrade contexts only — never connects to IB TWS,
Futu OpenD, or MariaDB and never submits real or paper broker orders.
"""

from __future__ import annotations

import csv
import os
import sys
import time as time_module
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import joblib
import numpy as np
import pandas as pd
import pytest
import yaml
from sklearn.ensemble import RandomForestClassifier

_LIVE_DIR = Path(__file__).resolve().parent
_STRAT_DIR = _LIVE_DIR.parent / "2 Strategy"
_BT_DIR = _LIVE_DIR.parent / "3 BackTest"
_FUTU_DIR = _LIVE_DIR.parents[2] / "VS_0008_liveTrade" / "futu"
for _p in (str(_LIVE_DIR), str(_STRAT_DIR), str(_BT_DIR), str(_FUTU_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import S4007_liveRF as L  # noqa: E402
import S4007_strategy as S  # noqa: E402
import S4007_backtest as B  # noqa: E402
import futuAutotrade  # noqa: E402


# ---------------------------------------------------------------------------
# Helpers & fake stubs
# ---------------------------------------------------------------------------
class _StubModel:
    def __init__(self, prob=0.8):
        self.prob = prob
        self.calls = []
        self.n_jobs = 4

    def predict_proba(self, X):
        self.calls.append(X.copy())
        p = float(self.prob(X) if callable(self.prob) else self.prob)
        return np.array([[1.0 - p, p]], dtype=float)


class _FakeFutuContext:
    def __init__(self, *, trd_env="SIMULATE", positions=None, orders=None, deals=None):
        self.trd_env = trd_env
        self.positions = list(positions or [])
        self.orders = list(orders or [])
        self.deals = list(deals or [])
        self.placed = []
        self.cancelled = []
        self.unlocked = []
        self.closed = False
        self._next_oid = 7000

    def get_acc_list(self):
        return 0, [
            {
                "acc_id": 1234560742,
                "trd_env": "SIMULATE",
                "acc_status": "ACTIVE",
                "sim_acc_type": "FUTURES",
                "trdmarket_auth": ["FUTURES_SIMULATE_US"],
                "security_firm": "FUTUSECURITIES",
            },
            {
                "acc_id": 9988771122,
                "trd_env": "REAL",
                "acc_status": "ACTIVE",
                "sim_acc_type": "N/A",
                "trdmarket_auth": ["FUTURES"],
                "security_firm": "FUTUSECURITIES",
            },
        ]

    def unlock_trade(self, password):
        self.unlocked.append(password)
        return 0, "ok"

    def position_list_query(self, **kwargs):
        return 0, list(self.positions)

    def order_list_query(self, **kwargs):
        return 0, list(self.orders)

    def deal_list_query(self, **kwargs):
        return 0, list(self.deals)

    def place_order(self, **kwargs):
        self._next_oid += 1
        oid = str(self._next_oid)
        self.placed.append({"order_id": oid, **kwargs})
        self.orders.append({
            "order_id": oid,
            "code": kwargs["code"],
            "trd_side": kwargs["trd_side"],
            "order_status": "SUBMITTED",
            "qty": kwargs["qty"],
            "dealt_qty": 0.0,
            "dealt_avg_price": 0.0,
            "remark": kwargs.get("remark", ""),
            "create_time": "2026-12-15 10:01:00",
        })
        return 0, [{"order_id": oid}]

    def modify_order(self, op, order_id, qty, price, **kwargs):
        self.cancelled.append((op, str(order_id)))
        for row in self.orders:
            if str(row["order_id"]) == str(order_id):
                row["order_status"] = "CANCELLED_ALL"
        return 0, "ok"

    def close(self):
        self.closed = True


class _FakeIB:
    def __init__(self, bid=6000.25, ask=6000.50, fail_connect_times=0):
        self.bid = bid
        self.ask = ask
        self.fail_connect_times = fail_connect_times
        self.connect_attempts = 0
        self._connected = False
        self.mkt_requests = 0
        self.mkt_cancels = 0
        self.disconnectedEvent = _FakeEvent()
        self.errorEvent = _FakeEvent()

    def connect(self, host, port, clientId=1):
        self.connect_attempts += 1
        if self.connect_attempts <= self.fail_connect_times:
            self._connected = False
            raise ConnectionError(f"fail #{self.connect_attempts}")
        self._connected = True

    def disconnect(self):
        self._connected = False

    def isConnected(self):
        return self._connected

    def sleep(self, sec):
        pass

    def reqMktData(self, contract, *args):
        self.mkt_requests += 1
        return SimpleNamespace(bid=self.bid, ask=self.ask)

    def cancelMktData(self, contract):
        self.mkt_cancels += 1


class _FakeEvent:
    def __init__(self):
        self.handlers = []

    def __iadd__(self, fn):
        self.handlers.append(fn)
        return self

    def __isub__(self, fn):
        if fn in self.handlers:
            self.handlers.remove(fn)
        return self


def _sample_bars(n=600, start="2026-12-15 09:30:00", base=6000.0):
    idx = pd.date_range(start, periods=n, freq="min")
    t = np.arange(n, dtype=float)
    close = base + 5.0 * np.sin(t / 15.0) + 0.02 * t
    open_ = np.concatenate([[base], close[:-1]])
    high = np.maximum(open_, close) + 1.5
    low = np.minimum(open_, close) - 1.5
    vol = np.full(n, 1000.0)
    return pd.DataFrame(
        {"Open": open_, "High": high, "Low": low, "Close": close, "Volume": vol},
        index=idx,
    )


def _valid_params():
    return {
        "entryMode": "KML", "krsiTrigger": "K4", "krsiPeriod": 21,
        "kfQ": 0.05, "kfR": 1.0, "krsiLow": 35, "krsiHigh": 65,
        "krsiSignalPeriod": 5, "krsiMidCap": 50,
        "macdFast": 24, "macdSlow": 52, "macdSignal": 18,
        "lrPeriod": 30, "lrMinSlope": 0.0, "lrMinSlopeAtr": 0.03,
        "atrPeriod": 15, "atrMode": "wilder",
        "minAtr": 2.5, "maxAtr": 6.0, "maxKfDistAtr": 2.0,
        "volSmaPeriod": 200, "volRatioMin": 1.10,
        "exitMode": "E0", "exitRsiPeriod": 14, "exitRsiBuffer": 10.0,
        "xBars": 12, "nBars": 60, "stopAtrMult": 2.0, "profitAtrMult": 3.5,
        "weekOpenDay": "Mon", "weekOpenTime": "18:00",
        "weekCloseDay": "Fri", "weekCloseTime": "17:00",
        "flattenAtWeekClose": True, "warmupBars": 500,
    }


def _valid_payload(model=None, **overrides):
    p = {
        "model": model if model is not None else _StubModel(0.8),
        "modelType": "rf",
        "feature_names": list(B.S4007_FEATURES),
        "threshold_long": 0.55,
        "threshold_short": 0.60,
        "best_params": _valid_params(),
        "useGeneralFeatures": False,
        "symbol": "ES",
        "timeFrame": "1min",
        "trainingStart": "2025-12-12 00:00:00",
        "trainingEnd": "2026-12-11 16:59:00",
        "createdAt": "2026-12-14T08:00:00",
        "entryPriceMode": "market",
        "featureVersion": B.FEATURE_VERSION,
        "oos_auc": 0.54,
        "folds": [],
    }
    p.update(overrides)
    return p


def _base_cfg(tmp_path, **overrides):
    cfg = {
        "symbolName": "ES",
        "tickerType": "FU",
        "futureExchange": "CME",
        "timeFrame": "1min",
        "tableName": "ticker1Min",
        "executionTableName": "tradeExecution",
        "initMonths": 3,
        "lookbackBars": 3000,
        "tradeHost": "127.0.0.1",
        "tradePort": 4002,
        "clientId": 7,
        "ibTimezone": "UTC",
        "isConFuture": True,
        "dbFlushEveryMin": 8,
        "dbFlushLookbackMin": 12,
        "futuHost": "127.0.0.1",
        "futuPort": 11111,
        "futuContractCode": "US.ES2703",
        "futuSecurityFirm": "FUTUSECURITIES",
        "futuTrdMarket": "US",
        "futuAccId": 0,
        "futuAccIndex": 0,
        "liveTrade": False,
        "observeOnly": False,
        "futuPaperEntryMode": "strict",
        "positionSize": 1,
        "initCapital": 40000.0,
        "tickSize": 0.25,
        "pointValue": 50.0,
        "symbolType": 1,
        "isIntraDay": True,
        "isMktOrder": True,
        "orderTimeoutSec": 300,
        "maxNumTickSize4BuyShortSlippage": 4,
        "maxNumTickSize4StpLmtOrderSlippage": 4,
        "gateTake": True,
        "isDebug": True,
        "acceptedDataGaps": [],
        "weekOpenDay": "Mon",
        "cmeOpenTime": "18:00",
        "weekCloseDay": "Fri",
        "cmeCloseTime": "17:00",
        "outputFolder": str(tmp_path),
        "rfModelPath": str(tmp_path / "active_rf.pkl"),
    }
    cfg.update(overrides)
    return cfg


def _make_scripted_prepare(buy_pos=(), short_pos=(), atr_val=3.0):
    def _prep(df):
        out = df.copy()
        n = len(out)
        out["kf_close"] = out["Close"]
        out["krsi"] = 50.0
        out["rsi14"] = 50.0
        out["macd_hist"] = 1.0
        out["lr_slope"] = 0.2
        out["atr15"] = float(atr_val)
        out["weekLast"] = False
        buy00 = np.zeros(n, dtype=bool)
        short00 = np.zeros(n, dtype=bool)
        for p in buy_pos:
            if 0 <= p < n:
                buy00[p] = True
        for p in short_pos:
            if 0 <= p < n:
                short00[p] = True
        out["buy00"] = buy00
        out["short00"] = short00
        out["buySig"] = np.concatenate([[False], buy00[:-1]])
        out["shortSig"] = np.concatenate([[False], short00[:-1]])
        return out
    return _prep


# ---------------------------------------------------------------------------
# 1. Config & RF Model Bundle Validation
# ---------------------------------------------------------------------------
def test_config_validation_live_trade_section(tmp_path):
    S.validateConfig({"Live Trade": _base_cfg(tmp_path)})
    with pytest.raises(ValueError, match="lookbackBars"):
        S.validateConfig({"Live Trade": _base_cfg(tmp_path, lookbackBars=500)})
    with pytest.raises(ValueError, match="futuContractCode"):
        S.validateConfig({"Live Trade": _base_cfg(tmp_path, futuContractCode="ES")})
    with pytest.raises(ValueError, match="day_emulated"):
        S.validateConfig({
            "Live Trade": _base_cfg(tmp_path, liveTrade=True, futuPaperEntryMode="day_emulated")
        })


def test_model_bundle_validation_rejects_lr_and_mismatches(tmp_path):
    with pytest.raises(ValueError, match="modelType='rf'"):
        L.S4007LiveRFTrade(config=_base_cfg(tmp_path), model_payload=_valid_payload(modelType="lr"))
    with pytest.raises(ValueError, match="symbol"):
        L.S4007LiveRFTrade(config=_base_cfg(tmp_path), model_payload=_valid_payload(symbol="NQ"))
    with pytest.raises(ValueError, match="entryPriceMode"):
        L.S4007LiveRFTrade(
            config=_base_cfg(tmp_path, isMktOrder=True),
            model_payload=_valid_payload(entryPriceMode="limit"),
        )
    with pytest.raises(ValueError, match="featureVersion"):
        L.S4007LiveRFTrade(
            config=_base_cfg(tmp_path),
            model_payload=_valid_payload(featureVersion="S4007_v1"),
        )
    with pytest.raises(ValueError, match="thresholds"):
        L.S4007LiveRFTrade(
            config=_base_cfg(tmp_path),
            model_payload=_valid_payload(threshold_long=1.5),
        )


def test_model_loaded_from_disk_computes_sha256_and_sets_single_thread(tmp_path):
    rf = RandomForestClassifier(n_estimators=10, random_state=42, n_jobs=4)
    X = pd.DataFrame(np.random.RandomState(42).randn(20, len(B.S4007_FEATURES)), columns=B.S4007_FEATURES)
    y = np.array([0, 1] * 10)
    rf.fit(X, y)
    pkl_path = tmp_path / "active_rf.pkl"
    joblib.dump(_valid_payload(model=rf), pkl_path)

    trader = L.S4007LiveRFTrade(config=_base_cfg(tmp_path, rfModelPath=str(pkl_path)))
    assert trader.model.n_jobs == 1
    assert len(trader.model_hash) == 64
    debug_text = Path(trader.debug_log_path).read_text(encoding="utf-8")
    assert trader.model_hash in debug_text


# ---------------------------------------------------------------------------
# 2. Futu Paper (SIMULATE) vs Live (REAL) Account Selection & Startup Guard
# ---------------------------------------------------------------------------
def test_live_trade_flag_maps_simulate_vs_real_and_startup_guard(tmp_path):
    created_kwargs = []

    def fake_factory(**kwargs):
        created_kwargs.append(kwargs)
        ctx = _FakeFutuContext(trd_env=kwargs["trd_env"])
        return futuAutotrade.AutoTrade(
            **{k: v for k, v in kwargs.items() if k != "context_factory"},
            context_factory=lambda **_: ctx,
        )

    # liveTrade=False -> SIMULATE, enable_real_trading=False
    t_paper = L.S4007LiveRFTrade(
        config=_base_cfg(tmp_path / "paper", liveTrade=False),
        model_payload=_valid_payload(),
        futu_trade_factory=fake_factory,
    )
    t_paper._connect_and_verify_futu_startup()
    assert created_kwargs[-1]["trd_env"] == "SIMULATE"
    assert created_kwargs[-1]["enable_real_trading"] is False
    assert t_paper.futu_auto_trade.acc_id == 1234560742

    # liveTrade=True -> REAL, enable_real_trading=True
    t_real = L.S4007LiveRFTrade(
        config=_base_cfg(tmp_path / "real", liveTrade=True, futuPaperEntryMode="strict"),
        model_payload=_valid_payload(),
        futu_trade_factory=fake_factory,
    )
    t_real._connect_and_verify_futu_startup()
    assert created_kwargs[-1]["trd_env"] == "REAL"
    assert created_kwargs[-1]["enable_real_trading"] is True
    assert t_real.futu_auto_trade.acc_id == 9988771122

    # Startup guard blocks if existing position exists
    def busy_factory(**kwargs):
        ctx = _FakeFutuContext(
            trd_env="SIMULATE",
            positions=[{"code": "US.ES2703", "qty": 1, "can_sell_qty": 1, "position_side": "LONG"}],
        )
        return futuAutotrade.AutoTrade(**kwargs, context_factory=lambda **_: ctx)

    t_busy = L.S4007LiveRFTrade(
        config=_base_cfg(tmp_path / "busy", liveTrade=False),
        model_payload=_valid_payload(),
        futu_trade_factory=busy_factory,
    )
    with pytest.raises(RuntimeError, match="STARTUP_EXPOSURE_DETECTED"):
        t_busy._connect_and_verify_futu_startup()


# ---------------------------------------------------------------------------
# 3. Completed-Bar Feature Isolation, Threshold Equality, Vetoes & Fail-Open
# ---------------------------------------------------------------------------
def test_incomplete_entry_bar_excluded_and_threshold_equality_accepted(tmp_path):
    stub = _StubModel(prob=0.55)  # exact equality with threshold_long=0.55
    bars = _sample_bars(520)
    calls = []

    def fake_do_trade(*args, **kwargs):
        calls.append((args, kwargs))
        return 1

    t1 = L.S4007LiveRFTrade(
        config=_base_cfg(tmp_path / "t1"),
        model_payload=_valid_payload(model=stub, threshold_long=0.55),
        prepare_fn=_make_scripted_prepare(buy_pos=[518]),
        do_trade_fn=fake_do_trade,
        futu_trade_factory=lambda **kw: futuAutotrade.AutoTrade(
            **kw, context_factory=lambda **_: _FakeFutuContext()
        ),
    )
    t1.bars_df = bars.copy()
    t1.trade_start_ts = bars.index[-1]
    t1.evaluate_latest_bar()
    x1 = stub.calls[0].copy()
    assert list(x1.columns) == list(B.S4007_FEATURES)

    # Mutate incomplete entry bar [-1] dramatically -> feature row must stay identical!
    stub2 = _StubModel(prob=0.55)
    bars2 = bars.copy()
    bars2.iloc[-1] = [9999.0, 10500.0, 1000.0, 8888.0, 999999.0]
    t2 = L.S4007LiveRFTrade(
        config=_base_cfg(tmp_path / "t2"),
        model_payload=_valid_payload(model=stub2, threshold_long=0.55),
        prepare_fn=_make_scripted_prepare(buy_pos=[518]),
        do_trade_fn=fake_do_trade,
        futu_trade_factory=lambda **kw: futuAutotrade.AutoTrade(
            **kw, context_factory=lambda **_: _FakeFutuContext()
        ),
    )
    t2.bars_df = bars2
    t2.trade_start_ts = bars2.index[-1]
    t2.evaluate_latest_bar()
    x2 = stub2.calls[0].copy()
    pd.testing.assert_frame_equal(x1, x2)

    # Equality accepted -> order queued & dispatched with correct S4007 prices
    t1.process_order_queue()
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert args[2] is True  # buy
    assert args[6] == pytest.approx(bars.iloc[-1]["Open"])
    assert args[7] == pytest.approx(bars.iloc[-1]["Open"] - 2.0 * 3.0)
    assert args[8] == pytest.approx(bars.iloc[-1]["Open"] + 3.5 * 3.0)
    assert kwargs["trd_env"] == "SIMULATE"


def test_persistent_veto_and_rf_unavailable_fail_open(tmp_path):
    bars = _sample_bars(522)
    stub_low = _StubModel(prob=0.20)  # < 0.55 -> VETOED
    calls = []

    t = L.S4007LiveRFTrade(
        config=_base_cfg(tmp_path / "veto"),
        model_payload=_valid_payload(model=stub_low, threshold_long=0.55),
        prepare_fn=_make_scripted_prepare(buy_pos=[518]),
        do_trade_fn=lambda *a, **kw: calls.append(a) or 1,
    )
    t.bars_df = bars.iloc[:520].copy()
    t.trade_start_ts = bars.index[519]
    t.evaluate_latest_bar()
    t.process_order_queue()
    assert len(calls) == 0

    # Advance 1 bar; vetoed bar 519 must stay vetoed (cannot enter late)
    t.bars_df = bars.iloc[:521].copy()
    t.evaluate_latest_bar()
    t.process_order_queue()
    assert len(calls) == 0
    assert t.position == 0

    # RF_UNAVAILABLE fail-open preserves base signal
    def broken_features(*args, **kwargs):
        raise RuntimeError("feature boom")

    calls_open = []
    t_open = L.S4007LiveRFTrade(
        config=_base_cfg(tmp_path / "failopen"),
        model_payload=_valid_payload(model=_StubModel(0.10)),
        prepare_fn=_make_scripted_prepare(buy_pos=[518]),
        feature_fn=broken_features,
        do_trade_fn=lambda *a, **kw: calls_open.append(a) or 1,
    )
    t_open.bars_df = bars.iloc[:520].copy()
    t_open.trade_start_ts = bars.index[519]
    t_open.evaluate_latest_bar()
    t_open.process_order_queue()
    assert len(calls_open) == 1
    dec_csv = Path(t_open.decision_log_path).read_text(encoding="utf-8")
    assert "RF_UNAVAILABLE" in dec_csv


def test_real_rf_single_row_inference_latency(tmp_path):
    bars = _sample_bars(550)
    cache = S.IndicatorCache(bars)
    feats = B.build_s4007_features(bars, cache, _valid_params())
    valid = feats.dropna().iloc[:120]
    y = np.array([0, 1] * (len(valid) // 2))
    rf = RandomForestClassifier(n_estimators=200, max_depth=6, random_state=42, n_jobs=1)
    rf.fit(valid[list(B.S4007_FEATURES)], y)

    trader = L.S4007LiveRFTrade(
        config=_base_cfg(tmp_path),
        model_payload=_valid_payload(model=rf),
    )
    t0 = time_module.perf_counter()
    dec = trader._infer_rf(bars, bars.index[-1], bars.index[-2], "BUY")
    elapsed_ms = (time_module.perf_counter() - t0) * 1000.0
    assert dec["decision"] in ("ACCEPTED", "VETOED")
    assert elapsed_ms < 500.0


# ---------------------------------------------------------------------------
# 4. Broker-Authoritative Stop/Profit (simulate_stop_profit=False) + NBAR/RSI_TRAIL
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_simulated_stop_crossing_preserves_nbar_and_broker_flat_suppresses_it(tmp_path, direction):
    bars = _sample_bars(525)
    # Set small nBars=4 for crisp test
    params = _valid_params()
    params["nBars"] = 4
    params["xBars"] = 2
    params["exitMode"] = "E0"

    is_long = direction == "LONG"
    calls = []

    ctx = _FakeFutuContext()
    ft_at = futuAutotrade.AutoTrade(
        trd_env="SIMULATE", supervised=True, output_folder=str(tmp_path),
        context_factory=lambda **_: ctx,
    )
    ft_at.ensure_connected()

    def fake_fill_entry(*a, **kw):
        calls.append(a)
        if a[2]:  # buy
            ctx.positions = [{"code": "US.ES2703", "qty": 1, "can_sell_qty": 1, "position_side": "LONG"}]
        elif a[4]:  # short
            ctx.positions = [{"code": "US.ES2703", "qty": 1, "can_sell_qty": 1, "position_side": "SHORT"}]
        return 1

    trader = L.S4007LiveRFTrade(
        config=_base_cfg(tmp_path),
        model_payload=_valid_payload(best_params=params),
        prepare_fn=_make_scripted_prepare(
            buy_pos=[518] if is_long else [],
            short_pos=[518] if not is_long else [],
            atr_val=2.0,
        ),
        do_trade_fn=fake_fill_entry,
        futu_trade_factory=lambda **kw: ft_at,
    )
    trader.bars_df = bars.iloc[:520].copy()
    trader.trade_start_ts = bars.index[519]
    trader.evaluate_latest_bar()
    trader.process_order_queue()
    assert len(calls) == 1
    assert trader.position == (1 if is_long else -1)

    # Bar 520 crosses BOTH stop and profit dramatically -> must NOT emit exit or flatten!
    bars_crossed = bars.copy()
    bars_crossed.iloc[520, bars_crossed.columns.get_loc("Low")] = 5900.0
    bars_crossed.iloc[520, bars_crossed.columns.get_loc("High")] = 6100.0
    ctx.positions = [{
        "code": "US.ES2703", "qty": 1, "can_sell_qty": 1,
        "position_side": "LONG" if is_long else "SHORT",
    }]

    for k in range(521, 524):
        trader.bars_df = bars_crossed.iloc[:k].copy()
        trader.evaluate_latest_bar()
        trader.process_order_queue()
    # Still only the entry order until signal_bar(518) + nBars(4) = 522 -> exit at bar 523 Open!
    assert len(calls) == 1

    trader.bars_df = bars_crossed.iloc[:524].copy()
    trader.evaluate_latest_bar()
    trader.process_order_queue()
    assert len(calls) == 2
    exit_call = calls[1]
    assert exit_call[3] is is_long       # sell
    assert exit_call[5] is (not is_long) # cover

    # Separate check: if Futu broker reconciles flat BEFORE nBars, NBAR exit is suppressed!
    calls2 = []
    ctx2 = _FakeFutuContext()
    ft_at2 = futuAutotrade.AutoTrade(
        trd_env="SIMULATE", supervised=True, output_folder=str(tmp_path / "flat"),
        context_factory=lambda **_: ctx2,
    )
    ft_at2.ensure_connected()
    def fake_fill_entry2(*a, **kw):
        calls2.append(a)
        if a[2]:
            ctx2.positions = [{"code": "US.ES2703", "qty": 1, "can_sell_qty": 1, "position_side": "LONG"}]
        elif a[4]:
            ctx2.positions = [{"code": "US.ES2703", "qty": 1, "can_sell_qty": 1, "position_side": "SHORT"}]
        return 1

    trader2 = L.S4007LiveRFTrade(
        config=_base_cfg(tmp_path / "flat"),
        model_payload=_valid_payload(best_params=params),
        prepare_fn=_make_scripted_prepare(
            buy_pos=[518] if is_long else [],
            short_pos=[518] if not is_long else [],
            atr_val=2.0,
        ),
        do_trade_fn=fake_fill_entry2,
        futu_trade_factory=lambda **kw: ft_at2,
    )
    trader2.bars_df = bars.iloc[:520].copy()
    trader2.trade_start_ts = bars.index[519]
    trader2.evaluate_latest_bar()
    trader2.process_order_queue()
    # Broker reports flat (actual STOP/PROFIT child filled)
    ctx2.positions = []
    trader2.reconcile_futu_orders_and_fills()
    assert trader2.position == 0 and trader2.open_trade is None
    # Advancing to NBAR bar 523 must NOT emit a reversing exit!
    trader2.bars_df = bars_crossed.iloc[:524].copy()
    trader2.evaluate_latest_bar()
    trader2.process_order_queue()
    assert len(calls2) == 1


# ---------------------------------------------------------------------------
# 5. Reversals, Friday T-5 Flatten & Callback Guard
# ---------------------------------------------------------------------------
def test_reversals_and_vetoed_reversal_exit_only(tmp_path):
    bars = _sample_bars(523)
    calls = []
    # First entry accepted (p=0.9), reversal SHORT accepted (p=0.9)
    trader = L.S4007LiveRFTrade(
        config=_base_cfg(tmp_path / "rev"),
        model_payload=_valid_payload(model=_StubModel(0.9)),
        prepare_fn=_make_scripted_prepare(buy_pos=[518], short_pos=[520]),
        do_trade_fn=lambda *a, **kw: calls.append(a) or 1,
    )
    trader.bars_df = bars.iloc[:520].copy()
    trader.trade_start_ts = bars.index[519]
    trader.evaluate_latest_bar()
    trader.process_order_queue()
    assert len(calls) == 1 and calls[0][2] is True

    trader.bars_df = bars.iloc[:522].copy()
    trader.evaluate_latest_bar()
    trader.process_order_queue()
    assert len(calls) == 2
    assert calls[1][3] is True and calls[1][4] is True  # sell + short

    # Now test reversal where RF vetoes new SHORT (p=0.1 < 0.60) -> only SELL exit!
    calls_v = []
    probs = iter([0.9, 0.1])
    trader_v = L.S4007LiveRFTrade(
        config=_base_cfg(tmp_path / "rev_veto"),
        model_payload=_valid_payload(model=_StubModel(lambda _: next(probs))),
        model_hash="test-veto-hash",
        prepare_fn=_make_scripted_prepare(buy_pos=[518], short_pos=[520]),
        do_trade_fn=lambda *a, **kw: calls_v.append(a) or 1,
    )
    trader_v.bars_df = bars.iloc[:520].copy()
    trader_v.trade_start_ts = bars.index[519]
    trader_v.evaluate_latest_bar()
    trader_v.process_order_queue()
    assert len(calls_v) == 1

    # With RF vetoing SHORT at 520, short00[520] is cleared so no SHORT order is sent
    trader_v.bars_df = bars.iloc[:522].copy()
    trader_v.evaluate_latest_bar()
    trader_v.process_order_queue()
    assert all(not c[4] for c in calls_v)  # never sent SHORT


def test_friday_flatten_cancels_when_flat_and_flattens_when_open(tmp_path):
    # Friday 2026-12-18 16:55 ET is inside T-5 flatten window
    idx = pd.date_range(end="2026-12-18 16:55:00", periods=520, freq="min")
    bars = _sample_bars(520)
    bars.index = idx

    ctx = _FakeFutuContext(orders=[{
        "order_id": "9001", "code": "US.ES2703", "trd_side": "BUY",
        "order_status": "SUBMITTED", "qty": 1, "dealt_qty": 0.0,
        "remark": "FUTU:G1:PARENT",
    }])
    ft_at = futuAutotrade.AutoTrade(
        trd_env="SIMULATE", supervised=True, output_folder=str(tmp_path),
        context_factory=lambda **_: ctx,
    )
    ft_at.ensure_connected()

    calls = []
    trader = L.S4007LiveRFTrade(
        config=_base_cfg(tmp_path),
        model_payload=_valid_payload(),
        prepare_fn=_make_scripted_prepare(),
        do_trade_fn=lambda *a, **kw: calls.append(a) or 1,
        futu_trade_factory=lambda **kw: ft_at,
    )
    trader.bars_df = bars
    trader.trade_start_ts = bars.index[500]
    trader.evaluate_latest_bar()
    trader.process_order_queue()
    # Flat -> cancelled pending Futu order 9001 and submitted no exit order
    assert ("CANCEL", "9001") in ctx.cancelled
    assert len(calls) == 0

    # Open LONG -> flattens at bar[-2] Close
    trader._last_flatten_date = None
    trader.last_eval_bar_dt = None
    trader.position = 1
    trader.evaluate_latest_bar()
    trader.process_order_queue()
    assert len(calls) == 1
    assert calls[0][3] is True  # sell
    assert calls[0][6] == pytest.approx(bars.iloc[-2]["Close"])


def test_callback_guard_blocks_order_and_quote_dispatch(tmp_path):
    trader = L.S4007LiveRFTrade(config=_base_cfg(tmp_path), model_payload=_valid_payload())
    with L.callback_context():
        with pytest.raises(RuntimeError, match="callback"):
            trader.process_order_queue()
        with pytest.raises(RuntimeError, match="callback"):
            trader.process_signal_log_queue()


# ---------------------------------------------------------------------------
# 6. 17-Column Signal CSV, Legacy Rotation, parentOrderId, Quotes & DB Independence
# ---------------------------------------------------------------------------
def test_17_col_signal_log_parent_order_id_cancellation_and_db_independence(tmp_path):
    # Pre-seed legacy file to verify rotation
    sig_path = tmp_path / L.SIGNAL_LOG_NAME
    sig_path.write_text("old,legacy,header\n1,2,3\n", encoding="utf-8")

    ctx = _FakeFutuContext(
        trd_env="REAL",
        orders=[
            {"order_id": "302", "code": "US.ES2703", "trd_side": "BUY", "order_status": "FILLED_ALL",
             "qty": 1, "dealt_qty": 1.0, "dealt_avg_price": 6000.25, "remark": "FUTU:G100:PARENT"},
            {"order_id": "304", "code": "US.ES2703", "trd_side": "SELL", "order_status": "FILLED_ALL",
             "qty": 1, "dealt_qty": 1.0, "dealt_avg_price": 6010.75, "remark": "FUTU:G100:PROFIT"},
            {"order_id": "303", "code": "US.ES2703", "trd_side": "SELL", "order_status": "CANCELLED_ALL",
             "qty": 1, "dealt_qty": 0.0, "dealt_avg_price": 0.0, "remark": "FUTU:G100:STOP"},
        ],
        deals=[
            {"deal_id": "D-1", "order_id": "302", "code": "US.ES2703", "trd_side": "BUY",
             "qty": 1.0, "price": 6000.25, "commission": 2.25, "create_time": "2026-12-15 10:01:00"},
            {"deal_id": "D-2", "order_id": "304", "code": "US.ES2703", "trd_side": "SELL",
             "qty": 1.0, "price": 6010.75, "commission": 2.25, "create_time": "2026-12-15 10:15:00"},
        ],
    )
    ft_at = futuAutotrade.AutoTrade(
        trd_env="REAL", enable_real_trading=True, supervised=True,
        output_folder=str(tmp_path), context_factory=lambda **_: ctx,
    )
    ft_at.ensure_connected()
    ft_at.order_groups["G100"] = futuAutotrade.OrderGroup(
        group_id="G100", code="US.ES2703", direction="BUY", quantity=1,
        parent_price=0.0, stop_price=5994.0, profit_price=6010.75,
        stop_limit_price=0.0, timeout_sec=300.0, created_at=0.0, deadline=300.0,
        parent_order_id="302", stop_order_id="303", profit_order_id="304",
    )

    db_calls = []

    def failing_db_save(rec, tableName="tradeExecution"):
        db_calls.append(rec)
        raise RuntimeError("DB temporarily down")

    fake_ib = _FakeIB(bid=6010.50, ask=6010.75)
    trader = L.S4007LiveRFTrade(
        config=_base_cfg(tmp_path, liveTrade=True, futuPaperEntryMode="strict"),
        model_payload=_valid_payload(),
        futu_trade_factory=lambda **kw: ft_at,
        save_execution_fn=failing_db_save,
    )
    trader.futu_auto_trade = ft_at
    trader.ib = fake_ib
    trader.contract = SimpleNamespace(symbol="ES", localSymbol="ESH7")
    trader.submitted_order_ids.update({"302", "303", "304"})

    trader.reconcile_futu_orders_and_fills()
    trader.process_signal_log_queue()

    # Legacy file rotated
    rotated = list(tmp_path.glob("S4007_liveRF_signals_legacy_*.log"))
    assert len(rotated) == 1

    with open(sig_path, "r", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert list(rows[0].keys()) == list(L.SIGNAL_LOG_FIELDS)
    assert len(L.SIGNAL_LOG_FIELDS) == 17

    fills = [r for r in rows if r["type"] == "FILL_ORDER"]
    cancels = [r for r in rows if r["type"] == "CANCELLED_ORDER"]
    assert len(fills) == 2
    assert len(cancels) == 1

    # Parent fill uses own orderId; PROFIT child uses parentOrderId=302
    f_parent = [r for r in fills if r["orderId"] == "302"][0]
    f_child = [r for r in fills if r["orderId"] == "304"][0]
    assert f_parent["parentOrderId"] == "302"
    assert f_child["parentOrderId"] == "302"
    assert f_child["bidPrice"] == "6010.5"
    assert f_child["askPrice"] == "6010.75"
    assert fake_ib.mkt_requests == fake_ib.mkt_cancels == 3

    # Cancelled order has empty parentOrderId and execId, and no DB insert
    assert cancels[0]["orderId"] == "303"
    assert cancels[0]["parentOrderId"] == ""
    assert cancels[0]["execId"] == ""
    assert len(db_calls) == 2  # only the 2 fills attempted DB save


# ---------------------------------------------------------------------------
# 7. Config Reload (gateTake & isDebug only), 14-Attempt Recovery & Data-Gap
# ---------------------------------------------------------------------------
def test_config_reload_only_updates_gate_and_debug(tmp_path):
    cfg_file = tmp_path / "config.yaml"
    cfg_data = _base_cfg(tmp_path, gateTake=True, isDebug=False, liveTrade=False)
    cfg_file.write_text(yaml.safe_dump({"Live Trade": cfg_data}), encoding="utf-8")

    trader = L.S4007LiveRFTrade(
        config=cfg_data, config_path=cfg_file, model_payload=_valid_payload()
    )
    # Modify gateTake, isDebug, and startup-owned liveTrade
    cfg_data["gateTake"] = False
    cfg_data["isDebug"] = True
    cfg_data["liveTrade"] = True
    cfg_file.write_text(yaml.safe_dump({"Live Trade": cfg_data}), encoding="utf-8")

    trader.maybe_reload_config(now=datetime(2026, 12, 15, 10, 15, 0, tzinfo=L.ET))
    assert trader.gate_take is False
    assert trader.is_debug is True
    assert trader.live_trade is False  # startup-owned unchanged!

    # Malformed YAML retains last good values
    cfg_file.write_text("Live Trade: [broken", encoding="utf-8")
    trader.maybe_reload_config(now=datetime(2026, 12, 15, 10, 30, 0, tzinfo=L.ET))
    assert trader.gate_take is False
    assert trader.is_debug is True


def test_14_attempt_ib_recovery_exact_delays_and_terminal_warning(tmp_path):
    sleeps = []
    fake_ib = _FakeIB(fail_connect_times=20)
    trader = L.S4007LiveRFTrade(
        config=_base_cfg(tmp_path, observeOnly=True),
        model_payload=_valid_payload(),
        ib_factory=lambda: fake_ib,
        sleep_fn=lambda sec: sleeps.append(sec),
    )
    trader.position = 1
    with pytest.raises(ConnectionError, match="14 attempts"):
        trader._connect_with_retry(reconnect=False)

    assert fake_ib.connect_attempts == 14
    assert tuple(sleeps) == (5, 5, 60, 60, 60, 300, 300, 300, 300, 300, 300, 300, 300)
    log_text = Path(trader.debug_log_path).read_text(encoding="utf-8")
    assert "flatten manually in Futu OpenD" in log_text


def test_data_gap_blocking_and_accepted_gaps(tmp_path):
    bars = _sample_bars(10, start="2026-12-15 10:00:00")
    trader = L.S4007LiveRFTrade(
        config=_base_cfg(
            tmp_path,
            observeOnly=True,
            acceptedDataGaps=[{"start": "2026-12-15 10:11:00", "end": "2026-12-15 10:12:00"}],
        ),
        model_payload=_valid_payload(),
        fetch_history_fn=lambda *a, **kw: pd.DataFrame(),
        save_df_fn=lambda *a, **kw: 0,
    )
    trader.bars_df = bars
    trader._outage_last_bar_ts = bars.index[-1]  # 10:09
    # 10:10 missing (not in accepted gap) -> fails validation
    ok = trader._repair_reconnect_history(now=datetime(2026, 12, 15, 10, 13, 0, tzinfo=L.ET))
    assert ok is False
    assert pd.Timestamp("2026-12-15 10:10:00") in trader._data_gap_missing
    assert pd.Timestamp("2026-12-15 10:11:00") not in trader._data_gap_missing

    # Supply missing 10:10 bar -> validation succeeds (10:11..10:12 accepted)
    trader.bars_df.loc[pd.Timestamp("2026-12-15 10:10:00")] = [6000.0, 6001.0, 5999.0, 6000.5, 100.0]
    trader._trim_rolling_history()
    assert trader._repair_reconnect_history(now=datetime(2026, 12, 15, 10, 13, 0, tzinfo=L.ET)) is True


def test_observe_only_never_calls_futu_do_trade(tmp_path):
    bars = _sample_bars(520)
    calls = []
    trader = L.S4007LiveRFTrade(
        config=_base_cfg(tmp_path, observeOnly=True, liveTrade=False),
        model_payload=_valid_payload(model=_StubModel(0.95)),
        prepare_fn=_make_scripted_prepare(buy_pos=[518]),
        do_trade_fn=lambda *a, **kw: calls.append(a) or 1,
    )
    trader.bars_df = bars
    trader.trade_start_ts = bars.index[-1]
    trader.evaluate_latest_bar()
    trader.process_order_queue()
    assert len(calls) == 0
    assert trader.position == 1


def test_simulate_day_emulated_paper_entry_and_stop_exit(tmp_path):
    bars = _sample_bars(522)
    ctx = _FakeFutuContext(trd_env="SIMULATE")
    ft_at = futuAutotrade.AutoTrade(
        trd_env="SIMULATE", supervised=True, output_folder=str(tmp_path),
        context_factory=lambda **_: ctx,
    )
    ft_at.ensure_connected()

    trader = L.S4007LiveRFTrade(
        config=_base_cfg(tmp_path, liveTrade=False, futuPaperEntryMode="day_emulated"),
        model_payload=_valid_payload(model=_StubModel(0.90)),
        prepare_fn=_make_scripted_prepare(buy_pos=[518], atr_val=3.0),
        futu_trade_factory=lambda **kw: ft_at,
    )
    trader.futu_auto_trade = ft_at
    trader.bars_df = bars.iloc[:520].copy()
    trader.trade_start_ts = bars.index[519]
    trader.evaluate_latest_bar()
    trader.process_order_queue()
    assert len(ctx.placed) == 1
    assert ctx.placed[0]["time_in_force"] == "DAY"
    assert ctx.placed[0]["order_type"] == "MARKET"
    assert trader._paper_emulated_levels is not None

    # Simulate broker fill and next bar breaching stop_loss -> emulated DAY SELL exit
    ctx.positions = [{"code": "US.ES2703", "qty": 1, "can_sell_qty": 1, "position_side": "LONG"}]
    bars_drop = bars.iloc[:521].copy()
    bars_drop.iloc[519, bars_drop.columns.get_loc("Low")] = 5900.0
    trader.bars_df = bars_drop
    trader.evaluate_latest_bar()
    trader.process_order_queue()
    assert len(ctx.placed) == 2
    assert ctx.placed[1]["trd_side"] == "SELL"
    assert ctx.placed[1]["time_in_force"] == "DAY"


def test_frozen_model_replay_parity_against_independent_reference(tmp_path):
    bars = _sample_bars(540)
    params = _valid_params()
    cache = S.IndicatorCache(bars)
    feats = B.build_s4007_features(bars, cache, params)
    valid = feats.dropna().iloc[:120]
    y = np.array([0, 1] * (len(valid) // 2))
    rf = RandomForestClassifier(n_estimators=50, max_depth=4, random_state=7, n_jobs=1)
    rf.fit(valid[list(B.S4007_FEATURES)], y)

    # Independent reference prediction at signal bar 538 (for entry bar 539)
    ref_df = bars.iloc[:-1]
    ref_cache = S.IndicatorCache(ref_df)
    ref_feats = B.build_s4007_features(ref_df, ref_cache, params)
    ref_row = ref_feats.loc[[bars.index[538]], list(B.S4007_FEATURES)]
    ref_p = float(rf.predict_proba(ref_row)[0, 1])

    trader = L.S4007LiveRFTrade(
        config=_base_cfg(tmp_path, observeOnly=True),
        model_payload=_valid_payload(model=rf, threshold_long=0.50, best_params=params),
        prepare_fn=_make_scripted_prepare(buy_pos=[538]),
    )
    trader.bars_df = bars
    trader.trade_start_ts = bars.index[539]
    trader.evaluate_latest_bar()

    rec = trader.rf_decisions[(bars.index[539].isoformat(), "BUY")]
    assert rec["pWin"] == pytest.approx(ref_p, rel=1e-12, abs=1e-12)
    assert rec["decision"] == ("ACCEPTED" if ref_p >= 0.50 else "VETOED")


def test_rsi_trail_exit_preserved_after_simulated_stop_crossing(tmp_path):
    bars = _sample_bars(525)
    params = _valid_params()
    params["exitMode"] = "E2"
    params["xBars"] = 2
    params["nBars"] = 20

    def prep_with_krsi(df):
        out = _make_scripted_prepare(buy_pos=[518], atr_val=2.0)(df)
        out["krsi"] = 70.0
        if len(out) > 520:
            # Drop krsi below ref(70) at bar 520 (signal_bar 518 + xBars 2) -> RSI_TRAIL exit at 521 Open
            out.iloc[520, out.columns.get_loc("krsi")] = 60.0
        return out

    calls = []
    trader = L.S4007LiveRFTrade(
        config=_base_cfg(tmp_path),
        model_payload=_valid_payload(best_params=params),
        prepare_fn=prep_with_krsi,
        do_trade_fn=lambda *a, **kw: calls.append(a) or 1,
    )
    trader.bars_df = bars.iloc[:520].copy()
    trader.trade_start_ts = bars.index[519]
    trader.evaluate_latest_bar()
    trader.process_order_queue()
    assert len(calls) == 1

    # Bar 520 breaches stop AND triggers E2 RSI_TRAIL -> exit must still fire at bar 521 Open!
    bars_x = bars.iloc[:522].copy()
    bars_x.iloc[520, bars_x.columns.get_loc("Low")] = 5800.0
    trader.bars_df = bars_x.iloc[:521].copy()
    trader.evaluate_latest_bar()
    trader.process_order_queue()
    assert len(calls) == 1

    trader.bars_df = bars_x.iloc[:522].copy()
    trader.evaluate_latest_bar()
    trader.process_order_queue()
    assert len(calls) == 2
    assert calls[1][3] is True  # SELL exit fired
    assert trader._last_engine_exit == "RSI_TRAIL"

