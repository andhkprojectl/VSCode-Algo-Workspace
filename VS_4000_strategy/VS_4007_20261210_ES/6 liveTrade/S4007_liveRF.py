"""
S4007_liveRF.py
===============
Mandatory RF-enhanced live trader for VS_4000_strategy/VS_4007_20261210_ES
(CME ES futures, 1-minute Kalman-RSI + Random Forest gate + Futu OpenD orders).

Design : VS_0001_docs/VS_4007_design.md (FR-4007-6.1, FR-4007-7, FR-4007-7A)
Tasks  : VS_0001_docs/TASKS/VS_4007_task.md (Phase 8 T8.3-T8.5)
Futu   : VS_0001_docs/futu_design.md & VS_0008_liveTrade/futu/futuAutotrade.py

Architecture:
- Market data (1-minute bars, startup/reconnect gap backfill, periodic 8-min
  MariaDB persistence, and logging-time reqMktData bid/ask snapshots) comes
  from MariaDB (`IBTradingDb.ticker1Min`) + Interactive Brokers TWS/Gateway.
  IB is NEVER used for order placement (`ibAutotrade.py` is not imported).
- Order execution runs exclusively through Futu OpenD via
  `VS_0008_liveTrade/futu/futuAutotrade.py` (`AutoTrade(supervised=True)`,
  `doTrade0`, and main-loop `supervise_once()`):
    * `Live Trade.liveTrade: false` -> Futu `trd_env="SIMULATE"` (paper account)
    * `Live Trade.liveTrade: true`  -> Futu `trd_env="REAL"` (live account,
      `enable_real_trading=True`, native STOP/STOP_LIMIT + GTC mandatory)
    * `Live Trade.observeOnly: true` -> zero-order OBSERVE dry-run mode
- Random Forest inference is mandatory (`PRD.md` FR-6A): loads and validates
  one operator-promoted RF bundle from `Live Trade.rfModelPath` at startup
  (enforcing `modelType == "rf"`, `featureVersion == "S4007_v2"`, SHA-256 hash,
  and valid `strategyS4007` parameters). Evaluates only completed signal bar
  `iloc[-2]` for eligible entries, persists entry-bar vetoes, and runs
  `strategyS4007.simulate(..., simulate_stop_profit=False)` so stop/profit
  exits are broker-authoritative while NBAR (<=60) and RSI_TRAIL remain active.

Import-safe: no IB, MariaDB, or Futu OpenD connection at import time.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import hashlib
import json
import math
import os
import pickle
import re
import sys
import threading
import time as time_module
from collections import deque
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import joblib
import numpy as np
import pandas as pd
import yaml

_ROOT = Path(__file__).resolve().parents[3]
_STRATEGY_DIR = Path(__file__).resolve().parents[1] / "2 Strategy"
_BACKTEST_DIR = Path(__file__).resolve().parents[1] / "3 BackTest"
_FUTU_DIR = _ROOT / "VS_0008_liveTrade" / "futu"
for _p in (
    str(_STRATEGY_DIR),
    str(_BACKTEST_DIR),
    str(_FUTU_DIR),
    str(_ROOT / "VS_0006_dataFunc" / "VS_6004_GetDataFromMariaDb"),
    str(_ROOT / "VS_0006_dataFunc" / "VS_6000_DataSource"),
    str(_ROOT / "VS_0007_dbAndFile" / "mariaDB"),
):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import S4007_strategy as S  # noqa: E402
from S4007_strategy import (  # noqa: E402
    IndicatorCache,
    loadStrategyConfig,
    strategyS4007,
    validateConfig,
)
from S4007_backtest import FEATURE_VERSION, build_s4007_features  # noqa: E402
import futuAutotrade  # noqa: E402
from futuAutotrade import (  # noqa: E402
    AutoTrade as FutuAutoTrade,
    BUY as FUTU_BUY,
    DAY as FUTU_DAY,
    FutuContract,
    MARKET as FUTU_MARKET,
    NORMAL as FUTU_NORMAL,
    OPEN_STATUSES as FUTU_OPEN_STATUSES,
    REAL as FUTU_REAL,
    RECONCILIATION_REQUIRED as FUTU_RECON_REQ,
    SELL as FUTU_SELL,
    SIMULATE as FUTU_SIMULATE,
    TERMINAL_STATUSES as FUTU_TERMINAL_STATUSES,
    doTrade0 as futu_doTrade0,
)
from VS_6004_GetDataFromMariaDb import load_1Min_data_from_db  # noqa: E402
import ibMarketData  # noqa: E402
import mariaDb  # noqa: E402

ET = ZoneInfo("America/New_York")
PROGRAM_NAME = "S4007_liveRF.py"
STRATEGY_ID = "S4007"
SIGNAL_LOG_NAME = "S4007_liveRF_signals.log"
DECISION_LOG_NAME = "S4007_liveRF_decisions.log"
DEBUG_LOG_NAME = "S4007_liveRF_debug.log"
DOTRADE0_LOG_NAME = "S4007_liveRF_doTrade0_debug.log"

SIGNAL_LOG_FIELDS = (
    "dateTime", "programName", "symbolName", "signalName", "type",
    "limitPrice", "stopLossPrice", "profitTakePrice", "numContracts",
    "returnCode", "fillPrice", "commission", "orderId", "parentOrderId",
    "execId", "bidPrice", "askPrice",
)
DECISION_LOG_FIELDS = (
    "dateTime", "entryBar", "signalBar", "symbolName", "futuContractCode",
    "trdEnv", "direction", "pWin", "threshold", "decision", "reason",
    "modelHash", "entryMode", "krsiTrigger", "krsiPeriod", "exitMode",
    "nBars", "stopAtrMult", "profitAtrMult",
)

_ENV_PATH = _ROOT / "VS_0002_config" / ".env"
_DEFAULT_CONFIG_PATH = _ROOT / "VS_4000_strategy" / "VS_4007_20261210_ES" / "config.yaml"
_CALLBACK_STATE = threading.local()


def is_callback_context() -> bool:
    return getattr(_CALLBACK_STATE, "depth", 0) > 0


@contextlib.contextmanager
def callback_context():
    depth = getattr(_CALLBACK_STATE, "depth", 0)
    _CALLBACK_STATE.depth = depth + 1
    try:
        yield
    finally:
        _CALLBACK_STATE.depth = depth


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


def _load_env():
    """Load DB_* and optional FUTU_UNLOCK_PASSWORD from VS_0002_config/.env."""
    try:
        from dotenv import load_dotenv
        if _ENV_PATH.exists():
            load_dotenv(dotenv_path=str(_ENV_PATH), override=False)
    except ImportError:
        pass


def loadLiveTradeConfig(config_path=None) -> dict:
    """Return the `Live Trade` section of VS_4007_20261210_ES/config.yaml."""
    path = Path(config_path) if config_path else _DEFAULT_CONFIG_PATH
    if not path.exists():
        return {}
    with open(path, "r", encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh) or {}
    return cfg.get("Live Trade") or {}


def _et_naive(dt):
    """Normalize any datetime/Timestamp to ET-naive Python datetime (PRD FR-1)."""
    ts = pd.Timestamp(dt)
    if ts.tzinfo is not None:
        ts = ts.tz_convert(ET).tz_localize(None)
    return ts.to_pydatetime()


def _normalize_ohlcv(df: pd.DataFrame) -> pd.DataFrame:
    """Ensure TitleCase OHLCV columns with sorted unique ET-naive DatetimeIndex."""
    cols = ["Open", "High", "Low", "Close", "Volume"]
    if df is None or df.empty:
        return pd.DataFrame(columns=cols)
    out = df.copy()
    rename = {}
    for c in out.columns:
        low = str(c).strip().lower()
        if low in ("open", "high", "low", "close", "volume"):
            rename[c] = low.capitalize()
    out = out.rename(columns=rename)
    for c in cols:
        if c not in out.columns:
            out[c] = 0.0 if c == "Volume" else np.nan
    out = out[cols]
    out.index = pd.DatetimeIndex([_et_naive(x) for x in out.index])
    out = out[~out.index.duplicated(keep="last")].sort_index()
    for c in cols:
        out[c] = pd.to_numeric(out[c], errors="coerce").astype(float)
    return out


def _finite_number(value, name, *, minimum=None, allow_zero=True):
    if isinstance(value, bool):
        raise ValueError(f"{name} must be numeric")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be numeric") from exc
    if not np.isfinite(number):
        raise ValueError(f"{name} must be finite")
    if minimum is not None:
        if allow_zero and number < minimum:
            raise ValueError(f"{name} must be >= {minimum}")
        if not allow_zero and number <= minimum:
            raise ValueError(f"{name} must be > {minimum}")
    return number


def _normalize_entry_mode(value):
    mode = str(value or "").strip().lower()
    return "market" if mode in ("market", "open") else mode


def _safe_int_order_id(order_id) -> int:
    """Convert a broker order_id into a BIGINT-compatible int for MariaDB."""
    text = str(order_id or "").strip()
    if text.isdigit():
        return int(text)
    digits = re.sub(r"[^0-9]", "", text)
    if digits:
        return int(digits[:18])
    return int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:12], 16)


def _rows_from_futu(data):
    if data is None:
        return []
    if isinstance(data, list):
        return [dict(r) if not hasattr(r, "to_dict") else dict(r.to_dict()) for r in data]
    if hasattr(data, "empty") and data.empty:
        return []
    if hasattr(data, "to_dict"):
        try:
            return [dict(r) for r in data.to_dict(orient="records")]
        except TypeError:
            pass
    if isinstance(data, dict):
        return [dict(data)]
    return []


class S4007LiveRFTrade:
    """Mandatory RF-enhanced live trader for strategyS4007 with Futu OpenD orders.

    IB TWS/Gateway provides 1-minute historical backfill, keepUpToDate streaming,
    and logging-time reqMktData bid/ask snapshots. All order execution, position
    queries, cancellation, and protection supervision go to Futu OpenD via
    `VS_0008_liveTrade/futu/futuAutotrade.py`.
    """

    program_name = PROGRAM_NAME
    MIN_BARS = 500
    IB_CONNECT_MAX_ATTEMPTS = 14
    IB_RETRY_DELAYS_SEC = (
        5, 5, 60, 60, 60,
        300, 300, 300, 300, 300, 300, 300, 300,
    )

    def __init__(
        self,
        config=None,
        *,
        config_path=None,
        model_payload=None,
        model_loader=None,
        model_hash=None,
        futu_trade_factory=None,
        do_trade_fn=None,
        prepare_fn=None,
        feature_fn=None,
        fetch_history_fn=None,
        save_df_fn=None,
        ensure_execution_table_fn=None,
        save_execution_fn=None,
        ib_factory=None,
        sleep_fn=None,
        clock_fn=None,
    ):
        _load_env()
        self.config_path = Path(config_path) if config_path else _DEFAULT_CONFIG_PATH
        self.config = (
            loadLiveTradeConfig(self.config_path) if config is None else dict(config or {})
        )
        cfg = self.config

        # Validate Live Trade config fields when provided
        if cfg:
            validateConfig({"Live Trade": cfg})

        self.symbol = str(cfg.get("symbolName", "ES"))
        self.ticker_type = str(cfg.get("tickerType", "FU"))
        self.future_exchange = str(cfg.get("futureExchange", "CME"))
        self.time_frame = str(cfg.get("timeFrame", "1min"))
        self.table_name = str(cfg.get("tableName", "ticker1Min"))
        self.execution_table_name = str(cfg.get("executionTableName", "tradeExecution"))
        self.init_months = int(cfg.get("initMonths", 3))
        self.lookback_bars = int(cfg.get("lookbackBars", 3000))
        if self.lookback_bars < 1000:
            raise ValueError(f"Live Trade.lookbackBars={self.lookback_bars} must be >= 1000")

        # IB market-data stream settings (never used for IB orders)
        self.trade_host = str(cfg.get("tradeHost", "127.0.0.1"))
        self.trade_port = int(cfg.get("tradePort", 4002))
        self.client_id = int(cfg.get("clientId", 7))
        self.ib_timezone = str(cfg.get("ibTimezone", "UTC"))
        self.is_con_future = bool(cfg.get("isConFuture", True))
        self.future_expire_date = cfg.get("futureExpireDate")
        self.db_flush_every_min = int(cfg.get("dbFlushEveryMin", 8))
        self.db_flush_lookback_min = int(cfg.get("dbFlushLookbackMin", 12))

        # Futu OpenD order execution settings
        self.futu_host = str(cfg.get("futuHost", "127.0.0.1"))
        self.futu_port = int(cfg.get("futuPort", 11111))
        self.futu_contract_code = str(cfg.get("futuContractCode", "")).strip().upper()
        if not self.futu_contract_code:
            raise ValueError("Live Trade.futuContractCode is required (e.g. 'US.ES2703')")
        self.futu_contract = FutuContract(self.futu_contract_code)
        self.futu_security_firm = str(cfg.get("futuSecurityFirm", "FUTUSECURITIES"))
        self.futu_trd_market = str(cfg.get("futuTrdMarket", "US")).upper()
        self.futu_acc_id = int(cfg.get("futuAccId", 0) or 0)
        self.futu_acc_index = int(cfg.get("futuAccIndex", 0) or 0)

        # Paper vs. Live account selection on Futu OpenD:
        # liveTrade=false -> trd_env="SIMULATE" (paper account)
        # liveTrade=true  -> trd_env="REAL" (live account, enable_real_trading=True)
        self.live_trade = bool(cfg.get("liveTrade", False))
        self.observe_only = bool(cfg.get("observeOnly", False))
        self.trd_env = FUTU_REAL if self.live_trade else FUTU_SIMULATE
        self.futu_paper_entry_mode = str(
            cfg.get("futuPaperEntryMode", "strict")
        ).strip().lower()
        if self.futu_paper_entry_mode not in ("strict", "day_emulated"):
            raise ValueError(
                f"Live Trade.futuPaperEntryMode={self.futu_paper_entry_mode!r} "
                "must be 'strict' or 'day_emulated'"
            )
        if self.live_trade and self.futu_paper_entry_mode == "day_emulated":
            raise ValueError(
                "futuPaperEntryMode='day_emulated' is only permitted when "
                "liveTrade=false (SIMULATE); REAL requires native STOP+GTC"
            )

        # Account & order construction
        self.position_size = int(cfg.get("positionSize", 1))
        self.init_capital = float(cfg.get("initCapital", 40000.0))
        self.tick_size = float(cfg.get("tickSize", 0.25))
        if cfg.get("tickSize") is not None:
            self.ib_controller_tick_size = int(round(self.tick_size * 10000))
        else:
            self.ib_controller_tick_size = int(cfg.get("ibControllerTickSize", 2500))
        self.point_value = float(cfg.get("pointValue", 50.0))
        self.symbol_type = int(cfg.get("symbolType", 1))
        self.is_intra_day = bool(cfg.get("isIntraDay", True))
        self.is_mkt_order = bool(cfg.get("isMktOrder", True))
        self.order_timeout_sec = int(cfg.get("orderTimeoutSec", 300))
        self.max_tick_buy_short_slip = int(cfg.get("maxNumTickSize4BuyShortSlippage", 4))
        self.max_tick_stp_lmt_slip = int(cfg.get("maxNumTickSize4StpLmtOrderSlippage", 4))

        # Gates, session calendar & logging paths
        self.gate_take = bool(cfg.get("gateTake", True))
        self.is_debug = bool(cfg.get("isDebug", False))
        self.week_open_day = str(cfg.get("weekOpenDay", "Mon"))
        self.cme_open_time = str(cfg.get("cmeOpenTime", "18:00"))
        self.week_close_day = str(cfg.get("weekCloseDay", "Fri"))
        self.cme_close_time = str(cfg.get("cmeCloseTime", "17:00"))
        self._cme_open_t = self._parse_hhmm(self.cme_open_time)
        self._cme_close_t = self._parse_hhmm(self.cme_close_time)
        self._last_flatten_date = None

        self.output_folder = str(
            cfg.get("outputFolder")
            or (_ROOT / "VS_4000_strategy" / "VS_4007_20261210_ES" / "6 liveTrade")
        )
        os.makedirs(self.output_folder, exist_ok=True)
        self.signal_log_path = os.path.join(self.output_folder, SIGNAL_LOG_NAME)
        self.decision_log_path = os.path.join(self.output_folder, DECISION_LOG_NAME)
        self.debug_log_path = os.path.join(self.output_folder, DEBUG_LOG_NAME)
        self.dotrade0_log_path = os.path.join(self.output_folder, DOTRADE0_LOG_NAME)

        # Model & DI hooks
        self.rf_model_path = str(cfg.get("rfModelPath") or "")
        self._model_loader = joblib.load if model_loader is None else model_loader
        self._model_payload = model_payload
        self._model_hash_override = model_hash
        self._futu_trade_factory = futu_trade_factory
        self._custom_do_trade_fn = do_trade_fn is not None
        self.do_trade_fn = futu_doTrade0 if do_trade_fn is None else do_trade_fn
        self._custom_prepare_fn = prepare_fn
        self.feature_fn = build_s4007_features if feature_fn is None else feature_fn
        self.fetch_history_fn = (
            ibMarketData.getAllTypesTicketDataWithTimeFromIB
            if fetch_history_fn is None else fetch_history_fn
        )
        self.save_df_fn = (
            mariaDb.saveDfToTicker5Min if save_df_fn is None else save_df_fn
        )
        self.ensure_execution_table_fn = (
            mariaDb.ensureTradeExecutionTable
            if ensure_execution_table_fn is None else ensure_execution_table_fn
        )
        self.save_execution_fn = (
            mariaDb.saveTradeExecution
            if save_execution_fn is None else save_execution_fn
        )
        self._ib_factory = ib_factory
        self._sleep_fn = time_module.sleep if sleep_fn is None else sleep_fn
        self._clock_fn = time_module.monotonic if clock_fn is None else clock_fn
        self.quote_wait_sec = 2.0
        self.quote_poll_sec = 0.1
        self.reconcile_interval_sec = 15.0
        self._last_futu_reconcile_at = None

        # Runtime state
        self.bars_df = pd.DataFrame(columns=["Open", "High", "Low", "Close", "Volume"])
        self.position = 0
        self.open_trade = None
        self.seen_closed = set()
        self.trade_start_ts = None
        self.last_eval_bar_dt = None
        self.last_db_flush = None
        self.rf_decisions = {}

        # Order, execution & cancellation tracking
        self.submitted_order_ids = set()
        self.submitted_order_details = {}
        self.saved_execution_ids = set()
        self.logged_execution_ids = set()
        self.logged_cancelled_order_ids = set()
        self.order_dealt_qty = {}
        self._paper_emulated_levels = None

        self._signal_log_lock = threading.Lock()
        self._signal_log_queue = deque()
        self._signal_log_queue_lock = threading.Lock()
        self._decision_log_lock = threading.Lock()
        self._order_queue = deque()
        self._order_queue_keys = set()
        self._order_queue_lock = threading.Lock()
        self._order_dispatch_lock = threading.Lock()
        self._debug_log_lock = threading.Lock()

        self.last_order_action = None
        self.order_mismatch_blocks_entries = False
        self.unresolved_order = None
        self._position_reconciliation_required = False
        self._last_engine_event = "HOLD"
        self._last_engine_exit = None

        # Connections & recovery
        self.ib = None
        self.contract = None
        self.live_bars = None
        self.futu_auto_trade = None
        self._ib_recovery_required = False
        self._outage_started_at = None
        self._outage_last_bar_ts = None
        self.data_gap_blocks_entries = False
        self._data_gap_entry_block_ts = None
        self._data_gap_missing = []
        self._next_data_gap_repair_at = None
        self._last_repair_bars = 0
        self.accepted_data_gaps = self._parse_accepted_data_gaps(
            cfg.get("acceptedDataGaps")
        )
        self._stream_min_bar_ts = None
        self._stopping = False

        # Config reload state (15 wall-clock minutes: gateTake & isDebug only)
        self._startup_cfg = dict(cfg)
        self._reload_warned_keys = set()
        self._last_reload_slot = None

        # Strategy baseline defaults + startup RF bundle validation (bundle owns engine params)
        self.strategy = strategyS4007()
        st_cfg = loadStrategyConfig(self.config_path)
        if st_cfg:
            self.strategy.applyStrategyConfig(st_cfg)
        self._load_and_validate_model()
        self.prepare_fn = (
            self._custom_prepare_fn if self._custom_prepare_fn is not None
            else self.strategy.prepare
        )

    # ------------------------------------------------------------------
    # Startup RF model bundle loading & validation (PRD FR-6A)
    # ------------------------------------------------------------------
    def _model_file_hash(self) -> str:
        if self._model_hash_override:
            return str(self._model_hash_override)
        if self._model_payload is not None:
            return hashlib.sha256(pickle.dumps(self._model_payload)).hexdigest()
        digest = hashlib.sha256()
        with open(self.rf_model_path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def _load_and_validate_model(self):
        try:
            if self._model_payload is None and not self.rf_model_path:
                raise ValueError("Live Trade.rfModelPath is required")
            payload = (
                self._model_loader(self.rf_model_path)
                if self._model_payload is None else self._model_payload
            )
            if not isinstance(payload, dict):
                raise ValueError("RF model payload must be a dictionary")

            model_type = str(payload.get("modelType") or "").strip().lower()
            if model_type != "rf":
                raise ValueError(
                    f"S4007_liveRF requires modelType='rf', got {payload.get('modelType')!r}"
                )
            model = payload.get("model")
            if not callable(getattr(model, "predict_proba", None)):
                raise ValueError("RF model does not provide predict_proba")

            feature_names = payload.get("feature_names")
            if (
                not isinstance(feature_names, (list, tuple))
                or not feature_names
                or any(not isinstance(n, str) or not n for n in feature_names)
                or len(set(feature_names)) != len(feature_names)
            ):
                raise ValueError("feature_names must be non-empty unique strings")

            metadata_required = (
                "symbol", "timeFrame", "trainingStart", "trainingEnd",
                "createdAt", "entryPriceMode", "featureVersion",
            )
            missing = [k for k in metadata_required if not payload.get(k)]
            if missing:
                raise ValueError(f"model metadata missing: {missing}")

            if str(payload["symbol"]) != self.symbol:
                raise ValueError(
                    f"model symbol {payload['symbol']!r} != live symbol {self.symbol!r}"
                )
            if str(payload["timeFrame"]).replace(" ", "").lower() != "1min":
                raise ValueError(f"unsupported model timeFrame {payload['timeFrame']!r}")
            t_start = pd.Timestamp(payload["trainingStart"])
            t_end = pd.Timestamp(payload["trainingEnd"])
            if pd.isna(t_start) or pd.isna(t_end) or t_start > t_end:
                raise ValueError("invalid model training window")
            if str(payload["featureVersion"]) != FEATURE_VERSION:
                raise ValueError(
                    f"featureVersion {payload['featureVersion']!r} != supported {FEATURE_VERSION!r}"
                )
            expected_mode = "market" if self.is_mkt_order else "limit"
            model_mode = _normalize_entry_mode(payload["entryPriceMode"])
            if model_mode != expected_mode:
                raise ValueError(
                    f"entryPriceMode {model_mode!r} != live mode {expected_mode!r}"
                )

            th_long = _finite_number(payload["threshold_long"], "threshold_long", minimum=0.0)
            th_short = _finite_number(payload["threshold_short"], "threshold_short", minimum=0.0)
            if th_long > 1.0 or th_short > 1.0:
                raise ValueError("RF thresholds must be in [0, 1]")

            best_params = payload.get("best_params")
            if not isinstance(best_params, dict) or not best_params:
                raise ValueError("best_params must be a non-empty dictionary")
            validateConfig({"Strategy": best_params})

            if hasattr(model, "n_jobs"):
                model.n_jobs = 1
            self.model = model
            self.feature_names = list(feature_names)
            self.threshold_long = float(th_long)
            self.threshold_short = float(th_short)
            self.use_general_features = bool(payload.get("useGeneralFeatures", False))
            self.model_hash = self._model_file_hash()
            self.model_metadata = {k: payload[k] for k in metadata_required}
            self.bundle_params = dict(best_params)

            # Apply bundle-owned strategy parameters, then live sizing/account overrides
            self.strategy.applyStrategyConfig(self.bundle_params)
            self.strategy.symbolName = self.symbol
            self.strategy.positionSize = self.position_size
            self.strategy.initCapital = self.init_capital
            self.strategy.pointValue = self.point_value
            self.strategy.tickSize = self.tick_size
            self.strategy.entryPriceMode = expected_mode
            self.strategy.weekOpenDay = self.week_open_day
            self.strategy.weekOpenTime = self.cme_open_time
            self.strategy.weekCloseDay = self.week_close_day
            self.strategy.weekCloseTime = self.cme_close_time
        except Exception as exc:
            self.write_debug_log(f"RF model validation ERROR; orders disabled: [{exc}]")
            raise

        self.write_debug_log(
            f"RF model loaded. path=[{self.rf_model_path or 'INJECTED'}] "
            f"sha256=[{self.model_hash}] metadata={self.model_metadata}"
        )
        self.write_debug_log(
            f"RF parameters entryMode={self.strategy.entryMode} "
            f"krsiTrigger={self.strategy.krsiTrigger} krsiPeriod={self.strategy.krsiPeriod} "
            f"exitMode={self.strategy.exitMode} nBars={self.strategy.nBars} "
            f"stopAtrMult={self.strategy.stopAtrMult} profitAtrMult={self.strategy.profitAtrMult} "
            f"features={len(self.feature_names)} "
            f"thresholdLong={self.threshold_long} thresholdShort={self.threshold_short} "
            f"trdEnv={self.trd_env} futuContract={self.futu_contract.code} "
            f"observeOnly={self.observe_only}"
        )

    def _model_param_snapshot(self) -> tuple:
        return (
            ("entryMode", self.strategy.entryMode),
            ("krsiTrigger", self.strategy.krsiTrigger),
            ("krsiPeriod", self.strategy.krsiPeriod),
            ("exitMode", self.strategy.exitMode),
            ("nBars", self.strategy.nBars),
            ("stopAtrMult", self.strategy.stopAtrMult),
            ("profitAtrMult", self.strategy.profitAtrMult),
            ("thresholdLong", self.threshold_long),
            ("thresholdShort", self.threshold_short),
            ("trdEnv", self.trd_env),
            ("futuContractCode", self.futu_contract.code),
        )

    # ------------------------------------------------------------------
    # Logging (New York timestamps, 17-column signals CSV, decisions CSV)
    # ------------------------------------------------------------------
    @staticmethod
    def _log_timestamp(value=None) -> str:
        ts = pd.Timestamp.now(tz=ET) if value is None else pd.Timestamp(value)
        if ts.tzinfo is None:
            ts = ts.tz_localize(ET)
        else:
            ts = ts.tz_convert(ET)
        return ts.isoformat(sep=" ", timespec="seconds")

    def _redact(self, message: str) -> str:
        text = str(message)
        unlock = os.getenv("FUTU_UNLOCK_PASSWORD")
        if unlock:
            text = text.replace(unlock, "[REDACTED]")
        if self.futu_auto_trade is not None and getattr(self.futu_auto_trade, "acc_id", 0):
            acc = str(self.futu_auto_trade.acc_id)
            text = text.replace(acc, FutuAutoTrade.mask_account(acc))
        return text

    def write_debug_log(self, message: str):
        safe = self._redact(message)
        line = f"{self._log_timestamp()};{self.program_name};{safe}\n"
        with self._debug_log_lock:
            os.makedirs(self.output_folder, exist_ok=True)
            with open(self.debug_log_path, "a", encoding="utf-8") as fh:
                fh.write(line)
        print(line, end="")

    def write_verbose_debug_log(self, message: str):
        if self.is_debug:
            self.write_debug_log(message)

    def _write_bar_debug(self, cur_dt, sig=None):
        if not self.is_debug:
            return
        row = self.bars_df.loc[cur_dt] if cur_dt in self.bars_df.index else None
        ohlcv = (
            f"O={row['Open']} H={row['High']} L={row['Low']} "
            f"C={row['Close']} V={row['Volume']}"
            if row is not None else "OHLCV=NA"
        )
        if sig is not None and len(sig) >= 2:
            b_flag = int(bool(sig["buySig"].iloc[-1]))
            s_flag = int(bool(sig["shortSig"].iloc[-1]))
        else:
            b_flag = s_flag = 0
        self.write_debug_log(
            f"BAR [{self._log_timestamp(cur_dt)}] {ohlcv} "
            f"buySig={b_flag} shortSig={s_flag} event={self._last_engine_event} "
            f"pos={self.position} order={self.last_order_action or 'NOT_CALLED'}"
        )

    def _rotate_if_header_mismatch(self, path: str, fields: tuple, label: str):
        os.makedirs(self.output_folder, exist_ok=True)
        expected = ",".join(fields)
        if os.path.exists(path) and os.path.getsize(path) > 0:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                first_line = fh.readline().rstrip("\r\n")
            if first_line == expected:
                return
            stem, suffix = os.path.splitext(os.path.basename(path))
            stamp = datetime.now(ET).strftime("%Y%m%d_%H%M%S")
            rotated = os.path.join(self.output_folder, f"{stem}_legacy_{stamp}{suffix}")
            idx = 1
            while os.path.exists(rotated):
                rotated = os.path.join(
                    self.output_folder, f"{stem}_legacy_{stamp}_{idx}{suffix}"
                )
                idx += 1
            os.replace(path, rotated)
            self.write_debug_log(f"legacy {label} rotated to [{rotated}]")
        with open(path, "a", encoding="utf-8", newline="") as fh:
            if fh.tell() == 0:
                csv.writer(fh, lineterminator="\n").writerow(fields)

    @staticmethod
    def _valid_quote_price(value):
        try:
            v = float(value)
        except (TypeError, ValueError):
            return None
        return v if math.isfinite(v) and v > 0 else None

    def _get_signal_quote(self, record_type: str):
        """Capture fresh logging-time bid/ask from IB reqMktData (never Futu)."""
        bid_price = None
        ask_price = None
        request_error = None
        req = getattr(self.ib, "reqMktData", None)
        if self.contract is None or not callable(req):
            self.write_debug_log(
                f"signal quote unavailable for {record_type}: IB contract/reqMktData "
                "unavailable; bidPrice/askPrice left blank"
            )
            return bid_price, ask_price

        started = False
        try:
            started = True
            ticker = req(self.contract, "", False, False)
            poll_interval = self.quote_poll_sec
            poll_count = max(1, int(math.ceil(self.quote_wait_sec / poll_interval)))
            for i in range(poll_count):
                bid_price = self._valid_quote_price(getattr(ticker, "bid", None))
                ask_price = self._valid_quote_price(getattr(ticker, "ask", None))
                if bid_price is not None and ask_price is not None:
                    break
                if i + 1 >= poll_count:
                    break
                sleep_fn = getattr(self.ib, "sleep", None)
                if not callable(sleep_fn):
                    break
                elapsed = i * poll_interval
                sleep_fn(min(poll_interval, max(0.0, self.quote_wait_sec - elapsed)))
        except Exception as exc:
            request_error = exc
        finally:
            if started:
                try:
                    cancel = getattr(self.ib, "cancelMktData", None)
                    if callable(cancel):
                        cancel(self.contract)
                except Exception as exc:
                    self.write_debug_log(
                        f"signal quote cleanup ERROR for {record_type}: [{exc}]"
                    )

        missing = [
            name for name, val in (("bidPrice", bid_price), ("askPrice", ask_price))
            if val is None
        ]
        if request_error is not None or missing:
            parts = []
            if request_error is not None:
                parts.append(f"error=[{request_error}]")
            if missing:
                parts.append(f"missing={','.join(missing)}")
            self.write_debug_log(
                f"signal quote unavailable for {record_type}: {';'.join(parts)}; "
                "unavailable fields left blank"
            )
        return bid_price, ask_price

    def write_signal_log(self, signal_name: str, record_type: str, **kwargs):
        with self._signal_log_queue_lock:
            self._signal_log_queue.append(
                (signal_name, record_type, tuple(sorted(kwargs.items())))
            )

    def process_signal_log_queue(self) -> int:
        if is_callback_context():
            raise RuntimeError("signal-log quote capture must run outside callbacks")
        processed = 0
        while True:
            with self._signal_log_queue_lock:
                if not self._signal_log_queue:
                    break
                signal_name, record_type, snapshot = self._signal_log_queue.popleft()
            self._write_signal_log_now(signal_name, record_type, **dict(snapshot))
            processed += 1
        return processed

    def _write_signal_log_now(
        self,
        signal_name: str,
        record_type: str,
        *,
        date_time=None,
        limit_price=None,
        stop_loss_price=None,
        profit_take_price=None,
        num_contracts=None,
        return_code=None,
        fill_price=None,
        commission=None,
        order_id=None,
        parent_order_id=None,
        exec_id=None,
    ):
        if is_callback_context():
            raise RuntimeError("signal-log quote capture must run outside callbacks")
        bid_price, ask_price = self._get_signal_quote(record_type)
        row = {
            "dateTime": self._log_timestamp(date_time),
            "programName": self.program_name,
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
            "parentOrderId": parent_order_id if record_type == "FILL_ORDER" else None,
            "execId": exec_id,
            "bidPrice": bid_price,
            "askPrice": ask_price,
        }
        with self._signal_log_lock:
            self._rotate_if_header_mismatch(
                self.signal_log_path, SIGNAL_LOG_FIELDS, "signal log"
            )
            with open(self.signal_log_path, "a", encoding="utf-8", newline="") as fh:
                csv.writer(fh, lineterminator="\n").writerow(
                    ["" if row[f] is None else row[f] for f in SIGNAL_LOG_FIELDS]
                )

    def _record_decision(
        self,
        entry_dt,
        signal_dt,
        direction: str,
        decision: str,
        reason: str,
        *,
        p_win=None,
        threshold=None,
    ):
        key = (pd.Timestamp(entry_dt).isoformat(), direction)
        if key in self.rf_decisions:
            return self.rf_decisions[key]
        record = {
            "dateTime": self._log_timestamp(),
            "entryBar": self._log_timestamp(entry_dt),
            "signalBar": self._log_timestamp(signal_dt),
            "symbolName": self.symbol,
            "futuContractCode": self.futu_contract.code,
            "trdEnv": self.trd_env,
            "direction": direction,
            "pWin": p_win,
            "threshold": threshold,
            "decision": decision,
            "reason": reason,
            "modelHash": self.model_hash,
            "entryMode": self.strategy.entryMode,
            "krsiTrigger": self.strategy.krsiTrigger,
            "krsiPeriod": self.strategy.krsiPeriod,
            "exitMode": self.strategy.exitMode,
            "nBars": self.strategy.nBars,
            "stopAtrMult": self.strategy.stopAtrMult,
            "profitAtrMult": self.strategy.profitAtrMult,
        }
        self.rf_decisions[key] = record
        with self._decision_log_lock:
            self._rotate_if_header_mismatch(
                self.decision_log_path, DECISION_LOG_FIELDS, "RF decision log"
            )
            with open(self.decision_log_path, "a", encoding="utf-8", newline="") as fh:
                csv.writer(fh, lineterminator="\n").writerow(
                    ["" if record[f] is None else record[f] for f in DECISION_LOG_FIELDS]
                )
        return record

    # ------------------------------------------------------------------
    # Config reload (every 15 min ET; gateTake & isDebug only)
    # ------------------------------------------------------------------
    def maybe_reload_config(self, now=None, config_path=None):
        now = now or datetime.now(ET)
        slot = (now.date(), now.hour, now.minute // 15)
        if slot == self._last_reload_slot:
            return
        self._last_reload_slot = slot
        path = Path(config_path) if config_path else self.config_path
        try:
            with open(path, "r", encoding="utf-8") as fh:
                all_cfg = yaml.safe_load(fh) or {}
            cfg = all_cfg.get("Live Trade") or {}
            if not cfg:
                raise ValueError("Live Trade section missing/empty")
            gate = cfg.get("gateTake", self.gate_take)
            debug = cfg.get("isDebug", self.is_debug)
            if not isinstance(gate, bool):
                raise ValueError("gateTake must be boolean")
            if not isinstance(debug, bool):
                raise ValueError("isDebug must be boolean")
        except Exception as exc:
            self.write_debug_log(f"config reload ERROR (kept last good values): [{exc}]")
            return

        for key, value in cfg.items():
            if key in ("gateTake", "isDebug") or key in self._reload_warned_keys:
                continue
            if key in self._startup_cfg and self._startup_cfg[key] != value:
                self._reload_warned_keys.add(key)
                self.write_debug_log(
                    f"config reload: {key} changed; restart required to apply - "
                    "keeping startup value"
                )
            elif key not in self._startup_cfg:
                self._reload_warned_keys.add(key)
                self.write_debug_log(
                    f"config reload: new key {key}; restart required to apply - ignoring"
                )

        if debug != self.is_debug:
            self.is_debug = debug
            self.write_debug_log(f"config reload: isDebug={debug}")
        if gate != self.gate_take:
            self.gate_take = gate
            self.write_debug_log(f"config reload: gateTake={gate}")

    # ------------------------------------------------------------------
    # History, MariaDB backfill & periodic 8-min bar flush
    # ------------------------------------------------------------------
    def load_initial_history(self, now=None):
        now_et = _et_naive(datetime.now(ET) if now is None else now)
        start_dt = (pd.Timestamp(now_et) - pd.DateOffset(months=self.init_months)).to_pydatetime()
        raw = load_1Min_data_from_db(
            ticker=self.symbol,
            start_date=start_dt.strftime("%Y-%m-%d %H:%M:%S"),
            end_date=now_et.strftime("%Y-%m-%d %H:%M:%S"),
        )
        self.bars_df = _normalize_ohlcv(raw)
        self._trim_rolling_history()
        self.write_debug_log(
            f"loaded initial DB history: rows=[{len(self.bars_df)}] "
            f"range=[{self.bars_df.index.min() if not self.bars_df.empty else 'EMPTY'}.."
            f"{self.bars_df.index.max() if not self.bars_df.empty else 'EMPTY'}]"
        )
        return self.bars_df

    @staticmethod
    def _prev_minute_et(now=None) -> pd.Timestamp:
        ts = pd.Timestamp.now(tz=ET) if now is None else pd.Timestamp(now)
        if ts.tzinfo is not None:
            ts = ts.tz_convert(ET).tz_localize(None)
        return ts.floor("min") - pd.Timedelta(minutes=1)

    def _trim_rolling_history(self):
        if self.bars_df.empty:
            return
        self.bars_df = self.bars_df[~self.bars_df.index.duplicated(keep="last")].sort_index()
        cutoff = self.bars_df.index[-1] - pd.DateOffset(months=self.init_months)
        self.bars_df = self.bars_df[self.bars_df.index >= cutoff]

    def backfill_gap_from_ib(self, now=None, after_ts=None) -> int:
        prev_min = self._prev_minute_et(now)
        if after_ts is None:
            if not self.bars_df.empty:
                last_ts = self.bars_df.index.max()
                if last_ts > prev_min:
                    self.bars_df = self.bars_df[self.bars_df.index <= prev_min]
                    last_ts = self.bars_df.index.max() if not self.bars_df.empty else None
            else:
                last_ts = None
        else:
            last_ts = pd.Timestamp(after_ts)

        start_ts = (
            last_ts + pd.Timedelta(minutes=1)
            if last_ts is not None else prev_min - pd.Timedelta(days=2)
        )
        if start_ts > prev_min:
            return 0

        fetch_end = prev_min + pd.Timedelta(minutes=1) if start_ts == prev_min else prev_min
        fetched = self.fetch_history_fn(
            conn1=self.ib,
            symbolName=self.symbol,
            startDate=start_ts.strftime("%Y%m%d"),
            startTime=start_ts.strftime("%H%M"),
            endDate=fetch_end.strftime("%Y%m%d"),
            endTime=fetch_end.strftime("%H%M"),
            period1=1,
            tickerType=self.ticker_type,
            isConFuture=self.is_con_future,
            futureExpireDate=self.future_expire_date,
            futureExchange=self.future_exchange,
        )
        if fetched is None or fetched.empty:
            return 0
        self.save_df_fn(fetched, tableName=self.table_name, isOverride=True)

        rows = []
        for rec in fetched.itertuples(index=False):
            dt = _et_naive(f"{rec.date} {rec.time}")
            if dt <= prev_min.to_pydatetime() and dt >= start_ts.to_pydatetime():
                rows.append((
                    dt, float(rec.open), float(rec.high), float(rec.low),
                    float(rec.close), max(float(rec.volume), 0.0),
                ))
        if not rows:
            return 0
        add_df = pd.DataFrame(
            rows, columns=["dt", "Open", "High", "Low", "Close", "Volume"]
        ).set_index("dt")
        if self.bars_df.empty:
            self.bars_df = add_df
        else:
            self.bars_df = pd.concat([self.bars_df, add_df])
        self._trim_rolling_history()
        return len(rows)

    def flush_recent_bars_to_db(self, now=None) -> int:
        if self.bars_df.empty:
            return 0
        prev_min = self._prev_minute_et(now)
        lo = prev_min - pd.Timedelta(minutes=self.db_flush_lookback_min - 1)
        sub = self.bars_df[(self.bars_df.index >= lo) & (self.bars_df.index <= prev_min)]
        if sub.empty:
            return 0
        out = pd.DataFrame({
            "symbolName": self.symbol,
            "date": [ts.strftime("%Y-%m-%d") for ts in sub.index],
            "time": [ts.strftime("%H:%M:%S") for ts in sub.index],
            "open": sub["Open"].to_numpy(dtype=float),
            "high": sub["High"].to_numpy(dtype=float),
            "low": sub["Low"].to_numpy(dtype=float),
            "close": sub["Close"].to_numpy(dtype=float),
            "volume": sub["Volume"].to_numpy(dtype=float),
        })
        return int(self.save_df_fn(out, tableName=self.table_name, isOverride=True) or len(out))

    def maybe_flush_db(self, now=None) -> int:
        cur = datetime.now(ET) if now is None else pd.Timestamp(now).to_pydatetime()
        if (
            self.last_db_flush is not None
            and (cur - self.last_db_flush).total_seconds() < self.db_flush_every_min * 60
        ):
            return 0
        self.last_db_flush = cur
        try:
            count = self.flush_recent_bars_to_db(now=cur)
            self.write_verbose_debug_log(f"periodic DB bar flush: rows=[{count}]")
            return count
        except Exception as exc:
            self.write_debug_log(f"periodic DB bar flush ERROR: [{exc}]")
            return 0

    # ------------------------------------------------------------------
    # Data-gap & 14-attempt IB stream recovery (PRD FR-6 / T8.4 / T8.5)
    # ------------------------------------------------------------------
    @staticmethod
    def _parse_accepted_data_gaps(raw):
        gaps = []
        for item in (raw or []):
            if isinstance(item, dict) and item.get("start") and item.get("end"):
                s = pd.Timestamp(_et_naive(item["start"]))
                e = pd.Timestamp(_et_naive(item["end"]))
                if s <= e:
                    gaps.append((s, e))
        return gaps

    @staticmethod
    def _is_expected_market_minute(dt: pd.Timestamp) -> bool:
        wd = dt.weekday()  # Mon=0 .. Sun=6
        hhmm = dt.hour * 60 + dt.minute
        if wd == 5:
            return False
        if wd == 6:
            return hhmm >= 18 * 60
        if wd == 4 and hhmm >= 17 * 60:
            return False
        if 17 * 60 <= hhmm < 18 * 60:
            return False
        return True

    def _missing_repair_minutes(self, start: pd.Timestamp, end: pd.Timestamp):
        if start > end:
            return []
        present = set(self.bars_df.index)
        missing = []
        for dt in pd.date_range(start, end, freq="min"):
            if not self._is_expected_market_minute(dt):
                continue
            if any(gs <= dt <= ge for gs, ge in self.accepted_data_gaps):
                continue
            if dt not in present:
                missing.append(dt)
        return missing

    @staticmethod
    def _format_gap_ranges(missing) -> str:
        if not missing:
            return ""
        pts = sorted(pd.Timestamp(x) for x in missing)
        ranges = []
        s = prev = pts[0]
        for dt in pts[1:]:
            if dt - prev != pd.Timedelta(minutes=1):
                ranges.append((s, prev))
                s = dt
            prev = dt
        ranges.append((s, prev))
        return ";".join(str(a) if a == b else f"{a}..{b}" for a, b in ranges)

    def _mark_ib_outage(self, reason: str):
        if self._stopping:
            return
        self._ib_recovery_required = True
        if self._outage_last_bar_ts is None and not self.bars_df.empty:
            self._outage_last_bar_ts = self.bars_df.index.max()
        if not self.data_gap_blocks_entries:
            self.data_gap_blocks_entries = True
            if self._outage_last_bar_ts is not None:
                self._data_gap_entry_block_ts = (
                    self._outage_last_bar_ts + pd.Timedelta(minutes=1)
                )
        if self._outage_started_at is not None:
            return
        self._outage_started_at = datetime.now(ET)
        self.write_debug_log(
            f"WARNING: IB connection/stream outage detected; reason=[{reason}] "
            f"outageStart=[{self._outage_started_at}] "
            f"lastInMemoryBar=[{self._outage_last_bar_ts}]"
        )

    def _repair_reconnect_history(self, now=None) -> bool:
        self._last_repair_bars = 0
        last_bar = self._outage_last_bar_ts
        if last_bar is None:
            self.write_debug_log(
                "DATA_GAP_BLOCKS_ENTRIES: no last in-memory bar available for repair"
            )
            return False
        start = last_bar + pd.Timedelta(minutes=1)
        end = self._prev_minute_et(now)
        try:
            self._last_repair_bars = self.backfill_gap_from_ib(now=now, after_ts=last_bar)
            self._trim_rolling_history()
        except Exception as exc:
            self.write_debug_log(f"reconnect repair ERROR: [{exc}]")
        self._data_gap_missing = self._missing_repair_minutes(start, end)
        if (
            not self.bars_df.index.is_unique
            or not self.bars_df.index.is_monotonic_increasing
        ):
            self.write_debug_log(
                f"DATA_GAP_BLOCKS_ENTRIES: invalid rolling index after repair [{start}..{end}]"
            )
            return False
        if self._data_gap_missing:
            ranges = self._format_gap_ranges(self._data_gap_missing)
            self.write_debug_log(
                f"DATA_GAP_BLOCKS_ENTRIES: missingCount=[{len(self._data_gap_missing)}] "
                f"ranges=[{ranges}]"
            )
            return False
        self.write_debug_log(
            f"reconnect repair validated. range=[{start}]..[{end}] "
            f"repairedBars=[{self._last_repair_bars}]"
        )
        return True

    def _clear_reconnect_repair(self):
        self.data_gap_blocks_entries = False
        self._data_gap_entry_block_ts = None
        self._data_gap_missing = []
        self._next_data_gap_repair_at = None
        self._outage_last_bar_ts = None
        self._outage_started_at = None

    def maybe_repair_data_gap(self, now=None) -> bool:
        if (
            not self.data_gap_blocks_entries
            or self._ib_recovery_required
            or not self.is_ib_connected()
        ):
            return False
        cur = datetime.now(ET) if now is None else pd.Timestamp(now).to_pydatetime()
        if self._next_data_gap_repair_at is not None and cur < self._next_data_gap_repair_at:
            return False
        if self._repair_reconnect_history(now=cur):
            self._clear_reconnect_repair()
            self.write_debug_log("DATA_GAP_RECOVERED: new entries re-enabled")
            return True
        self._next_data_gap_repair_at = cur + timedelta(seconds=60)
        return False

    # ------------------------------------------------------------------
    # IB market-data connection & Futu OpenD trade-context startup
    # ------------------------------------------------------------------
    def _ensure_ib(self):
        if self.ib is not None:
            return self.ib
        if self._ib_factory is not None:
            self.ib = self._ib_factory()
        else:
            from ib_insync import IB
            IB.TimezoneTWS = self.ib_timezone
            self.ib = IB()
        if hasattr(self.ib, "disconnectedEvent"):
            self.ib.disconnectedEvent += self.on_ib_disconnected
        if hasattr(self.ib, "errorEvent"):
            self.ib.errorEvent += self.on_ib_error
        return self.ib

    def is_ib_connected(self) -> bool:
        fn = getattr(self.ib, "isConnected", None)
        return bool(fn()) if callable(fn) else False

    def on_ib_disconnected(self):
        self._mark_ib_outage("IB disconnectedEvent")

    def on_ib_error(self, req_id, error_code, error_string, contract=None):
        if error_code in (502, 504, 1100, 1101):
            self._mark_ib_outage(f"IB error {error_code}: {error_string}")
            return
        stream_req_id = getattr(self.live_bars, "reqId", None)
        if error_code == 162 and stream_req_id is not None and req_id == stream_req_id:
            self._mark_ib_outage(
                f"keepUpToDate stream dropped (IB error {error_code}): {error_string}"
            )
            return
        self.write_debug_log(
            f"IB error reqId=[{req_id}];code=[{error_code}];"
            f"message=[{error_string}];contract=[{contract}]"
        )

    def build_contract(self, ib):
        from ib_insync import ContFuture, Future, Stock
        if self.symbol_type == 1:
            if self.is_con_future:
                raw = ContFuture(symbol=self.symbol, exchange=self.future_exchange, currency="USD")
                qualified = ib.qualifyContracts(raw)
                return qualified[0] if qualified else raw
            raw = Future(
                symbol=self.symbol,
                lastTradeDateOrContractMonth=str(self.future_expire_date or ""),
                exchange=self.future_exchange,
                currency="USD",
            )
            qualified = ib.qualifyContracts(raw)
            return qualified[0] if qualified else raw
        raw = Stock(self.symbol, "SMART", "USD")
        qualified = ib.qualifyContracts(raw)
        return qualified[0] if qualified else raw

    def _build_futu_auto_trade(self):
        if self.futu_auto_trade is not None:
            return self.futu_auto_trade
        kwargs = {
            "host": self.futu_host,
            "port": self.futu_port,
            "symbol_type": self.symbol_type,
            "trd_env": self.trd_env,
            "acc_id": self.futu_acc_id,
            "acc_index": self.futu_acc_index,
            "security_firm": self.futu_security_firm,
            "trd_market": self.futu_trd_market,
            "enable_real_trading": bool(self.live_trade),
            "supervised": True,
            "output_folder": self.output_folder,
            "clock": self._clock_fn,
            "sleep_fn": self._sleep_fn,
        }
        if self._futu_trade_factory is not None:
            self.futu_auto_trade = self._futu_trade_factory(**kwargs)
        else:
            self.futu_auto_trade = FutuAutoTrade(**kwargs)
        if hasattr(self.futu_auto_trade, "log_file"):
            self.futu_auto_trade.log_file = self.dotrade0_log_path
        # Retry transient Windows file-lock PermissionError on atomic group persist
        if hasattr(self.futu_auto_trade, "_persist_groups"):
            orig_persist = self.futu_auto_trade._persist_groups

            def _safe_persist():
                for attempt in range(4):
                    try:
                        return orig_persist()
                    except PermissionError:
                        if attempt >= 3:
                            raise
                        self._sleep_fn(0.05 * (attempt + 1))

            self.futu_auto_trade._persist_groups = _safe_persist
        return self.futu_auto_trade

    def _connect_and_verify_futu_startup(self):
        """Connect Futu OpenD and enforce startup flat/zero-working-order guard."""
        ft_at = self._build_futu_auto_trade()
        if not ft_at.ensure_connected():
            raise ConnectionError(
                f"Futu OpenD connection failed ({self.trd_env}, "
                f"{self.futu_host}:{self.futu_port}): {getattr(ft_at, 'last_error', '')}"
            )
        masked = FutuAutoTrade.mask_account(getattr(ft_at, "acc_id", 0))
        self.write_debug_log(
            f"Futu OpenD connected. host={self.futu_host}:{self.futu_port} "
            f"trdEnv={self.trd_env} account=[{masked}] "
            f"contract=[{self.futu_contract.code}] paperEntryMode=[{self.futu_paper_entry_mode}]"
        )
        # Startup safety guard: refuse to start live orders if existing position or working order exists
        snap = ft_at.position_snapshot(self.futu_contract.code)
        all_orders = [
            row for row in ft_at._query_orders(self.futu_contract.code)
            if str(row.get("code", "")) == self.futu_contract.code
        ]
        open_orders = [row for row in all_orders if ft_at._is_open(row)]
        if snap.size != 0 or open_orders:
            msg = (
                f"STARTUP_EXPOSURE_DETECTED on {self.futu_contract.code} "
                f"(trdEnv={self.trd_env}): position={snap.size}, "
                f"workingOrders={len(open_orders)}; flatten/cancel manually before restart"
            )
            self.write_debug_log(f"ERROR: {msg}")
            raise RuntimeError(msg)
        # Pre-seed already-terminal historical orders from earlier sessions today
        for row in all_orders:
            oid = str(row.get("order_id", "") or "")
            if not oid:
                continue
            dealt = float(row.get("dealt_qty", 0.0) or 0.0)
            status = str(row.get("order_status", "") or "")
            if dealt > 0:
                self.order_dealt_qty[oid] = dealt
                self.logged_execution_ids.add(f"{oid}:{dealt:g}")
            if status in FUTU_TERMINAL_STATUSES and dealt == 0.0:
                self.logged_cancelled_order_ids.add(oid)

    def _connect_with_retry(self, reconnect: bool = False):
        last_error = None
        for attempt in range(1, self.IB_CONNECT_MAX_ATTEMPTS + 1):
            try:
                self._ensure_ib()
                try:
                    self.ib.disconnect()
                except Exception:
                    pass
                self.ib.connect(self.trade_host, self.trade_port, clientId=self.client_id)
                if not self.is_ib_connected():
                    raise ConnectionError("IB connect returned without an active connection")
                repair_ok = self._restore_connected_stream(reconnect=reconnect)
                self._ib_recovery_required = False
                if reconnect:
                    outage_end = datetime.now(ET)
                    outage_start = self._outage_started_at or outage_end
                    if repair_ok:
                        self._clear_reconnect_repair()
                        detail = f"reconnect repair validated; repairedBars=[{self._last_repair_bars}]"
                    else:
                        self.data_gap_blocks_entries = True
                        self._next_data_gap_repair_at = outage_end + timedelta(seconds=60)
                        detail = "DATA_GAP_BLOCKS_ENTRIES remains active"
                    self.write_debug_log(
                        f"IB reconnect and keepUpToDate re-subscription succeeded on "
                        f"attempt {attempt}/{self.IB_CONNECT_MAX_ATTEMPTS}; "
                        f"outageStart=[{outage_start}] outageEnd=[{outage_end}]. {detail}"
                    )
                elif attempt > 1:
                    self.write_debug_log(
                        f"IB startup connection/stream succeeded on attempt "
                        f"{attempt}/{self.IB_CONNECT_MAX_ATTEMPTS}"
                    )
                if not reconnect or repair_ok:
                    self._outage_started_at = None
                return
            except Exception as exc:
                if (
                    self.is_ib_connected()
                    and not self._ib_recovery_required
                    and not isinstance(exc, (ConnectionError, OSError, TimeoutError))
                ):
                    raise
                last_error = exc
                self.write_debug_log(
                    f"IB {'reconnect' if reconnect else 'connection/stream'} "
                    f"attempt {attempt}/{self.IB_CONNECT_MAX_ATTEMPTS} failed: [{exc}]"
                )
                if attempt < self.IB_CONNECT_MAX_ATTEMPTS:
                    delay = self.IB_RETRY_DELAYS_SEC[attempt - 1]
                    self.write_debug_log(
                        f"waiting {delay} seconds before IB attempt "
                        f"{attempt + 1}/{self.IB_CONNECT_MAX_ATTEMPTS}"
                    )
                    self._sleep_fn(delay)

        msg = (
            f"IB connection/stream failed after {self.IB_CONNECT_MAX_ATTEMPTS} attempts; "
            "stopping program"
        )
        if self.position != 0:
            msg += (
                f"; open Futu position on {self.futu_contract.code} ({self.trd_env}) "
                "remains exposed - n-bar/RSI-trail/Friday exits have stopped; "
                "flatten manually in Futu OpenD / MooMoo"
            )
        self.write_debug_log(msg)
        raise ConnectionError(msg) from last_error

    def recover_connection(self, reason="IB connection/stream recovery requested"):
        self._mark_ib_outage(reason)
        self._connect_with_retry(reconnect=True)
        if not self.observe_only and self.futu_auto_trade is not None:
            try:
                if not self.futu_auto_trade.connected:
                    self.futu_auto_trade.reconnect()
                self.futu_auto_trade.sync_from_broker(self.futu_contract.code)
                self.reconcile_futu_orders_and_fills()
            except Exception as exc:
                self.write_debug_log(f"Futu post-reconnect reconciliation ERROR: [{exc}]")

    def _restore_connected_stream(self, reconnect: bool = False) -> bool:
        self.contract = self.build_contract(self.ib)
        self.write_debug_log(
            f"IB data contract qualified: symbol=[{getattr(self.contract, 'symbol', self.symbol)}] "
            f"localSymbol=[{getattr(self.contract, 'localSymbol', '')}] "
            f"expiry=[{getattr(self.contract, 'lastTradeDateOrContractMonth', '')}] "
            f"exchange=[{getattr(self.contract, 'exchange', self.future_exchange)}] "
            f"currency=[{getattr(self.contract, 'currency', 'USD')}]"
        )
        repair_ok = True
        if reconnect:
            repair_ok = self._repair_reconnect_history()
        else:
            self.backfill_gap_from_ib()
        self._subscribe_live_bars(reconnect=reconnect)
        return repair_ok

    def _subscribe_live_bars(self, reconnect: bool = False):
        if not self.bars_df.empty:
            now_et = pd.Timestamp.now(tz=ET).tz_localize(None)
            days = max(1, (now_et - self.bars_df.index.max()).days + 1)
        else:
            days = 2
        days = min(days, 5)
        bars = self.ib.reqHistoricalData(
            self.contract,
            endDateTime="",
            durationStr=f"{days} D",
            barSizeSetting="1 min",
            whatToShow="TRADES",
            useRTH=False,
            formatDate=1,
            keepUpToDate=True,
        )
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
                float(b.open), float(b.high), float(b.low),
                float(b.close), max(float(b.volume), 0.0),
            ]
        self._trim_rolling_history()
        if not reconnect or self.trade_start_ts is None:
            if not self.bars_df.empty:
                self.trade_start_ts = self.bars_df.index[-1]
        bars.updateEvent += self.on_bar_update
        self.write_debug_log(
            f"stream {'started' if not reconnect else 're-subscribed'}. "
            f"IB={self.trade_host}:{self.trade_port} clientId={self.client_id} "
            f"Futu={self.futu_host}:{self.futu_port} trdEnv={self.trd_env} "
            f"futuCode=[{self.futu_contract.code}] observeOnly=[{self.observe_only}] "
            f"tradeStart=[{self.trade_start_ts}] gateTake=[{self.gate_take}] "
            f"isDebug=[{self.is_debug}]"
        )

    def start_stream(self):
        self._stopping = False
        if self.bars_df.empty:
            self.load_initial_history()
        if not self.observe_only:
            self._connect_and_verify_futu_startup()
            self.ensure_execution_table_fn(tableName=self.execution_table_name)
        self._ensure_ib()
        self._connect_with_retry(reconnect=False)

    def on_bar_update(self, bars, has_new_bar):
        """IB callback: update rolling bars and enqueue immutable order/log work only."""
        with callback_context():
            for b in bars:
                bar_dt = _et_naive(b.date)
                if self._stream_min_bar_ts is not None and bar_dt < self._stream_min_bar_ts:
                    continue
                self.bars_df.loc[bar_dt] = [
                    float(b.open), float(b.high), float(b.low),
                    float(b.close), max(float(b.volume), 0.0),
                ]
            self.maybe_reload_config()
            if not has_new_bar:
                return
            self.write_verbose_debug_log(
                f"hasNewBar=True;bar=[{self._log_timestamp(self.bars_df.index[-1])}]"
            )
            self._trim_rolling_history()
            self.evaluate_latest_bar()

    # ------------------------------------------------------------------
    # Session calendar & Friday T-5 flatten
    # ------------------------------------------------------------------
    @staticmethod
    def _parse_hhmm(value) -> time:
        hh, mm = str(value).split(":")[:2]
        return time(int(hh), int(mm))

    def _session_state(self, bar_dt) -> str:
        ts = pd.Timestamp(bar_dt).to_pydatetime()
        d = ts.date()
        wd = d.weekday()  # Mon=0 .. Sun=6
        if wd >= 5:
            return "closed"
        open_wd = S.DAY_INDEX[self.week_open_day[:3].upper()]
        close_wd = S.DAY_INDEX[self.week_close_day[:3].upper()]
        if wd < open_wd or (wd == open_wd and ts.time() < self._cme_open_t):
            return "closed"
        if wd == close_wd:
            close_dt = datetime.combine(d, self._cme_close_t)
            if ts >= close_dt:
                return "closed"
            if ts >= close_dt - timedelta(minutes=5):
                return "flatten"
        return "in_session"

    def _has_pending_entry_parent(self) -> bool:
        if self.futu_auto_trade is None:
            return False
        for grp in getattr(self.futu_auto_trade, "order_groups", {}).values():
            if (
                grp.active
                and grp.code == self.futu_contract.code
                and grp.state in ("PARENT_SUBMITTING", "PARENT_WORKING")
            ):
                return True
        return False

    # ------------------------------------------------------------------
    # Completed-signal-bar S4007_v2 RF inference (PRD FR-6A)
    # ------------------------------------------------------------------
    def _infer_rf(self, window_df: pd.DataFrame, entry_dt, signal_dt, direction: str) -> dict:
        threshold = self.threshold_long if direction == "BUY" else self.threshold_short
        try:
            if len(window_df) < 2:
                raise ValueError("insufficient bars for signal-bar feature extraction")
            # Strictly exclude the newly opened incomplete bar from feature build
            completed_df = window_df.iloc[:-1]
            cache = IndicatorCache(completed_df)
            feats = self.feature_fn(
                completed_df, cache, self.bundle_params,
                use_general=self.use_general_features,
            )
            if signal_dt not in feats.index:
                row = feats.iloc[-1].reindex(self.feature_names)
            else:
                row = feats.loc[signal_dt].reindex(self.feature_names)
            row = pd.to_numeric(row, errors="coerce")
            values = row.to_numpy(dtype=float)
            if not np.isfinite(values).all():
                raise ValueError("required S4007_v2 feature is missing or non-finite")
            x_df = pd.DataFrame([values], columns=self.feature_names)
            proba = self.model.predict_proba(x_df)
            p_win = float(proba[0][1])
            if not np.isfinite(p_win):
                raise ValueError("RF model returned non-finite probability")
        except Exception as exc:
            self.write_debug_log(
                f"RF_UNAVAILABLE entry=[{entry_dt}] signal=[{signal_dt}] "
                f"direction=[{direction}] error=[{exc}]"
            )
            return self._record_decision(
                entry_dt, signal_dt, direction, "RF_UNAVAILABLE", "RF_UNAVAILABLE",
                threshold=threshold,
            )

        accepted = p_win >= threshold
        return self._record_decision(
            entry_dt,
            signal_dt,
            direction,
            "ACCEPTED" if accepted else "VETOED",
            "P_WIN>=THRESHOLD" if accepted else "BELOW_THRESHOLD",
            p_win=p_win,
            threshold=threshold,
        )

    # ------------------------------------------------------------------
    # Bar evaluation, simulation (simulate_stop_profit=False), and diffing
    # ------------------------------------------------------------------
    def _check_paper_emulated_protection(self, cur_dt, sig_dt):
        """SIMULATE-only day_emulated stop/profit monitor on completed bar sig_dt."""
        if (
            self.live_trade
            or self.observe_only
            or self.futu_paper_entry_mode != "day_emulated"
            or self._paper_emulated_levels is None
            or self.position == 0
        ):
            return False
        if sig_dt not in self.bars_df.index:
            return False
        lvl = self._paper_emulated_levels
        bar = self.bars_df.loc[sig_dt]
        cur_open = float(self.bars_df.loc[cur_dt, "Open"])
        triggered = None
        if lvl["direction"] == 1:
            if lvl["stop"] > 0 and float(bar["Low"]) <= lvl["stop"]:
                triggered = "SIMULATE_PAPER_EMULATED_STOP"
            elif lvl["target"] > 0 and float(bar["High"]) >= lvl["target"]:
                triggered = "SIMULATE_PAPER_EMULATED_PROFIT"
        else:
            if lvl["stop"] > 0 and float(bar["High"]) >= lvl["stop"]:
                triggered = "SIMULATE_PAPER_EMULATED_STOP"
            elif lvl["target"] > 0 and float(bar["Low"]) <= lvl["target"]:
                triggered = "SIMULATE_PAPER_EMULATED_PROFIT"
        if triggered is None:
            return False
        is_long = self.position > 0
        self.write_debug_log(
            f"{triggered} triggered on bar [{sig_dt}] (SIMULATE paper day_emulated); "
            f"enqueuing DAY {'SELL' if is_long else 'COVER'} at refOpen={cur_open}"
        )
        self._last_engine_event = triggered
        self._enqueue_action(
            event="SELL" if is_long else "COVER",
            bar_dt=cur_dt,
            buy=False,
            sell=is_long,
            short=False,
            cover=not is_long,
            limit_price=cur_open,
            stop_loss=0.0,
            profit_take=0.0,
            new_pos=0,
            open_trade_after=None,
            priority=0,
        )
        if self.open_trade is not None:
            self.open_trade["ghost"] = True
        self._paper_emulated_levels = None
        return True

    def evaluate_latest_bar(self):
        df = self.bars_df
        if df.empty or len(df) < 2:
            return None
        cur_dt = df.index[-1]
        if cur_dt == self.last_eval_bar_dt:
            return None
        self.last_eval_bar_dt = cur_dt
        self._last_engine_event = "HOLD"
        self._last_engine_exit = None
        self.last_order_action = None

        if len(df) < self.MIN_BARS:
            self._last_engine_event = "HOLD (warm-up)"
            self._write_bar_debug(cur_dt)
            return None

        win = df.iloc[-self.lookback_bars:]
        sig = self.prepare_fn(win).copy()
        dts = sig.index
        sig_dt = dts[-2]
        cur_open = float(sig["Open"].iloc[-1])
        atr15_s = float(sig["atr15"].iloc[-2]) if np.isfinite(sig["atr15"].iloc[-2]) else math.nan

        # 1. Friday T-5 flatten check (highest priority)
        state = self._session_state(cur_dt)
        if state == "flatten" and self._last_flatten_date != cur_dt.date():
            self._last_flatten_date = cur_dt.date()
            ref_close = float(sig["Close"].iloc[-2])
            if self.position > 0:
                self._last_engine_event = "FRIDAY_FLATTEN_SELL"
                self._enqueue_action(
                    event="FRIDAY_FLATTEN_SELL",
                    bar_dt=cur_dt,
                    buy=False, sell=True, short=False, cover=False,
                    limit_price=ref_close, stop_loss=0.0, profit_take=0.0,
                    new_pos=0, open_trade_after=None, priority=0,
                    cancel_pending=True,
                )
            elif self.position < 0:
                self._last_engine_event = "FRIDAY_FLATTEN_COVER"
                self._enqueue_action(
                    event="FRIDAY_FLATTEN_COVER",
                    bar_dt=cur_dt,
                    buy=False, sell=False, short=False, cover=True,
                    limit_price=ref_close, stop_loss=0.0, profit_take=0.0,
                    new_pos=0, open_trade_after=None, priority=0,
                    cancel_pending=True,
                )
            else:
                self._last_engine_event = "FRIDAY_FLATTEN_CANCEL"
                self._enqueue_action(
                    event="FRIDAY_FLATTEN_CANCEL",
                    bar_dt=cur_dt,
                    buy=False, sell=False, short=False, cover=False,
                    limit_price=ref_close, stop_loss=0.0, profit_take=0.0,
                    new_pos=0, open_trade_after=None, priority=0,
                    cancel_pending=True, cancel_only=True,
                )
            if self.open_trade is not None:
                self.open_trade["ghost"] = True
            self._paper_emulated_levels = None
            self._write_bar_debug(cur_dt, sig)
            return self.last_order_action

        # 2. Optional SIMULATE day_emulated bar stop/profit trigger
        if self._check_paper_emulated_protection(cur_dt, sig_dt):
            self._write_bar_debug(cur_dt, sig)
            return self.last_order_action

        # 3. Raw entry flags on current newly-opened bar (from completed bar -2)
        buy00 = sig["buy00"].to_numpy(dtype=bool).copy()
        short00 = sig["short00"].to_numpy(dtype=bool).copy()
        raw_buy = bool(buy00[-2])
        raw_short = bool(short00[-2])

        # Reapply persistent RF vetoes across the entire rolling window
        for idx in range(len(dts) - 1):
            entry_ts_iso = pd.Timestamp(dts[idx + 1]).isoformat()
            b_dec = self.rf_decisions.get((entry_ts_iso, "BUY"))
            if b_dec and b_dec["decision"] == "VETOED" and b_dec["reason"] == "BELOW_THRESHOLD":
                buy00[idx] = False
            s_dec = self.rf_decisions.get((entry_ts_iso, "SHORT"))
            if s_dec and s_dec["decision"] == "VETOED" and s_dec["reason"] == "BELOW_THRESHOLD":
                short00[idx] = False

        # Mask entries for gateTake, session closed, data-gap, or mismatch
        if not self.gate_take:
            for idx in range(len(dts) - 1):
                if dts[idx + 1].date() == cur_dt.date():
                    buy00[idx] = False
                    short00[idx] = False
        if state != "in_session":
            buy00[-2] = False
            short00[-2] = False
        if self.data_gap_blocks_entries and self._data_gap_entry_block_ts is not None:
            for idx in range(len(dts) - 1):
                if dts[idx + 1] >= self._data_gap_entry_block_ts:
                    buy00[idx] = False
                    short00[idx] = False
        if self.order_mismatch_blocks_entries or (
            self.futu_auto_trade is not None
            and getattr(self.futu_auto_trade, "reconciliation_required", False)
        ):
            buy00[-2] = False
            short00[-2] = False

        # 4. Evaluate RF gate ONLY for an eligible new entry on cur_dt
        raw_dir = "BUY" if raw_buy else ("SHORT" if raw_short else None)
        if raw_dir is not None and (self.trade_start_ts is None or cur_dt >= self.trade_start_ts):
            is_buy = raw_dir == "BUY"
            enabled = bool(buy00[-2] if is_buy else short00[-2])
            key = (pd.Timestamp(cur_dt).isoformat(), raw_dir)
            if key not in self.rf_decisions:
                same_side = (is_buy and self.position > 0) or (not is_buy and self.position < 0)
                if same_side:
                    self._record_decision(
                        cur_dt, sig_dt, raw_dir,
                        "POSITION_ALREADY_OPEN", "POSITION_ALREADY_OPEN",
                    )
                elif self._has_pending_entry_parent():
                    self._record_decision(
                        cur_dt, sig_dt, raw_dir, "VETOED", "PENDING_ORDER_BLOCKED",
                    )
                    buy00[-2] = False
                    short00[-2] = False
                elif not enabled:
                    if self.order_mismatch_blocks_entries or (
                        self.futu_auto_trade is not None
                        and getattr(self.futu_auto_trade, "reconciliation_required", False)
                    ):
                        reason = "ORDER_RECONCILIATION_REQUIRED"
                    elif self.data_gap_blocks_entries:
                        reason = "DATA_GAP_BLOCKED"
                    elif not self.gate_take:
                        reason = "GATE_TAKE"
                    elif state != "in_session":
                        reason = "SESSION_CLOSED"
                    else:
                        reason = "SUPPRESSED"
                    self._record_decision(cur_dt, sig_dt, raw_dir, "VETOED", reason)
                else:
                    dec = self._infer_rf(win, cur_dt, sig_dt, raw_dir)
                    if dec["decision"] == "VETOED" and dec["reason"] == "BELOW_THRESHOLD":
                        if is_buy:
                            buy00[-2] = False
                        else:
                            short00[-2] = False

        sig["buy00"] = buy00
        sig["short00"] = short00
        sig["buySig"] = np.concatenate([[False], buy00[:-1]])
        sig["shortSig"] = np.concatenate([[False], short00[:-1]])

        # 5. Simulate with simulate_stop_profit=False (broker-authoritative stop/profit,
        #    while NBAR <= 60, RSI_TRAIL E1..E3, and REVERSAL remain active)
        trades_df, _ = self.strategy.simulate(sig, simulate_stop_profit=False)
        action = self._reconcile_engine_trades(sig, trades_df, cur_dt, cur_open, atr15_s)
        self._write_bar_debug(cur_dt, sig)
        return action

    def _entry_bracket_prices(self, direction: int, entry_open: float, atr15_s: float):
        stop_mult = float(self.strategy.stopAtrMult)
        prof_mult = self.strategy.profitAtrMult
        stop = entry_open - direction * stop_mult * atr15_s
        profit = (
            entry_open + direction * float(prof_mult) * atr15_s
            if prof_mult and float(prof_mult) > 0 else 0.0
        )
        return float(entry_open), float(stop), float(profit)

    def _reconcile_engine_trades(self, sig, trades_df: pd.DataFrame, cur_dt, cur_open: float, atr15_s: float):
        cur_open_rows = (
            trades_df[trades_df["exit_reason"] == "END_OF_DATA"]
            if not trades_df.empty else pd.DataFrame()
        )
        new_open = cur_open_rows.iloc[-1].to_dict() if not cur_open_rows.empty else None

        closed_today = (
            trades_df[
                (trades_df["exit_time"] == cur_dt)
                & (trades_df["exit_reason"] != "END_OF_DATA")
            ]
            if not trades_df.empty else pd.DataFrame()
        )
        closing = closed_today.iloc[-1].to_dict() if not closed_today.empty else None

        # Detect reversal: prior live trade closed on cur_dt AND new trade opened on cur_dt
        if (
            self.open_trade is not None
            and not self.open_trade.get("ghost", False)
            and closing is not None
            and new_open is not None
            and pd.Timestamp(new_open["entry_time"]) == cur_dt
            and new_open["direction"] != self.open_trade["direction"]
        ):
            is_buy = new_open["direction"] == "LONG"
            d = 1 if is_buy else -1
            if not np.isfinite(atr15_s):
                return None
            lim, stp, prof = self._entry_bracket_prices(d, cur_open, atr15_s)
            event = "BUY+COVER" if is_buy else "SHORT+SELL"
            self._last_engine_event = event
            after = dict(new_open, ghost=False)
            self._enqueue_action(
                event=event,
                bar_dt=cur_dt,
                buy=is_buy, sell=not is_buy, short=not is_buy, cover=is_buy,
                limit_price=lim, stop_loss=stp, profit_take=prof,
                new_pos=d, open_trade_after=after, priority=1,
            )
            return self.last_order_action

        # Detect plain engine exit (NBAR / RSI_TRAIL / REVERSAL-vetoed-entry / WEEK_CLOSE)
        if (
            self.open_trade is not None
            and not self.open_trade.get("ghost", False)
            and closing is not None
            and pd.Timestamp(closing["entry_time"]) == pd.Timestamp(self.open_trade["entry_time"])
        ):
            close_key = (closing["direction"], str(closing["entry_time"]), str(closing["exit_time"]))
            if close_key not in self.seen_closed:
                self.seen_closed.add(close_key)
                is_long = self.open_trade["direction"] == "LONG"
                event = "SELL" if is_long else "COVER"
                self._last_engine_event = f"{event} ({closing['exit_reason']})"
                self._last_engine_exit = closing["exit_reason"]
                self._enqueue_action(
                    event=event,
                    bar_dt=cur_dt,
                    buy=False, sell=is_long, short=False, cover=not is_long,
                    limit_price=cur_open, stop_loss=0.0, profit_take=0.0,
                    new_pos=0, open_trade_after=None, priority=0,
                )
                return self.last_order_action

        # Detect new flat entry on cur_dt
        if self.open_trade is None and new_open is not None:
            entry_ts = pd.Timestamp(new_open["entry_time"])
            if self.trade_start_ts is not None and entry_ts < self.trade_start_ts:
                # Historical pre-startup / backfilled trade: ghost-adopt without dispatching
                self.open_trade = dict(new_open, ghost=True)
                self._last_engine_event = "GHOST_ADOPT"
                return None
            if entry_ts == cur_dt:
                is_buy = new_open["direction"] == "LONG"
                d = 1 if is_buy else -1
                if not np.isfinite(atr15_s):
                    return None
                lim, stp, prof = self._entry_bracket_prices(d, cur_open, atr15_s)
                event = "BUY" if is_buy else "SHORT"
                self._last_engine_event = event
                after = dict(new_open, ghost=False)
                self._enqueue_action(
                    event=event,
                    bar_dt=cur_dt,
                    buy=is_buy, sell=False, short=not is_buy, cover=False,
                    limit_price=lim, stop_loss=stp, profit_take=prof,
                    new_pos=d, open_trade_after=after, priority=1,
                )
                return self.last_order_action

        # Clear ghost trade if it closed
        if (
            self.open_trade is not None
            and self.open_trade.get("ghost", False)
            and new_open is None
        ):
            self.open_trade = None
        return None

    # ------------------------------------------------------------------
    # Immutable Main-Loop Order Queue & Futu OpenD Dispatch (PRD FR-6 / T8.6)
    # ------------------------------------------------------------------
    def _enqueue_action(
        self,
        *,
        event: str,
        bar_dt,
        buy: bool,
        sell: bool,
        short: bool,
        cover: bool,
        limit_price: float,
        stop_loss: float,
        profit_take: float,
        new_pos: int,
        open_trade_after,
        priority: int,
        cancel_pending: bool = False,
        cancel_only: bool = False,
    ):
        args = (
            ("buy", bool(buy)),
            ("sell", bool(sell)),
            ("short", bool(short)),
            ("cover", bool(cover)),
            ("limit_price", float(limit_price)),
            ("stop_loss_price", float(stop_loss)),
            ("profit_take_price", float(profit_take)),
            ("num_contracts", int(self.position_size)),
        )
        req = OrderRequest(
            strategy=STRATEGY_ID,
            event=event,
            bar_dt=pd.Timestamp(bar_dt),
            order_args=args,
            position_before=int(self.position),
            position_after=int(new_pos),
            priority=int(priority),
            open_trade_before=_freeze_trade(self.open_trade),
            open_trade_after=_freeze_trade(open_trade_after),
            cancel_pending=bool(cancel_pending),
            cancel_only=bool(cancel_only),
            model_hash=self.model_hash,
            model_parameters=self._model_param_snapshot(),
        )
        if self.observe_only:
            self.last_order_action = {"event": event, "doTrade0": "SKIPPED (observeOnly=true)"}
            self.position = int(new_pos)
            self.open_trade = open_trade_after
            self.write_debug_log(
                f"OBSERVE_ONLY: bar=[{bar_dt}] event=[{event}] args={dict(args)} "
                f"modelHash=[{self.model_hash[:12]}] doTrade0=SKIPPED"
            )
            return
        with self._order_queue_lock:
            if req.key in self._order_queue_keys:
                return
            self._order_queue_keys.add(req.key)
            if req.priority == 0:
                self._order_queue.appendleft(req)
            else:
                self._order_queue.append(req)
        self.last_order_action = {"event": event, "queued": True, "args": dict(args)}

    def _pop_order_request(self) -> OrderRequest | None:
        with self._order_queue_lock:
            if not self._order_queue:
                return None
            # Prioritize safety exits & Friday flatten (priority 0) ahead of entries
            best_idx = 0
            for idx, item in enumerate(self._order_queue):
                if item.priority < self._order_queue[best_idx].priority:
                    best_idx = idx
            req = self._order_queue[best_idx]
            del self._order_queue[best_idx]
            self._order_queue_keys.discard(req.key)
            return req

    def process_order_queue(self) -> int:
        if is_callback_context():
            raise RuntimeError("Futu doTrade0 dispatch must run outside callback context")
        processed = 0
        while True:
            req = self._pop_order_request()
            if req is None:
                break
            self._dispatch_order_request(req)
            processed += 1
        return processed

    def _register_submitted_order(self, order_id: str, signal_name: str, qty: int, role: str, group_id: str = ""):
        if not order_id:
            return
        oid = str(order_id)
        self.submitted_order_ids.add(oid)
        self.submitted_order_details[oid] = {
            "signalName": signal_name,
            "quantity": int(qty),
            "role": role,
            "groupId": group_id,
        }

    def _submit_simulate_day_emulated_entry(self, ft_at, direction: str, args: dict):
        """SIMULATE-only DAY parent submission (never allowed in REAL)."""
        if self.live_trade or self.trd_env != FUTU_SIMULATE:
            raise RuntimeError("day_emulated entry is strictly prohibited in REAL mode")
        code = self.futu_contract.code
        is_buy = direction == FUTU_BUY
        tick = self.ib_controller_tick_size / 10000.0
        plan = futuAutotrade._price_plan(
            is_buy,
            not is_buy,
            float(args["limit_price"]),
            float(args["stop_loss_price"]),
            float(args["profit_take_price"]),
            tick,
            float(self.max_tick_buy_short_slip),
            float(self.max_tick_stp_lmt_slip),
        )
        parent_price = 0.0 if self.is_mkt_order else plan["buy" if is_buy else "sell"]
        created = ft_at.clock()
        group = futuAutotrade.OrderGroup(
            group_id=futuAutotrade._new_group_id(),
            code=code,
            direction=direction,
            quantity=int(args["num_contracts"]),
            parent_price=float(parent_price),
            stop_price=float(plan["stop"]),
            profit_price=float(plan["profit"]),
            stop_limit_price=0.0,
            timeout_sec=float(self.order_timeout_sec),
            created_at=created,
            deadline=created + float(self.order_timeout_sec),
            state="PARENT_SUBMITTING",
        )
        ft_at.order_groups[group.group_id] = group
        ft_at._persist_groups()
        res = ft_at._submit_order(
            code=code,
            side=direction,
            order_type=FUTU_MARKET if self.is_mkt_order else FUTU_NORMAL,
            qty=int(args["num_contracts"]),
            price=parent_price,
            time_in_force=FUTU_DAY,
            role="PARENT",
            group=group,
        )
        if res.accepted:
            self._paper_emulated_levels = {
                "direction": 1 if is_buy else -1,
                "stop": float(plan["stop"]),
                "target": float(plan["profit"]),
                "group_id": group.group_id,
                "parent_order_id": res.order_id,
            }
        return res

    def _dispatch_order_request(self, req: OrderRequest):
        if is_callback_context():
            raise RuntimeError("Futu doTrade0 must never be invoked inside a callback")
        with self._order_dispatch_lock:
            if self.observe_only:
                return
            args = req.arguments()
            ft_at = self._build_futu_auto_trade()
            is_entry = args["buy"] or args["short"]
            is_exit = args["sell"] or args["cover"]
            is_reversal = is_entry and is_exit

            if req.cancel_pending:
                try:
                    ft_at.cancel_pending_order(self.futu_contract.code)
                except Exception as exc:
                    self.write_debug_log(
                        f"Friday flatten cancel_pending_order ERROR: [{exc}]"
                    )
                if req.cancel_only:
                    self.write_debug_log(
                        f"Friday flatten cancel-only complete for {self.futu_contract.code}"
                    )
                    return

            if is_entry and not is_exit and (
                self.order_mismatch_blocks_entries
                or getattr(ft_at, "reconciliation_required", False)
            ):
                self.write_debug_log(
                    f"ORDER_SUPPRESSED (reconciliation required): bar=[{req.bar_dt}] "
                    f"event=[{req.event}]"
                )
                return

            return_code = 0
            order_id = ""
            error_text = ""
            try:
                use_paper_day_emulated = (
                    not self._custom_do_trade_fn
                    and not self.live_trade
                    and self.trd_env == FUTU_SIMULATE
                    and self.futu_paper_entry_mode == "day_emulated"
                    and is_entry
                )
                if use_paper_day_emulated:
                    if is_reversal:
                        # Exit first via standard doTrade0, confirm flat, then DAY entry
                        exit_rc = self.do_trade_fn(
                            ft_at, self.futu_contract,
                            False, args["sell"], False, args["cover"],
                            args["limit_price"], 0.0, 0.0,
                            args["num_contracts"], self.ib_controller_tick_size,
                            self.is_intra_day, self.is_mkt_order,
                            self.max_tick_buy_short_slip, self.max_tick_stp_lmt_slip,
                            self.symbol_type,
                            port=self.futu_port, host=self.futu_host,
                            trd_env=self.trd_env, acc_id=self.futu_acc_id,
                            acc_index=self.futu_acc_index,
                            security_firm=self.futu_security_firm,
                            trd_market=self.futu_trd_market,
                            orderTimeoutSec=self.order_timeout_sec,
                        )
                        exit_oid = getattr(getattr(ft_at, "last_operation", None), "order_id", "")
                        exit_sig = "COVER" if args["cover"] else "SELL"
                        self._register_submitted_order(exit_oid, exit_sig, args["num_contracts"], "EXIT")
                        self.write_signal_log(
                            exit_sig, "PLACE_ORDER",
                            limit_price=args["limit_price"], stop_loss_price=0,
                            profit_take_price=0, num_contracts=args["num_contracts"],
                            return_code=exit_rc, order_id=exit_oid or None,
                        )
                        if exit_rc == 1 and ft_at._wait_flat(self.futu_contract.code):
                            res = self._submit_simulate_day_emulated_entry(
                                ft_at, FUTU_BUY if args["buy"] else FUTU_SELL, args
                            )
                            return_code = 1 if res.accepted else 0
                            order_id = res.order_id
                            entry_sig = "BUY" if args["buy"] else "SHORT"
                            self._register_submitted_order(
                                order_id, entry_sig, args["num_contracts"], "PARENT", res.group_id
                            )
                            self.write_signal_log(
                                entry_sig, "PLACE_ORDER",
                                limit_price=args["limit_price"],
                                stop_loss_price=args["stop_loss_price"],
                                profit_take_price=args["profit_take_price"],
                                num_contracts=args["num_contracts"],
                                return_code=return_code, order_id=order_id or None,
                            )
                        else:
                            return_code = 0
                            error_text = "reversal exit not confirmed flat"
                    else:
                        res = self._submit_simulate_day_emulated_entry(
                            ft_at, FUTU_BUY if args["buy"] else FUTU_SELL, args
                        )
                        return_code = 1 if res.accepted else 0
                        order_id = res.order_id
                        sig_name = "BUY" if args["buy"] else "SHORT"
                        self._register_submitted_order(
                            order_id, sig_name, args["num_contracts"], "PARENT", res.group_id
                        )
                        self.write_signal_log(
                            sig_name, "PLACE_ORDER",
                            limit_price=args["limit_price"],
                            stop_loss_price=args["stop_loss_price"],
                            profit_take_price=args["profit_take_price"],
                            num_contracts=args["num_contracts"],
                            return_code=return_code, order_id=order_id or None,
                        )
                else:
                    return_code = int(self.do_trade_fn(
                        ft_at,
                        self.futu_contract,
                        args["buy"], args["sell"], args["short"], args["cover"],
                        args["limit_price"],
                        args["stop_loss_price"],
                        args["profit_take_price"],
                        args["num_contracts"],
                        self.ib_controller_tick_size,
                        self.is_intra_day,
                        self.is_mkt_order,
                        self.max_tick_buy_short_slip,
                        self.max_tick_stp_lmt_slip,
                        self.symbol_type,
                        port=self.futu_port,
                        host=self.futu_host,
                        trd_env=self.trd_env,
                        acc_id=self.futu_acc_id,
                        acc_index=self.futu_acc_index,
                        security_firm=self.futu_security_firm,
                        trd_market=self.futu_trd_market,
                        orderTimeoutSec=self.order_timeout_sec,
                    ))
                    last_op = getattr(ft_at, "last_operation", None)
                    order_id = getattr(last_op, "order_id", "") if last_op is not None else ""
                    group_id = getattr(last_op, "group_id", "") if last_op is not None else ""
                    error_text = getattr(last_op, "error", "") if last_op is not None else ""
                    if is_reversal:
                        exit_sig = "COVER" if args["cover"] else "SELL"
                        entry_sig = "BUY" if args["buy"] else "SHORT"
                        self._register_submitted_order(order_id, entry_sig, args["num_contracts"], "PARENT", group_id)
                        self.write_signal_log(
                            exit_sig, "PLACE_ORDER",
                            limit_price=args["limit_price"], stop_loss_price=0,
                            profit_take_price=0, num_contracts=args["num_contracts"],
                            return_code=return_code, order_id=None,
                        )
                        self.write_signal_log(
                            entry_sig, "PLACE_ORDER",
                            limit_price=args["limit_price"],
                            stop_loss_price=args["stop_loss_price"],
                            profit_take_price=args["profit_take_price"],
                            num_contracts=args["num_contracts"],
                            return_code=return_code, order_id=order_id or None,
                        )
                    else:
                        sig_name = (
                            "BUY" if args["buy"] else
                            "SHORT" if args["short"] else
                            "SELL" if args["sell"] else "COVER"
                        )
                        role = "PARENT" if is_entry else "EXIT"
                        self._register_submitted_order(order_id, sig_name, args["num_contracts"], role, group_id)
                        self.write_signal_log(
                            sig_name, "PLACE_ORDER",
                            limit_price=args["limit_price"],
                            stop_loss_price=args["stop_loss_price"] if is_entry else 0,
                            profit_take_price=args["profit_take_price"] if is_entry else 0,
                            num_contracts=args["num_contracts"],
                            return_code=return_code, order_id=order_id or None,
                        )
            except Exception as exc:
                return_code = -1
                error_text = str(exc)
                sig_name = (
                    "BUY" if args["buy"] else
                    "SHORT" if args["short"] else
                    "SELL" if args["sell"] else "COVER"
                )
                self.write_signal_log(
                    sig_name, "PLACE_ORDER",
                    limit_price=args["limit_price"],
                    stop_loss_price=args["stop_loss_price"] if is_entry else 0,
                    profit_take_price=args["profit_take_price"] if is_entry else 0,
                    num_contracts=args["num_contracts"],
                    return_code=-1, order_id=None,
                )

            self.write_debug_log(
                f"Futu doTrade0 bar=[{req.bar_dt}] event=[{req.event}] "
                f"posBefore={req.position_before} posIntended={req.position_after} "
                f"args={args} result={return_code} orderId=[{order_id}] "
                f"modelHash=[{req.model_hash[:12]}] trdEnv={self.trd_env} "
                f"error=[{error_text}]"
            )

            if return_code <= 0:
                self._handle_order_failure(req, return_code, error_text)
                return

            if is_exit:
                # Never presume exit/reversal filled from placement acceptance alone
                self.unresolved_order = req
                self._position_reconciliation_required = True
                self.write_debug_log(
                    f"ORDER_AWAITING_EXIT_FILL event=[{req.event}] bar=[{req.bar_dt}]"
                )
                self.reconcile_futu_orders_and_fills()
            else:
                self.position = req.position_after
                self.open_trade = _thaw_trade(req.open_trade_after)
                self.reconcile_futu_orders_and_fills()

    def _handle_order_failure(self, req: OrderRequest, return_code: int, error_text: str):
        self.order_mismatch_blocks_entries = True
        self.unresolved_order = req
        self._position_reconciliation_required = True
        self.write_debug_log(
            f"ORDER_SUBMISSION_MISMATCH event=[{req.event}] bar=[{req.bar_dt}] "
            f"returnCode={return_code} error=[{error_text}]"
        )
        self.write_debug_log(
            f"ORDER_RECONCILIATION_REQUIRED: preserving pos={self.position} and blocking new entries"
        )
        self.reconcile_futu_orders_and_fills()

    # ------------------------------------------------------------------
    # Futu broker supervision, fill/cancellation reconciliation & DB persistence
    # ------------------------------------------------------------------
    def _resolve_order_parent_id(self, order_id: str, remark: str):
        """Return exact parentOrderId for FILL_ORDER without guessing from IDs."""
        oid = str(order_id or "")
        parts = str(remark or "").split(":")
        if len(parts) == 3 and parts[0] == "FUTU" and self.futu_auto_trade is not None:
            grp = self.futu_auto_trade.order_groups.get(parts[1])
            role = parts[2]
            if grp is not None and role in ("STOP", "PROFIT") and grp.parent_order_id:
                return str(grp.parent_order_id), role
            return oid, role
        detail = self.submitted_order_details.get(oid) or {}
        return oid, detail.get("role", "PARENT")

    def reconcile_futu_orders_and_fills(self, *, force: bool = True):
        """Reconcile Futu order statuses, deals/fills, cancellations, and positions."""
        if self.observe_only or self.futu_auto_trade is None:
            return
        ft_at = self.futu_auto_trade
        if not getattr(ft_at, "connected", False) or getattr(ft_at, "trade_ctx", None) is None:
            return
        now_mono = self._clock_fn()
        if (
            not force
            and self._last_futu_reconcile_at is not None
            and (now_mono - self._last_futu_reconcile_at) < self.reconcile_interval_sec
        ):
            return
        self._last_futu_reconcile_at = now_mono

        code = self.futu_contract.code
        try:
            order_rows = ft_at._query_orders(code)
        except Exception as exc:
            self.write_debug_log(f"Futu order_list_query reconciliation ERROR: [{exc}]")
            return

        orders_by_id = {}
        for row in order_rows:
            if str(row.get("code", "")) != code:
                continue
            oid = str(row.get("order_id", "") or "")
            if not oid:
                continue
            orders_by_id[oid] = row
            remark = str(row.get("remark", "") or "")
            if remark.startswith("FUTU:"):
                ft_at._apply_order_event(row)
                self.submitted_order_ids.add(oid)

        # 1. Process real deal_list_query if supported (REAL), else derive fills from dealt_qty
        deal_rows = []
        if self.trd_env == FUTU_REAL and hasattr(ft_at.trade_ctx, "deal_list_query"):
            try:
                ret, data = ft_at.trade_ctx.deal_list_query(
                    code=code, refresh_cache=True, **ft_at._account_kwargs()
                )
                if ret == 0:
                    deal_rows = [r for r in _rows_from_futu(data) if str(r.get("code", "")) == code]
            except Exception as exc:
                self.write_debug_log(f"Futu deal_list_query warning: [{exc}]")

        if deal_rows:
            for deal in deal_rows:
                oid = str(deal.get("order_id", "") or "")
                if oid not in self.submitted_order_ids:
                    continue
                exec_id = str(deal.get("deal_id", "") or f"{oid}:{deal.get('qty', 0)}")
                if exec_id in self.logged_execution_ids:
                    continue
                order_row = orders_by_id.get(oid, {})
                remark = str(order_row.get("remark", "") or deal.get("remark", "") or "")
                parent_oid, _ = self._resolve_order_parent_id(oid, remark)
                side_raw = str(deal.get("trd_side", order_row.get("trd_side", ""))).upper()
                side = "BUY" if side_raw in ("BUY", "BUY_BACK") else "SELL"
                qty = abs(float(deal.get("qty", 0.0) or 0.0))
                px = float(deal.get("price", 0.0) or 0.0)
                if qty <= 0:
                    continue
                comm = deal.get("commission")
                comm_val = float(comm) if comm not in (None, "") and np.isfinite(float(comm)) else None
                exec_time = self._parse_futu_time_utc(deal.get("create_time"))
                self._emit_fill(
                    oid=oid, parent_oid=parent_oid, exec_id=exec_id, side=side,
                    qty=qty, price=px, commission=comm_val, exec_time=exec_time,
                )
        else:
            for oid, row in orders_by_id.items():
                if oid not in self.submitted_order_ids:
                    continue
                dealt = float(row.get("dealt_qty", 0.0) or 0.0)
                prev_dealt = float(self.order_dealt_qty.get(oid, 0.0))
                if dealt > prev_dealt:
                    delta_qty = dealt - prev_dealt
                    self.order_dealt_qty[oid] = dealt
                    exec_id = f"{oid}:{dealt:g}"
                    if exec_id not in self.logged_execution_ids:
                        remark = str(row.get("remark", "") or "")
                        parent_oid, _ = self._resolve_order_parent_id(oid, remark)
                        side_raw = str(row.get("trd_side", "")).upper()
                        side = "BUY" if side_raw in ("BUY", "BUY_BACK") else "SELL"
                        px = float(row.get("dealt_avg_price", 0.0) or 0.0)
                        exec_time = self._parse_futu_time_utc(
                            row.get("updated_time") or row.get("create_time")
                        )
                        self._emit_fill(
                            oid=oid, parent_oid=parent_oid, exec_id=exec_id, side=side,
                            qty=delta_qty, price=px, commission=None, exec_time=exec_time,
                        )

        # 2. Emit CANCELLED_ORDER for completely unfilled cancelled/failed/deleted orders
        for oid, row in orders_by_id.items():
            if oid not in self.submitted_order_ids or oid in self.logged_cancelled_order_ids:
                continue
            status = str(row.get("order_status", "") or "")
            dealt = float(row.get("dealt_qty", 0.0) or 0.0)
            if status in FUTU_TERMINAL_STATUSES and status != "FILLED_ALL" and dealt == 0.0:
                self.logged_cancelled_order_ids.add(oid)
                detail = self.submitted_order_details.get(oid) or {}
                side_raw = str(row.get("trd_side", "")).upper()
                sig_name = detail.get("signalName") or (
                    "BUY" if side_raw in ("BUY", "BUY_BACK") else "SELL"
                )
                qty = int(float(row.get("qty", detail.get("quantity", self.position_size)) or self.position_size))
                self.write_signal_log(
                    sig_name, "CANCELLED_ORDER",
                    num_contracts=qty, order_id=oid,
                )

        # 3. Broker-authoritative position reconciliation
        try:
            snap = ft_at.position_snapshot(code)
        except Exception as exc:
            self.write_debug_log(f"Futu position_snapshot reconciliation ERROR: [{exc}]")
            return

        broker_pos = int(round(snap.size))
        has_pending = self._has_pending_entry_parent()
        if broker_pos == 0 and not has_pending:
            if self.position != 0 or self.open_trade is not None:
                self.write_debug_log(
                    f"broker-flat reconciliation on {code}: clearing adopted position "
                    f"(was pos={self.position})"
                )
                self.position = 0
                self.open_trade = None
                self._paper_emulated_levels = None
            if self.unresolved_order is not None and self.unresolved_order.position_after == 0:
                self.unresolved_order = None
                self._position_reconciliation_required = False
                if not getattr(ft_at, "reconciliation_required", False):
                    self.order_mismatch_blocks_entries = False
                    self.write_debug_log("ORDER_RECONCILED: broker confirmed flat")
        elif self.unresolved_order is not None and broker_pos == self.unresolved_order.position_after:
            self.position = broker_pos
            self.open_trade = _thaw_trade(self.unresolved_order.open_trade_after)
            self.unresolved_order = None
            self._position_reconciliation_required = False
            if not getattr(ft_at, "reconciliation_required", False):
                self.order_mismatch_blocks_entries = False
                self.write_debug_log(f"ORDER_RECONCILED: broker confirmed pos={broker_pos}")
        elif not has_pending and broker_pos != self.position:
            # Failed entry reconciled flat -> restore flat cleanly
            if (
                self.unresolved_order is not None
                and self.unresolved_order.position_before == broker_pos
            ):
                self.position = broker_pos
                self.open_trade = _thaw_trade(self.unresolved_order.open_trade_before)
                self.unresolved_order = None
                self._position_reconciliation_required = False
                if not getattr(ft_at, "reconciliation_required", False):
                    self.order_mismatch_blocks_entries = False
                    self.write_debug_log(
                        f"ORDER_RECONCILED: failed order reconciled to prior pos={broker_pos}"
                    )

    @staticmethod
    def _parse_futu_time_utc(raw_time):
        if raw_time in (None, ""):
            return datetime.now(timezone.utc)
        ts = pd.Timestamp(raw_time)
        if ts.tzinfo is None:
            ts = ts.tz_localize("UTC")
        else:
            ts = ts.tz_convert("UTC")
        return ts.to_pydatetime()

    def _emit_fill(
        self,
        *,
        oid: str,
        parent_oid: str,
        exec_id: str,
        side: str,
        qty: float,
        price: float,
        commission,
        exec_time,
    ):
        self.logged_execution_ids.add(exec_id)
        self.write_signal_log(
            side,
            "FILL_ORDER",
            date_time=exec_time,
            num_contracts=qty,
            fill_price=price,
            commission=commission,
            order_id=oid,
            parent_order_id=parent_oid,
            exec_id=exec_id,
        )
        if exec_id in self.saved_execution_ids:
            return
        ts_utc = pd.Timestamp(exec_time)
        if ts_utc.tzinfo is None:
            ts_utc = ts_utc.tz_localize(ET).tz_convert("UTC").tz_localize(None)
        else:
            ts_utc = ts_utc.tz_convert("UTC").tz_localize(None)
        masked_acc = (
            FutuAutoTrade.mask_account(getattr(self.futu_auto_trade, "acc_id", 0))
            if self.futu_auto_trade is not None else ""
        )
        record = {
            "strategy": STRATEGY_ID,
            "ticker": self.futu_contract.code,
            "orderId": _safe_int_order_id(oid),
            "execId": str(exec_id),
            "executionTimeUtc": ts_utc.to_pydatetime().replace(microsecond=0),
            "side": side,
            "quantity": float(qty),
            "price": float(price),
            "exchangeName": f"FUTU_{self.trd_env}",
            "account": masked_acc,
        }
        try:
            self.save_execution_fn(record, tableName=self.execution_table_name)
            self.saved_execution_ids.add(exec_id)
        except Exception as exc:
            self.write_debug_log(
                f"tradeExecution DB save ERROR for execId=[{exec_id}] "
                f"(CSV FILL_ORDER preserved): [{exc}]"
            )

    def main_loop_step(self):
        """One deterministic main-loop iteration (supervise Futu, dispatch, reconcile, flush)."""
        if not self.observe_only and self.futu_auto_trade is not None:
            try:
                self.futu_auto_trade.supervise_once()
            except Exception as exc:
                self.write_debug_log(f"Futu supervise_once ERROR: [{exc}]")
        self.process_order_queue()
        if not self.observe_only and self.futu_auto_trade is not None:
            self.reconcile_futu_orders_and_fills(force=False)
        self.process_signal_log_queue()
        self.maybe_repair_data_gap()
        self.maybe_flush_db()

    def stop(self):
        self._stopping = True
        try:
            if not is_callback_context():
                self.process_signal_log_queue()
        except Exception:
            pass
        if self.futu_auto_trade is not None:
            try:
                self.futu_auto_trade.close()
            except Exception as exc:
                self.write_debug_log(f"Futu close ERROR: [{exc}]")
        if self.ib is not None:
            try:
                if self.live_bars is not None and hasattr(self.ib, "cancelHistoricalData"):
                    self.ib.cancelHistoricalData(self.live_bars)
            except Exception:
                pass
            try:
                self.ib.disconnect()
            except Exception:
                pass
        self.write_debug_log(
            f"S4007_liveRF stopped cleanly. trdEnv={self.trd_env} "
            f"observeOnly={self.observe_only} finalPos={self.position}"
        )


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="S4007 RF-enhanced live trader (IB 1-min data + Futu OpenD orders)"
    )
    ap.add_argument("--config", default=None, help="path to S4007 config.yaml")
    args = ap.parse_args(argv)
    trader = S4007LiveRFTrade(config_path=args.config)
    try:
        trader.start_stream()
        mode = (
            "OBSERVE_ONLY (no Futu orders)" if trader.observe_only else
            f"FUTU_{trader.trd_env} ({'LIVE REAL' if trader.live_trade else 'PAPER SIMULATE'})"
        )
        print(
            f"S4007 live RF loop running [{mode}] contract={trader.futu_contract.code}. "
            "Ctrl+C to stop."
        )
        while True:
            if trader._ib_recovery_required or not trader.is_ib_connected():
                trader.recover_connection("IB connection/stream unavailable in live RF loop")
            try:
                trader.ib.sleep(1)
            except Exception as exc:
                if trader.is_ib_connected() and not trader._ib_recovery_required:
                    raise
                trader.recover_connection(f"IB event loop failure: [{exc}]")
                continue
            trader.main_loop_step()
    except KeyboardInterrupt:
        pass
    finally:
        trader.stop()


if __name__ == "__main__":
    main()
