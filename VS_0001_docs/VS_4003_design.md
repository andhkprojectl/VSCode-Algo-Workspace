### FR-4003-6 Live Trading
1. Variable definition
    - atr14 means ATR of last 14 bars
    - atr14_1 means previous bar atr14
    - max14_3 means maximum value atr14 of last 3 bars
    - max14_3_1 means previous bar of max14_3
    - w1 and n1 are configurable parameters in config file
2. trade price (parameter limit_price of function doTrade0)
    - for buy signal, trade price is next bar's open - atr14_1/4
    - for sell signal, trade price is next bar's open
    - for short signal, trade price is next bar's open + atr14_1/4
    - for cover signal, trade price is next bar's open
3. stop loss price (parameter stop_loss_price of function doTrade0)
    - for buy signal, stop loss price is next bar's open - max14_3_1
    - for short signal, stop loss price is next bar's open + max14_3_1
4. profit take price (parameter profit_take_price of function doTrade0)
    - for buy signal, profit take price is next bar's open + w1*max14_3_1
    - for short signal, profit take price is next bar's open - w1*max14_3_1
5. e1 is unused, entry offset is permanently `atr14_1 / 4
6. Yes, stop-loss and profit-take orders placed as broker-side brackets, suppose no need our program to handle. After either stop-loss or profit-take order is filled, program simulate stop loss and profit take event 
7. sell / cover generated for 3 cases
    - stop loss price reach (done by broker side, no need program handle)
    - profit take price reach (done by broker side, no need program handle)
    - n1 bars after buy or short signal, force sell or cover
    - `n1` is the maximum number of completed 1-minute bars that a filled position may remain open. Let `F` be the 1-minute bar containing the confirmed entry fill; `F` counts as bar 0. An unfilled pending entry has no `n1`. If the position is still open at the open of bar `F + n1`, generate SELL for a long or COVER for a short at that bar’s open. For example, `n1=15` and a fill in the 10:00 bar produce an exit at the 10:15 bar open.  
> Repeated same-direction signals do not reset, extend, or defer `n1`. A reversal closes the old trade and starts a new `n1` timer from the new confirmed fill bar. The active `n1` is snapshotted at entry; config reloads do not modify an open trade.
8. After sell or cover, must not enter buy and short in same bar
9. The broker position should always equal the strategy position (fixed 1-contract size, no partial fills per rule 13, no position at startup per rule 10). Tracked engine-only "ghost" positions are NOT mismatches: ghost-adopted trades at startup, suppressed entries under gateTake=false / the session gate, and the stale engine trade left after the Friday flatten are intentional, logged, and dispatch no orders; their later exits are suppressed too. Fatal mismatches (external error: write to log and stop program, same as rule 10) are: an unexpected position or pending order at the broker (including manual/external fills), a broker position that disagrees with a live (non-ghost) strategy position, or a live strategy position that cannot be found at the broker.
10. if live trade program start and there is already an open position or pending order (ES only), write to log and stop program
11. for CME exchange close time, suppose weekly open on Monday and close on Fri. Tue, Wed, Thu trade available 24 hours. Sat, Sun  cannot trade. Mon CME open time and Fri close time set in config file cmeOpenTime, cmeCloseTime. ignore daily maintenance break (17:00–18:00 ET) from Mon to Fri
12. some cases handle
    - BUY occurs while short (same-bar reversal, allowed): one doTrade0 call with two legs — COVER positionSize (closes the short) + BUY positionSize (opens the long, new stop/profit bracket attached to this leg). Net effect equals a single 2x buy order. The old short's bracket is cancelled first (cancel_pending_order).
    - SHORT occurs while long (same-bar reversal, allowed): one doTrade0 call with two legs — SELL positionSize (closes the long) + SHORT positionSize (opens the short, new stop/profit bracket attached to this leg). Net effect equals a single 2x sell order. The old long's bracket is cancelled first (cancel_pending_order).
   - A bracket exit and a new entry signal occur on the same bar. Not allow
13. Since position size is small, ignore parital filled order, assume place order do not happen partial fill
14. reqHistoricalData
    - durationStr. set to 5 minutes
    - whatToShow. set to TRADES
    - useRTH. set to false since trade CME future
    - formatDate. set to 1 (live stream only; ingestion uses formatDate=2 and
      normalizes UTC -> naive US/Eastern; all DB datetime1 values are ET-naive,
      and a trading day is the ET calendar date of the bar timestamp)
15. IB connection/stream recovery (14-attempt retry implemented under T4.11/T8.4; reconnect repair implemented under T4.12/T8.5)
    - Apply one retry sequence per startup or mid-session outage to both base live and liveRF. Socket disconnects and `keepUpToDate` stream cancellation/subscription failure enter the same recovery path; a failed subscription counts as a failed attempt.
    - Make 14 total attempts. The waits between attempts 1-6 remain 5, 5, 60, 60, 60 seconds. After attempt 6 fails, continue with attempts 7-14, waiting 300 seconds before each of those eight additional attempts. The complete wait sequence is 5, 5, 60, 60, 60, 300, 300, 300, 300, 300, 300, 300, 300 seconds.
    - Success on any attempt stops further waiting/retries, but new entries do not resume until this seven-step reconnect-repair procedure completes:
        1. Record the last in-memory bar timestamp when the outage/stream loss is detected and preserve strategy/order state.
        2. Reconnect with the 14-attempt schedule; socket recovery alone does not authorize entry dispatch.
        3. Before re-subscription or new entries, backfill `[last in-memory bar + 1 minute, previous completed minute]` through the existing startup IB/DB backfill path.
        4. Merge the repaired bars and upsert MariaDB idempotently, preserving ET-naive timestamps, excluding the incomplete current minute and preventing duplicates.
        5. Validate a complete, chronological, duplicate-free interval consistent with streamed bars, and log outage start/end, repaired range and bar count. The offline hole-check/repair SOP still applies before subsequent walk-forward runs or live restarts.
        6. If repair or validation fails, log `DATA_GAP_BLOCKS_ENTRIES` and suppress BUY/SHORT only. Continue broker brackets, SELL/COVER exits, Friday flatten and recovery attempts. Do not resume entries until validation succeeds; untradeable intervals require an explicit accepted-gap decision in `Live Trade.acceptedDataGaps`, a list of inclusive ET-naive `{start, end}` intervals fixed at startup, never a way to bypass missing data.
        7. Re-subscribe and evaluate only the current just-opened bar. Backfilled historical signals never dispatch orders. Preserve `trade_start_ts`, open-position/exit state, execution/order reconciliation and RF veto decisions.
    - Log every failed attempt and every scheduled wait. After attempt 14 fails, stop immediately with no attempt 15 and no final wait. Broker-side brackets remain active at IB, but program-managed n-bar exits and Friday flatten are unavailable while the program is disconnected or stopped; the terminal log must retain the manual-flatten warning when a position is open.

16. Queued order dispatch (implemented under T4.13/T8.6; offline tests complete, paper-IB validation pending)
    - IB callbacks only update data/evaluate strategy and enqueue immutable requests. They never call doTrade0, IB.sleep, blocking quote retrieval or order waits. Include entries, exits, both reversal directions and Friday flatten.
    - Requests use a lock-protected FIFO queue, carry bar timestamp/event/all order arguments/positionBefore/intended positionAfter and liveRF model identity/parameters, and are de-duplicated by strategy/bar/event. Main-loop processing is single-flight after callback return, with safety exits and Friday flatten ahead of new entries.
    - Execute doTrade0 on the existing IB connection from the main loop before the corresponding queued signal-log writes. A defensive guard rejects any accidental direct callback-context order call before submission. This prevents nested event-loop errors such as the 21:31 BUY+COVER failure after bracket cancellation.
    - On failure, exception, missing order IDs or uncertain submission, do not assign the intended new position. Preserve last-known state, block new entries, reconcile actual IB positions/open orders/executions and log an operational mismatch. Never automatically retry rejected/uncertain orders because partial submission may exist.
    - Reversal remains one doTrade0 call with COVER+BUY or SELL+SHORT legs and the same prices/brackets. Only actual IB executions prove the exit filled. Cancellation of the old bracket without a subsequent fill leaves an explicit unresolved state, not a presumed flat/reversed position.
    - Preserve gateTake/session/pending-order/reconnect-repair controls, OBSERVE behavior and no-backdated-order handling. Discard or ghost-adopt stale/backfilled historical requests; valid current-bar requests use their original argument snapshot.

### FR-4003-6A RF-Enhanced Live Trading (implemented T8.2/T8.3 code; acceptance pending)

1. **Separate variant:** `6 liveTrade/S4003_liveRF.py` reuses the base-live stream,
   order, DB, session and safety behavior above, but does not change
   `S4003_live.py` or walk-forward. Backtest `S4003_backtest.py` is the only RF
   trainer/searcher; liveRF performs inference only and never calls `fit()`.
2. **Model owns selected parameters:** the validated active model bundle supplies
   the RF model, ordered feature names, long/short thresholds and
   w1/n1/e1/stn1/sln1/exit_cost. `"none"` daily stops map to `None`. Base-live
   `Live Trade.w1/n1` values are not liveRF engine inputs. The backtest payload is
   extended with symbol, timeFrame, trainingStart/trainingEnd, createdAt,
   entryPriceMode and feature version; liveRF logs the active SHA-256 hash.
3. **Existing config section only:** add `rfModelPath` under `Live Trade`; do not
   create `Live Trade RF`. Reuse the existing outputFolder, lookbackBars, IB,
   order, liveTrade, gateTake and isDebug settings. `liveTrade=false` remains the
   safe default. LiveRF reloads only gateTake/isDebug periodically; model and
   engine parameter changes require a flat/no-pending-order manual restart.
4. **Startup validation:** load the active file once with joblib and use one thread
   for one-row prediction. Validate feature names, finite [0,1] thresholds,
   required parameters, symbol/timeframe and entryPriceMode/order consistency.
   Missing/invalid/mismatched models stop before any order dispatch; no default
   untrained model is allowed. Log path/hash, training window, feature version and
   all selected parameters/thresholds. Keep the previous active bundle for rollback.
5. **Completed-signal-bar inference:** on each just-opened bar, prepare the rolling
   window as base live. Skip RF when no eligible BUY/SHORT remains after base-engine
   position/pending-order eligibility, gateTake and session checks; allowed
   opposite-position reversals remain RF-eligible. Otherwise compute S0001 features
   on the same rolling OHLCV history and use `features.iloc[-2]`, which is the
   completed signal bar (`entry_bar - 1`), never the incomplete entry bar. Order
   columns exactly by model feature_names and validate rolling/full-history parity.
6. **Gate semantics:** one `predict_proba` call returns class-1 `pWin`; accept BUY
   at `pWin >= threshold_long` and SHORT at `pWin >= threshold_short`. Missing
   features/prediction errors preserve but do not claim RF approval for the base
   signal, and log `RF_UNAVAILABLE`. Vetoes affect entries only.
7. **Persistent decisions:** cache entry timestamp, completed-signal timestamp,
   direction, probability, threshold, decision/reason and model hash. Reapply every
   veto on later rolling computations so an old signal cannot enter late. Never
   re-evaluate old signals with another model or after restart/reconnect;
   trade_start_ts still blocks pre-start entries.
8. **Engine and daily stops:** apply RF masks before `simulate_with_daily_stops`
   using the bundle's fixed parameters. Daily win/loss counters use the ET date of
   the exit bar; zero-pnl trades count in neither and open positions still exit.
   gateTake, session gates and Friday flatten remain additional live-only rules.
   The bundle exit_cost supports simulation/labels only; actual fill commissions
   continue to come from IB executions.
9. **Daily manual promotion:** complete DB/hole checks, set Backtest Test to a
   rolling window ending at the latest complete trading day, run
   `python backtest.py --strategy S4003`, and review BEST PARAMETERS/results and
   T1/T2/T3/sample/model metadata. Copy a passing candidate from Backtest
   Test.outputFolder to `Live Trade.rfModelPath`; otherwise retain the previous
   active model. Do not transcribe model parameters into YAML. Restart only while
   flat with no pending orders and verify startup identity and initial decisions.
   No hot reload and no mid-trade parameter/bracket replacement in the initial version.
10. **Audit and acceptance:** write separate `S4003_liveRF_decisions.log` (CSV with
    dateTime, entryBar, signalBar, symbolName, direction, pWin, threshold, decision,
    reason, modelHash, w1, n1, e1, stn1, sln1), `S4003_liveRF_signals.log` (the
    FR-6 16-column schema with programName=S4003_liveRF.py),
    `S4003_liveRF_debug.log`, and `S4003_liveRF_doTrade0_debug.log`. Bid/ask logging
    queues work to the main event loop and never nests IB.sleep inside a callback.
    Require frozen-model parity, no-look-ahead tests, latency below the bar budget,
    RF risk review, OBSERVE and paper validation before real-money use.
11. **Command dispatch (implemented T8.3):** `python liveTrade.py --strategy S4003`
    explicitly runs `6 liveTrade/S4003_liveRF.py` instead of `S4003_live.py`.
    Missing RF files produce an actionable error rather than silently running base.
    The pure-AFL base remains available only through its direct program path; other
    strategy wrapper mappings are unchanged. Wrapper selection, missing-file and
    argument-forwarding tests are implemented; go-live acceptance remains pending.
