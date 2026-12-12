"""Offline tests for futuAutotrade; no OpenD, quote, or order network calls."""

import math
import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import futuAutotrade as fa


CAPS = {
    "market": True, "normal": True, "stop": True,
    "stop_limit": True, "day": True, "gtc": True,
}


class FakeClock:
    def __init__(self):
        self.value = 1000.0

    def monotonic(self):
        return self.value

    def sleep(self, seconds):
        self.value += seconds


class FakeTradeContext:
    def __init__(self, accounts=None):
        self.accounts = accounts if accounts is not None else [account_row()]
        self.positions = []
        self.orders = []
        self.place_calls = []
        self.modify_calls = []
        self.close_calls = 0
        self.owner = None
        self.callback_fill_qty = None
        self.auto_flat_exits = True
        self.place_exception = None
        self.next_order_id = 1000

    def get_acc_list(self):
        return 0, pd.DataFrame(self.accounts)

    def unlock_trade(self, password):
        self.unlocked_with = password
        return 0, None

    def close(self):
        self.close_calls += 1

    def position_list_query(self, **kwargs):
        return 0, pd.DataFrame(self.positions)

    def order_list_query(self, **kwargs):
        return 0, pd.DataFrame(self.orders)

    def place_order(self, **kwargs):
        self.place_calls.append(kwargs)
        if self.place_exception is not None:
            exception = self.place_exception
            self.place_exception = None
            raise exception
        self.next_order_id += 1
        row = dict(kwargs)
        row.update({
            "order_id": str(self.next_order_id),
            "order_status": "SUBMITTED",
            "dealt_qty": 0.0,
            "dealt_avg_price": 0.0,
        })
        self.orders.append(row)
        role = kwargs["remark"].split(":")[-1]
        if role == "EXIT" and self.auto_flat_exits:
            self.positions = []
        if self.callback_fill_qty is not None and role == "PARENT":
            dealt = self.callback_fill_qty
            self.callback_fill_qty = None
            row["dealt_qty"] = float(dealt)
            row["order_status"] = (
                "FILLED_ALL" if dealt == kwargs["qty"] else "FILLED_PART")
            if self.owner is not None:
                self.owner.enqueue_order_event(dict(row))
        return 0, pd.DataFrame([row])

    def modify_order(self, operation, order_id, qty, price, **kwargs):
        self.modify_calls.append((operation, order_id, qty, price, kwargs))
        row = self.order(order_id)
        if operation == "CANCEL":
            row["order_status"] = (
                "CANCELLED_PART" if row.get("dealt_qty", 0) else "CANCELLED_ALL")
        elif operation == "NORMAL":
            row["qty"] = float(qty)
            row["price"] = float(price)
            if "aux_price" in kwargs:
                row["aux_price"] = kwargs["aux_price"]
        return 0, pd.DataFrame([{"order_id": order_id}])

    def order(self, order_id):
        return next(row for row in self.orders if row["order_id"] == str(order_id))

    def emit(self, order_id, dealt, status):
        row = self.order(order_id)
        row["dealt_qty"] = float(dealt)
        row["order_status"] = status
        self.owner.enqueue_order_event(dict(row))


def account_row(acc_id=10001, env="SIMULATE", market="US"):
    return {
        "acc_id": acc_id,
        "trd_env": env,
        "sim_acc_type": "FUTURES" if env == "SIMULATE" else "N/A",
        "acc_status": "ACTIVE",
        "security_firm": "FUTUSECURITIES" if env == "REAL" else "N/A",
        "trdmarket_auth": [f"FUTURES_SIMULATE_{market}" if env == "SIMULATE" else "FUTURES"],
    }


def position(side, qty, position_id=77):
    return {
        "code": "US.ES2612", "qty": float(qty), "can_sell_qty": float(qty),
        "position_side": side, "position_id": position_id,
    }


def make_at(tmp_path, ctx=None, **overrides):
    clock = FakeClock()
    context = ctx or FakeTradeContext()
    factory_calls = []

    def factory(**kwargs):
        factory_calls.append(kwargs)
        return context

    options = dict(
        symbol_type=1, output_folder=str(tmp_path), context_factory=factory,
        clock=clock.monotonic, sleep_fn=clock.sleep, supervised=True,
        capabilities=CAPS, cancel_timeout_sec=0.2,
    )
    options.update(overrides)
    trader = fa.AutoTrade(**options)
    assert trader.ensure_connected()
    context.owner = trader
    return trader, context, clock, factory_calls


def call(trader, **flags):
    params = dict(buy=0, sell=0, short=0, cover=0)
    params.update(flags)
    return fa.doTrade0(
        trader, "US.ES2612", limit_price=6000.0, stop_loss_price=5950.0,
        profit_take_price=6050.0, num_contracts=1,
        ib_controller_tick_size=2500, is_intra_day=True, is_mkt_order=True,
        max_num_tick_size4_buy_short_slippage=4,
        max_num_tick_size4_stp_lmt_order_slippage=4,
        symbol_type=1, orderTimeoutSec=300, **params)


def test_construction_is_lazy_and_real_requires_double_opt_in(tmp_path):
    calls = []

    def factory(**kwargs):
        calls.append(kwargs)
        return FakeTradeContext()

    trader = fa.AutoTrade(context_factory=factory, output_folder=tmp_path)
    assert calls == [] and trader.trd_env == "SIMULATE"
    real = fa.AutoTrade(
        context_factory=factory, output_folder=tmp_path, trd_env="REAL")
    assert not real.ensure_connected()
    assert calls == []
    assert "enable_real_trading=True" in real.last_error


def test_missing_sdk_is_actionable_only_when_connecting(tmp_path, monkeypatch):
    monkeypatch.setattr(fa, "ft", None)
    trader = fa.AutoTrade(output_folder=tmp_path)
    assert not trader.ensure_connected()
    assert "futu-api is required" in trader.last_error


def test_context_types_and_wrong_context_rejected(tmp_path):
    trader, ctx, _, calls = make_at(tmp_path)
    assert calls[0]["symbol_type"] == 1
    assert fa.doTrade0(
        trader, "US.ES2612", 1, 0, 0, 0, 6000, 5950, 6050, 1,
        2500, True, True, 4, 4, 2) == 0
    assert ctx.place_calls == []


def test_account_selection_masking_and_ambiguity(tmp_path):
    ctx = FakeTradeContext()
    trader, _, _, _ = make_at(tmp_path, ctx=ctx)
    assert trader.acc_id == 10001
    assert trader.mask_account(trader.acc_id) == "********0001"
    ctx.accounts.append(account_row(acc_id=10002))
    ambiguous = fa.AutoTrade(
        output_folder=tmp_path / "ambiguous",
        context_factory=lambda **kwargs: ctx)
    assert not ambiguous.ensure_connected()
    assert "ambiguous" in ambiguous.last_error


def test_real_unlock_secret_is_not_logged(tmp_path):
    ctx = FakeTradeContext([account_row(env="REAL")])
    secret = "very-secret-value"
    trader, _, _, _ = make_at(
        tmp_path, ctx=ctx, trd_env="REAL", enable_real_trading=True,
        unlock_password=secret)
    assert ctx.unlocked_with == secret
    trader.write_line(f"password={secret}; account={trader.acc_id}")
    content = (tmp_path / "FutuTrade111.log").read_text()
    assert secret not in content and str(trader.acc_id) not in content


def test_rounding_matches_ib_quirks():
    nearest = fa.AutoTrade.get_nearest_round_to_price
    assert nearest(256.45, 0.25, 1) == pytest.approx(256.50)
    assert nearest(256.55, 0.25, 1) == pytest.approx(256.50)
    assert nearest(256.55, 0.25, 2) == pytest.approx(256.75)
    assert nearest(256.45, 0.25, 3) == pytest.approx(256.25)


def test_no_quote_api_and_nonfinite_rt_data(tmp_path):
    trader, ctx, _, _ = make_at(tmp_path)
    values = trader.get_rt_data("US.ES2612")
    assert all(math.isnan(value) for value in values.values())
    assert not hasattr(ctx, "get_market_snapshot")
    assert not hasattr(ctx, "get_future_info")


def test_ambiguous_position_blocks_action(tmp_path):
    trader, ctx, _, _ = make_at(tmp_path)
    ctx.positions = [position("LONG", 1, 1), position("SHORT", 1, 2)]
    assert call(trader, sell=1) == 0
    assert ctx.place_calls == []


def test_cancel_uses_exact_code_and_adapter_orders_only(tmp_path):
    trader, ctx, _, _ = make_at(tmp_path)
    ctx.orders = [
        {"code": "US.ES2612", "order_id": "1", "remark": "FUTU:G1:PARENT",
         "order_status": "SUBMITTED", "dealt_qty": 0},
        {"code": "US.ES2612", "order_id": "2", "remark": "OTHER",
         "order_status": "SUBMITTED", "dealt_qty": 0},
        {"code": "US.ES2612X", "order_id": "3", "remark": "FUTU:G2:PARENT",
         "order_status": "SUBMITTED", "dealt_qty": 0},
    ]
    assert trader.cancel_pending_order("US.ES2612")
    assert [call[1] for call in ctx.modify_calls] == ["1"]
    assert ctx.order("1")["order_status"] == "CANCELLED_ALL"
    assert not hasattr(ctx, "cancel_all_order")


def test_low_level_order_acceptance_is_not_fill_and_unknown_not_retried(tmp_path):
    trader, ctx, _, _ = make_at(tmp_path)
    result = trader._submit_order(
        code="US.ES2612", side="BUY", order_type="NORMAL", qty=1,
        price=6000, time_in_force="DAY", role="EXIT")
    assert result.accepted and result.order_id == "1001"
    assert ctx.orders[0]["dealt_qty"] == 0
    ctx.place_exception = TimeoutError("network timeout")
    result = trader._submit_order(
        code="US.ES2612", side="BUY", order_type="NORMAL", qty=1,
        price=6000, time_in_force="DAY", role="EXIT")
    assert result.unknown and not result.accepted
    assert len(ctx.place_calls) == 2
    assert trader.reconciliation_required


def test_buy_callback_before_response_creates_partial_protection_once(tmp_path):
    trader, ctx, _, _ = make_at(tmp_path)
    ctx.callback_fill_qty = 1
    assert call(trader, buy=1) == 1
    assert len(ctx.place_calls) == 1
    parent_id = ctx.place_calls[0]["remark"].split(":")[1]
    ctx.positions = [position("LONG", 1)]
    trader.process_callbacks()
    group = next(iter(trader.order_groups.values()))
    assert group.group_id == parent_id
    assert [call["remark"].split(":")[-1] for call in ctx.place_calls] == [
        "PARENT", "STOP", "PROFIT"]
    stop, profit = ctx.place_calls[1:]
    assert stop["order_type"] == "STOP_LIMIT"
    assert stop["aux_price"] == pytest.approx(5950)
    assert stop["price"] == pytest.approx(5949)
    assert stop["time_in_force"] == "GTC" and profit["time_in_force"] == "GTC"
    assert stop["qty"] == profit["qty"] == 1
    assert "expire_time" not in ctx.place_calls[0]
    ctx.emit(group.parent_order_id, 1, "FILLED_ALL")
    trader.process_callbacks()
    assert len(ctx.place_calls) == 3


def test_larger_later_fill_modifies_protection_quantity(tmp_path):
    trader, ctx, _, _ = make_at(tmp_path)
    ctx.callback_fill_qty = 1
    assert fa.doTrade0(
        trader, "US.ES2612", 1, 0, 0, 0, 6000, 5950, 6050, 2,
        2500, True, True, 4, 4, 1) == 1
    ctx.positions = [position("LONG", 1)]
    trader.process_callbacks()
    group = next(iter(trader.order_groups.values()))
    ctx.positions = [position("LONG", 2)]
    ctx.emit(group.parent_order_id, 2, "FILLED_ALL")
    trader.process_callbacks()
    assert len(ctx.place_calls) == 3
    assert ctx.order(group.stop_order_id)["qty"] == 2
    assert ctx.order(group.profit_order_id)["qty"] == 2
    assert group.state == "PROTECTED_WORKING"


def test_protection_rejection_blocks_future_entries(tmp_path):
    trader, ctx, _, _ = make_at(tmp_path)
    original = ctx.place_order

    def reject_stop(**kwargs):
        if kwargs["remark"].endswith(":STOP"):
            return 1, "protective order rejected"
        return original(**kwargs)

    ctx.place_order = reject_stop
    ctx.callback_fill_qty = 1
    assert call(trader, buy=1) == 1
    ctx.positions = [position("LONG", 1)]
    trader.process_callbacks()
    assert trader.reconciliation_required
    assert call(trader, buy=1) == 0


def test_oco_cancels_sibling_and_reconciles_flat(tmp_path):
    trader, ctx, _, _ = make_at(tmp_path)
    ctx.callback_fill_qty = 1
    assert call(trader, buy=1) == 1
    ctx.positions = [position("LONG", 1)]
    trader.process_callbacks()
    group = next(iter(trader.order_groups.values()))
    ctx.positions = []
    ctx.emit(group.stop_order_id, 1, "FILLED_ALL")
    trader.process_callbacks()
    assert ctx.order(group.profit_order_id)["order_status"] == "CANCELLED_ALL"
    assert not group.active and group.state == "FLAT_RECONCILED"


def test_zero_fill_parent_timeout_cancels_and_closes_group(tmp_path):
    trader, ctx, clock, _ = make_at(tmp_path)
    assert call(trader, buy=1) == 1
    group = next(iter(trader.order_groups.values()))
    clock.sleep(301)
    assert trader.process_order_timeouts() == 1
    assert ctx.order(group.parent_order_id)["order_status"] == "CANCELLED_ALL"
    assert not group.active


def test_partial_fill_timeout_preserves_protection(tmp_path):
    trader, ctx, clock, _ = make_at(tmp_path)
    ctx.callback_fill_qty = 1
    assert fa.doTrade0(
        trader, "US.ES2612", 1, 0, 0, 0, 6000, 5950, 6050, 2,
        2500, True, True, 4, 4, 1) == 1
    ctx.positions = [position("LONG", 1)]
    trader.process_callbacks()
    group = next(iter(trader.order_groups.values()))
    stop_id = group.stop_order_id
    clock.sleep(301)
    trader.process_order_timeouts()
    assert ctx.order(group.parent_order_id)["order_status"] == "CANCELLED_PART"
    assert group.stop_order_id == stop_id and group.active
    assert len([c for c in ctx.place_calls if c["remark"].endswith(":STOP")]) == 1


def test_restart_rebuilds_group_without_duplicate_protection(tmp_path):
    trader, ctx, clock, _ = make_at(tmp_path)
    ctx.callback_fill_qty = 1
    assert call(trader, buy=1) == 1
    ctx.positions = [position("LONG", 1)]
    trader.process_callbacks()
    before = len(ctx.place_calls)
    restarted, _, _, _ = make_at(
        tmp_path, ctx=ctx, clock=clock.monotonic, sleep_fn=clock.sleep)
    restarted.sync_from_broker("US.ES2612")
    assert len(restarted.order_groups) == 1
    group = next(iter(restarted.order_groups.values()))
    assert group.state == "PROTECTED_WORKING"
    assert len(ctx.place_calls) == before


def test_plain_sell_and_cover_use_day_and_full_quantity(tmp_path):
    trader, ctx, _, _ = make_at(tmp_path)
    ctx.positions = [position("LONG", 2)]
    assert call(trader, sell=1) == 1
    assert ctx.place_calls[-1]["order_type"] == "MARKET"
    assert ctx.place_calls[-1]["qty"] == 2
    assert ctx.place_calls[-1]["time_in_force"] == "DAY"
    assert ctx.place_calls[-1]["position_id"] == 77
    ctx.positions = [position("SHORT", 3)]
    assert call(trader, cover=1) == 1
    assert ctx.place_calls[-1]["trd_side"] == "BUY"
    assert ctx.place_calls[-1]["qty"] == 3


def test_limit_buy_and_short_price_mapping(tmp_path):
    trader, ctx, _, _ = make_at(tmp_path)
    assert fa.doTrade0(
        trader, "US.ES2612", 1, 0, 0, 0, 6000, 5950, 6050, 1,
        2500, True, False, 4, 4, 1) == 1
    parent = ctx.place_calls[-1]
    assert parent["order_type"] == "NORMAL"
    assert parent["price"] == pytest.approx(6001)
    ctx.positions = []
    trader.order_groups.clear()
    assert fa.doTrade0(
        trader, "US.ES2612", 0, 0, 1, 0, 6000, 6050, 5950, 1,
        2500, True, False, 4, 4, 1) == 1
    parent = ctx.place_calls[-1]
    assert parent["trd_side"] == "SELL" and parent["price"] == pytest.approx(5999)


def test_invalid_signals_stops_and_paper_capabilities_do_not_submit(tmp_path):
    trader, ctx, _, _ = make_at(tmp_path)
    assert call(trader, buy=1, sell=1) == 0
    assert fa.doTrade0(
        trader, "US.ES2612", 1, 0, 0, 0, 6000, 6000, 6050, 1,
        2500, True, False, 4, 4, 1) == 0
    paper, paper_ctx, _, _ = make_at(
        tmp_path / "paper", capabilities=None, supervised=True)
    paper.capabilities = {
        "market": True, "normal": True, "stop": False,
        "stop_limit": False, "day": True, "gtc": False,
    }
    assert call(paper, buy=1) == 0
    assert paper_ctx.place_calls == []
    assert ctx.place_calls == []


def test_buy_reversal_has_independent_exit_and_entry(tmp_path):
    trader, ctx, _, _ = make_at(tmp_path)
    ctx.positions = [position("SHORT", 1)]
    assert call(trader, buy=1, cover=1) == 1
    roles = [call["remark"].split(":")[-1] for call in ctx.place_calls]
    assert roles == ["EXIT", "PARENT"]
    assert ctx.place_calls[0]["qty"] == 1
    assert ctx.place_calls[1]["qty"] == 1
    assert ctx.place_calls[0]["time_in_force"] == "DAY"


def test_short_reversal_has_independent_exit_and_entry(tmp_path):
    trader, ctx, _, _ = make_at(tmp_path)
    ctx.positions = [position("LONG", 1)]
    assert call(trader, short=1, sell=1) == 1
    roles = [call["remark"].split(":")[-1] for call in ctx.place_calls]
    assert roles == ["EXIT", "PARENT"]
    assert ctx.place_calls[0]["trd_side"] == "SELL"
    assert ctx.place_calls[1]["trd_side"] == "SELL"


def test_reversal_entry_blocked_when_exit_does_not_flatten(tmp_path):
    trader, ctx, _, _ = make_at(tmp_path)
    ctx.auto_flat_exits = False
    ctx.positions = [position("SHORT", 1)]
    assert call(trader, buy=1, cover=1) == 1
    assert len(ctx.place_calls) == 1
    assert trader.reconciliation_required


def test_closeable_quantity_mismatch_blocks_exit(tmp_path):
    trader, ctx, _, _ = make_at(tmp_path)
    row = position("LONG", 2)
    row["can_sell_qty"] = 1
    ctx.positions = [row]
    assert call(trader, sell=1) == 0
    assert ctx.place_calls == []


def test_callbacks_only_queue_until_main_loop(tmp_path):
    trader, ctx, _, _ = make_at(tmp_path)
    ctx.callback_fill_qty = 1
    assert call(trader, buy=1) == 1
    assert len(ctx.place_calls) == 1
    assert trader.process_callbacks() == 1
    assert len(ctx.place_calls) == 3


def test_supervision_required_for_entry(tmp_path):
    trader, ctx, _, _ = make_at(tmp_path, supervised=False)
    assert call(trader, buy=1) == 0
    assert ctx.place_calls == []


def test_wrapper_forwards_symbol_type(monkeypatch):
    calls = []

    def fake(*args, **kwargs):
        calls.append((args, kwargs))
        return 1

    monkeypatch.setattr(fa, "doTrade0", fake)
    args = (None, "US.ES2612", 1, 0, 0, 0, 6000, 5950, 6050, 1,
            2500, True, True, 4, 4)
    assert fa.do_trade_future0(*args) == 1
    assert fa.do_trade_stock0(*args) == 1
    assert calls[0][0][-1] == 1
    assert calls[1][0][-1] == 2


def test_missing_order_row_during_cancel_requires_reconciliation(tmp_path):
    trader, ctx, _, _ = make_at(tmp_path)
    assert trader._wait_order_terminal("missing") is False
    assert trader.reconciliation_required


def test_cancel_that_never_becomes_terminal_times_out(tmp_path):
    trader, ctx, _, _ = make_at(tmp_path)

    def acknowledge_without_terminal(*args, **kwargs):
        return 0, pd.DataFrame([{"order_id": args[1]}])

    ctx.modify_order = acknowledge_without_terminal
    ctx.orders = [{
        "code": "US.ES2612", "order_id": "1", "remark": "FUTU:G1:PARENT",
        "order_status": "SUBMITTED", "dealt_qty": 0,
    }]
    assert not trader.cancel_pending_order("US.ES2612")
    assert trader.reconciliation_required


def test_parent_timeout_cancel_failure_sets_reconciliation(tmp_path):
    trader, ctx, clock, _ = make_at(tmp_path)
    assert call(trader, buy=1) == 1
    group = next(iter(trader.order_groups.values()))
    ctx.modify_order = lambda *args, **kwargs: (1, "cancel rejected")
    clock.sleep(301)
    trader.process_order_timeouts()
    assert group.state == "RECONCILIATION_REQUIRED"
    assert trader.reconciliation_required


def test_ret_ok_without_order_id_is_unknown_and_not_retried(tmp_path):
    trader, ctx, _, _ = make_at(tmp_path)
    def empty_response(**kwargs):
        ctx.place_calls.append(kwargs)
        return 0, pd.DataFrame()

    ctx.place_order = empty_response
    result = trader._submit_order(
        code="US.ES2612", side="BUY", order_type="NORMAL", qty=1,
        price=6000, time_in_force="DAY", role="EXIT")
    assert result.unknown and not result.accepted
    assert len(ctx.place_calls) == 1


def test_reconnect_closes_context_and_requires_reconciliation(tmp_path):
    trader, ctx, _, _ = make_at(tmp_path)
    assert call(trader, buy=1) == 1
    assert trader.reconnect()
    assert ctx.close_calls >= 1
    assert trader.reconciliation_required


def test_supervise_once_drains_callbacks_and_requires_opt_in(tmp_path):
    trader, ctx, _, _ = make_at(tmp_path)
    ctx.callback_fill_qty = 1
    assert call(trader, buy=1) == 1
    ctx.positions = [position("LONG", 1)]
    result = trader.supervise_once()
    assert result["callbacks"] == 1 and result["timeouts"] == 0
    assert len(ctx.place_calls) == 3
    unsupervised, _, _, _ = make_at(tmp_path / "unsupervised", supervised=False)
    with pytest.raises(RuntimeError, match="supervised=True"):
        unsupervised.supervise_once()


def test_default_context_factory_selects_futures_and_securities(monkeypatch):
    calls = []

    class FakeFutu:
        @staticmethod
        def OpenFutureTradeContext(**kwargs):
            calls.append(("future", kwargs))
            return object()

        @staticmethod
        def OpenSecTradeContext(**kwargs):
            calls.append(("security", kwargs))
            return object()

    monkeypatch.setattr(fa, "ft", FakeFutu)
    common = dict(host="127.0.0.1", port=11111, security_firm="FUTUSECURITIES",
                  trd_market="US")
    fa.AutoTrade._default_context_factory(symbol_type=1, **common)
    fa.AutoTrade._default_context_factory(symbol_type=2, **common)
    assert calls[0][0] == "future"
    assert calls[1][0] == "security"
    assert calls[1][1]["filter_trdmarket"] == "US"


def test_invalid_quantity_and_tick_do_not_submit(tmp_path):
    trader, ctx, _, _ = make_at(tmp_path)
    assert fa.doTrade0(
        trader, "US.ES2612", 1, 0, 0, 0, 6000, 5950, 6050, 1.5,
        2500, True, True, 4, 4, 1) == 0
    assert fa.doTrade0(
        trader, "US.ES2612", 1, 0, 0, 0, 6000, 5950, 6050, 1,
        0, True, True, 4, 4, 1) == 0
    assert ctx.place_calls == []


def test_connection_retries_until_account_context_is_ready(tmp_path):
    ctx = FakeTradeContext()
    clock = FakeClock()
    attempts = []

    def factory(**kwargs):
        attempts.append(kwargs)
        if len(attempts) < 3:
            raise ConnectionError("OpenD unavailable")
        return ctx

    trader = fa.AutoTrade(
        output_folder=tmp_path, context_factory=factory,
        clock=clock.monotonic, sleep_fn=clock.sleep)
    assert trader.ensure_connected(retries=3, sleep_sec=0.1)
    assert len(attempts) == 3
    assert clock.value == pytest.approx(1000.2)


def test_broker_query_failure_returns_zero_without_order(tmp_path):
    trader, ctx, _, _ = make_at(tmp_path)
    ctx.position_list_query = lambda **kwargs: (1, "position query unavailable")
    assert call(trader, sell=1) == 0
    assert ctx.place_calls == []


def test_short_fill_builds_mirrored_stop_limit_and_profit(tmp_path):
    trader, ctx, _, _ = make_at(tmp_path)
    ctx.callback_fill_qty = 1
    assert fa.doTrade0(
        trader, "US.ES2612", 0, 0, 1, 0, 6000, 6050, 5950, 1,
        2500, True, True, 4, 4, 1) == 1
    ctx.positions = [position("SHORT", 1)]
    trader.process_callbacks()
    stop, profit = ctx.place_calls[1:]
    assert stop["trd_side"] == profit["trd_side"] == "BUY"
    assert stop["order_type"] == "STOP_LIMIT"
    assert stop["aux_price"] == pytest.approx(6050.25)
    assert stop["price"] == pytest.approx(6051.25)
    assert profit["order_type"] == "NORMAL"


def test_reversal_protection_uses_plain_stop(tmp_path):
    trader, ctx, _, _ = make_at(tmp_path)
    ctx.positions = [position("SHORT", 1)]
    ctx.callback_fill_qty = 1
    assert call(trader, buy=1, cover=1) == 1
    ctx.positions = [position("LONG", 1)]
    trader.process_callbacks()
    stop = ctx.place_calls[-2]
    assert stop["remark"].endswith(":STOP")
    assert stop["order_type"] == "STOP"
    assert stop["price"] == 0.0
