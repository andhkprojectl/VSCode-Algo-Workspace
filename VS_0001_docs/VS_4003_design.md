# Design — S4003 ES Futures 1-Minute Strategy

This document contains only S4003-specific design. Shared ingestion, framework, execution, recovery, logging, configuration and acceptance requirements are defined in `PRD.md` and are not repeated here.

## FR-4003-1 Strategy Identity and File Layout

- Strategy ID: `S4003`.
- Strategy folder: `VS_4000_strategy/VS_4003_20260827_ES`.
- Instrument: ES futures on CME; `tickerType=FU`, `timeFrame=1min`, `tableName=ticker1Min`.
- Strategy class: `strategyS4003` in `2 Strategy/S4003_strategy.py`.
- Mode programs:
    - Backtest: `3 BackTest/S4003_backtest.py`.
    - Walk-forward: `4 Walk Forward Test/S4003_walkforward.py`.
    - Look-ahead: `5 OtherTest/S4003_lookAhead.py`.
    - Monte Carlo: `5 OtherTest/S4003_monteCarlo.py`.
    - Base live: `6 liveTrade/S4003_live.py`.
    - RF live: `6 liveTrade/S4003_liveRF.py`.
- Output root: `C:/Project/ProjectLife/VSCode Algo Workspace DataFile/VS_4003_20260827_ES`.
    - Backtest: `backTestResult`.
    - Walk-forward: `walkForwardTestResult`.
    - Look-ahead: `lookAheadTestResult`.
    - Monte Carlo: `monteCarloResult`.
    - Live: `liveTrade`.
- Reference outputs:
    - Backtest: `backTestResult/kimi/10` under the S4003 output root.
    - Other tests: `otherTestResult/glm/8` under the S4003 output root.

## FR-4003-2 Backtesting

### Outputs and baseline

`Backtest Test.outputFolder` contains:

- `S4003_4_randomforest_results.csv`: long-format section/metric/value table with reference_base, base(best params), enhanced statistics, T1/T2/T3 target/achieved/met flags, best parameters, RF thresholds, fold/sample/feature counts, predicted/kept/vetoed signals, OOS AUC, label definition and feature source.
- `S4003_4_randomforest_model.pkl`: final RF model, feature names/importances, thresholds, best parameters, phase-A/full search tables, per-trade labels with OOS probabilities, fold report and target report.
- `S4003_4_randomforest_feature_importance.csv`: feature and importance for all features.
- `S4003_4_<ts>.html`: enhanced statistics and equity chart.
- `S4003_4_<ts>.csv`: enhanced trades with entry/exit, P&L, cumulative P&L, bars held, MAE/MFE and exit reason.
- `S4003_4_explore_<ts>.csv`: per-bar OHLC and buy00/short00 signal exploration.

The console compares reference_base, base(best params) and RF-enhanced results and prints the T1/T2/T3 PASS/MISS table. S4003 base acceptance uses only reference_base: the original S4003_1 pure-AFL engine at configured Strategy parameters, with no daily stops and no RF. Base(best params) and enhanced results are research outputs and do not qualify either live variant for go-live. The reference_base trade list and signals feed S4003 Monte Carlo and look-ahead acceptance.

S4003 uses `commissionPerTrade=14.50` for one contract's completed round trip, including entry and exit, under the shared FR-3 commission formulas.

### Two-phase search and RF gate

`S4003_backtest.py` runs on S4003 1-minute MariaDB bars; empty `Backtest Test.startDate/endDate` means DB min/max for the ticker. Walk-forward and base live remain pure-AFL with daily stops unset. Only the backtest trains/searches RF; `S4003_liveRF.py` consumes the selected model and stops for inference.

1. **Reference and targets:** simulate Strategy-section parameters over the full test window.
    - T1 net profit: enhanced net >= reference net * `(1 + targetNetIncrease)`.
    - T2 win rate: enhanced win-rate % >= reference win-rate % * `(1 + targetWinRateIncrease)`.
    - T1/T2 improvements are relative; 0.15 means +15%, not percentage points.
    - T3 frequency: trades / trading days >= `targetTradesPer2Days / 2`; therefore 1.0 means >= 0.5 trades/day.
2. **Phase A/B:** Phase A searches `w1Grid x n1Grid x e1Grid` with daily stops disabled and `e1Grid=[4.0]`. Phase B expands the topK Phase-A candidates over `stn1Grid x sln1Grid`; null disables a stop.
3. **Daily stops:** key counters by the EXIT bar's ET calendar date. Block new entries once winning trades closed that day are `> stn1`, or losing trades (`pnl < 0`) are `> sln1`. Zero-P&L trades count in neither counter and open positions still exit normally.
4. **Candidate evaluation:** simulate -> build RF samples -> purged walk-forward RF -> gate-threshold search.
    - One sample per simulated trade. Use the parameter-independent S0001 feature set from `F6006_GeneralFeature_2_glm.ESFeatureEngineer`, taken at the SIGNAL bar (`entry_bar - 1`). Label `y=1` when trade net P&L > 0, otherwise 0. Drop feature columns with > 30% NaN, then samples with any remaining NaN.
    - `RandomForestClassifier(n_estimators=400, max_depth=6, min_samples_leaf=5, class_weight='balanced', random_state=seed)`.
    - Split samples chronologically into nFolds contiguous folds. Fold k trains on earlier samples whose `exit_bar < entry_bar(first test sample) - purge_gap`, where `purge_gap = max(exit_bar - entry_bar over all samples) + 10`. This is an expanding, past-only label-horizon purge.
    - Skip folds with fewer than minTrain training samples; their `p_oos` stays NaN and those signals are not vetoed. Produce OOS win probability per trade and per-fold AUC.
    - Search a shared long/short threshold grid 0.30..0.70 step 0.025 and a direction-specific grid 0.30..0.75 step 0.05. Drop trades below threshold and test kept-trade net/win/frequency against T1/T2/T3.
5. **Deterministic ranking:** candidates meeting all targets first; then number met; then worst-target ratio `min(net/target_net, win_rate/target_wr, freq/target_freq)`; then higher RF-gated net. If none meets all targets, report the best worst-target candidate without a silent pass.
6. **Final run:** re-simulate the winning `(w1,n1,e1,stn1,sln1)`, veto entries below selected OOS threshold, refit on ALL winning-config samples, and save model/thresholds/metadata. Parallel `nJobs` evaluation must be deterministic and identical to sequential output; 0/empty selects min(8, CPU cores), while 1 is sequential.

The saved bundle retains `model`, `feature_names`, `threshold_long`, `threshold_short`, and `best_params` (`w1`, `n1`, `e1`, `stn1`, `sln1`, `exit_cost`), plus `symbol`, `timeFrame`, `trainingStart`, `trainingEnd`, `createdAt`, `entryPriceMode` and feature-engineering version.

## FR-4003-3 Walk-Forward Test

### Parameters, calibration and folds

- The tuned pair is always `w1` (profit-take weight) and `n1` (maximum open-position period in bars). Config mapping is `param1=w1`, `param2=n1`.
- `e1` is not tunable: `fixedParam=e1`, pinned to `[4.0]`. Its value comes from the fixed entry-offset design in FR-4003-6, not from data; a one-value grid cannot measure sensitivity.
- The config grids are the source of truth. S4003 uses `iisDays=14`, `oosDays=1` and `oosStepDays=1` in its standard config.
- Before the first fold, grid-search w1 x n1 on the calibration window for parameter analysis. `calibDays` is calendar days from `analysisStart`; calibration ends strictly before the first OOS day and never touches OOS data.
- Select the OOS-day gate on the last `gateSelectDays` calibration trading days using a mini walk-forward over `gateWrGrid`; a gate is viable when taken on at least `gateMinTaken` mini-days.
- Per fold, grid-search w1 x n1 over IIS. Selection target is win rate, with net profit as tie-break. A config needs at least `minIsTrades` IIS trades to be selectable. If none qualifies, rank by IIS trade count, win rate and net, and flag `is_fallback`.
- Trade an OOS day only when its IS-selected config passes the calibration-selected gate: IIS win rate >= gate threshold AND IIS net > 0. Gated-out days produce no OOS trades and `taken=false`; the final blank-OOS row carries the same flag as `gate_take`.
- Use the shared PRD aggregate OOS verdict with S4003 `winRateTarget=60`. The final blank-OOS row supplies next-day w1/n1 and gate_take only.
- The HTML report shows w1/n1 selected after IIS for application to the next OOS day.
- `WalkForward Test.lookbackBars` defaults to 100 for simulated-window engine warm-up.

### Daily live-update specialization

- The S4003 base-live daily run uses `analysisEnd=latest complete trading day`, `analysisStart=analysisEnd - 60 calendar days`, and `endDateIsOOS=0`.
- This rolling approximately two-month evaluation uses the configured 28 calendar days of calibration plus approximately 30 OOS trading days. It is separate from the shared acceptance window.
- The daily result file is `S4003_7_walkforward_results.csv` (or its HTML report) in `walkForwardTestResult`.
- Copy the final blank-OOS row's w1/n1 and `taken` flag to `Live Trade.w1/n1/gateTake` only when the shared aggregate verdict passes. `gateTake=false` suppresses new BUY/SHORT entries; exits, broker brackets and Friday flatten remain active.
- Base live exports/reloads w1/n1/gateTake; fixed e1=4.0 needs no daily export. LiveRF takes engine parameters from its model bundle and reuses only gateTake from this output.

## FR-4003-4 Other Tests

- Run `S4003_lookAhead.py` and `S4003_monteCarlo.py` against `strategyS4003` and the S4003 `ticker1Min` data.
- Use the configured `lookAheadTestResult` and `monteCarloResult` paths listed in FR-4003-1.
- S4003 Monte Carlo reports final equity, annual return, maximum drawdown and drawdown percentiles, equity/drawdown charts, probability of success and probability of ruin under the shared PRD definitions.
- Acceptance uses the S4003 reference_base trade list/signals, not optimized or RF-enhanced variants.

## FR-4003-5 Configuration Specializations

- ES uses `positionSize=1`, `tickSize=0.25` and `pointValue=50.0` USD per index point.
- Live initialization uses `initMonths=3` and `tableName=ticker1Min`.
- Live `lookbackBars` must be >= 1000; the current config uses 3000. Percentile(100) and vwap50 need at least 150 bars, while Wilder ATR14 needs approximately 500 bars to converge bit-exactly. A smaller window can silently diverge from full-history backtests.
- Flush the last 12 minutes of bars every 8 wall-clock minutes using `dbFlushLookbackMin=12` and `dbFlushEveryMin=8`, excluding the incomplete current minute.
- Base-live reload whitelist: `w1`, `n1`, `gateTake`, `isDebug` only. w1 must be within the walk-forward grid span [1.5,2.5], n1 an integer in [10,25], and gateTake boolean. Validate/apply `{w1,n1,gateTake}` atomically; defer w1/n1 changes while a position is open under the shared PRD rule.
- Session keys are `cmeOpenTime` and `cmeCloseTime` in America/New_York.
- `isConFuture` and `futureExpireDate` select continuous versus specific ES contracts (for example expiry `202609`).
- LiveRF adds `Live Trade.rfModelPath`; it does not create a `Live Trade RF` section. Its `isMktOrder`/order semantics must agree with the model bundle's `entryPriceMode`.

## FR-4003-6 Live Trading

1. **Variable definitions**
    - `atr14`: ATR of the last 14 bars.
    - `atr14_1`: previous bar's atr14.
    - `max14_3`: maximum atr14 of the last 3 bars.
    - `max14_3_1`: previous bar's max14_3.
    - w1 and n1 are configurable in the S4003 config.
2. **Trade price (`doTrade0.limit_price`)**
    - BUY: next bar's open - `atr14_1/4`.
    - SELL: next bar's open.
    - SHORT: next bar's open + `atr14_1/4`.
    - COVER: next bar's open.
3. **Stop-loss price (`doTrade0.stop_loss_price`)**
    - BUY: next bar's open - `max14_3_1`.
    - SHORT: next bar's open + `max14_3_1`.
4. **Profit-take price (`doTrade0.profit_take_price`)**
    - BUY: next bar's open + `w1*max14_3_1`.
    - SHORT: next bar's open - `w1*max14_3_1`.
5. **Fixed entry offset:** e1 is unused by the strategy formula; entry offset is permanently `atr14_1/4`.
6. **Broker-authoritative stop/profit:** live evaluation sets `simulate_stop_profit=False`; stop-loss/profit-taking is handled only by broker-native bracket children. Simulated OHLC stop/profit events do not create actual fills, flatten live state or consume n-bar eligibility. Backtest/walk-forward retain their research stop/profit simulation.
7. **SELL/COVER generation**
    - Actual broker-side stop-loss or profit-take execution exits the position and clears adopted engine state through position reconciliation.
    - Otherwise, force SELL/COVER after n1 bars even when price previously crossed the simulated stop/profit levels without an actual child fill.
    - n1 is the maximum number of completed 1-minute bars that a filled position may remain open. Let F be the bar containing the confirmed entry fill; F is bar 0. An unfilled pending entry has no n1. If still open at the open of F+n1, generate SELL for long or COVER for short at that bar's open. Example: n1=15 and a fill in the 10:00 bar produce an exit at the 10:15 bar open.
    - Repeated same-direction signals do not reset/extend/defer n1. A reversal closes the old trade and starts a new n1 timer from the new confirmed fill bar. Active n1 is snapshotted at entry; config reload does not modify an open trade.
8. **Same-bar re-entry:** after SELL or COVER, do not enter BUY or SHORT in the same bar.
9. **Position equality and ghosts:** broker position should equal strategy position for fixed one-contract trading, subject to rule 13 and the shared startup guard. Engine-only ghost positions are intentional, logged and dispatch no orders: ghost-adopted startup trades, entries suppressed by gateTake/session gates, and the stale engine trade after Friday flatten; their later exits are suppressed too. Fatal mismatches are unexpected broker positions/pending orders (including manual/external fills), broker disagreement with a live non-ghost strategy position, or a live strategy position absent at the broker. Log and stop on fatal mismatch.
10. **Startup guard:** use PRD FR-6's existing-position/pending-order log-and-stop rule for ES without modification.
11. **CME session and Friday flatten**
    - Weekly open is Monday and weekly close is Friday. Tuesday/Wednesday/Thursday trading is available 24 hours, subject to the daily maintenance break. Saturday/Sunday cannot trade; Sunday Globex bars are warm-up only until the Monday gate opens.
    - Monday open and Friday close come from `cmeOpenTime`/`cmeCloseTime`. Ignore the 17:00-18:00 ET maintenance break Monday-Friday for trading; no bars are expected during that break, weekends or CME holidays.
    - Five minutes before Friday `cmeCloseTime`, place no new orders and cancel every unfilled entry parent and bracket children even when flat. Force SELL/COVER any open position with a limit at the last traded price at flatten time: the close of the most recent 1-minute bar at T-5. This is immediately marketable but caps slippage.
    - CME close time may differ by weekday; use the configured Friday close rather than assuming Monday and Friday are identical.
12. **Reversals and conflicting exits**
    - BUY while short: one `doTrade0` call with COVER `positionSize` then BUY `positionSize`; submit an independent Day COVER order and a GTD BUY entry with a new one-contract bracket. Their net effect is a 2x buy without expanding the new bracket to 2x. Cancel the old short bracket first with `cancel_pending_order`.
    - SHORT while long: one `doTrade0` call with SELL `positionSize` then SHORT `positionSize`; submit an independent Day SELL order and a GTD SHORT entry with a new one-contract bracket. Their net effect is a 2x sell without expanding the new bracket to 2x. Cancel the old long bracket first.
    - A bracket exit and a new entry signal on the same bar are not allowed.
13. **Partial-fill assumption:** because position size is small, strategy position accounting assumes no partial fills. This does not remove the shared requirement to audit every actual partial execution.
14. **S4003 `reqHistoricalData` settings**
    - `barSizeSetting='1 min'`.
    - `durationStr='5 minutes'`.
    - `whatToShow='TRADES'`.
    - `useRTH=false` because this trades CME futures.
    - Timestamp/formatDate handling follows the shared PRD without an S4003 override.
15. **Connection/stream recovery:** use PRD FR-6's 14-attempt retry, reconnect-repair-validation, accepted-gap and terminal-failure rules for both base live and liveRF. Implemented under T4.11/T8.4 and T4.12/T8.5; no S4003 override.
16. **Queued order dispatch:** use PRD FR-6's immutable queue, callback guard, main-loop execution and failure-safe reconciliation for both base live and liveRF. Implemented under T4.13/T8.6; offline tests and paper-IB reversal/failure validation are complete. No S4003 override.

## FR-4003-6A RF-Enhanced Live Trading (implemented T8.2/T8.3; acceptance pending)

1. **Concrete variant:** `6 liveTrade/S4003_liveRF.py` reuses the shared behavior and S4003 base-live stream/order/DB/session safety without changing `S4003_live.py` or walk-forward. `3 BackTest/S4003_backtest.py` is its only RF trainer/searcher.
2. **Command dispatch:** `python liveTrade.py --strategy S4003` explicitly runs `6 liveTrade/S4003_liveRF.py`, not base live. An absent RF file produces an actionable error with no base fallback. Pure-AFL base remains available only by directly running `python "VS_4000_strategy/VS_4003_20260827_ES/6 liveTrade/S4003_live.py"`; unrelated strategy mappings are unchanged.
3. **Model ownership:** the active bundle supplies RF model, ordered feature names, long/short thresholds and `w1/n1/e1/stn1/sln1/exit_cost`. String `"none"` daily stops map to None. Base `Live Trade.w1/n1` are not liveRF engine inputs. `exit_cost` is for simulation/labels/daily-stop parity only; actual commissions come from IB.
4. **Active model:** the candidate is `Backtest Test.outputFolder/S4003_4_randomforest_model.pkl`; the operator-promoted active file is `Live Trade.rfModelPath`. LiveRF computes/logs its SHA-256 and validates the bundle against ES, 1min and S4003 entryPriceMode/order semantics under the shared startup rules.
5. **S4003 inference:** prepare `strategyS4003._prepare()` on the latest `lookbackBars`. For an eligible entry, call `F6006_GeneralFeature_2_glm.ESFeatureEngineer.build_all()` on the same rolling OHLCV window and lowercase-column convention as backtest. Select `features.iloc[-2]`, the completed signal bar (`entry_bar - 1`), never the just-opened row, and order columns exactly by `feature_names`.
6. **Direction thresholds:** accept BUY at `pWin >= threshold_long` and SHORT at `pWin >= threshold_short`. Preserve/log `RF_UNAVAILABLE` on missing features/prediction failure according to the shared fail-open rule; vetoes affect entries only.
7. **Decision persistence and engine:** key persistent decisions by entry-bar timestamp and model hash so rolling recomputation cannot accept an old veto late. Apply masks before `simulate_with_daily_stops()` with bundle w1/n1/e1/stn1/sln1 and the FR-4003-2 exit-date counters. LiveRF reuses gateTake from walk-forward in addition to session/Friday controls.
8. **S4003 logs:**
    - `outputFolder/S4003_liveRF_decisions.log`, CSV header `dateTime,entryBar,signalBar,symbolName,direction,pWin,threshold,decision,reason,modelHash,w1,n1,e1,stn1,sln1`. Decision/reason values include ACCEPTED, VETOED, RF_UNAVAILABLE, GATE_TAKE, SESSION_CLOSED and POSITION_ALREADY_OPEN; non-applicable fields are empty.
    - `outputFolder/S4003_liveRF_signals.log`, using the shared 17-column schema with `programName=S4003_liveRF.py`. Every FILL_ORDER includes `parentOrderId`: a parent fill uses its own order ID, while a stop-loss/profit-taking child fill uses the actual IB parent entry order ID.
    - `outputFolder/S4003_liveRF_debug.log` and `outputFolder/S4003_liveRF_doTrade0_debug.log`.
    - Base live uses `outputFolder/S4003_live_signals.log` and `outputFolder/trade_debug.log`; its configured signal-log path is `C:/Project/ProjectLife/VSCode Algo Workspace DataFile/VS_4003_20260827_ES/liveTrade/S4003_live_signals.log`.
9. **Daily promotion specialization:** run `python backtest.py --strategy S4003` after DB/hole checks with a rolling Backtest Test window ending at the latest complete day. Review console BEST PARAMETERS and `S4003_4_randomforest_results.csv`, including all T1/T2/T3 targets, samples/folds, features, thresholds and metadata. Copy only a passing candidate from `Backtest Test.outputFolder` to `Live Trade.rfModelPath`; otherwise retain the previous bundle. A documented rolling training start may be 60 calendar days earlier when sample counts suffice. Restart only while flat with no pending orders; no hot reload or mid-trade model/parameter/bracket replacement.
10. **Verification/status:** wrapper selection, missing-file and argument-forwarding tests are implemented. RF offline tests cover S0001 alignment/order/warm-up, threshold equality/directions, persistent vetoes, unavailable fallback, daily stops, model validation/restart/rollback, separate logs, frozen-model independent-reference parity and sub-minute inference. Go-live still requires an operator-promoted model, base acceptance, RF-specific OOS/look-ahead/Monte Carlo/risk review and paper OBSERVE/order/cleanup validation.

## S4003 Acceptance Specialization

- Base acceptance validates `strategyS4003` with fixed w1/n1, e1=4.0 and the walk-forward daily gate, using the shared PRD thresholds/protocol. Backtest evidence is reference_base only; base(best params) and RF-enhanced results are not base go-live evidence.
- Walk-forward and base live share `strategyS4003` plus the daily gate. Friday flatten and the week-open gate are live-only execution rules and are not part of acceptance simulation.
- LiveRF acceptance is additional to, never a replacement for, base acceptance. It uses the promoted bundle and the RF-specific checks in FR-4003-6A plus the shared PRD model acceptance requirements.
