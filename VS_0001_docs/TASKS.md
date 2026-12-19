# TASKS — For whole workspace

This file owns workspace-wide implementation tasks and shared live-trading hardening procedures. Strategy task files own concrete strategy paths, commands, implementation evidence and go-live acceptance.

## Phase 0 — Foundation

- [x] T0.1 Migrate workspace-root `config.yaml` to per-source ingestion configuration files under `VS_0006_dataFunc/VS_<number>_<desc>/config.yaml` (with `Ingest.program_name`), including `VS_0006_dataFunc/VS_6003_GetMarketDataToDb/config.yaml` (`program_name: 1min/ingest.py`) and `VS_0006_dataFunc/VS_6007_GetMarkSixDataToDb/config.yaml` (`program_name: F6007_loadMarkSixCsvToDb.py`). Never store credentials in `config.yaml`; credentials stay in `VS_0002_config/.env`.

## Phase 1 — Ingest

- [x] T1.1 Implement `VS_0006_dataFunc/VS_6003_GetMarketDataToDb/1min/ingest.py` (`VS_0001_docs/VS_6003_design.md`) reading `VS_0006_dataFunc/VS_6003_GetMarketDataToDb/config.yaml` (`Ingest`) with `--check` hole checking and `--config` override, and configure `VS_0006_dataFunc/VS_6007_GetMarkSixDataToDb/F6007_loadMarkSixCsvToDb.py` to read its subfolder `config.yaml`.

## Phase 7 — CLI command programs

- [x] T7.1 Implement multi-source `ingest.py --source <number>` to resolve `VS_0006_dataFunc/VS_<number>_<desc>/config.yaml` (`Ingest.program_name`), auto-select workspace `.venv` Python, forward extra arguments (e.g. `--check`, `--config`), and verify with `test_ingest.py`.
- [x] T7.2 Implement `backtest.py --strategy <id>` to resolve and run the backtest program for the strategy folder with the matching ID prefix under `VS_4000_strategy`.
- [x] T7.3 Implement `walkforward.py --strategy <id>` to resolve and run the strategy's walk-forward program.
- [x] T7.4 Implement `lookAhead.py --strategy <id>` to resolve and run the strategy's look-ahead program.
- [x] T7.5 Implement `monteCarlo.py --strategy <id>` to resolve and run the strategy's Monte Carlo program.
- [x] T7.6 Implement `liveTrade.py --strategy <id>` to resolve and run the strategy's configured live variant. Concrete strategy-to-file mappings and direct-run alternatives belong in strategy task files.

## Phase 8 — Shared Live-Trade Hardening

These tasks define shared behavior and its reference verification. Each strategy task file tracks its own implementing files, test results and paper/go-live status.

- [x] T8.1 Implement the shared PRD FR-6 signal/debug logging and quote/cancellation extension:
    1. Use the 17-column signal CSV schema with `orderId,parentOrderId,execId,bidPrice,askPrice` as the final fields; write the header only for a new file and rotate legacy/pre-17-column files.
    2. Write PLACE_ORDER after every actual LIVE order call, including failure/exception and scheduled flattening; write separate records for strategy-defined reversal legs and none for OBSERVE or suppressed calls. Preserve exact order arguments and return-code semantics.
    3. Write one FILL_ORDER per unique execution, using execution events plus reconciliation, actual time/side/quantity/price/commission, and no duplicate fill after a later commission report. Parent BUY/SHORT/SELL/COVER fills use their own `orderId` as `parentOrderId`; stop-loss/profit-taking child fills use the actual IB `parentId` without inference.
    4. Write one CANCELLED_ORDER per submitted, completely unfilled order later cancelled for any reason, using order-status events plus reconnect reconciliation and de-duplication by orderId. Create no fill/execution-DB record for an unfilled cancellation.
    5. Immediately before every PLACE/FILL/CANCELLED record, capture a fresh bid/ask through `reqMktData()` on the existing connection. Use bounded waiting and subscription cleanup; unavailable quotes leave fields empty with a debug warning and never suppress or duplicate the required record.
    6. Keep non-signal events in debug. Operational records, full order arguments/results/IDs, non-stream IB errors and DB failures are always-on; verbose new-bar/callback/execution diagnostics require `isDebug=true` and include offset-aware timestamps, OHLCV, signals, positions and order details.
    7. Add offline acceptance for schema/rotation, all quote captures and cleanup, placement/fill/cancellation behavior, GTD and non-GTD parent/child cancellations, reconnect reconciliation, duplicate suppression, unavailable quotes, DB failure and debug verbosity.

- [ ] T8.2 Implement the shared PRD FR-6A inference-only RF live pattern; strategy-specific code and acceptance remain in strategy tasks:
    1. Extend the offline model bundle with symbol, timeframe, training window, creation time, entry-price mode and feature version while retaining model, ordered features, thresholds and selected parameters. Add a startup-fixed `rfModelPath` under `Live Trade`, not a parallel config section.
    2. Reuse base-live DB/IB stream, rolling bars, orders, reconnect, session/scheduled flattening, execution persistence and OBSERVE. Use separate RF decision/signal/debug/order-debug logs and no nested `IB.sleep()` in callbacks.
    3. Load/validate one active bundle at startup with single-thread inference; log SHA-256/metadata/parameters and stop before orders on missing, unreadable or mismatched bundles. The bundle owns model-selected parameters/thresholds; periodic reload is limited to gateTake/isDebug where supported.
    4. On each new bar, prepare rolling history and skip RF when no eligible entry exists. Build the strategy-defined features on the same history, select the completed-signal row, order by model features and call `predict_proba()` once. Apply direction-specific `pWin >= threshold`, with logged RF_UNAVAILABLE fail-open behavior.
    5. Persist/reapply entry-bar vetoes across rolling evaluations. Apply masks before model-selected engine/daily-stop simulation with ET exit-date counters; preserve entry gates and normal exits.
    6. Log every accept, veto and unavailable decision with model identity and selected parameters; actual fills continue through shared execution persistence.
    7. Implement manual promotion: daily DB/hole check and rolling offline training window, target/sample/metadata review, copy only a passing candidate to the active path, retain the previous model on failure, and restart only while flat with no pending orders. No hot reload or mid-trade replacement.
    8. Cover feature alignment/order/warm-up, incomplete-bar exclusion, thresholds/equality, veto persistence, unavailable fallback, daily stops, invalid models, restart/rollback, logs, frozen-model independent-reference parity and inference latency. Complete base and RF-specific risk/paper acceptance before real-money use.

- [x] T8.3 Extend the live wrapper to support explicit strategy-to-variant mappings:
    1. A configured RF mapping must select that variant; an absent variant file raises an actionable error and never silently falls back to base. Unrelated strategy mappings remain unchanged and base remains directly runnable where documented.
    2. Add wrapper tests for variant selection, missing-file failure, unrelated-strategy regression and argv/subprocess forwarding.
    3. Update README, AGENTS, PRD, architecture and the relevant strategy design/tasks to actual dispatch behavior. Concrete commands and file mappings belong in the strategy task file.

- [x] T8.4 Implement the shared 14-attempt IB connection/stream recovery policy:
    1. Use waits `5, 5, 60, 60, 60` seconds between attempts 1-6, then 300 seconds before each of attempts 7-14. The exact 13-wait sequence is `5, 5, 60, 60, 60, 300, 300, 300, 300, 300, 300, 300, 300` seconds.
    2. Apply one sequence to startup, socket disconnect, `keepUpToDate` cancellation and failed subscription/re-subscription. A failed subscription counts as an attempt; success ends retrying and attempt-14 failure stops immediately without attempt 15 or a final wait.
    3. Preserve strategy/order state, reconcile executions/order statuses, avoid duplicate orders, and log every failed attempt, scheduled wait and outage start/end. Never retry an IB-rejected order under connection recovery.
    4. Add deterministic offline tests with fake sleeps for exact delays, success on attempts 7 and 14, attempt-14 exhaustion, subscription failures and startup/mid-session recovery in base and inherited variants. Verify the terminal manual-flatten warning when a position remains open.
    5. Validate entry into the extended attempts 7-14 phase on paper IB before marking the reference implementation complete. Strategy tasks record the actual evidence; documentation changes alone are insufficient.

- [x] T8.5 Replace reconnect-without-backfill with reconnect, repair, validate, then resume:
    1. Record the last in-memory bar on socket/stream loss and preserve strategy/order state.
    2. Reconnect with T8.4; socket recovery alone does not authorize entries.
    3. Before re-subscription or entries, backfill `[last in-memory bar + 1 minute, previous completed minute]` through the startup IB/DB path.
    4. Merge and upsert idempotently, preserving ET-naive timestamps, excluding the incomplete minute and preventing duplicates.
    5. Validate complete, chronological, duplicate-free history consistent with streamed bars; log outage/repair range and count. Retain the offline hole-check SOP after outages.
    6. On incomplete history or repair/persistence failure, log DATA_GAP_BLOCKS_ENTRIES with unfilled ranges and suppress new BUY/SHORT entries until repaired. Keep brackets, SELL/COVER exits, scheduled flattening and recovery active; use explicit accepted gaps only for confirmed untradeable intervals.
    7. Re-subscribe and evaluate only the current just-opened bar, never backdated entries. Preserve startup time, position/exit state, execution/order reconciliation and persistent RF decisions.
    8. Test interrupted-versus-complete parity, duplicate/idempotent handling, incomplete history, DB/backfill failure, accepted gaps, blocked-entry safety exits, no backdated orders and RF preservation. Validate controlled outage/repair and unresolved-gap blocking on paper IB; strategy tasks record evidence and counts.

- [x] T8.6 Implement queued main-loop order dispatch and failure-safe position handling:
    1. IB callbacks only update/evaluate and enqueue immutable requests; never call doTrade0, IB.sleep or blocking quote/order waits. Cover entries, exits, both reversal directions and scheduled flattening.
    2. Use a lock-protected, de-duplicated FIFO containing bar/event/all order arguments, positions before/intended-after and model identity/parameters when applicable. Process single-flight after callback return, prioritizing safety exits/scheduled flattening over entries.
    3. Execute doTrade0 on the existing connection from the main loop before corresponding signal-log writes. Add a callback-context guard before accidental direct submission.
    4. On failure, exception, missing IDs or uncertain submission, do not assign intended position. Preserve last-known state, block entries, reconcile IB positions/open orders/executions and log the mismatch. Never auto-retry; cancellation without a later exit fill remains unresolved.
    5. Preserve strategy-defined reversal legs/prices/brackets, gate/session/pending/reconnect controls, OBSERVE and no-backdated-order behavior. Discard or ghost-adopt stale/backfilled requests; valid current-bar requests retain their argument snapshot.
    6. Add callback-aware tests for both reversals, cancellation followed by IB.sleep, no nested calls, queue de-duplication/priority, failed/partial/uncertain submissions, stale requests, scheduled flattening and OBSERVE.
    7. On paper IB, validate filled reversals in both directions with old-bracket cancellation, actual exit fills, new-bracket/order-ID registration and no unexpected residual positions/orders. Exercise simulated submission failure and broker reconciliation; offline tests alone do not enable real-money use.
    8. After verification, update shared and strategy documentation, module docstrings and actual task/test counts. Documentation changes alone do not complete this task.

## Status Overview

| Subsystem | Status |
| --- | --- |
| VS_4003 | See [TASKS/VS_4003_tasks.md](TASKS/VS_4003_tasks.md) for strategy tasks, evidence and pending acceptance (21/24). |
| VS_4006 | See [TASKS/VS_4006_tasks.md](TASKS/VS_4006_tasks.md) for Mark Six research tasks and `NO_PREDICTIVE_EDGE` verdict. |
| VS_4007 | See [TASKS/VS_4007_task.md](TASKS/VS_4007_task.md) for ES 1-min Kalman-RSI tasks: Phases 0–8 & T9.1–T9.3 complete (59 offline tests; 12m Backtest/WF/Look-Ahead/Monte Carlo 4/4 `PASS`; `6 liveTrade/S4007_liveRF.py` IB `OBSERVE` & Futu OpenD `SIMULATE` paper `PASS`); `T9.4` `REAL` remains `NO-GO`. |
| VS_0008_liveTrade (`doTrade0` per-leg TIF + orderTimeoutSec) | Code and offline tests done. |
| VS_0006_dataFunc (Multi-source `ingest.py --source <number>`, `VS_6003` IB ingestion + hole checker, `VS_6007` CSV ingestion) | Code, `VS_0001_docs/VS_6003_design.md`, and offline tests (`test_ingest.py`, `test_ingest_holes.py`) done. |
