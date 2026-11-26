"""
T1001_6_queued_reversal.py
==========================
Manual paper-IB validation for workspace T8.6 / strategy T4.13.

Drives S4003LiveTrade's immutable callback queue and the real doTrade0 path:
flat -> SHORT -> BUY+COVER -> SHORT+SELL -> flat, followed by an injected
pre-submission failure and broker reconciliation. Every order uses one ES
contract per strategy leg on Gateway paper port 4002. The test refuses
non-paper accounts, starts only with no ES position/open orders, avoids
MariaDB writes, and cancels/flattens only exposure created by this test.

Run explicitly: python T1001_6_queued_reversal.py --confirm-paper
"""

import math
import sys
import tempfile
import time
import traceback
from pathlib import Path

import pandas as pd
from ib_insync import Future, IB, MarketOrder

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parents[3]
_AUTOTRADE_DIR = _HERE.parents[2]
_LIVE_DIR = (_ROOT / "VS_4000_strategy" / "VS_4003_20260827_ES" /
             "6 liveTrade")
for _path in (str(_AUTOTRADE_DIR), str(_LIVE_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import ibAutotrade  # noqa: E402
from S4003_live import S4003LiveTrade  # noqa: E402

PORT = 4002
CLIENT_ID = 176
ACTIVE_STATUSES = ("PreSubmitted", "Submitted", "PendingSubmit", "ApiPending")


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def es_quantity(ib):
    return sum(float(position.position) for position in ib.positions()
               if position.contract.symbol == "ES")


def es_open_trades(ib):
    return [trade for trade in ib.openTrades() if trade.contract.symbol == "ES"]


def order_ids(ib):
    return {int(trade.order.orderId) for trade in ib.trades()}


def trade_by_id(ib, order_id):
    return next((trade for trade in ib.trades()
                 if int(trade.order.orderId) == int(order_id)), None)


def fill_quantity(trade):
    total = 0.0
    for fill in list(getattr(trade, "fills", None) or []):
        quantity = getattr(fill, "quantity", None)
        if quantity is None:
            quantity = getattr(getattr(fill, "execution", None), "shares", 0)
        total += float(quantity or 0)
    return total


def wait_until(ib, predicate, description, timeout=90):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        ib.sleep(0.25)
    raise TimeoutError(f"timed out waiting for {description}")


def live_price(ib, contract):
    ib.reqMarketDataType(3)
    ticker = ib.reqMktData(contract, "", False, False)
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            ib.sleep(0.5)
            values = [ticker.last, ticker.ask, ticker.bid]
            for value in values:
                if value is not None and math.isfinite(float(value)) and value > 0:
                    return float(value)
            if (math.isfinite(float(ticker.bid)) and
                    math.isfinite(float(ticker.ask)) and
                    ticker.bid > 0 and ticker.ask > 0):
                return float((ticker.bid + ticker.ask) / 2)
    finally:
        ib.cancelMktData(contract)
    raise RuntimeError("no valid ES quote received; no order was submitted")


def make_trader(ib, contract, output_folder):
    config = {
        "symbolName": "ES", "tickerType": "FU", "futureExchange": "CME",
        "tradeHost": "127.0.0.1", "tradePort": PORT, "clientId": CLIENT_ID,
        "positionSize": 1, "initCapital": 80000.0, "pointValue": 50.0,
        "liveTrade": True, "isDebug": True, "symbolType": 1,
        "tickSize": 0.25, "isIntraDay": True, "isMktOrder": True,
        "maxNumTickSize4BuyShortSlippage": 4,
        "maxNumTickSize4StpLmtOrderSlippage": 4,
        "orderTimeoutSec": 300, "gateTake": True,
        "outputFolder": output_folder,
    }
    trader = S4003LiveTrade(
        config=config, save_execution_fn=lambda record, **kwargs: 1)
    trader.ib = ib
    trader.contract = contract
    ib.execDetailsEvent += trader.on_exec_details
    ib.orderStatusEvent += trader.on_order_status
    return trader


def main():
    if "--confirm-paper" not in sys.argv:
        print("Refusing to run without --confirm-paper")
        return 2

    ib = IB()
    created_order_ids = set()
    trader = None
    connected = False
    started_flat = False
    failures = []
    try:
        ib.connect("127.0.0.1", PORT, clientId=CLIENT_ID, timeout=30)
        connected = ib.isConnected()
        accounts = list(ib.managedAccounts())
        require(connected, "paper Gateway is not connected")
        require(accounts and all(account.startswith("DU") for account in accounts),
                f"paper-only account required, got {accounts}")
        require(es_quantity(ib) == 0, "an ES position already exists; aborting")
        require(not es_open_trades(ib), "an ES open order already exists; aborting")
        started_flat = True

        contract = Future("ES", "202612", "CME")
        require(len(ib.qualifyContracts(contract)) == 1,
                "could not uniquely qualify ESZ6")
        price = live_price(ib, contract)
        print(f"ESZ6 reference price: {price}")

        with tempfile.TemporaryDirectory(prefix="s4003_t4_13_") as output_folder:
            trader = make_trader(ib, contract, output_folder)

            def queued_order(event, *, buy=0, sell=0, short=0, cover=0,
                             new_pos=0):
                bar_dt = pd.Timestamp.now(tz="America/New_York").tz_localize(None).floor("min")
                trader.bars_df = pd.DataFrame(
                    {"open": [price], "high": [price], "low": [price],
                     "close": [price], "volume": [0]}, index=[bar_dt])
                if new_pos > 0:
                    open_trade_after = {"type": "Long", "entry_dt": bar_dt}
                elif new_pos < 0:
                    open_trade_after = {"type": "Short", "entry_dt": bar_dt}
                else:
                    open_trade_after = None
                before = order_ids(ib)
                with ibAutotrade.ib_callback_context():
                    trader._take(
                        event, bar_dt, buy=buy, sell=sell, short=short, cover=cover,
                        limit_price=price,
                        stop_loss=price - 20 if new_pos >= 0 else price + 20,
                        profit_take=price + 20 if new_pos >= 0 else price - 20,
                        new_pos=new_pos, open_trade_after=open_trade_after)
                    require(order_ids(ib) == before,
                            f"{event}: order was submitted inside callback context")
                try:
                    trader.process_order_queue()
                finally:
                    created_order_ids.update(order_ids(ib) - before)
                trader.process_signal_log_queue()
                action = trader.last_order_action
                print(f"{event}: result={action['doTrade0_rs']} "
                      f"orderIds={action['order_ids']}")
                return action

            def validate_filled_bracket(action, side, target, old_children=(),
                                        reversal=False):
                require(action["doTrade0_rs"] == 1,
                        f"order submission failed: {action['doTrade0_rs']}")
                new_ids = set(action["order_ids"])
                require(new_ids, "no new order IDs were registered")
                require(new_ids <= trader.submitted_order_ids,
                        "new IDs missing from strategy order registry")
                new_trades = [trade_by_id(ib, order_id) for order_id in new_ids]
                new_trades = [trade for trade in new_trades if trade is not None]
                entry_parents = [
                    trade for trade in new_trades
                    if not trade.order.parentId and trade.order.tif == "GTD"]
                require(len(entry_parents) == 1,
                        "expected exactly one new GTD entry parent")
                parent = entry_parents[0]
                require(parent.order.action == side,
                        f"parent action {parent.order.action}, expected {side}")
                require(float(parent.order.totalQuantity) == 1,
                        "entry parent quantity is not 1")
                exit_orders = [
                    trade for trade in new_trades
                    if not trade.order.parentId and trade.order.tif == "Day"]
                require(len(exit_orders) == (1 if reversal else 0),
                        "reversal must have exactly one Day exit leg")

                def filled_once(trade):
                    current = trade_by_id(ib, int(trade.order.orderId))
                    return (current is not None and
                            current.orderStatus.status == "Filled" and
                            fill_quantity(current) == 1)

                wait_until(ib, lambda: filled_once(parent), f"{side} entry fill")
                if reversal:
                    exit_order = exit_orders[0]
                    require(exit_order.order.action == side and
                            float(exit_order.order.totalQuantity) == 1,
                            "reversal exit action/quantity mismatch")
                    wait_until(ib, lambda: filled_once(exit_order),
                               f"{side} exit-leg fill")
                wait_until(ib, lambda: es_quantity(ib) == target,
                           f"broker position {target}")
                trader._reconcile_position_state()
                require(trader.position == target, "strategy/broker position mismatch")
                require(trader.unresolved_order is None,
                        "order remained unresolved after actual fill")
                require(not trader.order_mismatch_blocks_entries,
                        "entries remained blocked after successful reconciliation")

                children = [trade for trade in new_trades
                            if int(trade.order.parentId) == int(parent.order.orderId)]
                require(len(children) == 2, "expected new stop/profit bracket children")
                child_ids = {int(trade.order.orderId) for trade in children}
                child_details = [
                    (int(trade.order.orderId), float(trade.order.totalQuantity),
                     trade.orderStatus.status) for trade in children]
                print(f"new bracket child details: {child_details}")
                require(all(quantity == 1 for _, quantity, _ in child_details),
                        f"bracket child quantity is not 1: {child_details}")
                wait_until(
                    ib,
                    lambda: all(trade_by_id(ib, order_id) is not None and
                                trade_by_id(ib, order_id).orderStatus.status
                                in ACTIVE_STATUSES for order_id in child_ids),
                    "new bracket children becoming active")

                if old_children:
                    wait_until(
                        ib,
                        lambda: all(trade_by_id(ib, order_id) is not None and
                                    trade_by_id(ib, order_id).orderStatus.status
                                    in ("Cancelled", "ApiCancelled")
                                    for order_id in old_children),
                        "old bracket cancellation")
                open_ids = {int(trade.order.orderId) for trade in es_open_trades(ib)}
                require(open_ids == child_ids,
                        f"unexpected residual orders: {open_ids ^ child_ids}")
                print(f"verified {side} entry x1, independent exit fill={reversal}, "
                      f"position={target}, new bracket={sorted(child_ids)}, "
                      f"old bracket cancelled={list(old_children)}")
                return child_ids

            short_action = queued_order("SHORT", short=1, new_pos=-1)
            short_children = validate_filled_bracket(short_action, "SELL", -1)

            long_action = queued_order("BUY+COVER", buy=1, cover=1, new_pos=1)
            long_children = validate_filled_bracket(
                long_action, "BUY", 1, short_children, reversal=True)

            second_short_action = queued_order(
                "SHORT+SELL", sell=1, short=1, new_pos=-1)
            second_short_children = validate_filled_bracket(
                second_short_action, "SELL", -1, long_children, reversal=True)

            flatten_action = queued_order("COVER", cover=1, new_pos=0)
            require(flatten_action["doTrade0_rs"] == 1, "flatten order failed")
            flatten_parent_id = flatten_action["order_ids"][0]
            wait_until(
                ib,
                lambda: trade_by_id(ib, flatten_parent_id) is not None and
                trade_by_id(ib, flatten_parent_id).orderStatus.status == "Filled" and
                fill_quantity(trade_by_id(ib, flatten_parent_id)) == 1,
                "final COVER fill")
            wait_until(ib, lambda: es_quantity(ib) == 0, "flat broker position")
            wait_until(
                ib,
                lambda: all(trade_by_id(ib, order_id) is not None and
                            trade_by_id(ib, order_id).orderStatus.status
                            in ("Cancelled", "ApiCancelled")
                            for order_id in second_short_children),
                "final bracket cancellation")
            trader._reconcile_position_state()
            require(trader.position == 0 and trader.unresolved_order is None,
                    "strategy did not reconcile final flatten")
            require(not es_open_trades(ib), "orders remained after final flatten")
            print("verified final COVER fill, bracket cancellation and flat state")

            real_do_trade = trader.do_trade_fn
            failure_calls = []

            def simulated_failure(*args, **kwargs):
                failure_calls.append(1)
                raise RuntimeError(
                    "T4.13 simulated failure before order submission")

            trader.do_trade_fn = simulated_failure
            before_failure = order_ids(ib)
            failed_action = queued_order("BUY", buy=1, new_pos=1)
            trader.process_order_queue()
            require(len(failure_calls) == 1, "failure order was retried")
            require(failed_action["doTrade0_rs"] == -1,
                    "injected exception did not return wrapper failure")
            require(order_ids(ib) == before_failure,
                    "simulated pre-submission failure unexpectedly placed an order")
            require(es_quantity(ib) == 0, "simulated failure changed broker position")
            require(trader.position == 0 and trader.unresolved_order is None,
                    "broker-flat failure reconciliation did not restore safe state")
            require(not trader.order_mismatch_blocks_entries,
                    "broker-confirmed failed entry remained unresolved")
            debug_text = (Path(output_folder) / "trade_debug.log").read_text(
                encoding="utf-8")
            require("ORDER_SUBMISSION_MISMATCH" in debug_text and
                    "ORDER_RECONCILED" in debug_text,
                    "failure/reconciliation audit records are missing")
            trader.do_trade_fn = real_do_trade
            print("verified simulated submission failure, no retry and broker reconciliation")

    except Exception as exc:
        failures.append(str(exc))
        traceback.print_exc()
    finally:
        if connected:
            try:
                for trade in es_open_trades(ib):
                    if int(trade.order.orderId) in created_order_ids:
                        ib.cancelOrder(trade.order)
                ib.sleep(2)
                quantity = es_quantity(ib)
                if started_flat and quantity:
                    cleanup_trade = ib.placeOrder(
                        contract,
                        MarketOrder("SELL" if quantity > 0 else "BUY",
                                    abs(quantity), tif="Day"))
                    created_order_ids.add(int(cleanup_trade.order.orderId))
                    wait_until(ib, lambda: es_quantity(ib) == 0,
                               "cleanup position flatten", timeout=60)
                for trade in es_open_trades(ib):
                    if int(trade.order.orderId) in created_order_ids:
                        ib.cancelOrder(trade.order)
                ib.sleep(2)
                final_quantity = es_quantity(ib)
                final_open = [(trade.order.orderId, trade.orderStatus.status)
                              for trade in es_open_trades(ib)]
                print(f"cleanup: ES position={final_quantity}, open orders={final_open}")
                if final_quantity != 0 or final_open:
                    failures.append(
                        f"cleanup incomplete: position={final_quantity}, orders={final_open}")
            except Exception as cleanup_exc:
                failures.append(f"cleanup error: {cleanup_exc}")
                traceback.print_exc()
            if trader is not None:
                ib.execDetailsEvent -= trader.on_exec_details
                ib.orderStatusEvent -= trader.on_order_status
            ib.disconnect()

    if failures:
        print("T4.13 PAPER VALIDATION FAILED:")
        for failure in failures:
            print(" -", failure)
        return 1
    print("T4.13 PAPER VALIDATION PASSED: both reversals, fills, brackets, "
          "failure reconciliation and cleanup")
    return 0


if __name__ == "__main__":
    sys.exit(main())
