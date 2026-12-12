"""Manual SIMULATE-only Futu paper validation with exact-ID cleanup.

This harness does not use production doTrade0 or bypass its protective-order
preflight. It exercises only market/limit DAY behavior supported by paper trading.
"""

import argparse
import json
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import futu as ft

OPEN = {
    "WAITING_SUBMIT", "SUBMITTING", "SUBMITTED", "FILLED_PART",
    "CANCELLING_PART", "CANCELLING_ALL",
}
TERMINAL = {
    "FILLED_ALL", "CANCELLED_PART", "CANCELLED_ALL", "SUBMIT_FAILED",
    "FAILED", "DISABLED", "DELETED",
}


def rows(data):
    if isinstance(data, pd.DataFrame):
        return [] if data.empty else data.to_dict("records")
    return []


class PaperValidation:
    def __init__(self, code, limit_price, output_path, fill_wait_sec):
        self.code = code
        self.limit_price = float(limit_price)
        self.output_path = Path(output_path)
        self.fill_wait_sec = float(fill_wait_sec)
        self.prefix = "FUTU:P5" + datetime.now().strftime("%m%d%H%M%S")
        self.ctx = None
        self.acc_id = None
        self.submitted = {}
        self.results_by_key = {}
        self.results = {"prefix": self.prefix, "steps": [], "cleanup": []}

    def log(self, step, **values):
        record = {"step": step, **values}
        self.results["steps"].append(record)
        print(json.dumps(record, default=str))

    def query_order(self, order_id):
        ret, data = self.ctx.order_list_query(
            order_id=str(order_id), code="", trd_env=ft.TrdEnv.SIMULATE,
            acc_id=self.acc_id, refresh_cache=True)
        if ret != ft.RET_OK:
            raise RuntimeError(f"order query failed: {data}")
        found = rows(data)
        return found[0] if found else None

    def query_positions(self):
        ret, data = self.ctx.position_list_query(
            code=self.code, trd_env=ft.TrdEnv.SIMULATE,
            acc_id=self.acc_id, refresh_cache=True)
        if ret != ft.RET_OK:
            raise RuntimeError(f"position query failed: {data}")
        return [
            row for row in rows(data)
            if row.get("code") == self.code and float(row.get("qty", 0) or 0)
        ]

    def cancel(self, order_id):
        if not order_id:
            return False
        row = self.query_order(order_id)
        if row and row.get("order_status") not in OPEN:
            return True
        ret, data = self.ctx.modify_order(
            ft.ModifyOrderOp.CANCEL, str(order_id), 0, 0,
            trd_env=ft.TrdEnv.SIMULATE, acc_id=self.acc_id)
        if ret != ft.RET_OK:
            self.results["cleanup"].append(f"cancel rejected {order_id}: {data}")
            return False
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            row = self.query_order(order_id)
            if row and row.get("order_status") in TERMINAL:
                self.results["cleanup"].append(
                    f"cancel terminal {order_id}: {row['order_status']}")
                return True
            time.sleep(0.25)
        self.results["cleanup"].append(f"cancel not terminal {order_id}")
        return False

    def submit_once(self, key, role, side, order_type, price):
        if key in self.results_by_key:
            existing = self.results_by_key[key]
            self.log(
                "duplicateSuppressed", key=key, existingOrderId=existing)
            return existing
        remark = f"{self.prefix}:{role}"
        ret, data = self.ctx.place_order(
            price=float(price), qty=1.0, code=self.code, trd_side=side,
            order_type=order_type, trd_env=ft.TrdEnv.SIMULATE,
            acc_id=self.acc_id, remark=remark,
            time_in_force=ft.TimeInForce.DAY)
        if ret != ft.RET_OK:
            self.results_by_key[key] = None
            self.log("rejected", key=key, role=role, error=str(data))
            return None
        records = rows(data)
        order_id = str(records[0]["order_id"]) if records else ""
        if not order_id:
            raise RuntimeError(f"RET_OK without order id for {key}")
        self.submitted[key] = order_id
        self.results_by_key[key] = order_id
        self.log(
            "accepted", key=key, role=role, orderId=order_id,
            status=records[0].get("order_status"), remark=remark)
        return order_id

    def wait_fill(self, order_id, seconds=None):
        seconds = self.fill_wait_sec if seconds is None else seconds
        deadline = time.monotonic() + seconds
        latest = None
        while time.monotonic() < deadline:
            latest = self.query_order(order_id)
            if latest and float(latest.get("dealt_qty", 0) or 0) > 0:
                return latest
            if latest and latest.get("order_status") in TERMINAL - {
                    "FILLED_PART", "FILLED_ALL"}:
                return latest
            time.sleep(0.25)
        return latest

    def select_account(self):
        self.ctx = ft.OpenFutureTradeContext(host="127.0.0.1", port=11111)
        ret, accounts = self.ctx.get_acc_list()
        if ret != ft.RET_OK:
            raise RuntimeError(accounts)
        candidates = accounts[
            accounts["trd_env"].eq(ft.TrdEnv.SIMULATE)
            & accounts["sim_acc_type"].eq(ft.SimAccType.FUTURES)
            & accounts["acc_status"].eq("ACTIVE")
            & accounts["trdmarket_auth"].apply(
                lambda value: ft.TrdMarket.FUTURES_SIMULATE_US in list(value))
        ]
        if len(candidates) != 1:
            raise RuntimeError(f"US paper account selection count={len(candidates)}")
        self.acc_id = int(candidates.iloc[0]["acc_id"])
        if self.query_positions():
            raise RuntimeError("nonzero baseline position; aborting paper test")
        self.log(
            "baseline", account=f"********{str(self.acc_id)[-4:]}",
            environment="SIMULATE", positions=0)

    def run_orders(self):
        limit_id = self.submit_once(
            "timeout-parent", "PARENT", ft.TrdSide.BUY,
            ft.OrderType.NORMAL, self.limit_price)
        duplicate = self.submit_once(
            "timeout-parent", "PARENT", ft.TrdSide.BUY,
            ft.OrderType.NORMAL, self.limit_price)
        if limit_id and duplicate == limit_id:
            self.log("duplicateCheck", passed=True, acceptedOrderCount=1)
        if limit_id:
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                row = self.query_order(limit_id)
                if row and float(row.get("dealt_qty", 0) or 0) > 0:
                    raise RuntimeError("safety limit unexpectedly filled")
                time.sleep(0.25)
            self.log("applicationTimeout", orderId=limit_id, elapsedSec=2)
            if not self.cancel(limit_id):
                raise RuntimeError("limit cancellation failed")
            row = self.query_order(limit_id)
            self.log(
                "individualCancel", orderId=limit_id,
                status=row.get("order_status") if row else "missing")

        entry_id = self.submit_once(
            "market-entry", "ENTRY", ft.TrdSide.BUY, ft.OrderType.MARKET, 0.0)
        if not entry_id:
            return
        entry = self.wait_fill(entry_id)
        dealt = float(entry.get("dealt_qty", 0) or 0) if entry else 0
        self.log(
            "marketEntryResult", orderId=entry_id,
            status=entry.get("order_status") if entry else "missing",
            dealtQty=dealt)
        if dealt > 0:
            exit_id = self.submit_once(
                "market-exit", "EXIT", ft.TrdSide.SELL, ft.OrderType.MARKET, 0.0)
            exit_row = self.wait_fill(exit_id)
            self.log(
                "marketExitResult", orderId=exit_id,
                status=exit_row.get("order_status") if exit_row else "missing",
                dealtQty=float(exit_row.get("dealt_qty", 0) or 0) if exit_row else 0)
        else:
            self.cancel(entry_id)

    def cleanup(self):
        safety_ok = True
        try:
            if self.ctx is None or self.acc_id is None:
                return False
            for order_id in list(self.submitted.values()):
                safety_ok = self.cancel(order_id) and safety_ok
            for pos in self.query_positions():
                qty = abs(float(pos.get("qty", 0) or 0))
                closeable = abs(float(pos.get("can_sell_qty", qty) or 0))
                if closeable != qty:
                    safety_ok = False
                    self.results["cleanup"].append(
                        f"manual flatten required: qty={qty}, closeable={closeable}")
                    continue
                side = ft.TrdSide.SELL if pos.get("position_side") == "LONG" else ft.TrdSide.BUY
                role = "CLEANUP" + uuid.uuid4().hex[:4].upper()
                ret, data = self.ctx.place_order(
                    price=0.0, qty=qty, code=self.code, trd_side=side,
                    order_type=ft.OrderType.MARKET, trd_env=ft.TrdEnv.SIMULATE,
                    acc_id=self.acc_id, remark=f"{self.prefix}:{role}",
                    time_in_force=ft.TimeInForce.DAY)
                if ret != ft.RET_OK:
                    safety_ok = False
                    self.results["cleanup"].append(f"cleanup order rejected: {data}")
                else:
                    cleanup_id = str(rows(data)[0]["order_id"])
                    self.wait_fill(cleanup_id, 8)
            remaining = self.query_positions()
            ret, data = self.ctx.order_list_query(
                code=self.code, trd_env=ft.TrdEnv.SIMULATE,
                acc_id=self.acc_id, refresh_cache=True)
            working = []
            if ret == ft.RET_OK:
                working = [
                    row for row in rows(data)
                    if str(row.get("remark", "")).startswith(self.prefix)
                    and row.get("order_status") in OPEN
                ]
            self.results["finalPositions"] = len(remaining)
            self.results["finalWorkingTestOrders"] = len(working)
            safety_ok = safety_ok and not remaining and not working
        except Exception as exc:
            safety_ok = False
            self.results["cleanup"].append(f"cleanup exception: {exc}")
        self.results["safetyCleanupPassed"] = safety_ok
        return safety_ok

    def run(self):
        failure = None
        try:
            self.select_account()
            self.run_orders()
        except Exception as exc:
            failure = str(exc)
            self.log("validationError", error=failure)
        safety_ok = self.cleanup()
        if self.ctx is not None:
            self.ctx.close()
        self.results["validationError"] = failure
        self.results["account"] = (
            f"********{str(self.acc_id)[-4:]}" if self.acc_id else "")
        self.results["contract"] = self.code
        self.results["environment"] = "SIMULATE"
        self.results["sdkVersion"] = getattr(ft, "__version__", "unknown")
        self.output_path.parent.mkdir(parents=True, exist_ok=True)
        self.output_path.write_text(
            json.dumps(self.results, indent=2, default=str), encoding="utf-8")
        print("PAPER_VALIDATION_SUMMARY=" + json.dumps(self.results, default=str))
        print(f"Evidence: {self.output_path}")
        return 0 if safety_ok else 2


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--code", default="US.ES2612")
    parser.add_argument("--limit-price", type=float, default=5000.0)
    parser.add_argument("--fill-wait", type=float, default=6.0)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    validator = PaperValidation(
        args.code, args.limit_price, args.output, args.fill_wait)
    raise SystemExit(validator.run())


if __name__ == "__main__":
    main()
