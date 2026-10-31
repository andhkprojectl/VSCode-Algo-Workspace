"""
T1001_5_tif_rules.py
====================
Paper-IB verification of the FR-6 per-leg time-in-force rules in doTrade0.

Places ONE ES bracket order on the paper account (port 4002), reads back the
order fields, asserts:
  - entry parent: tif == "GTD" and goodTillDate ~= submit + orderTimeoutSec
  - bracket children: tif == "GTC"
  - plain exit (if a position was filled and is then closed): tif == "Day"
Then CANCELS all pending orders for the symbol and closes any position that
was filled, so nothing is left working at the end.

Safety: paper account only. Never run on live (4001/7496).
"""

import math
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

_HERE = Path(__file__).resolve().parent
_AUTOTRADE_DIR = _HERE.parents[2]          # VS_0008_liveTrade (ibAutotrade.py)
if str(_AUTOTRADE_DIR) not in sys.path:
    sys.path.insert(0, str(_AUTOTRADE_DIR))

from ib_insync import Future  # noqa: E402
from ibAutotrade import AutoTrade, doTrade0  # noqa: E402

ET = ZoneInfo("America/New_York")
TIMEOUT = 300


def live_price(auto_trade, contract):
    rt = auto_trade.get_rt_data(contract)
    for v in (rt["last"], rt["ask"], rt["bid"]):
        if v is not None and not math.isnan(v) and v > 0:
            return float(v)
    mid = (rt["bid"] + rt["ask"]) / 2
    if not math.isnan(mid) and mid > 0:
        return float(mid)
    raise RuntimeError("no valid delayed quote received for pricing")


def show_orders(at, label):
    rows = []
    for tr in at.ib.openTrades():
        o = tr.order
        rows.append({"id": o.orderId, "action": o.action, "type": o.orderType,
                     "tif": o.tif, "goodTillDate": o.goodTillDate,
                     "parentId": o.parentId,
                     "status": tr.orderStatus.status})
    print(f"open orders ({label}):")
    for r in rows:
        print("  ", r)
    return rows


def main():
    at = AutoTrade(host="127.0.0.1", port=4002, client_id=1, auto_connect=False)
    if not at.ensure_connected():
        print("ERROR: cannot connect IB paper after retries")
        return 1

    contract = Future("ES", "202612", "CME")
    at.ib.qualifyContracts(contract)
    price = live_price(at, contract)
    print(f"pricing from live price = {price}")

    rs = doTrade0(at, contract, 1, 0, 0, 0, price, price - 50, price + 50,
                  1, 2500, True, True, 4, 4, 1, orderTimeoutSec=TIMEOUT)
    print(f"doTrade0(buy) returned {rs}")
    rows = show_orders(at, "after buy bracket")

    failures = []
    parents = [r for r in rows if r["parentId"] == 0]
    children = [r for r in rows if r["parentId"] != 0]
    for p in parents:
        if p["tif"] != "GTD":
            failures.append(f"parent tif is {p['tif']}, expected GTD")
        try:
            expiry = datetime.strptime(p["goodTillDate"], "%Y%m%d %H:%M:%S")
            delta = (expiry - datetime.now(ET).replace(tzinfo=None)).total_seconds()
            if not (0 <= delta <= TIMEOUT + 120):
                failures.append(f"goodTillDate delta {delta:.0f}s outside 0..{TIMEOUT + 120}s")
        except Exception as e:
            failures.append(f"goodTillDate parse error: {e}")
    for c in children:
        if c["tif"] != "GTC":
            failures.append(f"child tif is {c['tif']}, expected GTC")
    if not parents:
        failures.append("no entry parent order found")

    # cleanup: cancel every pending order for the symbol
    at.cancel_pending_order("ES")
    size = at.position_size("ES")
    print(f"position size after bracket + cancel: {size}")

    if size != 0:
        rs2 = doTrade0(at, contract, 0, 1, 0, 0, price, price - 50, price + 50,
                       1, 2500, True, True, 4, 4, 1, orderTimeoutSec=TIMEOUT)
        print(f"doTrade0(sell to flatten) returned {rs2}")
        exit_rows = show_orders(at, "after flatten sell")
        for r in exit_rows:
            if r["action"] == "SELL" and r["tif"] != "Day":
                failures.append(f"exit tif is {r['tif']}, expected Day")
        at.cancel_pending_order("ES")
        size = at.position_size("ES")
        print(f"position size after flatten + cancel: {size}")
        if size != 0:
            failures.append(f"position not flat after cleanup: {size}")
    else:
        print("no fill on the bracket (market closed/quiet) - exit TIF covered by offline tests")

    show_orders(at, "final (should be empty)")
    if failures:
        print("TIF VERIFICATION FAILED:")
        for f in failures:
            print("  -", f)
        return 1
    print("TIF VERIFICATION PASSED: parent GTD + goodTillDate, children GTC, cleanup done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
