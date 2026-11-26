"""
test_S4003_live.py
==================
Offline unit tests for S4003_live.py (TASKS.md T4.1 verification).
NO IB connection, NO MariaDB writes, NO real orders:
  - doTrade0 is stubbed (records kwargs, never touches IB)
  - test A scripts strategy signals via the injectable prepare_fn
  - test B replays a real MariaDB slice through the real strategyS4003
    (skipped automatically if the DB is unreachable)
"""

import csv
import sys
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
import yaml

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from S4003_live import (  # noqa: E402
    S4003LiveTrade, SIGNAL_LOG_NAME, SIGNAL_LOG_FIELDS,
    DOTRADE0_LOG_NAME, DEBUG_LOG_NAME)
from S4003_strategy import strategyS4003  # noqa: E402
from S4003_walkforward import _simulate_fast  # noqa: E402

ATR = 2.0          # scripted atr14
STOP_PT = 3.0      # scripted max3BarAtr14_1
PM = strategyS4003.profit_mult              # 1.5


class TradeStub:
    """doTrade0 replacement: records every call, returns 1."""

    def __init__(self):
        self.calls = []

    def __call__(self, auto_trade, contract, buy, sell, short, cover,
                 limit_price, stop_loss_price, profit_take_price, num_contracts,
                 ib_controller_tick_size, is_intra_day, is_mkt_order,
                 max_buy_short_slip, max_stp_lmt_slip, symbol_type,
                 *, port, host, client_id, **kw):
        self.calls.append(dict(
            auto_trade=auto_trade,
            buy=buy, sell=sell, short=short, cover=cover,
            limit_price=limit_price, stop_loss_price=stop_loss_price,
            profit_take_price=profit_take_price, num_contracts=num_contracts,
            ib_controller_tick_size=ib_controller_tick_size,
            is_mkt_order=is_mkt_order,
            port=port, host=host, client_id=client_id,
            symbol_type=symbol_type,
            order_timeout_sec=kw.get("orderTimeoutSec")))
        return 1


class QueueIBStub:
    def __init__(self):
        self.order_trades = []
        self.broker_quantity = 0.0
        self.in_callback = False
        self.sleep_calls = []
        self.cancelled = []

    def trades(self):
        return list(self.order_trades)

    def openTrades(self):
        return [trade for trade in self.order_trades
                if trade.orderStatus.status in (
                    "PreSubmitted", "Submitted", "PendingSubmit", "ApiPending")]

    def positions(self):
        return [SimpleNamespace(
            contract=SimpleNamespace(symbol="ES"), position=self.broker_quantity)]

    def cancelOrder(self, order):
        self.cancelled.append(order.orderId)

    def sleep(self, seconds):
        assert not self.in_callback
        self.sleep_calls.append(seconds)


class QueueOrderStub(TradeStub):
    def __init__(self, ib):
        super().__init__()
        self.ib = ib

    def __call__(self, auto_trade, contract, buy, sell, short, cover, *args, **kwargs):
        assert not self.ib.in_callback
        result = super().__call__(auto_trade, contract, buy, sell, short, cover,
                                  *args, **kwargs)
        order_id = len(self.ib.order_trades) + 42
        action = "BUY" if buy or cover else "SELL"
        self.ib.order_trades.append(SimpleNamespace(
            contract=SimpleNamespace(symbol="ES"),
            order=SimpleNamespace(
                orderId=order_id, action=action, totalQuantity=1, parentId=0),
            orderStatus=SimpleNamespace(status="Filled", filled=1, remaining=0),
            fills=[]))
        if buy:
            self.ib.broker_quantity = 1.0
        elif short:
            self.ib.broker_quantity = -1.0
        elif sell or cover:
            self.ib.broker_quantity = 0.0
        return result


def make_config(tmp_path, live_trade):
    return {
        "symbolName": "ES", "futureExchange": "CME", "tableName": "ticker1Min",
        "tradeHost": "127.0.0.1", "tradePort": 4002, "clientId": 7,
        "positionSize": 1, "initCapital": 80000.0, "pointValue": 50.0,
        "liveTrade": live_trade, "isDebug": False, "symbolType": 1,
        "tickSize": 0.25, "isIntraDay": True, "isMktOrder": True,
        "maxNumTickSize4BuyShortSlippage": 4,
        "maxNumTickSize4StpLmtOrderSlippage": 4,
        "outputFolder": str(tmp_path),
    }


def scripted_prepare(signals_by_pos):
    """prepare_fn returning buySig/shortSig at scripted row positions."""

    def _prepare(df):
        out = df.copy()
        out["Open"] = out["open"]
        out["High"] = out["high"]
        out["Low"] = out["low"]
        out["Close"] = out["close"]
        n = len(out)
        out["buySig"] = 0
        out["shortSig"] = 0
        for pos, side in signals_by_pos.items():
            if pos < n:
                out.iloc[pos, out.columns.get_loc(
                    "buySig" if side == "buy" else "shortSig")] = 1
        out["atr14"] = ATR
        out["max3BarAtr14_1"] = STOP_PT
        return out

    return _prepare


def flat_df(n=400, start="2025-08-01 09:00"):
    idx = pd.date_range(start, periods=n, freq="min")
    return pd.DataFrame({"open": 100.0, "high": 100.5, "low": 99.5,
                         "close": 100.0, "volume": 10.0}, index=idx)


def feed(trader, df, upto):
    """Replay one callback, then drain orders as the main event loop does."""
    trader.bars_df = df.iloc[: upto + 1].copy()
    action = trader.evaluate_latest_bar()
    trader.process_order_queue()
    if action is not None and trader.last_order_action is not None:
        action["doTrade0_rs"] = trader.last_order_action["doTrade0_rs"]
        action["order_ids"] = trader.last_order_action["order_ids"]
    return action


def signal_rows(tmp_path):
    with (tmp_path / SIGNAL_LOG_NAME).open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def take_order(trader, event="BUY", buy=1, sell=0, short=0, cover=0):
    action = trader._take(
        event, pd.Timestamp("2025-08-01 10:00"), buy=buy, sell=sell,
        short=short, cover=cover, limit_price=100.25, stop_loss=97.0,
        profit_take=104.5, new_pos=1 if buy else (-1 if short else 0))
    trader.process_order_queue()
    if trader.last_order_action is not None:
        action["doTrade0_rs"] = trader.last_order_action["doTrade0_rs"]
        action["order_ids"] = trader.last_order_action["order_ids"]
    return action


# ---------------------------------------------------------------------------
# A. signal -> doTrade0 flag/price mapping with scripted signals
# ---------------------------------------------------------------------------
def test_mapping_observe_mode(tmp_path):
    stub = TradeStub()
    trader = S4003LiveTrade(make_config(tmp_path, live_trade=False),
                            do_trade_fn=stub,
                            prepare_fn=scripted_prepare({150: "buy", 160: "short"}))
    df = flat_df()

    # --- BUY scripted at row 150: fires when bar 150 is the latest ---
    act = feed(trader, df, 150)
    assert act["event"] == "BUY" and act["pos_after"] == 1
    assert (act["buy"], act["sell"], act["short"], act["cover"]) == (1, 0, 0, 0)
    assert act["limit_price"] == pytest.approx(100.0)                # market at Open
    assert act["stop_loss"] == pytest.approx(100.0 - STOP_PT)        # 97.00
    assert act["profit_take"] == pytest.approx(100.0 + PM * STOP_PT)  # 104.50
    assert stub.calls == []                       # OBSERVE: doTrade0 never called

    # --- SHORT while long, scripted at row 160: force reversal ---
    act = feed(trader, df, 160)
    assert act["event"] == "SHORT+SELL" and act["pos_after"] == -1
    assert (act["buy"], act["sell"], act["short"], act["cover"]) == (0, 1, 1, 0)
    assert act["limit_price"] == pytest.approx(100.0)                # market at Open
    assert act["stop_loss"] == pytest.approx(100.0 + STOP_PT)        # 103.00
    assert act["profit_take"] == pytest.approx(100.0 - PM * STOP_PT)  # 95.50
    assert stub.calls == []

    # --- N-bar stop: short entered at bar 161, stop_period1=15 -> COVER at 175 ---
    act = feed(trader, df, 174)
    assert act is None
    act = feed(trader, df, 175)
    assert act["event"] == "COVER (nbar)" and act["pos_after"] == 0
    assert (act["buy"], act["sell"], act["short"], act["cover"]) == (0, 0, 0, 1)
    assert act["limit_price"] == pytest.approx(100.0)
    assert act["stop_loss"] == 0.0 and act["profit_take"] == 0.0
    assert stub.calls == []

    assert not (tmp_path / SIGNAL_LOG_NAME).exists()
    log = (tmp_path / DEBUG_LOG_NAME).read_text()
    assert "BUY" in log and "SHORT+SELL" in log and "COVER (nbar)" in log
    assert "OBSERVE" in log


def test_mapping_live_mode_calls_doTrade0(tmp_path):
    ib = QueueIBStub()
    stub = QueueOrderStub(ib)
    trader = S4003LiveTrade(make_config(tmp_path, live_trade=True),
                            do_trade_fn=stub,
                            prepare_fn=scripted_prepare({150: "short", 160: "buy"}))
    trader.ib = ib
    df = flat_df()

    act = feed(trader, df, 150)   # SHORT entry (flat)
    assert act["event"] == "SHORT"
    assert (act["buy"], act["sell"], act["short"], act["cover"]) == (0, 0, 1, 0)

    act = feed(trader, df, 160)   # BUY while short -> buy+cover reversal
    assert act["event"] == "BUY+COVER"
    assert (act["buy"], act["sell"], act["short"], act["cover"]) == (1, 0, 0, 1)

    assert len(stub.calls) == 2
    c0, c1 = stub.calls
    assert (c0["short"], c0["cover"]) == (1, 0)
    assert c0["limit_price"] == pytest.approx(100.0)
    assert c0["stop_loss_price"] == pytest.approx(100.0 + STOP_PT)
    assert c0["profit_take_price"] == pytest.approx(100.0 - PM * STOP_PT)
    assert (c1["buy"], c1["cover"]) == (1, 1)
    for c in (c0, c1):
        assert c["auto_trade"] is trader.ib
        assert c["port"] == 4002 and c["host"] == "127.0.0.1"
        assert c["client_id"] == 7 and c["symbol_type"] == 1
        assert c["num_contracts"] == 1
        assert c["ib_controller_tick_size"] == 2500
        assert c["is_mkt_order"] is True
        assert c["order_timeout_sec"] == 300
    assert strategyS4003.entry_price_mode == "market"
    assert strategyS4003.num_contracts == 1
    assert strategyS4003.initial_capital == 80000.0
    assert strategyS4003.point_value == 50.0

    rows = signal_rows(tmp_path)
    assert [row["signalName"] for row in rows] == ["SHORT", "COVER", "BUY"]
    assert all(row["type"] == "PLACE_ORDER" for row in rows)
    assert all(row["returnCode"] == "1" for row in rows)
    assert rows[1]["stopLossPrice"] == "0.0"
    assert rows[1]["profitTakePrice"] == "0.0"
    log = (tmp_path / DEBUG_LOG_NAME).read_text()
    assert "mode=LIVE" in log and "doTrade0Result=1" in log
    assert '"autoTrade": "QueueIBStub"' in log


def two_day_df(n1=200, n2=200):
    """Two trading days of flat 1-min bars (Fri + Mon), for gateTake tests."""
    idx = pd.date_range("2025-08-01 09:00", periods=n1, freq="min").append(
        pd.date_range("2025-08-04 09:00", periods=n2, freq="min"))
    return pd.DataFrame({"open": 100.0, "high": 100.5, "low": 99.5,
                         "close": 100.0, "volume": 10.0}, index=idx)


def test_gate_take_false_suppresses_entries_but_not_exits(tmp_path):
    """gateTake=false (daily WF gate): today's entries are suppressed;
    positions entered on earlier days keep their exits."""
    stub = TradeStub()
    cfg = make_config(tmp_path, live_trade=False)
    cfg["gateTake"] = True
    trader = S4003LiveTrade(cfg, do_trade_fn=stub,
                            prepare_fn=scripted_prepare({190: "buy", 260: "short"}))
    df = two_day_df()      # day 1 = rows 0..199 (Fri), day 2 = 200..399 (Mon)

    act = feed(trader, df, 190)          # Fri 12:10: BUY taken (gateTake=true)
    assert act["event"] == "BUY" and act["pos_after"] == 1

    trader.gate_take = False             # daily gate says skip Monday
    act = feed(trader, df, 204)          # Mon 09:04: long still open
    assert act is None
    act = feed(trader, df, 205)          # Mon 09:05: n1=15 nbar exit still runs
    assert act["event"] == "SELL (nbar)" and act["pos_after"] == 0
    assert (act["buy"], act["sell"], act["short"], act["cover"]) == (0, 1, 0, 0)

    act = feed(trader, df, 260)          # Mon 10:00: SHORT signal suppressed
    assert act is None
    assert trader.position == 0          # engine stayed flat, no ghost trade
    assert stub.calls == []              # OBSERVE: doTrade0 never called
    log = (tmp_path / DEBUG_LOG_NAME).read_text()
    assert "gateTake=false" in log       # suppression is signal-logged


def test_debug_log_redirect(tmp_path):
    S4003LiveTrade(make_config(tmp_path, live_trade=False), do_trade_fn=TradeStub())
    import ibAutotrade
    assert ibAutotrade.LOG_FILE == str(tmp_path / DOTRADE0_LOG_NAME)


def test_startup_contract_identity_goes_to_console_and_debug_log(tmp_path, capsys):
    cfg = make_config(tmp_path, live_trade=False)
    cfg["isDebug"] = True
    trader = S4003LiveTrade(cfg, do_trade_fn=TradeStub())
    trader.contract = SimpleNamespace(
        localSymbol="ESZ6", lastTradeDateOrContractMonth="20261218",
        exchange="CME", currency="USD")
    trader.ib = SimpleNamespace(reqContractDetails=lambda contract: [
        SimpleNamespace(longName="E-mini S&P 500")])

    trader.log_contract_identity()

    expected = ("IB contract fullName=[E-mini S&P 500];localSymbol=[ESZ6];"
                "expiry=[20261218];exchange=[CME];currency=[USD]")
    assert expected in capsys.readouterr().out
    assert expected in (tmp_path / DEBUG_LOG_NAME).read_text()
    assert not (tmp_path / SIGNAL_LOG_NAME).exists()


def test_trade_debug_log_writes_warmup_and_order_details(tmp_path):
    cfg = make_config(tmp_path, live_trade=False)
    cfg["isDebug"] = True
    trader = S4003LiveTrade(cfg, do_trade_fn=TradeStub(),
                            prepare_fn=scripted_prepare({150: "buy"}))
    df = flat_df()

    assert feed(trader, df, 10) is None
    act = feed(trader, df, 150)
    assert act["event"] == "BUY"

    lines = (tmp_path / DEBUG_LOG_NAME).read_text().splitlines()
    assert len(lines) == 3
    assert "HOLD (warm-up)" in lines[0]
    assert "OHLCV=" in lines[0] and '"open": 100.0' in lines[0]
    assert '"event": "NONE"' in lines[0]
    assert '"doTrade0Result": "NOT_CALLED"' in lines[0]
    assert "positionBefore=[0];positionAfter=[0]" in lines[0]
    assert "order event=[BUY]" in lines[1]
    assert '"autoTrade": null' in lines[1]
    assert '"isMktOrder": true' in lines[1]
    assert '"ibControllerTickSize": 2500' in lines[1]
    assert f"bar=[{trader._log_timestamp(df.index[150])}]" in lines[2]
    assert '"event": "BUY"' in lines[2]
    assert '"buy": 1' in lines[2]
    assert '"sell": 0' in lines[2]
    assert '"short": 0' in lines[2]
    assert '"cover": 0' in lines[2]
    assert '"numContracts": 1' in lines[2]
    assert '"doTrade0Result": "SKIPPED"' in lines[2]
    assert "positionBefore=[0];positionAfter=[1]" in lines[2]


def test_trade_debug_log_disabled(tmp_path):
    trader = S4003LiveTrade(make_config(tmp_path, live_trade=False),
                            do_trade_fn=TradeStub(),
                            prepare_fn=scripted_prepare({150: "buy"}))
    feed(trader, flat_df(), 150)
    log = (tmp_path / DEBUG_LOG_NAME).read_text()
    assert "order event=[BUY]" in log
    assert "OHLCV=" not in log
    assert not (tmp_path / SIGNAL_LOG_NAME).exists()


def test_trade_debug_log_writes_has_new_bar_event(tmp_path):
    cfg = make_config(tmp_path, live_trade=False)
    cfg["isDebug"] = True
    trader = S4003LiveTrade(cfg, do_trade_fn=TradeStub())
    trader.maybe_reload_config = lambda: None
    trader.evaluate_latest_bar = lambda: None
    trader.maybe_flush_db = lambda: None
    bar = SimpleNamespace(
        date=pd.Timestamp("2025-08-01 09:00"), open=100.0, high=100.5,
        low=99.5, close=100.0, volume=10.0)

    trader.on_bar_update([bar], False)
    assert not (tmp_path / DEBUG_LOG_NAME).exists()

    trader.on_bar_update([bar], True)
    lines = (tmp_path / DEBUG_LOG_NAME).read_text().splitlines()
    assert len(lines) == 1
    assert "hasNewBar=True;bar=[2025-08-01 09:00:00-04:00]" in lines[0]


def test_non_stream_ib_rejection_is_operational_when_debug_disabled(tmp_path):
    trader = S4003LiveTrade(
        make_config(tmp_path, live_trade=False), do_trade_fn=TradeStub())
    contract = SimpleNamespace(localSymbol="ESZ6")

    trader.on_ib_error(55, 201, "Order rejected", contract)

    log = (tmp_path / DEBUG_LOG_NAME).read_text()
    assert "reqId=[55]" in log
    assert "code=[201]" in log
    assert "message=[Order rejected]" in log
    assert "ESZ6" in log
    assert not (tmp_path / SIGNAL_LOG_NAME).exists()


# ---------------------------------------------------------------------------
# B. real strategy + real MariaDB slice, bar-by-bar replay, stubbed doTrade0
# ---------------------------------------------------------------------------
def test_real_strategy_db_replay(tmp_path):
    pytest.importorskip("mysql.connector")
    try:
        from VS_6004_GetDataFromMariaDb import load_1Min_data_from_db
        df = load_1Min_data_from_db("ES", "2025-08-01 00:00:00",
                                    "2025-08-01 23:59:59")
    except Exception as e:
        pytest.skip(f"MariaDB unreachable: {e}")
    if len(df) < 500:
        pytest.skip("not enough bars in DB slice")

    stub = TradeStub()
    trader = S4003LiveTrade(make_config(tmp_path, live_trade=False),
                            do_trade_fn=stub)  # real strategyS4003._prepare
    actions = []
    step = 200
    trader.bars_df = df.iloc[:step].copy()
    for k in range(step, len(df)):
        trader.bars_df = df.iloc[: k + 1]
        act = trader.evaluate_latest_bar()
        if act:
            actions.append(act)

    events = [a["event"] for a in actions]
    print(f"\nDB replay: {len(df)} bars, {len(actions)} events: {events}")
    assert len(actions) > 0, "real strategy produced no events on the DB slice"
    assert stub.calls == [], "doTrade0 called in OBSERVE mode"
    # every event mapped to exactly one side
    for a in actions:
        assert sum([a["buy"], a["sell"], a["short"], a["cover"]]) >= 1
    log = (tmp_path / DEBUG_LOG_NAME).read_text()
    for a in actions:
        assert a["event"].split(" ")[0] in log


# ---------------------------------------------------------------------------
# C. FR-6 init gap backfill (IB -> df + ticker1Min), stubbed fetch/save
# ---------------------------------------------------------------------------
def _gap_fetch_result(symbol, start_dt, n=5):
    """Fake ibMarketData.getAllTypesTicketDataWithTimeFromIB result: n 1-min
    bars starting at start_dt, in the (date, time, ...) ingest output shape."""
    idx = pd.date_range(start_dt, periods=n, freq="min")
    return pd.DataFrame({
        "datetime": idx.strftime("%m/%d/%Y %H:%M"),
        "date": idx.strftime("%Y-%m-%d"),
        "time": idx.strftime("%H:%M:%S"),
        "open": 101.0, "high": 101.5, "low": 100.5, "close": 101.0,
        "volume": 5.0, "symbolName": symbol,
    }, index=idx.strftime("%Y-%m-%d %H:%M:%S"))


def test_backfill_gap_fills_df_and_db(tmp_path):
    saved = []
    fetched = []

    def fetch_stub(conn1, symbolName, startDate, startTime, endDate, endTime,
                   **kw):
        fetched.append(dict(startDate=startDate, startTime=startTime,
                            endDate=endDate, endTime=endTime))
        start_dt = pd.Timestamp(f"{startDate} {startTime[:2]}:{startTime[2:]}")
        end_dt = pd.Timestamp(f"{endDate} {endTime[:2]}:{endTime[2:]}")
        n = int((end_dt - start_dt).total_seconds() // 60) + 1
        return _gap_fetch_result(symbolName, start_dt, n)

    trader = S4003LiveTrade(make_config(tmp_path, live_trade=False),
                            do_trade_fn=TradeStub(),
                            fetch_history_fn=fetch_stub,
                            save_df_fn=lambda df, **kw: saved.append((df, kw)))
    now = pd.Timestamp("2025-08-01 10:20:30")      # prev minute = 10:19
    # in-memory df ends at 10:15 -> gap 10:16..10:19 (4 bars)
    trader.bars_df = flat_df(n=76, start="2025-08-01 09:00")
    assert trader.bars_df.index.max() == pd.Timestamp("2025-08-01 10:15")
    trader.ib = object()                            # any non-None connection

    n = trader.backfill_gap_from_ib(now=now)
    assert n == 4
    assert trader.bars_df.index.max() == pd.Timestamp("2025-08-01 10:19")
    assert len(trader.bars_df) == 80
    # saved to DB with the ingest output shape and the configured table
    assert len(saved) == 1 and saved[0][1]["tableName"] == "ticker1Min"
    assert saved[0][1]["isOverride"] is True
    for col in ("symbolName", "date", "time", "open", "high", "low",
                "close", "volume"):
        assert col in saved[0][0].columns
    assert fetched[0]["startDate"] == "20250801" and fetched[0]["startTime"] == "1016"
    assert fetched[0]["endDate"] == "20250801" and fetched[0]["endTime"] == "1019"


def test_backfill_gap_not_needed_when_current(tmp_path):
    fetched = []
    trader = S4003LiveTrade(make_config(tmp_path, live_trade=False),
                            do_trade_fn=TradeStub(),
                            fetch_history_fn=lambda *a, **k: fetched.append(1),
                            save_df_fn=lambda df, **kw: None)
    trader.bars_df = flat_df(n=76, start="2025-08-01 09:00")   # last bar 10:15
    trader.ib = object()
    assert trader.backfill_gap_from_ib(
        now=pd.Timestamp("2025-08-01 10:15:45")) == 0           # prev min 10:14 < last
    assert trader.backfill_gap_from_ib(
        now=pd.Timestamp("2025-08-01 10:16:05")) == 0           # prev min 10:15 == last
    assert trader._prev_minute_et(
        pd.Timestamp("2025-08-01 14:16:05", tz="UTC")) == pd.Timestamp("2025-08-01 10:15")
    assert fetched == []


# ---------------------------------------------------------------------------
# D. FR-6 periodic flush: last 12 minutes, current minute bar excluded
# ---------------------------------------------------------------------------
def test_flush_recent_bars_window(tmp_path):
    saved = []
    trader = S4003LiveTrade(make_config(tmp_path, live_trade=False),
                            do_trade_fn=TradeStub(),
                            save_df_fn=lambda df, **kw: saved.append(df) or len(df))
    trader.bars_df = flat_df(n=31, start="2025-08-01 09:50")    # 09:50..10:20
    n = trader.flush_recent_bars_to_db(now=pd.Timestamp("2025-08-01 10:20:30"))
    assert n == 12                                               # 10:08..10:19
    assert len(saved) == 1
    df = saved[0]
    assert df["date"].iloc[0] == "2025-08-01"
    assert df["time"].iloc[0] == "10:08:00"
    assert df["time"].iloc[-1] == "10:19:00"                     # 10:20 excluded
    assert (df["symbolName"] == "ES").all()


def test_maybe_flush_db_cadence(tmp_path):
    saved = []
    trader = S4003LiveTrade(make_config(tmp_path, live_trade=False),
                            do_trade_fn=TradeStub(),
                            save_df_fn=lambda df, **kw: saved.append(df) or len(df))
    trader.bars_df = flat_df(n=31, start="2025-08-01 09:50")
    t0 = pd.Timestamp("2025-08-01 10:20:30")
    trader.maybe_flush_db(now=t0)    # first call flushes
    trader.maybe_flush_db(now=t0 + pd.Timedelta(minutes=3))   # within 8 min -> skipped
    assert len(saved) == 1
    trader.maybe_flush_db(now=t0 + pd.Timedelta(minutes=9))   # timer elapsed -> flush
    assert len(saved) == 2


def test_backfill_single_minute_gap_trims_overfetch(tmp_path):
    saved = []
    fetched = []

    def fetch_stub(conn1, symbolName, startDate, startTime, endDate, endTime,
                   **kw):
        fetched.append(dict(endDate=endDate, endTime=endTime))
        start_dt = pd.Timestamp(f"{startDate} {startTime[:2]}:{startTime[2:]}")
        return _gap_fetch_result(symbolName, start_dt, 2)

    trader = S4003LiveTrade(make_config(tmp_path, live_trade=False),
                            do_trade_fn=TradeStub(),
                            fetch_history_fn=fetch_stub,
                            save_df_fn=lambda df, **kw: saved.append((df, kw)))
    trader.bars_df = flat_df(n=79, start="2025-08-01 09:00")  # last bar 10:18
    trader.ib = object()

    n = trader.backfill_gap_from_ib(now=pd.Timestamp("2025-08-01 10:20:30"))
    assert n == 1
    assert fetched[0]["endTime"] == "1020"  # ingest helper needs a non-zero range
    assert trader.bars_df.index.max() == pd.Timestamp("2025-08-01 10:19")
    assert len(saved) == 1 and len(saved[0][0]) == 1
    assert saved[0][0]["time"].iloc[0] == "10:19:00"


def test_flush_recent_bars_accepts_utc_timestamp(tmp_path):
    saved = []
    trader = S4003LiveTrade(make_config(tmp_path, live_trade=False),
                            do_trade_fn=TradeStub(),
                            save_df_fn=lambda df, **kw: saved.append(df) or len(df))
    trader.bars_df = flat_df(n=31, start="2025-08-01 09:50")
    now_utc = pd.Timestamp("2025-08-01 14:20:30", tz="UTC")  # 10:20:30 ET (EDT)
    assert trader.flush_recent_bars_to_db(now=now_utc) == 12
    assert saved[0]["time"].iloc[-1] == "10:19:00"


def test_tick_size_drives_ib_controller_tick_size(tmp_path):
    cfg = make_config(tmp_path, live_trade=False)
    cfg["tickSize"] = 0.5
    cfg["ibControllerTickSize"] = 9999
    trader = S4003LiveTrade(cfg, do_trade_fn=TradeStub())
    assert trader.ib_controller_tick_size == 5000


def test_execution_details_saved_and_deferred_until_order_registration(tmp_path):
    saved = []
    trader = S4003LiveTrade(
        make_config(tmp_path, live_trade=False), do_trade_fn=TradeStub(),
        save_execution_fn=lambda record, **kw: saved.append((record, kw)) or 1)
    trader.submitted_order_ids.add(42)
    contract = SimpleNamespace(symbol="ES")
    trade = SimpleNamespace(contract=contract)
    execution = SimpleNamespace(
        orderId=42, execId="EXEC-42", time=pd.Timestamp("2025-08-01 14:30", tz="UTC"),
        side="BOT", shares=1, price=6000.25, exchange="CME", acctNumber="DU123")
    fill = SimpleNamespace(execution=execution, contract=contract)

    record = trader.on_exec_details(trade, fill)
    assert record["strategy"] == "S4003"
    assert record["executionTimeUtc"] == pd.Timestamp("2025-08-01 14:30").to_pydatetime()
    assert len(saved) == 1
    assert saved[0][1]["tableName"] == "tradeExecution"
    assert saved[0][0]["side"] == "BOT" and saved[0][0]["quantity"] == 1.0

    assert trader.on_exec_details(trade, fill) is None  # duplicate execId
    assert len(saved) == 1

    pending_execution = SimpleNamespace(
        orderId=43, execId="EXEC-43", time=pd.Timestamp("2025-08-01 14:31", tz="UTC"),
        side="SLD", shares=1, price=6001.25, exchange="CME", acctNumber="DU123")
    pending_fill = SimpleNamespace(execution=pending_execution, contract=contract)
    trader.on_exec_details(trade, pending_fill)
    assert len(saved) == 1 and 43 in trader.pending_executions

    trader.ib = SimpleNamespace(
        trades=lambda: [SimpleNamespace(order=SimpleNamespace(orderId=43))])
    assert trader._register_new_orders(before=set()) == [43]
    assert len(saved) == 2 and saved[1][0]["execId"] == "EXEC-43"
    assert 43 not in trader.pending_executions


class ResultTradeStub(TradeStub):
    def __init__(self, result):
        super().__init__()
        self.result = result

    def __call__(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def test_place_order_csv_schema_and_legacy_rotation(tmp_path):
    legacy = tmp_path / SIGNAL_LOG_NAME
    legacy.write_text("old;free;text\n", encoding="utf-8")
    orders = []

    def place_order(*args, **kwargs):
        orders.append(SimpleNamespace(order=SimpleNamespace(orderId=42)))
        return 1

    trader = S4003LiveTrade(
        make_config(tmp_path, live_trade=True), do_trade_fn=place_order)
    trader.ib = SimpleNamespace(trades=lambda: orders)

    take_order(trader)

    rotated = list(tmp_path.glob("S4003_live_signals_legacy_*.log"))
    assert len(rotated) == 1
    assert rotated[0].read_text() == "old;free;text\n"
    with legacy.open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        assert reader.fieldnames == list(SIGNAL_LOG_FIELDS)
        rows = list(reader)
    assert len(rows) == 1 and all(len(row) == 17 for row in rows)
    row = rows[0]
    assert row["programName"] == "S4003_live.py"
    assert row["symbolName"] == "ES"
    assert row["signalName"] == "BUY" and row["type"] == "PLACE_ORDER"
    assert row["limitPrice"] == "100.25"
    assert row["stopLossPrice"] == "97.0"
    assert row["profitTakePrice"] == "104.5"
    assert row["numContracts"] == "1" and row["returnCode"] == "1"
    assert row["fillPrice"] == row["commission"] == ""
    assert row["orderId"] == "42" and row["parentOrderId"] == row["execId"] == ""
    assert row["bidPrice"] == row["askPrice"] == ""
    assert pd.Timestamp(row["dateTime"]).tzinfo is not None


@pytest.mark.parametrize("result,expected", [(0, "0"), (RuntimeError("rejected"), "-1")])
def test_place_order_records_failure_return_codes(tmp_path, result, expected):
    trader = S4003LiveTrade(
        make_config(tmp_path, live_trade=True), do_trade_fn=ResultTradeStub(result))
    trader.ib = object()

    take_order(trader)

    rows = signal_rows(tmp_path)
    assert len(rows) == 1 and rows[0]["returnCode"] == expected
    if expected == "-1":
        assert "doTrade0 ERROR" in (tmp_path / DEBUG_LOG_NAME).read_text()


def test_long_to_short_reversal_writes_exit_then_entry(tmp_path):
    trader = S4003LiveTrade(
        make_config(tmp_path, live_trade=True), do_trade_fn=TradeStub())
    trader.ib = object()

    take_order(trader, event="SHORT+SELL", buy=0, sell=1, short=1)

    rows = signal_rows(tmp_path)
    assert [row["signalName"] for row in rows] == ["SELL", "SHORT"]
    assert rows[0]["stopLossPrice"] == rows[0]["profitTakePrice"] == "0.0"
    assert rows[1]["stopLossPrice"] == "97.0"
    assert rows[1]["profitTakePrice"] == "104.5"


def test_friday_flatten_exit_writes_place_order(tmp_path):
    trader = S4003LiveTrade(
        make_config(tmp_path, live_trade=True), do_trade_fn=TradeStub())
    trader.ib = object()

    trader._exit_order("Long", "friday_flatten", pd.Timestamp("2025-08-01 16:55"), 100.25)
    trader.process_order_queue()

    rows = signal_rows(tmp_path)
    assert len(rows) == 1
    assert rows[0]["signalName"] == "SELL"
    assert rows[0]["type"] == "PLACE_ORDER"
    assert rows[0]["stopLossPrice"] == rows[0]["profitTakePrice"] == "0.0"


def make_execution_fill(exec_id="EXEC-1", order_id=42, side="BOT", quantity=1.0,
                        price=6000.25, when="2025-08-01 14:30", commission=1.25,
                        parent_id=0, action=None, order_type=None):
    contract = SimpleNamespace(symbol="ES")
    execution = SimpleNamespace(
        orderId=order_id, execId=exec_id,
        time=pd.Timestamp(when, tz="UTC"), side=side, shares=quantity,
        price=price, exchange="CME", acctNumber="DU123")
    commission_report = (None if commission is None
                         else SimpleNamespace(commission=commission))
    fill = SimpleNamespace(
        execution=execution, contract=contract, quantity=quantity, price=price,
        commissionReport=commission_report)
    trade = SimpleNamespace(
        contract=contract,
        order=SimpleNamespace(
            orderId=order_id, parentId=parent_id, action=action,
            orderType=order_type),
        fills=[fill])
    return trade, fill


class QuoteIBStub:
    def __init__(self, order_trades=(), quotes=()):
        self.order_trades = order_trades
        self.quotes = list(quotes)
        self.quote_calls = []
        self.cancel_calls = []
        self.sleep_calls = []

    def trades(self):
        return list(self.order_trades)

    def reqMktData(self, contract, generic_ticks, snapshot, regulatory):
        call_index = len(self.quote_calls)
        self.quote_calls.append(contract)
        quote = (self.quotes[min(call_index, len(self.quotes) - 1)]
                 if self.quotes else (float("nan"), float("nan")))
        if isinstance(quote, Exception):
            raise quote
        return SimpleNamespace(bid=quote[0], ask=quote[1])

    def cancelMktData(self, contract):
        self.cancel_calls.append(contract)

    def sleep(self, seconds):
        self.sleep_calls.append(seconds)


def make_order_trade(order_id, action="BUY", quantity=1.0, parent_id=0,
                     status="Submitted", filled=0.0, fills=()):
    return SimpleNamespace(
        contract=SimpleNamespace(symbol="ES"),
        order=SimpleNamespace(
            orderId=order_id, action=action, totalQuantity=quantity,
            parentId=parent_id),
        orderStatus=SimpleNamespace(
            status=status, filled=filled, remaining=quantity - filled),
        fills=list(fills))


def make_quote_trader(tmp_path, ib, do_trade_fn=None, saved=None):
    def save_execution(record, **kwargs):
        if saved is not None:
            saved.append(record)
        return 1

    trader = S4003LiveTrade(
        make_config(tmp_path, live_trade=True),
        do_trade_fn=do_trade_fn or TradeStub(), save_execution_fn=save_execution)
    trader.ib = ib
    trader.contract = SimpleNamespace(symbol="ES", localSymbol="ES")
    trader.quote_wait_sec = 0.0
    return trader


def test_place_and_fill_capture_fresh_quotes_after_order_placement(tmp_path):
    orders = []
    ib = QuoteIBStub(orders, [(6500.0, 6500.25), (6501.0, 6501.25)])
    saved = []

    def place_order(*args, **kwargs):
        assert ib.quote_calls == []
        orders.extend([
            make_order_trade(42, action="BUY"),
            make_order_trade(43, action="SELL", parent_id=42),
            make_order_trade(44, action="SELL", parent_id=42)])
        return 1

    trader = make_quote_trader(tmp_path, ib, place_order, saved)
    action = take_order(trader)
    assert action["order_ids"] == [42, 43, 44]

    trade, fill = make_execution_fill(order_id=42)
    trader.on_exec_details(trade, fill)
    trader.process_signal_log_queue()

    rows = signal_rows(tmp_path)
    assert [row["type"] for row in rows] == ["PLACE_ORDER", "FILL_ORDER"]
    assert (rows[0]["bidPrice"], rows[0]["askPrice"]) == ("6500.0", "6500.25")
    assert (rows[1]["bidPrice"], rows[1]["askPrice"]) == ("6501.0", "6501.25")
    assert len(ib.quote_calls) == 2
    assert ib.cancel_calls == [trader.contract, trader.contract]
    assert len(saved) == 1


def test_reversal_captures_a_quote_for_each_placement_leg(tmp_path):
    orders = []
    ib = QuoteIBStub(orders, [(100.0, 100.25), (101.0, 101.25)])

    def place_order(*args, **kwargs):
        orders.append(make_order_trade(50, action="BUY", quantity=2.0))
        return 1

    trader = make_quote_trader(tmp_path, ib, place_order)
    take_order(trader, event="BUY+COVER", buy=1, cover=1)

    rows = signal_rows(tmp_path)
    assert [row["signalName"] for row in rows] == ["COVER", "BUY"]
    assert [row["bidPrice"] for row in rows] == ["100.0", "101.0"]
    assert [row["askPrice"] for row in rows] == ["100.25", "101.25"]
    assert len(ib.quote_calls) == len(ib.cancel_calls) == 2


def test_pre_17_column_csv_header_is_rotated(tmp_path):
    old_fields = SIGNAL_LOG_FIELDS[:-1]
    old_content = ",".join(old_fields) + "\n" + ",".join(["old"] * len(old_fields)) + "\n"
    signal_path = tmp_path / SIGNAL_LOG_NAME
    signal_path.write_text(old_content, encoding="utf-8")
    trader = make_quote_trader(tmp_path, QuoteIBStub())

    trader.write_signal_log("BUY", "PLACE_ORDER")

    rotated = list(tmp_path.glob("S4003_live_signals_legacy_*.log"))
    assert len(rotated) == 1 and rotated[0].read_text() == old_content
    with signal_path.open(newline="", encoding="utf-8") as fh:
        assert csv.DictReader(fh).fieldnames == list(SIGNAL_LOG_FIELDS)


@pytest.mark.parametrize("status", ["Cancelled", "ApiCancelled", "Inactive"])
def test_unfilled_cancellation_is_logged_once_for_any_terminal_status(tmp_path, status):
    ib = QuoteIBStub(quotes=[(6499.75, 6500.0)])
    saved = []
    trader = make_quote_trader(tmp_path, ib, saved=saved)
    trader.submitted_order_ids.add(42)
    trade = make_order_trade(42, action="BUY", status=status)
    ib.order_trades = [trade]

    trader.on_order_status(trade)
    trader.on_order_status(trade)
    trader._reconcile_order_statuses()
    trader.process_signal_log_queue()

    rows = signal_rows(tmp_path)
    assert len(rows) == 1
    row = rows[0]
    assert row["type"] == "CANCELLED_ORDER" and row["signalName"] == "BUY"
    assert row["numContracts"] == "1.0" and row["orderId"] == "42"
    assert row["parentOrderId"] == row["execId"] == ""
    assert (row["bidPrice"], row["askPrice"]) == ("6499.75", "6500.0")
    assert all(row[field] == "" for field in (
        "limitPrice", "stopLossPrice", "profitTakePrice", "returnCode",
        "fillPrice", "commission"))
    assert saved == [] and len(ib.quote_calls) == 1
    assert trader.logged_cancelled_order_ids == {42}


def test_bracket_child_cancellation_uses_entry_exit_action(tmp_path):
    parent = make_order_trade(42, action="BUY")
    child = make_order_trade(43, action="SELL", parent_id=42)
    ib = QuoteIBStub([parent, child], [(6000.0, 6000.25)])
    trader = make_quote_trader(tmp_path, ib)
    assert trader._register_new_orders(set(), ["BUY"]) == [42, 43]

    child.orderStatus.status = "Cancelled"
    trader.on_order_status(child)
    trader.process_signal_log_queue()

    rows = signal_rows(tmp_path)
    assert len(rows) == 1
    assert rows[0]["type"] == "CANCELLED_ORDER"
    assert rows[0]["signalName"] == "SELL" and rows[0]["orderId"] == "43"


def test_cancellation_before_registration_is_deferred(tmp_path):
    trade = make_order_trade(52, action="SELL", status="Cancelled")
    ib = QuoteIBStub([trade], [(6000.0, 6000.25)])
    trader = make_quote_trader(tmp_path, ib)

    trader.on_order_status(trade)
    assert 52 in trader.pending_cancellations
    assert not (tmp_path / SIGNAL_LOG_NAME).exists()

    trader._register_new_orders(set(), ["SHORT"])
    trader.process_signal_log_queue()

    rows = signal_rows(tmp_path)
    assert len(rows) == 1 and rows[0]["type"] == "CANCELLED_ORDER"
    assert rows[0]["signalName"] == "SHORT" and rows[0]["orderId"] == "52"
    assert 52 not in trader.pending_cancellations


def test_partially_filled_cancellation_does_not_write_cancelled_order(tmp_path):
    _, fill = make_execution_fill(quantity=0.5)
    trade = make_order_trade(
        42, action="BUY", status="Cancelled", filled=0.5, fills=[fill])
    ib = QuoteIBStub([trade], [(6000.0, 6000.25)])
    trader = make_quote_trader(tmp_path, ib)
    trader.submitted_order_ids.add(42)

    trader.on_order_status(trade)
    trader._reconcile_order_statuses()

    assert not (tmp_path / SIGNAL_LOG_NAME).exists()
    assert ib.quote_calls == []
    assert "cancelled order had fill(s)" in (tmp_path / DEBUG_LOG_NAME).read_text()


def test_unavailable_quote_is_bounded_blank_and_cleaned_up(tmp_path):
    ib = QuoteIBStub(quotes=[(6500.0, float("nan"))])
    trader = make_quote_trader(tmp_path, ib)
    trader.quote_wait_sec = 0.3
    trader.quote_poll_sec = 0.1

    trader.write_signal_log("BUY", "PLACE_ORDER")

    rows = signal_rows(tmp_path)
    assert rows[0]["bidPrice"] == "6500.0" and rows[0]["askPrice"] == ""
    assert len(ib.sleep_calls) == 2
    assert len(ib.cancel_calls) == 1
    log = (tmp_path / DEBUG_LOG_NAME).read_text()
    assert "signal quote unavailable for PLACE_ORDER" in log
    assert "askPrice" in log


def test_quote_request_failure_still_writes_record_and_cleans_up(tmp_path):
    ib = QuoteIBStub(quotes=[RuntimeError("market data unavailable")])
    trader = make_quote_trader(tmp_path, ib)

    trader.write_signal_log("BUY", "FILL_ORDER")

    rows = signal_rows(tmp_path)
    assert len(rows) == 1
    assert rows[0]["bidPrice"] == rows[0]["askPrice"] == ""
    assert len(ib.cancel_calls) == 1
    assert "market data unavailable" in (tmp_path / DEBUG_LOG_NAME).read_text()


def test_fill_order_event_driven_partial_dedup_and_dst(tmp_path):
    saved = []
    trader = S4003LiveTrade(
        make_config(tmp_path, live_trade=False), do_trade_fn=TradeStub(),
        save_execution_fn=lambda record, **kw: saved.append(record) or 1)
    trader.submitted_order_ids.add(42)
    trade, fill = make_execution_fill(quantity=0.5)
    trader.on_exec_details(trade, fill)
    trader.ib = SimpleNamespace(trades=lambda: [trade])

    trader._reconcile_executions()
    second_trade, second_fill = make_execution_fill(
        exec_id="EXEC-2", side="SLD", quantity=0.5, price=6001.25,
        when="2025-08-01 14:31", commission=0.0)
    trader.on_exec_details(second_trade, second_fill)
    trader.process_signal_log_queue()

    rows = signal_rows(tmp_path)
    assert len(rows) == 2 and len(saved) == 2
    first, second = rows
    assert first["signalName"] == "BUY" and second["signalName"] == "SELL"
    assert first["type"] == second["type"] == "FILL_ORDER"
    assert first["numContracts"] == second["numContracts"] == "0.5"
    assert first["fillPrice"] == "6000.25" and second["fillPrice"] == "6001.25"
    assert first["commission"] == "1.25" and second["commission"] == "0.0"
    assert first["orderId"] == second["orderId"] == "42"
    assert first["parentOrderId"] == second["parentOrderId"] == "42"
    assert first["execId"] == "EXEC-1" and second["execId"] == "EXEC-2"
    assert first["dateTime"] == "2025-08-01 10:30:00-04:00"
    assert first["limitPrice"] == first["stopLossPrice"] == ""
    assert first["profitTakePrice"] == first["returnCode"] == ""


@pytest.mark.parametrize(("action", "side"), [
    ("BUY", "BOT"), ("SHORT", "SLD"), ("SELL", "SLD"), ("COVER", "BOT")])
def test_parent_fill_writes_own_order_id_as_parent(tmp_path, action, side):
    trader = make_quote_trader(tmp_path, QuoteIBStub())
    trader.submitted_order_ids.add(42)
    trade, fill = make_execution_fill(action=action, side=side)

    trader.on_exec_details(trade, fill)
    trader.process_signal_log_queue()

    row = signal_rows(tmp_path)[0]
    assert row["type"] == "FILL_ORDER"
    assert row["orderId"] == row["parentOrderId"] == "42"


@pytest.mark.parametrize(("parent_action", "child_action", "side"), [
    ("BUY", "SELL", "SLD"), ("SHORT", "BUY", "BOT")])
@pytest.mark.parametrize(("role", "order_type", "child_id"), [
    ("stop_loss", "STP", 303), ("profit_take", "LMT", 304)])
def test_bracket_child_fill_writes_actual_parent_id(
        tmp_path, parent_action, child_action, side, role, order_type, child_id):
    trader = make_quote_trader(tmp_path, QuoteIBStub())
    trader.submitted_order_ids.add(child_id)
    trade, fill = make_execution_fill(
        order_id=child_id, parent_id=302, action=child_action, side=side,
        order_type=order_type)

    trader.on_exec_details(trade, fill)
    trader.process_signal_log_queue()

    row = signal_rows(tmp_path)[0]
    assert row["type"] == "FILL_ORDER"
    assert row["orderId"] == str(child_id)
    assert row["parentOrderId"] == "302"


def test_child_fill_parent_id_survives_deferred_registration(tmp_path):
    ib = QuoteIBStub()
    trader = make_quote_trader(tmp_path, ib)
    trade, fill = make_execution_fill(
        order_id=304, parent_id=302, action="BUY", side="BOT", order_type="LMT")

    trader.on_exec_details(trade, fill)
    assert 304 in trader.pending_executions
    assert not (tmp_path / SIGNAL_LOG_NAME).exists()

    ib.order_trades = [make_order_trade(304, action="BUY", parent_id=302)]
    trader._register_new_orders(set(), ["SHORT"])
    trader.process_signal_log_queue()

    row = signal_rows(tmp_path)[0]
    assert row["orderId"] == "304" and row["parentOrderId"] == "302"
    assert 304 not in trader.pending_executions


def test_fill_order_db_failure_missing_commission_and_late_report(tmp_path):
    save_attempts = []

    def failing_save(record, **kw):
        save_attempts.append(record)
        raise RuntimeError("DB unavailable")

    trader = S4003LiveTrade(
        make_config(tmp_path, live_trade=False), do_trade_fn=TradeStub(),
        save_execution_fn=failing_save)
    trader.submitted_order_ids.add(42)
    trade, fill = make_execution_fill(
        when="2025-01-15 14:30", commission=None)
    trader.on_exec_details(trade, fill)
    late_trade, late_fill = make_execution_fill(
        when="2025-01-15 14:30", commission=2.5)

    trader.on_exec_details(late_trade, late_fill)
    trader.ib = SimpleNamespace(trades=lambda: [trade])
    trader._reconcile_executions()
    trader.process_signal_log_queue()

    rows = signal_rows(tmp_path)
    assert len(rows) == 1
    assert rows[0]["commission"] == ""
    assert rows[0]["dateTime"] == "2025-01-15 09:30:00-05:00"
    assert len(save_attempts) == 3
    log = (tmp_path / DEBUG_LOG_NAME).read_text()
    assert "execution DB save ERROR" in log
    assert "commission report unavailable" in log


# ---------------------------------------------------------------------------
# E. FR-6 config reload (15-minute loop)
# ---------------------------------------------------------------------------
def write_reload_cfg(path, w1=2.0, n1=20, gate=True, debug=False, extra_live=None):
    live = {"w1": w1, "n1": n1, "gateTake": gate, "isDebug": debug}
    if extra_live:
        live.update(extra_live)
    cfg = {"WalkForward Test": {
        "param1": {"name": "w1", "grid": [1.5, 2.0, 2.5]},
        "param2": {"name": "n1", "grid": [10, 15, 20, 25]}},
        "Live Trade": live}
    path.write_text(yaml.safe_dump(cfg), encoding="utf-8")


def reload_trader(tmp_path):
    trader = S4003LiveTrade(make_config(tmp_path, live_trade=False),
                            do_trade_fn=TradeStub())
    trader.w1, trader.n1 = 1.5, 15
    strategyS4003.profit_mult = 1.5
    strategyS4003.stop_period1 = 15
    return trader


def test_reload_applies_whitelisted_keys(tmp_path):
    trader = reload_trader(tmp_path)
    cfg_path = tmp_path / "cfg.yaml"
    write_reload_cfg(cfg_path, w1=2.5, n1=25, gate=False, debug=True)
    trader.maybe_reload_config(now=pd.Timestamp("2025-08-01 10:15"),
                               config_path=cfg_path)
    assert (trader.w1, trader.n1) == (2.5, 25)
    assert trader.gate_take is False
    assert trader.is_debug is True
    assert strategyS4003.profit_mult == 2.5
    assert strategyS4003.stop_period1 == 25
    trader._apply_w1n1(1.5, 15)


def test_reload_invalid_w1_keeps_all_last_good(tmp_path):
    trader = reload_trader(tmp_path)
    cfg_path = tmp_path / "cfg.yaml"
    write_reload_cfg(cfg_path, w1=9.9, n1=25, gate=False)
    trader.maybe_reload_config(now=pd.Timestamp("2025-08-01 10:15"),
                               config_path=cfg_path)
    assert (trader.w1, trader.n1) == (1.5, 15)
    assert trader.gate_take is True
    log = (tmp_path / DEBUG_LOG_NAME).read_text()
    assert "kept last good values" in log


def test_reload_non_whitelisted_change_warns_and_keeps_startup(tmp_path):
    trader = reload_trader(tmp_path)
    cfg_path = tmp_path / "cfg.yaml"
    write_reload_cfg(cfg_path, extra_live={"positionSize": 5})
    trader.maybe_reload_config(now=pd.Timestamp("2025-08-01 10:15"),
                               config_path=cfg_path)
    assert trader.position_size == 1
    log = (tmp_path / DEBUG_LOG_NAME).read_text()
    assert "restart required to apply" in log and "positionSize" in log


def test_reload_malformed_yaml_keeps_last_good(tmp_path):
    trader = reload_trader(tmp_path)
    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text("Live Trade: [unclosed\n", encoding="utf-8")
    trader.maybe_reload_config(now=pd.Timestamp("2025-08-01 10:15"),
                               config_path=cfg_path)
    assert (trader.w1, trader.n1) == (1.5, 15)
    log = (tmp_path / DEBUG_LOG_NAME).read_text()
    assert "kept last good values" in log


def test_reload_defers_w1n1_until_flat(tmp_path):
    trader = reload_trader(tmp_path)
    trader.position = 1
    trader.open_trade = {"type": "Long"}
    cfg_path = tmp_path / "cfg.yaml"
    write_reload_cfg(cfg_path, w1=2.5, n1=25, gate=False)
    trader.maybe_reload_config(now=pd.Timestamp("2025-08-01 10:15"),
                               config_path=cfg_path)
    assert (trader.w1, trader.n1) == (1.5, 15)   # deferred while position open
    assert trader.gate_take is False             # gateTake applies immediately
    assert trader._pending_w1n1 == (2.5, 25)
    trader._adopt(None)                          # flat -> pending applies
    assert (trader.w1, trader.n1) == (2.5, 25)
    assert trader._pending_w1n1 is None
    trader._apply_w1n1(1.5, 15)


def test_reload_only_once_per_15min_slot(tmp_path):
    trader = reload_trader(tmp_path)
    cfg_path = tmp_path / "cfg.yaml"
    write_reload_cfg(cfg_path, w1=2.0, n1=20)
    t = pd.Timestamp("2025-08-01 10:15")
    trader.maybe_reload_config(now=t, config_path=cfg_path)
    assert (trader.w1, trader.n1) == (2.0, 20)
    write_reload_cfg(cfg_path, w1=2.5, n1=25)
    trader.maybe_reload_config(now=t + pd.Timedelta(minutes=1),
                               config_path=cfg_path)
    assert (trader.w1, trader.n1) == (2.0, 20)   # same slot: not re-read
    trader.maybe_reload_config(now=t + pd.Timedelta(minutes=15),
                               config_path=cfg_path)
    assert (trader.w1, trader.n1) == (2.5, 25)
    trader._apply_w1n1(1.5, 15)


# ---------------------------------------------------------------------------
# F. FR-6 week-open gate + Friday flatten
# ---------------------------------------------------------------------------
def friday_monday_df():
    fri = pd.date_range("2025-08-01 09:00", "2025-08-01 17:00", freq="min")
    mon = pd.date_range("2025-08-04 08:00", "2025-08-04 10:00", freq="min")
    idx = fri.append(mon)
    return pd.DataFrame({"open": 100.0, "high": 100.5, "low": 99.5,
                         "close": 100.0, "volume": 10.0}, index=idx)


def test_friday_flatten_forces_exit_and_blocks_entries(tmp_path):
    stub = TradeStub()
    cfg = make_config(tmp_path, live_trade=False)
    cfg["n1"] = 10000                    # keep the position open until flatten
    trader = S4003LiveTrade(cfg, do_trade_fn=stub,
                            prepare_fn=scripted_prepare({150: "buy", 476: "buy"}))
    df = friday_monday_df()

    act = feed(trader, df, 150)          # Fri 11:30: BUY taken
    assert act["event"] == "BUY" and act["pos_after"] == 1

    act = feed(trader, df, 474)          # Fri 16:54: still open, no flatten yet
    assert act is None

    act = feed(trader, df, 475)          # Fri 16:55 = cmeCloseTime-5min
    assert act["event"] == "SELL (friday_flatten)" and act["pos_after"] == 0
    assert (act["buy"], act["sell"], act["short"], act["cover"]) == (0, 1, 0, 0)
    assert act["limit_price"] == pytest.approx(float(df["close"].iloc[474]))

    act = feed(trader, df, 476)          # Fri 16:56: new BUY suppressed
    assert act is None
    assert stub.calls == []              # OBSERVE: doTrade0 never called
    log = (tmp_path / DEBUG_LOG_NAME).read_text()
    assert "Friday flatten" in log and "session gate (flatten)" in log


def test_week_open_gate_blocks_entries_before_monday_open(tmp_path):
    stub = TradeStub()
    cfg = make_config(tmp_path, live_trade=False)
    cfg["n1"] = 10000
    trader = S4003LiveTrade(cfg, do_trade_fn=stub,
                            prepare_fn=scripted_prepare({511: "buy", 586: "buy"}))
    df = friday_monday_df()

    act = feed(trader, df, 511)          # Mon 08:30 < cmeOpenTime 09:30
    assert act is None
    log = (tmp_path / DEBUG_LOG_NAME).read_text()
    assert "session gate (closed)" in log

    act = feed(trader, df, 586)          # Mon 09:45 >= cmeOpenTime: allowed
    assert act["event"] == "BUY" and act["pos_after"] == 1
    assert stub.calls == []


class FakeOrdersIB:
    """IB stub carrying pending orders for Friday-flatten cancellation tests."""

    def __init__(self, trades):
        self._trades = trades
        self.cancelled = []

    def openTrades(self):
        return list(self._trades)

    def cancelOrder(self, order):
        self.cancelled.append(order.orderId)


def _order(order_id, symbol="ES", status="Submitted"):
    return SimpleNamespace(
        contract=SimpleNamespace(symbol=symbol),
        order=SimpleNamespace(orderId=order_id),
        orderStatus=SimpleNamespace(status=status))


def test_friday_flatten_cancels_pending_parents_when_flat(tmp_path):
    stub = TradeStub()
    trader = S4003LiveTrade(make_config(tmp_path, live_trade=False),
                            do_trade_fn=stub,
                            prepare_fn=scripted_prepare({}))
    trader.contract = SimpleNamespace(symbol="ES", localSymbol="ES")
    ib = FakeOrdersIB([_order(101), _order(102), _order(103, status="Filled"),
                       _order(104, status="PendingSubmit")])
    trader.ib = ib
    df = friday_monday_df()

    act = feed(trader, df, 475)          # Fri 16:55, flat position
    assert act is None                   # nothing to close -> no exit order
    assert ib.cancelled == [101, 102, 104]  # PendingSubmit is cancelled too; filled 103 stays
    assert stub.calls == []
    log = (tmp_path / DEBUG_LOG_NAME).read_text()
    assert "3 unfilled order(s) cancelled" in log

    feed(trader, df, 476)                # once per Friday: no re-cancel
    assert ib.cancelled == [101, 102, 104]


def test_friday_flatten_cancels_pending_parents_with_open_position(tmp_path):
    stub = TradeStub()
    cfg = make_config(tmp_path, live_trade=False)
    cfg["n1"] = 10000
    trader = S4003LiveTrade(cfg, do_trade_fn=stub,
                            prepare_fn=scripted_prepare({150: "buy"}))
    trader.contract = SimpleNamespace(symbol="ES", localSymbol="ES")
    ib = FakeOrdersIB([_order(201)])
    trader.ib = ib
    df = friday_monday_df()

    assert feed(trader, df, 150)["event"] == "BUY"
    act = feed(trader, df, 475)
    assert act["event"] == "SELL (friday_flatten)" and act["pos_after"] == 0
    assert ib.cancelled == [201]
    assert stub.calls == []


# ---------------------------------------------------------------------------
# G. FR-6 IB startup/reconnect retry policy (no real IB, DB, sleeps or orders)
# ---------------------------------------------------------------------------
class EventStub:
    def __init__(self):
        self.handlers = []

    def __iadd__(self, handler):
        self.handlers.append(handler)
        return self

    def __isub__(self, handler):
        if handler in self.handlers:
            self.handlers.remove(handler)
        return self

    def emit(self, *args):
        for handler in list(self.handlers):
            handler(*args)


class StreamBarsStub(list):
    def __init__(self, req_id, bars=()):
        super().__init__(bars)
        self.reqId = req_id
        self.updateEvent = EventStub()


class ConnectionIBStub:
    def __init__(self, connect_results, bar_batches):
        self.connect_results = list(connect_results)
        self.bar_batches = list(bar_batches)
        self.connect_calls = 0
        self.req_calls = 0
        self.connected = False
        self.disconnectedEvent = EventStub()
        self.errorEvent = EventStub()
        self.execDetailsEvent = EventStub()
        self.orderStatusEvent = EventStub()

    def connect(self, host, port, clientId):
        self.connect_calls += 1
        result = self.connect_results.pop(0) if self.connect_results else True
        if isinstance(result, Exception):
            self.connected = False
            raise result
        self.connected = bool(result)
        if not self.connected:
            raise ConnectionError("stub connection refused")

    def disconnect(self):
        was_connected = self.connected
        self.connected = False
        if was_connected:
            self.disconnectedEvent.emit()

    def isConnected(self):
        return self.connected

    def reqHistoricalData(self, *args, **kwargs):
        self.req_calls += 1
        return self.bar_batches[min(self.req_calls - 1, len(self.bar_batches) - 1)]


def stream_bars(req_id, start, n=3):
    bars = [SimpleNamespace(
        date=dt, open=100.0, high=100.5, low=99.5, close=100.0, volume=10.0)
        for dt in pd.date_range(start, periods=n, freq="min")]
    return StreamBarsStub(req_id, bars)


def retry_trader(tmp_path, ib, sleeps):
    trader = S4003LiveTrade(
        make_config(tmp_path, live_trade=False), do_trade_fn=TradeStub(),
        ib_factory=lambda: ib, sleep_fn=sleeps.append)
    trader.bars_df = flat_df(n=1, start="2025-08-01 08:59")
    trader.build_contract = lambda ib: SimpleNamespace(localSymbol="ESZ6")
    trader.log_contract_identity = lambda: None
    backfill_calls = []
    trader.backfill_gap_from_ib = lambda: backfill_calls.append(1) or 0
    trader._repair_reconnect_history = lambda now=None: True
    return trader, backfill_calls


def test_live_ib_subscribes_order_status_event(tmp_path):
    ib = ConnectionIBStub([], [])
    trader = S4003LiveTrade(
        make_config(tmp_path, live_trade=True), do_trade_fn=TradeStub(),
        ib_factory=lambda: ib)

    trader._ensure_ib()

    assert ib.orderStatusEvent.handlers == [trader.on_order_status]
    assert ib.execDetailsEvent.handlers == [trader.on_exec_details]


def test_ib_timezone_is_utc_before_connect(tmp_path):
    sleeps = []
    ib = ConnectionIBStub([True], [stream_bars(1, "2025-08-01 09:00")])
    original_connect = ib.connect

    def connect(*args, **kwargs):
        assert ib.TimezoneTWS == "UTC"
        original_connect(*args, **kwargs)

    ib.connect = connect
    trader, _ = retry_trader(tmp_path, ib, sleeps)

    trader.start_stream()

    assert ib.connect_calls == 1


RETRY_DELAYS = [5, 5, 60, 60, 60] + [300] * 8


def test_startup_ib_retry_succeeds_on_sixth_attempt(tmp_path):
    sleeps = []
    failures = [ConnectionError("IB unavailable") for _ in range(5)]
    ib = ConnectionIBStub(
        failures + [True], [stream_bars(1, "2025-08-01 09:00")])
    trader, _ = retry_trader(tmp_path, ib, sleeps)

    trader.start_stream()

    assert ib.connect_calls == 6
    assert sleeps == RETRY_DELAYS[:5]
    assert ib.req_calls == 1
    assert trader.live_bars.reqId == 1
    assert trader.is_ib_connected()
    log = (tmp_path / DEBUG_LOG_NAME).read_text()
    assert "attempt 6/14 failed" not in log
    assert "startup connection/stream succeeded on attempt 6/14" in log


def test_startup_ib_retry_succeeds_on_seventh_attempt(tmp_path):
    sleeps = []
    failures = [ConnectionError("IB unavailable") for _ in range(6)]
    ib = ConnectionIBStub(
        failures + [True], [stream_bars(1, "2025-08-01 09:00")])
    trader, _ = retry_trader(tmp_path, ib, sleeps)

    trader.start_stream()

    assert ib.connect_calls == 7
    assert sleeps == RETRY_DELAYS[:6]
    assert ib.req_calls == 1
    log = (tmp_path / DEBUG_LOG_NAME).read_text()
    assert "waiting 300 seconds before IB attempt 7/14" in log
    assert "startup connection/stream succeeded on attempt 7/14" in log


def test_startup_ib_retry_succeeds_on_fourteenth_attempt(tmp_path):
    sleeps = []
    failures = [ConnectionError("IB unavailable") for _ in range(13)]
    ib = ConnectionIBStub(
        failures + [True], [stream_bars(1, "2025-08-01 09:00")])
    trader, _ = retry_trader(tmp_path, ib, sleeps)

    trader.start_stream()

    assert ib.connect_calls == 14
    assert sleeps == RETRY_DELAYS
    assert ib.req_calls == 1
    log = (tmp_path / DEBUG_LOG_NAME).read_text()
    assert "waiting 300 seconds before IB attempt 14/14" in log
    assert "startup connection/stream succeeded on attempt 14/14" in log


def test_startup_ib_stops_after_fourteen_failed_attempts(tmp_path):
    sleeps = []
    ib = ConnectionIBStub(
        [ConnectionError("IB unavailable") for _ in range(14)], [])
    trader, _ = retry_trader(tmp_path, ib, sleeps)
    trader.position = 1

    with pytest.raises(ConnectionError, match="after 14 attempts"):
        trader.start_stream()

    assert ib.connect_calls == 14
    assert sleeps == RETRY_DELAYS
    assert ib.req_calls == 0
    log = (tmp_path / DEBUG_LOG_NAME).read_text()
    assert "attempt 14/14 failed" in log
    assert "waiting" in log
    assert "before IB attempt 15" not in log
    assert "stopping program" in log
    assert "flatten manually" in log


def test_extended_subscription_failures_consume_attempts(tmp_path):
    sleeps = []
    batches = [StreamBarsStub(1) for _ in range(6)]
    batches.append(stream_bars(7, "2025-08-01 09:00"))
    ib = ConnectionIBStub([True] * 7, batches)
    trader, _ = retry_trader(tmp_path, ib, sleeps)

    trader.start_stream()

    assert ib.connect_calls == 7
    assert ib.req_calls == 7
    assert sleeps == RETRY_DELAYS[:6]
    assert trader.live_bars.reqId == 7


def test_mid_session_reconnect_succeeds_on_seventh_attempt(tmp_path):
    sleeps = []
    initial_bars = stream_bars(1, "2025-08-01 09:00")
    resumed_bars = stream_bars(2, "2025-08-01 09:05")
    failures = [ConnectionError("IB unavailable") for _ in range(6)]
    ib = ConnectionIBStub([True] + failures + [True], [initial_bars, resumed_bars])
    trader, backfill_calls = retry_trader(tmp_path, ib, sleeps)
    trader.start_stream()
    original_trade_start = trader.trade_start_ts
    original_open_trade = {"type": "Long", "entry_dt": pd.Timestamp("2025-08-01 09:01")}
    trader.open_trade = original_open_trade
    trader.position = 1
    reconciliation_calls = []
    order_status_calls = []
    trader._reconcile_executions = lambda: reconciliation_calls.append(1) or []
    trader._reconcile_order_statuses = lambda: order_status_calls.append(1) or []

    ib.connected = False
    ib.disconnectedEvent.emit()
    trader.recover_connection()

    assert ib.connect_calls == 8
    assert ib.req_calls == 2
    assert sleeps == RETRY_DELAYS[:6]
    assert reconciliation_calls == [1]
    assert order_status_calls == [1]
    assert backfill_calls == [1]
    assert trader.open_trade is original_open_trade
    assert trader.position == 1
    assert trader.trade_start_ts == original_trade_start
    log = (tmp_path / DEBUG_LOG_NAME).read_text()
    assert "reconnect and keepUpToDate re-subscription succeeded on attempt 7/14" in log
    assert "reconnect repair validated" in log


def test_empty_keep_up_to_date_subscription_consumes_retry_attempt(tmp_path):
    sleeps = []
    ib = ConnectionIBStub(
        [True, True],
        [StreamBarsStub(1), stream_bars(2, "2025-08-01 09:00")])
    trader, _ = retry_trader(tmp_path, ib, sleeps)

    trader.start_stream()

    assert ib.connect_calls == 2
    assert ib.req_calls == 2
    assert sleeps == [5]
    assert trader.live_bars.reqId == 2


def test_mid_session_disconnect_reconnects_preserves_stream_seed_rules(tmp_path):
    sleeps = []
    initial_bars = stream_bars(1, "2025-08-01 09:00")
    resumed_bars = stream_bars(2, "2025-08-01 09:05")
    ib = ConnectionIBStub([True, True], [initial_bars, resumed_bars])
    trader, backfill_calls = retry_trader(tmp_path, ib, sleeps)
    trader.maybe_reload_config = lambda: None
    trader.start_stream()
    original_trade_start = trader.trade_start_ts
    original_open_trade = {"type": "Long", "entry_dt": pd.Timestamp("2025-08-01 09:01")}
    trader.open_trade = original_open_trade
    trader.position = 1
    reconciliation_calls = []
    order_status_calls = []
    trader._reconcile_executions = lambda: reconciliation_calls.append(1) or []
    trader._reconcile_order_statuses = lambda: order_status_calls.append(1) or []

    ib.connected = False
    ib.disconnectedEvent.emit()
    assert trader._ib_recovery_required
    trader.recover_connection()

    assert reconciliation_calls == [1]
    assert order_status_calls == [1]
    assert ib.connect_calls == 2
    assert ib.req_calls == 2
    assert sleeps == []
    assert backfill_calls == [1]
    assert initial_bars.updateEvent.handlers == []
    assert len(resumed_bars.updateEvent.handlers) == 1
    assert trader.open_trade is original_open_trade
    assert trader.position == 1
    assert trader.trade_start_ts == original_trade_start
    assert pd.Timestamp("2025-08-01 09:05") not in trader.bars_df.index
    assert pd.Timestamp("2025-08-01 09:06") not in trader.bars_df.index
    assert pd.Timestamp("2025-08-01 09:07") in trader.bars_df.index

    resumed_bars.updateEvent.emit(resumed_bars, False)
    assert pd.Timestamp("2025-08-01 09:05") not in trader.bars_df.index
    assert pd.Timestamp("2025-08-01 09:06") not in trader.bars_df.index
    log = (tmp_path / DEBUG_LOG_NAME).read_text()
    assert "outageStart=" in log and "outageEnd=" in log
    assert "reconnect repair validated" in log


def test_keep_up_to_date_drop_triggers_reconnect_while_socket_is_connected(tmp_path):
    sleeps = []
    ib = ConnectionIBStub(
        [True, True],
        [stream_bars(11, "2025-08-01 09:00"),
         stream_bars(12, "2025-08-01 09:05")])
    trader, backfill_calls = retry_trader(tmp_path, ib, sleeps)
    trader.start_stream()

    ib.errorEvent.emit(trader.live_bars.reqId, 162, "subscription cancelled", None)
    assert ib.isConnected()
    assert trader._ib_recovery_required
    trader.recover_connection("keepUpToDate stream cancellation test")

    assert ib.connect_calls == 2
    assert ib.req_calls == 2
    assert trader.live_bars.reqId == 12
    assert backfill_calls == [1]
    assert not trader._ib_recovery_required


def test_reconnect_repair_fills_gap_and_deduplicates(tmp_path):
    saved = []

    def fetch_stub(conn1, symbolName, startDate, startTime, **kw):
        start = pd.Timestamp(f"{startDate} {startTime[:2]}:{startTime[2:]}")
        result = _gap_fetch_result(symbolName, start, 4)
        return pd.concat([result, result.iloc[[-1]]])

    trader = S4003LiveTrade(
        make_config(tmp_path, live_trade=False), do_trade_fn=TradeStub(),
        fetch_history_fn=fetch_stub,
        save_df_fn=lambda df, **kw: saved.append((df, kw)))
    trader.bars_df = flat_df(n=76, start="2025-08-01 09:00")
    trader.ib = object()
    trader._outage_last_bar_ts = trader.bars_df.index.max()

    assert trader._repair_reconnect_history(
        now=pd.Timestamp("2025-08-01 10:20:30")) is True
    assert len(saved) == 1 and len(saved[0][0]) == 4
    assert len(trader.bars_df) == 80
    assert trader.bars_df.index.is_unique
    assert trader.bars_df.index.is_monotonic_increasing
    assert trader._data_gap_missing == []


def test_reconnect_repair_incomplete_history_blocks_entries(tmp_path):
    def fetch_stub(conn1, symbolName, startDate, startTime, **kw):
        start = pd.Timestamp(f"{startDate} {startTime[:2]}:{startTime[2:]}")
        return _gap_fetch_result(symbolName, start, 2)

    trader = S4003LiveTrade(
        make_config(tmp_path, live_trade=False), do_trade_fn=TradeStub(),
        fetch_history_fn=fetch_stub, save_df_fn=lambda df, **kw: None)
    trader.bars_df = flat_df(n=76, start="2025-08-01 09:00")
    trader.ib = object()
    trader._outage_last_bar_ts = trader.bars_df.index.max()

    assert trader._repair_reconnect_history(
        now=pd.Timestamp("2025-08-01 10:20:30")) is False
    assert len(trader._data_gap_missing) == 2
    assert "DATA_GAP_BLOCKS_ENTRIES" in (tmp_path / DEBUG_LOG_NAME).read_text()


def test_reconnect_repair_db_failure_blocks_entries(tmp_path):
    def fetch_stub(conn1, symbolName, startDate, startTime, **kw):
        start = pd.Timestamp(f"{startDate} {startTime[:2]}:{startTime[2:]}")
        return _gap_fetch_result(symbolName, start, 4)

    def failing_save(df, **kw):
        raise RuntimeError("DB unavailable")

    trader = S4003LiveTrade(
        make_config(tmp_path, live_trade=False), do_trade_fn=TradeStub(),
        fetch_history_fn=fetch_stub, save_df_fn=failing_save)
    trader.bars_df = flat_df(n=76, start="2025-08-01 09:00")
    trader.ib = object()
    trader._outage_last_bar_ts = trader.bars_df.index.max()

    assert trader._repair_reconnect_history(
        now=pd.Timestamp("2025-08-01 10:20:30")) is False
    assert len(trader.bars_df) == 76
    log = (tmp_path / DEBUG_LOG_NAME).read_text()
    assert "reconnect repair ERROR" in log
    assert "DATA_GAP_BLOCKS_ENTRIES" in log


def test_reconnect_repair_accepts_explicit_exchange_halt(tmp_path):
    cfg = make_config(tmp_path, live_trade=False)
    cfg["acceptedDataGaps"] = [{
        "start": "2025-08-01 10:16", "end": "2025-08-01 10:19"}]
    trader = S4003LiveTrade(
        cfg, do_trade_fn=TradeStub(),
        fetch_history_fn=lambda *a, **k: pd.DataFrame(),
        save_df_fn=lambda df, **kw: None)
    trader.bars_df = flat_df(n=76, start="2025-08-01 09:00")
    trader.ib = SimpleNamespace(isConnected=lambda: True)
    trader._outage_last_bar_ts = trader.bars_df.index.max()
    trader.data_gap_blocks_entries = True

    assert trader.maybe_repair_data_gap(
        now=pd.Timestamp("2025-08-01 10:20:30")) is True
    assert trader.data_gap_blocks_entries is False
    assert trader._data_gap_missing == []


def test_data_gap_blocks_reversal_but_preserves_nbar_exit(tmp_path):
    stub = TradeStub()
    cfg = make_config(tmp_path, live_trade=False)
    cfg["n1"] = 15
    trader = S4003LiveTrade(
        cfg, do_trade_fn=stub,
        prepare_fn=scripted_prepare({150: "buy", 151: "short"}))
    df = flat_df()
    assert feed(trader, df, 150)["event"] == "BUY"
    trader.data_gap_blocks_entries = True
    trader._data_gap_entry_block_ts = df.index[151]

    assert feed(trader, df, 151) is None
    assert trader.position == 1
    assert feed(trader, df, 164) is None
    action = feed(trader, df, 165)

    assert action["event"] == "SELL (nbar)"
    assert trader.position == 0
    assert stub.calls == []
    assert "DATA_GAP_BLOCKS_ENTRIES" in (tmp_path / DEBUG_LOG_NAME).read_text()


def test_repair_restores_signal_parity_without_backdated_order(tmp_path):
    def fetch_stub(conn1, symbolName, startDate, startTime, **kw):
        start = pd.Timestamp(f"{startDate} {startTime[:2]}:{startTime[2:]}")
        return _gap_fetch_result(symbolName, start, 4)

    stub = TradeStub()
    prepare = scripted_prepare({76: "buy", 78: "short"})
    trader = S4003LiveTrade(
        make_config(tmp_path, live_trade=True), do_trade_fn=stub,
        prepare_fn=prepare, fetch_history_fn=fetch_stub,
        save_df_fn=lambda df, **kw: None)
    complete = flat_df(n=80, start="2025-08-01 09:00")
    interrupted = complete.drop(index=pd.date_range(
        "2025-08-01 10:16", "2025-08-01 10:19", freq="min"))
    trader.bars_df = interrupted
    trader.ib = object()
    trader.trade_start_ts = pd.Timestamp("2025-08-01 10:15")
    trader._outage_last_bar_ts = pd.Timestamp("2025-08-01 10:15")

    assert trader._repair_reconnect_history(
        now=pd.Timestamp("2025-08-01 10:20:30")) is True
    repaired_sig = prepare(trader.bars_df)
    complete_sig = prepare(complete)
    pd.testing.assert_series_equal(
        repaired_sig["buySig"], complete_sig["buySig"], check_freq=False)
    pd.testing.assert_series_equal(
        repaired_sig["shortSig"], complete_sig["shortSig"], check_freq=False)

    trader._clear_reconnect_repair()
    trader.MIN_BARS = 1
    action = trader.evaluate_latest_bar()
    assert action is None
    assert stub.calls == []
    assert "ghost-adopted, no orders" in (tmp_path / DEBUG_LOG_NAME).read_text()


def test_periodic_repair_waits_then_retries_and_unblocks(tmp_path):
    calls = []

    def fetch_stub(conn1, symbolName, startDate, startTime, endDate, endTime, **kw):
        calls.append((startDate, startTime, endDate, endTime))
        if len(calls) == 1:
            return None
        start = pd.Timestamp(f"{startDate} {startTime[:2]}:{startTime[2:]}")
        end = pd.Timestamp(f"{endDate} {endTime[:2]}:{endTime[2:]}")
        n = int((end - start).total_seconds() // 60) + 1
        return _gap_fetch_result(symbolName, start, n)

    trader = S4003LiveTrade(
        make_config(tmp_path, live_trade=False), do_trade_fn=TradeStub(),
        fetch_history_fn=fetch_stub, save_df_fn=lambda df, **kw: None)
    trader.bars_df = flat_df(n=76, start="2025-08-01 09:00")
    trader.ib = SimpleNamespace(isConnected=lambda: True)
    trader._outage_last_bar_ts = trader.bars_df.index.max()
    trader.data_gap_blocks_entries = True

    assert trader.maybe_repair_data_gap(
        now=pd.Timestamp("2025-08-01 10:20:30")) is False
    assert len(calls) == 1
    assert trader.maybe_repair_data_gap(
        now=pd.Timestamp("2025-08-01 10:21:00")) is False
    assert len(calls) == 1
    assert trader.maybe_repair_data_gap(
        now=pd.Timestamp("2025-08-01 10:21:31")) is True
    assert len(calls) == 2
    assert trader.data_gap_blocks_entries is False


def test_reconnect_repairs_before_stream_and_reconciliation(tmp_path):
    events = []
    trader = S4003LiveTrade(
        make_config(tmp_path, live_trade=False), do_trade_fn=TradeStub())
    trader.ib = object()
    trader.build_contract = lambda ib: SimpleNamespace(localSymbol="ESZ6")
    trader.log_contract_identity = lambda: None
    trader._repair_reconnect_history = lambda now=None: events.append("repair") or True
    trader._subscribe_live_bars = lambda reconnect=False: events.append("subscribe")
    trader._reconcile_executions = lambda: events.append("executions") or []
    trader._reconcile_order_statuses = lambda: events.append("statuses") or []

    assert trader._restore_connected_stream(reconnect=True) is True
    assert events == ["repair", "subscribe", "executions", "statuses"]


def test_expected_repair_minutes_skip_maintenance_and_closed_weekend(tmp_path):
    trader = S4003LiveTrade(
        make_config(tmp_path, live_trade=False), do_trade_fn=TradeStub())
    minutes = list(trader._required_repair_minutes(
        pd.Timestamp("2025-08-01 16:58"), pd.Timestamp("2025-08-03 18:02")))

    assert minutes == list(pd.DatetimeIndex([
        "2025-08-01 16:58", "2025-08-01 16:59",
        "2025-08-03 18:00", "2025-08-03 18:01", "2025-08-03 18:02",
    ]))


# ---------------------------------------------------------------------------
# H. T8.6 queued callback dispatch and failure-safe position handling
# ---------------------------------------------------------------------------
def test_bar_callback_only_enqueues_immutable_order(tmp_path):
    ib = QueueIBStub()
    stub = QueueOrderStub(ib)
    trader = S4003LiveTrade(
        make_config(tmp_path, live_trade=True), do_trade_fn=stub,
        prepare_fn=scripted_prepare({150: "buy"}))
    trader.ib = ib
    trader.contract = SimpleNamespace(symbol="ES", localSymbol="ES")
    trader.maybe_reload_config = lambda: None
    df = flat_df()
    trader.bars_df = df.iloc[:150].copy()
    row = df.iloc[150]
    bar = SimpleNamespace(
        date=df.index[150], open=row.open, high=row.high, low=row.low,
        close=row.close, volume=row.volume)
    ib.in_callback = True

    trader.on_bar_update([bar], True)

    assert stub.calls == [] and ib.sleep_calls == []
    assert trader.position == 0 and len(trader._order_queue) == 1
    request = trader._order_queue[0]
    assert request.key == ("S4003", df.index[150].isoformat(), "BUY")
    with pytest.raises(Exception):
        request.event = "SHORT"

    ib.in_callback = False
    assert trader.process_order_queue() == 1
    assert len(stub.calls) == 1 and trader.position == 1


@pytest.mark.parametrize("first,second,expected", [
    ("buy", "short", "SHORT+SELL"),
    ("short", "buy", "BUY+COVER"),
])
def test_callback_reversal_directions_dispatch_after_return(
        tmp_path, first, second, expected):
    ib = QueueIBStub()
    stub = QueueOrderStub(ib)
    trader = S4003LiveTrade(
        make_config(tmp_path, live_trade=True), do_trade_fn=stub,
        prepare_fn=scripted_prepare({150: first, 160: second}))
    trader.ib = ib
    trader.contract = SimpleNamespace(symbol="ES", localSymbol="ES")
    trader.maybe_reload_config = lambda: None
    df = flat_df()
    trader.bars_df = df.iloc[:150].copy()

    for position, expected_event in ((150, first.upper()), (160, expected)):
        trader.bars_df = df.iloc[:position].copy()
        row = df.iloc[position]
        bar = SimpleNamespace(
            date=df.index[position], open=row.open, high=row.high,
            low=row.low, close=row.close, volume=row.volume)
        ib.in_callback = True
        trader.on_bar_update([bar], True)
        assert len(stub.calls) == (0 if position == 150 else 1)
        ib.in_callback = False
        trader.process_order_queue()
        assert trader.last_order_action["event"] == expected_event

    assert len(stub.calls) == 2
    assert trader.position == (-1 if second == "short" else 1)


def test_do_trade_callback_guard_fails_before_any_submission():
    import ibAutotrade

    with ibAutotrade.ib_callback_context():
        with pytest.raises(RuntimeError, match="main IB event loop"):
            ibAutotrade.doTrade0(
                None, None, 1, 0, 0, 0, 100.0, 97.0, 104.5, 1,
                2500, True, True, 4, 4, 1)


def test_order_queue_deduplicates_and_prioritizes_exit(tmp_path):
    ib = QueueIBStub()
    stub = QueueOrderStub(ib)
    trader = S4003LiveTrade(
        make_config(tmp_path, live_trade=True), do_trade_fn=stub)
    trader.ib = ib
    bar_dt = pd.Timestamp("2025-08-01 10:00")

    first = trader._take(
        "BUY", bar_dt, buy=1, sell=0, short=0, cover=0,
        limit_price=100.0, stop_loss=97.0, profit_take=104.5, new_pos=1)
    duplicate = trader._take(
        "BUY", bar_dt, buy=1, sell=0, short=0, cover=0,
        limit_price=100.0, stop_loss=97.0, profit_take=104.5, new_pos=1)
    trader._take(
        "SELL (nbar)", bar_dt + pd.Timedelta(minutes=1),
        buy=0, sell=1, short=0, cover=0, limit_price=100.0,
        stop_loss=0.0, profit_take=0.0, new_pos=0, open_trade_after=None)

    assert first["doTrade0_rs"] == "QUEUED"
    assert duplicate["doTrade0_rs"] == "DUPLICATE"
    assert len(trader._order_queue) == 2
    trader.process_order_queue()
    assert [(call["sell"], call["buy"]) for call in stub.calls] == [(1, 0), (0, 1)]


@pytest.mark.parametrize("failure", [0, RuntimeError("rejected"), "missing_ids"])
def test_failed_or_uncertain_entry_preserves_state_and_never_retries(
        tmp_path, failure):
    stub = ResultTradeStub(
        RuntimeError("rejected") if isinstance(failure, Exception) else
        (1 if failure == "missing_ids" else failure))
    trader = S4003LiveTrade(
        make_config(tmp_path, live_trade=True), do_trade_fn=stub)
    trader.ib = object()
    trader._take(
        "BUY", pd.Timestamp("2025-08-01 10:00"),
        buy=1, sell=0, short=0, cover=0, limit_price=100.0,
        stop_loss=97.0, profit_take=104.5, new_pos=1)

    trader.process_order_queue()
    trader.process_order_queue()

    assert len(stub.calls) == 1
    assert trader.position == 0 and trader.open_trade is None
    assert trader.order_mismatch_blocks_entries
    assert trader.unresolved_order is not None
    assert "ORDER_SUBMISSION_MISMATCH" in (tmp_path / DEBUG_LOG_NAME).read_text()


def test_failed_entry_reconciles_to_broker_flat_without_ghost_position(tmp_path):
    ib = QueueIBStub()
    stub = ResultTradeStub(0)
    trader = S4003LiveTrade(
        make_config(tmp_path, live_trade=True), do_trade_fn=stub)
    trader.ib = ib
    trader._take(
        "BUY", pd.Timestamp("2025-08-01 10:00"),
        buy=1, sell=0, short=0, cover=0, limit_price=100.0,
        stop_loss=97.0, profit_take=104.5, new_pos=1)

    trader.process_order_queue()
    trader.process_order_queue()

    assert len(stub.calls) == 1
    assert ib.broker_quantity == 0
    assert trader.position == 0 and trader.open_trade is None
    assert trader.unresolved_order is None
    assert not trader.order_mismatch_blocks_entries
    log = (tmp_path / DEBUG_LOG_NAME).read_text()
    assert "ORDER_SUBMISSION_MISMATCH" in log
    assert "ORDER_RECONCILED" in log


@pytest.mark.parametrize("action,tif,expected", [
    ("BUY", "Day", "COVER"),
    ("BUY", "GTD", "BUY"),
    ("SELL", "Day", "SELL"),
    ("SELL", "GTD", "SHORT"),
])
def test_reversal_order_mapping_distinguishes_exit_from_entry(
        tmp_path, action, tif, expected):
    trader = S4003LiveTrade(make_config(tmp_path, live_trade=True))
    legs = ["COVER", "BUY"] if action == "BUY" else ["SELL", "SHORT"]
    trade = SimpleNamespace(
        order=SimpleNamespace(
            parentId=0, action=action, tif=tif, totalQuantity=1),
        orderStatus=SimpleNamespace(remaining=0))

    assert trader._order_signal_and_quantity(trade, legs) == (expected, 1.0)


def test_reversal_without_exit_fill_stays_unresolved_until_broker_update(tmp_path):
    ib = QueueIBStub()
    ib.broker_quantity = -1.0

    def partial_submission(*args, **kwargs):
        ib.order_trades.append(make_order_trade(
            42, action="BUY", quantity=2.0, status="Filled"))
        return 1

    old_trade = {"type": "Short", "entry_dt": pd.Timestamp("2025-08-01 09:00")}
    new_trade = {"type": "Long", "entry_dt": pd.Timestamp("2025-08-01 10:00")}
    trader = S4003LiveTrade(
        make_config(tmp_path, live_trade=True), do_trade_fn=partial_submission,
        save_execution_fn=lambda record, **kwargs: 1)
    trader.ib = ib
    trader.position = -1
    trader.open_trade = old_trade
    trader._take(
        "BUY+COVER", pd.Timestamp("2025-08-01 10:00"),
        buy=1, sell=0, short=0, cover=1, limit_price=100.0,
        stop_loss=97.0, profit_take=104.5, new_pos=1,
        open_trade_after=new_trade)

    trader.process_order_queue()

    assert trader.position == -1
    assert trader.order_mismatch_blocks_entries
    assert trader.unresolved_order is not None

    ib.broker_quantity = 1.0
    trade, fill = make_execution_fill(order_id=42, side="BOT", quantity=2.0)
    trader.on_exec_details(trade, fill)
    assert trader._reconcile_position_state()

    assert trader.position == 1 and trader.open_trade == new_trade
    assert trader.unresolved_order is None
    assert not trader.order_mismatch_blocks_entries


def test_stale_request_is_discarded_without_order_dispatch(tmp_path):
    ib = QueueIBStub()
    stub = QueueOrderStub(ib)
    trader = S4003LiveTrade(
        make_config(tmp_path, live_trade=True), do_trade_fn=stub)
    trader.ib = ib
    trader.bars_df = flat_df(n=151)
    trader._take(
        "BUY", trader.bars_df.index[-1], buy=1, sell=0, short=0, cover=0,
        limit_price=100.0, stop_loss=97.0, profit_take=104.5, new_pos=1)
    trader.bars_df = flat_df(n=152)

    trader.process_order_queue()

    assert stub.calls == [] and trader.position == 0
    assert "stale/backfilled order request discarded" in (
        tmp_path / DEBUG_LOG_NAME).read_text()


def test_friday_callback_queues_cancel_before_flatten_order(tmp_path):
    ib = QueueIBStub()
    ib.order_trades.append(make_order_trade(1, action="BUY", status="Submitted"))
    stub = QueueOrderStub(ib)
    trader = S4003LiveTrade(
        make_config(tmp_path, live_trade=True), do_trade_fn=stub,
        prepare_fn=scripted_prepare({}))
    trader.ib = ib
    trader.contract = SimpleNamespace(symbol="ES", localSymbol="ES")
    trader.maybe_reload_config = lambda: None
    trader.position = 1
    trader.open_trade = {"type": "Long", "entry_dt": pd.Timestamp("2025-08-01 09:00")}
    df = friday_monday_df()
    trader.bars_df = df.iloc[:475].copy()
    row = df.iloc[475]
    bar = SimpleNamespace(
        date=df.index[475], open=row.open, high=row.high, low=row.low,
        close=row.close, volume=row.volume)
    ib.in_callback = True

    trader.on_bar_update([bar], True)

    assert ib.cancelled == [] and stub.calls == []
    assert [request.event for request in trader._order_queue] == [
        "FRIDAY_FLATTEN_CANCEL", "SELL (friday_flatten)"]

    ib.in_callback = False
    trader.process_order_queue()
    assert ib.cancelled == [1]
    assert len(stub.calls) == 1 and stub.calls[0]["sell"] == 1


def test_reversal_cancellation_then_ib_sleep_runs_after_callback(tmp_path):
    import ibAutotrade

    ib = QueueIBStub()
    ib.order_trades.append(make_order_trade(
        9, action="SELL", parent_id=100, status="Submitted"))
    calls = []

    def cancel_then_sleep(*args, **kwargs):
        assert not ib.in_callback
        assert not ibAutotrade.is_ib_callback_context()
        ib.cancelOrder(ib.order_trades[0].order)
        ib.sleep(0.5)
        calls.append((args, kwargs))
        ib.order_trades.append(make_order_trade(
            42, action="SELL", quantity=2.0, status="Filled"))
        ib.broker_quantity = -1.0
        return 1

    trader = S4003LiveTrade(
        make_config(tmp_path, live_trade=True), do_trade_fn=cancel_then_sleep)
    trader.ib = ib
    trader.position = 1
    trader.open_trade = {"type": "Long", "entry_dt": pd.Timestamp("2025-08-01 09:00")}
    with ibAutotrade.ib_callback_context():
        ib.in_callback = True
        trader._take(
            "SHORT+SELL", pd.Timestamp("2025-08-01 10:00"),
            buy=0, sell=1, short=1, cover=0, limit_price=100.0,
            stop_loss=103.0, profit_take=95.5, new_pos=-1,
            open_trade_after={"type": "Short", "entry_dt": pd.Timestamp("2025-08-01 10:00")})
        assert calls == [] and ib.sleep_calls == []

    ib.in_callback = False
    trader.process_order_queue()
    assert ib.cancelled == [9] and ib.sleep_calls == [0.5]
    assert len(calls) == 1 and trader.position == -1


def test_pending_entry_parent_suppresses_queued_entry(tmp_path):
    ib = QueueIBStub()
    ib.order_trades.append(make_order_trade(7, action="BUY", status="Submitted"))
    stub = QueueOrderStub(ib)
    trader = S4003LiveTrade(
        make_config(tmp_path, live_trade=True), do_trade_fn=stub)
    trader.ib = ib
    trader._take(
        "SHORT", pd.Timestamp("2025-08-01 10:00"),
        buy=0, sell=0, short=1, cover=0, limit_price=100.0,
        stop_loss=103.0, profit_take=95.5, new_pos=-1)

    trader.process_order_queue()

    assert stub.calls == [] and trader.position == 0
    assert trader.last_order_action["doTrade0_rs"] == "PENDING_ORDER"
    assert not (tmp_path / SIGNAL_LOG_NAME).exists()


def stop_profit_fixture(side, reason):
    O = [100.0, 100.0, 100.0]
    H = [100.5, 100.5, 100.5]
    L = [99.5, 99.5, 99.5]
    C = [100.0, 100.0, 100.0]
    if side == "buy" and reason == "stop":
        L[1] = 96.5
    elif side == "buy":
        H[1] = 104.5
    elif reason == "stop":
        H[1] = 103.0
    else:
        L[1] = 95.5
    buy = [int(side == "buy"), 0, 0]
    shr = [int(side == "short"), 0, 0]
    dts = pd.date_range("2025-08-01 09:00", periods=3, freq="min")
    return O, H, L, C, buy, shr, dts


@pytest.mark.parametrize(("side", "reason"), [
    ("buy", "stop"), ("buy", "profit"),
    ("short", "stop"), ("short", "profit")])
def test_live_fast_simulation_ignores_stop_profit_and_preserves_nbar(side, reason):
    O, H, L, C, buy, shr, dts = stop_profit_fixture(side, reason)
    kwargs = dict(
        profit_mult=1.5, stop_period1=2, entry_limit_atr_frac=4.0,
        limit_mode=False, commission_per_trade=14.5, point_value=50.0,
        num_contracts=1, initial_capital=80000.0)

    research, _ = _simulate_fast(
        O, H, L, C, [2.0] * 3, [3.0] * 3, buy.copy(), shr.copy(), dts, 0,
        **kwargs, simulate_stop_profit=True)
    live, _ = _simulate_fast(
        O, H, L, C, [2.0] * 3, [3.0] * 3, buy.copy(), shr.copy(), dts, 0,
        **kwargs, simulate_stop_profit=False)

    assert research[0]["reason"] == reason and research[0]["exit_bar"] == 1
    assert live[0]["reason"] == "nbar" and live[0]["exit_bar"] == 2


@pytest.mark.parametrize(("side", "reason"), [
    ("buy", "stop"), ("buy", "profit"),
    ("short", "stop"), ("short", "profit")])
def test_live_order_flow_ignores_stop_profit_and_still_emits_nbar(tmp_path, side, reason):
    entry_pos = 150
    _, H, L, _, buy, shr, _ = stop_profit_fixture(side, reason)
    df = flat_df()
    df.iloc[entry_pos + 1, df.columns.get_loc("high")] = H[1]
    df.iloc[entry_pos + 1, df.columns.get_loc("low")] = L[1]
    if side == "buy":
        df.iloc[entry_pos + 2, df.columns.get_loc("high")] = 104.5
        df.iloc[entry_pos + 2, df.columns.get_loc("low")] = 96.5
    else:
        df.iloc[entry_pos + 2, df.columns.get_loc("high")] = 103.0
        df.iloc[entry_pos + 2, df.columns.get_loc("low")] = 95.5
    strategyS4003.stop_period1 = 15
    trader = S4003LiveTrade(
        make_config(tmp_path, live_trade=False), do_trade_fn=TradeStub(),
        prepare_fn=scripted_prepare({entry_pos: side}))

    feed(trader, df, entry_pos)
    assert feed(trader, df, entry_pos + 1) is None
    assert feed(trader, df, entry_pos + 2) is None
    assert trader.position == (1 if side == "buy" else -1)
    action = feed(trader, df, entry_pos + 15)

    assert action["event"] == ("SELL (nbar)" if side == "buy" else "COVER (nbar)")
    assert action["pos_after"] == 0


@pytest.mark.parametrize(("trade_type", "action", "side", "position"), [
    ("Long", "SELL", "SLD", 1), ("Short", "BUY", "BOT", -1)])
def test_actual_child_fill_before_nbar_clears_engine_state_on_reconcile(
        tmp_path, trade_type, action, side, position):
    ib = QueueIBStub()
    ib.broker_quantity = float(position)
    stub = TradeStub()
    trader = S4003LiveTrade(
        make_config(tmp_path, live_trade=True), do_trade_fn=stub,
        save_execution_fn=lambda record, **kwargs: 1)
    trader.ib = ib
    trader.position = position
    entry_dt = pd.Timestamp("2025-08-01 09:00")
    trader.open_trade = {"type": trade_type, "entry_dt": entry_dt, "entry_bar": 150}
    trader.submitted_order_ids.add(304)

    partial, partial_fill = make_execution_fill(
        exec_id=f"PARTIAL-{trade_type}", order_id=304, parent_id=302,
        action=action, side=side, quantity=0.5, order_type="LMT")
    trader.on_exec_details(partial, partial_fill)
    assert trader._reconcile_position_state()
    assert trader.open_trade is not None and trader.position == position

    final, final_fill = make_execution_fill(
        exec_id=f"FINAL-{trade_type}", order_id=304, parent_id=302,
        action=action, side=side, quantity=0.5, order_type="LMT")
    trader.on_exec_details(final, final_fill)
    ib.broker_quantity = 0.0
    assert trader._reconcile_position_state()
    assert trader.open_trade is None and trader.position == 0

    df = flat_df()
    trader.prepare_fn = scripted_prepare({150: "buy" if trade_type == "Long" else "short"})
    trader.bars_df = df.iloc[:166].copy()
    action = trader.evaluate_latest_bar()
    trader.process_order_queue()

    assert action is None and trader.position == 0
    assert stub.calls == []
