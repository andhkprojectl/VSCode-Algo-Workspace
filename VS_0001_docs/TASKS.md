# TASKS — For whole workspace

## Phase 0 — Foundation 

- [x] T0.1 Create `config.yaml` (workspace root): global strategy configuration with section `Ingest` (T6.1). Parameter list per section follows PRD.md T6.1. Never store credentials in config.yaml; credentials stay in `VS_0002_config/.env`.

## Phase 1 — Ingest
- [x] T1.1 implement `VS_6003_GetMarketDataToDb/1min/ingest.py`: logic and function same as DB_NQ_20250101_20260702_1Min.py. When call function ibMarketData.getAllTypesTicketDataWithTimeFromIB, instead of hard code, move parameters symbolName, startDate, startTime, endDate, endTime, period1, tickerType, isConFuture, futureExpireDate, futureExchange to global configuration file `config.yaml` (workspace root), under section Ingest

## Phase 7 — CLI command py file

- [x] T7.1 Implement `ingest.py`: wrapper for ingest mode. When run this program, actually call `VS_6003_GetMarketDataToDb/1min/ingest.py`, see T6.1

- [x] T7.2 Implement `backtest.py`: Wrapper for backtesting mode. CLI arguments: `--strategy <id>`, actually call backtest file with folder prefix <id> under under folder VS_4000_strategy. E.g. When run `backtest.py` with parameter --strategy S4003, actually run file `VS_4003_20260827_ES/3 BackTest/S4003_backtest.py`

- [x] T7.3 Implement `walkforward.py`: Wrapper for walkforward mode. CLI arguments: `--strategy <id>`, actually call walkforward test file with folder prefix <id> under under folder VS_4000_strategy. E.g. When run `walkforward.py` with parameter --strategy S4003, actually run file `VS_4003_20260827_ES/4 Walk Forward Test/S4003_walkforward.py`

- [x] T7.4 Implement `lookAhead.py`: Wrapper for lookAhead mode. CLI arguments: `--strategy <id>`, actually call lookAhead test file with folder prefix <id> under under folder VS_4000_strategy. E.g. When run `lookAhead.py` with parameter --strategy S4003, actually run file `VS_4003_20260827_ES/5 OtherTest/S4003_lookAhead.py`

- [x] T7.5 Implement `monteCarlo.py`: Wrapper for monteCarlo mode. CLI arguments: `--strategy <id>`, actually call monteCarlo test file with folder prefix <id> under under folder VS_4000_strategy. E.g. When run `monteCarlo.py` with parameter --strategy S4003, actually run file `VS_4003_20260827_ES/5 OtherTest/S4003_monteCarlo.py`

- [x] T7.6 Implement `liveTrade.py`: Wrapper for liveTrade mode. CLI arguments: `--strategy <id>`, actually call liveTrade test file with folder prefix <id> under under folder VS_4000_strategy. E.g. When run `liveTrade.py` with parameter --strategy S4003, actually run file `VS_4000_strategy/VS_4003_20260827_ES/6 liveTrade/S4003_live.py`

## Phase 8 — Live Trade Signal Logging

- [x] T8.1 Enhance `VS_4000_strategy/VS_4003_20260827_ES/6 liveTrade/S4003_live.py` and its offline tests according to PRD.md FR-6:
    1. Extend the signal-log schema from 14 to 16 columns by appending `bidPrice,askPrice` after `execId`; rotate an existing file with an old header before writing the new header.
    2. After `doTrade0` returns from the requested order placement, including any entry parent and bracket stop-loss/profit-take children, and immediately before writing each `PLACE_ORDER` record, call IB `reqMktData()` for the current contract and append the current bid/ask snapshot to that record.
    3. Immediately before writing each `FILL_ORDER` record, call IB `reqMktData()` for a fresh current bid/ask snapshot and append it to that record. Quote capture must not suppress or duplicate the fill record.
    4. Track orders submitted by this strategy and detect an order that was placed, remained completely unfilled, and was later cancelled for any reason, including GTD expiry, program/Friday cancellation, or external/broker cancellation. Use IB order-status events and reconciliation after reconnect; de-duplicate terminal cancellation handling by `orderId`.
    5. Immediately before writing each cancellation record, call IB `reqMktData()` for current bid/ask. Write one `CANCELLED_ORDER` record per cancelled unfilled order with `dateTime`, `programName`, `symbolName`, `signalName`, `type=CANCELLED_ORDER`, `numContracts`, `orderId`, `execId` (empty because there was no execution), `bidPrice`, and `askPrice`; other shared-schema fields are empty. Do not create a `FILL_ORDER` or `tradeExecution` record for an unfilled cancellation.
    6. Define bounded quote retrieval and cleanup: do not wait indefinitely or leak market-data subscriptions. If bid/ask is unavailable, leave the unavailable value empty, write a debug warning, and still write the required signal-log record.
    7. Add offline acceptance coverage for the 16-column schema, quote capture before all three record types, GTD and non-GTD cancellations, bracket-child cancellations, reconnect reconciliation, duplicate-status suppression, unavailable quotes, and legacy-header rotation.


## STatus Overview
| Subsystem  | File | Progress |
| --- | --- | --- |
| VS_4003 | [TASKS/VS_4003_tasks.md](TASKS/VS_4003_tasks.md) | 17/19 |
| VS_0008_liveTrade (doTrade0 per-leg TIF + orderTimeoutSec) | done in code + offline tests | 1/1 |
| VS_0006_dataFunc (hole checker for the FR-6 data-completeness SOP) | done in code + offline tests | 1/1 |