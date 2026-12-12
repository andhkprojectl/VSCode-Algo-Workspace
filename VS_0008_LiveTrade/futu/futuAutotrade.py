"""Futu OpenD order execution adapter.

The module contains no market-data subscription path. It accepts caller-supplied
prices and tick size, uses trade contexts only, and requires explicit persistent
supervision for supervised entries. A supervised caller constructs
AutoTrade(supervised=True) and repeatedly calls supervise_once() from its main
loop. Tests inject fake contexts; no context is created at import or AutoTrade
construction time.
"""

from __future__ import annotations

import json
import math
import os
import re
import threading
import time
import uuid
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

try:
    import futu as ft
except ImportError:
    ft = None

PROGRAM_NAME = "futuAutotrade.py"
DEFAULT_OUTPUT_FOLDER = (
    r"C:\Project\ProjectLife\VSCode Algo Workspace DataFile\trade_log")
LOG_FILE = os.path.join(DEFAULT_OUTPUT_FOLDER, "FutuTrade111.log")
EVENT_FILE_NAME = "FutuTradeEvents.jsonl"
GROUP_FILE_NAME = "futu_order_groups.json"
SIMULATE = "SIMULATE"
REAL = "REAL"
BUY = "BUY"
SELL = "SELL"
NORMAL = "NORMAL"
MARKET = "MARKET"
STOP = "STOP"
STOP_LIMIT = "STOP_LIMIT"
DAY = "DAY"
GTC = "GTC"
CANCEL = "CANCEL"
RECONCILIATION_REQUIRED = "RECONCILIATION_REQUIRED"
FLAT_RECONCILED = "FLAT_RECONCILED"
OPEN_STATUSES = {
    "UNSUBMITTED", "WAITING_SUBMIT", "SUBMITTING", "SUBMITTED",
    "FILLED_PART", "CANCELLING_PART", "CANCELLING_ALL",
}
TERMINAL_STATUSES = {
    "FILLED_ALL", "CANCELLED_PART", "CANCELLED_ALL", "SUBMIT_FAILED",
    "FAILED", "DISABLED", "DELETED", "FILL_CANCELLED",
}
DEFAULT_CAPABILITIES = {
    SIMULATE: {
        "market": True, "normal": True, "stop": False,
        "stop_limit": False, "day": True, "gtc": False,
    },
    REAL: {
        "market": True, "normal": True, "stop": True,
        "stop_limit": True, "day": True, "gtc": True,
    },
}


class BrokerStateError(RuntimeError):
    pass


@dataclass(frozen=True)
class FutuContract:
    code: str

    def __post_init__(self):
        object.__setattr__(self, "code", normalize_contract_code(self.code))


@dataclass(frozen=True)
class PositionSnapshot:
    size: float
    closeable_qty: float
    position_id: Any = None


@dataclass
class OperationResult:
    accepted: bool
    order_id: str = ""
    group_id: str = ""
    role: str = ""
    status: str = ""
    error: str = ""
    unknown: bool = False


@dataclass
class OrderGroup:
    group_id: str
    code: str
    direction: str
    quantity: int
    parent_price: float
    stop_price: float
    profit_price: float
    stop_limit_price: float
    timeout_sec: float
    created_at: float
    deadline: float
    state: str = "IDLE"
    parent_order_id: str = ""
    stop_order_id: str = ""
    profit_order_id: str = ""
    parent_status: str = ""
    stop_status: str = ""
    profit_status: str = ""
    dealt_qty: float = 0.0
    protected_qty: float = 0.0
    stop_dealt_qty: float = 0.0
    profit_dealt_qty: float = 0.0
    last_error: str = ""
    active: bool = True

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, value):
        allowed = {field.name for field in fields(cls)}
        return cls(**{key: value[key] for key in allowed if key in value})


def normalize_contract_code(contract):
    code = contract.code if isinstance(contract, FutuContract) else str(contract)
    code = code.strip().upper()
    if not re.match(r"^[A-Z]+\.[A-Z0-9_./-]+$", code):
        raise ValueError(
            f"contract must be an exact full Futu code such as US.ES2612; got {code!r}")
    return code


def _new_group_id():
    return f"G{uuid.uuid4().hex[:12].upper()}"


def _remark(group_id, role):
    return f"FUTU:{group_id}:{role}"


def _row_dict(row):
    if isinstance(row, Mapping):
        return dict(row)
    if hasattr(row, "to_dict"):
        return dict(row.to_dict())
    return dict(row)


def _rows(data):
    if data is None:
        return []
    if isinstance(data, list):
        return [_row_dict(row) for row in data]
    if hasattr(data, "empty") and data.empty:
        return []
    if hasattr(data, "to_dict"):
        try:
            return [_row_dict(row) for row in data.to_dict(orient="records")]
        except TypeError:
            pass
    if isinstance(data, Mapping):
        return [dict(data)]
    return []


def _extract_order_id(data):
    rows = _rows(data)
    if rows:
        value = rows[0].get("order_id", "")
        return str(value) if value is not None else ""
    if isinstance(data, str):
        return data
    return ""


def _status(row):
    return str(row.get("order_status", "") or "")


def _dealt(row):
    try:
        return float(row.get("dealt_qty", 0.0) or 0.0)
    except (TypeError, ValueError):
        return 0.0


class AutoTrade:
    def __init__(self, host="127.0.0.1", port=11111, *, symbol_type=1,
                 trd_env=SIMULATE, acc_id=0, acc_index=0,
                 security_firm="FUTUSECURITIES", trd_market="US",
                 enable_real_trading=False, unlock_password=None,
                 supervised=False, capabilities=None, output_folder=None,
                 context_factory=None, clock=None, wall_clock=None,
                 sleep_fn=None, cancel_timeout_sec=5.0,
                 max_open_position=15):
        self.host = host
        self.port = int(port)
        self.symbol_type = int(symbol_type)
        self.trd_env = str(trd_env).upper()
        self.requested_acc_id = int(acc_id or 0)
        self.acc_index = int(acc_index or 0)
        self.security_firm = security_firm
        self.trd_market = str(trd_market).upper()
        self.enable_real_trading = bool(enable_real_trading)
        self._unlock_password = unlock_password or os.getenv("FUTU_UNLOCK_PASSWORD")
        self.supervised = bool(supervised)
        self.capabilities = capabilities or DEFAULT_CAPABILITIES.get(
            self.trd_env, DEFAULT_CAPABILITIES[SIMULATE])
        self.output_folder = str(output_folder or DEFAULT_OUTPUT_FOLDER)
        self.log_file = os.path.join(self.output_folder, "FutuTrade111.log")
        self.event_file = os.path.join(self.output_folder, EVENT_FILE_NAME)
        self.group_file = os.path.join(self.output_folder, GROUP_FILE_NAME)
        self.context_factory = context_factory or self._default_context_factory
        self.clock = clock or time.monotonic
        self.wall_clock = wall_clock or (lambda: datetime.now(timezone.utc))
        self.sleep_fn = sleep_fn or time.sleep
        self.cancel_timeout_sec = float(cancel_timeout_sec)
        self.max_open_position = max_open_position
        self.ibvar_qta = 20
        self.semaphore1 = 0
        self.trade_ctx = None
        self.acc_id = 0
        self.connected = False
        self.last_error = ""
        self.last_operation = OperationResult(False)
        self.reconciliation_required = False
        self.order_groups = {}
        self._callback_queue = []
        self._callback_lock = threading.Lock()
        self._operation_lock = threading.RLock()
        self._load_groups()

    @staticmethod
    def _default_context_factory(**kwargs):
        if ft is None:
            raise RuntimeError(
                "futu-api is required for OpenD order execution; install the "
                "verified futu-api package before creating a trade context")
        symbol_type = kwargs["symbol_type"]
        common = {
            "host": kwargs["host"], "port": kwargs["port"],
            "security_firm": kwargs["security_firm"],
        }
        if symbol_type == 1:
            return ft.OpenFutureTradeContext(**common)
        if symbol_type == 2:
            return ft.OpenSecTradeContext(
                filter_trdmarket=kwargs["trd_market"], **common)
        raise ValueError("symbol_type must be 1 (futures) or 2 (securities)")

    def _safe_text(self, value):
        text = str(value)
        if self._unlock_password:
            text = text.replace(str(self._unlock_password), "[REDACTED]")
        if self.acc_id:
            text = text.replace(str(self.acc_id), self.mask_account(self.acc_id))
        return text

    @staticmethod
    def mask_account(value):
        text = str(value)
        return f"********{text[-4:]}" if len(text) >= 4 else "********"

    def write_line(self, message):
        timestamp = self.wall_clock().strftime("%Y-%m-%d %H:%M:%S")
        line = f"{timestamp};{PROGRAM_NAME};{self._safe_text(message)}"
        os.makedirs(self.output_folder, exist_ok=True)
        with open(self.log_file, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")

    def _event(self, event_type, **values):
        record = {
            "timestamp": self.wall_clock().isoformat(),
            "event": event_type,
            "environment": self.trd_env,
            "account": self.mask_account(self.acc_id) if self.acc_id else "",
            "reconciliationRequired": self.reconciliation_required,
            **values,
        }
        os.makedirs(self.output_folder, exist_ok=True)
        with open(self.event_file, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, default=self._safe_text) + "\n")

    def _set_last(self, result):
        self.last_operation = result
        self.last_error = result.error
        self._event(
            "operation", accepted=result.accepted, orderId=result.order_id,
            groupId=result.group_id, role=result.role, status=result.status,
            error=self._safe_text(result.error), unknown=result.unknown)
        return result

    def _set_reconciliation(self, reason, group=None):
        self.reconciliation_required = True
        if group is not None:
            group.last_error = str(reason)
            group.state = RECONCILIATION_REQUIRED
            self._persist_groups()
        self._event("RECONCILIATION_REQUIRED", reason=self._safe_text(reason))

    def _load_groups(self):
        if not os.path.exists(self.group_file):
            return
        try:
            with open(self.group_file, "r", encoding="utf-8") as handle:
                values = json.load(handle)
            self.order_groups = {
                value["group_id"]: OrderGroup.from_dict(value)
                for value in values if value.get("active", True)
            }
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.reconciliation_required = True
            self.last_error = f"cannot load Futu order groups: {exc}"

    def _persist_groups(self):
        os.makedirs(self.output_folder, exist_ok=True)
        values = [group.to_dict() for group in self.order_groups.values() if group.active]
        temporary = self.group_file + ".tmp"
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(values, handle, indent=2)
        os.replace(temporary, self.group_file)

    def _account_kwargs(self):
        return {
            "trd_env": self.trd_env, "acc_id": self.acc_id,
            "acc_index": self.acc_index,
        }

    def ensure_connected(self, host=None, port=None, client_id=None,
                         retries=3, sleep_sec=2):
        del client_id
        host = self.host if host is None else host
        port = self.port if port is None else int(port)
        if self.symbol_type not in (1, 2):
            self.last_error = "symbol_type must be 1 or 2"
            return False
        if self.trd_env not in (SIMULATE, REAL):
            self.last_error = f"unsupported trd_env {self.trd_env}"
            return False
        if self.trd_env == REAL and not self.enable_real_trading:
            self.last_error = (
                "REAL trading requires trd_env=REAL and enable_real_trading=True")
            self.write_line(self.last_error)
            return False
        for attempt in range(1, int(retries) + 1):
            try:
                if self.connected and self.trade_ctx is not None:
                    return True
                self.trade_ctx = self.context_factory(
                    host=host, port=port, symbol_type=self.symbol_type,
                    security_firm=self.security_firm, trd_market=self.trd_market)
                self._resolve_account()
                if self.trd_env == REAL and self._unlock_password:
                    ret, data = self.trade_ctx.unlock_trade(self._unlock_password)
                    if ret != 0:
                        raise BrokerStateError(f"unlock_trade failed: {data}")
                self.host, self.port = host, port
                self.connected = True
                self._event("connected", symbolType=self.symbol_type)
                return True
            except Exception as exc:
                self.last_error = self._safe_text(exc)
                self.write_line(f"connect attempt {attempt}/{retries} failed: {self.last_error}")
                self.close()
                if attempt < retries:
                    self.sleep_fn(sleep_sec)
        return False

    def _resolve_account(self):
        ret, data = self.trade_ctx.get_acc_list()
        if ret != 0:
            raise BrokerStateError(f"get_acc_list failed: {data}")
        rows = _rows(data)
        candidates = []
        for row in rows:
            if str(row.get("trd_env", "")) != self.trd_env:
                continue
            if self.requested_acc_id and int(row.get("acc_id", 0)) != self.requested_acc_id:
                continue
            if row.get("acc_status", "ACTIVE") != "ACTIVE":
                continue
            auth = list(row.get("trdmarket_auth", []) or [])
            if self.symbol_type == 1:
                if self.trd_env == SIMULATE:
                    if str(row.get("sim_acc_type", "")) != "FUTURES":
                        continue
                    required_auth = f"FUTURES_SIMULATE_{self.trd_market}"
                else:
                    required_auth = "FUTURES"
                if required_auth not in auth:
                    continue
            elif self.trd_market not in auth:
                continue
            if self.trd_env == REAL and self.security_firm != "N/A":
                if str(row.get("security_firm", "")) != self.security_firm:
                    continue
            candidates.append(row)
        if not candidates:
            raise BrokerStateError("no matching active Futu account")
        if self.requested_acc_id == 0 and self.acc_index > 0:
            if self.acc_index >= len(candidates):
                raise BrokerStateError("acc_index is outside the filtered account list")
            candidates = [candidates[self.acc_index]]
        if len(candidates) != 1:
            raise BrokerStateError(
                f"ambiguous Futu account selection: {len(candidates)} matches")
        self.acc_id = int(candidates[0]["acc_id"])

    def close(self):
        context = self.trade_ctx
        self.trade_ctx = None
        self.connected = False
        self.acc_id = 0
        if context is not None:
            try:
                context.close()
            except Exception as exc:
                self.last_error = self._safe_text(exc)
        if self.order_groups:
            self._persist_groups()

    def reconnect(self):
        had_groups = any(group.active for group in self.order_groups.values())
        self.close()
        connected = self.ensure_connected()
        if had_groups:
            self._set_reconciliation("reconnect requires broker/group reconciliation")
        return connected

    def supports(self, name):
        return bool(self.capabilities.get(name, False))

    def get_rt_data(self, contract=None):
        del contract
        return {"last": math.nan, "ask": math.nan, "bid": math.nan}

    @staticmethod
    def get_nearest_round_to_price(price, tick, round_type):
        round_to_price = price
        frp = price % tick
        if round_type == 1:
            rounded_no = price - frp
            if abs(rounded_no - price) > abs(rounded_no + tick - price):
                round_to_price = rounded_no + tick
            else:
                round_to_price = rounded_no
        elif round_type == 2:
            round_to_price = price - frp + tick
        elif round_type == 3:
            round_to_price = price - frp
        return round_to_price

    @staticmethod
    def _round_child_price(price, tick):
        return AutoTrade.get_nearest_round_to_price(price, tick, 1)

    def _query_positions(self, code):
        ret, data = self.trade_ctx.position_list_query(
            code=code, refresh_cache=True, **self._account_kwargs())
        if ret != 0:
            raise BrokerStateError(f"position_list_query failed: {data}")
        return [row for row in _rows(data) if str(row.get("code", "")) == code]

    def position_snapshot(self, code):
        rows = self._query_positions(code)
        nonzero = []
        for row in rows:
            if abs(float(row.get("qty", 0.0) or 0.0)) > 0:
                nonzero.append(row)
        if not nonzero:
            return PositionSnapshot(0.0, 0.0)
        if len(nonzero) != 1:
            raise BrokerStateError(
                f"ambiguous Futu position for {code}: {len(nonzero)} nonzero rows")
        row = nonzero[0]
        side = str(row.get("position_side", ""))
        if side not in ("LONG", "SHORT"):
            raise BrokerStateError(f"unknown Futu position side {side!r} for {code}")
        qty = abs(float(row.get("qty", 0.0)))
        size = qty if side == "LONG" else -qty
        closeable = abs(float(row.get("can_sell_qty", qty) or 0.0))
        position_id = row.get("position_id")
        if position_id in ("", "N/A"):
            position_id = None
        return PositionSnapshot(size, closeable, position_id)

    def position_size(self, code):
        return self.position_snapshot(normalize_contract_code(code)).size

    def get_position_size_with_retry(self, code, sell=False, cover=False):
        snapshot = self.position_snapshot(code)
        if (sell or cover) and snapshot.size == 0:
            for _ in range(2):
                self.sleep_fn(0.1)
                snapshot = self.position_snapshot(code)
        return snapshot

    def _query_orders(self, code=""):
        ret, data = self.trade_ctx.order_list_query(
            code=code, refresh_cache=True, **self._account_kwargs())
        if ret != 0:
            raise BrokerStateError(f"order_list_query failed: {data}")
        return _rows(data)

    @staticmethod
    def _is_open(row):
        return _status(row) in OPEN_STATUSES

    @staticmethod
    def _is_adapter_order(row, code, group_id=None):
        remark = str(row.get("remark", "") or "")
        group_match = remark.startswith("FUTU:")
        if group_id is not None:
            group_match = remark.startswith(f"FUTU:{group_id}:")
        return str(row.get("code", "")) == code and group_match

    def log_order_status(self, code=""):
        for row in self._query_orders(code):
            self._event(
                "orderSnapshot", code=row.get("code", ""),
                orderId=str(row.get("order_id", "")), status=_status(row),
                dealtQty=_dealt(row), avgPrice=row.get("dealt_avg_price", 0.0))

    def _cancel_order_id(self, order_id):
        if not order_id:
            return False
        ret, data = self.trade_ctx.modify_order(
            CANCEL, str(order_id), 0, 0, **self._account_kwargs())
        if ret != 0:
            self.last_error = f"cancel failed for {order_id}: {data}"
            self._set_reconciliation(self.last_error)
            return False
        self._event("cancelAccepted", orderId=str(order_id))
        return True

    def _wait_order_terminal(self, order_id, timeout_sec=None):
        timeout = self.cancel_timeout_sec if timeout_sec is None else float(timeout_sec)
        deadline = self.clock() + timeout
        while True:
            rows = [row for row in self._query_orders()
                    if str(row.get("order_id", "")) == str(order_id)]
            if rows and _status(rows[0]) in TERMINAL_STATUSES:
                return True
            if self.clock() >= deadline:
                self._set_reconciliation(f"cancellation not terminal for {order_id}")
                return False
            self.sleep_fn(0.05)

    def cancel_pending_order(self, code):
        code = normalize_contract_code(code)
        found = False
        complete = True
        for row in self._query_orders(code):
            if self._is_adapter_order(row, code) and self._is_open(row):
                found = True
                complete = self._cancel_order_id(str(row["order_id"])) and complete
        if complete:
            for row in self._query_orders(code):
                if self._is_adapter_order(row, code) and self._is_open(row):
                    complete = self._wait_order_terminal(str(row["order_id"])) and complete
        self.last_cancel_found = found
        self.last_cancel_complete = complete
        return complete

    def _wait_flat(self, code, timeout_sec=None):
        timeout = self.cancel_timeout_sec if timeout_sec is None else float(timeout_sec)
        deadline = self.clock() + timeout
        while True:
            if self.position_snapshot(code).size == 0:
                return True
            if self.clock() >= deadline:
                self._set_reconciliation(f"position not flat after exit for {code}")
                return False
            self.sleep_fn(0.05)

    def enqueue_order_event(self, event):
        copied = json.loads(json.dumps(_row_dict(event), default=str))
        with self._callback_lock:
            self._callback_queue.append(copied)

    def process_callbacks(self):
        processed = 0
        while True:
            with self._callback_lock:
                if not self._callback_queue:
                    break
                event = self._callback_queue.pop(0)
            self._apply_order_event(event)
            processed += 1
        return processed

    def sync_from_broker(self, code=None):
        for row in self._query_orders(code or ""):
            remark = str(row.get("remark", "") or "")
            if remark.startswith("FUTU:"):
                self._apply_order_event(row)
        for group in list(self.order_groups.values()):
            if group.active and (code is None or group.code == code):
                self._reconcile_group(group)

    def process_order_timeouts(self):
        now = self.clock()
        processed = 0
        for group in list(self.order_groups.values()):
            if not group.active or group.state in (
                    RECONCILIATION_REQUIRED, FLAT_RECONCILED, "EXITING", "CANCELLING"):
                continue
            if group.parent_status == "FILLED_ALL" or now < group.deadline:
                continue
            processed += 1
            if group.parent_order_id and not self._cancel_order_id(group.parent_order_id):
                self._set_reconciliation("parent timeout cancellation failed", group)
                continue
            if group.parent_order_id and not self._wait_order_terminal(group.parent_order_id):
                self._set_reconciliation("parent timeout not terminal", group)
                continue
            if not group.parent_status.startswith("FILLED"):
                group.parent_status = "CANCELLED_ALL"
            self._reconcile_group(group)
        return processed

    def supervise_once(self):
        if not self.supervised:
            raise RuntimeError(
                "supervise_once requires AutoTrade(supervised=True); construct "
                "the persistent adapter explicitly before placing entries")
        callbacks = self.process_callbacks()
        timeouts = self.process_order_timeouts()
        return {"callbacks": callbacks, "timeouts": timeouts}

    def _submit_order(self, *, code, side, order_type, qty, price,
                      time_in_force, role, group=None, aux_price=None,
                      position_id=None):
        group_id = group.group_id if group is not None else ""
        remark = _remark(group_id, role) if group is not None else (
            _remark(_new_group_id(), "EXIT"))
        kwargs = {
            "price": float(price), "qty": float(qty), "code": code,
            "trd_side": side, "order_type": order_type,
            "trd_env": self.trd_env, "acc_id": self.acc_id,
            "remark": remark, "time_in_force": time_in_force,
            "aux_price": aux_price,
        }
        if position_id is not None:
            kwargs["position_id"] = position_id
        self._event(
            "submitRequest", code=code, groupId=group_id, role=role,
            side=side, orderType=order_type, qty=float(qty), price=float(price),
            auxPrice=aux_price, timeInForce=time_in_force)
        try:
            ret, data = self.trade_ctx.place_order(**kwargs)
        except Exception as exc:
            result = OperationResult(
                False, group_id=group_id, role=role,
                status="SUBMISSION_UNKNOWN", error=str(exc), unknown=True)
            if group is not None:
                self._set_reconciliation(result.error, group)
            else:
                self._set_reconciliation(result.error)
            return self._set_last(result)
        order_id = _extract_order_id(data) if ret == 0 else ""
        if ret != 0:
            result = OperationResult(
                False, group_id=group_id, role=role,
                status="REJECTED", error=str(data))
            if group is not None:
                group.last_error = result.error
                if role == "PARENT":
                    group.state = "REJECTED"
                    group.active = False
                self._persist_groups()
            return self._set_last(result)
        if not order_id:
            result = OperationResult(
                False, group_id=group_id, role=role,
                status="SUBMISSION_UNKNOWN", error="RET_OK without an order ID",
                unknown=True)
            if group is not None:
                self._set_reconciliation(result.error, group)
            else:
                self._set_reconciliation(result.error)
            return self._set_last(result)
        result = OperationResult(
            True, order_id=order_id, group_id=group_id,
            role=role, status="ACCEPTED")
        if group is not None:
            if role == "PARENT":
                group.parent_order_id = order_id
                group.parent_status = "SUBMITTED"
                group.state = "PARENT_WORKING"
            elif role == "STOP":
                group.stop_order_id = order_id
                group.stop_status = "SUBMITTED"
                group.protected_qty = float(qty)
            elif role == "PROFIT":
                group.profit_order_id = order_id
                group.profit_status = "SUBMITTED"
            self._persist_groups()
        self._event(
            "submitAccepted", code=code, groupId=group_id, role=role,
            orderId=order_id, remark=remark)
        return self._set_last(result)

    def _modify_protection(self, group, role, order_id, qty):
        is_stop = role == "STOP"
        price = group.stop_limit_price if is_stop and group.stop_limit_price > 0 else 0.0
        aux_price = group.stop_price if is_stop else None
        try:
            ret, data = self.trade_ctx.modify_order(
                "NORMAL", order_id, float(qty), float(price),
                aux_price=aux_price, **self._account_kwargs())
        except Exception as exc:
            self._set_reconciliation(f"modify {role} unknown: {exc}", group)
            return False
        if ret != 0:
            self._set_reconciliation(f"modify {role} failed: {data}", group)
            return False
        if is_stop:
            group.protected_qty = float(qty)
        self._event(
            "protectionModified", groupId=group.group_id, role=role,
            orderId=order_id, qty=float(qty))
        self._persist_groups()
        return True

    def _start_entry(self, code, direction, quantity, parent_price,
                     stop_price, profit_price, stop_limit_price,
                     timeout_sec, reversal=False):
        if not self.supervised:
            return self._set_last(OperationResult(
                False, status="SUPERVISION_REQUIRED",
                error="doTrade0 entries require AutoTrade(supervised=True) and a callback/timeout loop"))
        if self.reconciliation_required:
            return self._set_last(OperationResult(
                False, status=RECONCILIATION_REQUIRED,
                error="new entries are blocked pending broker reconciliation"))
        if any(group.active and group.code == code for group in self.order_groups.values()):
            return self._set_last(OperationResult(
                False, status="ACTIVE_GROUP",
                error=f"an active order group already exists for {code}"))
        required_stop = "stop_limit" if stop_limit_price > 0 and not reversal else "stop"
        if not self.supports(required_stop):
            return self._set_last(OperationResult(
                False, status="CAPABILITY_UNAVAILABLE",
                error=f"{required_stop} is unavailable in {self.trd_env}"))
        if not self.supports("gtc"):
            return self._set_last(OperationResult(
                False, status="CAPABILITY_UNAVAILABLE",
                error=f"GTC protective orders are unavailable in {self.trd_env}"))
        created = self.clock()
        group = OrderGroup(
            group_id=_new_group_id(), code=code, direction=direction,
            quantity=int(quantity), parent_price=float(parent_price),
            stop_price=float(stop_price), profit_price=float(profit_price),
            stop_limit_price=float(stop_limit_price),
            timeout_sec=float(timeout_sec), created_at=created,
            deadline=created + float(timeout_sec), state="PARENT_SUBMITTING")
        self.order_groups[group.group_id] = group
        self._persist_groups()
        return self._submit_order(
            code=code, side=direction,
            order_type=MARKET if parent_price == 0.0 else NORMAL,
            qty=int(quantity), price=parent_price,
            time_in_force=DAY, role="PARENT", group=group)

    def _apply_order_event(self, event):
        remark = str(event.get("remark", "") or "")
        parts = remark.split(":")
        if len(parts) != 3 or parts[0] != "FUTU":
            return
        group = self.order_groups.get(parts[1])
        if group is None:
            return
        role = parts[2]
        order_id = str(event.get("order_id", "") or "")
        status = _status(event)
        dealt = _dealt(event)
        if role == "PARENT":
            if order_id:
                group.parent_order_id = order_id
            group.parent_status = status
            previous = group.dealt_qty
            group.dealt_qty = max(group.dealt_qty, dealt)
            if group.dealt_qty > previous:
                self._protect_group(group)
        elif role == "STOP":
            if order_id:
                group.stop_order_id = order_id
            group.stop_status = status
            group.stop_dealt_qty = max(group.stop_dealt_qty, dealt)
        elif role == "PROFIT":
            if order_id:
                group.profit_order_id = order_id
            group.profit_status = status
            group.profit_dealt_qty = max(group.profit_dealt_qty, dealt)
        else:
            return
        self._event(
            "orderEvent", groupId=group.group_id, role=role,
            orderId=order_id, status=status, dealtQty=dealt)
        self._persist_groups()
        if group.stop_dealt_qty > 0 or group.profit_dealt_qty > 0:
            self._handle_oco(group)
        elif role == "PARENT" and status in TERMINAL_STATUSES:
            self._reconcile_group(group)

    def _protect_group(self, group):
        if not group.active or group.state in (
                RECONCILIATION_REQUIRED, "EXITING", "CANCELLING", FLAT_RECONCILED):
            return
        target = float(group.dealt_qty)
        if target <= 0:
            return
        group.state = "PROTECTING_PARTIAL"
        if group.stop_order_id and group.protected_qty < target:
            if not self._modify_protection(
                    group, "STOP", group.stop_order_id, target):
                return
        elif not group.stop_order_id:
            stop_type = STOP_LIMIT if group.stop_limit_price > 0 else STOP
            stop_price = group.stop_limit_price if stop_type == STOP_LIMIT else 0.0
            result = self._submit_order(
                code=group.code,
                side=SELL if group.direction == BUY else BUY,
                order_type=stop_type, qty=target, price=stop_price,
                aux_price=group.stop_price, time_in_force=GTC,
                role="STOP", group=group)
            if not result.accepted:
                self._set_reconciliation(
                    f"protective STOP was not accepted: {result.error}", group)
                return
        if group.profit_price > 0:
            if group.profit_order_id:
                if not self._modify_protection(
                        group, "PROFIT", group.profit_order_id, target):
                    return
            else:
                result = self._submit_order(
                    code=group.code,
                    side=SELL if group.direction == BUY else BUY,
                    order_type=NORMAL, qty=target, price=group.profit_price,
                    time_in_force=GTC, role="PROFIT", group=group)
                if not result.accepted:
                    self._set_reconciliation(
                        f"profit order was not accepted: {result.error}", group)
                    return
        if group.protected_qty >= target and (
                group.profit_price <= 0 or group.profit_order_id):
            group.state = "PROTECTED_WORKING"
        self._persist_groups()

    def _handle_oco(self, group):
        if not group.active:
            return
        group.state = "EXITING"
        complete = True
        for row in self._query_orders(group.code):
            if self._is_adapter_order(row, group.code, group.group_id) and self._is_open(row):
                order_id = str(row["order_id"])
                complete = self._cancel_order_id(order_id) and complete
                complete = self._wait_order_terminal(order_id) and complete
        if not complete:
            self._set_reconciliation("OCO cancellation/reconciliation failed", group)
            return
        self._reconcile_group(group)

    def _reconcile_group(self, group):
        if not group.active:
            return
        try:
            snapshot = self.position_snapshot(group.code)
            rows = [row for row in self._query_orders(group.code)
                    if self._is_adapter_order(row, group.code, group.group_id)]
        except Exception as exc:
            self._set_reconciliation(f"group reconciliation failed: {exc}", group)
            return
        open_rows = [row for row in rows if self._is_open(row)]
        exposure = abs(snapshot.size)
        if snapshot.size == 0:
            if open_rows:
                group.state = "CANCELLING"
            else:
                group.state = FLAT_RECONCILED
                group.active = False
        elif group.stop_dealt_qty > 0 or group.profit_dealt_qty > 0:
            group.state = "EXITING"
        elif group.stop_order_id and group.protected_qty >= exposure:
            group.state = "PROTECTED_WORKING"
        elif group.dealt_qty > 0:
            self._set_reconciliation(
                f"exposure {exposure} exceeds accepted protection {group.protected_qty}",
                group)
            return
        self._persist_groups()
        if not any(
                other.active and other.state == RECONCILIATION_REQUIRED
                for other in self.order_groups.values()):
            self.reconciliation_required = False

    def _plain_exit(self, code, side, quantity, price, is_market,
                    expected_position_sign, position_id=None):
        if not self.cancel_pending_order(code):
            return self._set_last(OperationResult(
                False, status="CANCELLATION_INCOMPLETE",
                error="pending adapter orders are not terminal"))
        snapshot = self.position_snapshot(code)
        if expected_position_sign > 0 and snapshot.size <= 0:
            return self._set_last(OperationResult(
                False, status="POSITION_CHANGED", error="no confirmed long position to sell"))
        if expected_position_sign < 0 and snapshot.size >= 0:
            return self._set_last(OperationResult(
                False, status="POSITION_CHANGED", error="no confirmed short position to cover"))
        expected_qty = abs(snapshot.size)
        if snapshot.closeable_qty != expected_qty:
            self._set_reconciliation(
                f"closeable quantity {snapshot.closeable_qty} != position {expected_qty}")
            return self._set_last(OperationResult(
                False, status="CLOSEABLE_QUANTITY_MISMATCH",
                error="full exit quantity is not closeable"))
        if int(quantity) != int(expected_qty):
            return self._set_last(OperationResult(
                False, status="POSITION_CHANGED",
                error=f"position quantity changed from {quantity} to {expected_qty}"))
        return self._submit_order(
            code=code, side=side, order_type=MARKET if is_market else NORMAL,
            qty=int(expected_qty), price=0.0 if is_market else price,
            time_in_force=DAY, role="EXIT", position_id=snapshot.position_id)


def _validate_quantity(value):
    try:
        quantity = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("num_contracts must be a positive integer") from exc
    if not math.isfinite(quantity) or quantity <= 0 or not quantity.is_integer():
        raise ValueError("num_contracts must be a positive integer")
    return int(quantity)


def _price_plan(buy_entry, short_entry, limit_price, stop_loss_price,
                profit_take_price, tick, entry_slippage_ticks,
                stop_slippage_ticks):
    limit_buy = limit_price + entry_slippage_ticks * tick
    limit_sell = limit_price - entry_slippage_ticks * tick
    raw_stop = float(stop_loss_price)
    stop = raw_stop
    profit = float(profit_take_price)
    stop_limit = 0.0
    if buy_entry:
        stop = AutoTrade.get_nearest_round_to_price(stop, tick, 3)
        if profit > 0:
            profit = AutoTrade.get_nearest_round_to_price(profit, tick, 2)
        if stop_slippage_ticks >= 1:
            stop_limit = AutoTrade.get_nearest_round_to_price(
                raw_stop - stop_slippage_ticks * tick, tick, 3)
    elif short_entry:
        stop = AutoTrade.get_nearest_round_to_price(stop, tick, 2)
        if profit > 0:
            profit = AutoTrade.get_nearest_round_to_price(profit, tick, 3)
        if stop_slippage_ticks >= 1:
            stop_limit = AutoTrade.get_nearest_round_to_price(
                raw_stop + stop_slippage_ticks * tick, tick, 2)
    return {
        "buy": AutoTrade._round_child_price(limit_buy, tick),
        "sell": AutoTrade._round_child_price(limit_sell, tick),
        "stop": stop, "profit": profit, "stop_limit": stop_limit,
    }


def doTrade0(auto_trade, contract, buy, sell, short, cover, limit_price,
             stop_loss_price, profit_take_price, num_contracts,
             ib_controller_tick_size, is_intra_day, is_mkt_order,
             max_num_tick_size4_buy_short_slippage,
             max_num_tick_size4_stp_lmt_order_slippage, symbol_type,
             *, port=11111, host="127.0.0.1", trd_env=SIMULATE,
             acc_id=0, acc_index=0, security_firm="FUTUSECURITIES",
             trd_market="US", connect_retries=3, connect_sleep_sec=2,
             orderTimeoutSec=300):
    """Place a supervised Futu order action; return 1 on accepted progress, else 0."""
    del is_intra_day
    if auto_trade is None:
        auto_trade = AutoTrade(
            host=host, port=port, symbol_type=symbol_type, trd_env=trd_env,
            acc_id=acc_id, acc_index=acc_index, security_firm=security_firm,
            trd_market=trd_market, supervised=False)
    if not isinstance(auto_trade, AutoTrade):
        raise TypeError("auto_trade must be a Futu AutoTrade or None")
    with auto_trade._operation_lock:
        try:
            code = normalize_contract_code(contract)
            quantity = _validate_quantity(num_contracts)
            tick = float(ib_controller_tick_size) / 10000.0
            if not math.isfinite(tick) or tick <= 0:
                raise ValueError("ib_controller_tick_size must produce a positive tick")
            for name, value in (
                    ("limit_price", limit_price), ("stop_loss_price", stop_loss_price),
                    ("profit_take_price", profit_take_price)):
                if not math.isfinite(float(value)):
                    raise ValueError(f"{name} must be finite")
            if float(limit_price) <= 0:
                raise ValueError("limit_price must be positive")
            if float(profit_take_price) < 0:
                raise ValueError("profit_take_price must be zero or positive")
            if float(orderTimeoutSec) <= 0:
                raise ValueError("orderTimeoutSec must be positive")
            flags = {name: bool(value) for name, value in (
                ("buy", buy), ("sell", sell), ("short", short), ("cover", cover))}
            active = {name for name, enabled in flags.items() if enabled}
            allowed = [
                {"buy"}, {"sell"}, {"short"}, {"cover"},
                {"buy", "cover"}, {"short", "sell"},
            ]
            if active not in allowed:
                auto_trade._set_last(OperationResult(
                    False, status="INVALID_SIGNALS",
                    error=f"unsupported signal combination: {sorted(active)}"))
                return 0
            if symbol_type != auto_trade.symbol_type:
                auto_trade._set_last(OperationResult(
                    False, status="CONTEXT_MISMATCH",
                    error="symbol_type does not match AutoTrade context"))
                return 0
            if not auto_trade.ensure_connected(
                    host, port, retries=connect_retries,
                    sleep_sec=connect_sleep_sec):
                return 0
            buy_entry = "buy" in active
            short_entry = "short" in active
            if (buy_entry or short_entry) and float(stop_loss_price) <= 0:
                auto_trade._set_last(OperationResult(
                    False, status="INVALID_STOP",
                    error="new entries require a positive protective stop"))
                return 0
            if not is_mkt_order:
                if buy_entry and stop_loss_price >= limit_price:
                    auto_trade._set_last(OperationResult(
                        False, status="INVALID_STOP",
                        error="BUY stop_loss_price must be below limit_price"))
                    return 0
                if short_entry and stop_loss_price <= limit_price:
                    auto_trade._set_last(OperationResult(
                        False, status="INVALID_STOP",
                        error="SHORT stop_loss_price must be above limit_price"))
                    return 0
            plan = _price_plan(
                buy_entry, short_entry, float(limit_price), float(stop_loss_price),
                float(profit_take_price), tick,
                float(max_num_tick_size4_buy_short_slippage),
                float(max_num_tick_size4_stp_lmt_order_slippage))
            snapshot = auto_trade.get_position_size_with_retry(
                code, sell="sell" in active, cover="cover" in active)
            auto_trade.log_order_status(code)
            accepted = False
            if active == {"sell"} and snapshot.size > 0:
                result = auto_trade._plain_exit(
                    code, SELL, abs(snapshot.size), plan["sell"], is_mkt_order, 1)
                accepted = result.accepted
            elif active == {"cover"} and snapshot.size < 0:
                result = auto_trade._plain_exit(
                    code, BUY, abs(snapshot.size), plan["buy"], is_mkt_order, -1)
                accepted = result.accepted
            elif active in ({"buy"}, {"short"}) and snapshot.size == 0:
                direction = BUY if buy_entry else SELL
                parent_price = 0.0 if is_mkt_order else plan["buy" if buy_entry else "sell"]
                result = auto_trade._start_entry(
                    code, direction, quantity, parent_price, plan["stop"],
                    plan["profit"], plan["stop_limit"], float(orderTimeoutSec))
                accepted = result.accepted
            elif active in ({"buy", "cover"}, {"short", "sell"}):
                direction = BUY if buy_entry else SELL
                expected_sign = -1 if buy_entry else 1
                if snapshot.size * expected_sign > 0:
                    exit_side = BUY if buy_entry else SELL
                    exit_result = auto_trade._plain_exit(
                        code, exit_side, abs(snapshot.size),
                        plan["buy" if buy_entry else "sell"], is_mkt_order,
                        expected_sign)
                    accepted = exit_result.accepted
                    if accepted and auto_trade._wait_flat(code):
                        for old_group in list(auto_trade.order_groups.values()):
                            if old_group.active and old_group.code == code:
                                auto_trade._reconcile_group(old_group)
                        parent_price = 0.0 if is_mkt_order else plan["buy" if buy_entry else "sell"]
                        auto_trade._start_entry(
                            code, direction, quantity, parent_price, plan["stop"],
                            plan["profit"], 0.0, float(orderTimeoutSec), reversal=True)
            auto_trade.ibvar_qta = max(20 + (-1 if accepted and (buy_entry or short_entry) else 0), 0)
            auto_trade._event(
                "doTrade0", code=code, signals=sorted(active), accepted=accepted,
                position=snapshot.size, prices=plan)
            return 1 if accepted else 0
        except (ValueError, BrokerStateError) as exc:
            auto_trade._set_last(OperationResult(
                False, status="VALIDATION_OR_BROKER_STATE", error=str(exc)))
            return 0
        finally:
            auto_trade.semaphore1 = 0


def do_trade_future0(auto_trade, contract, buy, sell, short, cover, limit_price,
                     stop_loss_price, profit_take_price, num_contracts,
                     ib_controller_tick_size, is_intra_day, is_mkt_order,
                     max_num_tick_size4_buy_short_slippage,
                     max_num_tick_size4_stp_lmt_order_slippage,
                     orderTimeoutSec=300, **kwargs):
    return doTrade0(
        auto_trade, contract, buy, sell, short, cover, limit_price,
        stop_loss_price, profit_take_price, num_contracts,
        ib_controller_tick_size, is_intra_day, is_mkt_order,
        max_num_tick_size4_buy_short_slippage,
        max_num_tick_size4_stp_lmt_order_slippage, 1,
        orderTimeoutSec=orderTimeoutSec, **kwargs)


def do_trade_stock0(auto_trade, contract, buy, sell, short, cover, limit_price,
                    stop_loss_price, profit_take_price, num_contracts,
                    ib_controller_tick_size, is_intra_day, is_mkt_order,
                    max_num_tick_size4_buy_short_slippage,
                    max_num_tick_size4_stp_lmt_order_slippage,
                    orderTimeoutSec=300, **kwargs):
    return doTrade0(
        auto_trade, contract, buy, sell, short, cover, limit_price,
        stop_loss_price, profit_take_price, num_contracts,
        ib_controller_tick_size, is_intra_day, is_mkt_order,
        max_num_tick_size4_buy_short_slippage,
        max_num_tick_size4_stp_lmt_order_slippage, 2,
        orderTimeoutSec=orderTimeoutSec, **kwargs)
