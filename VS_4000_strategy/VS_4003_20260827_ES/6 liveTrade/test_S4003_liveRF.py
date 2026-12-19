import csv
import hashlib
import time
from pathlib import Path
from types import SimpleNamespace

import joblib
import numpy as np
import pandas as pd
import pytest
import yaml

from S4003_liveRF import (
    DEBUG_LOG_NAME, DECISION_LOG_FIELDS, DECISION_LOG_NAME, DOTRADE0_LOG_NAME,
    SIGNAL_LOG_NAME, S4003LiveRFTrade)
from S4003_live import SIGNAL_LOG_FIELDS
from S4003_backtest import DailyStopEnhancer, simulate_with_daily_stops
from S4003_strategy import strategyS4003
from test_S4003_live import (
    TradeStub, flat_df, make_config, make_execution_fill, scripted_prepare,
    stop_profit_fixture, take_order)


class DummyModel:
    def __init__(self, probabilities=0.9):
        self.probabilities = ([probabilities] if isinstance(probabilities, (int, float))
                              else list(probabilities))
        self.calls = []
        self.n_jobs = -1

    def predict_proba(self, features):
        self.calls.append(features.copy())
        probability = self.probabilities[min(len(self.calls) - 1,
                                             len(self.probabilities) - 1)]
        return np.array([[1.0 - probability, probability]])


class DummyFeatureEngineer:
    nan_signal = False
    instances = []

    def __init__(self, df):
        self.df = df
        self.features = pd.DataFrame({
            "feature_a": np.arange(len(df), dtype=float),
            "feature_b": df["close"].to_numpy(dtype=float),
        }, index=df.index)
        if self.nan_signal and len(df) > 1:
            self.features.iloc[-2, self.features.columns.get_loc("feature_a")] = np.nan
        self.build_calls = 0
        type(self).instances.append(self)

    def build_all(self):
        self.build_calls += 1
        return self


def make_payload(model=None, **overrides):
    payload = {
        "model": DummyModel() if model is None else model,
        "feature_names": ["feature_a", "feature_b"],
        "threshold_long": 0.6,
        "threshold_short": 0.7,
        "best_params": {
            "w1": 2.0, "n1": 10, "e1": 4.0,
            "stn1": 1, "sln1": "none", "exit_cost": 14.5,
        },
        "symbol": "ES",
        "timeFrame": "1min",
        "trainingStart": "2025-07-01 00:00:00",
        "trainingEnd": "2025-08-01 00:00:00",
        "createdAt": "2025-08-02T00:00:00+00:00",
        "entryPriceMode": "market",
        "featureVersion": "S0001_v2",
    }
    payload.update(overrides)
    return payload


def make_trader(tmp_path, payload=None, *, live_trade=False, prepare=None,
                feature_cls=DummyFeatureEngineer, simulate_fn=None, inject=True):
    DummyFeatureEngineer.instances = []
    DummyFeatureEngineer.nan_signal = False
    cfg = make_config(tmp_path, live_trade=live_trade)
    cfg["rfModelPath"] = str(tmp_path / "active.pkl")
    kwargs = {}
    if simulate_fn is not None:
        kwargs["simulate_fn"] = simulate_fn
    if inject:
        kwargs["model_payload"] = make_payload() if payload is None else payload
    return S4003LiveRFTrade(
        cfg, do_trade_fn=TradeStub(),
        prepare_fn=prepare or scripted_prepare({150: "buy"}),
        feature_engineer_cls=feature_cls, **kwargs)


def read_csv(path):
    with Path(path).open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def empty_simulation(*args, **kwargs):
    return [], None, None


def test_model_loads_parameters_and_separate_log_paths(tmp_path):
    model = DummyModel()
    trader = make_trader(tmp_path, make_payload(model=model))

    assert trader.model is model and model.n_jobs == 1
    assert (trader.w1, trader.n1, trader.e1) == (2.0, 10, 4.0)
    assert (trader.stn1, trader.sln1, trader.rf_exit_cost) == (1, None, 14.5)
    assert len(trader.model_hash) == 64
    assert trader.signal_log_path.endswith(SIGNAL_LOG_NAME)
    assert trader.debug_log_path.endswith(DEBUG_LOG_NAME)
    assert trader.decision_log_path.endswith(DECISION_LOG_NAME)
    log = (tmp_path / DEBUG_LOG_NAME).read_text()
    assert "RF model loaded" in log and "thresholdLong=0.6" in log
    from S4003_live import ibAutotrade
    assert ibAutotrade.LOG_FILE.endswith(DOTRADE0_LOG_NAME)


@pytest.mark.parametrize("change,error", [
    ({"feature_names": []}, "feature_names"),
    ({"threshold_long": 1.1}, "thresholds"),
    ({"featureVersion": "other"}, "featureVersion"),
    ({"entryPriceMode": "limit"}, "entryPriceMode"),
    ({"symbol": "NQ"}, "symbol"),
    ({"trainingStart": "2025-09-01"}, "training window"),
])
def test_invalid_model_is_rejected_before_orders(tmp_path, change, error):
    payload = make_payload(**change)
    with pytest.raises(ValueError, match=error):
        make_trader(tmp_path, payload, live_trade=True)
    assert "orders disabled" in (tmp_path / DEBUG_LOG_NAME).read_text()


def test_missing_model_file_stops_before_ib_connection(tmp_path):
    with pytest.raises(FileNotFoundError):
        make_trader(tmp_path, live_trade=True, inject=False)
    assert "orders disabled" in (tmp_path / DEBUG_LOG_NAME).read_text()


def test_model_loads_from_joblib_and_hashes_active_file(tmp_path):
    path = tmp_path / "active.pkl"
    joblib.dump(make_payload(), path)
    expected = hashlib.sha256(path.read_bytes()).hexdigest()

    trader = make_trader(tmp_path, inject=False)

    assert trader.model_hash == expected
    assert trader.model_metadata["trainingEnd"] == "2025-08-01 00:00:00"


def test_inference_uses_completed_signal_row_and_threshold_equality(tmp_path):
    model = DummyModel(0.6)
    trader = make_trader(tmp_path, make_payload(model=model))
    df = flat_df()

    trader.bars_df = df.iloc[:151].copy()
    action = trader.evaluate_latest_bar()

    assert action["event"] == "BUY"
    assert len(model.calls) == 1
    assert model.calls[0].columns.tolist() == ["feature_a", "feature_b"]
    assert model.calls[0].iloc[0]["feature_a"] == 149.0
    rows = read_csv(tmp_path / DECISION_LOG_NAME)
    assert rows[0]["decision"] == "ACCEPTED"
    assert rows[0]["pWin"] == "0.6" and rows[0]["threshold"] == "0.6"
    assert rows[0]["signalBar"] != rows[0]["entryBar"]


def test_veto_is_persistent_across_rolling_recomputation(tmp_path):
    captured = []

    def simulate(sig, *args, **kwargs):
        captured.append(sig.copy())
        return [], None, None

    model = DummyModel(0.5)
    trader = make_trader(tmp_path, make_payload(model=model), simulate_fn=simulate)
    df = flat_df()
    trader.bars_df = df.iloc[:151].copy()
    trader.evaluate_latest_bar()
    trader.bars_df = df.iloc[:152].copy()
    trader.evaluate_latest_bar()

    assert len(captured) == 2
    assert captured[0]["buySig"].iloc[150] == 0
    assert captured[1]["buySig"].iloc[150] == 0
    assert len(model.calls) == 1
    assert read_csv(tmp_path / DECISION_LOG_NAME)[0]["decision"] == "VETOED"


def test_unavailable_features_fail_open_without_calling_model(tmp_path):
    model = DummyModel(0.1)
    DummyFeatureEngineer.nan_signal = True
    trader = make_trader(tmp_path, make_payload(model=model))
    DummyFeatureEngineer.nan_signal = True
    trader.bars_df = flat_df().iloc[:151].copy()

    action = trader.evaluate_latest_bar()

    assert action["event"] == "BUY"
    assert model.calls == []
    row = read_csv(tmp_path / DECISION_LOG_NAME)[0]
    assert row["decision"] == "RF_UNAVAILABLE" and row["pWin"] == ""
    assert "RF_UNAVAILABLE" in (tmp_path / DEBUG_LOG_NAME).read_text()


def test_short_uses_short_threshold(tmp_path):
    model = DummyModel(0.65)
    trader = make_trader(
        tmp_path, make_payload(model=model),
        prepare=scripted_prepare({150: "short"}), simulate_fn=empty_simulation)
    trader.bars_df = flat_df().iloc[:151].copy()

    trader.evaluate_latest_bar()

    row = read_csv(tmp_path / DECISION_LOG_NAME)[0]
    assert row["direction"] == "SHORT" and row["threshold"] == "0.7"
    assert row["decision"] == "VETOED"


def test_no_eligible_signal_skips_features_and_model(tmp_path):
    model = DummyModel()
    trader = make_trader(tmp_path, make_payload(model=model), prepare=scripted_prepare({}))
    trader.bars_df = flat_df().iloc[:151].copy()

    assert trader.evaluate_latest_bar() is None
    assert model.calls == [] and DummyFeatureEngineer.instances == []
    assert not (tmp_path / DECISION_LOG_NAME).exists()


def test_gate_take_suppression_skips_model_and_is_audited(tmp_path):
    model = DummyModel()
    cfg = make_config(tmp_path, live_trade=False)
    cfg["gateTake"] = False
    cfg["rfModelPath"] = str(tmp_path / "active.pkl")
    trader = S4003LiveRFTrade(
        cfg, model_payload=make_payload(model=model), do_trade_fn=TradeStub(),
        prepare_fn=scripted_prepare({150: "buy"}),
        feature_engineer_cls=DummyFeatureEngineer,
        simulate_fn=empty_simulation)
    trader.bars_df = flat_df().iloc[:151].copy()

    trader.evaluate_latest_bar()

    assert model.calls == []
    row = read_csv(tmp_path / DECISION_LOG_NAME)[0]
    assert row["decision"] == "VETOED" and row["reason"] == "GATE_TAKE"


def test_same_side_open_skips_model_but_opposite_reversal_is_evaluated(tmp_path):
    model = DummyModel(0.9)
    trader = make_trader(
        tmp_path, make_payload(model=model), simulate_fn=empty_simulation)
    trader.position = 1
    trader.bars_df = flat_df().iloc[:151].copy()
    trader.evaluate_latest_bar()
    assert model.calls == []
    assert read_csv(tmp_path / DECISION_LOG_NAME)[0]["reason"] == "POSITION_ALREADY_OPEN"

    trader2 = make_trader(
        tmp_path, make_payload(model=model), simulate_fn=empty_simulation)
    trader2.position = -1
    trader2.bars_df = flat_df().iloc[:151].copy()
    trader2.evaluate_latest_bar()
    assert len(model.calls) == 1


def test_selected_daily_stop_parameters_are_forwarded(tmp_path):
    calls = []

    def simulate(sig, stn1, sln1, **kwargs):
        calls.append((stn1, sln1, kwargs))
        return [], None, None

    trader = make_trader(tmp_path, simulate_fn=simulate)
    trader.bars_df = flat_df().iloc[:151].copy()
    trader.evaluate_latest_bar()

    stn1, sln1, kwargs = calls[0]
    assert (stn1, sln1) == (1, None)
    assert kwargs == {
        "w1": 2.0, "n1": 10, "e1": 4.0, "exit_cost": 14.5,
        "simulate_stop_profit": False}


def test_daily_stop_uses_exit_date_not_entry_date():
    idx = pd.DatetimeIndex([
        "2025-08-01 09:00", "2025-08-01 09:01", "2025-08-01 09:02",
        "2025-08-04 09:00", "2025-08-04 09:01",
    ])
    sig = pd.DataFrame({
        "Open": [100.0, 105.0, 100.0, 100.0, 105.0],
        "High": [100.5, 106.0, 100.5, 100.5, 106.0],
        "Low": [99.5, 104.0, 99.5, 99.5, 104.0],
        "Close": [100.0, 105.0, 100.0, 100.0, 105.0],
        "buySig": [1, 0, 1, 1, 0], "shortSig": 0,
        "atr14": 2.0, "max3BarAtr14_1": 3.0,
    }, index=idx)
    old_mode = strategyS4003.entry_price_mode
    try:
        strategyS4003.entry_price_mode = "market"
        trades, _, _ = simulate_with_daily_stops(sig, stn1=0, sln1=None, n1=10)
    finally:
        strategyS4003.entry_price_mode = old_mode

    assert len(trades) == 2
    assert trades[0]["entry_dt"] == idx[0]
    assert trades[1]["entry_dt"] == idx[3]


def test_config_reload_keeps_model_parameters_and_updates_only_gate_and_debug(tmp_path):
    model = DummyModel()
    trader = make_trader(tmp_path, make_payload(model=model))
    cfg_path = tmp_path / "reload.yaml"
    cfg_path.write_text(yaml.safe_dump({"Live Trade": {
        "w1": 2.5, "n1": 25, "gateTake": False, "isDebug": True,
    }}), encoding="utf-8")

    trader.maybe_reload_config(now=pd.Timestamp("2025-08-01 10:15"), config_path=cfg_path)

    assert (trader.w1, trader.n1) == (2.0, 10)
    assert trader.gate_take is False and trader.is_debug is True
    assert trader.model is model


def test_signal_log_is_queued_until_main_loop_drain(tmp_path):
    class QuoteIB:
        def __init__(self):
            self.calls = []
            self.cancel_calls = []

        def trades(self):
            return []

        def reqMktData(self, contract, *args):
            self.calls.append(contract)
            return SimpleNamespace(bid=100.0, ask=100.25)

        def cancelMktData(self, contract):
            self.cancel_calls.append(contract)

    trader = make_trader(tmp_path, live_trade=True)
    trader.ib = QuoteIB()
    trader.contract = SimpleNamespace(symbol="ES")

    take_order(trader)
    assert trader.ib.calls == []
    assert not (tmp_path / SIGNAL_LOG_NAME).exists()

    assert trader.process_signal_log_queue() == 1
    rows = read_csv(tmp_path / SIGNAL_LOG_NAME)
    assert len(rows[0]) == 17
    assert rows[0]["programName"] == "S4003_liveRF.py"
    assert rows[0]["bidPrice"] == "100.0" and rows[0]["askPrice"] == "100.25"
    assert len(trader.ib.calls) == len(trader.ib.cancel_calls) == 1


def test_rf_child_fill_parent_id_and_legacy_header_rotation(tmp_path):
    legacy_fields = SIGNAL_LOG_FIELDS[:-1]
    legacy_content = (",".join(legacy_fields) + "\n"
                      + ",".join(["old"] * len(legacy_fields)) + "\n")
    signal_path = tmp_path / SIGNAL_LOG_NAME
    signal_path.write_text(legacy_content, encoding="utf-8")
    trader = make_trader(tmp_path, live_trade=False)
    trader.save_execution_fn = lambda record, **kwargs: 1
    trader.ib = SimpleNamespace(
        reqMktData=lambda *args: SimpleNamespace(bid=100.0, ask=100.25),
        cancelMktData=lambda contract: None)
    trader.submitted_order_ids.add(304)
    trade, fill = make_execution_fill(
        order_id=304, parent_id=302, action="BUY", side="BOT", order_type="LMT")

    trader.on_exec_details(trade, fill)
    trader.process_signal_log_queue()

    rotated = list(tmp_path.glob("S4003_liveRF_signals_legacy_*.log"))
    assert len(rotated) == 1 and rotated[0].read_text() == legacy_content
    rows = read_csv(signal_path)
    assert len(rows) == 1 and len(rows[0]) == 17
    assert rows[0]["programName"] == "S4003_liveRF.py"
    assert rows[0]["orderId"] == "304" and rows[0]["parentOrderId"] == "302"


def test_real_feature_inference_fits_one_minute_budget(tmp_path):
    model = DummyModel(0.9)
    payload = make_payload(model=model, feature_names=["ret_1m", "slope_10"])
    trader = make_trader(
        tmp_path, payload, feature_cls=None,
        prepare=scripted_prepare({2999: "buy"}))
    trader.bars_df = flat_df(n=3000, start="2025-08-04 09:30")

    started = time.perf_counter()
    trader.evaluate_latest_bar()
    elapsed = time.perf_counter() - started

    assert elapsed < 60.0
    assert len(model.calls) == 1
    assert model.calls[0].columns.tolist() == ["ret_1m", "slope_10"]


def test_backtest_model_payload_contains_live_metadata(tmp_path):
    enhancer = DailyStopEnhancer(write_trio=False, out_dir=str(tmp_path))
    enhancer.best_params = {
        "w1": 2.0, "n1": 10, "e1": 4.0, "stn1": "none", "sln1": "none",
        "thr_long": 0.6, "thr_short": 0.7,
    }
    enhancer.stats_ref = enhancer.stats_base = enhancer.stats_enh = {}
    enhancer._target_report = lambda: []
    enhancer.df = pd.DataFrame(index=pd.date_range("2025-07-01", periods=2, freq="D"))
    enhancer.X = pd.DataFrame({"feature_a": [1.0]})
    enhancer.y = np.array([1])
    enhancer.meta = pd.DataFrame({"entry_bar": [1]})
    enhancer.p_oos = np.array([0.9])
    enhancer.fold_report = []
    enhancer.purge_gap = 10
    enhancer.veto_stats = {"predicted": 1, "kept": 1, "vetoed": 0}
    enhancer.final_model = DummyModel()
    enhancer.importance = pd.DataFrame({"feature": ["feature_a"], "importance": [1.0]})
    enhancer.phase_a_results = pd.DataFrame()
    enhancer.search_results = pd.DataFrame()
    enhancer.strategy_cfg = {"timeFrame": "1min"}
    old_mode = strategyS4003.entry_price_mode
    try:
        strategyS4003.entry_price_mode = "limit"
        enhancer.write_outputs()
    finally:
        strategyS4003.entry_price_mode = old_mode

    payload = joblib.load(tmp_path / "S4003_4_randomforest_model.pkl")
    assert payload["symbol"] == "ES" and payload["timeFrame"] == "1min"
    assert payload["trainingStart"].startswith("2025-07-01")
    assert payload["trainingEnd"].startswith("2025-07-02")
    assert payload["entryPriceMode"] == "limit"
    assert payload["featureVersion"] == "S0001_v2"
    assert "createdAt" in payload
    results = (tmp_path / "S4003_4_randomforest_results.csv").read_text()
    assert "featureVersion" in results and "entryPriceMode" in results


def test_frozen_model_replay_matches_independent_reference(tmp_path):
    probabilities = [0.6, 0.7, 0.5]
    directions = ["BUY", "SHORT", "BUY"]
    expected = [
        "ACCEPTED" if p >= (0.6 if side == "BUY" else 0.7) else "VETOED"
        for side, p in zip(directions, probabilities)]
    captured = []

    def simulate(sig, *args, **kwargs):
        captured.append(sig.copy())
        return [], None, None

    model = DummyModel(probabilities)
    trader = make_trader(
        tmp_path, make_payload(model=model),
        prepare=scripted_prepare({150: "buy", 152: "short", 154: "buy"}),
        simulate_fn=simulate)
    df = flat_df()
    for upto in (150, 152, 154):
        trader.bars_df = df.iloc[:upto + 1].copy()
        trader.evaluate_latest_bar()

    rows = read_csv(tmp_path / DECISION_LOG_NAME)
    assert [row["decision"] for row in rows] == expected
    assert captured[0]["buySig"].iloc[-1] == 1
    assert captured[1]["shortSig"].iloc[-1] == 1
    assert captured[2]["buySig"].iloc[-1] == 0
    assert len(model.calls) == len(expected)


def test_quote_polling_is_not_nested_inside_ib_callback(tmp_path):
    class CallbackAwareIB:
        def __init__(self):
            self.in_callback = True
            self.ticker = SimpleNamespace(bid=float("nan"), ask=float("nan"))
            self.req_calls = 0
            self.sleep_calls = 0

        def trades(self):
            return []

        def reqMktData(self, contract, *args):
            assert not self.in_callback, "reqMktData ran inside callback"
            self.req_calls += 1
            return self.ticker

        def cancelMktData(self, contract):
            pass

        def sleep(self, seconds):
            assert not self.in_callback, "nested IB.sleep inside callback"
            self.sleep_calls += 1
            self.ticker.bid = 100.0
            self.ticker.ask = 100.25

    trader = make_trader(tmp_path, live_trade=True)
    trader.ib = CallbackAwareIB()
    trader.contract = SimpleNamespace(symbol="ES")

    take_order(trader)
    assert trader.ib.req_calls == 0
    trader.ib.in_callback = False
    trader.process_signal_log_queue()

    assert trader.ib.req_calls == 1 and trader.ib.sleep_calls == 1
    row = read_csv(tmp_path / SIGNAL_LOG_NAME)[0]
    assert row["bidPrice"] == "100.0" and row["askPrice"] == "100.25"


def retry_rf_trader(tmp_path, ib, sleeps):
    from test_S4003_live import make_config as base_make_config

    cfg = base_make_config(tmp_path, live_trade=False)
    cfg["rfModelPath"] = str(tmp_path / "active.pkl")
    trader = S4003LiveRFTrade(
        cfg, model_payload=make_payload(), do_trade_fn=TradeStub(),
        prepare_fn=scripted_prepare({}), feature_engineer_cls=DummyFeatureEngineer,
        simulate_fn=empty_simulation, ib_factory=lambda: ib,
        sleep_fn=sleeps.append)
    trader.bars_df = flat_df(n=1, start="2025-08-01 08:59")
    trader.build_contract = lambda ib: SimpleNamespace(localSymbol="ESH7")
    trader.log_contract_identity = lambda: None
    backfill_calls = []
    trader.backfill_gap_from_ib = lambda: backfill_calls.append(1) or 0
    trader._repair_reconnect_history = lambda now=None: True
    return trader, backfill_calls


def test_live_rf_inherits_extended_retry_and_succeeds_on_seventh_attempt(tmp_path):
    from test_S4003_live import ConnectionIBStub, stream_bars

    sleeps = []
    failures = [ConnectionError("IB unavailable") for _ in range(6)]
    ib = ConnectionIBStub(
        failures + [True], [stream_bars(1, "2025-08-01 09:00")])
    trader, _ = retry_rf_trader(tmp_path, ib, sleeps)

    trader.start_stream()

    assert ib.connect_calls == 7
    assert sleeps == [5, 5, 60, 60, 60, 300]
    assert trader.live_bars.reqId == 1
    assert "startup connection/stream succeeded on attempt 7/14" in (
        tmp_path / DEBUG_LOG_NAME).read_text()


def test_live_rf_inherits_fourteen_attempt_exhaustion(tmp_path):
    from test_S4003_live import ConnectionIBStub

    sleeps = []
    ib = ConnectionIBStub(
        [ConnectionError("IB unavailable") for _ in range(14)], [])
    trader, _ = retry_rf_trader(tmp_path, ib, sleeps)
    trader.position = 1

    with pytest.raises(ConnectionError, match="after 14 attempts"):
        trader.start_stream()

    assert ib.connect_calls == 14
    assert sleeps == [5, 5, 60, 60, 60] + [300] * 8
    log = (tmp_path / DEBUG_LOG_NAME).read_text()
    assert "attempt 14/14 failed" in log
    assert "before IB attempt 15" not in log
    assert "flatten manually" in log


def test_data_gap_skips_rf_inference_and_is_audited(tmp_path):
    model = DummyModel()
    trader = make_trader(
        tmp_path, make_payload(model=model), simulate_fn=empty_simulation)
    trader.data_gap_blocks_entries = True
    trader._data_gap_entry_block_ts = pd.Timestamp("2025-08-01 11:30")
    trader.bars_df = flat_df().iloc[:151].copy()

    trader.evaluate_latest_bar()

    assert model.calls == []
    row = read_csv(tmp_path / DECISION_LOG_NAME)[0]
    assert row["decision"] == "VETOED"
    assert row["reason"] == "DATA_GAP_BLOCKS_ENTRIES"


def test_reconnect_repair_preserves_rf_veto_and_never_reinfers(tmp_path):
    from test_S4003_live import _gap_fetch_result

    def fetch_stub(conn1, symbolName, startDate, startTime, **kw):
        start = pd.Timestamp(f"{startDate} {startTime[:2]}:{startTime[2:]}")
        return _gap_fetch_result(symbolName, start, 4)

    captured = []

    def simulate(sig, *args, **kwargs):
        captured.append(sig.copy())
        return [], None, None

    model = DummyModel()
    cfg = make_config(tmp_path, live_trade=False)
    cfg["rfModelPath"] = str(tmp_path / "active.pkl")
    trader = S4003LiveRFTrade(
        cfg, model_payload=make_payload(model=model), do_trade_fn=TradeStub(),
        prepare_fn=scripted_prepare({78: "short"}),
        feature_engineer_cls=DummyFeatureEngineer, simulate_fn=simulate,
        fetch_history_fn=fetch_stub, save_df_fn=lambda df, **kw: None)
    complete = flat_df(n=80, start="2025-08-01 09:00")
    trader.bars_df = complete.drop(index=pd.date_range(
        "2025-08-01 10:16", "2025-08-01 10:19", freq="min"))
    trader.ib = object()
    trader._outage_last_bar_ts = pd.Timestamp("2025-08-01 10:15")
    trader._record_decision(
        pd.Timestamp("2025-08-01 10:18"), pd.Timestamp("2025-08-01 10:17"),
        "SHORT", "VETOED", "P_WIN<THRESHOLD", p_win=0.1, threshold=0.425)

    assert trader._repair_reconnect_history(
        now=pd.Timestamp("2025-08-01 10:20:30")) is True
    trader.MIN_BARS = 1
    trader.evaluate_latest_bar()

    assert captured[0]["shortSig"].iloc[78] == 0
    assert model.calls == []
    assert len(read_csv(tmp_path / DECISION_LOG_NAME)) == 1


def test_rf_bar_callback_queues_model_snapshot_for_main_loop(tmp_path):
    from test_S4003_live import QueueIBStub, QueueOrderStub

    ib = QueueIBStub()
    stub = QueueOrderStub(ib)
    cfg = make_config(tmp_path, live_trade=True)
    cfg["rfModelPath"] = str(tmp_path / "active.pkl")
    trader = S4003LiveRFTrade(
        cfg, model_payload=make_payload(), do_trade_fn=stub,
        prepare_fn=scripted_prepare({150: "buy"}),
        feature_engineer_cls=DummyFeatureEngineer)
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

    assert stub.calls == [] and len(trader._order_queue) == 1
    request = trader._order_queue[0]
    assert request.model_hash == trader.model_hash
    assert dict(request.model_parameters) == {
        "w1": 2.0, "n1": 10, "e1": 4.0, "stn1": 1, "sln1": None}
    assert request.arguments()["limitPrice"] == 100.0

    ib.in_callback = False
    trader.process_order_queue()
    assert len(stub.calls) == 1
    trader.process_signal_log_queue()
    rows = read_csv(tmp_path / SIGNAL_LOG_NAME)
    assert len(rows) == 1 and rows[0]["programName"] == "S4003_liveRF.py"


@pytest.mark.parametrize(("side", "reason"), [
    ("buy", "stop"), ("buy", "profit"),
    ("short", "stop"), ("short", "profit")])
def test_live_daily_stop_simulation_ignores_stop_profit_and_preserves_nbar(side, reason):
    O, H, L, C, buy, shr, dts = stop_profit_fixture(side, reason)
    sig = pd.DataFrame({
        "Open": O, "High": H, "Low": L, "Close": C,
        "buySig": buy, "shortSig": shr,
        "atr14": [2.0] * 3, "max3BarAtr14_1": [3.0] * 3,
    }, index=dts)
    old_mode = strategyS4003.entry_price_mode
    strategyS4003.entry_price_mode = "market"
    try:
        research, _, _ = simulate_with_daily_stops(
            sig, w1=1.5, n1=2, e1=4.0, exit_cost=14.5,
            simulate_stop_profit=True)
        live, _, _ = simulate_with_daily_stops(
            sig, w1=1.5, n1=2, e1=4.0, exit_cost=14.5,
            simulate_stop_profit=False)
    finally:
        strategyS4003.entry_price_mode = old_mode

    assert research[0]["reason"] == reason and research[0]["exit_bar"] == 1
    assert live[0]["reason"] == "nbar" and live[0]["exit_bar"] == 2
