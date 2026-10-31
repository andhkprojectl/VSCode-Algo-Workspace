"""Check IB reqMktData and reqRealTimeBars for the current CME ES future.

Usage: python S4003_test1.py
Connects to TWS on port 7497 and places no orders. NUM_BARS controls the
number of 5-second real-time bars displayed.
"""

import sys
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from ib_insync import IB, ContFuture, Future

HOST = "127.0.0.1"
PORT = 7497
CLIENT_ID = 101
SYMBOL = "ES"
EXCHANGE = "CME"
NUM_BARS = 10
BAR_SIZE_SECONDS = 5
SNAPSHOT_WAIT_SECONDS = 5
REALTIME_TIMEOUT_SECONDS = 90
ET = ZoneInfo("America/New_York")


def current_es_contract(ib):
    continuous = ContFuture(SYMBOL, EXCHANGE)
    ib.qualifyContracts(continuous)
    contract = Future(localSymbol=continuous.localSymbol, exchange=EXCHANGE)
    ib.qualifyContracts(contract)
    return contract


def format_value(value):
    return "N/A" if value is None else str(value)


def main():
    ib = IB()
    errors = []
    permission_errors = []

    def on_error(req_id, error_code, error_string, contract=None):
        errors.append((req_id, error_code, error_string))
        print(f"IB_ERROR reqId={req_id} code={error_code}: {error_string}", flush=True)
        if error_code == 420:
            permission_errors.append(error_string)

    try:
        ib.errorEvent += on_error
        ib.connect(HOST, PORT, clientId=CLIENT_ID, timeout=10)
        contract = current_es_contract(ib)
        print(f"Connected: {HOST}:{PORT}")
        print(f"Symbol: {contract.localSymbol}")
        print(f"Contract month: {contract.lastTradeDateOrContractMonth}")
        print(f"Request datetime (ET): {datetime.now(ET).isoformat(timespec='seconds')}")

        print("\n--- reqMktData snapshot ---")
        ticker = ib.reqMktData(contract, "", True, False)
        ib.sleep(SNAPSHOT_WAIT_SECONDS)
        print(f"Symbol: {contract.localSymbol}")
        print(f"Snapshot datetime: {format_value(ticker.time)}")
        print(f"Market data type: {format_value(getattr(ticker, 'marketDataType', None))}")
        print(f"Last: {format_value(ticker.last)}")
        print(f"Bid: {format_value(ticker.bid)}")
        print(f"Ask: {format_value(ticker.ask)}")
        print(f"Close: {format_value(ticker.close)}")
        print(f"Volume: {format_value(ticker.volume)}")

        print(f"\n--- reqRealTimeBars: last {NUM_BARS} x {BAR_SIZE_SECONDS}-second bars ---")
        bars = ib.reqRealTimeBars(contract, BAR_SIZE_SECONDS, "TRADES", False)
        bars.updateEvent += lambda updated, has_new_bar: print(
            f"Bar received: {len(updated)}/{NUM_BARS}; "
            f"time={updated[-1].time}; hasNewBar={has_new_bar}", flush=True)

        started = time.monotonic()
        while (len(bars) < NUM_BARS and not permission_errors
               and time.monotonic() - started < REALTIME_TIMEOUT_SECONDS):
            ib.sleep(1)

        if len(bars) < NUM_BARS:
            print(
                f"ERROR: reqRealTimeBars returned {len(bars)} of {NUM_BARS} bars. "
                "See IB_ERROR messages above.")
            return 1

        selected = list(bars)[-NUM_BARS:]
        from_dt = selected[0].time.astimezone(ET)
        to_dt = selected[-1].time.astimezone(ET)
        print(f"Symbol: {contract.localSymbol}")
        print(f"From datetime (ET): {from_dt.isoformat()}")
        print(f"To datetime (ET): {to_dt.isoformat()}")
        print("symbolName,datetime,open,high,low,close,volume")
        for bar in selected:
            bar_dt = bar.time.astimezone(ET).isoformat()
            print(
                f"{contract.localSymbol},{bar_dt},{bar.open_},{bar.high},"
                f"{bar.low},{bar.close},{bar.volume}")
        print(f"SUCCESS: retrieved {NUM_BARS} real-time bars.")
        return 0
    except Exception as exc:
        print(f"ERROR: {type(exc).__name__}: {exc}")
        return 1
    finally:
        ib.disconnect()


if __name__ == "__main__":
    sys.exit(main())
