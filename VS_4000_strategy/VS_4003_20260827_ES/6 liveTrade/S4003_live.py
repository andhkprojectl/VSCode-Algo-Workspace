"""
S4003_live.py
=============
Live trade for VS_4003_20260827_ES (TASKS.md T4.1, PRD.md FR-6).

- Initializes a rolling in-memory DataFrame with the last `initMonths` months
  of MariaDB ticker1Min bars, backfills any gap to the previous completed
  minute from IB using the ingest.py fetch path, and upserts those bars to DB.
- Connects to IB TWS/Gateway and subscribes with
  reqHistoricalData(barSizeSetting='1 min', keepUpToDate=True). Each new-bar
  callback updates the rolling DataFrame and evaluates the strategy.
- Startup and mid-session IB/stream failures use 14 total attempts with
  5, 5, 60, 60, 60-second waits between attempts 1-6, then eight 300-second
  waits before attempts 7-14. Reconnect backfills and validates missing bars
  before re-subscribing. Unresolved gaps block new entries (not exits) until
  repair succeeds; backfilled historical signals never dispatch orders.
- Signal evaluation reuses strategyS4003._prepare and _simulate_fast from
  S4003_walkforward.py with fixed Live Trade w1/n1/e1 values and
  simulate_stop_profit=False so only broker brackets handle stop/profit exits;
  n-bar exits remain active. No code is imported from `1 Prelimary Test`.
- With isMktOrder=true (the FR-6 configuration), the live engine and doTrade0
  both use market-entry semantics at the entry bar Open. Stop/profit brackets
  retain the walk-forward anchors. If isMktOrder=false, entry reference prices
  use the walk-forward ATR limit offset instead.
- The engine's final-row 'eod' trade represents a still-open position. Order
  actions come from the engine/tracked-position diff: BUY/SHORT entries,
  BUY+COVER or SHORT+SELL reversals, and SELL/COVER for N-bar or force exits.
  Reversals use independent position-size Day exit and GTD entry orders with a
  position-size bracket. Stop/profit exits are left to the existing broker bracket.
- Every dbFlushEveryMin minutes, the last dbFlushLookbackMin minutes of bars,
  excluding the current minute, are upserted from memory to ticker1Min.
- Actual IB execution events are stored idempotently in the configured MariaDB
  execution table. The existing IB connection is reused for order dispatch.
- IB callbacks enqueue frozen, de-duplicated OrderRequest snapshots and never
  call doTrade0 or wait for quotes/orders. The main loop dispatches safety exits
  before entries, then drains signal logs. Failed/uncertain submissions preserve
  last-known state, block entries and reconcile IB positions/orders/executions;
  exit and reversal state changes wait for actual broker evidence.

SAFETY: config `Live Trade`.liveTrade=false -> OBSERVE mode. Signals and debug
records are written and position state is tracked, but doTrade0 is NEVER
called. Enable orders only after backtest/walkforward/other tests pass; live
ports 4001/7496 must not be used before paper validation.

No RF model is loaded: the Random-Forest gate is backtest-only research
(PRD.md FR-3/FR-6). Live signal evaluation is pure AFL with fixed w1/n1/e1.

Daily gate: config `Live Trade`.gateTake is written by the FR-6 daily SOP
from the walk-forward blank-OOS row's `taken` flag. gateTake=false suppresses
new BUY/SHORT entries for the day - every entry signal of the current ET date
is masked before the engine runs, so the engine opens no trade today and no
entry order is dispatched; positions entered on earlier days keep their
n1/force exits, and broker brackets and the Friday flatten are unaffected.

Config reload (FR-6): every 15 wall-clock minutes (minute 0/15/30/45 ET) the
Live Trade section is re-read. w1/n1/gateTake/isDebug are validated and
applied as one unit; w1/n1 are deferred while a position is open and applied
when flat, gateTake and isDebug apply immediately. Other key changes only log
a restart warning; malformed YAML or invalid values keep the last good values.

Session gates (FR-6): no new entries before Monday cmeOpenTime, after Friday
cmeCloseTime, or on weekends (those bars are still used for indicator warm-up
and existing positions keep their exits). Friday at cmeCloseTime-5min every
unfilled entry parent (and its bracket children) is cancelled, even when no
position is open, and any open position is flattened once with a limit order
at the last completed bar's close (Day TIF). No new entries from then to the
weekend.

Outputs (config `Live Trade`.outputFolder):
  S4003_live_signals.log     - 17-column PLACE_ORDER/FILL_ORDER/CANCELLED_ORDER
                               CSV with parentOrderId on fills and a fresh
                               reqMktData bid/ask snapshot per record;
                               legacy/old-header files are rotated
  S4003_doTrade0_debug.log   - doTrade0/IB order debug log
  trade_debug.log            - always-on operational events and order details;
                               isDebug=true adds per-new-bar OHLCV/signals and
                               verbose execution diagnostics

Import-safe: no IB/DB connection and no config access at import time.
"""

import csv
import json
import math
import os
import sys
import threading
import time as time_module
from datetime import datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import yaml
from collections import deque
from dataclasses import dataclass

_ROOT = Path(__file__).resolve().parents[3]
_STRATEGY_DIR = Path(__file__).resolve().parents[1] / "2 Strategy"
_WALKFORWARD_DIR = Path(__file__).resolve().parents[1] / "4 Walk Forward Test"
for _p in (str(_STRATEGY_DIR), str(_WALKFORWARD_DIR),
           str(_ROOT / "VS_0008_liveTrade"),
           str(_ROOT / "VS_0006_dataFunc" / "VS_6004_GetDataFromMariaDb"),
           str(_ROOT / "VS_0006_dataFunc" / "VS_6000_DataSource"),
           str(_ROOT / "VS_0007_dbAndFile" / "mariaDB")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from S4003_strategy import strategyS4003, loadStrategyConfig  # noqa: E402
import ibAutotrade  # noqa: E402
from ibAutotrade import doTrade0  # noqa: E402
from VS_6004_GetDataFromMariaDb import load_1Min_data_from_db  # noqa: E402
import ibMarketData  # noqa: E402  (ingest.py fetch logic, FR-6 init step 2)
import mariaDb  # noqa: E402      (saveDfToTicker5Min upsert, FR-6 init/flush)
# the walkforward's engine (bit-identical transcription of
# strategyS4003._simulate); importing S4003_walkforward also applies its fast
# _lin_reg_slope/_bars_since_min shims process-locally, so
# strategyS4003._prepare runs faster too
from S4003_walkforward import _simulate_fast  # noqa: E402

ET = ZoneInfo("America/New_York")
PROGRAM_NAME = "S4003_live.py"
SIGNAL_LOG_NAME = "S4003_live_signals.log"
SIGNAL_LOG_FIELDS = (
    "dateTime", "programName", "symbolName", "signalName", "type",
    "limitPrice", "stopLossPrice", "profitTakePrice", "numContracts",
    "returnCode", "fillPrice", "commission", "orderId", "parentOrderId",
    "execId", "bidPrice", "askPrice")
DOTRADE0_LOG_NAME = "S4003_doTrade0_debug.log"
DEBUG_LOG_NAME = "trade_debug.log"
_ENV_PATH = _ROOT / "VS_0002_config" / ".env"


@dataclass(frozen=True)
class OrderRequest:
    strategy: str
    event: str
    bar_dt: pd.Timestamp
    order_args: tuple
    position_before: int
    position_after: int
    priority: int
    open_trade_before: tuple | None
    open_trade_after: tuple | None
    cancel_pending: bool = False
    cancel_only: bool = False
    model_hash: str = ""
    model_parameters: tuple = ()

    @property
    def key(self):
        return self.strategy, self.bar_dt.isoformat(), self.event

    def arguments(self):
        return dict(self.order_args)


def _freeze_trade(trade):
    if trade is None:
        return None
    return tuple(sorted(trade.items(), key=lambda item: item[0]))


def _thaw_trade(trade):
    return None if trade is None else dict(trade)


def _load_db_env():
    """Load DB credentials from VS_0002_config/.env (mariaDb.saveDfToTicker5Min
    reads DB_* via os.getenv at call time)."""
    try:
        from dotenv import load_dotenv
        if _ENV_PATH.exists():
            load_dotenv(dotenv_path=str(_ENV_PATH), override=False)
    except ImportError:
        pass


# ---------------------------------------------------------------------------
# config
# ---------------------------------------------------------------------------
def loadLiveTradeConfig(config_path=None) -> dict:
    """Return the `Live Trade` section of the local strategy config."""
    if config_path is None:
        config_path = (_ROOT / "VS_4000_strategy" / "VS_4003_20260827_ES"
                       / "config.yaml")
    config_path = Path(config_path)
    if not config_path.exists():
        return {}
    with open(config_path, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    return cfg.get("Live Trade") or {}


def _et_naive(dt):
    """Normalize any datetime to US/Eastern-naive (MariaDB stamp convention,
    same as VS_6005_1_1min_glm.py)."""
    dt = pd.Timestamp(dt)
    if dt.tzinfo is not None:
        dt = dt.tz_convert(ET).tz_localize(None)
    return dt.to_pydatetime()


# ---------------------------------------------------------------------------
# live trader
# ---------------------------------------------------------------------------
class S4003LiveTrade:
    """Rolling-bars live trader for strategyS4003.

    Signal evaluation follows `4 Walk Forward Test/S4003_walkforward.py`:
    strategyS4003._prepare + _simulate_fast (imported from
    S4003_walkforward.py) on a rolling warm-up window with entries gated to
    the live-start bar and fixed w1/n1/e1 from config. do_trade_fn /
    prepare_fn are injectable so the signal->order mapping can be
    unit-tested offline with a stubbed doTrade0 and scripted signals.
    """

    MIN_BARS = 150  # warm-up guard: percentile(100) + vwap50 need history
    IB_CONNECT_MAX_ATTEMPTS = 14
    IB_RETRY_DELAYS_SEC = (
        5, 5, 60, 60, 60,
        300, 300, 300, 300, 300, 300, 300, 300,
    )

    def __init__(self, config=None, do_trade_fn=None, prepare_fn=None,
                 fetch_history_fn=None, save_df_fn=None,
                 ensure_execution_table_fn=None, save_execution_fn=None,
                 ib_factory=None, sleep_fn=None):
        _load_db_env()
        self.config = loadLiveTradeConfig() if config is None else (config or {})
        cfg = self.config

        self.symbol = cfg.get("symbolName", "ES")
        self.ticker_type = cfg.get("tickerType", "FU")
        self.future_exchange = cfg.get("futureExchange", "CME")
        self.table_name = cfg.get("tableName", "ticker1Min")
        self.execution_table_name = cfg.get("executionTableName", "tradeExecution")
        self.init_months = int(cfg.get("initMonths", 6))
        self.is_con_future = bool(cfg.get("isConFuture", True))
        self.future_expire_date = cfg.get("futureExpireDate")
        self.db_flush_every_min = int(cfg.get("dbFlushEveryMin", 8))
        self.db_flush_lookback_min = int(cfg.get("dbFlushLookbackMin", 12))
        self.trade_host = cfg.get("tradeHost", "127.0.0.1")
        self.trade_port = int(cfg.get("tradePort", 4002))
        self.client_id = int(cfg.get("clientId", 1))
        self.ib_timezone = str(cfg.get("ibTimezone", "UTC"))
        self.position_size = int(cfg.get("positionSize", 1))
        self.live_trade = bool(cfg.get("liveTrade", False))
        self.is_debug = bool(cfg.get("isDebug", False))
        # doTrade0 order parameters
        self.symbol_type = int(cfg.get("symbolType", 1))
        if cfg.get("tickSize") is not None:
            self.ib_controller_tick_size = int(round(float(cfg["tickSize"]) * 10000))
        else:
            self.ib_controller_tick_size = int(cfg.get("ibControllerTickSize", 2500))
        self.is_intra_day = bool(cfg.get("isIntraDay", True))
        self.order_timeout_sec = int(cfg.get("orderTimeoutSec", 300))
        # FR-6 week-open gate + Friday flatten (times are ET, "HH:MM")
        self.cme_open_time = str(cfg.get("cmeOpenTime", "09:30"))
        self.cme_close_time = str(cfg.get("cmeCloseTime", "17:00"))
        self._cme_open_t = self._parse_hhmm(self.cme_open_time)
        self._cme_close_t = self._parse_hhmm(self.cme_close_time)
        self._last_flatten_date = None
        self.is_mkt_order = bool(cfg.get("isMktOrder", False))
        self.max_tick_buy_short_slip = int(cfg.get("maxNumTickSize4BuyShortSlippage", 4))
        self.max_tick_stp_lmt_slip = int(cfg.get("maxNumTickSize4StpLmtOrderSlippage", 4))

        self.output_folder = cfg.get("outputFolder") or str(
            _ROOT / "VS_4000_strategy" / "VS_4003_20260827_ES" / "6 liveTrade")
        os.makedirs(self.output_folder, exist_ok=True)
        self.signal_log_path = os.path.join(self.output_folder, SIGNAL_LOG_NAME)
        self.debug_log_path = os.path.join(self.output_folder, DEBUG_LOG_NAME)
        # route the doTrade0 debug log into the live-trade output folder
        ibAutotrade.LOG_FILE = os.path.join(self.output_folder, DOTRADE0_LOG_NAME)

        # walkforward _set_params pattern: Strategy section first, then the
        # fixed w1/n1/e1 from the Live Trade section override (TASKS.md T4.1)
        strategyS4003.applyStrategyConfig(loadStrategyConfig())
        self.w1 = float(cfg.get("w1", strategyS4003.profit_mult))
        self.n1 = int(cfg.get("n1", strategyS4003.stop_period1))
        self.e1 = float(cfg.get("e1", strategyS4003.entry_limit_atr_frac))
        # FR-6 daily gate (written by the daily SOP from the walk-forward
        # blank-OOS row's `taken` flag): False = no new entries today
        self.gate_take = bool(cfg.get("gateTake", True))
        self.lookback_bars = int(cfg.get("lookbackBars", 3000))
        strategyS4003.profit_mult = self.w1
        strategyS4003.stop_period1 = self.n1
        strategyS4003.entry_limit_atr_frac = self.e1
        strategyS4003.num_contracts = self.position_size
        strategyS4003.initial_capital = float(
            cfg.get("initCapital", strategyS4003.initial_capital))
        strategyS4003.entry_price_mode = "market" if self.is_mkt_order else "limit"
        if cfg.get("pointValue") is not None:  # FR-7: Live Trade pointValue
            strategyS4003.point_value = float(cfg["pointValue"])

        self.do_trade_fn = doTrade0 if do_trade_fn is None else do_trade_fn
        self.prepare_fn = prepare_fn or strategyS4003._prepare
        # FR-6 init/flush helpers (injectable for offline tests)
        self.fetch_history_fn = (ibMarketData.getAllTypesTicketDataWithTimeFromIB
                                 if fetch_history_fn is None else fetch_history_fn)
        self.save_df_fn = (mariaDb.saveDfToTicker5Min
                           if save_df_fn is None else save_df_fn)
        self.ensure_execution_table_fn = (
            mariaDb.ensureTradeExecutionTable
            if ensure_execution_table_fn is None else ensure_execution_table_fn)
        self.save_execution_fn = (mariaDb.saveTradeExecution
                                  if save_execution_fn is None else save_execution_fn)
        self._ib_factory = ib_factory
        self._sleep_fn = time_module.sleep if sleep_fn is None else sleep_fn
        self.quote_wait_sec = 2.0
        self.quote_poll_sec = 0.1

        self.bars_df = pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
        self.position = 0            # +1 long, -1 short, 0 flat (strategy-side view)
        self.open_trade = None       # engine trade dict of the adopted open position
        self.seen_closed = set()     # (type, entry_dt, exit_dt) of processed closes
        self.trade_start_ts = None   # entries gated to >= this ts (set in start_stream)
        self.last_eval_bar_dt = None  # dedup: evaluate each new bar once
        self.last_db_flush = None    # wall-clock of the last periodic DB flush
        self.submitted_order_ids = set()
        self.submitted_order_details = {}
        self.pending_executions = {}
        self.saved_execution_ids = set()
        self.logged_execution_ids = set()
        self.pending_cancellations = {}
        self.handled_cancelled_order_ids = set()
        self.logged_cancelled_order_ids = set()
        self._signal_log_lock = threading.Lock()
        self._signal_log_queue = deque()
        self._signal_log_queue_lock = threading.Lock()
        self._order_queue = deque()
        self._order_queue_keys = set()
        self._order_queue_lock = threading.Lock()
        self._order_dispatch_lock = threading.Lock()
        self.last_order_action = None
        self.order_mismatch_blocks_entries = False
        self.unresolved_order = None
        self._position_reconciliation_required = False
        self._debug_log_lock = threading.Lock()
        self._last_engine_event = "HOLD"
        self._last_engine_exit = None
        self.ib = None
        self.contract = None
        self.live_bars = None
        self._ib_recovery_required = False
        self._outage_started_at = None
        self._outage_last_bar_ts = None
        self.data_gap_blocks_entries = False
        self._data_gap_entry_block_ts = None
        self._data_gap_missing = []
        self._next_data_gap_repair_at = None
        self._last_repair_bars = 0
        self.accepted_data_gaps = self._parse_accepted_data_gaps(
            cfg.get("acceptedDataGaps"))
        self._stream_min_bar_ts = None
        self._stopping = False
        # FR-6 config reload state (15 wall-clock minutes)
        self._startup_cfg = dict(cfg)
        self._reload_warned_keys = set()
        self._last_reload_slot = None
        self._pending_w1n1 = None

    # ------------------------------------------------------------------
    # logging
    # ------------------------------------------------------------------
    @staticmethod
    def _log_timestamp(value=None):
        timestamp = pd.Timestamp.now(tz=ET) if value is None else pd.Timestamp(value)
        if timestamp.tzinfo is None:
            timestamp = timestamp.tz_localize(ET)
        else:
            timestamp = timestamp.tz_convert(ET)
        return timestamp.isoformat(sep=" ", timespec="seconds")

    def _ensure_signal_log_header(self):
        os.makedirs(self.output_folder, exist_ok=True)
        expected_header = ",".join(SIGNAL_LOG_FIELDS)
        if os.path.exists(self.signal_log_path) and os.path.getsize(self.signal_log_path) > 0:
            with open(self.signal_log_path, "r", encoding="utf-8", errors="replace") as fh:
                first_line = fh.readline().rstrip("\r\n")
            if first_line == expected_header:
                return
            stem, suffix = os.path.splitext(os.path.basename(self.signal_log_path))
            stamp = datetime.now(ET).strftime("%Y%m%d_%H%M%S")
            rotated_path = os.path.join(
                self.output_folder, f"{stem}_legacy_{stamp}{suffix}")
            counter = 1
            while os.path.exists(rotated_path):
                rotated_path = os.path.join(
                    self.output_folder, f"{stem}_legacy_{stamp}_{counter}{suffix}")
                counter += 1
            os.replace(self.signal_log_path, rotated_path)
            self.write_debug_log(f"legacy signal log rotated to [{rotated_path}]")
        with open(self.signal_log_path, "a", encoding="utf-8", newline="") as fh:
            if fh.tell() == 0:
                csv.writer(fh, lineterminator="\n").writerow(SIGNAL_LOG_FIELDS)

    @staticmethod
    def _valid_quote_price(value):
        try:
            value = float(value)
        except (TypeError, ValueError):
            return None
        return value if math.isfinite(value) and value > 0 else None

    def _get_signal_quote(self, record_type):
        bid_price = None
        ask_price = None
        request_error = None
        req = getattr(self.ib, "reqMktData", None)
        if self.contract is None or not callable(req):
            self.write_debug_log(
                f"signal quote unavailable for {record_type}: IB contract/reqMktData "
                "unavailable; bidPrice/askPrice left blank")
            return bid_price, ask_price

        request_started = False
        try:
            request_started = True
            ticker = req(self.contract, "", False, False)
            poll_interval = self.quote_poll_sec
            poll_count = max(1, int(math.ceil(self.quote_wait_sec / poll_interval)))
            for poll_index in range(poll_count):
                bid_price = self._valid_quote_price(getattr(ticker, "bid", None))
                ask_price = self._valid_quote_price(getattr(ticker, "ask", None))
                if bid_price is not None and ask_price is not None:
                    break
                if poll_index + 1 >= poll_count:
                    break
                sleep_fn = getattr(self.ib, "sleep", None)
                if not callable(sleep_fn):
                    break
                elapsed = poll_index * poll_interval
                sleep_fn(min(poll_interval, max(0.0, self.quote_wait_sec - elapsed)))
        except Exception as e:
            request_error = e
        finally:
            if request_started:
                try:
                    cancel = getattr(self.ib, "cancelMktData", None)
                    if callable(cancel):
                        cancel(self.contract)
                except Exception as e:
                    self.write_debug_log(
                        f"signal quote cleanup ERROR for {record_type}: [{e}]")

        missing = [name for name, value in (("bidPrice", bid_price),
                                            ("askPrice", ask_price)) if value is None]
        if request_error is not None or missing:
            details = []
            if request_error is not None:
                details.append(f"error=[{request_error}]")
            if missing:
                details.append(f"missing={','.join(missing)}")
            self.write_debug_log(
                f"signal quote unavailable for {record_type}: {';'.join(details)}; "
                "unavailable fields left blank")
        return bid_price, ask_price

    def _enqueue_signal_log(self, signal_name, record_type, kwargs):
        snapshot = tuple(sorted(kwargs.items(), key=lambda item: item[0]))
        with self._signal_log_queue_lock:
            self._signal_log_queue.append((signal_name, record_type, snapshot))

    def write_signal_log(self, signal_name, record_type, **kwargs):
        if ibAutotrade.is_ib_callback_context():
            self._enqueue_signal_log(signal_name, record_type, kwargs)
            return
        self._write_signal_log_now(signal_name, record_type, **kwargs)

    def process_signal_log_queue(self):
        processed = 0
        while True:
            with self._signal_log_queue_lock:
                if not self._signal_log_queue:
                    break
                signal_name, record_type, snapshot = self._signal_log_queue.popleft()
            self._write_signal_log_now(signal_name, record_type, **dict(snapshot))
            processed += 1
        return processed

    def _write_signal_log_now(self, signal_name, record_type, *, date_time=None,
                              limit_price=None, stop_loss_price=None,
                              profit_take_price=None, num_contracts=None,
                              return_code=None, fill_price=None, commission=None,
                              order_id=None, parent_order_id=None, exec_id=None):
        if ibAutotrade.is_ib_callback_context():
            raise RuntimeError("signal-log quote capture must run outside IB callbacks")
        bid_price, ask_price = self._get_signal_quote(record_type)
        row = {
            "dateTime": self._log_timestamp(date_time),
            "programName": getattr(self, "program_name", PROGRAM_NAME),
            "symbolName": self.symbol,
            "signalName": signal_name,
            "type": record_type,
            "limitPrice": limit_price,
            "stopLossPrice": stop_loss_price,
            "profitTakePrice": profit_take_price,
            "numContracts": num_contracts,
            "returnCode": return_code,
            "fillPrice": fill_price,
            "commission": commission,
            "orderId": order_id,
            "parentOrderId": parent_order_id,
            "execId": exec_id,
            "bidPrice": bid_price,
            "askPrice": ask_price,
        }
        with self._signal_log_lock:
            self._ensure_signal_log_header()
            with open(self.signal_log_path, "a", encoding="utf-8", newline="") as fh:
                csv.writer(fh, lineterminator="\n").writerow(
                    ["" if row[field] is None else row[field]
                     for field in SIGNAL_LOG_FIELDS])

    def write_debug_log(self, message):
        line = f"{self._log_timestamp()};{getattr(self, 'program_name', PROGRAM_NAME)};{message}\n"
        os.makedirs(self.output_folder, exist_ok=True)
        with self._debug_log_lock:
            with open(self.debug_log_path, "a", encoding="utf-8") as fh:
                fh.write(line)
        print(line.strip())

    def write_verbose_debug_log(self, message):
        if self.is_debug:
            self.write_debug_log(message)

    def _write_bar_debug(self, bar_dt, raw_buy=0, raw_short=0, action=None):
        if not self.is_debug or self.bars_df.empty:
            return
        bar = self.bars_df.iloc[-1]
        buy = int(action["buy"]) if action else int(raw_buy)
        short = int(action["short"]) if action else int(raw_short)
        sell = int(action["sell"]) if action else int(self._last_engine_exit == "SELL")
        cover = int(action["cover"]) if action else int(self._last_engine_exit == "COVER")
        event = action["event"] if action else self._last_engine_event
        position_before = action["pos_before"] if action else self.position
        position_after = action["pos_after"] if action else self.position
        ohlcv = {key: float(bar[key]) for key in ("open", "high", "low", "close", "volume")}
        if action:
            order = dict(action["order_params"])
            order.update({"event": action["event"],
                          "doTrade0Result": action["doTrade0_rs"],
                          "orderIds": action["order_ids"]})
        else:
            order = {"event": "NONE", "doTrade0Result": "NOT_CALLED"}
        signal = {"buy": buy, "sell": sell, "short": short, "cover": cover,
                  "event": event}
        self.write_debug_log(
            f"bar=[{self._log_timestamp(bar_dt)}];OHLCV={json.dumps(ohlcv, sort_keys=True)};"
            f"signal={json.dumps(signal, sort_keys=True, default=str)};"
            f"order={json.dumps(order, sort_keys=True, default=str)};"
            f"positionBefore=[{position_before}];positionAfter=[{position_after}]")


    # ------------------------------------------------------------------
    # initial history from MariaDB (FR-6 init step 1: last `initMonths` months)
    # ------------------------------------------------------------------
    def load_initial_history(self):
        end = pd.Timestamp.now(tz=ET).tz_localize(None)
        start = end - pd.DateOffset(months=self.init_months)
        df = load_1Min_data_from_db(self.symbol, str(start), str(end))
        df.index = pd.DatetimeIndex(df.index)
        self.bars_df = df[["open", "high", "low", "close", "volume"]].sort_index()
        self.write_debug_log(
            f"initial history loaded. symbol=[{self.symbol}] bars=[{len(self.bars_df)}] "
            f"initMonths=[{self.init_months}] "
            f"range=[{self.bars_df.index.min()}]..[{self.bars_df.index.max()}]")

    # ------------------------------------------------------------------
    # FR-6 init step 2: IB gap backfill (ingest.py logic) -> df + ticker1Min
    # ------------------------------------------------------------------
    @staticmethod
    def _prev_minute_et(now=None):
        """Previous completed 1-min bar stamp, US/Eastern-naive (DB stamp
        convention, same as ibMarketData.DB_TZ)."""
        now = pd.Timestamp.now(tz=ET) if now is None else pd.Timestamp(now)
        if now.tzinfo is None:
            now = now.tz_localize(ET)
        else:
            now = now.tz_convert(ET)
        return ((now - pd.Timedelta(minutes=1)).floor("min").tz_localize(None))

    def backfill_gap_from_ib(self, now=None, after_ts=None):
        """Fetch and merge completed bars after `after_ts` (or the latest
        in-memory bar) through the previous minute. Persist to MariaDB first,
        then de-duplicate/sort the rolling history and return the merge count."""
        if self.ib is None:
            return 0
        prev_min = self._prev_minute_et(now)
        if self.bars_df.empty:
            self.write_debug_log(
                "gap backfill skipped: in-memory dataframe empty "
                "(stream seed will cover recent bars)")
            return 0
        last_bar = (self.bars_df.index.max() if after_ts is None
                    else pd.Timestamp(_et_naive(after_ts)))
        if last_bar >= prev_min:
            self.write_debug_log(
                f"gap backfill not needed. last bar=[{last_bar}] "
                f"prev minute=[{prev_min}]")
            return 0
        start = last_bar + pd.Timedelta(minutes=1)
        fetch_end = prev_min + pd.Timedelta(minutes=1) if start == prev_min else prev_min
        self.write_debug_log(
            f"gap backfill from IB. [{start}]..[{prev_min}] (ingest.py logic)")
        df = self.fetch_history_fn(
            conn1=self.ib, symbolName=self.symbol,
            startDate=start.strftime("%Y%m%d"), startTime=start.strftime("%H%M"),
            endDate=fetch_end.strftime("%Y%m%d"), endTime=fetch_end.strftime("%H%M"),
            period1=1, tickerType=self.ticker_type,
            isConFuture=self.is_con_future,
            futureExpireDate=self.future_expire_date,
            futureExchange=self.future_exchange)
        if df is None or df.empty:
            self.write_debug_log("gap backfill: IB returned no bars")
            return 0
        idx = pd.to_datetime(df["date"].astype(str) + " " + df["time"].astype(str))
        keep = (idx >= start) & (idx <= prev_min)
        df = df.loc[keep].copy()
        if df.empty:
            self.write_debug_log("gap backfill: IB returned no bars in the requested gap")
            return 0
        idx = pd.to_datetime(df["date"].astype(str) + " " + df["time"].astype(str))
        unique = ~idx.duplicated(keep="last")
        df = df.loc[unique].copy()
        idx = idx.loc[unique]
        self.save_df_fn(df, tableName=self.table_name, isOverride=True)
        gap = pd.DataFrame({
            "open": df["open"].to_numpy(float),
            "high": df["high"].to_numpy(float),
            "low": df["low"].to_numpy(float),
            "close": df["close"].to_numpy(float),
            "volume": df["volume"].to_numpy(float),
        }, index=idx)
        gap = gap[~gap.index.duplicated(keep="last")].sort_index()
        self.bars_df = pd.concat([self.bars_df, gap])
        self._trim_rolling_history()
        self.write_debug_log(
            f"gap backfill done. bars=[{len(gap)}] saved to {self.table_name} "
            f"and merged; last bar now=[{self.bars_df.index.max()}]")
        return len(gap)

    def _trim_rolling_history(self):
        if self.bars_df.empty:
            return
        self.bars_df = self.bars_df[~self.bars_df.index.duplicated(keep="last")]
        self.bars_df.sort_index(inplace=True)
        cutoff = self.bars_df.index[-1] - pd.DateOffset(months=self.init_months)
        if self.bars_df.index[0] < cutoff:
            self.bars_df = self.bars_df.loc[self.bars_df.index >= cutoff]

    # ------------------------------------------------------------------
    # FR-6 periodic persist: every dbFlushEveryMin minutes write the last
    # dbFlushLookbackMin minutes of bars (current minute excluded) to MariaDB
    # ------------------------------------------------------------------
    def flush_recent_bars_to_db(self, now=None):
        """Write the last `dbFlushLookbackMin` minutes of bars (current minute
        bar excluded) from the in-memory dataframe to MariaDB tableName
        (upsert). Returns the number of rows sent."""
        if self.bars_df.empty:
            return 0
        now = (pd.Timestamp.now(tz=ET).tz_localize(None)
               if now is None else pd.Timestamp(_et_naive(now)))
        cur_min = now.floor("min")
        win_start = cur_min - pd.Timedelta(minutes=self.db_flush_lookback_min)
        win = self.bars_df[(self.bars_df.index >= win_start)
                           & (self.bars_df.index < cur_min)]
        if win.empty:
            return 0
        df_db = pd.DataFrame({
            "symbolName": self.symbol,
            "date": win.index.strftime("%Y-%m-%d"),
            "time": win.index.strftime("%H:%M:%S"),
            "open": win["open"].to_numpy(float),
            "high": win["high"].to_numpy(float),
            "low": win["low"].to_numpy(float),
            "close": win["close"].to_numpy(float),
            "volume": win["volume"].to_numpy(float),
        })
        n = self.save_df_fn(df_db, tableName=self.table_name, isOverride=True)
        self.write_debug_log(
            f"db flush. saved [{n}] bars [{win.index.min()}]..[{win.index.max()}] "
            f"to {self.table_name}")
        return n

    def maybe_flush_db(self, now=None):
        """Timer gate for flush_recent_bars_to_db (every dbFlushEveryMin
        minutes). Flush errors are logged, never raised into the stream."""
        now = (pd.Timestamp.now(tz=ET).tz_localize(None)
               if now is None else pd.Timestamp(_et_naive(now)))
        if (self.last_db_flush is not None
                and (now - self.last_db_flush).total_seconds()
                < self.db_flush_every_min * 60):
            return
        self.last_db_flush = now
        try:
            self.flush_recent_bars_to_db(now=now)
        except Exception as e:
            self.write_debug_log(f"db flush ERROR. [{e}]")

    # ------------------------------------------------------------------
    # contract (ibAutotrade symbol_type: 1 = future, 2 = stock)
    # ------------------------------------------------------------------
    def build_contract(self, ib):
        if self.symbol_type == 1:
            from ib_insync import ContFuture, Future
            if not self.is_con_future:
                if not self.future_expire_date:
                    raise ValueError("futureExpireDate is required when isConFuture=false")
                contract = Future(self.symbol, str(self.future_expire_date),
                                  self.future_exchange, includeExpired=True)
                ib.qualifyContracts(contract)
                return contract
            cont = ContFuture(self.symbol, self.future_exchange)
            ib.qualifyContracts(cont)
            contract = Future(localSymbol=cont.localSymbol,
                              exchange=self.future_exchange)
            ib.qualifyContracts(contract)
            return contract
        from ib_insync import Stock
        contract = Stock(self.symbol, "SMART", "USD")
        ib.qualifyContracts(contract)
        return contract

    def log_contract_identity(self):
        try:
            details = self.ib.reqContractDetails(self.contract)
            full_name = details[0].longName if details else "N/A"
        except Exception as e:
            full_name = f"N/A ({e})"
        contract = self.contract
        message = (
            f"IB contract fullName=[{full_name}];"
            f"localSymbol=[{getattr(contract, 'localSymbol', '')}];"
            f"expiry=[{getattr(contract, 'lastTradeDateOrContractMonth', '')}];"
            f"exchange=[{getattr(contract, 'exchange', '')}];"
            f"currency=[{getattr(contract, 'currency', '')}]")
        self.write_debug_log(message)

    # ------------------------------------------------------------------
    # IB streaming: reqHistoricalData(keepUpToDate=True) + bar-change callback
    # ------------------------------------------------------------------
    def _ensure_ib(self):
        if self.ib is not None:
            return
        if self._ib_factory is None:
            from ib_insync import IB
            self.ib = IB()
        else:
            self.ib = self._ib_factory()
        self.ib.TimezoneTWS = self.ib_timezone
        self.ib.disconnectedEvent += self.on_ib_disconnected
        self.ib.errorEvent += self.on_ib_error
        if self.live_trade:
            self.ib.execDetailsEvent += self.on_exec_details
            self.ib.orderStatusEvent += self.on_order_status

    def is_ib_connected(self):
        if self.ib is None:
            return False
        try:
            return bool(self.ib.isConnected())
        except Exception:
            return False

    @staticmethod
    def _parse_accepted_data_gaps(value):
        if value in (None, ""):
            return []
        if not isinstance(value, list):
            raise ValueError("acceptedDataGaps must be a list of {start, end} intervals")
        gaps = []
        for item in value:
            if not isinstance(item, dict) or "start" not in item or "end" not in item:
                raise ValueError("acceptedDataGaps entries require start and end")
            start = pd.Timestamp(_et_naive(item["start"]))
            end = pd.Timestamp(_et_naive(item["end"]))
            if start > end:
                raise ValueError("acceptedDataGaps start must be <= end")
            gaps.append((start, end))
        return gaps

    @staticmethod
    def _is_expected_market_minute(dt):
        dt = pd.Timestamp(dt)
        if dt.hour == 17:
            return False
        weekday = dt.weekday()
        if weekday == 5:
            return False
        if weekday == 6:
            return dt.time() >= time(18, 0)
        if weekday == 4:
            return dt.time() < time(17, 0)
        return True

    def _required_repair_minutes(self, start, end):
        for dt in pd.date_range(start, end, freq="min"):
            if not self._is_expected_market_minute(dt):
                continue
            if any(start_gap <= dt <= end_gap
                   for start_gap, end_gap in self.accepted_data_gaps):
                continue
            yield dt

    def _missing_repair_minutes(self, start, end):
        present = set(self.bars_df.index)
        return [dt for dt in self._required_repair_minutes(start, end)
                if dt not in present]

    @staticmethod
    def _format_gap_ranges(missing):
        if not missing:
            return ""
        missing = sorted(pd.Timestamp(dt) for dt in missing)
        ranges = []
        start = previous = missing[0]
        for dt in missing[1:]:
            if dt - previous != pd.Timedelta(minutes=1):
                ranges.append((start, previous))
                start = dt
            previous = dt
        ranges.append((start, previous))
        return ";".join(
            str(start) if start == end else f"{start}..{end}"
            for start, end in ranges)

    def _mark_ib_outage(self, reason):
        if self._stopping:
            return
        self._ib_recovery_required = True
        if self._outage_last_bar_ts is None and not self.bars_df.empty:
            self._outage_last_bar_ts = self.bars_df.index.max()
        if not self.data_gap_blocks_entries:
            self.data_gap_blocks_entries = True
            if self._outage_last_bar_ts is not None:
                self._data_gap_entry_block_ts = (
                    self._outage_last_bar_ts + pd.Timedelta(minutes=1))
        if self._outage_started_at is not None:
            return
        self._outage_started_at = datetime.now(ET)
        message = (f"IB connection/stream outage detected; reason=[{reason}] "
                   f"outageStart=[{self._outage_started_at}] "
                   f"lastInMemoryBar=[{self._outage_last_bar_ts}]")
        self.write_debug_log(f"WARNING: {message}")

    def _repair_reconnect_history(self, now=None):
        self._last_repair_bars = 0
        last_bar = self._outage_last_bar_ts
        if last_bar is None:
            self.write_debug_log(
                "DATA_GAP_BLOCKS_ENTRIES: no last in-memory bar is available "
                "for reconnect repair")
            return False
        start = last_bar + pd.Timedelta(minutes=1)
        end = self._prev_minute_et(now)
        try:
            self._last_repair_bars = self.backfill_gap_from_ib(
                now=now, after_ts=last_bar)
            self._trim_rolling_history()
        except Exception as exc:
            self.write_debug_log(f"reconnect repair ERROR: [{exc}]")

        self._data_gap_missing = self._missing_repair_minutes(start, end)
        ranges = self._format_gap_ranges(self._data_gap_missing)
        if (not self.bars_df.index.is_unique
                or not self.bars_df.index.is_monotonic_increasing):
            self.write_debug_log(
                f"DATA_GAP_BLOCKS_ENTRIES: invalid rolling index after repair; "
                f"range=[{start}..{end}]")
            return False
        if self._data_gap_missing:
            self.write_debug_log(
                f"DATA_GAP_BLOCKS_ENTRIES: missingCount=[{len(self._data_gap_missing)}] "
                f"ranges=[{ranges}]")
            return False
        self.write_debug_log(
            f"reconnect repair validated. range=[{start}]..[{end}] "
            f"repairedBars=[{self._last_repair_bars}]")
        return True

    def _clear_reconnect_repair(self):
        self.data_gap_blocks_entries = False
        self._data_gap_entry_block_ts = None
        self._data_gap_missing = []
        self._next_data_gap_repair_at = None
        self._outage_last_bar_ts = None
        self._outage_started_at = None

    def maybe_repair_data_gap(self, now=None):
        if (not self.data_gap_blocks_entries or self._ib_recovery_required
                or not self.is_ib_connected()):
            return False
        now = datetime.now(ET) if now is None else pd.Timestamp(now).to_pydatetime()
        if (self._next_data_gap_repair_at is not None
                and now < self._next_data_gap_repair_at):
            return False
        if self._repair_reconnect_history(now=now):
            self._clear_reconnect_repair()
            self.write_debug_log("DATA_GAP_RECOVERED: new entries re-enabled")
            return True
        self._next_data_gap_repair_at = now + timedelta(seconds=60)
        return False

    def on_ib_disconnected(self):
        self._mark_ib_outage("IB disconnectedEvent")

    def on_ib_error(self, req_id, error_code, error_string, contract=None):
        if error_code in (502, 504, 1100, 1101):
            self._mark_ib_outage(f"IB error {error_code}: {error_string}")
            return
        stream_req_id = getattr(self.live_bars, "reqId", None)
        if error_code == 162 and stream_req_id is not None and req_id == stream_req_id:
            self._mark_ib_outage(
                f"keepUpToDate stream dropped (IB error {error_code}): {error_string}")
            return
        self.write_debug_log(
            f"IB error reqId=[{req_id}];code=[{error_code}];"
            f"message=[{error_string}];contract=[{contract}]")

    def _connect_with_retry(self, reconnect=False):
        last_error = None
        for attempt in range(1, self.IB_CONNECT_MAX_ATTEMPTS + 1):
            try:
                self._ensure_ib()
                try:
                    self.ib.disconnect()
                except Exception:
                    pass
                self.ib.connect(
                    self.trade_host, self.trade_port, clientId=self.client_id)
                if not self.is_ib_connected():
                    raise ConnectionError("IB connect returned without an active connection")
                repair_ok = self._restore_connected_stream(reconnect=reconnect)
                self._ib_recovery_required = False
                if reconnect:
                    outage_end = datetime.now(ET)
                    outage_start = self._outage_started_at or outage_end
                    if repair_ok:
                        self._clear_reconnect_repair()
                        detail = (f"reconnect repair validated; "
                                  f"repairedBars=[{self._last_repair_bars}]")
                    else:
                        self.data_gap_blocks_entries = True
                        self._next_data_gap_repair_at = outage_end + timedelta(seconds=60)
                        detail = "DATA_GAP_BLOCKS_ENTRIES remains active"
                    message = (
                        f"IB reconnect and keepUpToDate re-subscription succeeded on "
                        f"attempt {attempt}/{self.IB_CONNECT_MAX_ATTEMPTS}; "
                        f"outageStart=[{outage_start}] outageEnd=[{outage_end}]. {detail}")
                    self.write_debug_log(message)
                elif attempt > 1:
                    self.write_debug_log(
                        f"IB startup connection/stream succeeded on attempt "
                        f"{attempt}/{self.IB_CONNECT_MAX_ATTEMPTS}")
                if not reconnect or repair_ok:
                    self._outage_started_at = None
                return
            except Exception as e:
                if (self.is_ib_connected() and not self._ib_recovery_required
                        and not isinstance(e, (ConnectionError, OSError, TimeoutError))):
                    raise
                last_error = e
                message = (f"IB {'reconnect' if reconnect else 'connection/stream'} "
                           f"attempt {attempt}/{self.IB_CONNECT_MAX_ATTEMPTS} failed: [{e}]")
                self.write_debug_log(message)
                if attempt < self.IB_CONNECT_MAX_ATTEMPTS:
                    delay = self.IB_RETRY_DELAYS_SEC[attempt - 1]
                    self.write_debug_log(
                        f"waiting {delay} seconds before IB attempt "
                        f"{attempt + 1}/{self.IB_CONNECT_MAX_ATTEMPTS}")
                    self._sleep_fn(delay)

        message = (f"IB connection/stream failed after "
                   f"{self.IB_CONNECT_MAX_ATTEMPTS} attempts; stopping program")
        if self.position != 0:
            message += ("; open position remains protected only by broker brackets; "
                        "n-bar and Friday exits have stopped - flatten manually in TWS/Gateway")
        self.write_debug_log(message)
        raise ConnectionError(message) from last_error

    def recover_connection(self, reason="IB connection/stream recovery requested"):
        self._mark_ib_outage(reason)
        self._connect_with_retry(reconnect=True)

    def _restore_connected_stream(self, reconnect=False):
        self.contract = self.build_contract(self.ib)
        self.log_contract_identity()
        repair_ok = True
        if reconnect:
            repair_ok = self._repair_reconnect_history()
        else:
            self.backfill_gap_from_ib()
        self._subscribe_live_bars(reconnect=reconnect)
        if reconnect:
            self._reconcile_executions()
            self._reconcile_order_statuses()
        return repair_ok

    def _subscribe_live_bars(self, reconnect=False):
        if not self.bars_df.empty:
            now_et = pd.Timestamp.now(tz=ET).tz_localize(None)
            days = max(1, (now_et - self.bars_df.index.max()).days + 1)
        else:
            days = 2
        days = min(days, 5)
        bars = self.ib.reqHistoricalData(
            self.contract, endDateTime="", durationStr=f"{days} D",
            barSizeSetting="1 min", whatToShow="TRADES", useRTH=False,
            formatDate=1, keepUpToDate=True)
        if not bars:
            raise ConnectionError("IB keepUpToDate subscription returned no bars")

        old_bars = self.live_bars
        if old_bars is not None and old_bars is not bars:
            try:
                old_bars.updateEvent -= self.on_bar_update
            except Exception:
                pass
        self.live_bars = bars
        self._stream_min_bar_ts = _et_naive(bars[-1].date) if reconnect else None
        seed_bars = bars[-1:] if reconnect else bars
        for b in seed_bars:
            self.bars_df.loc[_et_naive(b.date)] = [
                b.open, b.high, b.low, b.close, max(b.volume, 0.0)]
        self._trim_rolling_history()
        if not reconnect or self.trade_start_ts is None:
            if not self.bars_df.empty:
                self.trade_start_ts = self.bars_df.index[-1]
        bars.updateEvent += self.on_bar_update
        stream_label = ("started" if not reconnect else
                        "re-subscribed (DATA_GAP_BLOCKS_ENTRIES)"
                        if self.data_gap_blocks_entries else
                        "re-subscribed (repair validated)")
        self.write_debug_log(
            f"stream {stream_label}. "
            f"{self.trade_host}:{self.trade_port} "
            f"clientId={self.client_id} contract=[{self.contract.localSymbol}] "
            f"w1={self.w1} n1={self.n1} e1={self.e1} "
            f"tradeStart=[{self.trade_start_ts}] isDebug=[{self.is_debug}] "
            f"gateTake=[{self.gate_take}] "
            f"isMktOrder=[{self.is_mkt_order}] "
            f"liveTrade=[{self.live_trade}] mode=[{'LIVE' if self.live_trade else 'OBSERVE'}]")

    def start_stream(self):
        self._stopping = False
        if self.bars_df.empty:
            self.load_initial_history()
        self._ensure_ib()
        if self.live_trade:
            self.ensure_execution_table_fn(tableName=self.execution_table_name)
        self._connect_with_retry(reconnect=False)

    def on_bar_update(self, bars, has_new_bar):
        """IB callback: update bars and enqueue order/log work only."""
        with ibAutotrade.ib_callback_context():
            for b in bars:
                bar_dt = _et_naive(b.date)
                if (self._stream_min_bar_ts is not None
                        and bar_dt < self._stream_min_bar_ts):
                    continue
                self.bars_df.loc[bar_dt] = [
                    b.open, b.high, b.low, b.close, max(b.volume, 0.0)]
            self.maybe_reload_config()
            if not has_new_bar:
                return
            self.write_verbose_debug_log(
                f"hasNewBar=True;bar=[{self._log_timestamp(self.bars_df.index[-1])}]")
            self._trim_rolling_history()
            self.evaluate_latest_bar()

    # ------------------------------------------------------------------
    # FR-6 week-open gate + Friday flatten session rules
    # ------------------------------------------------------------------
    @staticmethod
    def _parse_hhmm(value):
        hh, mm = str(value).split(":")[:2]
        return time(int(hh), int(mm))

    def _session_state(self, bar_dt):
        """Session state for an ET-naive bar timestamp: 'in_session' (orders
        allowed), 'closed' (week-open gate / weekend - warm-up only, no new
        entries), or 'flatten' (Friday cmeCloseTime-5min .. cmeCloseTime -
        force-flatten window, no new entries)."""
        d = bar_dt.date()
        wd = d.weekday()                    # Mon=0 .. Sun=6
        if wd >= 5:
            return "closed"                 # weekend: idle, warm-up only
        if wd == 0 and bar_dt.time() < self._cme_open_t:
            return "closed"                 # before Monday cmeOpenTime
        if wd == 4:
            close_dt = datetime.combine(d, self._cme_close_t)
            if bar_dt >= close_dt:
                return "closed"             # after Friday cmeCloseTime
            if bar_dt >= close_dt - timedelta(minutes=5):
                return "flatten"            # last 5 minutes before Friday close
        return "in_session"

    def _cancel_pending_entry_parents(self, bar_dt):
        """Friday flatten (FR-6/§4): cancel every unfilled entry parent (and
        its bracket children) for the symbol, even when no position is open,
        so a pending parent can never fill into the close. Mirrors the AFL
        cancel_pending_order semantics (PreSubmitted/Submitted orders)."""
        symbol = (getattr(self.contract, "symbol", None)
                  or getattr(self.contract, "localSymbol", None)
                  or str(self.contract))
        cancelled = 0
        try:
            open_trades_fn = getattr(self.ib, "openTrades", None)
            trades = list(open_trades_fn()) if callable(open_trades_fn) else []
            for trade in trades:
                order_symbol = getattr(getattr(trade, "contract", None),
                                       "symbol", None)
                status = getattr(getattr(trade, "orderStatus", None),
                                 "status", None)
                if order_symbol != symbol:
                    continue
                if status not in ("PreSubmitted", "Submitted",
                                  "PendingSubmit", "ApiPending"):
                    continue
                self.ib.cancelOrder(trade.order)
                cancelled += 1
                self.write_debug_log(
                    f"Friday flatten: cancelled unfilled order "
                    f"{getattr(trade.order, 'orderId', '?')} for {symbol}")
        except Exception as e:
            self.write_debug_log(
                f"Friday flatten: cancel open orders failed for {symbol}: [{e}]")
            return
        self.write_debug_log(
            f"Friday flatten (cmeCloseTime {self.cme_close_time} - 5 min): "
            f"{cancelled} unfilled order(s) cancelled for {symbol} "
            f"(entry parents and bracket children)")

    # ------------------------------------------------------------------
    # strategy evaluation on the latest bar change (walkforward engine path)
    # ------------------------------------------------------------------
    def _simulate_signals(self, sig, dts, pre, buy0, shr0):
        trades, _eq = _simulate_fast(
            sig["Open"].tolist(), sig["High"].tolist(), sig["Low"].tolist(),
            sig["Close"].tolist(), sig["atr14"].tolist(),
            sig["max3BarAtr14_1"].tolist(), buy0, shr0, dts, pre,
            strategyS4003.profit_mult, strategyS4003.stop_period1,
            strategyS4003.entry_limit_atr_frac,
            strategyS4003.entry_price_mode == "limit",
            strategyS4003.commission_per_trade, strategyS4003.point_value,
            strategyS4003.num_contracts, strategyS4003.initial_capital,
            simulate_stop_profit=False)
        return trades

    def evaluate_latest_bar(self):
        """Evaluate signals for the just-opened bar (last df row) the way
        S4003_walkforward.py does: prepare the last `lookbackBars` rows, run
        _simulate_fast (the walkforward's engine) with entries gated to the
        live-start bar, and derive order actions from the engine's
        trade-list diff. Entry signals come from the last CLOSED bar
        (buySig/shortSig are shifted), so the partial current bar never
        contaminates them. gateTake=false (the daily walk-forward gate,
        FR-6) masks the current ET day's entry signals: no new entries
        that day, open-position exits unaffected. Returns the action dict
        taken, or None."""
        df = self.bars_df
        if df.empty:
            return None
        cur_dt = df.index[-1]
        if cur_dt == self.last_eval_bar_dt:
            return None
        self.last_eval_bar_dt = cur_dt
        self._last_engine_event = "HOLD"
        self._last_engine_exit = None
        if len(df) < self.MIN_BARS:
            self._last_engine_event = "HOLD (warm-up)"
            self._write_bar_debug(cur_dt)
            return None

        sig = self.prepare_fn(df.iloc[-self.lookback_bars:])
        # raw (pre-mask) entry signals of the just-opened bar, for logging
        raw_buy = int(sig["buySig"].iloc[-1])
        raw_short = int(sig["shortSig"].iloc[-1])
        gate_note = ""
        if not self.gate_take:
            # daily walk-forward gate (FR-6): gateTake=false = no new
            # entries today. Mask EVERY entry signal of the current ET date
            # (not just the last bar - the window slides, so a masked bar's
            # signal would reappear on the next evaluation). Signals from
            # earlier days stay, so positions entered before today keep
            # their n1/force exits; broker brackets are unaffected.
            today_pos = np.nonzero(sig.index.date == cur_dt.date())[0]
            if len(today_pos):
                sig.iloc[today_pos, sig.columns.get_loc("buySig")] = 0
                sig.iloc[today_pos, sig.columns.get_loc("shortSig")] = 0
            if raw_buy or raw_short:
                gate_note = " (gateTake=false, entry suppressed)"
                self.write_debug_log(
                    f"gateTake=false: suppressed new "
                    f"{'BUY' if raw_buy else 'SHORT'} entry on bar [{cur_dt}]")
        state = self._session_state(cur_dt)
        if state == "flatten" and self._last_flatten_date != cur_dt.date():
            self._last_flatten_date = cur_dt.date()
            # Friday flatten (FR-6/§4): cancel every unfilled entry parent
            # (and its bracket children) even when no position is open, then
            # force-exit any open position (Day-TIF exit leg at the last
            # completed 1-min close); fire at most once per Friday.
            self._enqueue_cancel_only(cur_dt)
            if self.position != 0:
                close_px = float(sig["Close"].iloc[-2]) if len(sig) > 1 else float(sig["Close"].iloc[-1])
                self.write_debug_log(
                    f"Friday flatten (cmeCloseTime {self.cme_close_time} - 5 min): "
                    f"force exit at last completed bar close {close_px:.2f}")
                action = self._exit_order("Long" if self.position > 0 else "Short",
                                          "friday_flatten", cur_dt, close_px)
                self._write_bar_debug(cur_dt, raw_buy, raw_short, action)
                return action
        # Always mask out-of-session bars (week-open gate / weekend / Friday
        # flatten window): a pre-open or closed-window signal must not open a
        # trade later when the window slides back in-session. In-session bars
        # keep their signals, so earlier positions keep their n1/force exits.
        out_pos = [i for i, dt in enumerate(sig.index)
                   if self._session_state(dt) != "in_session"]
        if out_pos:
            sig.iloc[out_pos, sig.columns.get_loc("buySig")] = 0
            sig.iloc[out_pos, sig.columns.get_loc("shortSig")] = 0
        if state != "in_session" and (raw_buy or raw_short):
            gate_note = f" (session gate {state}, entry suppressed)"
            self.write_debug_log(
                f"session gate ({state}): suppressed new "
                f"{'BUY' if raw_buy else 'SHORT'} entry on bar [{cur_dt}]")
        if self.data_gap_blocks_entries:
            block_dt = self._data_gap_entry_block_ts or cur_dt
            blocked_pos = np.nonzero(sig.index >= block_dt)[0]
            if len(blocked_pos):
                sig.iloc[blocked_pos, sig.columns.get_loc("buySig")] = 0
                sig.iloc[blocked_pos, sig.columns.get_loc("shortSig")] = 0
            if raw_buy or raw_short:
                gate_note += " (DATA_GAP_BLOCKS_ENTRIES, entry suppressed)"
                self.write_debug_log(
                    f"DATA_GAP_BLOCKS_ENTRIES: suppressed new "
                    f"{'BUY' if raw_buy else 'SHORT'} entry on bar [{cur_dt}]")
        if self.order_mismatch_blocks_entries:
            block_dt = (self.unresolved_order.bar_dt
                        if self.unresolved_order is not None else cur_dt)
            blocked_pos = np.nonzero(sig.index >= block_dt)[0]
            if len(blocked_pos):
                sig.iloc[blocked_pos, sig.columns.get_loc("buySig")] = 0
                sig.iloc[blocked_pos, sig.columns.get_loc("shortSig")] = 0
            if raw_buy or raw_short:
                gate_note += " (ORDER_RECONCILIATION_REQUIRED, entry suppressed)"
                self.write_debug_log(
                    f"ORDER_RECONCILIATION_REQUIRED: suppressed new "
                    f"{'BUY' if raw_buy else 'SHORT'} entry on bar [{cur_dt}]")
        # same per-window inputs as S4003_walkforward._window_data: python
        # lists with entry signals before trade_start_ts zeroed (the mask
        # strategyS4003._simulate applies for trade_start_ts)
        dts = sig.index
        if self.trade_start_ts is not None:
            pre = int(np.count_nonzero(np.asarray(dts < self.trade_start_ts)))
        else:
            pre = 0
        buy0 = sig["buySig"].to_numpy(int).tolist()
        shr0 = sig["shortSig"].to_numpy(int).tolist()
        for i in range(pre):
            buy0[i] = 0
            shr0[i] = 0
        if raw_buy:
            self._last_engine_event = "BUY" + gate_note
        elif raw_short:
            self._last_engine_event = "SHORT" + gate_note
        trades = self._simulate_signals(sig, dts, pre, buy0, shr0)
        action = self._reconcile(sig, trades, cur_dt)
        self._write_bar_debug(cur_dt, raw_buy, raw_short, action)
        return action

    # ------------------------------------------------------------------
    # engine-state diff -> order actions
    # ------------------------------------------------------------------
    def _reconcile(self, sig, trades, cur_dt):
        """Diff the engine's trade list against the tracked strategy-side
        position and dispatch the matching orders. Returns the action dict
        taken, or None."""
        prev = self.open_trade
        open_tr = None
        new_closed = []
        for t in trades:
            if t["reason"] == "eod":
                open_tr = t            # engine force-closes any open position at
                continue               # the last row -> 'eod' means "open now"
            key = (t["type"], t["entry_dt"], t["exit_dt"])
            if key not in self.seen_closed:
                self.seen_closed.add(key)
                new_closed.append(t)

        close = None
        if prev is not None:
            still_open = (open_tr is not None
                          and open_tr["type"] == prev["type"]
                          and open_tr["entry_dt"] == prev["entry_dt"])
            if still_open:
                self._last_engine_event = f"HOLD {prev['type']}"
                return None
            close = next((t for t in new_closed
                          if t["type"] == prev["type"]
                          and t["entry_dt"] == prev["entry_dt"]), None)
            if close is None:
                # trade vanished from the sim: the entry bar completed and the
                # engine voided the trade (AFL same-bar cancel, Buy[i]=0)
                self._last_engine_event = f"VOID {prev['type']} (same-bar cancel)"
                self.write_debug_log(
                    f"engine voided {prev['type']} entry=[{prev['entry_dt']}] "
                    f"(same-bar cancel); broker bracket governs the real fill. "
                    f"bar=[{cur_dt}]")
                self._adopt(None)
            elif close["reason"] in ("stop", "profit"):
                self._last_engine_exit = "SELL" if prev["type"] == "Long" else "COVER"
                self._last_engine_event = (
                    f"{self._last_engine_exit} ({close['reason']}) via broker bracket")
                self.write_debug_log(
                    f"{prev['type']} exit [{close['reason']}] handled by broker "
                    f"bracket. entry=[{prev['entry_dt']}] "
                    f"exit=[{close['exit_dt']}] price=[{close['exit_price']:.2f}]")
                self._adopt(None)
            elif open_tr is None:
                if prev.get("ghost"):
                    self._last_engine_event = (
                        f"GHOST {prev['type']} ended ({close['reason']})")
                    self.write_debug_log(
                        f"ghost {prev['type']} ended [{close['reason']}], no "
                        f"order (entry was never dispatched). "
                        f"entry=[{prev['entry_dt']}]")
                    self._adopt(None)
                    return None
                cur_open = float(sig["Open"].iloc[-1])
                return self._exit_order(prev["type"], close["reason"],
                                        cur_dt, cur_open)
            # else: reversal - the exit leg rides with the new entry below

        if open_tr is None:
            return None

        side = "BUY" if open_tr["type"] == "Long" else "SHORT"
        if open_tr["entry_dt"] != cur_dt:
            # engine opened this trade on an earlier bar (startup gate or
            # missed bars): cannot place a retroactive order - track it as a
            # ghost so its later exits never emit orders either
            self._last_engine_event = f"{side} (ghost-adopted; no order)"
            self.write_debug_log(
                f"engine {side} entry=[{open_tr['entry_dt']}] predates the "
                f"live bar [{cur_dt}] - ghost-adopted, no orders")
            self._adopt(open_tr, ghost=True)
            return None

        o, stop_pt, atr_off = self._entry_prices(sig, open_tr["entry_dt"])
        w1 = strategyS4003.profit_mult
        if open_tr["type"] == "Long":
            limit_price = o if self.is_mkt_order else o - atr_off
            stop_loss = o - stop_pt
            profit_take = o + w1 * stop_pt
        else:
            limit_price = o if self.is_mkt_order else o + atr_off
            stop_loss = o + stop_pt
            profit_take = o - w1 * stop_pt

        # exit leg only when the broker really still holds the old side
        # (force/nbar close; stop/profit exits are broker-bracket business)
        exit_leg = (prev is not None and not prev.get("ghost")
                    and close is not None
                    and close["reason"] not in ("stop", "profit"))
        next_trade = dict(open_tr, ghost=False)
        if open_tr["type"] == "Long":
            return self._take("BUY+COVER" if exit_leg else "BUY", cur_dt,
                              buy=1, sell=0, short=0,
                              cover=1 if exit_leg else 0,
                              limit_price=limit_price, stop_loss=stop_loss,
                              profit_take=profit_take, new_pos=1,
                              open_trade_after=next_trade)
        return self._take("SHORT+SELL" if exit_leg else "SHORT", cur_dt,
                          buy=0, sell=1 if exit_leg else 0, short=1,
                          cover=0,
                          limit_price=limit_price, stop_loss=stop_loss,
                          profit_take=profit_take, new_pos=-1,
                          open_trade_after=next_trade)

    def _exit_order(self, trade_type, reason, cur_dt, cur_open):
        """Explicit exit order for engine closes the broker bracket does not
        perform (nbar / force without re-entry)."""
        if trade_type == "Long":
            return self._take(f"SELL ({reason})", cur_dt, buy=0, sell=1,
                              short=0, cover=0, limit_price=cur_open,
                              stop_loss=0.0, profit_take=0.0, new_pos=0,
                              open_trade_after=None)
        return self._take(f"COVER ({reason})", cur_dt, buy=0, sell=0,
                          short=0, cover=1, limit_price=cur_open,
                          stop_loss=0.0, profit_take=0.0, new_pos=0,
                          open_trade_after=None)

    def _adopt(self, trade, ghost=False):
        """Sync strategy-side position tracking with the engine state."""
        if trade is None:
            self.open_trade = None
            self.position = 0
            # FR-6 open-position deferral: apply pending w1/n1 once flat
            if self._pending_w1n1 is not None:
                w1, n1 = self._pending_w1n1
                self._pending_w1n1 = None
                self._apply_w1n1(w1, n1, source="reload (flat)")
        else:
            self.open_trade = dict(trade, ghost=ghost)
            self.position = 1 if trade["type"] == "Long" else -1

    # ------------------------------------------------------------------
    # FR-6 config reload: every 15 wall-clock minutes (minute 0/15/30/45 ET)
    # ------------------------------------------------------------------
    def _apply_w1n1(self, w1, n1, source="reload"):
        self.w1 = float(w1)
        self.n1 = int(n1)
        strategyS4003.profit_mult = self.w1
        strategyS4003.stop_period1 = self.n1
        self.write_debug_log(f"config {source}: applied w1={self.w1} n1={self.n1}")

    def maybe_reload_config(self, now=None, config_path=None):
        """Re-read config.yaml every 15 wall-clock minutes (minute 0/15/30/45
        ET). Whitelisted keys (w1, n1, gateTake, isDebug) are validated and
        applied as one unit - if any is missing/invalid, none of them change
        (last good values kept, error logged). Other key changes log a
        'restart required to apply' warning and keep the startup value.
        w1/n1 are deferred while a position is open; gateTake and isDebug
        apply immediately."""
        now = now or datetime.now(ET)
        slot = (now.date(), now.hour, now.minute // 15)
        if slot == self._last_reload_slot:
            return
        self._last_reload_slot = slot
        path = (Path(config_path) if config_path else
                _ROOT / "VS_4000_strategy" / "VS_4003_20260827_ES" / "config.yaml")
        try:
            with open(path, "r", encoding="utf-8") as f:
                all_cfg = yaml.safe_load(f) or {}
            cfg = all_cfg.get("Live Trade") or {}
            if not cfg:
                raise ValueError("Live Trade section missing/empty")
            wf = all_cfg.get("WalkForward Test") or {}
            g1 = (wf.get("param1") or {}).get("grid") or [1.5, 2.5]
            g2 = (wf.get("param2") or {}).get("grid") or [10, 25]
            w1 = float(cfg["w1"])
            n1 = int(cfg["n1"])
            if not isinstance(cfg.get("gateTake"), bool):
                raise ValueError("gateTake must be boolean")
            gate = cfg["gateTake"]
            if not (min(g1) <= w1 <= max(g1)):
                raise ValueError(f"w1={w1} outside grid span [{min(g1)}, {max(g1)}]")
            if not (min(g2) <= n1 <= max(g2)):
                raise ValueError(f"n1={n1} outside grid span [{min(g2)}, {max(g2)}]")
            if "isDebug" in cfg and not isinstance(cfg["isDebug"], bool):
                raise ValueError("isDebug must be boolean")
        except Exception as e:
            self.write_debug_log(f"config reload ERROR (kept last good values): [{e}]")
            return

        for k, v in cfg.items():
            if k in ("w1", "n1", "gateTake", "isDebug"):
                continue
            if k in self._reload_warned_keys:
                continue
            if k in self._startup_cfg and self._startup_cfg[k] != v:
                self._reload_warned_keys.add(k)
                self.write_debug_log(
                    f"config reload: {k} changed ({self._startup_cfg[k]} -> {v}); "
                    f"restart required to apply - keeping startup value")
            elif k not in self._startup_cfg:
                self._reload_warned_keys.add(k)
                self.write_debug_log(
                    f"config reload: new key {k}={v}; restart required to apply - ignoring")

        if bool(cfg.get("isDebug", self.is_debug)) != self.is_debug:
            self.is_debug = bool(cfg["isDebug"])
            self.write_debug_log(f"config reload: isDebug={self.is_debug}")
        if gate != self.gate_take:
            self.gate_take = gate
            self.write_debug_log(f"config reload: gateTake={gate}")
        if (w1, n1) != (self.w1, self.n1):
            if self.position != 0:
                self._pending_w1n1 = (w1, n1)
                self.write_debug_log(
                    f"config reload: w1/n1=({w1}, {n1}) stored as pending; "
                    f"applies when the engine is flat (open-position deferral)")
            else:
                self._apply_w1n1(w1, n1)

    @staticmethod
    def _entry_prices(sig, entry_dt):
        """(entry-bar Open, stop points, limit offset) at the engine's entry
        bar - the same anchors the engine uses (Open, max3BarAtr14_1,
        atr14[prev]/e1)."""
        pos = sig.index.searchsorted(entry_dt)
        o = float(sig["Open"].iloc[pos])
        stop_pt = float(sig["max3BarAtr14_1"].iloc[pos])
        atr_prev = float(sig["atr14"].iloc[pos - 1]) if pos > 0 else float("nan")
        if np.isnan(stop_pt):
            stop_pt = atr_prev
        if np.isnan(atr_prev):
            atr_prev = stop_pt
        return o, stop_pt, atr_prev / strategyS4003.entry_limit_atr_frac

    def _current_order_ids(self):
        trades_fn = getattr(self.ib, "trades", None)
        if not callable(trades_fn):
            return set()
        try:
            return {int(t.order.orderId) for t in trades_fn()}
        except Exception as e:
            self.write_debug_log(f"order-id snapshot ERROR. [{e}]")
            return set()

    def _order_signal_and_quantity(self, trade, legs):
        order = trade.order
        legs = list(legs or [])
        parent_id = getattr(order, "parentId", 0) or 0
        action = str(getattr(order, "action", "")).upper()
        tif = str(getattr(order, "tif", ""))
        if not parent_id and tif == "Day" and action == "BUY" and "COVER" in legs:
            signal_name = "COVER"
        elif not parent_id and tif == "Day" and action == "SELL" and "SELL" in legs:
            signal_name = "SELL"
        elif parent_id and "BUY" in legs:
            signal_name = "SELL"
        elif parent_id and "SHORT" in legs:
            signal_name = "COVER"
        elif "BUY" in legs:
            signal_name = "BUY"
        elif "SHORT" in legs:
            signal_name = "SHORT"
        elif legs:
            signal_name = legs[0]
        else:
            signal_name = "BUY" if action == "BUY" else "SELL"

        quantity = getattr(order, "totalQuantity", None)
        if quantity is None:
            quantity = getattr(getattr(trade, "orderStatus", None), "remaining", None)
        try:
            quantity = float(quantity)
            if not math.isfinite(quantity) or quantity <= 0:
                raise ValueError("invalid order quantity")
        except (TypeError, ValueError):
            quantity = float(self.position_size)
        return signal_name, quantity

    def _register_new_orders(self, before, legs=None):
        new_ids = self._current_order_ids() - before
        trades_fn = getattr(self.ib, "trades", None)
        try:
            trades = list(trades_fn()) if callable(trades_fn) else []
        except Exception as e:
            self.write_debug_log(f"order registration snapshot ERROR. [{e}]")
            trades = []
        for trade in trades:
            order_id = int(trade.order.orderId)
            if order_id not in new_ids:
                continue
            signal_name, quantity = self._order_signal_and_quantity(trade, legs)
            self.submitted_order_details[order_id] = {
                "signalName": signal_name, "numContracts": quantity}
        self.submitted_order_ids.update(new_ids)
        for order_id in sorted(new_ids):
            for record in self.pending_executions.pop(order_id, []):
                self._save_execution_record(record)
            pending = self.pending_cancellations.pop(order_id, None)
            if pending is not None:
                trade, detected_at = pending
                self.on_order_status(trade, detected_at=detected_at)
        return sorted(new_ids)

    def _save_cancellation_record(self, trade, detected_at):
        order_id = int(trade.order.orderId)
        if order_id in self.handled_cancelled_order_ids:
            return None
        details = self.submitted_order_details.get(order_id)
        if details is None:
            signal_name, quantity = self._order_signal_and_quantity(trade, None)
        else:
            signal_name = details["signalName"]
            quantity = details["numContracts"]
        status = str(getattr(trade.orderStatus, "status", ""))
        self.write_signal_log(
            signal_name, "CANCELLED_ORDER", date_time=detected_at,
            num_contracts=quantity, order_id=order_id)
        self.handled_cancelled_order_ids.add(order_id)
        self.logged_cancelled_order_ids.add(order_id)
        record = {
            "orderId": order_id, "signalName": signal_name,
            "numContracts": quantity, "status": status}
        self.write_debug_log(
            f"CANCELLED_ORDER logged. orderId=[{order_id}] status=[{status}] "
            f"signalName=[{signal_name}] numContracts=[{quantity}]")
        return record

    def on_order_status(self, trade, detected_at=None):
        with ibAutotrade.ib_callback_context():
            return self._on_order_status(trade, detected_at=detected_at)

    def _on_order_status(self, trade, detected_at=None):
        order = getattr(trade, "order", None)
        order_status = getattr(trade, "orderStatus", None)
        if order is None or order_status is None:
            return None
        try:
            order_id = int(order.orderId)
        except (TypeError, ValueError, AttributeError):
            return None
        if order_id in self.handled_cancelled_order_ids:
            return None
        contract = getattr(trade, "contract", None)
        ticker = str(getattr(contract, "symbol", ""))
        if ticker and ticker != self.symbol:
            return None
        status = str(getattr(order_status, "status", ""))
        if status not in ("Cancelled", "ApiCancelled", "Inactive"):
            return None
        self._position_reconciliation_required = True

        detected_at = detected_at or datetime.now(ET)
        if order_id not in self.submitted_order_ids:
            self.pending_cancellations[order_id] = (trade, detected_at)
            self.write_verbose_debug_log(
                f"cancellation deferred until order registration. orderId=[{order_id}] "
                f"status=[{status}]")
            return None

        try:
            filled = float(getattr(order_status, "filled", 0.0) or 0.0)
        except (TypeError, ValueError):
            filled = 0.0
        has_fills = bool(list(getattr(trade, "fills", None) or []))
        if filled > 0 or has_fills:
            self.handled_cancelled_order_ids.add(order_id)
            self.write_debug_log(
                f"cancelled order had fill(s); CANCELLED_ORDER not written. "
                f"orderId=[{order_id}] status=[{status}] filled=[{filled}]")
            return None
        return self._save_cancellation_record(trade, detected_at)

    def _reconcile_order_statuses(self):
        if self.ib is None:
            return []
        trades_fn = getattr(self.ib, "trades", None)
        if not callable(trades_fn):
            return []
        records = []
        try:
            for trade in list(trades_fn()):
                record = self.on_order_status(trade)
                if record is not None:
                    records.append(record)
        except Exception as e:
            self.write_debug_log(f"order-status reconciliation ERROR. [{e}]")
        return records

    def _reconcile_executions(self):
        if self.ib is None:
            return []
        trades_fn = getattr(self.ib, "trades", None)
        if not callable(trades_fn):
            return []
        records = []
        try:
            for trade in list(trades_fn()):
                for fill in list(getattr(trade, "fills", None) or []):
                    record = self.on_exec_details(trade, fill)
                    if record is not None:
                        records.append(record)
        except Exception as e:
            self.write_debug_log(f"execution reconciliation ERROR. [{e}]")
        return records

    # ------------------------------------------------------------------
    # immutable order queue and main-loop dispatch
    # ------------------------------------------------------------------
    def _model_order_snapshot(self):
        names = ("w1", "n1", "e1", "stn1", "sln1")
        params = tuple((name, getattr(self, name)) for name in names
                       if hasattr(self, name))
        return str(getattr(self, "model_hash", "") or ""), params

    def _enqueue_order_request(self, event, bar_dt, order_params, pos_before,
                               new_pos, open_trade_before, open_trade_after,
                               *, cancel_only=False):
        model_hash, model_parameters = self._model_order_snapshot()
        has_exit = bool(order_params.get("sell") or order_params.get("cover"))
        request = OrderRequest(
            strategy="S4003", event=event, bar_dt=pd.Timestamp(bar_dt),
            order_args=tuple(order_params.items()),
            position_before=int(pos_before), position_after=int(new_pos),
            priority=0 if cancel_only or has_exit else 1,
            open_trade_before=_freeze_trade(open_trade_before),
            open_trade_after=_freeze_trade(open_trade_after),
            cancel_pending=cancel_only, cancel_only=cancel_only,
            model_hash=model_hash, model_parameters=model_parameters)
        with self._order_queue_lock:
            if request.key in self._order_queue_keys:
                self.write_verbose_debug_log(
                    f"duplicate order request suppressed. key=[{request.key}]")
                return None
            self._order_queue.append(request)
            self._order_queue_keys.add(request.key)
        self.write_debug_log(
            f"order request queued. key=[{request.key}] priority=[{request.priority}] "
            f"positionBefore=[{request.position_before}] "
            f"intendedPositionAfter=[{request.position_after}] "
            f"modelHash=[{request.model_hash}]")
        return request

    def _enqueue_cancel_only(self, bar_dt):
        return self._enqueue_order_request(
            "FRIDAY_FLATTEN_CANCEL", bar_dt, {}, self.position, self.position,
            self.open_trade, self.open_trade, cancel_only=True)

    @staticmethod
    def _action_from_request(request):
        params = request.arguments()
        return {
            "event": request.event, "bar_dt": request.bar_dt,
            "buy": params.get("buy", 0), "sell": params.get("sell", 0),
            "short": params.get("short", 0), "cover": params.get("cover", 0),
            "limit_price": params.get("limitPrice"),
            "stop_loss": params.get("stopLossPrice"),
            "profit_take": params.get("profitTakePrice"),
            "pos_before": request.position_before,
            "pos_after": request.position_after,
            "mode": "LIVE", "order_params": params, "order_ids": [],
            "doTrade0_rs": "QUEUED", "request": request,
        }

    def _take(self, event, bar_dt, *, buy, sell, short, cover,
              limit_price, stop_loss, profit_take, new_pos,
              open_trade_after=...):
        pos_before = self.position
        if open_trade_after is ...:
            open_trade_after = self.open_trade
        order_params = {
            "autoTrade": type(self.ib).__name__ if self.ib is not None else None,
            "contract": str(getattr(self.contract, "localSymbol", self.contract)),
            "buy": buy, "sell": sell, "short": short, "cover": cover,
            "limitPrice": float(limit_price),
            "stopLossPrice": float(stop_loss),
            "profitTakePrice": float(profit_take),
            "numContracts": self.position_size,
            "ibControllerTickSize": self.ib_controller_tick_size,
            "isIntraDay": self.is_intra_day,
            "orderTimeoutSec": self.order_timeout_sec,
            "isMktOrder": self.is_mkt_order,
            "maxNumTickSize4BuyShortSlippage": self.max_tick_buy_short_slip,
            "maxNumTickSize4StpLmtOrderSlippage": self.max_tick_stp_lmt_slip,
            "symbolType": self.symbol_type,
            "host": self.trade_host, "port": self.trade_port,
            "clientId": self.client_id,
        }
        action = {
            "event": event, "bar_dt": pd.Timestamp(bar_dt), "buy": buy,
            "sell": sell, "short": short, "cover": cover,
            "limit_price": limit_price, "stop_loss": stop_loss,
            "profit_take": profit_take, "pos_before": pos_before,
            "pos_after": new_pos,
            "mode": "LIVE" if self.live_trade else "OBSERVE(liveTrade=false)",
            "order_params": order_params, "order_ids": [],
        }
        self._last_engine_event = event
        if self.live_trade:
            request = self._enqueue_order_request(
                event, bar_dt, order_params, pos_before, new_pos,
                self.open_trade, open_trade_after)
            action["doTrade0_rs"] = "QUEUED" if request is not None else "DUPLICATE"
            action["request"] = request
            return action

        action["doTrade0_rs"] = "SKIPPED"
        self.write_debug_log(
            f"order event=[{event}];bar=[{bar_dt}];pos={pos_before}->{new_pos};"
            f"mode=OBSERVE(liveTrade=false);"
            f"arguments={json.dumps(order_params, sort_keys=True, default=str)};"
            "doTrade0Result=\"SKIPPED\";orderIds=[]")
        self.position = new_pos
        self.open_trade = (_thaw_trade(_freeze_trade(open_trade_after)))
        if self.position == 0 and self._pending_w1n1 is not None:
            w1, n1 = self._pending_w1n1
            self._pending_w1n1 = None
            self._apply_w1n1(w1, n1, source="reload (flat)")
        return action

    def _pop_order_request(self):
        with self._order_queue_lock:
            if not self._order_queue:
                return None
            index = next((i for i, request in enumerate(self._order_queue)
                          if request.priority == 0), None)
            if index is None:
                request = self._order_queue.popleft()
            else:
                request = self._order_queue[index]
                del self._order_queue[index]
            self._order_queue_keys.discard(request.key)
            return request

    def process_order_queue(self):
        ibAutotrade.assert_order_dispatch_allowed()
        if not self._order_dispatch_lock.acquire(blocking=False):
            return 0
        processed = 0
        try:
            while True:
                request = self._pop_order_request()
                if request is None:
                    break
                if (request.priority > 0 and self.order_mismatch_blocks_entries):
                    self.write_debug_log(
                        f"ORDER_RECONCILIATION_REQUIRED: discarded queued entry "
                        f"key=[{request.key}]")
                    continue
                self.last_order_action = self._dispatch_order_request(request)
                processed += 1
        finally:
            self._order_dispatch_lock.release()
        return processed

    def _broker_position_quantity(self):
        positions_fn = getattr(self.ib, "positions", None)
        if not callable(positions_fn):
            return None
        try:
            quantity = 0.0
            for position in list(positions_fn()):
                contract = getattr(position, "contract", None)
                if str(getattr(contract, "symbol", "")) == self.symbol:
                    quantity += float(getattr(position, "position", 0.0) or 0.0)
            return quantity
        except Exception as exc:
            self.write_debug_log(f"broker position reconciliation ERROR. [{exc}]")
            return None

    def _has_pending_entry_parent(self):
        open_trades_fn = getattr(self.ib, "openTrades", None)
        if not callable(open_trades_fn):
            return None
        try:
            for trade in list(open_trades_fn()):
                order = getattr(trade, "order", None)
                status = str(getattr(getattr(trade, "orderStatus", None), "status", ""))
                contract = getattr(trade, "contract", None)
                if str(getattr(contract, "symbol", "")) != self.symbol:
                    continue
                if (not (getattr(order, "parentId", 0) or 0)
                        and status in ("PreSubmitted", "Submitted",
                                       "PendingSubmit", "ApiPending")):
                    return True
            return False
        except Exception as exc:
            self.write_debug_log(f"broker open-order reconciliation ERROR. [{exc}]")
            return None

    def _reconcile_position_state(self):
        request = self.unresolved_order
        if not self.live_trade or self.ib is None:
            return False
        quantity = self._broker_position_quantity()
        pending_parent = self._has_pending_entry_parent()
        if quantity is None or pending_parent is None:
            return False
        actual_position = 1 if quantity > 0 else (-1 if quantity < 0 else 0)
        self.position = actual_position
        self._position_reconciliation_required = False
        if request is None:
            if actual_position == 0 and not pending_parent and self.open_trade is not None:
                self._adopt(None)
            return True

        target = request.position_after
        target_quantity = 0 if target == 0 else self.position_size
        params = request.arguments()
        has_exit = bool(params.get("sell") or params.get("cover"))
        resolved = (actual_position == target
                    and abs(quantity) == target_quantity and not pending_parent)
        failed_entry_confirmed_flat = (
            not resolved and not has_exit and actual_position == 0
            and not pending_parent)
        if failed_entry_confirmed_flat:
            self.open_trade = _thaw_trade(request.open_trade_before)
            resolved = True
        if not resolved:
            self.write_verbose_debug_log(
                f"ORDER_RECONCILIATION_REQUIRED: key=[{request.key}] "
                f"brokerQuantity=[{quantity}] pendingParent=[{pending_parent}] "
                f"lastKnownPosition=[{self.position}]")
            return False

        if not failed_entry_confirmed_flat:
            self.open_trade = _thaw_trade(request.open_trade_after)
        self.position = actual_position
        self.unresolved_order = None
        self.order_mismatch_blocks_entries = False
        self.write_debug_log(
            f"ORDER_RECONCILED: key=[{request.key}] brokerQuantity=[{quantity}] "
            f"position=[{self.position}]")
        if self.position == 0 and self._pending_w1n1 is not None:
            w1, n1 = self._pending_w1n1
            self._pending_w1n1 = None
            self._apply_w1n1(w1, n1, source="reload (flat)")
        return True

    def _handle_order_failure(self, request, action, reason):
        self.unresolved_order = request
        self.order_mismatch_blocks_entries = True
        self._position_reconciliation_required = True
        self.write_debug_log(
            f"ORDER_SUBMISSION_MISMATCH: key=[{request.key}] reason=[{reason}] "
            f"result=[{action['doTrade0_rs']}] orderIds=[{action['order_ids']}]; "
            f"lastKnownPosition=[{request.position_before}] preserved; "
            f"intendedPositionAfter=[{request.position_after}] not assigned; "
            "new entries blocked; no automatic retry")
        self._reconcile_position_state()

    def _dispatch_order_request(self, request):
        ibAutotrade.assert_order_dispatch_allowed()
        action = self._action_from_request(request)
        if (not self.bars_df.empty
                and pd.Timestamp(self.bars_df.index[-1]) != request.bar_dt):
            action["doTrade0_rs"] = "STALE"
            self.write_debug_log(
                f"stale/backfilled order request discarded without dispatch. "
                f"key=[{request.key}] latestBar=[{self.bars_df.index[-1]}]")
            return action
        if request.cancel_only:
            self._cancel_pending_entry_parents(request.bar_dt)
            action["doTrade0_rs"] = "NOT_CALLED"
            self.write_debug_log(
                f"Friday cancellation request completed. key=[{request.key}]")
            return action

        params = request.arguments()
        if ((params["buy"] or params["short"])
                and self._has_pending_entry_parent() is True):
            action["doTrade0_rs"] = "PENDING_ORDER"
            self.write_debug_log(
                f"pending entry parent blocked order dispatch. key=[{request.key}]")
            return action
        legs = [name for name, enabled in (
            ("COVER", params["cover"]), ("SELL", params["sell"]),
            ("BUY", params["buy"]), ("SHORT", params["short"])) if enabled]
        before_order_ids = self._current_order_ids()
        error = None
        try:
            result = int(self.do_trade_fn(
                self.ib, self.contract, params["buy"], params["sell"],
                params["short"], params["cover"], params["limitPrice"],
                params["stopLossPrice"], params["profitTakePrice"],
                params["numContracts"], params["ibControllerTickSize"],
                params["isIntraDay"], params["isMktOrder"],
                params["maxNumTickSize4BuyShortSlippage"],
                params["maxNumTickSize4StpLmtOrderSlippage"],
                params["symbolType"], orderTimeoutSec=params["orderTimeoutSec"],
                port=params["port"], host=params["host"],
                client_id=params["clientId"]))
        except Exception as exc:
            error = exc
            result = -1
            self.write_debug_log(
                f"doTrade0 ERROR. key=[{request.key}] error=[{exc}]")
        finally:
            action["order_ids"] = self._register_new_orders(before_order_ids, legs)
            self._reconcile_executions()
            self._reconcile_order_statuses()
        action["doTrade0_rs"] = result
        completed_at = datetime.now(ET)
        placed_order_id = action["order_ids"][0] if action["order_ids"] else None
        for signal_name in legs:
            is_entry = signal_name in ("BUY", "SHORT")
            self.write_signal_log(
                signal_name, "PLACE_ORDER", date_time=completed_at,
                limit_price=params["limitPrice"],
                stop_loss_price=params["stopLossPrice"] if is_entry else 0.0,
                profit_take_price=params["profitTakePrice"] if is_entry else 0.0,
                num_contracts=params["numContracts"], return_code=result,
                order_id=placed_order_id)
        self.write_debug_log(
            f"order event=[{request.event}];bar=[{request.bar_dt}];"
            f"pos={request.position_before}->{request.position_after};mode=LIVE;"
            f"arguments={json.dumps(params, sort_keys=True, default=str)};"
            f"doTrade0Result={json.dumps(result)};"
            f"orderIds={json.dumps(action['order_ids'])};"
            f"modelHash=[{request.model_hash}];"
            f"modelParameters={json.dumps(request.model_parameters, default=str)}")

        if result <= 0 or not action["order_ids"]:
            reason = (f"exception={error}" if error is not None else
                      "doTrade0 returned no action" if result <= 0 else
                      "submission returned success but no new order IDs were discovered")
            self._handle_order_failure(request, action, reason)
            return action

        if params["sell"] or params["cover"]:
            self.open_trade = _thaw_trade(request.open_trade_before)
            self.position = request.position_before
            self.unresolved_order = request
            self.order_mismatch_blocks_entries = True
            self._position_reconciliation_required = True
            self.write_debug_log(
                f"ORDER_AWAITING_EXIT_FILL: key=[{request.key}] "
                f"lastKnownPosition=[{self.position}] preserved until IB execution "
                "and broker-position reconciliation")
            self._reconcile_position_state()
        else:
            self.open_trade = _thaw_trade(request.open_trade_after)
            self.position = request.position_after
        return action

    def _save_execution_record(self, record):
        exec_id = record["execId"]
        if exec_id not in self.logged_execution_ids:
            execution_time = pd.Timestamp(record["executionTimeUtc"]).tz_localize("UTC")
            commission = record.get("commission")
            self.write_signal_log(
                "BUY" if record["side"] == "BOT" else "SELL", "FILL_ORDER",
                date_time=execution_time, num_contracts=record["quantity"],
                fill_price=record["price"], commission=commission,
                order_id=record["orderId"],
                parent_order_id=record["parentOrderId"], exec_id=exec_id)
            self.logged_execution_ids.add(exec_id)
            if commission is None:
                self.write_debug_log(
                    f"commission report unavailable. execId=[{exec_id}] "
                    "FILL_ORDER commission left blank")
        if exec_id in self.saved_execution_ids:
            return 0
        try:
            saved = self.save_execution_fn(
                record, tableName=self.execution_table_name)
        except Exception as e:
            self.write_debug_log(f"execution DB save ERROR. execId=[{exec_id}] [{e}]")
            return 0
        self.saved_execution_ids.add(exec_id)
        self.write_debug_log(
            f"execution saved. execId=[{exec_id}] orderId=[{record['orderId']}] "
            f"{record['side']} {record['quantity']} {record['ticker']} "
            f"@ {record['price']} utc=[{record['executionTimeUtc']}]")
        self.write_verbose_debug_log(
            f"execution={json.dumps(record, sort_keys=True, default=str)}")
        return saved

    def on_exec_details(self, trade, fill):
        """Queue fill logging; the main loop performs quote/order reconciliation."""
        with ibAutotrade.ib_callback_context():
            return self._on_exec_details(trade, fill)

    def _on_exec_details(self, trade, fill):
        execution = getattr(fill, "execution", None)
        if execution is None:
            return None
        contract = getattr(fill, "contract", None) or getattr(trade, "contract", None)
        ticker = str(getattr(contract, "symbol", ""))
        if ticker != self.symbol:
            return None
        exec_id = str(getattr(execution, "execId", ""))
        if not exec_id or exec_id in self.saved_execution_ids:
            return None
        order_id_value = getattr(execution, "orderId", None)
        if order_id_value is None:
            order_id_value = trade.order.orderId
        order_id = int(order_id_value)
        parent_id = int(getattr(getattr(trade, "order", None), "parentId", 0) or 0)
        parent_order_id = parent_id or order_id
        execution_time = getattr(execution, "time", None) or getattr(fill, "time", None)
        when = (pd.Timestamp.now(tz="UTC") if execution_time is None
                else pd.Timestamp(execution_time))
        if when.tzinfo is None:
            when = when.tz_localize("UTC")
        else:
            when = when.tz_convert("UTC")
        quantity = getattr(fill, "quantity", None)
        if quantity is None:
            quantity = getattr(execution, "shares", 0)
        price = getattr(fill, "price", None)
        if price is None:
            price = getattr(execution, "price", 0)
        commission_report = getattr(fill, "commissionReport", None)
        commission = getattr(commission_report, "commission", None)
        if commission is not None:
            try:
                commission = float(commission)
                if not math.isfinite(commission) or abs(commission) >= 1e100:
                    commission = None
            except (TypeError, ValueError):
                commission = None
        record = {
            "strategy": "S4003",
            "ticker": ticker,
            "orderId": order_id,
            "parentOrderId": parent_order_id,
            "execId": exec_id,
            "executionTimeUtc": when.tz_localize(None).to_pydatetime(),
            "side": str(getattr(execution, "side", "")),
            "quantity": float(quantity),
            "price": float(price),
            "commission": commission,
            "exchangeName": str(getattr(execution, "exchange", "")),
            "account": str(getattr(execution, "acctNumber", "")),
        }
        self._position_reconciliation_required = True
        if order_id not in self.submitted_order_ids:
            pending = self.pending_executions.setdefault(order_id, [])
            if any(item["execId"] == exec_id for item in pending):
                return None
            pending.append(record)
            self.write_verbose_debug_log(
                f"execution deferred until order registration. execId=[{exec_id}] "
                f"orderId=[{order_id}]")
            return record
        self._save_execution_record(record)
        return record

    # ------------------------------------------------------------------
    def stop(self):
        self._stopping = True
        self.process_signal_log_queue()
        if self.live_bars is not None:
            try:
                self.live_bars.updateEvent -= self.on_bar_update
            except Exception:
                pass
        if self.ib is not None:
            try:
                self.ib.disconnect()
            except Exception:
                pass
        self.write_debug_log("stopped.")


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def main():
    trader = S4003LiveTrade()
    try:
        trader.start_stream()
        mode = "LIVE" if trader.live_trade else "OBSERVE (liveTrade=false - no orders)"
        print(f"S4003 live loop running [{mode}]. Ctrl+C to stop.")
        while True:
            if trader._ib_recovery_required or not trader.is_ib_connected():
                trader.recover_connection("IB connection/stream unavailable in live loop")
            try:
                trader.ib.sleep(1)
            except Exception as e:
                if trader.is_ib_connected() and not trader._ib_recovery_required:
                    raise
                trader.recover_connection(f"IB event loop failure: [{e}]")
                continue
            trader.process_order_queue()
            if trader._position_reconciliation_required:
                trader._reconcile_position_state()
            trader.process_signal_log_queue()
            trader.maybe_repair_data_gap()
            trader.maybe_flush_db()   # FR-6: periodic bars -> ticker1Min
    except KeyboardInterrupt:
        pass
    finally:
        trader.stop()


if __name__ == "__main__":
    main()
