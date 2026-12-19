# Design — S4003 ES Futures 1-Minute Strategy

This document contains S4003-specific design, including S4003's MariaDB historical bar contract, Interactive Brokers (IB) live market-data stream/backfill/quote contract, and Interactive Brokers `ibAutotrade.doTrade0` order-execution contract. Generic multi-strategy framework, execution, recovery, logging, configuration and acceptance requirements are defined in `PRD.md`.

## FR-4003-1 Strategy Identity, Data Sources, Broker, and File Layout

- Strategy ID: `S4003`.
- Strategy folder: `VS_4000_strategy/VS_4003_20260827_ES`.
- Instrument: ES futures on CME; `tickerType=FU`, `timeFrame=1min`, `tableName=ticker1Min`.
- Data sources and execution broker:
    - **Offline modes (`Backtest`, `Walk-Forward`, `Look-Ahead`, `Monte Carlo`) & live startup history:** MariaDB `IBTradingDb.ticker1Min` (naive `America/New_York` bar-OPEN `datetime1` timestamps populated via `python ingest.py --source 6003` and verified via `python ingest.py --source 6003 --check`; see `VS_0001_docs/VS_6003_design.md`).
    - **Current live market-data feed & logging-time quote source (`S4003_live.py`, `S4003_liveRF.py`):** Interactive Brokers (IB) TWS / IB Gateway via `ib_insync` (`reqHistoricalData(..., keepUpToDate=True)` for 1-minute streaming, `VS_0006_dataFunc/VS_6000_DataSource/ibMarketData.py` for tail/gap backfill, and `reqMktData()` for logging-time bid/ask snapshots).
    - **Current order-execution broker (`S4003_live.py`, `S4003_liveRF.py`):** Interactive Brokers (IB) TWS / IB Gateway via `doTrade0` in `VS_0008_liveTrade/ibAutotrade.py` on the same shared `self.ib` connection (kept aligned with `VS_0008_liveTrade/IB/autotrade/ibAutotrade.md`). Both data-feed and execution-adapter dependencies remain constructor-injectable so S4003 is not hardcoded against future data-feed or broker-adapter substitution.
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

### Backtest implementation and helper reference

`S4003_backtest.py` ports `1 Prelimary Test/S4003_4_randomforest_glm.py` onto `strategyS4003` without importing `1 Prelimary Test`; its RF helper conventions come from `S4003_3_randomforest_glm.py`. Its `main()` accepts `--config <path>`, applies Strategy configuration and runs `DailyStopEnhancer.run()` with this concrete sequence:

1. `_load()` loads the configured DB window and counts trading days. `_load_db_env()` supplies DB credentials, `get_db_range(ticker,table)` returns MIN/MAX `datetime1`, and `load_data_from_db(ticker,start_date,end_date,table)` returns ascending OHLCV bars.
2. `strategyS4003._prepare(df)` computes indicators and `buy00/short00` plus shifted `buySig/shortSig`, while `ESFeatureEngineer.build_all()` computes the RF matrix once. The reference Strategy-parameter run supplies the T1/T2/T3 baseline.
3. `_evaluate()`/`_evaluate_ctx()` perform one candidate's simulation, sample construction, purged RF walk-forward and gate search. `_worker_init()` installs read-only worker context and `_worker_evaluate(job)` evaluates a job without shared parameter mutation.
4. Phase A evaluates configured `w1Grid x n1Grid x e1Grid` with daily stops disabled; Phase B evaluates configured `stn1Grid x sln1Grid` over topK Phase-A candidates. Grid sizes come from current config, so the old 24-combination example is not a current constant.
5. `_rank_key()` supplies deterministic ranking and `_row()` formats the console candidate row. Final gated re-simulation produces the enhanced strategy and final RF fit on all selected samples. `write_outputs()` writes results/model/importance/trio and `print_summary()` prints reference/base/enhanced metrics and target status.

Parameter handling uses `_snapshot_params()` to remember class attributes, `_set_params(w1,n1,e1,exit_cost)` to apply a candidate, and `_restore_params()` for finally-safe restoration. The daily-stop simulator is `simulate_with_daily_stops(sig,stn1,sln1,contracts=None,w1=None,n1=None,e1=None,exit_cost=None,simulate_stop_profit=True)`, returning `(trades,equity,in_market)`; its default preserves research stop/profit behavior.

RF and output helper contracts are:

- `_make_model(seed,n_jobs)` creates the configured 400-tree RandomForestClassifier. `purged_walk_forward(X,y,meta,n_folds,min_train,seed)` returns out-of-sample probabilities, fold AUCs and purge metadata using the label-horizon rules above.
- `build_samples(trades,feats,col_nan_max=0.3)` selects signal-bar rows and labels `pnl > 0`; `gate_search_fast(pnl,is_long,p,trading_days,tgt,shared_grid,direction_grid)` performs threshold arithmetic without re-simulation. `roc_auc_score` supplies fold AUC where defined.
- `write_backtest_trio(sig,trades,equity,stats,out_dir,prefix)` writes the HTML, trade CSV and explore CSV trio. `DailyStopEnhancer._target_report()` builds T1/T2/T3 rows, while `run()` performs the full pipeline and restores original parameters.
- `joblib.dump` writes the model bundle; `mysql.connector`, `yaml`, `numpy` and `pandas` provide DB/config/data handling. `strategyS4003._simulate`, `_compute_stats` and `_equity_chart_html` supply reference engine/stat/chart behavior where used.

The historical `Live Trade.modelFile` key is removed; base live does not load this artifact. The separate liveRF path uses the promoted bundle through `Live Trade.rfModelPath` under FR-4003-6A, so the model is no longer accurately described as backtest-only.

### Backtest feature inventory

- Strategy-signal fields computed by `_prepare`: `atr14`, `max3BarAtr14_1`, `maxCO/minCO`, `isBullish/isBearish`, `largeBullishBody/largeBearishBody`, `vwap50`, `regSlop3Vwap50Bar`, `regSlop5vwap50Bar`, `regSlop5vwap50BarL0Sum15`, `crossUpVWap50`, `crossDownVWap50`, `llvBar5_1`, `llvBar5_2`, `buy00/short00`, `buySig/shortSig`.
- RF return/candle features: `ret_1m/5m/10m/20m`, `log_ret_1m/5m`, `body_size`, `body_pct`, `body_direction`, upper/lower wick, `wick_ratio`, `bar_range`, `range_pct`, `gap`.
- Momentum/trend features: `roc_*`, `accel_5`, `slope_10/20`, `dist_sma_*`, `dist_ema_*`, `sma5_10_cross`, `sma10_20_cross`, `slope15_close`, `slope15_ema*`, RSI divergence fields, `regime_trend`, `regime_vol` and `market_regime`.
- Rolling VWAP: `rvwap_{3,6,9,20}` plus `_std/_up1/_dn1/_up2/_dn2/_dist/_pos` variants.
- Volatility/volume/microstructure: `atr_*`, `atr_*_pct`, `vol_*`, `vol_*_annual`, `parkinson_*`, `bb_position`, `bb_width`, the `add_volume_features()` and `add_microstructure()` families.
- Time/statistics/market structure: `add_time_features()` sin/cos encodings, `add_statistical_features()` entropy/pct-rank and related fields, and `add_market_structure()` features. Cross-market inputs are inactive because no `spy_df` or `vix_df` is supplied.

### Backtest runtime profile and tuning

The old runtime percentages were structural estimates, not instrumentation or a current benchmark: RF fitting about 75-85%, bar simulation 8-15%, feature construction 3-7%, DB loading 1-2%, and remaining preparation/gate/output work under 1%. Its illustrative roughly one-year/130k-bar example used about 69 candidate evaluations (24 Phase-A plus about 45 Phase-B) and about 345 RF fits across five folds, while the RF matrix contained roughly 100+ rolling features. Candidate/fold counts vary with current grids, and total runtime scales with bars, samples, features, folds and candidates. `gate_search_fast` is pure arithmetic and final output is comparatively small.

Practical levers are smaller `w1Grid/n1Grid/e1Grid` and `stn1Grid/sln1Grid`, lower `topK`, a shorter `startDate/endDate` window and fewer `nFolds`. `n_estimators=400` is fixed in `_make_model`; changing it is the largest single RF-runtime lever and requires a deliberate code/config change rather than a YAML key.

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

### Optimized walk-forward implementation and helper reference

Run with `python S4003_walkforward.py --ticker ES --config <path>` (both arguments optional). `S4003WalkForward` is the port of historical `S4003V7WalkForward` from `S4003_7_randomforest_glm.py`, with the optimized path ported from `S4003_9_randomforest_kimi.py`. `main()` parses `--ticker` and `--config`; `S4003WalkForward.run()` applies Strategy config, loads data, calibrates, selects the gate, evaluates rolling folds, writes outputs, restores original class parameters and prints per-phase runtime.

The optimized path preserves the reference engine's results through process-local optimizations:

- `_lin_reg_slope_fast(s,period)` and `_bars_since_min_fast(s,period)` are numpy sliding-window equivalents patched only into the current `S4003_strategy` module namespace. They preserve per-window operation order and do not rewrite the strategy file.
- `_simulate_fast(O,H,L,C,atr14,max3,buy,shr,dts,start_pos,...,simulate_stop_profit=True)` transcribes `strategyS4003._simulate` over cached Python lists and returns trades/equity without computing `in_market`. Its optional stop/profit flag defaults to research behavior; live passes `False` under FR-4003-6.
- `_window_data(sig,start_ts,end_ts)` slices `lookbackBars` warm-up rows, converts them once to cached lists in `_win_cache`, zeroes pre-window entries and reuses the data across the parameter grid. `_simulate_window(...)` calls the engine on that cache and returns `(trades,bar-level equity)` with `stn1/sln1=None`.
- `select_gate()` computes each calibration mini-OOS day's IS-best configuration and simulation once and reuses it for every gate threshold. This removes repeated gate-candidate simulations without changing decisions.
- The DB load is truncated to `max(db_min, analysisStart - WARMUP_DAYS)` with `WARMUP_DAYS=10` calendar days, and ends at `analysisEnd`. `_equity_chart_svg` supplies the report chart; lazy mysql/dotenv imports defer those dependencies until needed.

Configuration and metric helpers are:

- `loadWalkForwardConfig(config_path=None)` returns the `WalkForward Test` section. `_load_db_env()` and `_db_connect()` lazily load credentials/connect MariaDB. `get_db_range(ticker,table)` returns MIN/MAX `datetime1`; `load_data_from_db(...)` returns `Open/High/Low/Close/Volume` on a DatetimeIndex.
- `_sharpe_from_eq(eq,rf_annual=None)` computes annualized bar-equity Sharpe using the Strategy risk-free rate (3% fallback); `_max_dd_from_eq(eq)` computes maximum system drawdown percentage. `window_metrics(trades)` returns `{trades,wins,win_rate,net}`.

`S4003WalkForward` methods provide the concrete lifecycle:

- `__init__(ticker,config_path)` reads analysis dates, calibration/fold/gate settings, `minIsTrades`, `winRateTarget`, `lookbackBars`, param/fixed grids and `outputFolder`; `exitCost` comes from `commissionPerTrade`.
- `_set_params(w1,n1,e1)` applies profit/stop/offset/commission attributes. `_load()` loads bars, builds `_prepare` signals and classifies analysis/trading/calibration days.
- `_run_cfg(w1,n1,e1)` evaluates one calibration configuration. `_rank_key(r)` ranks by `(frequency >= 0.5 and net > 0, win_rate, net)`. `grid_search()` performs calibration search and current w1/n1 parameter analysis.
- `_is_best_cfg(day,p1,p2,grid,fv)` selects the best pair on the IS window ending the previous day and returns `(v1,v2,is_metrics)`. `select_gate()` chooses the calibration mini-OOS gate without touching real OOS data.
- `walk_forward()` applies each selected gate and builds per-day rows, trade lists and equity segments. `write_outputs(out_dir)` writes the six output files plus HTML containing the gate table, aggregate summary, per-OOS-day table and SVG equity chart.

The current implementation always tunes w1/n1 and pins e1=4.0. Any older description of selecting two parameters by widest win-rate spread and fixing the third at calibration-best is historical only, not the current algorithm. Likewise, the current gate target is `winRateTarget=60`, not the older 65% example.

### Historical walk-forward run evidence

The following figures are historical verification records, not current acceptance results:

- An older run reported 607 trades over 291 taken days with 34 gated-out days, 44.32% win rate, net 13,813.10, Sharpe 2.38 and maximum drawdown 2.56%; its then-current 65% target was a MISS. This does not change the current 60% target or acceptance protocol.
- A short 2026-09-01..2026-09-30 optimized smoke run over 26 trading days measured about 2.0 seconds excluding roughly 0.6 seconds of DB fetch. Its illustrative breakdown was DB 0.46s, prepare 0.11s, calibration 0.13s, gate selection 0.18s, rolling evaluation 0.11s and output 0.01s.
- The superseded engine's earlier 2025-08-01..2026-09-11 run used 424,857 bars/349 trading days and took 141.6s plain or 167.6s under cProfile. Its hot spots were `_simulate_window` 78.5%, `strategyS4003._simulate` 56.3% and `_load` 15.9%. Cached list simulation, warm-up truncation, fast rolling shims and per-day gate reuse are the optimizations that removed those costs while preserving deterministic trades and win rate.

## FR-4003-4 Other Tests

- Run `S4003_lookAhead.py` and `S4003_monteCarlo.py` against `strategyS4003` and the S4003 `ticker1Min` data.
- Use the configured `lookAheadTestResult` and `monteCarloResult` paths listed in FR-4003-1.
- S4003 Monte Carlo reports final equity, annual return, maximum drawdown and drawdown percentiles, equity/drawdown charts, probability of success and probability of ruin under the shared PRD definitions.
- Acceptance uses the S4003 reference_base trade list/signals, not optimized or RF-enhanced variants.

## FR-4003-5 Configuration Specializations

- ES uses `positionSize=1`, `tickSize=0.25` (which drives `ibControllerTickSize = int(round(tickSize * 10000)) = 2500`, divided back by `10000` inside `ibAutotrade.doTrade0`) and `pointValue=50.0` USD per index point.
- Live initialization uses `initMonths=3` and MariaDB `tableName=ticker1Min`.
- Standard IB TWS/Gateway ports (`Live Trade.tradeHost`, `Live Trade.tradePort`, `Live Trade.clientId`): paper ports `4002` (IB Gateway paper) and `7497` (IB TWS paper); live ports `4001` (IB Gateway live) and `7496` (IB TWS live). Before connecting, assign `Live Trade.ibTimezone` to `IB.TimezoneTWS` so `ib_insync` decodes timezone-less TWS/Gateway execution times using the Gateway login timezone rather than host-local time (changing `ibTimezone` requires restart).
- S4003 mapping onto PRD FR-6 `OBSERVE` / `PAPER` / `LIVE` postures:
    - **`OBSERVE`:** `Live Trade.liveTrade: false` (or omitted) — connects IB market data only, evaluates signals/RF, and skips `ibAutotrade.doTrade0` calls and `tradeExecution` setup/writes.
    - **`PAPER`:** `Live Trade.liveTrade: true` with an IB paper port (`4002` or `7497`) — submits orders to the IB paper account via `ibAutotrade.doTrade0`.
    - **`LIVE`:** `Live Trade.liveTrade: true` with an IB live port (`4001` or `7496`) — submits orders to the real-money IB account via `ibAutotrade.doTrade0` (permitted only after all PRD §4 and FR-4003-6A acceptance gates pass).
- Live `lookbackBars` must be >= 1000; the current config uses 3000. Percentile(100) and vwap50 need at least 150 bars, while Wilder ATR14 needs approximately 500 bars to converge bit-exactly. A smaller window can silently diverge from full-history backtests.
- Flush the last 12 minutes of bars every 8 wall-clock minutes using `dbFlushLookbackMin=12` and `dbFlushEveryMin=8`, excluding the incomplete current minute.
- Base-live reload whitelist: `w1`, `n1`, `gateTake`, `isDebug` only. w1 must be within the walk-forward grid span [1.5,2.5], n1 an integer in [10,25], and gateTake boolean. Validate/apply `{w1,n1,gateTake}` atomically; defer w1/n1 changes while a position is open under the shared PRD rule.
- Session keys are `cmeOpenTime` and `cmeCloseTime` in America/New_York.
- `isConFuture` and `futureExpireDate` select continuous versus specific ES contracts on IB (for example expiry `202703` for CME ES March 2027 / `ESH7`).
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
6. **Broker-authoritative stop/profit:** follow PRD FR-6's broker-authoritative stop/profit and n-bar rules. S4003's concrete implementation passes `simulate_stop_profit=False`; backtest and walk-forward retain research stop/profit simulation.
7. **SELL/COVER generation**
    - Actual broker stop/profit execution and broker-flat reconciliation follow PRD FR-6 without an S4003-specific override.
    - Otherwise, S4003 applies these concrete n-bar rules:
    - n1 is anchored to the engine's entry-signal/entry bar, not to the broker's actual fill timestamp. With entry bar F, an n-bar close is evaluated at F+n1 when the original signal is present at that anchor and the current bar has no same-direction signal, producing SELL for long or COVER for short at that bar's open. An engine entry or n-bar record alone does not prove an actual IB fill or authorize an exit; actual execution and position reconciliation still apply.
    - For long positions, a repeated BUY at the n-bar anchor and current bar increments `sell_stop_n` and extends the long exit anchor by one bar. For shorts, n1 remains anchored to the original SHORT signal without that extension. A reversal closes the old engine trade and starts a new n1 anchor from the new entry-signal bar. Active n1 is snapshotted at entry and config reload is deferred while the position is open.
8. **Same-bar re-entry:** after SELL or COVER, do not enter BUY or SHORT in the same bar.
9. **Position equality and ghosts:** broker position should equal strategy position for fixed one-contract trading, subject to rule 13 and operator startup checks. Engine-only ghost positions are intentional, logged and dispatch no orders: ghost-adopted startup trades, entries suppressed by gateTake/session gates, and the stale engine trade after Friday flatten; their later exits are suppressed too. Unexpected broker positions/pending orders, disagreement with a live non-ghost strategy position, or a live strategy position absent at the broker preserve last-known state and block new entries with `ORDER_RECONCILIATION_REQUIRED` until actual IB state reconciles; there is no automatic retry or automatic fatal stop.
10. **Startup guard:** PRD FR-6 requires a flat account with zero working orders before starting or restarting after terminal failure. This is an operator safety gate for S4003, not an automated startup check: the current `S4003_live.py` / `S4003_liveRF.py` startup path loads MariaDB history and connects to IB without a dedicated existing-exposure fatal stop check, so the operator must manually verify in IB TWS/Gateway that ES is flat with no pending orders before every start/restart (and flatten manually in TWS/Gateway after any attempt-14 terminal failure with an open position).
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
14. **S4003 IB market-data stream, contract qualification, per-leg TIF, and IB event/logging contract**
    - Qualify the configured IB contract (`ContFuture`, `Future` or `Stock` via `ib.qualifyContracts(...)`) before data/order use and log full contract name, `localSymbol`, expiry, exchange and currency on screen and in the debug log regardless of `isDebug`. Non-stream IB error callbacks always log request ID, error code/message and supplied contract even when `isDebug=false`.
    - Live `ib.reqHistoricalData(..., keepUpToDate=True)` settings (`bars.updateEvent` -> `on_bar_update(bars, has_new_bar)`):
        - `barSizeSetting='1 min'`, `durationStr='5 minutes'`, `whatToShow='TRADES'`, `useRTH=False` (CME Globex futures), `formatDate=1`.
        - Convert timezone-aware IB timestamps to `America/New_York` and treat naive IB stream timestamps as already ET; startup/reconnect gap backfill uses `ibMarketData.getAllTypesTicketDataWithTimeFromIB` (`formatDate=2` UTC -> `America/New_York` -> ET-naive, matching `VS_0001_docs/VS_6003_design.md` FR-6003-2).
    - Concrete IB per-leg order TIF in `ibAutotrade.doTrade0` (`orderTimeoutSec` forwarded on every call; `isIntraDay` is reserved and never downgrades bracket children to `Day`; verify with `VS_0008_liveTrade/IB/autotrade/test` and keep `ibAutotrade.md` aligned):
        - **Entry parent (`BUY`, `SHORT`, reversal entry):** `GTD`, with fresh UTC expiry `actual parent placement time + orderTimeoutSec` serialized as `goodTillDate = "yyyyMMdd-HH:mm:ss"` (never a timezone-less ET wall-clock string). When an entry parent expires unfilled at IB, IB cancels the entire bracket.
        - **Stop-loss / profit-take bracket children:** `GTC` always (including overnight) until filled or cancelled by reversal/Friday flatten.
        - **Friday flatten and reversal exit legs:** `Day`.
    - Concrete IB execution, cancellation and quote-logging integration (implementing PRD FR-6 17-column CSV):
        - Main-loop quote capture calls `ib.reqMktData()` on the qualified IB contract immediately before each `PLACE_ORDER`, `FILL_ORDER` and `CANCELLED_ORDER` write, polls within a bounded wait, and releases the subscription via `cancelMktData`.
        - `FILL_ORDER` subscribes to `ib.execDetailsEvent` plus post-call/reconnect reconciliation, de-duplicates by IB `execId`, maps IB `BOT -> BUY` and `SLD -> SELL`, converts IB execution time to `America/New_York` (`YYYY-MM-DD HH:MM:SS±HH:MM`) while storing naive UTC `executionTimeUtc` in MariaDB `tradeExecution`, reads actual commission from IB's `commissionReport` (`0` only when IB explicitly reports zero; blank + debug warning if unavailable without duplicating the row later), and sets `parentOrderId` from the IB order object (`order.orderId` when `order.parentId == 0` on parent/standalone orders; actual `order.parentId` on stop-loss/profit-taking bracket child fills).
        - `CANCELLED_ORDER` subscribes to `ib.orderStatusEvent` (`Cancelled`, `ApiCancelled`, `Inactive`) plus post-call/reconnect reconciliation, de-duplicating terminal completely-unfilled submitted orders by `orderId`.
15. **Connection/stream recovery:** use PRD FR-6's 14-attempt retry (`5, 5, 60, 60, 60, 300 x 8` s), IB reconnect-repair-validation (`ibMarketData` backfill + MariaDB upsert), accepted-gap and terminal-failure rules for both base live and liveRF. Implemented under T4.11/T8.4 and T4.12/T8.5; no S4003 override.
16. **Queued order dispatch:** use PRD FR-6's immutable queue, callback guard in `ibAutotrade.py` (callbacks never call `doTrade0` or `IB.sleep()`), main-loop `IB.sleep(1)` execution on the existing `self.ib` connection and failure-safe IB position/open-order/execution reconciliation for both base live and liveRF. Implemented under T4.13/T8.6; offline tests and paper-IB reversal/failure validation are complete. No S4003 override.

## FR-4003-6A RF-Enhanced Live Trading (implemented T8.2/T8.3; acceptance pending)

Shared RF lifecycle, model validation, inference, veto persistence, promotion and restart requirements are owned by PRD FR-6A and are not repeated here. Only S4003 specializations follow:

1. **Concrete variant and command mapping:** `6 liveTrade/S4003_liveRF.py` reuses base-live infrastructure, with `3 BackTest/S4003_backtest.py` as its only RF trainer/searcher. `python liveTrade.py --strategy S4003` explicitly selects this file with an actionable missing-file error and no base fallback. Pure-AFL base remains directly runnable only through `6 liveTrade/S4003_live.py`; unrelated mappings are unchanged.
2. **S4003 bundle ownership:** the active bundle supplies `w1/n1/e1/stn1/sln1/exit_cost`; string `"none"` daily stops map to None. Base `Live Trade.w1/n1` are not liveRF engine inputs. `exit_cost` is for simulation/labels/daily-stop parity only; actual commissions come from IB.
3. **Active model:** the candidate is `Backtest Test.outputFolder/S4003_4_randomforest_model.pkl`; the operator-promoted active file is `Live Trade.rfModelPath`. S4003-specific validation requires ES, 1min and matching entryPriceMode/order semantics; all other validation follows PRD FR-6A.
4. **S4003 inference:** for an eligible entry, use `F6006_GeneralFeature_2_glm.ESFeatureEngineer.build_all()` on the same rolling lowercase OHLCV window as backtest, select `features.iloc[-2]` (`entry_bar - 1`) and order columns exactly by `feature_names`. Never use the incomplete entry bar.
5. **S4003 engine specialization:** persist decisions by entry-bar timestamp and model hash, then apply masks before `simulate_with_daily_stops()` using bundle parameters and `simulate_stop_profit=False`. Daily counters use FR-4003-2 exit-date rules, and gateTake supplements the shared session/Friday controls.
6. **S4003 logs:**
    - `outputFolder/S4003_liveRF_decisions.log`, with header `dateTime,entryBar,signalBar,symbolName,direction,pWin,threshold,decision,reason,modelHash,w1,n1,e1,stn1,sln1`. Decision/reason values include ACCEPTED, VETOED, RF_UNAVAILABLE, GATE_TAKE, SESSION_CLOSED and POSITION_ALREADY_OPEN.
    - `outputFolder/S4003_liveRF_signals.log`, using the shared 17-column schema and parent-fill mapping in PRD FR-6, with `programName=S4003_liveRF.py`.
    - `outputFolder/S4003_liveRF_debug.log` and `outputFolder/S4003_liveRF_doTrade0_debug.log`.
    - Base live uses `outputFolder/S4003_live_signals.log` and `outputFolder/trade_debug.log`; its configured signal log is `C:/Project/ProjectLife/VSCode Algo Workspace DataFile/VS_4003_20260827_ES/liveTrade/S4003_live_signals.log`.
7. **Daily promotion specialization:** run `python backtest.py --strategy S4003` after MariaDB ingestion/hole checks (`python ingest.py --source 6003` and `python ingest.py --source 6003 --check` per `VS_0001_docs/VS_6003_design.md`) with a rolling Backtest Test window ending at the latest complete day. Review BEST PARAMETERS and `S4003_4_randomforest_results.csv` for all targets, samples/folds, features, thresholds and metadata. A documented rolling training start may be 60 calendar days earlier when samples suffice. Candidate/active paths and manual restart/promotion behavior follow PRD FR-6A.
8. **Verification/status:** wrapper selection, missing-file and argument-forwarding tests are implemented. RF offline tests cover S0001 alignment/order/warm-up, threshold equality/directions, persistent vetoes, unavailable fallback, daily stops, model validation/restart/rollback, separate logs, frozen-model independent-reference parity and sub-minute inference. Go-live still requires an operator-promoted model, base acceptance, RF-specific OOS/look-ahead/Monte Carlo/risk review and paper OBSERVE/order/cleanup validation.

## S4003 Acceptance Specialization

- Base acceptance validates `strategyS4003` with fixed w1/n1, e1=4.0 and the walk-forward daily gate, using the shared PRD thresholds/protocol. Backtest evidence is reference_base only; base(best params) and RF-enhanced results are not base go-live evidence.
- Walk-forward and base live share `strategyS4003` plus the daily gate. Friday flatten and the week-open gate are live-only execution rules and are not part of acceptance simulation.
- LiveRF acceptance is additional to, never a replacement for, base acceptance. It uses the promoted bundle and the RF-specific checks in FR-4003-6A plus the shared PRD model acceptance requirements.


## S4003 Live Implementation Reference

This section records the concrete `6 liveTrade/S4003_live.py` implementation without repeating the shared requirements in PRD FR-6 through FR-8.

### Configuration sources and constructor contract

- `loadLiveTradeConfig(config_path=None)` reads only `Live Trade` from `VS_4000_strategy/VS_4003_20260827_ES/config.yaml`, returning `{}` when the file does not exist. Passing `config=<dict>` bypasses file loading for offline tests; production `main()` uses the file.
- Construction first applies `Strategy` through `strategyS4003.applyStrategyConfig(loadStrategyConfig())`, then applies Live Trade overrides. In particular, Live Trade `w1/n1/e1` override `profitMult/stopPeriod/entryLimitAtrFrac`; account and order overrides then follow.
- Database environment loading follows PRD FR-7. `_load_db_env()` uses `VS_0002_config/.env` only when available and does not overwrite existing process variables.
- The complete injection signature is `S4003LiveTrade(config=None, do_trade_fn=None, prepare_fn=None, fetch_history_fn=None, save_df_fn=None, ensure_execution_table_fn=None, save_execution_fn=None, ib_factory=None, sleep_fn=None)`. These hooks replace configuration, IB creation, sleeping and external persistence functions for offline tests; `None` selects normal implementations.
- There are no command-line arguments or `argparse` parsing in `S4003_live.py`.
- Streaming and gap backfill are fixed to 1-minute bars and `MIN_BARS=150`, independently of the `timeFrame` YAML value. Bar/execution timestamp conventions follow `VS_0001_docs/VS_6003_design.md` FR-6003-2, FR-4003-6 and PRD FR-6.

### Parameter fallback and usage reference

The following are constructor fallbacks, not claims about a particular operator's current YAML values. Existing S4003 config remains authoritative where it supplies a value.

#### Market data and contracts

- `symbolName`: fallback `ES`; used by the initial DB read, IB requests, contract construction, saved bars and execution filtering.
- `tickerType`: fallback `FU`; gap-backfill type (`FU` future, `ST` stock).
- `futureExchange`: fallback `CME`; used for future qualification and historical requests.
- `timeFrame`: informational YAML only; live code is fixed to 1 minute.
- `tableName`: fallback `ticker1Min`; used for backfill and periodic upserts. The imported initial-history helper queries its 1-minute table directly rather than receiving `tableName` as an argument.
- `initMonths`: constructor fallback 6 months; S4003 YAML currently overrides it to 3. Controls initial loading and rolling retention.
- `isConFuture`: fallback `True` for continuous/front-month handling. With `False`, a specific Future requires `futureExpireDate`.
- `futureExpireDate`: fallback `None`; used only for a specific contract.

#### IB connection and timing

- `tradeHost`: fallback `127.0.0.1`, shared by streaming and `doTrade0`.
- `tradePort`: fallback `4002`; paper/live port selection follows PRD FR-7.
- `clientId`: fallback `1` for the shared connection and order calls.
- `ibTimezone`: fallback `UTC`; assigned to `IB.TimezoneTWS` before connecting and must match the Gateway login timezone. Changes require restart.

#### Strategy, account and evaluation

- `w1`: fallback `strategyS4003.profit_mult` after Strategy config; multiplies stop distance for the profit target and is passed to the live simulation.
- `n1`: fallback `strategyS4003.stop_period1` after Strategy config; maximum position duration in bars and is passed to the live simulation.
- `e1`: fallback `strategyS4003.entry_limit_atr_frac` after Strategy config; ATR divisor for limit-entry offset.
- `lookbackBars`: fallback 3000 rows, including warm-up history, passed to `_prepare` and the engine per evaluation.
- `positionSize`: fallback 1 contract; also sets `strategyS4003.num_contracts` and `doTrade0.numContracts`.
- `initCapital`: fallback `strategyS4003.initial_capital` after Strategy config; used for simulated equity only and never funds or resizes the IB account.
- `pointValue`: when absent or null, retain the Strategy/class value; otherwise override it. S4003 currently uses US$50 per index point.
- `isMktOrder`: fallback `False`; selects market versus limit behavior in both engine and `doTrade0`, and sets `entry_price_mode` to `market` or `limit` accordingly.
- Strategy-section inputs applied before those overrides include `commissionPerTrade=14.50`, `atrMode=wilder`, `percentileMinPeriods=100`, and the Strategy versions of profit/stop/offset, size, capital, point value and entry-price mode.

#### Order construction

- `symbolType`: fallback 1 (`1=future`, `2=stock`), also controlling `build_contract()`.
- `tickSize`: when present, compute `ibControllerTickSize=int(round(tickSize*10000))`; S4003 uses 0.25, yielding 2500.
- `ibControllerTickSize`: used only when `tickSize` is absent, with fallback 2500; `doTrade0` divides it by 10000.
- `isIntraDay`: fallback `True`, reserved and ignored for TIF selection under PRD FR-6.
- `orderTimeoutSec`: fallback 300 seconds; forwarded on every call for fresh entry-parent GTD expiry.
- `cmeOpenTime`: fallback `09:30` ET for the Monday gate.
- `cmeCloseTime`: fallback `17:00` ET for Friday close; flatten starts five minutes earlier.
- `maxNumTickSize4BuyShortSlippage`: fallback 4 ticks for entry/exit limit-price slippage.
- `maxNumTickSize4StpLmtOrderSlippage`: fallback 4 ticks for applicable stop-limit child offsets.

#### Safety, logging and persistence

- `liveTrade`: fallback `False` for OBSERVE, with no `doTrade0` call or execution persistence; `True` enables LIVE dispatch, table setup and fill events.
- `isDebug`: fallback `False`; verbose bar/diagnostic records are disabled while required operational events remain enabled.
- `executionTableName`: fallback `tradeExecution` for actual IB fills.
- `dbFlushEveryMin`: fallback 8 wall-clock minutes between writes.
- `dbFlushLookbackMin`: fallback 12 minutes per write, excluding the current incomplete minute.
- `outputFolder`: fallback `VS_4000_strategy/VS_4003_20260827_ES/6 liveTrade`; YAML currently points to the S4003 `liveTrade` output root in FR-4003-1.
- S4003 output artifacts are `S4003_live_signals.log`, `S4003_doTrade0_debug.log` and `trade_debug.log`, plus the configured MariaDB execution table. Their shared record semantics follow PRD FR-6.

### Startup and method reference

#### Program entry and logging

- `main()` constructs the trader, calls `start_stream()`, runs the `IB.sleep(1)` main loop with order dispatch, position reconciliation, signal-log draining and periodic flush, handles Ctrl+C and calls `stop()`.
- `S4003LiveTrade.__init__()` loads all configuration, computes tick size, creates/routs output paths, selects injected or normal functions, and initializes bars, order, position and execution state.
- `_et_naive(dt)` converts a datetime to pandas Timestamp, converts aware values to America/New_York and returns a timezone-naive Python datetime for the bar convention.
- `_log_timestamp(value=None)` converts the supplied/current timestamp to New York with second precision and an explicit numeric offset.
- `_ensure_signal_log_header()` creates the 17-column header and rotates a legacy free-text or old-header file instead of mixing schemas.
- `_valid_quote_price()` and `_get_signal_quote(record_type)` accept only positive finite quotes and capture fresh bid/ask with bounded `quote_wait_sec/quote_poll_sec` polling and `cancelMktData` cleanup. Missing values produce a debug warning and blank fields.
- `write_signal_log()` writes one thread-safe PLACE_ORDER, FILL_ORDER or CANCELLED_ORDER row with fresh quotes and blanks for non-applicable fields; quote failure does not suppress the row.
- `write_debug_log()` appends and prints an always-on New York operational record; `write_verbose_debug_log()` writes only when `isDebug=true`.
- `_write_bar_debug()` writes OHLCV, all four signal flags, event, order details/results/IDs and tracked position when verbose diagnostics are enabled.

#### History and MariaDB persistence

- `load_initial_history()` calculates `[now-initMonths, now]`, calls `load_1Min_data_from_db(symbol,start,end)`, retains OHLCV, sorts the DatetimeIndex and stores `bars_df`.
- `_prev_minute_et(now=None)` returns the previous completed minute as naive US/Eastern time for inclusive backfill boundaries.
- `backfill_gap_from_ib(now=None, after_ts=None)` fetches completed bars after the supplied/latest in-memory timestamp through the previous minute, using `fetch_history_fn` on the existing IB connection. It persists through `save_df_fn(..., tableName=self.table_name, isOverride=True)`, filters/de-duplicates, merges sorted unique bars, trims history and returns the merged count.
- `_trim_rolling_history()` keeps the last row per timestamp, sorts ascending and removes bars older than `initMonths` relative to the latest bar.
- `flush_recent_bars_to_db(now=None)` selects the last `dbFlushLookbackMin` minutes before the current minute, converts rows to `symbolName/date/time/OHLCV` and upserts them, returning the number sent.
- `maybe_flush_db(now=None)` permits a flush only after `dbFlushEveryMin` has elapsed and logs persistence exceptions instead of raising them into the stream loop.

#### Contract, connection and recovery

- `build_contract(ib)` builds/qualifies a specific Future or resolves a ContFuture to its current localSymbol for `symbolType=1`; other types build/qualify a SMART USD Stock. It returns the qualified contract.
- `_ensure_ib()` creates and wires the shared connection and handlers once; `is_ib_connected()` reports socket state. LIVE also subscribes execution and order-status events.
- `_connect_with_retry(reconnect=False)` implements the PRD 14-attempt policy, including failed keepUpToDate subscriptions, terminal stop and open-position warning; the exact delays are not duplicated here.
- `_repair_reconnect_history(now=None)` backfills from the outage's original last-bar boundary through the previous completed minute and validates expected market minutes, order and uniqueness, including accepted exchange-halt intervals. It returns `True` only when no required bars remain and logs range/count.
- `maybe_repair_data_gap(now=None)` retries an unresolved repair from the main loop after 60 seconds, never from an IB callback. Success clears the latch and logs `DATA_GAP_RECOVERED`; failure leaves `DATA_GAP_BLOCKS_ENTRIES` active with missing ranges while exits and recovery continue.
- `recover_connection(reason=...)` records outage/last bar, performs the shared retry and repair before re-subscription, preserves strategy/order state and reconciles executions/order statuses. Backfilled signals cannot dispatch orders and rejected placements are not retried.
- `start_stream()` loads initial history when needed, connects/qualifies IB, sets up LIVE execution handling, backfills gaps, starts keepUpToDate streaming, merges seed bars, establishes `trade_start_ts` and registers `on_bar_update` as `updateEvent`.
- `on_bar_update(bars, has_new_bar)` copies bars into rolling history, trims/de-duplicates, evaluates new bars and only enqueues work. It never calls `doTrade0`, `IB.sleep`, blocking quote/order waits or periodic DB flush.

#### Evaluation, exits and order dispatch

- `evaluate_latest_bar()` de-duplicates by bar timestamp, enforces `MIN_BARS`, prepares at most `lookbackBars`, applies gateTake/session/data-gap and pre-`trade_start_ts` masks, runs the engine with `simulate_stop_profit=False`, passes trades to `_reconcile()` and writes debug details. Historical backfilled entries are ghost-adopted rather than traded late.
- `_reconcile(sig,trades,cur_dt)` diffs engine trades against `open_trade` and `seen_closed`. It handles entries, holds, reversals, n-bar/force exits, same-bar cancellations and ghosts. Stop/profit remains broker-only; n-bar survives earlier price crossings, and actual broker-flat state clears adopted engine trades to prevent a reversing exit.
- `_exit_order(trade_type,reason,cur_dt,cur_open)` emits SELL for long or COVER for short only when an engine n-bar/force close requires an explicit order rather than a broker bracket exit.
- `_adopt(trade,ghost=False)` synchronizes `open_trade` and `position` with the engine, or resets both to flat when `trade=None`.
- `_entry_prices(sig,entry_dt)` returns entry-bar Open, `max3BarAtr14_1` stop distance and previous-bar ATR/e1 offset, including NaN fallbacks.
- `_take(event,bar_dt,*,buy,sell,short,cover,limit_price,stop_loss,profit_take,new_pos,open_trade_after=...)` snapshots all order arguments/state into a frozen `OrderRequest` in LIVE. OBSERVE marks `doTrade0=SKIPPED`, writes no signal CSV and enqueues no broker work.
- `_enqueue_order_request()`, `_pop_order_request()` and `process_order_queue()` maintain the lock-protected strategy/bar/event-de-duplicated queue with single-flight main-loop processing, priority-0 exits/Friday work, and stale/pending-parent suppression.
- `_dispatch_order_request()` runs `doTrade0` outside callback context on the existing IB connection, registers and reconciles orders/fills/cancellations, writes placement records and logs full frozen arguments, model identity/parameters, results and IDs. Reversal records remain exit then entry with `positionSize` per leg.
- `_handle_order_failure()` and `_reconcile_position_state()` preserve last-known state on uncertainty, block entries and reconcile actual positions, pending parents and executions without retry. Exit/reversal requests wait for broker evidence; a flat broker with no pending parent clears any adopted engine trade.
- `_current_order_ids()` snapshots IDs from `ib.trades()` for new-order discovery.
- `_order_signal_and_quantity()` and `_register_new_orders(before,legs=None)` register new IDs and requested quantities, map BUY children to SELL and SHORT children to COVER, retain BUY/SHORT parents, process early fills/cancellations and return sorted IDs.
- `_reconcile_executions()` and `_reconcile_order_statuses()` replay fills and terminal statuses after order calls and successful reconnects, with execId/orderId de-duplication.
- `process_signal_log_queue()` drains callback-created placement/fill/cancellation records in the main loop; only this path performs bounded quote polling and `IB.sleep()` waits.

#### Fill, cancellation and shutdown

- `on_order_status(trade,detected_at=None)` and `_save_cancellation_record(...)` handle `Cancelled`, `ApiCancelled` and `Inactive`, hold early events until registration, exclude orders with fills and write one CANCELLED_ORDER per completely unfilled submitted order, regardless of GTD, program, Friday, external or broker cancellation. They record action, quantity, orderId, detection time and quotes, with blank execId and no execution-DB record.
- `on_exec_details(trade,fill)` filters symbol and duplicate execId, then builds a record with strategy, ticker, orderId, parentOrderId, execId, UTC time, side, quantity, price, actual commission, exchange and account. A child uses its real IB `parentId`; a parent with `parentId=0` uses its own orderId. Known submitted orders are processed immediately and early executions wait for registration; partial executions are handled independently.
- `_save_execution_record(record)` captures quotes and writes one FILL_ORDER per execId with BOT/SLD mapped to BUY/SELL, actual quantity/price, New York execution time, orderId/parentOrderId and actual or blank commission. It then calls `save_execution_fn` independently so DB failure cannot remove or duplicate the CSV fill.
- `stop()` performs best-effort disconnect and writes the always-on shutdown record.

### S4003 imported-function reference

- `loadStrategyConfig(config_path=None)` reads the S4003 `Strategy` mapping from local YAML. `strategyS4003.applyStrategyConfig(config)` copies those values to class attributes before Live Trade overrides.
- `strategyS4003._prepare(df)` normalizes OHLCV and computes shifted `buySig/shortSig` through `_normalize_df()`, `_compute_indicators()` and `_compute_signals()`. Its indicators include ATR14, `max3BarAtr14_1`, VWAP50, regression slopes and body/percentile/low-bar conditions.
- `_simulate_fast(O,H,L,C,atr14,max3,buy,shr,dts,start_pos,profit_mult,stop_period1,entry_limit_atr_frac,limit_mode,commission_per_trade,point_value,num_contracts,initial_capital,simulate_stop_profit=True)` is the list-based transcription of `strategyS4003._simulate`, returning `(trades,equity)`. Its default preserves research behavior; live passes `False` so broker brackets own stop/profit while n-bar remains enabled. Importing walk-forward also installs process-local fast `_lin_reg_slope` and `_bars_since_min` helpers without changing `S4003_strategy.py` on disk.
- `ib_insync` runtime integration uses `IB.connect/disconnect/sleep/trades` for socket management, main-loop `IB.sleep(1)` pumping and order snapshots; `IB.qualifyContracts(...)` on `ContFuture`, `Future` or `Stock` before data/order use; `IB.reqHistoricalData(..., keepUpToDate=True)` and `bars.updateEvent` for seeded/continuing 1-minute bars; `IB.reqMktData(...)` / `IB.cancelMktData(...)` for logging-time quotes; and `IB.execDetailsEvent` / `IB.orderStatusEvent` for fills and cancellations.
- `ibMarketData.getAllTypesTicketDataWithTimeFromIB(conn1, symbolName, startDate, startTime, endDate, endTime, period1, tickerType, isConFuture=True, futureExpireDate=None, futureExchange=None)` in `VS_0006_dataFunc/VS_6000_DataSource/ibMarketData.py` fetches bounded historical intraday chunks from IB (`formatDate=2` UTC -> `America/New_York` -> ET-naive), filters to the requested interval, and returns `symbolName,date,time,OHLC,volume` rows. S4003 live startup and reconnect backfill pass the existing `self.ib` connection (`conn1=self.ib`) with `period1=1`.
- `doTrade0(auto_trade, contract, buy, sell, short, cover, limit_price, stop_loss_price, profit_take_price, num_contracts, ib_controller_tick_size, is_intra_day, is_mkt_order, max_num_tick_size4_buy_short_slippage, max_num_tick_size4_stp_lmt_order_slippage, symbol_type, *, port=4002, host='127.0.0.1', client_id=1, orderTimeoutSec=300, ...)` in `VS_0008_liveTrade/ibAutotrade.py` ensures connectivity (reusing `self.ib` when passed as `auto_trade`), rejects callback-context calls before any connection or submission, qualifies the contract if needed, reads IB positions/market data, validates flags/prices, applies slippage and tick rounding (`ib_controller_tick_size / 10000`), and submits exits, entry brackets (`GTD` parent + `GTC` stop/profit children) and reversals (`Day` exit + `GTD` entry with 1x bracket), returning `1` when an order action was placed and `0` otherwise.
- `load_1Min_data_from_db`, `mariaDb.saveDfToTicker5Min`, `mariaDb.ensureTradeExecutionTable` and `mariaDb.saveTradeExecution` are shared MariaDB helpers specified in PRD FR-8.

### Base-live model boundary

`S4003_live.py` itself loads no RF model. The historical `modelFile` key and `_passes_rf_gate` hook were removed, and base-live entries use only the daily `gateTake` filter. RF inference exists only in the separate `S4003_liveRF.py` variant under FR-4003-6A; it must not be confused with the pure-AFL base-live path.
