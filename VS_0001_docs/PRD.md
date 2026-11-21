# PRD — ES Futures 1-Minute Algo Trading System

## 1. Objective

Automated trading system for Multiple strategies, each strategy trades its own symbols, timeframe, broker.
Market data comes from Interactive Brokers (IB) via the TWS/Gateway API
The system supports 5 modes: data ingestion, backtesting, walk forward test, other test, and live trading.
Some files already exists in the workspace. Keep files unchanged if file name not specific in project structure

## 2. Modes

| Mode | Trigger | Data source | 
| --- | --- | --- | --- |
| Ingest | `ingest.py` | IB `reqHistoricalData` |
| Backtest | `backtest.py` | Local DB | 
| Walk-forward | `walkforward.py` | Local DB | 
| lookAhead | `lookAhead.py` | Local DB | 
| monteCarlo | `monteCarlo.py` | Local DB | 
| Live | `liveTrade.py` | IB `reqHistoricalData` + `keepUpToDate=True` + Local DB | 

## 3. Functional Requirements

### FR-1 Data Ingestion (non-live)

- Connect to IB TWS/Gateway (paper account first).
- Multiple programs, each program get its own symbol name, start date, end date, time frame (e.g. 1min, 5min, etc)
- Each program has a section in configuration file config.yaml with its own parameter
- parameter include symbol name, start date, end date, time frame, and output table name
- data save to mariaDb
- Bar timestamp contract (`datetime1`, all ticker tables):
    - Every bar timestamp is the bar OPEN time stored as NAIVE US/Eastern
      (America/New_York) wall-clock, second precision, no timezone suffix.
      Ingest fetches with formatDate=2 (UTC) and converts UTC -> ET -> tz-naive
      before saving (ibMarketData.py). Readers must treat the values as ET-naive
      and must NOT re-convert or reinterpret them as UTC.
    - "Trading day" everywhere (walk-forward windows, live evaluation, daily
      counters) = the ET calendar date (YYYY-MM-DD) of `datetime1`, NOT the CME
      session date. Example: Sunday 18:00-23:59 ET Globex bars belong to Sunday
      (warm-up only; the week-open gate blocks orders until Monday cmeOpenTime);
      bars from Monday 00:00 ET onward are Monday.
    - No bars are expected during the CME daily maintenance break 17:00-17:59 ET,
      weekends, or CME holidays (no trade and no data for those periods).
    - formatDate=1 appears only in the live-stream request (design rule 14);
      do not copy it into ingestion, which uses formatDate=2 + conversion.
- under folder VS_0006_dataFunc/VS_6003_GetMarketDataToDb
- Also check data integrity between start date and end date, if duplicate bar in table (duplicate means same date time and symbol in a table), remove latest record
- Ingestion also provides the hole checker used by the FR-6 data-completeness
  SOP: given symbol, table and window, it reports missing 1-min bars (per the
  FR-1 trading-day/maintenance-break rules) and is re-runnable after filling.
- run `ingest.py`


### FR-2 Strategy Framework

- Support multiple strategies. Each strategy has its own folder under parent folder
- parent folder is VS_4000_strategy
- strategy folder name is VS_4XXX_<YYYYMMDD>_<SYMBOL_NAME>, e.g. VS_4003_20260827_ES
- Some py programs for prelimiary test, in 1 Prelimary Test. Files in this folder can keep unchange
- strategy file put in folder "2 Strategy". strategy file name S4XXX_strategy.py, e.g. S4003_strategy.py
- strategy file has a class strategyS4XXX, e.g. strategyS4003
- strategy class within stratgey file, only 1 class
- Backtest, walkforward test, other test, live trade program call strategy class to trigger trading signal
- Trading signal is triggered, generate buy/sell/short/cover signal
- Parameter passed to strategy include symbol name, start date, end date, time frame, and position size
- Parameters save in strategy folder config.yaml
- testing or live data pass to strategy class for analysis 



### FR-3 Backtesting

- each strategy has its own backtest program in "3 BackTest" folder
- Backtest file name S4XXX_backtest.py, e.g. S4003_backtest.py
- run `backtest.py`
- backtest get data from folder VS_6004_GetDataFromMariaDb/VS_6004_GetDataFromMariaDb.py
- Parameter is symbol name, start date, end date, table name
- Output folder C:\Project\ProjectLife\VSCode Algo Workspace DataFile\<strategy folder name>\backTestResult
- Backtest outputs (config outputFolder):
    S4003_4_randomforest_results.csv   long-format section/metric/value table:
      reference_base / base(best params) / enhanced full statistics, targets
      (T1/T2/T3 target vs achieved + met flags), model (best parameters, RF
      thresholds, n_folds, purge_gap, n_samples, n_features, signals
      predicted/kept/vetoed, oos_auc_mean, label definition, feature source).
    S4003_4_randomforest_model.pkl     final RF model + feature names/importances,
      thresholds, best_params, phase-A and full search tables, per-trade labels
      with OOS probabilities, fold report, target report.
    S4003_4_randomforest_feature_importance.csv  feature, importance (all features).
    S4003_4_<ts>.html                  enhanced backtest statistics + equity chart.
    S4003_4_<ts>.csv                   enhanced trade list (entry/exit, pnl,
      cumulative pnl, bars held, MAE/MFE, exit reason).
    S4003_4_explore_<ts>.csv           per-bar signal explore (OHLC + buy00/short00).
  Console summary: reference vs best-base vs RF-enhanced comparison and the
  T1/T2/T3 PASS/MISS table. Acceptance (section 4) is read from the
  reference_base (original S4003_1) run — the pure-AFL engine at the
  configured Strategy-section parameters, with no daily stops and no RF —
  and the walk-forward test. base(best params) (daily stops) and the
  RF-enhanced run are research outputs only and do not qualify a strategy
  for go-live.
  Backtest acceptance runs use the §4 evaluation protocol window and minimum
  trade count; the reference_base run supplies the metrics (Sharpe, net
  profit %, win rate), and its trade list also feeds Monte Carlo and
  look-ahead (§4 protocol point 4).
  Reference output example: C:\Project\ProjectLife\VSCode Algo Workspace DataFile\VS_4003_20260827_ES\backTestResult\kimi\10
- Backtest may be run multiple times with different periods and parameter sets.
- net profit calculated (commission is PER ROUND TRIP: one `commissionPerTrade` charge per completed trade, entry + exit together; 14.50 covers the whole round trip for 1 contract and is deducted at sell/cover):
    - long position: (sell price − buy price) × pointValue × contracts − commission, where commission = `commissionPerTrade` (commissionType 1: per round-trip trade) or `commissionPerTrade` × contracts (commissionType 2: per contract per round-trip trade)
    - short position: (short price − cover price) × pointValue × contracts − commission, same commission rule
- Backtest computation (S4003_backtest.py; all parameters from config.yaml `Backtest Test`):
  The backtest is a two-phase parameter search plus a Random-Forest (RF) entry gate,
  run on 1-min bars from MariaDB (startDate/endDate empty = DB min/max for the ticker).
  Walk-forward and the existing `S4003_live.py` remain pure-AFL and do not load an
  RF model or use stn1/sln1. The separate `S4003_liveRF.py` (FR-6A/T8.2)
  consumes the offline-trained RF model and its selected daily stops for inference;
  it must never rerun the backtest/search/training per live bar. Only the
  reference_base run (config parameters, no daily stops, no RF) represents the
  base production engine. base(best params) and enhanced outputs do not by
  themselves qualify either live program for go-live; liveRF has the additional
  acceptance requirements in FR-6A and section 4.

  1. Reference run and targets: the Strategy-section parameters are simulated on the
     full test window. Targets are relative to that reference:
       T1 net profit : enhanced net profit >= reference net profit * (1 + targetNetIncrease)
       T2 win rate   : enhanced win rate % >= reference win rate % * (1 + targetWinRateIncrease)
                       (both are RELATIVE improvements, 0.15 = +15%, not percentage points)
       T3 frequency  : trades / trading days of the window >= targetTradesPer2Days / 2
                       (targetTradesPer2Days = 1.0 -> >= 0.5 trades/day)
  2. Phase A: grid w1Grid x n1Grid x e1Grid, daily stops disabled. Phase B: the topK
     Phase-A candidates (by the ranking rule below) are expanded over
     stn1Grid x sln1Grid (daily-stop variants; null = stop disabled).
  3. Daily stops: counters are keyed by the EXIT bar's calendar date. New entries on
     a day are blocked once winning trades closed that day > stn1, or losing trades
     (pnl < 0) closed that day > sln1. Zero-pnl trades count in neither counter;
     open positions still exit normally. Walk-forward and `S4003_live.py` run with
     both unset. `S4003_liveRF.py` uses the selected values from its active model
     bundle and applies the same exit-date counters during inference (FR-6A).
  4. Candidate evaluation (every candidate, both phases): simulate -> RF samples ->
     purged walk-forward RF -> gate-threshold search.
     - Samples: one per simulated trade; features = S0001 feature set from
       F6006_GeneralFeature_2_glm.ESFeatureEngineer (parameter-independent), taken at
       the trade's SIGNAL bar (entry_bar - 1). Label y = 1 if trade net pnl > 0 else 0.
       Drop feature columns with > 30% NaN, then samples with any remaining NaN.
     - Model: RandomForestClassifier(n_estimators=400, max_depth=6,
       min_samples_leaf=5, class_weight='balanced', random_state=seed).
     - Purged walk-forward: samples split chronologically into nFolds contiguous
       folds; training set for fold k = earlier samples whose exit_bar <
       entry_bar(first test sample) - purge_gap, with purge_gap =
       max(exit_bar - entry_bar over all samples) + 10 bars (label-horizon purge,
       expanding past-only). Folds with < minTrain training samples are skipped
       (their p_oos stays NaN and such signals are never vetoed). Output:
       out-of-sample win probability per trade + per-fold AUC report.
     - Gate search: shared threshold grid 0.30..0.70 step 0.025 (same threshold for
       long and short) plus direction grid 0.30..0.75 step 0.05 for different
       long/short thresholds. Trades with p_oos < threshold are dropped; the kept
       trades' net / win rate / frequency are checked against T1/T2/T3.
  5. Best-candidate ranking (deterministic): (1) candidates meeting ALL targets
     first; (2) number of targets met; (3) worst-target achievement ratio
     min(net/target_net, win_rate/target_wr, freq/target_freq); (4) higher RF-gated
     net profit. If no candidate meets all targets, the best worst-target candidate
     is reported as such (no silent pass).
  6. Final run: full re-simulation with the winning (w1, n1, e1, stn1, sln1);
     entry signals whose OOS win probability < the selected threshold are vetoed;
     a final RF model is re-fit on ALL samples of the winning config and saved with
     its thresholds and metadata. Phase A/B evaluation is deterministic and may run
     in worker processes (nJobs) with identical results to sequential runs.


### FR-4 Walk-Forward Test
- The strategy has 2 tunable signal parameters — w1 (profit take weight) and n1 (max open position period in bars) — which form the tuned pair for every fold. e1 (entry limit-offset divisor; entry price = next bar open ± ATR14/e1) is NOT tunable: it is a fixed design constant, permanently 4.0 (VS_4003_design.md line 5: entry offset is permanently ATR14/4). Grids are defined in config.yaml `WalkForward Test` section (`param1` = w1, `param2` = n1, `fixedParam` = e1 pinned to `[4.0]`); the config is the source of truth for grid values.
- **Calibration phase (runs once, before the first fold):** grid-search the tuned pair w1 × n1 (e1 fixed at 4.0) on the calibration window (`calibDays`, strictly before any OOS day) for the parameter-analysis outputs, and select the OOS-day gate on the last `gateSelectDays` calibration trading days (mini walk-forward over `gateWrGrid`, minimum `gateMinTaken` taken days). The tuned pair is always w1 + n1: calibration never re-selects which parameters to tune — a one-value `[4.0]` grid cannot measure e1 sensitivity, so e1's value comes from the design, not from data — and calibration never touches OOS data.
- **Per fold:** grid-search the tuned pair w1 × n1 over the in-sample window; selection target = win rate (tie-break: net profit; a config needs ≥ `minIsTrades` in-sample trades to be selectable); validate the selected pair on the OOS window.
- **OOS-day gate (per fold):** the fold's OOS day is traded only when its IS-selected config passes the gate chosen in the calibration phase (IS win rate ≥ gate threshold AND IS net > 0). Gated-out days produce no OOS trades (`taken` = false in the results; the endDateIsOOS=0 final row carries the same flag as `gate_take`).
- **Verdict:** a single aggregate over ALL completed folds — pooled OOS win rate (total wins / total OOS trades) vs `winRateTarget` → PASS/MISS; zero total OOS trades → MISS (no OOS trades). With `endDateIsOOS: 0` the final blank-OOS-date row supplies only the next day's w1/n1 and `gate_take`; it has no OOS metrics and plays no part in the verdict.
- Because the tuned pair is always w1 + n1, the base-live daily update SOP (FR-6) exports/reloads w1/n1 and gateTake; fixed e1 = 4.0 needs no daily export. LiveRF has the separate model-bundle SOP in FR-6A and reuses only gateTake from this walk-forward output.
- Acceptance runs (go-live) use the §4 evaluation protocol: a 12-month window with endDateIsOOS=1 and >= 100 OOS trades; the daily endDateIsOOS=0 run is for base-live w1/n1/gateTake updates (and liveRF gateTake) only and is not acceptance evidence.
- The base daily live-update SOP (FR-6) uses a rolling 60-calendar-day window (analysisEnd = latest complete trading day, analysisStart = analysisEnd - 60), with endDateIsOOS=0. Only the acceptance run uses the 12-month window with endDateIsOOS=1 and the >= 100 OOS trades minimum.
- Live-only execution-session rules (FR-6): the Friday flatten and week-open gate are NOT simulated in backtest or walk-forward; they are execution-time safety rules, not strategy logic. The base "same engine" requirement means the signal/trade engine (`strategyS4003` + daily gate) is identical, not the session calendar. Acceptance metrics may therefore include a small number of trades in session windows live skips; that divergence is accepted and intentional. LiveRF's model/daily-stop behavior is separately defined in FR-6A.
- Walk-forward test uses rolling window approach with overlapping in-sample (IIS) and out-of-sample (OOS) periods.
- optimize target win rate
- IIS/OOS window size are in strategy config file: IIS window size: 14 trading days, OOS window size: 1 trading day
- IIS window size counts trading days (days with bars in the DB), not calendar days: the in-sample window of an OOS day is the last N trading days strictly before it
- config parameter endDateIsOOS: 1 = analysisEnd is the last OOS day (last results row has OOS date = analysisEnd); 0 = analysisEnd is the last IIS day (results get one extra final row with blank OOS date, carrying the w1/n1 selected for the next trading day; its OOS columns stay blank until that day has bars in MariaDB)
- start date, end date, step of IIS are configured in the strategy config file
- each strategy has its own backtest program in "4 Walk Forward Test" folder
- Walkforward file name S4XXX_walkforward.py, e.g. S4003_walkforward.py
- run `walkforward.py`
- walkForwardTest get data from folder VS_6004_GetDataFromMariaDb/VS_6004_GetDataFromMariaDb.py
- Parameter is symbol name, start date, end date, table name
- Output folder C:\Project\ProjectLife\VSCode Algo Workspace DataFile\<strategy folder name>\walkForwardTestResult
- Output file: comparison csv, parameter analysis, parameter value, walkForwardTest result (html format)
- Output: best parameter set per fold + aggregated out-of-sample performance.
- in html, please show result of walkforward parameter w1, n1 after testing IIS and going to apply to next day OOS


### FR-5 Other Test
- each strategy has its own other test program in "5 OtherTest" folder
- Other Test include 2 types: Look Ahead and MonteCarlo
- Other test file name S4XXX_lookAhead.py and S4XXX_monteCarlo.py, e.g. S4003_lookAhead.py and S4003_monteCarlo.py
- run `lookAhead.py`, `monteCarlo.py`
- otherTest get data from folder VS_6004_GetDataFromMariaDb/VS_6004_GetDataFromMariaDb.py
- Parameter is symbol name, start date, end date, table name, and test type
- Output folder C:\Project\ProjectLife\VSCode Algo Workspace DataFile\<strategy folder name>\otherTestResult
- Output file: lookAhead|monteCarlo test result in html format. 
- lookAhead output html file show whether the strategy has look ahead bias (future data leakage)
- monteCarlo output html file show probability of success and max drawdown. Probability of success = share of the `numRuns` simulated equity paths whose final equity exceeds the initial balance (profitable paths). The report also shows probability of ruin (final equity ≤ 0); the two need not sum to 100% (a path can end positive yet below the initial balance). Max drawdown is per simulated path (peak-to-trough of the resampled equity); the §4 acceptance check uses the 95th percentile of that distribution
- refer to file in otherTestResult\glm\8 for reference other test result
- Other test may be run multiple times with different periods and parameter sets.
- lookAhead test perform test, try to find out is strategy has look ahead issue. 
- MonteCarlo test perform test, follow existin MonteCarlo py program logic


### FR-6 Live Trading
- Initialization:
    - When program start, 1) get last 3 months OHLCV data from MariaDb (3 months in config file field: initMonths), table ticker1Min and save to in-memory dataframe
    - show exactly IB symbol future full name to screen and debug log when program start
    - if last bar datetime in dataframe is not previous minute, call IB function to get OHLCV data, period from dataframe last bar to previous minute, logic base on ingest.py. Then save result to both in-memory dataframe and table ticker1Min
    - if Last DB bar later than the previous minute, ignore latest bar, get latest bar from IB
    - Data-completeness SOP (replaces the informal "no holes" assumption):
      1. Required coverage: for the live symbol/timeframe, ticker1Min must contain
         every expected 1-min bar for at least the last `initMonths` months up to the
         previous completed ET minute (and for any window used by backtest/walk-forward).
         Expected bars = every minute of every CME trading day, excluding the
         17:00-17:59 ET maintenance break, weekends and CME holidays (FR-1 convention).
      2. Hole detection: for each ET trading day in the window, a hole = any missing
         1-min bar between that day's first and last bar (17:00-17:59 ET excluded).
         A weekday with zero bars is flagged for operator confirmation (CME holiday
         vs missing data); a missing day is not silently accepted. Coverage check also
         requires the last DB bar to be within the last few minutes before startup.
      3. Gap filling: run `ingest.py` over each hole range (or the whole coverage
         window — upsert with isOverride=true is idempotent), using the same IB fetch
         path and ticker1Min table. Re-run the check until zero holes remain.
      4. When: (a) before every live start — live init then only handles the
         last-bar-to-previous-minute tail, which it already does; (b) before each
         daily walk-forward run in the 0:00 SOP, since WF results on incomplete data
         are invalid; (c) after any IB outage or failed ingest.
      5. Failure: if holes remain (IB cannot supply them), do NOT start live (same as
         the init-DB-failure rule) and log the unfilled ranges. Genuinely untradeable
         periods (exchange halts) must be recorded as accepted gaps explicitly by the
         operator, never silently skipped.
      6. Relationship to the reconnect rule (updated under implemented T8.5/T4.12):
         this remains an OFFLINE DB-repair procedure required after any outage,
         before the next walk-forward run or next live start. The planned
         mid-session reconnect-repair procedure is additional and does not
         replace this SOP. New entries must remain blocked until the live
         in-memory repair and validation succeed; startup still retains the
         stricter rule that any unfilled holes prevent live startup.
    - if iinit DB failure, stop program
- Data: `ib.reqHistoricalData(..., barSizeSetting='1 min', keepUpToDate=True)`.- Maintain rolling bars in an in-memory pandas DataFrame (updated in the callback).
- Timestamps: MariaDB bars and the rolling live DataFrame use the FR-1 naive
  US/Eastern convention. tz-aware IB timestamps are converted to ET before use;
  naive ones are taken as already ET. A trading day = the ET calendar date of
  the bar timestamp. Signal/debug log timestamps are ET as well.
- On each new bar (callback trigger) open, i.e. `hasNewBar` event, trigger buy/sell/short/cover signal, logic based on walk-forward. The existing `S4003_live.py` loads no model file and uses pure-AFL logic with fixed w1/n1 from config. RF inference belongs only to the separate `S4003_liveRF.py` path defined in FR-6A.

file S4003_walkforward.py, but no need to do walkforward test, simply use fix w1, n1 set in config.yaml.
    - no need to do IIS optimize w1, n1 and OOS, simple set w1, n1 to config file
    - For live trade, w1/n1 are updated manually once per day, before 0:00 ET:
        - 1. Before each daily run, update config.yaml `WalkForward Test` so the
             analysis window ROLLS instead of rerunning the same dates:
               analysisEnd   = the latest complete trading day with bars in MariaDB
                               (usually yesterday; the data-completeness SOP must have
                               filled the DB through that day)
               analysisStart = analysisEnd - 60 calendar days
               endDateIsOOS  = 0 (unchanged)
             This is a rolling ~2-month evaluation: 28 calendar days of calibration
             (unchanged calibDays) plus ~30 OOS trading days, so each daily run sees
             a fresh OOS day and a rolling sample for the gate and verdict. It is NOT
             the 12-month acceptance run (§4 protocol); the daily window and the
             acceptance window are separate on purpose.
             Then run `walkforward.py`.
        - 2. Open the output `S4003_7_walkforward_results.csv` (or the html report) in the walkForwardTestResult output folder.
        - 3. Verdict check: the walk-forward verdict is the report's single aggregate verdict — pooled OOS win rate over ALL completed folds vs `winRateTarget` (FR-4 verdict rule; zero total OOS trades = MISS). The blank-OOS row has no OOS metrics, so it can never supply this verdict by itself. If the verdict is MISS, do not update — keep the previous day's w1/n1/gateTake and stop here.
        - 4. Take the **last row — the one with a blank OOS date** (it carries the w1/n1 selected from the last `iisDays` in-sample days, intended for the next trading day). Do not copy any row that has an OOS date — those were validated on a day that has already passed.
        - 5. Write those w1/n1 values and the row's `taken` flag (as `gateTake`) into config.yaml `Live Trade` section. `gateTake: false` means the daily gate says skip this day: the live program suppresses new BUY/SHORT entries (open-position exits, broker-side brackets and the Friday flatten are unaffected).
        - 6. The live program reloads config at 0:00 ET (see config reload rule) and trades with the new values from then on.
        - If the walk-forward was not run on a given day (holiday, forgotten), the program keeps trading with the existing config values; stale parameters are not an error.
    - Config reload (base `S4003_live.py`): the program re-reads config.yaml every 15 wall-clock minutes (at minute 0, 15, 30, 45 ET) so the daily manual w1/n1 update is picked up without a restart. LiveRF instead follows the FR-6A model-bundle startup/restart rules and reloads only gateTake/isDebug.
        - **Reloadable keys (whitelist): `w1`, `n1`, `gateTake`, `isDebug` only.** All other keys (positionSize, tradeHost/tradePort clientId, liveTrade, lookbackBars, initMonths, orderTimeoutSec, tickSize, pointValue, isMktOrder, isIntraDay, …) are fixed at startup; if a reload detects a change in a non-whitelisted key, write a warning to the debug log ("restart required to apply") and keep running with the startup value. (Changing positionSize mid-session would break broker-vs-strategy equality, design rule 9.)
        - **Failure:** if the YAML is malformed or any reloadable value is missing/invalid at reload, keep the last good values, write the error to the debug log, and continue trading. A bad edit must never crash or stop the session. Validity ranges: `w1` float within the walk-forward grid span [1.5, 2.5]; `n1` integer within [10, 25]; `gateTake` boolean. `{w1, n1, gateTake}` come from the same walk-forward row and are validated and applied as one unit — if any one is invalid, none of them change.
        - **Open-position deferral:** if a position is open at reload time, store the new w1/n1 as pending and apply them when the engine is flat (bracket exit, n1 exit, or reversal). The open trade keeps the w1/n1 it was entered with, so the engine's view of the trade and the broker's resting bracket always agree. New entries after the flat point use the new values. `gateTake` is not deferred: it applies immediately, since it only suppresses new entries.
    - If there is BUY/SELL/SHORT/COVER signal, create an order request and queue it for main-loop execution; do not call `doTrade0` directly inside the IB callback.
- **Queued order dispatch (implemented under T8.6/T4.13; offline tests complete, paper-IB validation pending):** eliminate nested IB event-loop execution and failed-order position corruption using this design:
    1. `on_bar_update()` and other IB callbacks may update bars, evaluate strategy state and enqueue an immutable order request, but must never call `doTrade0`, `IB.sleep()` or blocking quote/order waits. This applies to entries, ordinary exits, both reversal directions and Friday flatten.
    2. Each request carries the event, bar timestamp, all doTrade0 price/quantity/TIF/slippage arguments, positionBefore/intended positionAfter, and liveRF model hash/fixed parameters as applicable. Use a lock-protected FIFO queue and de-duplicate by strategy/bar/event so a callback cannot submit the same request twice.
    3. The main IB event-loop path processes one request at a time after the callback returns. Safety exits and Friday flatten have priority over new entries. Call `doTrade0` on the existing IB connection before draining the corresponding signal-log queue; cancellation, quote and position waits are valid only in this main-loop context.
    4. Add a defensive callback-context guard so any accidental direct doTrade0 call from an IB callback fails before order submission with an actionable error instead of partially executing a reversal.
    5. On `doTrade0Result <= 0`, an exception, missing order IDs or otherwise uncertain submission, never assign the intended new position blindly. Preserve last-known state, block new entries, reconcile actual IB positions/open orders/executions, and log an operational mismatch error. Do not automatically retry a rejected or uncertain order because a partial submission may already exist.
    6. Preserve the existing one-call/two-leg reversal semantics and bracket prices, but only actual IB executions prove that a cover/exit filled. A failed reversal after bracket cancellation must remain explicitly unresolved rather than appearing flat or reversed in strategy state.
    7. Preserve gateTake, session, pending-order, reconnect-repair and no-backdated-order controls. OBSERVE never calls doTrade0. Backfilled or stale historical requests are discarded/ghost-adopted without order dispatch, while valid current-bar requests retain their original argument snapshot.
    - When there is new bar, evaluation to trigger buy/sell/short/cover signals uses the OHLCV data not include newly opened bar. if last bar (not newly bar) has buy/short signal, buy/short next bar, i.e. the newly bar. buy/short trade price, stop loss price, profit take price refer to VS_4003_design.md file logic
    - rolling DataFrame starts with `initMonths` months of history and is trimmed on every new bar to a rolling window of `initMonths` before the latest bar — memory stays bounded, it does not grow indefinitely.
    - only the latest `lookbackBars` bars are passed to the engine per evaluation (`lookbackBars` in config file).
    - `lookbackBars` must cover indicator warm-up, not just signal lookback: percentile(100) and vwap50 need ≥ 150 bars, and the Wilder ATR14 recursion needs ~500 bars to converge bit-exactly. Keep `lookbackBars` ≥ 1000 (current config: 3000). If set lower, live signals can silently differ from backtest signals computed on full history.
- On signal: buy, sell, short, cover
- Position is parameter in strategy local configure file. default 1 contract
- Order execution via IB TWS/Gateway API (function `doTrade0` in `VS_0008_liveTrade/ibAutotrade.py`). 
- Log actual IB execution/fill details to MariaDB table `tradeExecution`. If db connect failure, ignore update DB and write failure message to debug log. A MariaDB failure must not suppress the corresponding `FILL_ORDER` signal-log record.
- For every 8 minutes, update last 12 minutes bars (exclude current minute bar) from in-memory dataframe to database
    - Wall-clock minutes
    - Upsert after 8 minutes
    - if db failure, ignore and wait next 8 minutes
- if configuration config.yaml, isDebug set to true, whenever call back function is triggered and new bar, write to debug file: date time, OHLCV, buy/short/sell/cover signal detail, order information, e.g. parameter pass to function `doTrade0`
- when call doTrade0, use market order or not depends on configuration parameter isMktOrder
- if place order and connect IB failure, follow existing behaviour in function `doTrade0`
- **IB connection/stream retry policy (startup and mid-session, including the `keepUpToDate` stream dropping; extended policy implemented under T8.4/T4.11):** use **14 total connection attempts per outage** (not an initial attempt plus 14 retries). Attempts 1-6 retain the existing schedule: waits of **5, 5, 60, 60, 60 seconds** between those attempts. After attempt 6 fails, do not stop; make **8 additional attempts (attempts 7-14)**, with a **5-minute (300-second) wait before each additional attempt**. The exact 13 waits between the 14 attempts are **5, 5, 60, 60, 60, 300, 300, 300, 300, 300, 300, 300, 300 seconds**, for 43 minutes 10 seconds of scheduled waiting excluding time spent inside API calls. A failed `keepUpToDate` subscription or re-subscription counts as a failed attempt. Success on any attempt ends the retry loop immediately. If attempt 14 still fails, stop the program immediately, with no attempt 15 and no further wait or retry.
- **On successful reconnect mid-session — reconnect, repair, validate, then resume (implemented under T8.5/T4.12):** replace the former no-backfill-and-continue behavior with this ordered procedure:
    1. When the socket disconnects or the live stream is lost, record the last in-memory bar timestamp and preserve strategy/order state.
    2. Reconnect using the 14-attempt policy above. A successful socket connection alone does not make the strategy ready to resume entries.
    3. Before re-subscribing the live stream or allowing new entries, use the existing startup backfill path to request `[last in-memory bar + 1 minute, previous completed minute]` from IB.
    4. Merge the repaired bars into the rolling DataFrame and upsert them into MariaDB idempotently. Preserve ET-naive timestamps, exclude the incomplete current minute, and never create duplicate bars.
    5. Validate that the required interval is complete, chronological, duplicate-free and consistent with the streamed bars. Log the outage start/end, repaired range and bar count. The separate offline hole-check/repair SOP is still required after an outage before the next walk-forward or next live start.
    6. If any required bars remain unavailable or validation/persistence fails, suppress new BUY/SHORT entries and write `DATA_GAP_BLOCKS_ENTRIES` with the unfilled ranges. Keep broker-side brackets, SELL/COVER exits, Friday flatten and connection recovery active. Entries remain blocked until repair and validation succeed; genuinely untradeable intervals require an explicit accepted-gap decision, never silent continuation.
    7. After successful repair, re-subscribe and evaluate only the current just-opened bar. Never dispatch an order for a historical signal introduced by backfill. Preserve `trade_start_ts`, open-position/exit state, execution/order reconciliation and existing RF veto decisions; only current-bar signals may proceed through the normal RF/order path.
- **After 14 failed attempts:** stop program. If a position is open at that moment: the broker-side stop-loss/profit-take brackets keep working (they rest at IB), but the n-bar force exit and the Friday flatten die with the process. Operator SOP: flatten the position manually in TWS/Gateway, then restart the program (startup rule: existing position/pending order → log and stop, design rule 10, so the manual flatten is required before restart).
- before place order, if there is pending order (pending as unfilled entry parent), stop open a new position. Pending order means order placed to IB but not filled yet
- Order time-in-force (unconditional — not affected by `isIntraDay`, which is reserved and always true):
    - **Entry parent order**: GTD, expiry = actual parent placement time + `orderTimeoutSec`. `doTrade0` calculates a fresh expiry immediately before each BUY, SHORT or reversal `_place_bracket` call, using the current UTC time, and serializes `goodTillDate` in IB's UTC format `yyyyMMdd-HH:mm:ss`. It must NOT send a timezone-less US/Eastern wall-clock string, which can make IB expire the order immediately. If the parent expires unfilled, IB cancels the whole bracket (children never activate) — write the required `CANCELLED_ORDER` record(s) under signal-log criterion 3; do not create fill or execution records.
    - **Bracket stop-loss / profit-take children**: **GTC**, always. They must stay working across overnight sessions until they fill, are cancelled by a reversal/flatten, or the Friday flatten closes the position. (Rationale: positions are held overnight Mon–Thu; Day-TIF children would expire at the 17:00 ET break and leave the position unprotected.)
    - **Friday flatten order**: Day order (it lives only minutes before `cmeCloseTime`). At flatten time, also cancel every unfilled entry parent (and its bracket children), regardless of whether a position is open — a pending parent must never fill after the flatten window starts.
    - Week-open gate: no order placement before Monday `cmeOpenTime` (ET). Bars arriving before it (Sunday Globex session) are still appended to the rolling DataFrame and used for indicator warm-up, but signals do not dispatch orders. The week ends Friday `cmeCloseTime`; between Friday close and Monday open the program idles (stream keeps running, no orders).
    - The Friday flatten and week-open gate apply only to live execution; they are not part of backtest/walk-forward acceptance runs (see FR-4).
    - Required doTrade0 interface change (VS_0008_liveTrade/ibAutotrade.py):
      the TIF rules above are NOT implementable with the current single-TIF
      function (one Day/GTC TIF for all legs, no timeout parameter).
        - New optional parameter `orderTimeoutSec` (seconds, from the Live Trade
          config), forwarded by S4003_live.py on every doTrade0 call.
        - Per-leg time-in-force mapping: entry parent (including the entry leg
          of a reversal) = GTD with goodTillDate = parent placement time +
          orderTimeoutSec, calculated per parent in UTC `yyyyMMdd-HH:mm:ss`
          immediately before bracket placement; bracket stop-loss/profit-take
          children = GTC always; Friday-flatten order and reversal exit legs = Day.
        - `isIntraDay` is reserved and ignored (always true per FR-7); it must
          never downgrade bracket children to Day.
        - Verification: re-run and extend the T1001_x order tests to cover the
          UTC GTD parent expiry, the GTC children and the Day flatten leg before
          any live use, and update ibAutotrade.md to match the new mapping.
- client ID, IP address and port set in config file
- if place buy / short/ sell / cover order to IB and is rejected, rejected means IB api immediate return failure. Do not retry place order again, just treat as failure. log rejection reason to debug log. if buy / short reject, program later do not place sell /cover order. The `PLACE_ORDER` record is still required for the attempted `doTrade0` call; a later asynchronous IB rejection is also written to the debug log.
- **Log timestamps:** every signal/debug log timestamp uses `America/New_York`, never the host's local timezone (in particular, never Hong Kong time). Convert IB execution timestamps from UTC to New York time with the correct daylight-saving offset. Use `YYYY-MM-DD HH:MM:SS±HH:MM`, for example `2026-11-07 13:51:22-05:00`. This log format does not change the FR-1 ET-naive bar/DB timestamp convention.
- **Debug log** (`outputFolder/trade_debug.log`):
    - The signal log contains only `PLACE_ORDER`, `FILL_ORDER`, and `CANCELLED_ORDER` CSV records. All other events go to the debug log: startup/shutdown, contract identity, history/backfill, stream status, connection/retry/outage messages, config loads/reloads, suppressed or blocked signals, pending-order cancellation details, Friday-cancel activity, DB flush/persistence results, order rejections, and other warnings/errors. Do not write these operational messages to the signal log.
    - **Operational records (always written, regardless of `isDebug`):** each record includes the New York log timestamp, program name, event/action, and relevant details/result/error. Every actual `doTrade0` attempt also logs its bar timestamp, position before/after, every argument (with the IB connection represented by its class name and the contract by its qualified/local symbol), result/error, and all discovered order IDs. All non-stream IB errors, including asynchronous order rejections, must be written with request ID, error code/message, and contract when supplied; do not discard them merely because `isDebug=false`.
    - **Verbose new-bar records (written only when `isDebug=true`):** write one record for every `hasNewBar` strategy evaluation, including warm-up, HOLD, suppressed, no-order, and order-action paths. Minimum fields are: bar timestamp with explicit New York timezone offset, OHLCV, all four signal values, event/action, `positionBefore`, `positionAfter`, and, when an order is attempted, every `doTrade0` argument, result/error, and order IDs. A non-order evaluation uses the same current position for before/after and `NOT_CALLED` for the order result.
    - The separate `hasNewBar` callback diagnostic is also verbose-only. Execution JSON and other diagnostic details are verbose-only, but required operational execution/DB errors remain always-on. Debug diagnostics never replace `FILL_ORDER` records.
- **Signal log** (`outputFolder/S4003_live_signals.log`; for S4003 the configured path is `C:\Project\ProjectLife\VSCode Algo Workspace DataFile\VS_4003_20260827_ES\liveTrade\S4003_live_signals.log`):
    - Append UTF-8, comma-delimited records with one fixed header written only when creating a new file:
      `dateTime,programName,symbolName,signalName,type,limitPrice,stopLossPrice,profitTakePrice,numContracts,returnCode,fillPrice,commission,orderId,execId,bidPrice,askPrice`
    - Every record has all 16 columns in that order; fields not applicable to its `type` are empty. Use standard CSV quoting, decimal numbers without thousands separators, and no free-text or semicolon-delimited records. `programName` is the Python file basename (for example `S4003_live.py`), and `symbolName` is the configured IB symbol (for example `ES`).
    - The existing semicolon-delimited file is a historical reference only, not a format example. At deployment, rotate an existing legacy file or a CSV file with a pre-16-column header before writing the new header; do not append records using the new schema to old content. Historical records do not need migration.
    - **Bid/ask snapshot rule for criteria 1-3:** immediately before writing every `PLACE_ORDER`, `FILL_ORDER`, or `CANCELLED_ORDER` record, call IB `reqMktData()` on the existing IB connection for the qualified strategy contract, obtain the current bid and ask, and store them in `bidPrice` and `askPrice`. Capture a fresh snapshot for each record; do not reuse the placement quote for a later fill or cancellation. Release/cancel the market-data request after capture so repeated logging does not leak subscriptions.
        - These values are the current quote observed at logging time, not historical bid/ask at the original order or execution time. They must not replace or alter the strategy limit price, actual fill price, signal, order quantity, or order action.
        - Quote retrieval must have a bounded wait. If either value is unavailable or invalid, leave that value empty, write a debug warning, and still write the required signal-log record without waiting indefinitely. A quote failure must not change the `doTrade0` result, suppress or duplicate a fill, suppress a cancellation record, or prevent execution persistence to MariaDB.
    - **Criterion 1 — `PLACE_ORDER`:** after every actual `doTrade0` call in LIVE mode, write placement result record(s), whether it returns success, returns failure, or raises an exception. OBSERVE mode, a gate/pending-order suppression, and any other path that does not call `doTrade0` produce no `PLACE_ORDER` record; log those events to the debug log instead. Friday-flatten SELL/COVER calls are included.
        - After the `doTrade0` call has returned or raised, including completion of any requested entry-parent and bracket stop-loss/profit-take child placement, obtain the bid/ask snapshot required above immediately before writing each placement record.
        - `dateTime` = call completion time; `signalName` = strategy action `BUY`, `SHORT`, `SELL`, or `COVER`; `type` = `PLACE_ORDER`.
        - `limitPrice`, `stopLossPrice`, and `profitTakePrice` = the exact `limit_price`, `stop_loss_price`, and `profit_take_price` arguments passed to `doTrade0`, before its slippage/rounding logic. For a market order, `limitPrice` is still the passed strategy reference price, not a claimed fill price. Use `0` for stop/profit on exit-only calls. `numContracts` = requested `positionSize` for that strategy leg.
        - `returnCode` = `1` when `doTrade0` placed at least one order action, `0` when it placed none (including its connection/no-action failures), or `-1` when the live wrapper caught an exception before a normal return. Return `1` means submission was attempted by `doTrade0`, not broker acceptance or a fill.
        - `fillPrice`, `commission`, `orderId`, and `execId` are empty. Order IDs and full arguments/results remain mandatory in the debug log.
        - A reversal is one `doTrade0` call but two requested strategy legs: write two records, with `signalName` `COVER` then `BUY` for a short-to-long reversal, or `SELL` then `SHORT` for a long-to-short reversal. Each record has `numContracts=positionSize`; the exit record has stop/profit `0`, and the entry record has the new bracket prices. Do not use a combined signal name or log `2 * positionSize` as either leg's requested size.
        - Creating the bracket stop/profit children does not add separate `PLACE_ORDER` records; their prices are already on the entry record. Their actual executions are logged under criterion 2, and their unfilled cancellations are logged under criterion 3.
    - **Criterion 2 — `FILL_ORDER`:** write one record for every actual IB execution belonging to an order submitted by this strategy, including entry, reversal, ordinary exit, Friday flatten, stop-loss, and profit-take executions.
        - Capture IB `execDetailsEvent` callbacks as the primary trigger. Reconcile executions after each `doTrade0` call and after reconnect as a secondary recovery path. A stop/profit child can fill without any new `doTrade0` call or new-bar signal, so polling only when `doTrade0` is called is insufficient.
        - De-duplicate across callbacks and reconciliation by the globally unique IB `execId`; never write the same execution twice. If IB reports multiple executions/partial fills, write one record per `execId` for that execution's quantity and price. Obtain a fresh bid/ask snapshot immediately before writing each execution record. This audit requirement does not change design rule 13's position-sizing assumption.
        - `dateTime` = IB execution time converted to New York time, not callback receipt time; `signalName` = broker side `BUY` for IB `BOT` or `SELL` for IB `SLD` (therefore SHORT entries are `SELL` and COVER exits are `BUY`); `type` = `FILL_ORDER`.
        - `fillPrice` = actual execution price; `numContracts` = actual executed quantity; `orderId` and `execId` = IB identifiers; `commission` = actual commission amount from that execution's IB commission report (USD for ES), never the configured backtest `commissionPerTrade` estimate. If IB has not supplied a commission report, write the fill without waiting for commission, leave `commission` empty, and write a debug warning; a later commission report must not duplicate the fill. Use `0` only when IB explicitly reports zero commission.
        - `limitPrice`, `stopLossPrice`, `profitTakePrice`, and `returnCode` are empty. A reversal execution is logged at its actual broker side and quantity (which may be `2 * positionSize`), independently of the two strategy placement records.
    - **Criterion 3 — `CANCELLED_ORDER`:** write one record for every order submitted by this strategy that was placed, remained completely unfilled, and was later cancelled for any reason. This includes GTD expiry, program/Friday cancellation, and external/manual/broker cancellation, and applies to entry parents, bracket stop-loss/profit-take children, ordinary/reversal exits, and Friday-flatten orders.
        - Track this strategy's submitted order IDs and capture IB `orderStatusEvent` callbacks as the primary trigger. Reconcile order statuses after each `doTrade0` call and after reconnect so a cancellation reported more than once, or missed while disconnected, produces exactly one record. De-duplicate terminal cancellation handling by `orderId`. IB normally reports GTD expiry as a cancellation without a distinct expiry reason; logging must not depend on receiving an explicit GTD reason.
        - Obtain a fresh bid/ask snapshot immediately before writing the cancellation record. `dateTime` = cancellation detection time in New York time (or reconciliation detection time after an outage); `programName` and `symbolName` follow the common schema; `signalName` = the strategy action associated with the cancelled order (`BUY`, `SHORT`, `SELL`, or `COVER`); `type` = `CANCELLED_ORDER`.
        - `numContracts` = the cancelled order's submitted quantity, which equals its unfilled remaining quantity under this criterion; `orderId` = the cancelled order's actual IB order ID; `execId` is empty because no execution occurred. `limitPrice`, `stopLossPrice`, `profitTakePrice`, `returnCode`, `fillPrice`, and `commission` are empty.
        - An unfilled cancellation creates neither a `FILL_ORDER` record nor a `tradeExecution` database record. If an order had any partial fill, this completely-unfilled criterion does not apply: its executions remain `FILL_ORDER` records and its subsequent cancellation status goes to the debug log.


### FR-6A RF-Enhanced Live Trading (implemented T8.2/T8.3 code; acceptance pending)

- **Scope and separation:** `VS_4000_strategy/VS_4003_20260827_ES/6 liveTrade/S4003_liveRF.py` is a second live variant, without changing the pure-AFL behavior of `S4003_live.py` or walk-forward. It reuses the FR-6 MariaDB/IB initialization, rolling one-minute stream, contract/order execution, reconnect, DB flush, session gates, Friday flatten, execution persistence and OBSERVE safety controls. `Live Trade.liveTrade=false` remains the safe default; paper validation is required before real-money use.
- **CLI dispatch (implemented T8.3):** `liveTrade.py` explicitly runs `6 liveTrade/S4003_liveRF.py` for `python liveTrade.py --strategy S4003` rather than `S4003_live.py`. An absent RF file produces an actionable error, never silent fallback to base. The existing base program remains available only by directly running `python "VS_4000_strategy/VS_4003_20260827_ES/6 liveTrade/S4003_live.py"`; other strategy mappings are unchanged. Wrapper selection, missing-file and argv/subprocess-forwarding tests are required and implemented; go-live acceptance remains separate and pending.
- **Offline producer, inference-only consumer:** `3 BackTest/S4003_backtest.py` is the only RF trainer/parameter searcher. LiveRF must not run its grid search, purged fold training, candidate statistics or report generation, and must not call `fit()` at startup or on any live bar. Load the saved model once and use only `predict_proba()` for eligible new entries.
- **Model bundle:** the candidate is `Backtest Test.outputFolder/S4003_4_randomforest_model.pkl`. Its existing payload supplies `model`, `feature_names`, `threshold_long`, `threshold_short`, and `best_params` (`w1`, `n1`, `e1`, `stn1`, `sln1`, `exit_cost`). Extend the trainer payload with `symbol`, `timeFrame`, `trainingStart`, `trainingEnd`, `createdAt`, `entryPriceMode` and a feature-engineering version; liveRF computes and logs the active file's SHA-256 hash. Convert `stn1/sln1='none'` to `None`. `exit_cost` is for simulation/labels/daily-stop parity only; actual logged commissions always come from IB.
- **Configuration:** reuse the existing `Live Trade` section and all applicable base-live keys. `rfModelPath`, added during T8.2, is the separate operator-promoted active-model path and is fixed at startup. Do not add a `Live Trade RF` section. Reuse `outputFolder` for separate RF log filenames and `lookbackBars` for signal/feature warm-up. The model bundle, not `Live Trade.w1/n1/e1`, owns liveRF's w1/n1/e1/stn1/sln1 and thresholds. LiveRF's periodic config reload is limited to `gateTake` and `isDebug`; model/path/parameter changes require the manual restart procedure below.
- **Startup validation and failure:** call `joblib.load(Live Trade.rfModelPath)` once and set `model.n_jobs=1` for single-row inference. Validate non-empty unique feature names, finite thresholds in [0,1], required model/parameters, symbol/timeframe, and `entryPriceMode` consistent with Strategy/live order semantics. Log the active path/hash, training window, feature version/count, thresholds and best parameters. A missing/unreadable/invalid bundle or semantic mismatch must prevent all order dispatch and stop with an actionable debug error; never fall back to an untrained/default RF model. The previous validated active file is retained for rollback.
- **New-bar inference:**
    1. Append the new stream bar and run `strategyS4003._prepare()` on the latest `lookbackBars`, exactly as base live. Raw `buySig`/`shortSig` on the just-opened entry bar originate from the last completed bar; the incomplete entry bar must not contaminate signals or features.
    2. If there is no eligible new BUY/SHORT after base-engine position/pending-order eligibility (including allowed opposite-position reversals), `gateTake` and session checks, skip feature generation and RF inference for that minute. Exits and open-position management continue without RF; a valid reversal entry still requires RF inference.
    3. For an eligible raw entry, run `F6006_GeneralFeature_2_glm.ESFeatureEngineer.build_all()` on the same rolling OHLCV window and lowercase-column convention as the backtest. Select the row at `features.iloc[-2]`, the completed signal bar (`entry_bar - 1` in `build_samples`), never the just-opened row. Select/order columns exactly by `feature_names`; validate warm-up parity against full-history features.
    4. Call `predict_proba()` once and use class-1 probability as `pWin`. Accept BUY when `pWin >= threshold_long` and SHORT when `pWin >= threshold_short`; equality is accepted. A veto masks only that entry signal, never an exit.
    5. If any required feature is unavailable or prediction fails, preserve the base signal and log `RF_UNAVAILABLE` with the entry/signal timestamps and error. This fail-open behavior matches the final backtest path, which leaves unpredicted samples unvetoed; it is not a claim that the base signal passed RF.
- **Decision persistence:** cache every entry-bar decision with entry timestamp, completed-signal timestamp, direction, `pWin`, threshold, accept/veto/unavailable reason and model hash. Reapply every veto when the rolling `_prepare()` window is recomputed so a vetoed historical signal cannot enter late on a later bar. Do not re-evaluate old signals with a new model or after reconnect/restart; base-live `trade_start_ts` prevents pre-start entries.
- **Selected engine and daily stops:** after RF masking, run `simulate_with_daily_stops()` with the bundle's fixed w1/n1/e1/stn1/sln1 and existing trade/position reconciliation. Counters are keyed by the ET calendar date of the exit bar; new entries are blocked once wins > stn1 or losses > sln1, zero-pnl trades count in neither, and open positions still exit normally. RF masking occurs before daily-stop simulation, as in the backtest. Existing `gateTake`, week-open/session gates and Friday flatten remain additional live-only safety controls.
- **RF decision log:** write `outputFolder/S4003_liveRF_decisions.log` as CSV with `dateTime,entryBar,signalBar,symbolName,direction,pWin,threshold,decision,reason,modelHash,w1,n1,e1,stn1,sln1`. Decision/reason values include `ACCEPTED`, `VETOED`, `RF_UNAVAILABLE`, `GATE_TAKE`, `SESSION_CLOSED`, and `POSITION_ALREADY_OPEN`; fields not applicable to a suppressed/no-probability decision are empty. Every eligible inference, veto and unavailable fallback is auditable.
- **Other logs:** use `S4003_liveRF_signals.log`, `S4003_liveRF_debug.log`, and `S4003_liveRF_doTrade0_debug.log`, separate from base-live files. The signal log uses the same 16-column schema and PLACE/FILL/CANCELLED rules as FR-6 with `programName=S4003_liveRF.py`; actual fills persist to `tradeExecution`. Bid/ask capture must queue IB callbacks to the main event-loop path and must not call nested `IB.sleep()` from inside an IB callback.
- **Daily manual training/promotion SOP:**
    1. Complete normal ingestion/DB flush and the FR-1/FR-6 hole check. Set `Backtest Test.endDate` to the latest complete trading day (23:59:59), excluding the current partial day, and `startDate` to the documented rolling training start (for example 60 calendar days earlier when sample counts are sufficient). This daily window is separate from the 12-month acceptance window.
    2. From the workspace root run `python backtest.py --strategy S4003`. Review console BEST PARAMETERS and `S4003_4_randomforest_results.csv`: target results, sample/fold counts, feature count, thresholds and metadata. A candidate not meeting the documented promotion criteria, including all T1/T2/T3 targets, is not promoted; keep the previous active model. Daily target checks are promotion guards, not a replacement for go-live acceptance evidence.
    3. After validation, manually copy the candidate to `Live Trade.rfModelPath`. The model and all its parameters/thresholds move together in this one file; do not transcribe them into YAML. Keep the prior active bundle for rollback. A skipped/failed daily run leaves the previous bundle active and logs its age at the next startup.
    4. Wait until liveRF is flat with no pending orders, then restart it to load the new bundle. Do not force a position closed and do not change w1/n1/e1, brackets, thresholds or daily stops mid-trade. The initial implementation has no hot reload. Verify startup identity/hash/parameters and the first RF decision logs before enabling orders; restore the previous bundle on any validation failure.
- **Verification and performance:** add offline parity tests for signal-bar indexing, incomplete-bar exclusion, feature order/warm-up, threshold equality, long/short mapping, veto persistence, missing features, daily-stop exit dates, model validation/reload, and frozen-model replay against an independent reference. Measure end-to-end new-bar inference latency below the one-minute bar budget with substantial margin before paper use. Complete existing base acceptance plus RF-specific look-ahead, out-of-sample, Monte Carlo/trade-list risk review and paper validation before real-money use.


### FR-7 Configuration
- each strategy folder has its own config.yaml, include below parameter
    - symbol name, start date, end date, time frame, and position size
    - initial capital
    - backtest, walkforward test, other test result output folder name
    - Back Test parameters:
        - symbolName, tableName, startDate/endDate (empty = DB min/max), initCapital, positionSize, outputFolder
        - commissionPerTrade: USD per completed round-trip trade (14.50 covers entry + exit, includes slippage)
        - commissionType: 1 = per round-trip trade (default), 2 = per contract per round-trip trade
        - w1Grid, n1Grid, e1Grid: phase-A parameter grids; e1Grid is pinned to [4.0] (e1 is a fixed design constant per FR-4, so phase A effectively tunes only w1 x n1)
        - stn1Grid, sln1Grid: phase-B daily-stop grids (null = disabled); unset in WF/base live; selected values are consumed by liveRF from the model bundle (FR-6A)
        - topK: number of phase-A candidates expanded with daily-stop variants in phase B
        - nFolds, minTrain, seed: purged walk-forward RF folds, min training samples per fold, RF random seed
        - targetNetIncrease, targetWinRateIncrease: relative targets vs the reference run (0.15 = +15%)
        - targetTradesPer2Days: minimum trade frequency target (T3)
        - nJobs: parallel candidate evaluation (0/empty = min(8, cpu cores); 1 = sequential; results identical)
    - walkforward test parameters (section name: `WalkForward Test`; key names must match config.yaml):
        - symbolName, tableName, analysisStart, analysisEnd, outputFolder (walkForwardTestResult)
        - iisDays: in-sample window in TRADING days (the last iisDays trading days strictly before each OOS day)
        - oosDays: out-of-sample window length in TRADING days (not a step)
        - oosStepDays: fold step in TRADING days from the previous fold's OOS day; must be >= oosDays (validated at startup) so OOS windows never overlap or double-count trades
        - rollingWindow: reserved, always true
        - endDateIsOOS: 1 = analysisEnd is the last OOS day; 0 = analysisEnd is the last IIS day (extra final blank-OOS row carrying next-day w1/n1 and gate_take)
        - calibDays: calibration window length in CALENDAR days from analysisStart — the only calendar-day parameter; the calibration window is the trading days d with analysisStart <= d < analysisStart + calibDays, and the first OOS day is the first trading day after it
        - gateSelectDays, gateWrGrid, gateMinTaken: OOS-day gate selection on the last gateSelectDays calibration trading days (mini walk-forward over the gateWrGrid IS-win-rate candidates; a gate is viable when taken on >= gateMinTaken mini-days)
        - minIsTrades: minimum in-sample trades for a config to be selectable; fallback when no config qualifies: rank by (IS trade count, win rate, net) and flag the fold is_fallback
        - winRateTarget: aggregate OOS win-rate PASS/MISS threshold (60, same as §4 acceptance)
        - lookbackBars: engine warm-up bars kept before each simulated window (WF default 100)
        - param1 / param2 / fixedParam: grid definitions — param1 = w1, param2 = n1, fixedParam = e1 pinned to [4.0] (FR-4: the tuned pair is always w1 + n1)
        - commissionPerTrade / commissionType: same round-trip rule as FR-3 (one charge per completed trade; type 1 = per round-trip trade (default), 2 = per contract per round-trip trade); inherited from the Strategy section when omitted from the WalkForward Test section
    - LookAhead Test parameter:
        - rows compared against baseline per truncated run
        - sampled truncation points (even spacing + baseline signal bars)
    - monteCarlo test parameters: number of simulations, random seed
    - live trade section parameters (section name: `Live Trade`; key names must match the
    strategy config.yaml exactly — config.yaml is the source of truth, this list is the index) (Any new config key introduced by FR-6 or the strategy design doc must be added to this list and to config.yaml in the same change.):
        - symbolName: IB symbol name used for the IB TWS/Gateway API
        - tickerType: FU = future, ST = stock (ibMarketData convention)
        - futureExchange: exchange code for the futures contract (e.g. "CME")
        - timeFrame: bar timeframe (1min)
        - tableName: MariaDB 1-min bar table (ticker1Min)
        - executionTableName: MariaDB table for actual IB execution/fill details (tradeExecution)
        - initMonths: months of 1-min history loaded from MariaDB at startup (FR-6 init)
        - lookbackBars: rolling warm-up window evaluated per new bar (must be >= 1000, see FR-6)
        - tradeHost, tradePort, clientId: IB TWS/Gateway connection
        (4002 = IB Gateway paper, 7497 = TWS paper, 4001/7496 = live)
        - positionSize: contracts per signal
        - initCapital: USD, initial capital
        - tickSize: minimum price increment (ES 0.25)
        - pointValue: USD per point (ES 50.0)
        - w1, n1: base-live fixed-forward parameters, updated daily per FR-6 SOP; liveRF instead reads w1/n1/e1 from its model bundle and ignores these YAML values for its engine
        - gateTake: daily OOS-day gate flag from the walk-forward blank-OOS row (`taken`), updated daily per FR-6 SOP; false = suppress new entries for the day in base live and liveRF
        - dbFlushEveryMin, dbFlushLookbackMin: periodic bar flush cadence (8) and window (12)
        - isConFuture, futureExpireDate: continuous future vs specific contract (e.g. "202609")
        - symbolType: 1 = future, 2 = stock (doTrade0 parameter)
        - isMktOrder: market orders instead of limit orders; liveRF must be consistent with the model bundle's entryPriceMode (FR-6A startup validation)
        - maxNumTickSize4BuyShortSlippage, maxNumTickSize4StpLmtOrderSlippage: doTrade0 slippage caps
        - isIntraDay: reserved, always true — entry parent GTD (parent placement + orderTimeoutSec, UTC `yyyyMMdd-HH:mm:ss`), bracket children GTC always, Friday-flatten order Day (see FR-6 TIF rules); false is not supported
        - orderTimeoutSec: entry parent GTD lifetime in seconds after parent placement, forwarded to doTrade0 and converted to a fresh UTC goodTillDate immediately before each bracket placement (see FR-6 TIF rules and the required doTrade0 interface change)
        - cmeOpenTime: Monday session open, America/New_York (week-open gate: no orders before it)
        - cmeCloseTime: Friday session close, America/New_York (drives the Friday flatten)
        - isDebug: enable verbose per-new-bar and diagnostic details in outputFolder/trade_debug.log (base) or S4003_liveRF_debug.log (liveRF); required operational warnings/errors and the other always-on events listed in FR-6 are logged even when false
        - outputFolder: live-trade output folder (base signal/debug/doTrade0 logs and separate liveRF filenames listed in FR-6A)
        - rfModelPath: new T8.2 key, absolute path to the operator-promoted active RF model bundle loaded by S4003_liveRF.py at startup; not used by S4003_live.py; fixed at startup and never hot-reloaded (FR-6A)
        - acceptedDataGaps: new T8.5 key, optional list of inclusive ET-naive `{start, end}` exchange-halt intervals excluded from reconnect required-bar validation; fixed at startup and intended only for explicitly confirmed untradeable periods, never to bypass missing data
        - liveTrade: false = OBSERVE (signals, debug log and position tracking run; doTrade0 is never called — also the safe default when the key is missing); true = LIVE order dispatch, only after backtest/walkforward/other tests pass and, for liveRF, successful model validation plus FR-6A acceptance



    - write to debug log for below criteria
        - Signals that were blocked by a pending order.
        - Rejected orders.
        - Startup/shutdown and retry failures.        

## 4. Acceptance criteria
    Base acceptance validates the pure-AFL production engine: strategyS4003
    (fixed w1/n1, e1 = 4.0) plus the walk-forward daily gate. Backtest
    reference_base run + walk-forward + other tests must pass before base live.
    The backtest reference run validates the engine at configured baseline
    parameters; walk-forward acceptance validates daily-tuned w1/n1 out-of-sample.
    Best-params/RF-enhanced backtest outputs alone are not go-live evidence for
    either variant. `S4003_liveRF.py` additionally requires the model-promotion,
    frozen-model parity, risk-review and paper checks in FR-6A and this section;
    it does not weaken or replace the base acceptance protocol.
    - Acceptance evaluation protocol (applies to every criterion below):
        1. Standard evaluation window: backtest and walk-forward acceptance runs use
           the SAME contiguous 12 months of DB history ending at the latest complete
           trading day available at evaluation time. The exact start/end dates are
           recorded in the report. A shorter window cannot produce an acceptance
           verdict (extend it or the result is INSUFFICIENT SAMPLE).
        2. Minimum sample size: backtest needs >= 100 closed trades; walk-forward
           needs >= 100 OOS trades (summed over all taken OOS days). If the strategy
           produces fewer trades in 12 months, lengthen the window up to available
           history; if the minimum is still not met, the result is INSUFFICIENT SAMPLE.
        3. Verdict states: PASS = minimum sample met AND every threshold met;
           MISS = minimum sample met AND any threshold failed;
           INSUFFICIENT SAMPLE = window or trade count below the minimum — never
           accepted as evidence for go-live and never reported as PASS.
        4. Monte Carlo and look-ahead acceptance evidence uses the same 12-month
           window, so all acceptance criteria cover the same period. Both use the
           reference_base run's trade list and signals (the pure-AFL baseline),
           never the best-params or RF-enhanced variants.
        5. Separation from the daily SOP: the daily endDateIsOOS=0 rolling run and
           its aggregate verdict exist only to update w1/n1/gateTake and are NOT
           acceptance evidence; the minimum-sample rule does not apply to it (its
           zero-OOS-trade = MISS rule is unchanged). Acceptance is a one-time (or
           periodic re-validation) check with endDateIsOOS=1 over the standard window.
    - Backtest (reference_base, original S4003_1 — pure-AFL, config Strategy parameters, no daily stops, no RF):
        - sharpe ratio > 1.0
        - net profit % >= 15% or win rate >= 65%
    - Walk forward test:
        - sharpe ratio > 1.0        
        - net profit % >= 15% or win rate >= 60% (the daily live-update SOP uses the same win-rate threshold via config `winRateTarget`)
        - walk-forward and live use the same signal/trade engine (strategyS4003 + daily gate); the Friday flatten and week-open gate are live-only execution-session rules and are not part of acceptance simulation
    - Conventions for the Backtest / Walk-forward thresholds above:
        - Sharpe ratio: annualized, computed on the 1-minute bar-level mark-to-market equity of the exact test window: per-bar simple returns; bars-per-year = bar count ÷ wall-clock span of the window (365.25-day year, overnight/weekend gaps included); excess return over riskFreeAnnual ÷ bars-per-year (default 3%); Sharpe = mean(excess) ÷ std(excess) × sqrt(bars-per-year)
        - net profit %: net profit ÷ initial capital × 100 over the exact test window as configured — NOT annualized (the annualized companion metric is Annual Return % = CAGR over the window)
    - Look ahead test:
        - no look ahead issue
    - monteCarlo test
        - 95th percentile of the simulation distribution max draw down <= 20%

    - Live trade
        - Call `doTrade0` function successfully when there is buy/short/sell/cover signal
        - walk-forward and live use the same signal/trade engine (strategyS4003 + daily gate); the Friday flatten and week-open gate are live-only execution-session rules and are not part of acceptance simulation
        - trade price, stop loss price, profit take price calculated correct
        - Debug-log acceptance tests verify always-on operational records with `isDebug=false`, including complete `doTrade0` arguments/results/order IDs and non-stream IB order rejections; verbose new-bar records are verified for New York-offset bar timestamps, OHLCV, all four signal values, `positionBefore`/`positionAfter`, order details, and suppression when `isDebug=false`
        - Signal log acceptance tests parse every row as the specified 16-column CSV and verify: one placement record per requested leg after each actual `doTrade0` call (two for a reversal); no placement records in OBSERVE mode or for suppressed calls; a fresh `reqMktData()` bid/ask capture immediately before every `PLACE_ORDER`, `FILL_ORDER`, and `CANCELLED_ORDER` record, with correct `bidPrice`/`askPrice` values and no leaked market-data subscriptions; event-driven entry, ordinary-exit, Friday-flatten, stop-loss, and profit-take fills without duplicate `execId`; correct BOT/SLD to BUY/SELL mapping, actual quantity/price/commission handling, and New York timestamps with the correct daylight-saving offset. Tests also cover completely unfilled GTD and non-GTD cancellations for parents and bracket children, reconnect reconciliation, exactly one `CANCELLED_ORDER` per `orderId`, empty `execId`, and no fill/execution-database record for an unfilled cancellation. Unavailable quotes leave the affected field empty with a debug warning but never suppress the required signal row; a simulated MariaDB failure still produces the `FILL_ORDER` record and a debug error.
        - 5 minutes before CME close on Fri, no new orders should be placed, every unfilled entry parent (and its bracket children) is cancelled even when no position is open, and any existing open position is force sold or covered with a limit order at the **last traded price at flatten time** (the close of the most recent 1-min bar at T-5 minutes). A limit at last price is immediately marketable but caps slippage, unlike a pure market order into the closing auction. Since CME close time may be different for different weekday, e.g. Monday and Friday may be different
    - LiveRF (implemented T8.2 code; remaining acceptance in addition to base acceptance)
        - Offline tests prove exact completed-signal-bar feature alignment, feature names/order and warm-up parity, no incomplete-bar leakage, correct long/short probability-threshold mapping (including equality), persistent vetoes, RF_UNAVAILABLE fallback, daily-stop exit-date behavior, and no order dispatch for an invalid/mismatched model.
        - A frozen-model historical replay matches an independent reference implementation for RF decisions and resulting trades; rolling-window recomputation cannot accept a previously vetoed signal late. Measured new-bar inference completes well inside the one-minute budget without any fit/grid/search/report work.
        - The promoted candidate meets T1/T2/T3 on its documented evaluation window, with adequate sample/fold counts and RF-specific look-ahead, out-of-sample and Monte Carlo/trade-list risk review. This daily/research evidence does not replace the base 12-month protocol.
        - Separate RF decision/signal/debug logs are complete and auditable, model hash/parameters match the promoted file, and paper OBSERVE/order tests cover accepted, vetoed, unavailable, restart/rollback, reconnect, daily-stop and cleanup paths before real-money use.

        

    

        


## 5. Out of Scope

- Monitoring dashboard UI (`VS_0005_monitor` is reserved and not part of the 5 modes).
- Experimental / playground programs (`VS_9999_test_program` is reserved).
- Brokers other than Interactive Brokers; all order flow goes through IB TWS/Gateway.
- Market-data sources other than IB for the 5 modes (`yFinanceMarketData.py` is a helper tool only).
- Portfolio-level capital allocation or cross-strategy risk management; each strategy runs standalone with its own config.yaml.
- Real-money live trading before paper-account validation; live mode requires backtest, walk-forward and other tests to pass first.

