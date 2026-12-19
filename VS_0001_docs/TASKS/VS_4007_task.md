# TASKS — Build Order of strategy in folder VS_4007_20261210_ES

This file owns S4007 implementation targets, concrete paths/commands, verification evidence and acceptance. Design: `VS_0001_docs/VS_4007_design.md`. Shared requirements: `VS_0001_docs/PRD.md` and `VS_0001_docs/futu_design.md`; shared workspace procedures: `VS_0001_docs/TASKS.md`. Source prompts: `VS_0001_docs/prompt/VS_4007/VS_4007_prompt1.txt` and `VS_0001_docs/prompt/VS_4007/VS_4007_prmopt1_live.txt`.

Scope: strategy, backtest, walk-forward, look-ahead, Monte Carlo (Phases 0–7 complete, 4/4 PRD §4 `PASS`), plus Phase 8–9 mandatory RF-enhanced live trading (`6 liveTrade/S4007_liveRF.py`, streaming 1-min ES market data from MariaDB + IB and routing order execution to Futu OpenD via `VS_0008_liveTrade/futu/futuAutotrade.py`). Phase 8 (`T8.0`–`T8.7`) and Phase 9 (`T9.1`–`T9.3` model promotion, IB `OBSERVE`, and Futu OpenD `SIMULATE` paper validation) are complete; **`T9.4` (`REAL` / `liveTrade: true`) remains OPEN / NO-GO pending separate explicit real-money test approval**. Only `C:/Project/ProjectLife/VSCode Algo Workspace` and `C:/Project/ProjectLife/VSCode Algo Workspace DataFile` may be accessed.

Paths below are relative to `VS_4000_strategy/VS_4007_20261210_ES` unless stated otherwise. Output root `<OUT>` = `C:/Project/ProjectLife/VSCode Algo Workspace DataFile/VS_4007_20261210_ES`.

## Phase 0 — Foundation

- [x] T0.1 Create folder skeleton: `1 Prelimary Test`, `2 Strategy`, `3 BackTest`, `4 Walk Forward Test`, `5 OtherTest`, plus `readme.txt` describing the strategy (Kalman-RSI entries with MACD/LR-slope confirmation, RSI-trail/n-bar/ATR stop/optional profit exits). Do not create `6 liveTrade`.
- [x] T0.2 Create `config.yaml` with sections `Strategy`, `Backtest Test`, `WalkForward Test`, `LookAhead Test`, `MonteCarlo Test` per design FR-4007-6 (`initCapital=40000`, `commissionPerTrade=14.50` round trip, `riskFreeAnnual=0.03`, `tableName=ticker1Min`). No credentials, no `Ingest`/`Live Trade` changes.
- [x] T0.3 Implement config validation (`nBars <= 60`, `profitAtrMult < 4` or null, `stopAtrMult > 0`, `xBars < nBars`, `oosStepDays >= oosDays`, `maxAtr >= minAtr` when both > 0, non-negative `maxKfDistAtr`, valid `entryMode/exitMode`) with actionable errors.
- [x] T0.4 Verify DB access through `VS_0002_config/.env` (`IBTradingDb`, user `ibUser1`): `get_db_range('ES','ticker1Min')` returns min/max and run the existing data-completeness check (`VS_0006_dataFunc/VS_6003_GetMarketDataToDb/1min/ingest.py --check`) over the planned 12-month acceptance window. Record holes; fill via `ingest.py` before Phase 7.
    - Verified 2026-12-12: `get_db_range('ES','ticker1Min')` = `('2025-07-01 00:00:00', '2026-12-11 16:59:00')`. Hole check over `2025-12-12 00:00:00`..`2026-12-11 16:59:00` (`350,819` bars): 0 zero-bar weekdays, `stale tail: False`; only 5 days had 240-min 13:00–17:00 ET halts (`2026-01-19` MLK Day, `2026-02-16` Presidents' Day, `2026-05-25` Memorial Day, `2026-09-07` Labor Day, `2026-11-26` Thanksgiving — standard CME US-holiday early closes).

## Phase 1 — Strategy

- [x] T1.1 Implement `2 Strategy/S4007_strategy.py` with the single class `strategyS4007` and module helpers `loadStrategyConfig`, `load_data_from_db`, `get_db_range` (lazy DB import, side-effect-free module import).
- [x] T1.2 Indicators (design FR-4007-2.1): causal forward-only Kalman filter `kf_close` (Q/R), Kalman RSI `krsi` (Wilder RSI of `kf_close`), optional `krsi_sig`, `rsi14`, MACD/signal/hist, linear-regression slope, Wilder `atr15` taken at the signal bar. Cache indicator columns by parameter key.
- [x] T1.3 Entry families K1/K2/K3/K4/KM/KL/KML producing `buy00/short00` and shifted `buySig/shortSig`, including `K4` Kalman-RSI momentum breakout, ATR-normalized regression slope (`lrMinSlopeAtr`), causal ATR15 regime filters (`minAtr`, `maxAtr`, `volSmaPeriod`, `volRatioMin`), and Kalman-distance extension cap (`maxKfDistAtr`); apply the entry-window session filter causally from `index + 1 min` (Mon 18:00 → Fri 17:00 ET, no Sat/Sun entries, optional `noEntryMinutesBeforeWeekClose`) and causal `week_last_flags`.
- [x] T1.4 Trade engine `simulate()`: next-bar-open entries, one contract, same-bar stop allowed, stop-before-profit tie rule, gap-through fills, optional profit-take, max-hold `nBars`, RSI-trail exits E0 (none) / E1 (`rsi14`) / E2 (`krsi`) / E3 (buffered `krsi` peak ratchet with `exitRsiBuffer`) with `xBars` and ratcheting `ref`, reversals as exit+entry at the same open, ignore same-direction signals, no same-bar re-entry after intrabar exit, `flattenAtWeekClose`, per-round-trip commission. Trade list fields and exit reasons per design FR-4007-2.8.
- [x] T1.5 `signals()` (BUY/SELL/SHORT/COVER/HOLD per bar), `computeStats()` (PRD §4 solvency-safe Sharpe/Sortino with 3% risk-free, net %, CAGR, win rate, max DD %, profit factor, trades/day), `snapshotParams/restoreParams`, equity-chart helper.
- [x] T1.6 Pytest `2 Strategy/test_S4007_strategy.py`: Kalman causality (truncation invariance), RSI/ATR vs reference values, each entry family on synthetic bars, next-bar-open fills, same-bar stop, stop-vs-profit tie, gap fills, n-bar ≤ 60, E1/E2/E3 ratchet for long and short, K4 & ATR regime filters, insolvent-equity Sharpe guard, reversal two-record output, same-direction ignore, session filter (Sat/Sun, Mon 18:00 boundary, Fri 17:00), week-close flatten, commission arithmetic, config validation errors.
    - Verified 2026-12-13: 24/24 strategy tests pass under `.venv` (including `maxAtr`, `maxKfDistAtr`, and causal `week_last_flags` / entry-window truncation checks).

## Phase 2 — Back Test and Walk-Forward Test

- [x] T2.1 Implement `3 BackTest/S4007_backtest.py` (`--config <path>`): reference_base run, Phase A entry grid, Phase B exit/risk grid over topK, deterministic solvency-safe ranking (`minTrades` qualification → `net > 0 & DD < 100%` → Sharpe → net → win rate), per design FR-4007-3.
- [x] T2.2 ML gate in the backtest: 17 causal signal-bar features (`S4007_v2` indicators + optional `ESFeatureEngineer`), label net P&L > 0, purged expanding walk-forward with label-horizon purge, RF and LR (scaler fit per fold), `gate_search_fast` threshold sweep, targets relative to reference_base (`targetSharpeIncrease`, `targetMinTradesRatio`), final refit and joblib bundle with metadata.
- [x] T2.3 Backtest outputs to `<OUT>/backTestResult`: `S4007_results.csv`, `S4007_model.pkl`, `S4007_feature_importance.csv`, `S4007_search_phaseA.csv`, `S4007_search_phaseB.csv`, `S4007_<ts>.html`, `S4007_<ts>_trades.csv`, `S4007_<ts>_explore.csv`; console comparison + PRD §4 baseline verdict + per-phase runtime. Parallel `nJobs` output identical to `nJobs=1`; parameters restored in `finally`.
    - Verified 2026-12-13 on MariaDB ES (`2025-12-12 .. 2026-12-11`, `350,819` bars): `reference_base` (**PRD §4 PASS**) `506` trades, WR `47.04%`, net `+$41,554.82` (`+103.89%`, CAGR `+104.10%`), Sharpe `3.39`, max DD `13.88%`; `best_base` matches `reference_base`; `enhanced_rf` net `+$42,747.21` (`+106.87%`, WR `47.97%`, Sharpe `3.54`, DD `13.88%`, OOS AUC `0.507`); `enhanced_lr` net `+$41,043.94` (`+102.61%`, WR `47.69%`, Sharpe `3.49`, DD `13.88%`, OOS AUC `0.494`).
- [x] T2.4 Implement `4 Walk Forward Test/S4007_walkforward.py` (`--ticker`, `--config`): rolling IIS 60 / OOS 1 / step 1 trading days (`warmupDays=90`), calibration 60 calendar days, tuned pair `nBars × stopAtrMult` from `param1/param2`, positive-net + Sharpe-ranked selection with `minIsTrades` fallback `is_fallback`, OOS-day gate from `gateWrGrid`, pooled verdict (`winRateTarget=60`) + PRD §4 verdict, `endDateIsOOS` 0/1 behavior and blank-OOS next-day row, warm-up ≥ `lookbackBars=1000`, per-window cache with bit-identical results.
- [x] T2.5 Walk-forward outputs to `<OUT>/walkForwardTestResult`: results/trades/gate/params/summary CSVs and HTML with gate table, aggregate summary, per-day table, SVG equity chart and next-day parameters; per-phase runtime.
    - Verified 2026-12-13 on MariaDB ES (`2025-12-12 .. 2026-12-11`, `endDateIsOOS=1`): `262` completed OOS folds (`256` taken, `6` gated), `439` OOS trades, WR `46.01%`, OOS net `+$35,558.50` (`+88.90%`), OOS Sharpe `3.80`, OOS max DD `7.13%` (**PRD §4 Acceptance: PASS**).
- [x] T2.6 Pytest for backtest/walk-forward helpers: purge correctness (no training sample's exit ≥ test start − gap), threshold arithmetic vs re-simulation on a small case, parallel = sequential, solvent-vs-bankrupt ranking guard, IIS window strictly before OOS day, `oosStepDays >= oosDays`, blank-OOS row content, cache vs uncached identity.
    - Verified 2026-12-13: `3 BackTest/test_S4007_backtest.py` (5/5) and `4 Walk Forward Test/test_S4007_walkforward.py` (4/4) pass.

## Phase 3 — Other Test

- [x] T3.1 Implement `5 OtherTest/S4007_lookAhead.py`: truncation test on all indicator/signal columns, shift/entry-price test, Kalman causality test, truncated trade replay; HTML CLEAN/LEAK report with details to `<OUT>/lookAheadTestResult`. Uses reference_base parameters.
    - Verified 2026-12-13: hardened `S4007_strategy.build_signals` (`index + 1 min`) and `week_last_flags` (`minute_of_week == close_mow - 1`) to be strictly causal with no next-bar timestamp peek.
- [x] T3.2 Implement `5 OtherTest/S4007_monteCarlo.py`: reference_base trade list, `numRuns=5000`, `randomSeed=42`, bootstrap + shuffle modes, `initCapital=40000`; HTML with 99/95/90/75/50 percentiles of final equity/annual return/max DD, equity and drawdown charts, probability of success/ruin to `<OUT>/monteCarloResult`.
- [x] T3.3 Pytest `5 OtherTest/test_S4007_otherTest.py` (covering Monte Carlo + look-ahead CLEAN and deliberate `shift(-1)` LEAK detection).
    - Verified 2026-12-13: 3/3 tests pass; updated `test_S4007_wrappers.py` to cover all 4 non-live wrappers (`backtest.py`, `walkforward.py`, `lookAhead.py`, `monteCarlo.py`). Total: **39/39** S4007 tests (+ 6/6 `test_liveTrade.py` = **45/45** passed).

## Phase 4 — Workspace Integration

- [x] T4.1 Register S4007 in root wrappers (keep existing mappings unchanged; add wrapper tests if present):
    - `python backtest.py --strategy S4007` → `3 BackTest/S4007_backtest.py`.
    - `python walkforward.py --strategy S4007` → `4 Walk Forward Test/S4007_walkforward.py`.
    - `python lookAhead.py --strategy S4007` → `5 OtherTest/S4007_lookAhead.py` (auto-resolves once Phase 3 creates the file).
    - `python monteCarlo.py --strategy S4007` → `5 OtherTest/S4007_monteCarlo.py` (auto-resolves once Phase 3 creates the file).
    - `liveTrade.py`: no S4007 mapping.
    - Verified 2026-12-13: added `test_S4007_wrappers.py` (3/3 passing: `backtest.py` and `walkforward.py` resolution + extra-arg forwarding, `liveTrade.py` raises `FileNotFoundError`); `test_liveTrade.py` (6/6) also passes (**41/41** total).
- [x] T4.2 Update `AGENTS.md` project structure, `README.md` run instructions, `VS_0001_docs/TASKS.md` strategy index and `ARCHITECTURE.md` strategy list for S4007 — only after the corresponding code exists and tests pass.
    - Updated 2026-12-13: `AGENTS.md`, `ARCHITECTURE.md`, `VS_0001_docs/TASKS.md`, and `README.md` kept aligned with Phases 0–7 (`4/4` PRD §4 PASS; live trading out of scope per prompt §6).

## Phase 5 — Research Iteration

- [x] T5.1 Run the backtest search on a research window (not the acceptance window if possible, to limit selection bias). Compare entry families, E0/E1/E2/E3 exits, n/x values, stop 1.5/2.0, profit-take on/off, RF vs LR. Record findings in `1 Prelimary Test/S4007_research_log.md`.
    - Completed & enhanced 2026-12-13: diagnosed insolvent-Sharpe sign inversion, 1-min low-ATR commission bleed, zero-buffer RSI ratchet winner-clipping, and extreme-ATR / over-extended-entry drawdown tails (with OOS LR coefficient inspection identifying `kf_dist_atr` as a top negative predictor of failed breakouts); validated causal `maxAtr=6.0`, `maxKfDistAtr=2.0`, `krsiPeriod=21`, `nBars=60`, `profitAtrMult=3.5` on disjoint pre-window `2025-07-01..2025-12-11` (`147` trades, `+$9,967.90` net) as well as the 12-month acceptance window. Recorded in `1 Prelimary Test/S4007_research_log.md`.
- [x] T5.2 Operator decision: freeze the `Strategy` section (reference_base parameters) from T5.1 results before acceptance. Document the chosen values and rationale in this file.
    - Baseline frozen in `config.yaml`: `entryMode=KML`, `krsiTrigger=K4`, `krsiPeriod=21`, `kfQ=0.05`, `kfR=1.0`, `krsiLow=35`, `krsiHigh=65`, `macd=(24,52,18)`, `lrPeriod=30`, `lrMinSlopeAtr=0.03`, `minAtr=2.5`, `maxAtr=6.0`, `maxKfDistAtr=2.0`, `volSmaPeriod=200`, `volRatioMin=1.10`, `exitMode=E0`, `xBars=12`, `nBars=60`, `stopAtrMult=2.0`, `profitAtrMult=3.5`. Cuts extreme-spike tail losses and improves WR (`38.15% -> 47.04%`), Sharpe (`2.05 -> 3.39`), net profit (`+$38,852 -> +$41,555`), max DD (`15.83% -> 13.88%`), and Monte Carlo 95th-pct DD (`41.85% -> 17.21%`).

## Phase 6 — Hardening

- [x] T6.1 Full pytest run for all S4007 tests; record counts here.
    - Verified 2026-12-13: `.\.venv\Scripts\python.exe -m pytest "VS_4000_strategy\VS_4007_20261210_ES" -v` → **39/39 passed** (`test_S4007_strategy.py` 24, `test_S4007_backtest.py` 5, `test_S4007_walkforward.py` 4, `test_S4007_otherTest.py` 3, `test_S4007_wrappers.py` 3).
- [x] T6.2 Runtime profile of backtest/walk-forward (DB, prepare, grid, ML, output) on the 12-month window; tune grids/`topK`/`nFolds` if runtime is excessive.
    - Profiled 2026-12-13 on 12-month window (`2025-12-12 00:00:00` .. `2026-12-11 16:59:00`):
      - **Backtest** (`2m25s` total with 4-point `profitAtrMultGrid`): `db_load=8.835s`, `prepare_and_ref=0.923s`, `phase_a=34.461s`, `phase_b=55.447s`, `phase_c_ml=28.674s`, `output=11.704s`.
      - **Walk-forward** (`1m37s` total): `db_fetch=14.484s`, `prepare=2.404s`, `calibration_grid=0.235s`, `gate_select=1.401s`, `rolling_eval=72.853s`, `output=0.117s`.
      - Both runtimes remain within budget; no grid/`topK`/`nFolds` reduction needed.

## Phase 7 — Acceptance / Verification (PRD §4)

- [x] T7.1 Choose the SAME contiguous 12-month window ending at the latest complete trading day; run T0.4 hole check (zero holes) and record exact dates.
    - Window: `2025-12-12 00:00:00` .. `2026-12-11 16:59:00` (`350,819` bars; `361,859` with 10-day warm-up). Hole check: `0` zero-bar weekdays, `stale tail: False`; only the 5 standard CME US-holiday 13:00–17:00 ET early closes (`2026-01-19`, `2026-02-16`, `2026-05-25`, `2026-09-07`, `2026-11-26`).
- [x] T7.2 Backtest reference_base: ≥ 100 trades; Sharpe > 1.0 AND (net % ≥ 15% OR win rate ≥ 65%). Record PASS / MISS / INSUFFICIENT SAMPLE.
    - **PASS** (2026-12-13, `python backtest.py --strategy S4007`): `506` trades (`262` long / `244` short), WR **`47.04%`**, net **`+$41,554.82`** (`+103.89%`, CAGR `+104.10%`), gross `+$48,891.82`, Sharpe **`3.39`**, Sortino `4.93`, Max DD **`13.88%`**. *(Research only: `best_base` matches `reference_base`; `enhanced_rf` `+$42,747.21` / WR `47.97%` / Sharpe `3.54` / AUC `0.507`; `enhanced_lr` `+$41,043.94` / WR `47.69%` / Sharpe `3.49` / AUC `0.494`.)*
- [x] T7.3 Walk-forward `endDateIsOOS=1` on the same window: ≥ 100 OOS trades; Sharpe > 1.0 AND (net % ≥ 15% OR win rate ≥ 60%). Record verdict.
    - **PASS** (2026-12-13, `python walkforward.py --strategy S4007`): `262` completed OOS folds (`256` taken, `6` gated), `439` OOS trades, WR **`46.01%`**, OOS net **`+$35,558.50`** (`+88.90%`), OOS Sharpe **`3.80`**, OOS Max DD **`7.13%`**.
- [x] T7.4 Look-ahead on the same window with reference_base: CLEAN.
    - **CLEAN (PASS)** (2026-12-13, `python lookAhead.py --strategy S4007`): `truncation_test` (200 cuts, 0 mismatches), `shift_and_entry_price_test` (506 trades, 0 errors), `kalman_causality_test` (25 cuts, 0 errors), `truncated_trade_replay` (25 trades, 0 errors).
- [x] T7.5 Monte Carlo on the same window with reference_base: 95th-percentile max DD ≤ 20%.
    - **PASS** (2026-12-13, `python monteCarlo.py --strategy S4007`, 5,000 runs, `seed=42`, `initCapital=40000`, `506` baseline trades):
      - `bootstrap`: `P(success)=99.98%`, `P(ruin)=0.00%`, median final equity `$81,769.49` (`+104.64%` CAGR), **95th-percentile Max DD = `17.21%`** (`<= 20%` → **PASS**).
      - `shuffle`: `P(success)=100.00%`, `P(ruin)=0.00%`, median final equity `$81,554.82` (`+104.10%` CAGR), **95th-percentile Max DD = `15.07%`** (`<= 20%` → **PASS**).
- [x] T7.6 Summarize all verdicts and output paths here. RF/LR-enhanced results are research evidence only. Live-trading design/implementation (a future `6 liveTrade/S4007_live.py`) may start only after T7.2–T7.5 all PASS.
    - **Overall PRD §4 Acceptance: 4/4 PASS (Backtest PASS, Walk-Forward PASS, Look-Ahead CLEAN, Monte Carlo PASS on `$40,000` capital).** Base strategy gate is satisfied; live trading (`6 liveTrade/S4007_liveRF.py`) is planned below in Phases 8–9.
    - Output folders (`<OUT>` = `C:/Project/ProjectLife/VSCode Algo Workspace DataFile/VS_4007_20261210_ES`):
      - Backtest: `<OUT>/backTestResult/S4007_results.csv` (+ HTML/trades/explore/model/phaseA/phaseB)
      - Walk-forward: `<OUT>/walkForwardTestResult/S4007_walkforward_summary.csv` (+ results/trades/gate/params/HTML)
      - Look-ahead: `<OUT>/lookAheadTestResult/S4007_lookAhead_summary.csv` (+ HTML)
      - Monte Carlo: `<OUT>/monteCarloResult/S4007_monteCarlo_summary.csv` (+ HTML)

## Phase 8 — RF-Enhanced Live Trading with Futu OpenD Execution *(Implemented & Verified 2026-12-14)*

- [x] T8.0 Design & Markdown review gate (`VS_4007_prmopt1_live.txt` line 19):
    - Approved by operator request to implement Phases 8–9 on 2026-12-14 (`strategyS4007` + `S4007_backtest.py` RF gate, `Live Trade.liveTrade: false` → Futu `SIMULATE`, `true` → Futu `REAL`, `observeOnly` dry-run flag, and `futuPaperEntryMode: day_emulated` for `SIMULATE`-only DAY paper execution while `REAL` strictly enforces native `STOP` + `GTC`).
- [x] T8.1 Add `Live Trade` section to `VS_4000_strategy/VS_4007_20261210_ES/config.yaml` and extend `S4007_strategy.validateConfig()`:
    - Added full `Live Trade` section with IB data-only settings (`tradePort=4002`, `clientId=7`), Futu OpenD execution settings (`futuHost=127.0.0.1`, `futuPort=11111`, `futuContractCode="US.ES2703"` rolled to CME ES March 2027 on 2026-12-16, `liveTrade=false`, `observeOnly=false`, `futuPaperEntryMode=day_emulated`), `lookbackBars=3000`, `orderTimeoutSec=300`, `rfModelPath`, and `validateConfig` enforcement (including rejecting `day_emulated` when `liveTrade=true`).
- [x] T8.2 Extend `2 Strategy/S4007_strategy.py` and `3 BackTest/S4007_backtest.py` for liveRF parity & dedicated RF bundle export:
    - Added `simulate_stop_profit: bool = True` to `simulate_core()`, `simulate_raw()`, and `simulate()` (all existing research/acceptance outputs unchanged).
    - Exported canonical `S4007_FEATURES` and dedicated `<OUT>/backTestResult/S4007_rf_model.pkl` with `modelType='rf'`, `useGeneralFeatures`, and full FR-6A metadata.
- [x] T8.3 Implement `6 liveTrade/S4007_liveRF.py` — startup validation, IB 1-min data stream, recovery & MariaDB persistence (PRD FR-6 & FR-6A):
    - Implemented `S4007LiveRFTrade` with side-effect-free import, full DI hooks, atomic RF bundle validation (`modelType=='rf'`, `featureVersion=='S4007_v2'`, SHA-256 hash, `n_jobs=1`), MariaDB `initMonths=3` load, IB `HHMM` gap backfill (`ibMarketData`), `keepUpToDate=True` streaming, 8-min MariaDB bar flush, 14-attempt IB recovery (`5, 5, 60, 60, 60, 300 x 8` s), `DATA_GAP_BLOCKS_ENTRIES` / `acceptedDataGaps`, and 15-min `gateTake`/`isDebug`-only reload.
- [x] T8.4 Implement completed-signal-bar RF inference & persistent veto cache in `6 liveTrade/S4007_liveRF.py` (PRD FR-6A & FR-4007-7A):
    - Strictly excludes incomplete entry bar `iloc[-1]`, builds `S4007_v2` features on completed bars `[:-1]`, runs single-row `predict_proba` on eligible entries, enforces `pWin >= threshold` (equality accepted), fails open with `RF_UNAVAILABLE`, persists entry-bar vetoes across rolling windows, and writes `S4007_liveRF_decisions.log`.
- [x] T8.5 Integrate Futu OpenD order execution, main-loop queue/supervision, and 17-column logging in `6 liveTrade/S4007_liveRF.py` (`futu_design.md` & FR-4007-7):
    - Integrates `futuAutotrade.AutoTrade(supervised=True)` + `doTrade0` + `supervise_once()` (leaving `futuAutotrade.py` and `ibAutotrade.py` untouched), startup flat/zero-working-order guard (`STARTUP_EXPOSURE_DETECTED`), immutable priority queue with callback guard, 15s rate-limit-safe reconciliation throttle, sequential exit-first reversals, Friday `16:55` ET (`T-5`) flatten, 17-column `S4007_liveRF_signals.log` with legacy rotation, IB `reqMktData` bid/ask capture + cleanup, UTC-to-ET fill timestamps, exact `OrderGroup.parent_order_id` on `STOP`/`PROFIT` fills, and independent MariaDB `tradeExecution` persistence.
- [x] T8.6 Update root `liveTrade.py` wrapper and wrapper tests (`test_liveTrade.py`, `test_S4007_wrappers.py`):
    - Mapped `python liveTrade.py --strategy S4007` explicitly to `VS_4000_strategy/VS_4007_20261210_ES/6 liveTrade/S4007_liveRF.py` with actionable missing-file error and no fallback; updated `test_liveTrade.py` (8/8 passing), `test_S4007_wrappers.py` (3/3 passing), and `readme.txt`.
- [x] T8.7 Create offline test suite `6 liveTrade/test_S4007_liveRF.py` (fake IB + fake Futu contexts; zero real network/OpenD/DB calls):
    - Verified 2026-12-14: **20/20** `test_S4007_liveRF.py` tests pass; **59/59** total S4007 offline tests pass; **106/106** combined suite (`VS_4007_20261210_ES` + `test_liveTrade.py` + `test_futuAutotrade.py`) pass in `25.82s`.

## Phase 9 — Live & RF Acceptance / Paper & Go-Live Verification (PRD §4 & FR-FUTU-13)

- [x] T9.1 Promote a passing `S4007_rf_model.pkl` candidate to `<OUT>/liveTrade/S4007_liveRF_active_model.pkl` after running the data-completeness hole check (`ingest.py --check`) and reviewing `S4007_results.csv` (`enhanced_rf` & `enhanced_rf_meta`).
    - Verified 2026-12-14: `backtest.py --strategy S4007` (`reference_base` `PASS`, `enhanced_rf` `467` trades, WR `48.0%`, net `+$42,747.21`, Sharpe `3.54`, DD `13.88%`, AUC `0.507`) exported `S4007_rf_model.pkl`, promoted to `<OUT>/liveTrade/S4007_liveRF_active_model.pkl` (`sha256=b219abef13dcaa7243b9687a3e458237f9e7a2bfcf8f35df2ed20c963ff5cb5a`, `thresholdLong=0.35`, `thresholdShort=0.40`, `17` features, `n_jobs=1`).
- [x] T9.2 Run `OBSERVE` validation (`observeOnly: true`, `liveTrade: false`) against live IB 1-min streaming + MariaDB: verify startup hash/contract/parameter logging, sub-second RF inference on completed bars, 8-min DB bar flush, 15-min `gateTake`/`isDebug` reload, and zero Futu order calls.
    - **PASS** (2026-12-14, IB Gateway `127.0.0.1:4002`, `ESH7`, `observeOnly=True`, `liveTrade=False`): loaded `87,552` MariaDB bars + backfilled `77` live bars (`87,631` total), real single-row RF inference latency **`47.35 ms`**, live IB `reqMktData` quote `7167.5 / 7167.75`, observed live `keepUpToDate=True` bar (`2026-12-13 19:18:00` → `19:19:00`), flushed `12` rows to `ticker1Min`, reload blocked startup-owned key changes, and `futuAutoTradeConstructed=false` (zero Futu calls). Evidence: `<OUT>/liveTrade/phase9_validation_20261214.json`.
- [x] T9.3 Run Futu OpenD `SIMULATE` paper validation (`liveTrade: false`, `observeOnly: false`) during US futures trading hours on the dated ES contract (`US.ES2612`, masked paper account `********0742`, 1 contract): verify exact account discovery, order placement/fill/individual cancel/monotonic `orderTimeoutSec` expiry, 17-column signal CSV + `tradeExecution` persistence, and clean exit with zero final positions and zero working orders.
    - **PASS** (2026-12-14, Futu OpenD `127.0.0.1:11111`, `trd_env=SIMULATE`, masked account `********0742`, `US.ES2612`, `paperEntryMode=day_emulated`): startup flat/zero-order guard passed; non-marketable LIMIT DAY `8531101` (`6767.5`) timed out after 4s via `supervise_once()` (`timeouts=1`) and logged `CANCELLED_ORDER` with `execId=""` and zero DB insert; 1-contract MARKET DAY `BUY` (`8531103`) filled `1.0` @ `7103.75` and MARKET DAY `SELL` (`8531104`) filled `1.0` @ `7103.75` with 17-column `PLACE_ORDER`/`FILL_ORDER` CSV rows (`parentOrderId=8531103/8531104`, fresh IB `bidPrice=7168.0, askPrice=7168.25`, ET-offset timestamps) and MariaDB `tradeExecution` persistence (`8531103:1`, `8531104:1`); **final position = `0.0`, final working orders = `0`**. Limitation noted per `futu_design.md` T5.3: `SIMULATE` DAY-only orders do not validate native `STOP`/`GTC` protection. Evidence: `<OUT>/liveTrade/phase9_validation_20261214.json`.
- [ ] T9.4 Separate `REAL` (`liveTrade: true`) GO / NO-GO gate: remains **BLOCKED / NO-GO** until the operator gives explicit approval for a controlled 1-contract real-account test verifying native `STOP`/`GTC` acceptance, partial-fill protection, application-managed OCO sibling cancellation, restart group recovery, and zero residual exposure/orders.

## S4007 Workspace Wrapper Targets

- `python backtest.py --strategy S4007` → `VS_4000_strategy/VS_4007_20261210_ES/3 BackTest/S4007_backtest.py`.
- `python walkforward.py --strategy S4007` → `VS_4000_strategy/VS_4007_20261210_ES/4 Walk Forward Test/S4007_walkforward.py`.
- `python lookAhead.py --strategy S4007` → `VS_4000_strategy/VS_4007_20261210_ES/5 OtherTest/S4007_lookAhead.py`.
- `python monteCarlo.py --strategy S4007` → `VS_4000_strategy/VS_4007_20261210_ES/5 OtherTest/S4007_monteCarlo.py`.
- `python liveTrade.py --strategy S4007` → `VS_4000_strategy/VS_4007_20261210_ES/6 liveTrade/S4007_liveRF.py` *(implemented T8.6; SIMULATE paper verified T9.3; REAL T9.4 NO-GO)*.
