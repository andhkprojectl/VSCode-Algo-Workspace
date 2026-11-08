"""
test_doTrade0_tif.py
====================
Offline tests for the FR-6 per-leg time-in-force rules in doTrade0:
entry parent (incl. reversal entry leg) GTD with goodTillDate = parent placement
time + orderTimeoutSec in IB's UTC format, bracket stop/profit children always
GTC, plain sell/cover exits Day. AutoTrade/IB are stubbed - no IB connection,
no real orders.
"""

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # VS_0008_liveTrade

from ibAutotrade import doTrade0  # noqa: E402

PRICE = 6000.0


class FakeIB:
    def __init__(self):
        self.orders = []

    def is_connected(self):
        return True

    def isConnected(self):
        return True

    def placeOrder(self, contract, order):
        self.orders.append(order)
        return SimpleNamespace(order=order)

    def qualifyContracts(self, contract):
        return []

    def sleep(self, seconds):
        return None


class FakeAutoTrade:
    """AutoTrade stub: connected, with a scripted position (0 = flat)."""

    def __init__(self, position=0):
        self.ib = FakeIB()
        self.position = position
        self.semaphore1 = 0
        self.ibvar_qta = 20

    def ensure_connected(self, *a, **kw):
        return True

    def write_line(self, message):
        pass

    def log_order_status(self):
        pass

    def get_rt_data(self, contract):
        return {"last": PRICE, "ask": PRICE, "bid": PRICE}

    def get_position_size_with_retry(self, symbol, sell, cover):
        return self.position

    def cancel_pending_order(self, symbol):
        return False

    @staticmethod
    def get_nearest_round_to_price(price, tick, round_type):
        return price


def call(at, timeout=300, **flags):
    params = dict(buy=0, sell=0, short=0, cover=0)
    params.update(flags)
    return doTrade0(at, SimpleNamespace(symbol="ES", conId=123),
                    limit_price=PRICE, stop_loss_price=PRICE - 50,
                    profit_take_price=PRICE + 50, num_contracts=1,
                    ib_controller_tick_size=2500, is_intra_day=True,
                    is_mkt_order=True, max_num_tick_size4_buy_short_slippage=4,
                    max_num_tick_size4_stp_lmt_order_slippage=4,
                    symbol_type=1, orderTimeoutSec=timeout, **params)


def expiry_seconds(parent):
    expiry = datetime.strptime(
        parent.goodTillDate, "%Y%m%d-%H:%M:%S").replace(tzinfo=timezone.utc)
    return (expiry - datetime.now(timezone.utc)).total_seconds()


def test_buy_entry_parent_gtd_children_gtc():
    at = FakeAutoTrade(position=0)
    assert call(at, buy=1) == 1
    parent, stop_child, profit_child = at.ib.orders
    assert parent.action == "BUY"
    assert parent.tif == "GTD"
    assert stop_child.tif == "GTC" and profit_child.tif == "GTC"
    assert expiry_seconds(parent) == pytest.approx(300, abs=5)


def test_short_entry_parent_gtd_children_gtc():
    at = FakeAutoTrade(position=0)
    assert call(at, short=1) == 1
    parent, stop_child, profit_child = at.ib.orders
    assert parent.action == "SELL"
    assert parent.tif == "GTD"
    assert stop_child.tif == "GTC" and profit_child.tif == "GTC"


def test_short_gtd_expiry_uses_utc_and_parent_placement_time():
    at = FakeAutoTrade(position=0)
    before = datetime.now(timezone.utc).replace(microsecond=0)
    assert call(at, short=1) == 1
    after = datetime.now(timezone.utc)
    expiry = datetime.strptime(
        at.ib.orders[0].goodTillDate, "%Y%m%d-%H:%M:%S").replace(tzinfo=timezone.utc)
    assert before + timedelta(seconds=300) <= expiry <= after + timedelta(seconds=300)


def test_reversal_parent_gtd_children_gtc():
    at = FakeAutoTrade(position=-1)
    assert call(at, buy=1, cover=1) == 1
    parent, stop_child, profit_child = at.ib.orders
    assert parent.action == "BUY" and parent.totalQuantity == 2
    assert parent.tif == "GTD"
    assert stop_child.tif == "GTC" and profit_child.tif == "GTC"


def test_timeout_seconds_drives_good_till_date():
    at = FakeAutoTrade(position=0)
    assert call(at, timeout=600, buy=1) == 1
    assert expiry_seconds(at.ib.orders[0]) == pytest.approx(600, abs=5)


def test_plain_sell_exit_is_day():
    at = FakeAutoTrade(position=2)
    assert call(at, sell=1) == 1
    assert at.ib.orders[0].tif == "Day"


def test_plain_cover_exit_is_day():
    at = FakeAutoTrade(position=-2)
    assert call(at, cover=1) == 1
    assert at.ib.orders[0].tif == "Day"
