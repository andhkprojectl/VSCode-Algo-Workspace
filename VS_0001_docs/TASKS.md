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

- [ ] T8.2 Implement the inference-only RF live variant according to PRD.md FR-6A and VS_4003_design.md FR-4003-6A (code and offline tests implemented; go-live acceptance pending):
    1. Extend `3 BackTest/S4003_backtest.py`'s model payload with symbol, timeFrame, trainingStart/trainingEnd, createdAt, entryPriceMode and feature-engineering version while retaining its existing model, feature_names, thresholds and best_params. Add `rfModelPath` under the existing `Live Trade` section only; do not create `Live Trade RF`.
    2. Create `VS_4000_strategy/VS_4003_20260827_ES/6 liveTrade/S4003_liveRF.py` by reusing the base-live DB/IB stream, rolling bars, order/reconnect/session/Friday, execution persistence and OBSERVE paths. Use separate RF signal/decision/debug/doTrade0 logs and avoid nested `IB.sleep()` inside IB callbacks.
    3. Load and validate the active model once at startup (`model.n_jobs=1`), log its SHA-256 hash/metadata/parameters, and stop before orders on missing, unreadable or semantically mismatched bundles. The bundle owns w1/n1/e1/stn1/sln1/thresholds; periodic reload is limited to gateTake/isDebug.
    4. On each new bar, run `_prepare` on `lookbackBars`; skip RF when no eligible entry exists. For an eligible entry, build S0001 features on the same rolling history, use completed-signal row `features.iloc[-2]`, order columns by `feature_names`, and make one `predict_proba` call. Apply `pWin >= threshold_long/short`, with `RF_UNAVAILABLE` fail-open logging for missing features/prediction errors.
    5. Persist and reapply entry-bar veto decisions across rolling evaluations so signals cannot enter late. Apply RF masks before `simulate_with_daily_stops` with model-selected fixed parameters and ET exit-date counters; preserve base gateTake/session/Friday controls and normal exits.
    6. Write `S4003_liveRF_decisions.log` with the FR-6A schema, plus separate `S4003_liveRF_signals.log` (16-column FR-6 records), `S4003_liveRF_debug.log`, and `S4003_liveRF_doTrade0_debug.log`. Log every accept, veto and unavailable decision with model hash and parameters.
    7. Implement manual model promotion: daily DB/hole check and rolling Backtest Test window, `python backtest.py --strategy S4003`, target/sample/metadata review, copy a passing candidate to `Live Trade.rfModelPath`, retain the previous model on failure, and restart only while flat with no pending orders. No hot reload or mid-trade model/parameter changes.
    8. Add `test_S4003_liveRF.py` covering feature alignment/order/warm-up, incomplete-bar exclusion, thresholds/equality, veto persistence, unavailable fallback, daily stops, invalid models, restart/rollback, RF logs, frozen-model parity and inference latency. Complete base acceptance, RF-specific look-ahead/OOS/risk review and paper validation before enabling real-money orders; update AGENTS.md from PLANNED to implemented only after verification.

    **Implementation status:** code/config/trainer metadata complete; 28 RF tests and 66 base-live tests pass. T8.3/T4.10 wrapper dispatch is complete with 4 additional tests (98 total). Remaining before T8.2/T4.9 sign-off or real-money use: operator-promoted active model, base acceptance, RF-specific OOS/look-ahead/Monte Carlo/risk review and paper OBSERVE/order/cleanup validation.

- [x] T8.3 After T8.2 created `S4003_liveRF.py`, update the existing `liveTrade.py` wrapper so `python liveTrade.py --strategy S4003` explicitly runs `VS_4000_strategy/VS_4003_20260827_ES/6 liveTrade/S4003_liveRF.py` instead of `S4003_live.py` (implemented with 4 wrapper tests; 98 tests total with RF/base suites):
    1. Use an explicit S4003-to-RF mapping; if the RF file is absent, raise an actionable error rather than allowing the existing generic fallback to select `S4003_live.py`. Keep other strategy mappings unchanged and retain direct execution of `S4003_live.py` for the pure-AFL variant.
    2. Add wrapper tests proving S4003 selects RF, missing RF fails clearly, and unrelated strategy resolution is unchanged. Do not claim the RF command works before T8.2/T8.3 are implemented and verified.
    3. After implementation/tests, remove the planned caveats from README.md and update AGENTS.md, PRD.md, ARCHITECTURE.md and VS_4003_design.md to the actual dispatch behavior; coordinate with strategy T4.10.

- [x] T8.4 Extend the IB connection/stream retry policy in `S4003_live.py` and the inherited `S4003_liveRF.py` path according to PRD.md FR-6 and VS_4003_design.md rule 15, coordinated with strategy T4.11 (implemented and verified):
    1. Retain attempts 1-6 with waits of 5, 5, 60, 60, 60 seconds between attempts. After attempt 6 fails, continue with 8 additional attempts (7-14), waiting 300 seconds before each. The exact 13-wait sequence is 5, 5, 60, 60, 60, 300, 300, 300, 300, 300, 300, 300, 300 seconds.
    2. Apply the same 14-attempt sequence to startup connection, mid-session reconnect and `keepUpToDate` subscription/re-subscription recovery. A failed subscription counts as a failed attempt; success on any attempt ends retrying immediately. Attempt-14 failure stops the program without an attempt 15 or final wait.
    3. Preserve existing recovery semantics: detect socket/stream loss, preserve strategy/order-tracking state, re-subscribe without reconnect gap backfill, reconcile executions/order statuses, avoid duplicate order dispatch, and log every failed attempt, scheduled wait and outage start/end. Do not retry an IB-rejected order placement under this connection-recovery policy.
    4. Extend deterministic offline tests with fake sleeps for success on attempts 7 and 14, exhaustion after attempt 14, the exact 13 waits, no final delay/retry, startup and mid-session paths, subscription failure, and preservation/reconciliation behavior. Cover both base live and liveRF without real waiting.
    5. After implementation and offline tests, perform paper-IB recovery validation entering the extended attempts 7-14 phase, then update the module documentation, AGENTS.md and task/test-count status to actual behavior. Do not mark this task complete from documentation changes alone.

    **Implementation status:** 57 base-live tests and 26 RF tests pass, plus 4 wrapper tests (87 total). On 2026-11-17, an OBSERVE-only paper-IB check used a separate client ID and six controlled subscription failures, then made a real connection/re-subscription on attempt 7/14 with recorded waits 5, 5, 60, 60, 60, 300 seconds. It preserved `trade_start_ts`, performed no reconnect backfill and placed no orders. Full attempt-14 success/exhaustion timing was verified offline with fake sleeps rather than a real 43-minute outage.


- [x] T8.5 Replace reconnect-without-backfill with reconnect, repair, validate, then resume in `S4003_live.py` and the inherited `S4003_liveRF.py` path, coordinated with strategy T4.12 (implemented and verified):
    1. Record the last in-memory bar on socket/stream loss and preserve strategy/order state.
    2. Reconnect using the implemented 14-attempt schedule; do not treat socket recovery alone as permission to resume entries.
    3. Before re-subscription or new entries, backfill `[last in-memory bar + 1 minute, previous completed minute]` through the existing startup IB/DB backfill path.
    4. Merge repaired bars and upsert MariaDB idempotently, preserving ET-naive timestamps, excluding the incomplete current minute and preventing duplicates.
    5. Validate a complete, chronological, duplicate-free interval consistent with streamed bars; log outage start/end, repaired range and bar count. Retain the separate offline hole-check/repair SOP after outages.
    6. On incomplete history or repair/persistence failure, log `DATA_GAP_BLOCKS_ENTRIES` with unfilled ranges and suppress new BUY/SHORT entries until repair succeeds. Keep broker brackets, SELL/COVER exits, Friday flatten and recovery active; require an explicit accepted-gap decision for genuinely untradeable intervals.
    7. Re-subscribe and evaluate only the current just-opened bar, never backfilled historical entries. Preserve `trade_start_ts`, open-position/exit state, execution/order reconciliation and RF veto decisions.
    8. Add offline tests for interrupted-versus-complete signal parity, duplicate prevention/idempotent writes, incomplete IB history, DB/backfill failure, accepted gaps, blocked-entry safety exits, no backdated orders and RF decision preservation in base live and liveRF. Validate a controlled outage/repair on paper IB before marking complete, then update the module documentation, AGENTS.md and actual task/test counts.

    **Implementation status:** 66 base-live tests and 28 RF tests pass, plus 4 wrapper tests (98 total). `acceptedDataGaps` supports explicit inclusive ET-naive exchange-halt intervals. On 2026-11-20, an OBSERVE-only paper-IB check used client ID 92: an initial minute-boundary hole stayed blocked, then the scheduled retry repaired two bars and logged `DATA_GAP_RECOVERED`; a separate unresolved two-bar gap kept `DATA_GAP_BLOCKS_ENTRIES` active and suppressed a forced BUY with no order. Offline tests also cover duplicate/incomplete/DB-failure handling, maintenance/weekend scheduling, accepted halts, no backdated orders, periodic retry and RF veto preservation.


- [ ] T8.6 Implement queued main-loop order dispatch and failure-safe position handling in `S4003_live.py`, the inherited `S4003_liveRF.py` path and any required `VS_0008_liveTrade/ibAutotrade.py` guard, coordinated with strategy T4.13 (code and offline tests implemented; paper-IB validation pending):
    1. Refactor IB callbacks to update bars/evaluate strategy and enqueue immutable requests only; never call doTrade0, IB.sleep or blocking quote/order waits inside callbacks. Cover entries, exits, both reversals and Friday flatten.
    2. Use a lock-protected, de-duplicated FIFO queue containing bar/event/all order arguments/positionBefore/intended positionAfter and liveRF model identity/parameters. Process single-flight after callback return, with safety exits and Friday flatten before new entries.
    3. Execute doTrade0 on the existing IB connection from the main loop before corresponding signal-log queue writes. Add a defensive guard preventing accidental callback-context submission before any order is placed.
    4. On failure/exception/missing IDs/uncertain submission, do not assign the intended new position. Preserve last-known state, block new entries, reconcile actual IB positions/open orders/executions and log an operational mismatch. Never auto-retry rejected/uncertain orders; cancellation without a later cover/exit fill remains explicitly unresolved.
    5. Add offline callback-aware tests for both reversal directions, cancellation followed by IB.sleep, no nested doTrade0, queue de-duplication, exit priority, failed/partial/uncertain submission position handling, stale/backfilled request rejection, Friday flatten and OBSERVE. Cover base live and liveRF without changing existing reversal leg/price semantics.
    6. On paper IB, validate filled SHORT -> BUY+COVER and filled LONG -> SHORT+SELL with old-bracket cancellation, actual exit fills, new-bracket/order-ID registration and no residual unexpected position/pending orders. Also exercise a simulated submission failure and broker reconciliation. Do not enable real-money use from offline tests alone.
    7. After verification, update PRD/design/ARCHITECTURE, S4003_live_desc.txt, module docstrings, AGENTS.md and actual task/test counts. Do not mark complete from documentation changes alone.

    **Implementation status:** frozen/deduplicated request queue, main-loop dispatch, callback guard, pending/stale suppression and failure-safe reconciliation are implemented in base live and inherited by liveRF. 79 base-live and 29 RF tests pass (108 total; 112 including wrapper tests). Paper-IB filled reversal and simulated submission-failure validation remain pending; no real-money enablement is implied.


## STatus Overview
| Subsystem  | File | Progress |
| --- | --- | --- |
| VS_4003 | [TASKS/VS_4003_tasks.md](TASKS/VS_4003_tasks.md) | 20/24 |
| VS_4003 liveRF (T8.2 / strategy T4.9) | implemented + 28 RF/66 base offline tests; promoted-model/base acceptance/RF risk review/paper validation pending | code done; go-live pending |
| liveTrade.py S4003 RF dispatch (T8.3 / strategy T4.10) | implemented + 4 wrapper tests; 98 tests total | 1/1 |
| VS_4003 extended IB reconnect (T8.4 / strategy T4.11) | implemented + 57 base/26 RF offline tests and controlled paper-IB attempt-7 recovery validation | 1/1 |
| VS_4003 reconnect repair/validation (T8.5 / strategy T4.12) | implemented + 66 base/28 RF offline tests and paper-IB repair/retry plus unresolved-gap block validation | 1/1 |
| VS_4003 queued order dispatch (T8.6 / strategy T4.13) | code + 79 base/29 RF offline tests done; paper-IB reversal and submission-failure validation pending | 0/1 |
| VS_0008_liveTrade (doTrade0 per-leg TIF + orderTimeoutSec) | done in code + offline tests | 1/1 |
| VS_0006_dataFunc (hole checker for the FR-6 data-completeness SOP) | done in code + offline tests | 1/1 |