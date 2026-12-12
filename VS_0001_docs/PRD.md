# PRD — Multi-Strategy Algo Trading System

## 1. Objective

Automated trading system for multiple strategies; each strategy trades its own symbols, timeframe and broker configuration.
Market data comes from Interactive Brokers (IB) via the TWS/Gateway API.
The system supports 5 modes: data ingestion, backtesting, walk-forward test, other test, and live trading.
Some files already exist in the workspace. Keep files unchanged if their names are not specified in the project structure.

This PRD owns requirements shared by all strategies. A strategy's design document owns its concrete file names, signal formulas, parameter mappings, paths, session calendar and strategy-specific acceptance evidence.

## 2. Modes

| Mode | Trigger | Data source |
| --- | --- | --- |
| Ingest | `ingest.py` | IB `reqHistoricalData` |
| Backtest | `backtest.py` | Local DB |
| Walk-forward | `walkforward.py` | Local DB |
| lookAhead | `lookAhead.py` | Local DB |
| monteCarlo | `monteCarlo.py` | Local DB |
| Live | `liveTrade.py` | IB `reqHistoricalData` + `keepUpToDate=True` + Local DB |

## 3. Functional Requirements

### FR-1 Data Ingestion (non-live)

- Connect to IB TWS/Gateway (paper account first).
- Use multiple programs; each program gets its own symbol name, start date, end date and timeframe (for example 1min or 5min).
- Each program has a section in `config.yaml` with its own parameters, including symbol name, start date, end date, timeframe and output table name.
- Save data to MariaDB under `VS_0006_dataFunc/VS_6003_GetMarketDataToDb`.
- Bar timestamp contract (`datetime1`, all ticker tables):
    - Every bar timestamp is the bar OPEN time stored as naive US/Eastern (America/New_York) wall-clock time, with second precision and no timezone suffix.
    - Ingestion fetches with `formatDate=2` (UTC) and converts UTC -> ET -> timezone-naive before saving (`ibMarketData.py`). Readers must treat the values as ET-naive and must not re-convert or reinterpret them as UTC.
    - "Trading day" everywhere (walk-forward windows, live evaluation and daily counters) means the ET calendar date (YYYY-MM-DD) of `datetime1`, not the exchange session date.
    - Exchange maintenance breaks, weekends and holidays follow the calendar specified by the strategy design. No synthetic bars are created for periods with no trading.
    - `formatDate=1` is used only for the live-stream request; do not copy it into ingestion, which uses `formatDate=2` plus conversion.
- Check data integrity between the start and end dates. A duplicate bar has the same datetime and symbol in a table; remove the latest duplicate record.
- Ingestion provides the hole checker used by the FR-6 data-completeness SOP. Given symbol, table and window, it reports missing bars according to the FR-1 timestamp rules and the strategy's exchange calendar, and can be rerun after filling.
- Run `ingest.py`.

### FR-2 Strategy Framework

- Support multiple strategies, each with its own folder under `VS_4000_strategy`.
- Strategy folder name pattern: `VS_4XXX_<YYYYMMDD>_<SYMBOL_NAME>`.
- Preliminary-test programs belong in `1 Prelimary Test`; existing files in that folder can remain unchanged.
- The strategy file belongs in `2 Strategy`, follows `S4XXX_strategy.py`, and contains only one class named `strategyS4XXX`.
- Backtest, walk-forward, other-test and live-trade programs call the strategy class to trigger trading signals.
- Supported signals are BUY, SELL, SHORT, COVER and HOLD; long and short trading are both supported.
- Parameters passed to the strategy include symbol name, start date, end date, timeframe and position size.
- Store parameters in the strategy folder's `config.yaml`; pass testing or live data to the strategy class for analysis.
- Concrete strategy identities, class names and file paths are listed in each strategy design document.

### FR-3 Backtesting

- Each strategy has its own backtest program in `3 BackTest`, named `S4XXX_backtest.py`.
- Run `backtest.py` with the selected strategy.
- Load bars through the strategy's MariaDB loader using the shared OHLCV/ET timestamp contract. `VS_0006_dataFunc/VS_6004_GetDataFromMariaDb/VS_6004_GetDataFromMariaDb.py` is the reusable helper when selected, not a mandatory import for every strategy-specific loader.
- Parameters include symbol name, start date, end date and table name.
- Output root: `C:\Project\ProjectLife\VSCode Algo Workspace DataFile\<strategy folder name>\backTestResult`, unless overridden by the strategy's configured `outputFolder`.
- The strategy design defines its search algorithm, model artifacts, report file names and reference outputs.
- Backtests may be run multiple times with different periods and parameter sets.
- Net profit uses a PER-ROUND-TRIP commission: one `commissionPerTrade` charge per completed trade, with entry and exit together, deducted at sell/cover:
    - Long: `(sell price - buy price) * pointValue * contracts - commission`.
    - Short: `(short price - cover price) * pointValue * contracts - commission`.
    - `commissionType=1`: commission is `commissionPerTrade` per round-trip trade.
    - `commissionType=2`: commission is `commissionPerTrade * contracts` per round trip.
- Strategy acceptance uses the baseline defined by its design, not an optimized or model-enhanced research variant. The baseline supplies the acceptance metrics and the trade list/signals used by the other tests.

#### Backtest implementation and model evaluation

- When supported by the strategy, `--config <path>` selects the strategy YAML. Apply Strategy signal/account configuration, load DB credentials through the shared environment contract, and interpret empty backtest start/end dates as the DB minimum/maximum range via `get_db_range`.
- Compute parameter-independent indicators, shifted entry signals and optional feature matrices once before candidate evaluation. Produce a reference run with the Strategy-section parameters; any enhancement targets must be defined relative to that reference rather than absolute performance claims.
- Candidate evaluation may include parameter-grid simulation, training-sample construction, past-only out-of-sample scoring, threshold selection and deterministic ranking. Finish by re-simulating the selected parameters/gates and writing reference/base/enhanced summaries as applicable.
- Snapshot mutable class parameters and restore them in a finally-safe path. Worker candidates receive explicit parameter/context inputs rather than mutating shared state; parallel and sequential execution must produce identical results.
- Optional ML helpers follow these contracts:
    - `build_samples(trades,feats)` selects feature rows at each trade's signal bar and labels positive net-P&L trades 1 and others 0, with strategy-defined NaN filtering.
    - `purged_walk_forward(...)` uses expanding past-only training with a purge based on the label horizon and returns out-of-sample probabilities, fold reports and AUC when available. Small training folds may be skipped rather than leaking future information.
    - `gate_search_fast(...)` sweeps the configured probability thresholds using trade-list arithmetic only; it does not re-simulate trades. A final model may be fit on all selected samples, but promotion to live is governed only by FR-6A.
- Backtest performance work should measure DB load, one-time feature construction, per-candidate simulation, model fitting and output separately. Model fits usually dominate RF searches, while bar-loop cost grows linearly with history. Grid size, fold count, sample/feature count and date range are the main scaling controls; any reported percentages must be identified as measured or estimated rather than presented as universal constants.

### FR-4 Walk-Forward Test

- Use rolling, overlapping in-sample (IIS) and out-of-sample (OOS) periods.
- The optimization target and tunable parameters are defined by the strategy design and its config grids.
- IIS/OOS window sizes and fold step come from the strategy config. IIS and OOS lengths count trading days with bars in the DB, not calendar days; an OOS day's IIS window ends strictly before that day.
- `oosStepDays >= oosDays` so OOS windows never overlap or double-count trades.
- `endDateIsOOS=1`: `analysisEnd` is the last OOS day. `endDateIsOOS=0`: `analysisEnd` is the last IIS day and the results include a final blank-OOS-date row carrying the next trading day's selected parameters and, when used, its gate flag; that row has no OOS metrics.
- Selection, calibration, tie-breaking, gates and fallback behavior are strategy-specific and defined in the strategy design.
- The verdict is one aggregate over all completed folds: pooled OOS win rate versus `winRateTarget`, with zero total OOS trades = MISS. The final blank-OOS-date row never supplies OOS metrics or a verdict by itself.
- Acceptance runs use the section 4 protocol. A daily `endDateIsOOS=0` run is only for updating live parameters/gates and is not acceptance evidence.
- Each strategy has its own program in `4 Walk Forward Test`, named `S4XXX_walkforward.py`; run `walkforward.py`.
- Load bars using symbol, start/end dates and table name through the strategy's MariaDB loader. `VS_0006_dataFunc/VS_6004_GetDataFromMariaDb/VS_6004_GetDataFromMariaDb.py` is the reusable helper when selected, not a mandatory import for every strategy-specific loader.
- Output root: `C:\Project\ProjectLife\VSCode Algo Workspace DataFile\<strategy folder name>\walkForwardTestResult`, unless overridden by `outputFolder`.
- Outputs include fold comparison, parameter analysis/values, selected parameters per fold, aggregated OOS performance, and an HTML report showing the parameters to apply to the next OOS day.
- Live-only execution-session rules, including any scheduled flatten or week-open gate, are not simulated in backtest or walk-forward. The same-engine requirement covers signal/trade logic, not the execution calendar.

#### Walk-forward implementation and optimization invariants

- Load bars from `max(DB minimum, analysisStart - strategy-defined warm-up days)` through `analysisEnd`, then build parameter-independent signals and classify analysis, trading and calibration days from configuration.
- Cache each evaluation window's warmed rows once and reuse them across the parameter grid. Convert to the engine's preferred containers, zero pre-window entry signals and gate entries to the actual window; caching must never alter trade results or expose future data.
- Compute each mini-OOS day's IS-best configuration and simulation once and reuse that result across gate candidates. Gate selection uses calibration mini-OOS only and never real OOS data.
- Optimized rolling helpers, list-based engines and lazy imports are permitted only when their outputs are bit-identical to the reference implementation. Process-local namespace shims must not modify strategy source files, and per-window caches must preserve the original operation order.
- Restore original class parameters after each run and print a per-phase runtime breakdown where supported. Report DB fetch, preparation, calibration/grid search, gate selection, rolling evaluation and output time separately rather than relying only on total elapsed time.
- Window metrics include trade count, wins, win rate and net P&L. Equity-based Sharpe uses the strategy risk-free rate (3% when unspecified) under section 4 conventions; maximum system drawdown is the peak-to-trough percentage of the bar-level equity series.
- Output behavior includes the gate table, aggregate summary, per-OOS-day details, selected next-day parameters and an equity chart. HTML may embed the strategy's SVG equity-chart helper when supported.

### FR-5 Other Test

- Each strategy has programs in `5 OtherTest` for Look Ahead and Monte Carlo, named `S4XXX_lookAhead.py` and `S4XXX_monteCarlo.py`.
- Run `lookAhead.py` and `monteCarlo.py` with the selected strategy.
- Load bars through `VS_0006_dataFunc/VS_6004_GetDataFromMariaDb/VS_6004_GetDataFromMariaDb.py` using symbol, start/end dates, table name and test type.
- Output root: `C:\Project\ProjectLife\VSCode Algo Workspace DataFile\<strategy folder name>\otherTestResult`, unless a strategy config specifies separate look-ahead and Monte Carlo output folders.
- The look-ahead HTML report states whether future-data leakage exists and provides its details.
- The Monte Carlo HTML report shows probability of success and maximum drawdown. Probability of success is the share of `numRuns` simulated equity paths whose final equity exceeds initial balance. Probability of ruin is the share ending at or below zero; the two need not sum to 100%.
- Maximum drawdown is calculated per simulated path from peak-to-trough resampled equity; section 4 uses the 95th percentile of that distribution.
- Tests may be rerun with different periods and parameter sets. Look-ahead uses truncated histories; Monte Carlo follows the existing Monte Carlo program logic.

### FR-6 Live Trading

#### Initialization and data completeness

- Importing a live-trading module is side-effect-free: it must not open an IB or MariaDB connection. The constructor loads environment/configuration, selects normal or test-injected functions and initializes state; external connections begin only in the explicit startup path. Constructor `config=<dict>` and dependency-injection hooks support offline tests.
- At startup, load `initMonths` months of OHLCV bars from the configured MariaDB `tableName` into an in-memory DataFrame.
- Qualify the configured contract before data/order use and show the exact IB contract full name, local symbol, expiry, exchange and currency on screen and in the debug log regardless of `isDebug`.
- In LIVE mode, ensure the configured execution table exists before subscribing to execution-detail and order-status events; OBSERVE does not perform execution-table setup or execution persistence.
- If the last DataFrame bar is older than the previous completed minute, fetch the missing tail from IB using the ingestion logic, then update both memory and MariaDB. If the last DB bar is later than the previous minute, ignore it and fetch the latest valid bar from IB.
- If initial DB loading fails, stop the program.
- Data-completeness SOP:
    1. Required coverage: the configured table must contain every expected bar for at least the last `initMonths` months through the previous completed ET minute, and for every window used by backtest/walk-forward. Expected bars follow the strategy's exchange calendar and exclude maintenance breaks, weekends and holidays.
    2. Hole detection: for each ET trading day, a hole is any missing bar between that day's first and last expected bar. A weekday with zero bars requires operator confirmation (holiday versus missing data). Coverage also requires the last DB bar to be within the last few minutes before startup.
    3. Gap filling: run `ingest.py` over each hole range or the whole coverage window. Upsert with `isOverride=true` is idempotent. Rerun the check until zero holes remain.
    4. Run the check before every live start, before each daily walk-forward run, and after any IB outage or failed ingest.
    5. If holes remain, do not start live; log the unfilled ranges. Exchange halts or other genuinely untradeable periods require explicit operator acceptance, never silent skipping.
    6. This offline DB-repair procedure remains required after an outage before the next walk-forward or live start. The mid-session repair below is additional; new entries remain blocked until in-memory repair and validation succeed.

#### Stream and signal evaluation

- Use `ib.reqHistoricalData(..., keepUpToDate=True)` with the configured timeframe and maintain rolling bars in an in-memory pandas DataFrame updated by the callback.
- MariaDB bars and the rolling DataFrame use FR-1 naive US/Eastern timestamps. Convert timezone-aware IB timestamps to ET; treat naive IB timestamps as already ET. Signal/debug log timestamps also use New York time.
- On each `hasNewBar` event, evaluate BUY/SELL/SHORT/COVER using only completed bars; the newly opened, incomplete bar must not contaminate indicators, features or signals. A signal on the last completed bar can enter on the newly opened bar according to the strategy design.
- The live program uses the strategy's fixed forward parameters and does not run walk-forward optimization per bar. Strategy-specific model inference, if any, follows FR-6A.
- Trim the rolling DataFrame on every new bar to `initMonths` before the latest bar. Pass only the latest `lookbackBars` bars to each evaluation; the strategy design defines the warm-up floor needed for parity with full-history backtests.
- Position size comes from the strategy config. Execute orders through `doTrade0` in `VS_0008_liveTrade/ibAutotrade.py`, using market or limit behavior according to `isMktOrder`.

#### Daily parameter update and config reload

- For strategies with daily walk-forward updates:
    1. Complete the data-completeness check, roll the configured analysis window to end at the latest complete trading day, set `endDateIsOOS=0`, and run `walkforward.py`.
    2. Check the report's aggregate verdict. If MISS, retain the previous live parameters and gate flag.
    3. Use only the final blank-OOS-date row for next-day parameters; never copy a row whose OOS day has already passed.
    4. Write the selected values and optional `taken` flag (`gateTake`) to `Live Trade`. A false gate suppresses new entries but never open-position exits, broker brackets or scheduled safety flattening.
    5. Reload config according to the live reload rule. If the daily run is skipped, retain the existing values; stale parameters alone are not an error.
- Re-read config every 15 wall-clock minutes at minutes 0, 15, 30 and 45 ET.
- Only keys explicitly whitelisted by the strategy design may change at reload. Connection, position-size, order, model-path and other startup-owned keys remain fixed; log "restart required to apply" for attempted changes and retain startup values.
- If YAML is malformed or a reloadable value is missing/invalid, retain all last-good values, log the error and continue. Values originating from one walk-forward row are validated and applied as one atomic unit.
- If a position is open, defer parameter changes that affect that position until flat. The open trade keeps its entry-time parameters so strategy state and broker brackets agree. Entry-only gates and `isDebug` apply immediately.
- Model-enhanced variants reload only the keys allowed by FR-6A and their strategy design.

#### Queued order dispatch

- IB callbacks, including `on_bar_update()`, may update bars, evaluate strategy state and enqueue immutable order requests. They must never call `doTrade0`, `IB.sleep()` or blocking quote/order waits. This applies to entries, ordinary exits, both reversal directions and scheduled flattening.
- Use a lock-protected FIFO queue and de-duplicate by strategy/bar/event. Each request carries its event, bar timestamp, all order price/quantity/TIF/slippage arguments, `positionBefore`, intended `positionAfter`, and model identity/fixed parameters when applicable.
- The main IB event-loop path processes one request at a time after callback return. Safety exits and scheduled flattening have priority over new entries. Call `doTrade0` on the existing IB connection before draining corresponding signal-log records; cancellation, quote and position waits are valid only in this main-loop context.
- A defensive callback-context guard must reject accidental direct order submission before any order is placed, preventing nested event-loop failures during reversals or bracket cancellation.
- On `doTrade0Result <= 0`, an exception, missing order IDs or otherwise uncertain submission, never assign the intended position. Preserve last-known state, block new entries, reconcile actual IB positions/open orders/executions and log `ORDER_SUBMISSION_MISMATCH` followed by `ORDER_RECONCILIATION_REQUIRED` until actual IB state resolves the request and produces `ORDER_RECONCILED`. A broker-confirmed failed entry remains flat with its prior open-trade state rather than creating a ghost position.
- Never automatically retry a rejected or uncertain order because a partial submission may already exist.
- Preserve strategy-defined one-call/two-leg reversal semantics and bracket prices. A successful exit/reversal submission alone does not prove the old exit filled: preserve the prior position/open trade and log `ORDER_AWAITING_EXIT_FILL` until actual executions and IB positions/open orders support the intended state. Cancellation without a subsequent exit fill remains explicitly unresolved rather than presumed flat or reversed.
- When actual broker reconciliation confirms a flat position with no pending entry parent, clear any adopted engine trade so a later n-bar or stale request cannot reverse the already-closed position.
- Preserve gate, session, pending-order, reconnect-repair and no-backdated-order controls. OBSERVE never calls `doTrade0`. Discard or ghost-adopt stale/backfilled historical requests without order dispatch; valid current-bar requests retain their original argument snapshot.

#### Connection and stream recovery

- Use 14 total connection attempts per startup or mid-session outage, not an initial attempt plus 14 retries. Socket disconnects, `keepUpToDate` cancellation and failed subscription/re-subscription all enter this recovery path; a failed subscription counts as a failed attempt.
- Waits between attempts 1-6 are 5, 5, 60, 60 and 60 seconds. After attempt 6, make eight additional attempts (7-14), waiting 300 seconds before each. The exact 13 waits are `5, 5, 60, 60, 60, 300, 300, 300, 300, 300, 300, 300, 300` seconds: 43 minutes 10 seconds excluding time inside API calls.
- Log every failed attempt and every scheduled wait. Success on any attempt ends retries immediately, but does not by itself authorize new entries.
- On mid-session recovery, perform these steps in order:
    1. Record the last in-memory bar timestamp and preserve strategy/order state.
    2. Reconnect using the 14-attempt policy.
    3. Before re-subscribing or allowing entries, use the startup backfill path to request `[last in-memory bar + 1 minute, previous completed minute]` from IB.
    4. Merge repaired bars into the rolling DataFrame and upsert MariaDB idempotently. Preserve ET-naive timestamps, exclude the incomplete current minute and prevent duplicates.
    5. Validate a complete, chronological, duplicate-free interval consistent with streamed bars. Log outage start/end, repaired range and bar count. The offline hole-check/repair SOP still applies before subsequent walk-forward runs or live restarts.
    6. If repair, validation or persistence fails, suppress new BUY/SHORT entries and log `DATA_GAP_BLOCKS_ENTRIES` with unfilled ranges. Keep broker brackets, SELL/COVER exits, scheduled flattening and recovery active. Entries remain blocked until repair succeeds.
    7. Explicitly accepted untradeable intervals use `Live Trade.acceptedDataGaps`, a startup-fixed list of inclusive ET-naive `{start, end}` intervals. It must never bypass ordinary missing data.
    8. After successful repair, re-subscribe and evaluate only the current just-opened bar. Never dispatch historical signals introduced by backfill. Preserve startup time, open-position/exit state, execution/order reconciliation and persistent model decisions.
- After attempt 14 fails, stop immediately with no attempt 15 or final wait. Broker-side brackets remain active at IB, but program-managed timed exits and scheduled flattening are unavailable while disconnected or stopped.
- If a position is open at terminal failure, retain a manual-flatten warning in the terminal log. Operator SOP: flatten manually in TWS/Gateway before restart.
- Go-live startup safety requires an existing position or pending order for the strategy's symbol to be logged and stop the program; manual flattening/cleanup is therefore required before restarting after terminal failure. This is an operator safety gate, not evidence that S4003 currently enforces it automatically: the present S4003 startup path loads history/connects and has no dedicated existing-exposure stop check, so the operator must verify a flat account with no pending orders before every restart.

#### Orders and persistence

- Before placing an order, an unfilled entry parent blocks opening another position.
- Order time-in-force is unconditional and is not affected by `isIntraDay`, which is reserved and always true:
    - Entry parent: GTD, expiry = actual parent placement time + `orderTimeoutSec`. Calculate a fresh expiry immediately before each BUY, SHORT or reversal bracket call using current UTC time and serialize `goodTillDate` as `yyyyMMdd-HH:mm:ss`. Never send a timezone-less ET wall-clock string.
    - If an entry parent expires unfilled, IB cancels the whole bracket. Write required cancellation records and no fill/execution records.
    - Stop-loss/profit-take children: GTC always, including overnight, until filled or cancelled by reversal/flatten.
    - Scheduled flatten and reversal exit legs: Day. At the strategy's flatten time, cancel every unfilled entry parent and its bracket children even when flat.
    - Session open/close gates and flatten timing are strategy-specific. They affect live execution only, not backtest/walk-forward acceptance.
- Live stop-loss/profit-taking exits are broker-authoritative and independent of the strategy-managed n-bar exit:
    - Backtest/walk-forward continues to simulate stop-loss/profit-taking exits for research metrics. In live trading, those exits are handled by the broker's native bracket children, not by simulated OHLC stop/profit events.
    - A simulated stop-loss/profit-taking event is informational only for live execution. It must not create a FILL_ORDER or execution-DB record, submit a duplicate exit, mark the actual position flat, or be logged as an actual broker fill. Actual flat/open state changes require IB execution and position reconciliation.
    - Do not let a simulated stop-loss/profit-taking close consume or suppress the later n-bar exit, even when the simulator closes its virtual trade. Preserve independent actual-position and n-bar tracking until an actual bracket fill, n-bar exit, reversal, scheduled flatten or other valid exit occurs.
    - If the broker bracket has not actually filled and the n-bar condition later becomes true, the live program must still submit the normal SELL/COVER n-bar exit to IB. One or more earlier simulated stop-loss/profit-taking events must not disable this requirement.
    - If an actual broker stop-loss/profit-taking execution occurs before the n-bar exit, execution/position reconciliation flattens the position and the n-bar exit is suppressed. Never submit an n-bar exit that would reverse an already-flat position.
    - N-bar order dispatch and remaining-bracket cleanup follow the normal order/cancellation rules so a residual child cannot later produce an unintended additional exit.
- `doTrade0` accepts `orderTimeoutSec`; every live call forwards it. Per-leg mapping is GTD entry parents, GTC bracket children and Day flatten/reversal exit legs. `isIntraDay` must never downgrade children to Day.
- Verify these mappings with the existing order tests before live use and keep `ibAutotrade.md` aligned.
- Client ID, host and port come from config.
- An immediate IB order-placement failure is not retried. Log its reason; after a rejected entry, do not later place an exit for a position that was not opened. Asynchronous rejections also go to the debug log.
- Log actual IB execution/fill details to the configured MariaDB execution table. A DB failure is logged but must not suppress the corresponding fill record.
- Every `dbFlushEveryMin` wall-clock minutes, upsert the last `dbFlushLookbackMin` minutes of bars, excluding the current incomplete minute. On DB failure, log and wait for the next cycle.

#### Logging

- Every signal/debug log timestamp uses `America/New_York`, never host-local time. Convert IB execution timestamps with the correct daylight-saving offset and format `YYYY-MM-DD HH:MM:SS±HH:MM`. This does not change FR-1 ET-naive bar/DB timestamps.
- Before connecting, assign the configured `ibTimezone` to `IB.TimezoneTWS` so ib_insync decodes timezone-less execution times using the TWS/Gateway login timezone rather than the computer's local timezone. Changing it requires restart. Convert execution timestamps to New York for signal CSV, but keep `executionTimeUtc` as naive UTC in MariaDB.
- Debug log (`outputFolder/trade_debug.log` unless the strategy design specifies a variant-specific name):
    - The signal log contains only `PLACE_ORDER`, `FILL_ORDER` and `CANCELLED_ORDER` CSV records. All operational events go to debug: startup/shutdown, contract identity, history/backfill, stream/retry/outage, config loads/reloads, blocked signals, cancellations, DB flush/persistence, rejections and other warnings/errors.
    - Always-on operational records include New York timestamp, program, event/action and details/result/error. Every actual `doTrade0` attempt logs bar timestamp, positions before/after, every argument, result/error and all discovered order IDs. Non-stream IB errors include request ID, error code/message and supplied contract even when `isDebug=false`.
    - Verbose new-bar records (`isDebug=true`) cover every evaluation, including warm-up, HOLD, suppressed and no-order paths. Minimum fields: offset-aware bar timestamp, OHLCV, all four signals, event/action, positions before/after, and order arguments/result/IDs when attempted. Non-order paths use unchanged position and `NOT_CALLED`.
    - Callback diagnostics and execution JSON are verbose-only. They never replace required operational errors or fill records.
- Signal log (the strategy design defines its concrete filename):
    - Append UTF-8 CSV with this fixed header written only for a new file:
      `dateTime,programName,symbolName,signalName,type,limitPrice,stopLossPrice,profitTakePrice,numContracts,returnCode,fillPrice,commission,orderId,parentOrderId,execId,bidPrice,askPrice`
    - Every record has all 17 columns in order; non-applicable fields are empty. Use standard CSV quoting and decimal numbers without thousands separators. `programName` is the Python basename and `symbolName` the configured IB symbol.
    - Rotate legacy free-text/semicolon files or pre-17-column CSV files before writing the new header. Historical records need no migration.
    - Immediately before each PLACE/FILL/CANCELLED record, call `reqMktData()` on the existing IB connection for the qualified strategy contract and capture a fresh current bid/ask. Never reuse a placement quote for later events; release the subscription after capture.
    - Quotes are logging-time values, not historical order/execution quotes, and never alter strategy or execution fields. Use a bounded wait. Missing/invalid values remain empty with a debug warning; quote failure never changes an order result, suppresses/duplicates an event or blocks execution persistence.
    - **PLACE_ORDER:** after every actual LIVE `doTrade0` call, including failure/exception and scheduled flatten, write placement result records. OBSERVE, suppressed signals and paths without a call produce none.
        - `dateTime` is call completion time; `signalName` is the strategy action; `type=PLACE_ORDER`.
        - Price fields are the exact pre-slippage/pre-rounding `doTrade0` arguments. Market-order `limitPrice` remains the strategy reference price. Exit-only stop/profit fields are `0`; quantity is the requested strategy-leg size.
        - `returnCode=1` if at least one order action was placed, `0` if none, `-1` for a wrapper exception before normal return. A value of 1 is not broker acceptance or a fill.
        - Fill price, commission, parent order ID and exec ID are empty. Full arguments/results/order IDs remain in debug.
        - A one-call/two-leg reversal produces two placement records in the strategy-defined leg order, each with its own requested size and prices; never log a combined action or doubled per-leg size.
        - Bracket-child creation adds no separate placement records; their fills/cancellations are logged under their own criteria.
    - **FILL_ORDER:** write one record for every actual IB execution belonging to this strategy, including entries, reversals, ordinary exits, scheduled flattening and stop/profit executions.
        - Use `execDetailsEvent` as primary trigger and reconciliation after order calls/reconnect as recovery. Poll only after `doTrade0` is insufficient because bracket children can fill independently.
        - De-duplicate by globally unique `execId`. Multiple/partial executions produce one record per execution with its own quantity and price, without changing the strategy's position-sizing assumptions.
        - `dateTime` is IB execution time converted to New York, not callback receipt time. Map IB BOT -> BUY and SLD -> SELL.
        - Record actual fill price, executed quantity, order ID and exec ID. Commission comes from that execution's IB commission report, never a backtest estimate. If unavailable, write the fill immediately with empty commission and a debug warning; a later report must not duplicate it. Use `0` only when IB explicitly reports zero.
        - Every fill also records `parentOrderId`. For a parent-order execution whose strategy signal is BUY, SHORT, SELL or COVER, write its own `orderId` as `parentOrderId`. For a stop-loss or profit-taking child execution, write the actual IB parent entry order ID from the child order's `parentId`; `orderId` remains the filled child's own ID. For example, a profit-taking fill for child order 304 must record `orderId=304` and `parentOrderId=302` when its entry parent is order 302.
        - Obtain the parent relationship from the IB order object; never infer it from sequential order IDs, placement order or timestamps. `parentOrderId` applies only to FILL_ORDER and is empty for PLACE_ORDER and CANCELLED_ORDER.
        - Strategy reference/stop/profit prices and return code are empty. Reversal executions use actual broker side and quantity independently of placement records.
    - **CANCELLED_ORDER:** write one record for every submitted order that remained completely unfilled and was later cancelled for any reason, including GTD expiry, program/session cancellation and external/manual/broker cancellation.
        - Track submitted IDs; use `orderStatusEvent` plus reconciliation after order calls/reconnect. De-duplicate terminal handling by `orderId`. GTD expiry need not supply a distinct reason.
        - Capture fresh bid/ask. Use cancellation/reconciliation detection time in New York and the strategy action associated with the order.
        - Record submitted (and completely unfilled remaining) quantity and actual order ID; exec ID, strategy price fields, return code, fill price and commission are empty.
        - An unfilled cancellation creates no fill or execution-DB record. Any partial fill remains represented by fill records and its later cancellation goes only to debug.

### FR-6A RF-Enhanced Live Trading (optional)

- An RF-enhanced variant is separate from the base strategy and walk-forward. It reuses FR-6 initialization, stream, order execution, recovery, persistence, session and OBSERVE controls. Concrete files and CLI mapping belong to the strategy design; a configured variant must never silently fall back to base when its file/model is missing.
- The offline backtest/trainer is the only model producer and parameter searcher. Live must not run grid search, fold training, candidate statistics, report generation or `fit()` at startup/on a bar. Load a saved model once and call only `predict_proba()` for eligible entries.
- The model bundle contains the model, ordered feature names, direction thresholds, selected engine parameters, symbol/timeframe, training window, creation time, entry-price mode and feature-engineering version. Compute and log the active file's SHA-256 hash. Simulation cost metadata never replaces actual IB commissions.
- Reuse `Live Trade` and the startup-fixed `rfModelPath` for the operator-promoted active bundle; do not create a parallel live config section. The bundle owns model-selected parameters and thresholds. Periodic reload is limited to `gateTake` and `isDebug` where supported; model/path/engine changes require the manual restart SOP.
- Load once with joblib and use one thread for single-row inference. Validate unique non-empty features, finite thresholds in [0,1], required parameters and symbol/timeframe/entry-price semantics. Log path/hash, training window, feature version/count, thresholds and parameters. Missing, unreadable, invalid or mismatched bundles stop before order dispatch with an actionable error; never use an untrained/default fallback. Retain the prior validated bundle for rollback.
- On a new bar, prepare the same rolling history as base live and exclude the incomplete entry bar. Skip feature generation/inference when no eligible new entry remains after position/pending-order, gate and session checks. Exits continue without RF; an allowed reversal entry still requires inference.
- For an eligible entry, use the strategy's exact feature pipeline and the completed signal-bar row, ordered exactly by model feature names with warm-up parity against full history.
- Call `predict_proba()` once and use class-1 probability as `pWin`. Accept a direction when `pWin >=` its threshold; equality is accepted. A veto affects only that entry, never an exit.
- If features or prediction are unavailable, preserve the base signal and log `RF_UNAVAILABLE` with entry/signal timestamps and error. This fail-open behavior does not claim RF approval.
- Cache entry-bar decisions with entry/signal timestamps, direction, probability, threshold, decision/reason and model hash. Reapply vetoes across rolling recomputation so old signals cannot enter late. Never re-evaluate old signals with another model or after reconnect/restart.
- Apply RF masks before the selected engine/daily-stop simulation using bundle-owned fixed parameters. Daily counters use the exit bar's ET date; open positions continue to exit. Gate/session/scheduled-flatten controls remain additional safety controls.
- Write an auditable RF decision log containing entry/signal timestamps, symbol, direction, probability, threshold, decision/reason, model hash and selected parameters. Use separate RF signal/debug/order-debug filenames defined by the strategy design; the signal log follows FR-6. Queue bid/ask capture to the main event loop without nested `IB.sleep()` in callbacks.
- Daily manual training/promotion SOP:
    1. Complete ingestion/DB flush and hole checks. Set the training window to end at the latest complete trading day, excluding the current partial day; this daily window is separate from acceptance.
    2. Run the strategy's offline backtest and review its promotion targets, sample/fold/feature counts, thresholds and metadata. Do not promote a candidate that fails the strategy's documented criteria.
    3. Manually copy a passing candidate to `Live Trade.rfModelPath`; move model, parameters and thresholds together rather than transcribing them into YAML. Retain the prior bundle for rollback. A skipped/failed run leaves the previous model active.
    4. Restart only while flat with no pending orders. Do not force a position closed or change model/engine/bracket parameters mid-trade. Verify startup identity/hash/parameters and initial decisions before enabling orders; restore the prior bundle on validation failure.
- Verification covers signal-bar indexing, incomplete-bar exclusion, feature order/warm-up, threshold equality/direction, veto persistence, unavailable fallback, daily-stop dates, model validation/reload and frozen-model replay against an independent reference. Measure inference well inside the bar budget and complete base plus model-specific risk/paper acceptance before real-money use.

### FR-7 Configuration

Each strategy folder has its own `config.yaml`. Config is the source of truth; this section is the shared key index. Any new shared key introduced by FR-6/FR-6A or a strategy design must be added to that strategy config and documented in the same change.

- Load database credentials from `VS_0002_config/.env` with `python-dotenv` and `override=False`: existing process environment variables take precedence. `VS_0002_config/.env.example` documents `DB_HOST`, `DB_PORT`, `DB_USER`, `DB_PASSWORD` and `DB_NAME`; never hardcode credentials in YAML or source.

- Common strategy fields: `symbolName`, `tickerType`, `futureExchange`, `timeFrame`, `tableName`, start/end dates, `positionSize`, `initCapital`, commission settings, point/tick values and output folders.
- Backtest fields: `symbolName`, `tableName`, `startDate`/`endDate` (empty = DB min/max), `initCapital`, `positionSize`, `outputFolder`, `commissionPerTrade`, `commissionType`, plus strategy-defined search/model keys.
- Walk-forward fields (section `WalkForward Test`):
    - `symbolName`, `tableName`, `analysisStart`, `analysisEnd`, `outputFolder`.
    - `iisDays`: IIS length in trading days strictly before each OOS day.
    - `oosDays`: OOS length in trading days.
    - `oosStepDays`: fold step in trading days; must be >= `oosDays`.
    - `rollingWindow`: reserved, always true.
    - `endDateIsOOS`: selects last-OOS-day versus final blank-OOS-row behavior under FR-4.
    - `lookbackBars`: warm-up bars retained before each simulated window.
    - `commissionPerTrade`/`commissionType`: same round-trip rule as FR-3; inherit from Strategy when omitted.
    - Calibration, gate, parameter-grid and verdict keys are defined by each strategy design.
- Look-ahead fields: rows compared per truncated run and sampled truncation points (even spacing plus baseline signal bars), with any strategy-specific bounds documented separately.
- Monte Carlo fields: number of simulations and random seed.
- Live fields (section `Live Trade`):
    - `symbolName`, `tickerType` (FU future / ST stock), `futureExchange`, `timeFrame`, `tableName`, `executionTableName`.
    - `initMonths`, `lookbackBars`, `tradeHost`, `tradePort`, `clientId`, `ibTimezone`, `positionSize`, `initCapital`, `tickSize`, `pointValue`.
    - Standard IB paper/live ports are 4002/7497 and 4001/7496 respectively.
    - `dbFlushEveryMin`, `dbFlushLookbackMin`.
    - `isConFuture`, `futureExpireDate`, `symbolType` (1 future / 2 stock), `isMktOrder` and strategy order-slippage caps. `isMktOrder` selects market versus limit behavior in both the live engine and `doTrade0`, and sets the strategy entry-price mode to `market` or `limit`.
    - `tickSize` drives `ibControllerTickSize = int(round(tickSize * 10000))`; when absent, `ibControllerTickSize` supplies the fallback used by `doTrade0`, which converts it back by dividing by 10000.
    - `isIntraDay`: reserved, always true; it never overrides FR-6 per-leg TIF.
    - `orderTimeoutSec`: entry-parent GTD lifetime, forwarded to `doTrade0` and converted to fresh UTC expiry.
    - Strategy-defined session open/close keys, fixed-forward parameters and reload whitelist.
    - `gateTake`: optional daily gate; false suppresses new entries only.
    - `isDebug`: enables verbose diagnostics; required operational events remain enabled when false.
    - `outputFolder`: live logs and variant-specific artifacts.
    - `rfModelPath`: optional startup-fixed active RF bundle for FR-6A; unused by base live and never hot-reloaded.
    - `acceptedDataGaps`: optional startup-fixed inclusive ET-naive `{start, end}` exchange-halt intervals; never a bypass for missing data.
    - `liveTrade`: false or missing = OBSERVE (no `doTrade0` calls); true = LIVE only after all required acceptance and model validation.
- Always log pending-order suppressions, rejected orders, startup/shutdown and retry failures.

### FR-8 Shared Runtime and Helper Contracts

#### Runtime integration

- The normal live main loop keeps the ib_insync event loop alive with `IB.sleep(1)`, then dispatches queued orders, reconciles broker position/orders/executions when required, drains signal logs and performs periodic bar persistence. Ctrl+C invokes the best-effort stop/disconnect path and writes an operational shutdown record.
- `yaml.safe_load(...)` reads YAML configuration into dictionaries. `dotenv.load_dotenv(...)` supplies DB environment values under the FR-7 precedence rule.
- ib_insync integration uses `IB.connect/disconnect/sleep/trades` for connection, event-loop and order snapshots; `IB.reqHistoricalData(...)` for seeded and continuing bars; `IB.qualifyContracts(...)` before data/order use; and `ContFuture`, `Future` or `Stock` as configured. `IB.execDetailsEvent` delivers executions and `bars.updateEvent` delivers bar changes.
- pandas and numpy provide DataFrame/Series handling, `DatetimeIndex`, time arithmetic, numeric conversion, NaN checks and signal-array processing. They do not replace strategy or order logic.

#### Project helper contracts

- `load_1Min_data_from_db(ticker='ES', start_date=None, end_date=None)` in `VS_0006_dataFunc/VS_6004_GetDataFromMariaDb/VS_6004_GetDataFromMariaDb.py` connects using DB environment values, selects ascending `datetime1` and OHLCV rows for the ticker and optional range, and returns a float OHLCV DataFrame indexed by `datetime1`.
- `ibMarketData.getAllTypesTicketDataWithTimeFromIB(conn1, symbolName, startDate, startTime, endDate, endTime, period1, tickerType, isConFuture=True, futureExpireDate=None, futureExchange=None)` fetches bounded historical intraday chunks, handles stock/future and front-month contracts, normalizes timestamps to naive US/Eastern, filters to the requested interval, and returns `symbolName,date,time,OHLC,volume` rows. Live backfill uses the existing IB connection with `period1=1`.
- `mariaDb.saveDfToTicker5Min(df, tableName='ticker5Min', isOverride=True)` writes to the `tableName` argument despite its historical name. It combines date+time into `datetime1`, cleans numeric fields and inserts/updates by `(ticker,datetime1)`, returning the processed-row count. Live backfill/flush uses `tableName=self.table_name` and `isOverride=True` for idempotent upsert.
- `mariaDb.ensureTradeExecutionTable(tableName='tradeExecution')` creates the execution table if absent, including the unique `execId` key used for idempotence. `mariaDb.saveTradeExecution(execution, tableName='tradeExecution')` validates required fields and inserts one execution with `INSERT IGNORE`, returning `cursor.rowcount` so an existing `execId` is not duplicated.
- `doTrade0(auto_trade, contract, buy, sell, short, cover, limit_price, stop_loss_price, profit_take_price, num_contracts, ib_controller_tick_size, is_intra_day, is_mkt_order, max_num_tick_size4_buy_short_slippage, max_num_tick_size4_stp_lmt_order_slippage, symbol_type, *, port=4002, host='127.0.0.1', client_id=1, ...)` ensures connectivity, qualifies the contract if needed, reads position/market data, validates flags/prices, applies configured slippage and tick rounding, and submits applicable exits, entry brackets and reversals with MarketOrder or LimitOrder entries and optional stop/profit children. Return 1 when an order action was placed, otherwise 0. Passing the existing streaming `self.ib` as `auto_trade` reuses that connection; callback-context calls fail before connection or order submission.

## 4. Acceptance Criteria

Base acceptance validates the strategy's unoptimized production engine and its walk-forward behavior as defined by the strategy design. Optimized/model-enhanced research outputs alone are not go-live evidence. A model-enhanced live variant additionally requires FR-6A promotion, frozen-model parity, risk review and paper checks.

- Evaluation protocol:
    1. Backtest and walk-forward acceptance use the SAME contiguous 12 months of DB history ending at the latest complete trading day available at evaluation time. Record exact dates. A shorter window yields INSUFFICIENT SAMPLE.
    2. Backtest needs >= 100 closed trades; walk-forward needs >= 100 OOS trades across taken days. If necessary, lengthen beyond 12 months up to available history; if still unmet, verdict is INSUFFICIENT SAMPLE.
    3. PASS = minimum sample and every threshold met. MISS = minimum sample and any threshold failed. INSUFFICIENT SAMPLE is never go-live evidence or PASS.
    4. Monte Carlo and look-ahead use the same acceptance window and the baseline trade list/signals, never optimized/model-enhanced variants.
    5. Daily rolling `endDateIsOOS=0` runs only update live parameters/gates and are not acceptance evidence. Acceptance uses `endDateIsOOS=1` over the standard window.
- Backtest baseline:
    - Sharpe ratio > 1.0.
    - Net profit % >= 15% OR win rate >= 65%.
- Walk-forward:
    - Sharpe ratio > 1.0.
    - Net profit % >= 15% OR win rate >= 60%; the daily update uses the same win-rate threshold through `winRateTarget`.
    - Walk-forward and live use the same signal/trade engine; live-only session rules are excluded from acceptance simulation.
- Metric conventions:
    - Sharpe: annualized from bar-level mark-to-market equity over the exact window using simple per-bar returns. Bars/year = bar count / wall-clock span (365.25-day year, including overnight/weekend gaps). Excess return uses `riskFreeAnnual` (default 3%); Sharpe = mean(excess) / std(excess) * sqrt(bars/year).
    - Net profit % = net profit / initial capital * 100 over the exact window, not annualized. Annual Return % is the CAGR companion metric.
- Look-ahead: no future-data leakage.
- Monte Carlo: 95th percentile of simulated maximum drawdown <= 20%.
- Live trade:
    - Successfully call `doTrade0` for valid BUY/SELL/SHORT/COVER signals and calculate strategy-defined trade/stop/profit prices correctly.
    - Debug acceptance covers always-on operational records with `isDebug=false`, full order arguments/results/IDs and non-stream rejections; verbose records cover offset-aware timestamps, OHLCV, all signals, positions and order details, and are suppressed when false.
    - Signal-log acceptance parses every row as 17-column CSV and verifies placement behavior, fresh bid/ask with cleanup, event-driven fills without duplicate exec IDs, BOT/SLD mapping, actual quantity/price/commission and New York/DST timestamps. For every fill, verify `parentOrderId`: BUY/SHORT/SELL/COVER parent fills use their own order ID, while stop-loss/profit-taking child fills use the actual IB parent entry order ID, including both long and short brackets. It also covers completely unfilled GTD/non-GTD cancellations for parents/children, reconnect reconciliation, one cancellation per order ID, empty exec ID, no fill/DB record for unfilled cancellation, unavailable quotes and DB-failure independence.
    - Exit-reconciliation acceptance proves, for long and short positions, that simulated stop-loss/profit-taking events create no actual fill/flat state or duplicate exit, and that a later n-bar condition still submits SELL/COVER when no actual bracket child has filled. An actual child execution before n-bar suppresses that exit, while n-bar execution and remaining-bracket cleanup leave no residual position or unintended orders.
    - At the strategy-defined scheduled flatten, no new orders are allowed, every unfilled entry parent and its children are cancelled even when flat, and any open position is exited using the strategy-defined price.
- RF-enhanced live:
    - Offline tests prove feature alignment/order/warm-up, no incomplete-bar leakage, direction thresholds/equality, persistent vetoes, unavailable fallback, daily-stop dates and invalid-model order blocking.
    - Frozen-model replay matches an independent reference for decisions/trades, and inference completes well inside the bar budget without training/search/report work.
    - The promoted candidate meets its documented targets with adequate samples/folds and model-specific look-ahead, OOS and Monte Carlo/trade-list risk review; this does not replace base acceptance.
    - Decision/signal/debug logs are auditable, model hash/parameters match the promoted file, and paper OBSERVE/order tests cover accepted, vetoed, unavailable, restart/rollback, reconnect, daily-stop and cleanup paths.

## 5. Out of Scope

- Monitoring dashboard UI (`VS_0005_monitor` is reserved and not part of the 5 modes).
- Experimental/playground programs (`VS_9999_test_program` is reserved).
- Brokers other than Interactive Brokers; all order flow goes through IB TWS/Gateway.
- Market-data sources other than IB for the 5 modes (`yFinanceMarketData.py` is a helper only).
- Portfolio-level capital allocation or cross-strategy risk management; each strategy runs standalone with its own config.
- Real-money live trading before paper validation and required backtest/walk-forward/other-test acceptance.
