"""
S4003_liveRF.py
===============
Inference-only Random-Forest live variant for VS_4003_20260827_ES (T8.2).

The backtest is the only trainer/parameter searcher. This program loads one
operator-promoted model from `Live Trade.rfModelPath` at startup, evaluates
only eligible new entries, and reuses the base-live DB/IB/order/safety paths.
It never runs parameter searches, report generation, or model fitting.

The workspace live wrapper selects this variant for S4003. Order requests carry
the active model hash/fixed parameters through the base immutable queue and are
submitted only by the main IB event loop after callbacks return.
`Live Trade.liveTrade=false` is the safe OBSERVE default. Paper validation is
required before real-money orders.
"""

import csv
import hashlib
import os
import pickle
import sys
import threading
from collections import deque
from datetime import datetime
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import yaml

_ROOT = Path(__file__).resolve().parents[3]
_BACKTEST_DIR = Path(__file__).resolve().parents[1] / "3 BackTest"
_FEATURES_DIR = _ROOT / "VS_0006_dataFunc" / "VS_6006_FeatureEngineering"
for _p in (str(_BACKTEST_DIR), str(_FEATURES_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from S4003_live import (  # noqa: E402
    ET, S4003LiveTrade, ibAutotrade, loadLiveTradeConfig, strategyS4003)
from S4003_backtest import simulate_with_daily_stops  # noqa: E402
from F6006_GeneralFeature_2_glm import (  # noqa: E402
    ESFeatureEngineer, FEATURE_ENGINEERING_VERSION)

PROGRAM_NAME = "S4003_liveRF.py"
SIGNAL_LOG_NAME = "S4003_liveRF_signals.log"
DECISION_LOG_NAME = "S4003_liveRF_decisions.log"
DEBUG_LOG_NAME = "S4003_liveRF_debug.log"
DOTRADE0_LOG_NAME = "S4003_liveRF_doTrade0_debug.log"
DECISION_LOG_FIELDS = (
    "dateTime", "entryBar", "signalBar", "symbolName", "direction", "pWin",
    "threshold", "decision", "reason", "modelHash", "w1", "n1", "e1",
    "stn1", "sln1")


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


def _daily_stop(value, name):
    if value is None or (isinstance(value, str) and value.lower() == "none"):
        return None
    number = _finite_number(value, name, minimum=0)
    if not number.is_integer():
        raise ValueError(f"{name} must be an integer or none")
    return int(number)


def _normalize_entry_mode(value):
    mode = str(value or "").strip().lower()
    return "market" if mode in ("market", "open") else mode


class S4003LiveRFTrade(S4003LiveTrade):
    program_name = PROGRAM_NAME

    def __init__(self, config=None, *, model_payload=None, model_loader=None,
                 model_hash=None, feature_engineer_cls=None, simulate_fn=None,
                 **kwargs):
        cfg = loadLiveTradeConfig() if config is None else dict(config or {})
        self.rf_model_path = str(cfg.get("rfModelPath") or "")
        self._model_loader = joblib.load if model_loader is None else model_loader
        self._model_payload = model_payload
        self._model_hash_override = model_hash
        self.feature_engineer_cls = (ESFeatureEngineer if feature_engineer_cls is None
                                     else feature_engineer_cls)
        self.simulate_fn = simulate_with_daily_stops if simulate_fn is None else simulate_fn
        self.rf_decisions = {}
        self._signal_log_queue = deque()
        self._signal_log_queue_lock = threading.Lock()
        self._decision_log_lock = threading.Lock()
        super().__init__(config=cfg, **kwargs)
        self.signal_log_path = os.path.join(self.output_folder, SIGNAL_LOG_NAME)
        self.debug_log_path = os.path.join(self.output_folder, DEBUG_LOG_NAME)
        self.decision_log_path = os.path.join(self.output_folder, DECISION_LOG_NAME)
        ibAutotrade.LOG_FILE = os.path.join(self.output_folder, DOTRADE0_LOG_NAME)
        self._load_and_validate_model()

    def _model_file_hash(self):
        if self._model_hash_override:
            return self._model_hash_override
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
            payload = (self._model_loader(self.rf_model_path)
                       if self._model_payload is None else self._model_payload)
            if not isinstance(payload, dict):
                raise ValueError("model payload must be a dictionary")

            model = payload["model"]
            if not callable(getattr(model, "predict_proba", None)):
                raise ValueError("model does not provide predict_proba")
            feature_names = payload["feature_names"]
            if (not isinstance(feature_names, (list, tuple)) or not feature_names
                    or any(not isinstance(name, str) or not name for name in feature_names)
                    or len(set(feature_names)) != len(feature_names)):
                raise ValueError("feature_names must be non-empty unique strings")

            metadata_required = ("symbol", "timeFrame", "trainingStart", "trainingEnd",
                                 "createdAt", "entryPriceMode", "featureVersion")
            missing = [key for key in metadata_required if not payload.get(key)]
            if missing:
                raise ValueError(f"model metadata missing: {missing}")
            if str(payload["symbol"]) != self.symbol:
                raise ValueError(
                    f"model symbol {payload['symbol']} != live symbol {self.symbol}")
            if str(payload["timeFrame"]).replace(" ", "").lower() != "1min":
                raise ValueError(f"unsupported model timeFrame {payload['timeFrame']}")
            training_start = pd.Timestamp(payload["trainingStart"])
            training_end = pd.Timestamp(payload["trainingEnd"])
            if pd.isna(training_start) or pd.isna(training_end) or training_start > training_end:
                raise ValueError("invalid model training window")
            if payload["featureVersion"] != FEATURE_ENGINEERING_VERSION:
                raise ValueError(
                    f"featureVersion {payload['featureVersion']} != "
                    f"supported {FEATURE_ENGINEERING_VERSION}")
            expected_mode = "market" if self.is_mkt_order else "limit"
            model_mode = _normalize_entry_mode(payload["entryPriceMode"])
            if model_mode != expected_mode:
                raise ValueError(
                    f"entryPriceMode {model_mode} != live mode {expected_mode}")

            threshold_long = _finite_number(
                payload["threshold_long"], "threshold_long", minimum=0)
            threshold_short = _finite_number(
                payload["threshold_short"], "threshold_short", minimum=0)
            if threshold_long > 1 or threshold_short > 1:
                raise ValueError("RF thresholds must be in [0, 1]")
            params = payload["best_params"]
            w1 = _finite_number(params["w1"], "w1", minimum=0, allow_zero=False)
            n1 = _finite_number(params["n1"], "n1", minimum=0, allow_zero=False)
            if not n1.is_integer():
                raise ValueError("n1 must be an integer")
            e1 = _finite_number(params["e1"], "e1", minimum=0, allow_zero=False)
            exit_cost = _finite_number(params["exit_cost"], "exit_cost", minimum=0)
            stn1 = _daily_stop(params.get("stn1"), "stn1")
            sln1 = _daily_stop(params.get("sln1"), "sln1")

            self.model = model
            self.model.n_jobs = 1
            self.feature_names = list(feature_names)
            self.threshold_long = threshold_long
            self.threshold_short = threshold_short
            self.model_hash = self._model_file_hash()
            self.model_metadata = {key: payload[key] for key in metadata_required}
            self.w1 = w1
            self.n1 = int(n1)
            self.e1 = e1
            self.stn1 = stn1
            self.sln1 = sln1
            self.rf_exit_cost = exit_cost
            strategyS4003.profit_mult = self.w1
            strategyS4003.stop_period1 = self.n1
            strategyS4003.entry_limit_atr_frac = self.e1
            strategyS4003.commission_per_trade = self.rf_exit_cost
            self._pending_w1n1 = None
        except Exception as exc:
            self.write_debug_log(f"RF model validation ERROR; orders disabled: [{exc}]")
            raise

        self.write_debug_log(
            f"RF model loaded. path=[{self.rf_model_path or 'INJECTED'}] "
            f"sha256=[{self.model_hash}] metadata={self.model_metadata}")
        self.write_debug_log(
            f"RF parameters w1={self.w1} n1={self.n1} e1={self.e1} "
            f"stn1={self.stn1} sln1={self.sln1} exit_cost={self.rf_exit_cost} "
            f"features={len(self.feature_names)} "
            f"thresholdLong={self.threshold_long} thresholdShort={self.threshold_short}")

    def maybe_reload_config(self, now=None, config_path=None):
        now = now or datetime.now(ET)
        slot = (now.date(), now.hour, now.minute // 15)
        if slot == self._last_reload_slot:
            return
        self._last_reload_slot = slot
        path = (Path(config_path) if config_path else
                _ROOT / "VS_4000_strategy" / "VS_4003_20260827_ES" / "config.yaml")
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
                if key in ("w1", "n1", "e1"):
                    self.write_debug_log(
                        f"config reload: {key} is owned by the active RF model; "
                        "YAML change ignored")
                else:
                    self.write_debug_log(
                        f"config reload: {key} changed; restart required to apply - "
                        "keeping startup value")
            elif key not in self._startup_cfg:
                self._reload_warned_keys.add(key)
                self.write_debug_log(
                    f"config reload: new key {key}; restart required to apply - ignoring")

        if debug != self.is_debug:
            self.is_debug = debug
            self.write_debug_log(f"config reload: isDebug={debug}")
        if gate != self.gate_take:
            self.gate_take = gate
            self.write_debug_log(f"config reload: gateTake={gate}")

    def write_signal_log(self, signal_name, record_type, **kwargs):
        with self._signal_log_queue_lock:
            self._signal_log_queue.append((signal_name, record_type, kwargs))

    def process_signal_log_queue(self):
        processed = 0
        while True:
            with self._signal_log_queue_lock:
                if not self._signal_log_queue:
                    break
                signal_name, record_type, kwargs = self._signal_log_queue.popleft()
            super().write_signal_log(signal_name, record_type, **kwargs)
            processed += 1
        return processed

    def _ensure_decision_log_header(self):
        os.makedirs(self.output_folder, exist_ok=True)
        expected_header = ",".join(DECISION_LOG_FIELDS)
        if os.path.exists(self.decision_log_path) and os.path.getsize(self.decision_log_path) > 0:
            with open(self.decision_log_path, "r", encoding="utf-8", errors="replace") as fh:
                first_line = fh.readline().rstrip("\r\n")
            if first_line == expected_header:
                return
            stem, suffix = os.path.splitext(os.path.basename(self.decision_log_path))
            stamp = datetime.now(ET).strftime("%Y%m%d_%H%M%S")
            rotated = os.path.join(self.output_folder, f"{stem}_legacy_{stamp}{suffix}")
            counter = 1
            while os.path.exists(rotated):
                rotated = os.path.join(
                    self.output_folder, f"{stem}_legacy_{stamp}_{counter}{suffix}")
                counter += 1
            os.replace(self.decision_log_path, rotated)
            self.write_debug_log(f"legacy RF decision log rotated to [{rotated}]")
        with open(self.decision_log_path, "a", encoding="utf-8", newline="") as fh:
            if fh.tell() == 0:
                csv.writer(fh, lineterminator="\n").writerow(DECISION_LOG_FIELDS)

    def _record_decision(self, entry_dt, signal_dt, direction, decision, reason,
                         p_win=None, threshold=None):
        key = (pd.Timestamp(entry_dt).isoformat(), direction)
        if key in self.rf_decisions:
            return self.rf_decisions[key]
        record = {
            "dateTime": self._log_timestamp(),
            "entryBar": self._log_timestamp(entry_dt),
            "signalBar": self._log_timestamp(signal_dt),
            "symbolName": self.symbol,
            "direction": direction,
            "pWin": p_win,
            "threshold": threshold,
            "decision": decision,
            "reason": reason,
            "modelHash": self.model_hash,
            "w1": self.w1,
            "n1": self.n1,
            "e1": self.e1,
            "stn1": self.stn1,
            "sln1": self.sln1,
        }
        self.rf_decisions[key] = record
        with self._decision_log_lock:
            self._ensure_decision_log_header()
            with open(self.decision_log_path, "a", encoding="utf-8", newline="") as fh:
                csv.writer(fh, lineterminator="\n").writerow(
                    ["" if record[field] is None else record[field]
                     for field in DECISION_LOG_FIELDS])
        return record

    def _infer_rf(self, sig, entry_dt, signal_dt, direction):
        threshold = self.threshold_long if direction == "BUY" else self.threshold_short
        try:
            df_lower = self.bars_df.iloc[-len(sig):][
                ["open", "high", "low", "close", "volume"]].copy()
            engineer = self.feature_engineer_cls(df_lower)
            engineer.build_all()
            if len(engineer.features) < 2:
                raise ValueError("not enough feature rows")
            row = engineer.features.iloc[-2].reindex(self.feature_names)
            row = pd.to_numeric(row, errors="coerce")
            values = row.to_numpy(dtype=float)
            if not np.isfinite(values).all():
                raise ValueError("required feature is missing or non-finite")
            features = pd.DataFrame([values], columns=self.feature_names)
            probabilities = self.model.predict_proba(features)
            p_win = float(probabilities[0][1])
            if not np.isfinite(p_win):
                raise ValueError("model returned non-finite probability")
        except Exception as exc:
            self.write_debug_log(
                f"RF_UNAVAILABLE entry=[{entry_dt}] direction=[{direction}] error=[{exc}]")
            return self._record_decision(
                entry_dt, signal_dt, direction, "RF_UNAVAILABLE", "RF_UNAVAILABLE",
                threshold=threshold)

        accepted = p_win >= threshold
        return self._record_decision(
            entry_dt, signal_dt, direction,
            "ACCEPTED" if accepted else "VETOED",
            "P_WIN>=THRESHOLD" if accepted else "P_WIN<THRESHOLD",
            p_win=p_win, threshold=threshold)

    def _simulate_signals(self, sig, dts, pre, buy0, shr0):
        entry_dt = dts[-1]
        signal_dt = dts[-2] if len(dts) > 1 else entry_dt
        for index, timestamp in enumerate(dts):
            for direction in ("BUY", "SHORT"):
                cached = self.rf_decisions.get((pd.Timestamp(timestamp).isoformat(), direction))
                if cached and cached["decision"] == "VETOED" and cached["reason"] == "P_WIN<THRESHOLD":
                    if direction == "BUY":
                        buy0[index] = 0
                    else:
                        shr0[index] = 0

        raw_direction = None
        if str(self._last_engine_event).startswith("BUY"):
            raw_direction = "BUY"
        elif str(self._last_engine_event).startswith("SHORT"):
            raw_direction = "SHORT"
        if raw_direction:
            is_buy = raw_direction == "BUY"
            enabled = buy0[-1] if is_buy else shr0[-1]
            key = (pd.Timestamp(entry_dt).isoformat(), raw_direction)
            if key not in self.rf_decisions:
                same_side_open = ((is_buy and self.position > 0)
                                  or (not is_buy and self.position < 0))
                if same_side_open:
                    self._record_decision(
                        entry_dt, signal_dt, raw_direction,
                        "POSITION_ALREADY_OPEN", "POSITION_ALREADY_OPEN")
                elif not enabled:
                    if self.order_mismatch_blocks_entries:
                        reason = "ORDER_RECONCILIATION_REQUIRED"
                    elif self.data_gap_blocks_entries:
                        reason = "DATA_GAP_BLOCKS_ENTRIES"
                    elif not self.gate_take:
                        reason = "GATE_TAKE"
                    elif self._session_state(entry_dt) != "in_session":
                        reason = "SESSION_CLOSED"
                    else:
                        reason = "POSITION_ALREADY_OPEN"
                    self._record_decision(
                        entry_dt, signal_dt, raw_direction, "VETOED", reason)
                else:
                    decision = self._infer_rf(sig, entry_dt, signal_dt, raw_direction)
                    if decision["decision"] == "VETOED" and decision["reason"] == "P_WIN<THRESHOLD":
                        if is_buy:
                            buy0[-1] = 0
                        else:
                            shr0[-1] = 0

        sig["buySig"] = buy0
        sig["shortSig"] = shr0
        trades, _equity, _in_market = self.simulate_fn(
            sig, self.stn1, self.sln1, w1=self.w1, n1=self.n1, e1=self.e1,
            exit_cost=self.rf_exit_cost, simulate_stop_profit=False)
        return trades

    def stop(self):
        try:
            self.process_signal_log_queue()
        finally:
            super().stop()


def main():
    trader = S4003LiveRFTrade()
    try:
        trader.start_stream()
        mode = "LIVE" if trader.live_trade else "OBSERVE (liveTrade=false - no orders)"
        print(f"S4003 live RF loop running [{mode}]. Ctrl+C to stop.")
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
            trader.process_order_queue()
            if trader._position_reconciliation_required:
                trader._reconcile_position_state()
            trader.process_signal_log_queue()
            trader.maybe_repair_data_gap()
            trader.maybe_flush_db()
    except KeyboardInterrupt:
        pass
    finally:
        trader.stop()


if __name__ == "__main__":
    main()
