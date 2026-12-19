# Design — S4007 ES Futures 1-Minute Kalman-RSI Strategy

This document contains S4007-specific design, including S4007's MariaDB historical data contract, Interactive Brokers (IB) live 1-minute market-data stream/backfill/quote contract, and Futu OpenD `futuAutotrade.doTrade0` order-execution contract. Generic multi-strategy framework, backtest, walk-forward, other-test, live-trading, configuration and acceptance requirements are defined in `PRD.md`, and shared Futu adapter specifications are in `futu_design.md`. Source requirements: `VS_0001_docs/prompt/VS_4007/VS_4007_prompt1.txt` and `VS_0001_docs/prompt/VS_4007/VS_4007_prmopt1_live.txt`.

Status:
- **Phases 0–7 (Strategy, Backtest, Walk-Forward, Look-Ahead, Monte Carlo):** Implemented and verified (`S4007_strategy.py`, `S4007_backtest.py`, `S4007_walkforward.py`, `S4007_lookAhead.py`, `S4007_monteCarlo.py`; 39/39 S4007 offline unit tests passing; 12-month MariaDB `2025-12-12..2026-12-11` Backtest, Walk-Forward, Look-Ahead, and Monte Carlo all PRD §4 `PASS`).
- **Phases 8–9 (`6 liveTrade/S4007_liveRF.py`, Futu OpenD order execution + mandatory RF gate):** Implemented & verified through `T9.3` (20 offline `test_S4007_liveRF.py` tests / 59 total S4007 offline tests passing; `T9.1` RF bundle promoted; `T9.2` IB `OBSERVE` `PASS` with `47.35 ms` RF inference; `T9.3` Futu OpenD `SIMULATE` paper lifecycle `PASS` on `US.ES2612` / `********0742` with zero final exposure/working orders). **`T9.4` (`REAL` / `liveTrade: true`) remains NO-GO / BLOCKED pending separate explicit real-money test approval**.

## FR-4007-0 Requirement Interpretation and Resolved Ambiguities

The source prompt contains a few ambiguities. They are resolved as follows. A1, A2, A6 and the Friday week-close flatten (FR-4007-2.7) were confirmed by the operator on 2026-12-12; the others remain revisable.

| # | Prompt text | Resolution |
| --- | --- | --- |
| A1 | Mode files named `S4003_backtest.py`, `S4003_walkforward.py`, `S4003_lookAhead.py`, `S4003_monteCarlo.py` inside the 4007 folder | Treated as copy/paste typos. PRD FR-2/3/4/5 require `S4XXX_*` names, so S4007 uses `S4007_backtest.py`, `S4007_walkforward.py`, `S4007_lookAhead.py`, `S4007_monteCarlo.py`. No S4003 file is touched. |
| A2 | Folder `VS_4007_20261210_ES` (7-digit date in prompt) | Operator-confirmed typo. Folder is `VS_4007_20261210_ES`, matching the PRD FR-2 pattern `VS_4XXX_<YYYYMMDD>_<SYMBOL>`. |
| A3 | "Database IBDb, user ibUser1, table ticker1min" | The existing schema is `IBTradingDb` with user `ibUser1` (`VS_0007_dbAndFile/mariaDB/sql/createIBDbUser.sql`) and table `ticker1Min`. Credentials come only from `VS_0002_config/.env` (PRD FR-7); `ticker='ES'`. |
| A4 | Exit-logic bullet "try" (empty) | Implemented alongside `E1` and `E2` as two additional exit families under `exitMode`: `E0` (hold up to `nBars <= 60` with ATR stop / optional profit-take / reversal) and `E3` (buffered Kalman-RSI peak-ratchet trail using `exitRsiBuffer` so 1-tick 1-minute retracements do not prematurely choke trend winners). |
| A5 | "perform random forest or logistic regression ... assume constant annual net profit % is 3%" | Interpreted as the Sharpe risk-free rate: `riskFreeAnnual=0.03`. Both RF and LR gates are implemented as research enhancers in the backtest; the better one by the ranking rule is saved to `S4007_model.pkl`. |
| A6 | Trading hour "Monday 18:00 to Friday 17:00" | CME Globex opens Sunday 18:00 ET. Per the operator text, new entries are allowed only from Monday 18:00 ET (`weekOpenDay/weekOpenTime`) to Friday 17:00 ET; Sunday-evening and Monday-day bars are warm-up only by default. Daily 17:00–18:00 ET maintenance break has no bars. See FR-4007-2.7. |
| A7 | "atr15 ATR close price last 15 periods exclude current bar" | `atr15 = ATR(15)` evaluated on the completed signal bar *t* so the entry bar *t+1*'s own range never contributes. See FR-4007-2.1. |
| A8 | "Initial Capital USD40000" | `initCapital=40000.0` in every section. |
| A9 | `VS_4007_prmopt1_live.txt`: "core logic live trade program base on `S4003_strategy.py`, add on random forest enhancement, similar to back test logic" | Treated as a copy/paste typo matching A1: core strategy indicators, signals, and simulation use **`strategyS4007` in `2 Strategy/S4007_strategy.py`** plus the **`3 BackTest/S4007_backtest.py` Random Forest gate** (`S4007_v2` 17 features), while the live streaming, reconnect, immutable order-queue, and RF-veto architecture follows `S4003_live.py` / `S4003_liveRF.py`. No `S4003_*` file is imported or modified. |
| A10 | `VS_4007_prmopt1_live.txt`: "except place order loadStrategyConfig ... place order to Futu ... `liveTrade=true`, live account, `liveTrade=false`, paper account" | Market data (1-min bars, gap backfill, MariaDB flush, logging-time `reqMktData` quote snapshots) still comes from MariaDB + IB TWS/Gateway because Futu OpenD has no paid US futures quote card (`futu_design.md` FR-FUTU-4/5). Order placement uses `VS_0008_liveTrade/futu/futuAutotrade.py` (`AutoTrade(supervised=True)` + `doTrade0` + `supervise_once()`) instead of `ibAutotrade.py`. Under a single OpenD login (`127.0.0.1:11111`), **`Live Trade.liveTrade: false` selects Futu `trd_env="SIMULATE"` (paper account)** and **`Live Trade.liveTrade: true` selects Futu `trd_env="REAL"` (live account, `enable_real_trading=True`)**. An auxiliary `observeOnly: true/false` flag supports zero-order `OBSERVE` dry-runs without altering `liveTrade`'s paper-vs-live meaning. And per PRD FR-6A, `loadStrategyConfig()` provides only static account/instrument defaults while the promoted RF bundle (`Live Trade.rfModelPath`) owns all model-selected `strategyS4007` engine parameters and RF thresholds. |
| A11 | Futu paper (`SIMULATE`) order capability vs. native stop/GTC preflight (`futu_design.md` #7, `futuAutotrade.py` `DEFAULT_CAPABILITIES`) & dated contract | Futu requires an explicit dated contract code (`Live Trade.futuContractCode`, currently `US.ES2703` for CME ES March 2027 / IB `ESH7`, rolled from `US.ES2612`). In `REAL` (`liveTrade: true`), `futuAutotrade.doTrade0` requires native `STOP`/`STOP_LIMIT` + `GTC` protective children (fail-closed preflight). In `SIMULATE` (`liveTrade: false`), Futu paper accounts officially support only `MARKET`/`NORMAL` (limit) `DAY` orders (no native `STOP` or `GTC`), so `futuAutotrade._start_entry()` rejects `SIMULATE` entries unless an explicit `SIMULATE`-only paper execution policy is selected (see FR-4007-7 item 6 for the paper vs. real execution rule and operator confirmation check). |

## FR-4007-1 Strategy Identity, Data Sources, Brokers, and File Layout

- Strategy ID: `S4007`.
- Strategy folder: `VS_4000_strategy/VS_4007_20261210_ES`.
- Instrument: CME ES futures; `symbolName=ES` (IB data stream, continuous front-month `ESH7` / March 2027), `tickerType=FU`, `futureExchange=CME`, `timeFrame=1min`, `tableName=ticker1Min`; Futu dated execution contract configured via `Live Trade.futuContractCode` (`US.ES2703`, CME ES March 2027).
- Data sources and split live data/broker architecture:
    - **Offline modes (`Backtest`, `Walk-Forward`, `Look-Ahead`, `Monte Carlo`) & live startup history:** MariaDB `IBTradingDb.ticker1Min` (naive `America/New_York` bar-OPEN `datetime1` timestamps populated via `python ingest.py --source 6003` and hole-checked via `python ingest.py --source 6003 --check`; see `VS_0001_docs/VS_6003_design.md`).
    - **Current live market-data feed & logging-time quote source (`6 liveTrade/S4007_liveRF.py`):** Interactive Brokers (IB) TWS / IB Gateway via `ib_insync` and `VS_0006_dataFunc/VS_6000_DataSource/ibMarketData.py` (used strictly for 1-minute gap backfill, `keepUpToDate=True` bar streaming, and logging-time `reqMktData` bid/ask snapshots — never for IB order submission).
    - **Current order-execution broker (`6 liveTrade/S4007_liveRF.py`):** Futu OpenD via `VS_0008_liveTrade/futu/futuAutotrade.py` (`AutoTrade(supervised=True)` + `doTrade0` + `supervise_once()`). Both IB data-feed and Futu execution dependencies remain constructor-injectable in `S4007LiveRFTrade`.
    - **S4007 mapping onto PRD FR-6 `OBSERVE` / `PAPER` / `LIVE` postures:**
        - **`OBSERVE`:** `Live Trade.observeOnly: true` (streams MariaDB + IB bars and logs RF decisions with zero Futu OpenD order calls or `tradeExecution` writes).
        - **`PAPER`:** `Live Trade.observeOnly: false` and `Live Trade.liveTrade: false` (routes orders to Futu OpenD `trd_env="SIMULATE"` paper futures account).
        - **`LIVE`:** `Live Trade.observeOnly: false` and `Live Trade.liveTrade: true` (routes orders to Futu OpenD `trd_env="REAL"` real-money futures account with `enable_real_trading=True`; currently `NO-GO` pending T9.4 sign-off).
- Strategy class: `strategyS4007` in `2 Strategy/S4007_strategy.py` (only strategy class in the file, PRD FR-2; `IndicatorCache` is an internal array-cache helper).
- Mode programs & files:
    - `1 Prelimary Test/`: temporary/experimental scripts and `S4007_research_log.md`; runtime programs must never import from it.
    - `2 Strategy/S4007_strategy.py`: indicators, signals, trade engine (`simulate_stop_profit=True` default for research; `simulate_stop_profit=False` for live broker-authoritative exits), statistics, MariaDB loader helpers, `loadStrategyConfig()`, `validateConfig()`.
    - `3 BackTest/S4007_backtest.py`: two-phase parameter search + RF/LR gate; sole offline trainer/producer of `S4007_rf_model.pkl` for `S4007_liveRF.py` (FR-4007-3, FR-4007-7A).
    - `4 Walk Forward Test/S4007_walkforward.py`: rolling IIS/OOS + daily `endDateIsOOS=0` `gateTake` producer (FR-4007-4).
    - `5 OtherTest/S4007_lookAhead.py`, `5 OtherTest/S4007_monteCarlo.py` (FR-4007-5).
    - `6 liveTrade/S4007_liveRF.py` *(implemented T8.3–T8.5; paper-verified T9.2–T9.3; REAL T9.4 NO-GO)*: mandatory RF-enhanced live trader streaming 1-min ES bars from MariaDB + IB and routing orders exclusively to Futu OpenD via `VS_0008_liveTrade/futu/futuAutotrade.py` (no separate non-RF `S4007_live.py`).
    - `6 liveTrade/test_S4007_liveRF.py` *(implemented T8.7; 20/20 passing)*: offline unit/integration test suite using fake IB + fake Futu `AutoTrade` contexts (never connects to OpenD, IB, or MariaDB).
    - `config.yaml`: sections `Strategy`, `Backtest Test`, `WalkForward Test`, `LookAhead Test`, `MonteCarlo Test`, and `Live Trade` (FR-4007-6).
    - `readme.txt`: strategy description (AGENTS.md convention).
- Output root: `C:/Project/ProjectLife/VSCode Algo Workspace DataFile/VS_4007_20261210_ES`.
    - Backtest: `backTestResult`.
    - Walk-forward: `walkForwardTestResult`.
    - Look-ahead: `lookAheadTestResult`.
    - Monte Carlo: `monteCarloResult`.
    - Live *(implemented T8.3–T8.5)*: `liveTrade` (`S4007_liveRF_decisions.log`, `S4007_liveRF_signals.log`, `S4007_liveRF_debug.log`, `S4007_liveRF_doTrade0_debug.log`, `FutuTradeEvents.jsonl`, `futu_order_groups.json`, plus operator-promoted `S4007_liveRF_active_model.pkl` and `phase9_validation_20261214.json`).
- Allowed file-system scope: only `C:/Project/ProjectLife/VSCode Algo Workspace` and `C:/Project/ProjectLife/VSCode Algo Workspace DataFile`.
- Root wrappers: `backtest.py`, `walkforward.py`, `lookAhead.py`, `monteCarlo.py` auto-discover `VS_4007_*`. `python liveTrade.py --strategy S4007` explicitly dispatches to `VS_4000_strategy/VS_4007_20261210_ES/6 liveTrade/S4007_liveRF.py` with an actionable missing-file error and no fallback (`T8.6`).

## FR-4007-2 Strategy Logic

All indicators are causal: a value at bar *t* uses only bars `<= t`. Signals are computed on the completed bar *t*; orders fill at bar *t+1*.

### 2.1 Indicator definitions

| Name | Definition | Parameters (config `Strategy`) |
| --- | --- | --- |
| `kf_close` | Causal 1-D Kalman filter (local-level model) on Close. State `x`, variance `P`. Predict: `P = P + Q`. Update: `K = P/(P+R)`, `x = x + K*(close - x)`, `P = (1-K)*P`. Init `x0=close[0]`, `P0=1.0`. Forward pass only — no RTS smoother (smoother is look-ahead). | `kfQ` (process noise), `kfR` (measurement noise) |
| `krsi` | Kalman RSI = Wilder RSI of `kf_close` over `krsiPeriod` bars. | `krsiPeriod` |
| `krsi_sig` | Optional EMA of `krsi` over `krsiSignalPeriod` (signal line); `0` disables. | `krsiSignalPeriod` |
| `rsi14` | Wilder RSI(14) of Close (used by exit family E1). | fixed 14 (`exitRsiPeriod`) |
| `macd`, `macd_sig`, `macd_hist` | EMA(fast) − EMA(slow) of Close; signal = EMA(signal) of macd; hist = macd − signal. | `macdFast`, `macdSlow`, `macdSignal` |
| `lr_slope` | Least-squares linear-regression slope of Close over `lrPeriod` bars ending at *t*, in points/bar. | `lrPeriod`, `lrMinSlope`, `lrMinSlopeAtr` |
| `atr15` | Wilder ATR(15) (true range uses previous close). For an entry at bar *t+1* from signal bar *t*, `atr15 = ATR15[t]`, i.e. the entry bar's own range is excluded. | `atrPeriod=15`, `atrMode=wilder` |
| `atr_sma` | Causal rolling mean of `atr15` over `volSmaPeriod` bars (`min_periods=min(volSmaPeriod, 50)`), paired with upper/lower ATR bounds and Kalman distance extension cap (`\|Close - kf_close\| <= maxKfDistAtr * atr15`). | `minAtr`, `maxAtr`, `maxKfDistAtr`, `volSmaPeriod`, `volRatioMin` |

Wilder RSI/ATR need warm-up for bit-stable values; the engine treats the first `warmupBars` (default 500) as non-tradeable and every truncated/windowed run must include at least `lookbackBars >= 1000` rows of history (FR-4007-4, FR-4007-5).

### 2.2 Entry signal families and volatility regime filter

The Kalman RSI is always the primary trigger. Each family is a pure function of indicator columns at bar *t*; `buy00[t]` / `short00[t]` are raw signals, `buySig[t+1] = buy00[t]`, `shortSig[t+1] = short00[t]`.

| `entryMode` / `krsiTrigger` | BUY condition at bar t | SHORT condition at bar t |
| --- | --- | --- |
| `K1` Kalman RSI level cross (mean-reversion) | `krsi` crosses above `krsiLow` (`krsi[t-1] < krsiLow <= krsi[t]`) | `krsi` crosses below `krsiHigh` |
| `K2` Kalman RSI midline cross | `krsi` crosses above 50 | `krsi` crosses below 50 |
| `K3` Kalman RSI signal-line cross | `krsi` crosses above `krsi_sig` and `krsi < krsiMidCap` | `krsi` crosses below `krsi_sig` and `krsi > 100 - krsiMidCap` |
| `K4` Kalman RSI momentum breakout | `krsi` crosses above `krsiHigh` (`krsi[t-1] < krsiHigh <= krsi[t]`) | `krsi` crosses below `krsiLow` (`krsi[t-1] > krsiLow >= krsi[t]`) |
| `KM` trigger (`krsiTrigger`) AND MACD confirm | trigger AND `macd_hist > 0` | trigger AND `macd_hist < 0` |
| `KL` trigger AND regression-slope confirm | trigger AND `lr_slope > max(lrMinSlope, lrMinSlopeAtr * atr15)` | trigger AND `lr_slope < -max(lrMinSlope, lrMinSlopeAtr * atr15)` |
| `KML` trigger AND MACD AND slope | all three long confirms | all three short confirms |

**Causal volatility-expansion & tail-extension regime filter** (applied to all entry modes when `> 0`):
- `atr15[t] >= minAtr`: prevents over-trading during low-range overnight chop where 1-minute `ATR15` (~0.7–1.5 ES points) cannot overcome the `$14.50` (0.29-point) round-trip commission.
- `atr15[t] <= maxAtr` (when `maxAtr > 0`): filters extreme macro/flash-spike bars (e.g. >6 ES pts) where a `2.0 * atr15` stop risks excessive single-trade drawdown on `$40,000` capital.
- `|Close[t] - kf_close[t]| <= maxKfDistAtr * atr15[t]` (when `maxKfDistAtr > 0`): avoids chasing over-extended spike bars far away from the causal Kalman state.
- `atr15[t] > volRatioMin * SMA(atr15, volSmaPeriod)[t]`: confirms active intraday volatility expansion.

Session filter (2.7) is applied to raw signals: a signal is valid only if the ENTRY bar *t+1* is inside the entry window. If both BUY and SHORT are true on the same bar (guarded), both are discarded.

Research parameter grids (backtest Phase A, all in config):
- `entryModeGrid`: `[K1, K4, KM, KL, KML]`, `krsiTriggerGrid`: `[K1, K4]` (`K2`, `K3` also supported).
- `krsiPeriodGrid`: `[14, 21, 28]`; `kfQGrid`: `[0.02, 0.05]`; `kfRGrid`: `[1.0]`.
- `krsiLowGrid`: `[30, 35]`, `krsiHighGrid` symmetric `100 - krsiLow` (`70, 65`).
- `macdGrid`: `[[12,26,9], [24,52,18], [36,78,27]]`; `lrPeriodGrid`: `[20, 30, 60]`; `minAtrGrid`: `[2.0, 2.5]`.

### 2.3 Exit logic (SELL / COVER)

Exits are evaluated on completed bar *t* and fill at bar *t+1* Open. Priority inside one bar: stop-loss → profit-take (intrabar, FR-4007-2.4/2.5) → max-hold `n` → RSI-trail exit → reversal.

Let `F` be the entry (fill) bar and `S = F-1` the signal bar.

1. **Max-hold `nBars`** (mandatory): if the position is still open at bar `S + nBars`, emit SELL/COVER on that bar, filling at the next bar's Open, so the holding period never exceeds `nBars <= 60`. Grid `nBarsGrid: [30, 40, 50, 60]`; config validation rejects any value > 60.
2. **RSI trail exit `exitMode`**:
    - `E0` (hold to n-bar / stop / optional profit-take / reversal): disables early oscillator clipping so momentum breakouts can run up to `nBars <= 60`.
    - `E1` (standard RSI, `rsi14`, zero buffer): `ref = rsi14[S]`. Starting at bar `S + xBars` and on every bar after, let `cur = rsi14[t]`:
        - Long: if `cur <= ref` → SELL; else `ref = cur`.
        - Short: if `cur >= ref` → COVER; else `ref = cur`.
    - `E2` (Kalman RSI, zero buffer): identical rule with `osc = krsi`.
    - `E3` (buffered Kalman-RSI peak ratchet, `exitRsiBuffer`): `ref = krsi[S]`. Starting at bar `S + xBars`:
        - Long: if `cur > ref` update `ref = cur`; else if `cur <= ref - exitRsiBuffer` → SELL.
        - Short: if `cur < ref` update `ref = cur`; else if `cur >= ref + exitRsiBuffer` → COVER.
    - Grid `xBarsGrid: [8, 12, 16]`, `exitModeGrid: [E0, E1, E2, E3]`, `exitRsiBufferGrid: [8.0, 12.0]`.
3. **Fill**: SELL/COVER generated at bar *t* fills at Open[t+1].

### 2.4 Stop-loss

- `stopAtrMult ∈ {1.5, 2.0}` (`stopAtrMultGrid`).
- Long: `stop = entryPrice − stopAtrMult × atr15`; short: `stop = entryPrice + stopAtrMult × atr15`.
- Same-bar stop is allowed: on the entry bar F, if `Low[F] <= stop` (long) / `High[F] >= stop` (short) the trade exits at the stop on bar F.
- Fill: long `exit = min(stop, Open[t])` when the bar gaps through the stop (Open below stop), otherwise `stop`; short mirror.

### 2.5 Profit-take (optional)

- `profitAtrMult ∈ {null, 2.5, 3.0, 3.5}` (`profitAtrMultGrid`); every non-null value must be `< 4`. `null` disables profit-take.
- Long: `target = entryPrice + profitAtrMult × atr15`; short: `target = entryPrice − profitAtrMult × atr15`.
- Fill: `max(target, Open[t])` for long gap-through, mirror for short.
- If both stop and target are touched in the same bar, the stop is assumed first (conservative, deterministic). Allowed also on the entry bar.

### 2.6 Entry price, position, trading rules and solvency-safe Sharpe

- Entry price = Open of bar *t+1* (`entryPriceMode=market`).
- `positionSize=1` contract; no pyramiding, no partial exits; every SELL/COVER closes the whole position.
- Same-direction signal while in position: ignored.
- Opposite signal while in position (reversal): closes old position (`reason=REVERSAL`) and opens new position at Open[t+1] (two trade records).
- No same-bar re-entry after an intrabar stop/profit.
- P&L per PRD FR-3: one `commissionPerTrade` per round trip (`commissionType=1`), deducted at exit.
- **Solvency-safe Sharpe / Sortino**: when bar-level equity `E_t > 0` everywhere (every solvent run), `sharpe_from_equity` uses exact PRD §4 simple per-bar returns `(E_t - E_{t-1}) / E_{t-1}` with `riskFreeAnnual=0.03`. If an insolvent candidate ever drops to `E_t <= 0`, per-bar P&L changes are normalized by initial capital `E_0` so post-ruin losses cannot divide by negative equity and invert into spurious positive returns.

### 2.7 Session calendar

- All timestamps are ET-naive bar OPEN times (`datetime1` in MariaDB `IBTradingDb.ticker1Min`; see `VS_0001_docs/VS_6003_design.md` FR-6003-2 and PRD FR-6).
- Entry window (applies to ENTRY bar *t+1*): `weekOpenDay=Mon` `weekOpenTime=18:00` through `weekCloseDay=Fri` `weekCloseTime=17:00`. Saturday/Sunday entries are never allowed.
- `flattenAtWeekClose` (default `true`): open positions close at the Close of the last bar strictly before the weekly close (`minute_of_week == close_mow - 1`, causal from the bar's own timestamp without peeking at `index[t+1]`, `reason=WEEK_CLOSE`), simulated in backtest and walk-forward.

### 2.8 Strategy class contract

`strategyS4007` in `2 Strategy/S4007_strategy.py`:
- `__init__(symbolName, startDate, endDate, timeFrame, positionSize, **params)` and `applyStrategyConfig(cfg)`.
- `prepare(df) -> DataFrame`: computes indicators, `buy00/short00`, `buySig/shortSig`, `weekLast` using `IndicatorCache`.
- `simulate(sig, **overrides) -> (trades, equity)` and `simulate_raw(...)`.
- `signals(sig, trades) -> DataFrame` (`BUY/SELL/SHORT/COVER/HOLD`).
- `computeStats(trades, equity) -> dict`, `snapshotParams()/restoreParams()`, `loadConfig()`, `loadStrategyConfig()`, `validateConfig()`, `load_data_from_db()`, `get_db_range()`.

## FR-4007-3 Backtesting (`3 BackTest/S4007_backtest.py`)

### 3.1 Baseline (acceptance)

`reference_base` = `strategyS4007` with `Strategy`-section parameters, no ML gate. Validated cross-year defaults (selected for PRD §4 Monte Carlo 95th-pct drawdown `<= 20%` and cross-period stability across `2025-H2` and `2025-12..2026-12`):
- `entryMode=KML`, `krsiTrigger=K4`, `krsiPeriod=21`, `kfQ=0.05`, `kfR=1.0`, `krsiLow=35`, `krsiHigh=65`, MACD `(24, 52, 18)`, `lrPeriod=30`, `lrMinSlopeAtr=0.03`, `minAtr=2.5`, `maxAtr=6.0`, `maxKfDistAtr=2.0`, `volSmaPeriod=200`, `volRatioMin=1.10`, `exitMode=E0`, `xBars=12`, `nBars=60`, `stopAtrMult=2.0`, `profitAtrMult=3.5`.

### 3.2 Search phases and ML gate

1. **Load & prepare**: load `[startDate, endDate]` (empty = DB min/max) plus `warmupDays`; build `IndicatorCache` once.
2. **Phase A — entry search**: grid over entry parameters with exit fixed to `Strategy` values; keep `topK`.
3. **Phase B — exit/risk search**: expand `topK` Phase-A configs over `exitModeGrid × exitRsiBufferGrid × xBarsGrid × nBarsGrid × stopAtrMultGrid × profitAtrMultGrid`.
4. **Phase C — ML gate** (`mlModels: [rf, lr]`, research only):
    - 17 causal signal-bar features (`FEATURE_VERSION = 'S4007_v2'`): `krsi`, `dkrsi_1`, `dkrsi_3`, `rsi14`, `macd_hist`, `macd_hist_atr`, `lr_slope`, `lr_slope_atr`, `atr15_pct`, `atr_vol_ratio`, `kf_dist_atr`, `bar_range_atr`, `body_atr`, `tod_sin`, `tod_cos`, `dow_sin`, `dow_cos` (plus optional `F6006` general features when `useGeneralFeatures=true`).
    - Purged expanding walk-forward (`nFolds=5`, `purge_gap = max(exit_bar - entry_bar) + 10`, `minTrain=30`) for both `RandomForestClassifier` and `StandardScaler + LogisticRegression`.
    - `gate_search_fast`: sweeps `0.0` (no veto) plus shared `0.30..0.70` (step `0.025`) and directional `0.30..0.75` (step `0.05`) thresholds against `targetSharpeIncrease` (`+15%`) and `targetMinTradesRatio` (`>= 50%` of reference trades).
5. **Deterministic ranking** (`rank_key`): qualified (`trades >= minTrades`) first → solvent/profitable (`net > 0` and `max_dd < 100%`) → Sharpe → net profit → win rate → fewer rejected trades. Parallel (`nJobs`) and sequential (`nJobs=1`) evaluations are identical.

### 3.3 Outputs and verified 2026 backtest benchmark

Written to `C:/Project/ProjectLife/VSCode Algo Workspace DataFile/VS_4007_20261210_ES/backTestResult`:
- `S4007_results.csv`, `S4007_model.pkl` (overall winning ML model across `mlModels`), **`S4007_rf_model.pkl`** *(Phase 8 T8.2 addition: dedicated Random Forest candidate bundle always saved whenever `'rf'` is evaluated so `S4007_liveRF.py` promotion never accidentally receives an `'lr'` bundle)*, `S4007_feature_importance.csv`, `S4007_search_phaseA.csv`, `S4007_search_phaseB.csv`, `S4007_<ts>.html`, `S4007_<ts>_trades.csv`, `S4007_<ts>_explore.csv`.
- Verified 12-month acceptance run (`2025-12-12 00:00:00` .. `2026-12-11 16:59:00`, `350,819` bars, `313` trading days, `$40,000` capital, `$14.50` round-trip commission):
    - `reference_base` (**PRD §4 PASS**): `506` trades (`262` long / `244` short), win rate **`47.04%`**, net profit **`+$41,554.82`** (`+103.89%`, CAGR `+104.10%`), gross `+$48,891.82`, Sharpe **`3.39`**, Sortino `4.93`, max DD **`13.88%`**.
    - `best_base` (research): identical to `reference_base` (`506` trades, win rate `47.04%`, net profit `+$41,554.82`, Sharpe `3.39`, max DD `13.88%`).
    - `enhanced_rf` (research, purged OOS): `467` trades, win rate `47.97%`, net profit `+$42,747.21` (`+106.87%`), Sharpe `3.54`, max DD `13.88%`, OOS AUC `0.507`.
    - `enhanced_lr` (research, purged OOS): `455` trades, win rate `47.69%`, net profit `+$41,043.94` (`+102.61%`), Sharpe `3.49`, max DD `13.88%`, OOS AUC `0.494`.

## FR-4007-4 Walk-Forward Test (`4 Walk Forward Test/S4007_walkforward.py`)

- Engine: `strategyS4007` with no ML gate.
- Tuned pair: `param1 = nBars` `[30, 40, 50, 60]`, `param2 = stopAtrMult` `[1.5, 2.0]`.
- Windows: `iisDays=60` trading days (~130 IIS trades/fold so trend-following parameter selection has adequate sample size), `oosDays=1`, `oosStepDays=1` trading days; `calibDays=60` calendar days; `warmupDays=90` calendar days (`lookbackBars=1000`) so fold 1 has a full 60-trading-day IIS history.
- Per-fold selection: positive-net IIS configs first, then Sharpe → net → win rate (`minIsTrades=5`, fallback `is_fallback`).
- OOS-day gate: selected on the last `gateSelectDays=5` calibration mini-OOS days over `gateWrGrid: [0, 35, 40, 45, 50, 55, 60]`, viable with `>= gateMinTaken` taken days, ranked by calibration mini-OOS net profit then win rate; a day is traded when `IIS win_rate >= gate` AND `IIS net > 0`.
- Outputs (`walkForwardTestResult`): `S4007_walkforward_results.csv`, `S4007_walkforward_trades.csv`, `S4007_walkforward_gate.csv`, `S4007_walkforward_params.csv`, `S4007_walkforward_summary.csv`, `S4007_walkforward_<ts>.html`.
- Verified 12-month walk-forward benchmark (`2025-12-12 .. 2026-12-11`, `endDateIsOOS=1`, `iisDays=60`, `calibDays=60`, `warmupDays=90`): `262` completed OOS folds (`256` taken, `6` gated out), `439` OOS trades, win rate **`46.01%`**, OOS net profit **`+$35,558.50`** (`+88.90%`), OOS Sharpe **`3.80`**, OOS max DD **`7.13%`** (**PRD §4 Acceptance: PASS**; `wf_verdict` vs `winRateTarget=60%` is `MISS` because trend-following breakouts achieve positive expectancy via payoff ratio rather than >= 60% win rate).

## FR-4007-5 Other Tests

- Look-ahead (`5 OtherTest/S4007_lookAhead.py`, Phase 3): truncation test, shift test, Kalman causality test, truncated trade replay on `reference_base`. Verified **`CLEAN`** (`506` trades, `0` mismatches/errors).
- Monte Carlo (`5 OtherTest/S4007_monteCarlo.py`, Phase 3): `numRuns=5000`, `randomSeed=42`, `initCapital=40000` on `reference_base` trades; 95th-percentile max DD `<= 20%`. Verified **`PASS`**: bootstrap `P(success)=99.98%`, `P(ruin)=0.00%`, **95th-pct Max DD = `17.21%`**; shuffle `P(success)=100.00%`, `P(ruin)=0.00%`, **95th-pct Max DD = `15.07%`**.

## FR-4007-6 Configuration Specializations (`VS_4007_20261210_ES/config.yaml`)

See `VS_4000_strategy/VS_4007_20261210_ES/config.yaml` for sections `Strategy`, `Backtest Test`, `WalkForward Test`, `LookAhead Test`, and `MonteCarlo Test`. Validation at load enforces `nBars <= 60`, `profitAtrMult < 4` or `null`, `stopAtrMult > 0`, `xBars < nBars`, `oosStepDays >= oosDays`, non-negative `minAtr/maxAtr/maxKfDistAtr/volRatioMin/lrMinSlopeAtr/exitRsiBuffer`, `maxAtr >= minAtr` when both are `> 0`, and valid `entryMode` (`K1..K4, KM, KL, KML`) / `exitMode` (`E0..E3`).

### 6.1 `Live Trade` section specialization (PRD FR-7 + Futu OpenD integration)

- **Instrument & sizing:** ES uses `positionSize=1`, `tickSize=0.25` (`ibControllerTickSize = int(round(tickSize * 10000)) = 2500`), and `pointValue=50.0` USD per index point; `initCapital=40000.0` USD (used for simulated bar-equity diagnostics only, never resizes the broker account).
- **IB market-data stream & MariaDB persistence:**
    - `initMonths=3` and `tableName=ticker1Min` (MariaDB `IBTradingDb.ticker1Min`).
    - `tradeHost=127.0.0.1`, `tradePort=4002` (IB Gateway paper `4002` / TWS paper `7497` / live `4001` or `7496`), `clientId=7` (distinct from S4003 `clientId=1` so both streams can coexist), `ibTimezone=UTC` (assigned to `IB.TimezoneTWS` at startup before connecting).
    - `isConFuture=true`, `futureExpireDate=null` for IB 1-minute historical backfill and `keepUpToDate=True` bar streaming (`IB` is used **strictly for market data and logging-time `reqMktData` bid/ask capture — never for `ibAutotrade.doTrade0` orders**).
    - `lookbackBars=3000` (must be `>= 1000`; `warmupBars=500` plus Wilder RSI/ATR15, `SMA(atr15, 200)`, and forward Kalman filter `kf_close` require `>= 1000` rows for bit-parity with full-history backtests).
    - `dbFlushEveryMin=8`, `dbFlushLookbackMin=12` (flushes the last 12 completed minutes of 1-min bars every 8 wall-clock minutes, excluding the incomplete current minute).
    - `acceptedDataGaps: []` (startup-fixed list of inclusive ET-naive `{start, end}` confirmed exchange-halt intervals).
- **Futu OpenD execution & Paper vs. Live account selection (`liveTrade` parameter):**
    - A single running `Futu_OpenD.exe` instance (`futuHost=127.0.0.1`, `futuPort=11111`) logs in with one Futu user credential and exposes both simulated (`SIMULATE`) and real (`REAL`) futures accounts via `OpenFutureTradeContext.get_acc_list()`.
    - **`liveTrade` boolean (`VS_4007_prmopt1_live.txt` line 8):**
        - **`liveTrade: false` (default — Paper Account):** passes `trd_env="SIMULATE"` and `enable_real_trading=False` to `futuAutotrade.AutoTrade` and `futuAutotrade.doTrade0`. Resolves the unique `ACTIVE` US simulated futures account (`trd_env == "SIMULATE"`, `sim_acc_type == "FUTURES"`, `FUTURES_SIMULATE_US` in `trdmarket_auth`, or exact `futuAccId`). Requires no unlock password.
        - **`liveTrade: true` (Live / Real Account):** passes `trd_env="REAL"` and `enable_real_trading=True` to `futuAutotrade.AutoTrade` and `futuAutotrade.doTrade0`. Resolves the unique `ACTIVE` real futures account (`trd_env == "REAL"`, `"FUTURES"` in `trdmarket_auth`, matching `futuSecurityFirm`, or exact `futuAccId`). Trade unlock uses `FUTU_UNLOCK_PASSWORD` from `VS_0002_config/.env` (never stored in `config.yaml`) or an already manually unlocked GUI OpenD session.
    - **`observeOnly` boolean (default `false`):** when `true`, runs in pure PRD FR-6 `OBSERVE` dry-run mode (loads DB/IB stream, runs RF inference, writes decision/debug logs, and skips all Futu OpenD order/execution-table writes). When `false`, submits orders to the Futu account selected by `liveTrade` (`false` = `SIMULATE` paper, `true` = `REAL` live).
    - **`futuContractCode` (required, startup-fixed):** exact full dated Futu contract code (currently `"US.ES2703"` for CME ES March 2027, matching `^[A-Z]+\.[A-Z0-9_./-]+$`). Per `futu_design.md` FR-FUTU-5, Futu order execution never infers expiry from continuous IB `ES`; the operator updates `futuContractCode` on contract roll while flat.
    - **`futuPaperEntryMode` (`"strict"` or `"day_unprotected_test"`, default `"strict"`):** controls `SIMULATE` (`liveTrade: false`) behavior given Futu paper's official `MARKET`/`NORMAL` `DAY`-only limitation (see FR-4007-7 item 6). `REAL` (`liveTrade: true`) unconditionally enforces native `STOP`/`STOP_LIMIT` + `GTC` preflight regardless of this setting.
    - Additional Futu keys: `futuSecurityFirm: "FUTUSECURITIES"`, `futuTrdMarket: "US"`, `futuAccId: 0` (`0` = auto-select unique matching active account), `futuAccIndex: 0`.
- **Order, session, and model keys:**
    - `symbolType: 1` (`1` = futures), `isIntraDay: true` (reserved/ignored for TIF), `isMktOrder: true` (`true` = market entry/exit matching S4007 `entryPriceMode: market`; must match `rfModelPath` bundle `entryPriceMode`), `orderTimeoutSec: 300` (application-managed monotonic parent expiry in `futuAutotrade`), `maxNumTickSize4BuyShortSlippage: 4`, `maxNumTickSize4StpLmtOrderSlippage: 4`.
    - Session keys (America/New_York): `weekOpenDay: Mon`, `cmeOpenTime: "18:00"` (Monday session open gate matching S4007's validated Mon 18:00 ET entry window), `weekCloseDay: Fri`, `cmeCloseTime: "17:00"` (Friday close; scheduled flatten runs 5 minutes earlier at `16:55` ET).
    - `rfModelPath`: startup-fixed path to the operator-promoted active RF bundle (`C:/Project/ProjectLife/VSCode Algo Workspace DataFile/VS_4007_20261210_ES/liveTrade/S4007_liveRF_active_model.pkl`). Do not create a parallel `Live Trade RF` section (PRD FR-6A).
    - `executionTableName: tradeExecution`, `outputFolder: C:/Project/ProjectLife/VSCode Algo Workspace DataFile/VS_4007_20261210_ES/liveTrade`.
- **15-minute config reload whitelist (`0, 15, 30, 45` ET):**
    - Because `S4007_liveRF.py` is an FR-6A RF-enhanced variant whose engine parameters and thresholds are owned by the startup-loaded `rfModelPath` bundle, periodic reload is **strictly limited to `gateTake` (boolean) and `isDebug` (boolean)**.
    - Any attempted YAML change to `liveTrade`, `observeOnly`, `rfModelPath`, `futuContractCode`, `futuHost/Port/AccId`, `tradeHost/Port/clientId`, `positionSize`, `isMktOrder`, or strategy parameters logs `"restart required to apply"` and retains the startup values. Malformed YAML retains last-good values and logs the error.

#### Planned `Live Trade` YAML block (to be added to `VS_4007_20261210_ES/config.yaml` in Phase 8 T8.1)

```yaml
Live Trade:
  symbolName: ES
  tickerType: FU
  futureExchange: CME
  timeFrame: 1min
  tableName: ticker1Min
  executionTableName: tradeExecution
  initMonths: 3
  lookbackBars: 3000            # >= 1000 for Wilder RSI/ATR15, SMA(200) & Kalman parity
  # IB connection (1-min bar backfill, keepUpToDate stream & logging-time reqMktData quotes ONLY; no IB orders)
  tradeHost: 127.0.0.1
  tradePort: 4002               # 4002 = IB Gateway paper, 7497 = TWS paper, 4001/7496 = live
  clientId: 7
  ibTimezone: UTC               # assigned to IB.TimezoneTWS before connecting
  isConFuture: true
  futureExpireDate: null
  dbFlushEveryMin: 8
  dbFlushLookbackMin: 12
  # Futu OpenD order execution (VS_0008_liveTrade/futu/futuAutotrade.py)
  futuHost: 127.0.0.1
  futuPort: 11111
  futuContractCode: "US.ES2703" # exact dated Futu contract (CME ES March 2027); operator updates on roll while flat
  futuSecurityFirm: "FUTUSECURITIES"
  futuTrdMarket: "US"
  futuAccId: 0                  # 0 = resolve unique active US futures account for trd_env
  futuAccIndex: 0
  liveTrade: false              # false = Futu SIMULATE (paper account); true = Futu REAL (live account)
  observeOnly: false            # true = OBSERVE dry-run (no Futu doTrade0 calls); false = route orders to Futu
  # Account & order construction
  positionSize: 1
  initCapital: 40000.0
  tickSize: 0.25                # ibControllerTickSize = int(round(tickSize * 10000)) = 2500
  pointValue: 50.0
  symbolType: 1                 # 1 = future, 2 = stock
  isIntraDay: true              # reserved; per-leg validity owned by futuAutotrade
  isMktOrder: true              # true = market orders (must match rfModelPath bundle entryPriceMode: market)
  orderTimeoutSec: 300          # monotonic application-managed parent deadline in futuAutotrade
  maxNumTickSize4BuyShortSlippage: 4
  maxNumTickSize4StpLmtOrderSlippage: 4
  # Daily walk-forward gate, session & active RF bundle
  gateTake: true                # daily endDateIsOOS=0 walk-forward blank-OOS taken flag (15-min reloadable)
  isDebug: true                 # verbose per-bar diagnostics (15-min reloadable)
  acceptedDataGaps: []
  weekOpenDay: Mon
  cmeOpenTime: "18:00"          # Monday session open, ET (matches S4007 entry window)
  weekCloseDay: Fri
  cmeCloseTime: "17:00"         # Friday session close, ET (flatten triggers at T-5 = 16:55 ET)
  outputFolder: C:/Project/ProjectLife/VSCode Algo Workspace DataFile/VS_4007_20261210_ES/liveTrade
  rfModelPath: C:/Project/ProjectLife/VSCode Algo Workspace DataFile/VS_4007_20261210_ES/liveTrade/S4007_liveRF_active_model.pkl
```

## FR-4007-7 Live Trading (`6 liveTrade/S4007_liveRF.py` — IB Data Stream + Futu OpenD Execution)

Shared stream initialization, data-completeness SOP, 14-attempt IB recovery, mid-session gap repair, 17-column CSV signal logging, and queued main-loop order dispatch follow PRD FR-6. Shared Futu OpenD context, account resolution, non-native bracket/OCO state machine, and monotonic parent-timeout rules follow `futu_design.md`. Only S4007 specializations and the IB-data / Futu-execution integration boundary follow:

1. **Variable definitions (evaluated at completed signal bar `S = entry_bar - 1`, entry bar `F = current newly opened bar`):**
    - `atr15_S`: Wilder `ATR(15)` at completed signal bar `S` (`sig['atr15'].iloc[-2]`). Per FR-4007-2.1, the newly opened incomplete bar `F` never contributes to indicators, features, or stop/profit distance.
    - `open_F`: Open price of newly opened bar `F` (`bars_df['Open'].iloc[-1]`), used as the caller-supplied positive reference `limit_price`.
    - `stopAtrMult`, `profitAtrMult`, `nBars` (`<= 60`), `exitMode` (`E0..E3`), `xBars`, `exitRsiBuffer`, and all Kalman-RSI/MACD/LR/ATR regime parameters come exclusively from the startup-validated `rfModelPath` bundle (`best_params`), never from ad-hoc YAML overrides.
2. **Trade reference price (`futuAutotrade.doTrade0.limit_price`):**
    - `BUY`: `open_F`
    - `SELL`: `open_F` (or at Friday T-5 scheduled flatten: Close of the most recent completed 1-minute bar)
    - `SHORT`: `open_F`
    - `COVER`: `open_F` (or at Friday T-5 scheduled flatten: Close of the most recent completed 1-minute bar)
    - Note: `futuAutotrade.doTrade0` requires `limit_price > 0` even when `is_mkt_order=True`. When `isMktOrder=true` (`entryPriceMode='market'`), `futuAutotrade` submits `OrderType.MARKET` (`price=0.0` at SDK level) while logging `limit_price` as the pre-slippage strategy reference price in `PLACE_ORDER`. When `isMktOrder=false` (`entryPriceMode='limit'`), `futuAutotrade` applies `maxNumTickSize4BuyShortSlippage` ticks around `limit_price` (`OrderType.NORMAL`).
3. **Stop-loss price (`futuAutotrade.doTrade0.stop_loss_price`):**
    - `BUY` (and `BUY+COVER` reversal entry): `open_F - stopAtrMult * atr15_S`
    - `SHORT` (and `SHORT+SELL` reversal entry): `open_F + stopAtrMult * atr15_S`
    - Plain `SELL` / `COVER` exit: `0.0`
4. **Profit-take price (`futuAutotrade.doTrade0.profit_take_price`):**
    - If bundle `profitAtrMult` is `None` or `<= 0`: `0.0` (disables profit child order in `futuAutotrade`).
    - `BUY` (and `BUY+COVER` reversal entry): `open_F + profitAtrMult * atr15_S`
    - `SHORT` (and `SHORT+SELL` reversal entry): `open_F - profitAtrMult * atr15_S`
    - Plain `SELL` / `COVER` exit: `0.0`
5. **Broker-authoritative stop/profit with `nBars` and `RSI_TRAIL` preserved:**
    - `S4007_strategy.simulate_core()` / `strategyS4007.simulate()` adds `simulate_stop_profit: bool = True` (default `True` so backtest, walk-forward, look-ahead, and Monte Carlo remain bit-identical).
    - `S4007_liveRF.py` passes `simulate_stop_profit=False`: simulated OHLC stop/profit touches on 1-minute bars never close the engine's virtual trade, never write `FILL_ORDER` or `tradeExecution` rows, never mark actual position flat, and never consume or suppress later `NBAR` (`S + nBars`), `RSI_TRAIL` (`E1`/`E2`/`E3` from `S + xBars`), `REVERSAL`, or Friday flatten exits.
    - When Futu `OrderGroup` reconciliation confirms an actual broker `STOP` or `PROFIT` fill and flat `position_snapshot(futuContractCode).size == 0` with no active pending parent, `S4007_liveRF.py` clears the adopted engine trade so a later `NBAR` or `RSI_TRAIL` condition never submits an unintended reversing order.
6. **Futu OpenD order execution, Paper (`SIMULATE`) vs. Live (`REAL`) account selection, and supervision:**
    - `S4007_liveRF.py` never imports or calls `ibAutotrade.doTrade0`. All order submission, cancellation, position queries, and group protection run through `VS_0008_liveTrade/futu/futuAutotrade.py` using `AutoTrade(host=futuHost, port=futuPort, symbol_type=1, trd_env=("REAL" if liveTrade else "SIMULATE"), acc_id=futuAccId, acc_index=futuAccIndex, security_firm=futuSecurityFirm, trd_market=futuTrdMarket, enable_real_trading=bool(liveTrade), supervised=True, output_folder=outputFolder)`.
    - Every main-loop tick (`~1s`) calls `futu_auto_trade.supervise_once()` outside callback context to drain Futu callbacks, submit/modify `STOP` (`STOP`/`STOP_LIMIT`, `GTC`) and `PROFIT` (`NORMAL`, `GTC`) children upon confirmed parent fills, execute application-managed OCO sibling cancellation when either protector fills, and cancel expired unfilled entry parents at monotonic `created_at + orderTimeoutSec`.
    - **Paper (`SIMULATE`, `liveTrade: false`) vs. Live (`REAL`, `liveTrade: true`) capability boundary:**
        - **`REAL` (`liveTrade: true`):** full native protection preflight is mandatory (`stop`/`stop_limit` + `gtc` required; missing capability fails closed before parent submission). Requires `FUTU_UNLOCK_PASSWORD` in `VS_0002_config/.env` (or pre-unlocked GUI OpenD) and separate operator go-live sign-off.
        - **`SIMULATE` (`liveTrade: false`):** Futu OpenD paper accounts officially support `MARKET` and `NORMAL` (limit) `DAY` orders only — native `STOP`, `STOP_LIMIT`, and `GTC` orders are rejected by OpenD paper trading (`futu_design.md` #7 & T1.4). By default, `futuAutotrade.DEFAULT_CAPABILITIES["SIMULATE"]` blocks `doTrade0` entries with `CAPABILITY_UNAVAILABLE` (`stop is unavailable in SIMULATE`). Before Phase 8 Python generation, the operator selects whether `liveTrade: false` paper runs should:
            - **(Mode S1 — Strict `futuAutotrade` preflight + `observeOnly` / `phase5_paper_validation.py`):** keep `futuAutotrade` unchanged so `doTrade0` fails closed on native-stop preflight in `SIMULATE` while `observeOnly: true` validates the live IB+RF signal pipeline and `phase5_paper_validation.py` validates `SIMULATE` market/limit DAY orders; **or**
            - **(Mode S2 — Supervised Paper-Only Bar/Quote Exit Emulation in `S4007_liveRF.py`):** in `SIMULATE` (`liveTrade: false`) only, submit `MARKET`/`NORMAL` `DAY` parent entries and `DAY` exits while `S4007_liveRF.py` submits an immediate `DAY` exit order when completed/streamed prices cross `stop_loss_price` or `profit_take_price` (explicitly labeled `SIMULATE_PAPER_EMULATED_PROTECTION` in logs and never permitted when `liveTrade: true` / `trd_env="REAL"`).
7. **SELL / COVER generation:**
    - Emitted on completed bar `t` (dispatched at bar `t+1` Open) when `NBAR` (`t >= S + nBars`, `nBars <= 60`) or `RSI_TRAIL` (`E1`/`E2`/`E3` for `t >= S + xBars`) triggers while the trade is open and confirmed non-ghost at Futu.
    - Unlike S4003, S4007 has **no** repeated-BUY `nBars` extension: `nBars` is strictly anchored to signal bar `S` (`holding <= nBars <= 60` always).
8. **Same-bar re-entry:** after any `SELL`, `COVER`, stop, or profit exit, no `BUY` or `SHORT` re-entry is permitted on the same bar.
9. **Position equality, startup guard, and ghost trades:**
    - **Startup guard (PRD FR-6 line 191 & `futu_design.md` FR-FUTU-8 #6):** at startup (when `observeOnly=false`), query `futu_auto_trade.position_snapshot(futuContractCode)` and open orders (`order_list_query`). If any non-zero position, active `OrderGroup` requiring manual cleanup, or working order exists for `futuContractCode`, log `STARTUP_EXPOSURE_DETECTED` to screen and `S4007_liveRF_debug.log` and **stop immediately** before subscribing/dispatching orders.
    - Engine-only ghost trades (pre-`trade_start_ts` historical trades, entries vetoed/suppressed by `gateTake`/session/data-gap, or residual engine trades after Friday flatten) are tracked as `ghost=True` and dispatch neither entries nor later exits.
    - Any mid-session disagreement between expected live strategy position and `futu_auto_trade.position_snapshot(futuContractCode)`, or `futu_auto_trade.reconciliation_required == True`, preserves last-known state, logs `ORDER_SUBMISSION_MISMATCH` / `ORDER_RECONCILIATION_REQUIRED`, and blocks new entries until reconciled (`ORDER_RECONCILED`), with **no automatic order retry**.
10. **CME session window and Friday flatten:**
    - New entries are permitted only from Monday `18:00` ET (`weekOpenDay=Mon`, `cmeOpenTime="18:00"`) through Friday `16:55` ET (`cmeCloseTime="17:00"` minus 5 minutes). Sunday Globex and Monday pre-18:00 ET bars are warm-up only (`SESSION_CLOSED`).
    - At Friday `16:55` ET (`T-5` before `cmeCloseTime="17:00"`): suppress all new entries, call `futu_auto_trade.cancel_pending_order(futuContractCode)` even when flat, and if a live position is open, enqueue a priority-0 `SELL` (if long) or `COVER` (if short) at `limit_price = Close` of the most recent completed 1-minute bar (`DAY` validity).
11. **Sequential reversals (`BUY+COVER` and `SHORT+SELL`):**
    - When `BUY` triggers while confirmed short (`BUY+COVER`) or `SHORT` triggers while confirmed long (`SHORT+SELL`), the reversal entry must still pass RF inference (`FR-4007-7A`; if RF vetoes the new entry, only the `COVER` or `SELL` exit leg is dispatched!).
    - When RF accepts the reversal, `futuAutotrade.doTrade0` executes **sequentially** (`futu_design.md` FR-FUTU-7 paths 5 & 6): cancel old protectors → submit `DAY` `COVER`/`SELL` exit for confirmed closeable quantity → wait/verify `position_snapshot == 0` (`_wait_flat`) → only then submit the new 1-contract `BUY`/`SHORT` parent with its new protection group. Never submit a combined `2x` parent. If the exit fails or remains non-flat, the new entry leg is blocked and `RECONCILIATION_REQUIRED` is latched.
    - Signal CSV logging writes separate `PLACE_ORDER` records per attempted leg (`COVER` then `BUY`, or `SELL` then `SHORT`) with `numContracts=positionSize`.
12. **IB `ib_insync` market-data stream, contract qualification, and gap-backfill contract:**
    - Assign `Live Trade.ibTimezone` to `IB.TimezoneTWS` before connecting to IB TWS/Gateway (`4002` Gateway paper, `7497` TWS paper, `4001` Gateway live, `7496` TWS live; `clientId=7`).
    - Qualify the IB `ES` market-data contract (`ContFuture` when `isConFuture=true`, or dated `Future` using `futureExpireDate`) via `ib.qualifyContracts(...)` and log full contract name, `localSymbol`, expiry, exchange and currency on screen and in `S4007_liveRF_debug.log` regardless of `isDebug`. Non-stream IB error callbacks always log request ID, error code/message and supplied contract even when `isDebug=false`.
    - Startup and reconnect gap backfill call `ibMarketData.getAllTypesTicketDataWithTimeFromIB(conn1=self.ib, ..., period1=1)` (`formatDate=2` UTC -> `America/New_York` -> ET-naive, `VS_0001_docs/VS_6003_design.md` FR-6003-2) and upsert MariaDB via `mariaDb.saveDfToTicker5Min(..., tableName=self.table_name, isOverride=True)`.
    - Continuing live stream uses `ib.reqHistoricalData(..., barSizeSetting='1 min', durationStr='5 minutes', whatToShow='TRADES', useRTH=False, formatDate=1, keepUpToDate=True)` and `bars.updateEvent` (`on_bar_update(bars, has_new_bar)`), converting timezone-aware IB timestamps to `America/New_York` and treating naive IB stream timestamps as ET. The main loop pumps `ib.sleep(1)` outside callbacks; callbacks never call `ib.sleep()`, `reqMktData()`, or `futuAutotrade.doTrade0`.
13. **Connection/stream recovery & gap repair:**
    - IB socket/stream uses PRD FR-6's exact 14-attempt wait sequence (`5, 5, 60, 60, 60, 300 x 8` s), followed by `[last_in_memory_bar + 1 min, prev_completed_et_min]` IB backfill, idempotent MariaDB upsert, chronological/hole validation (`DATA_GAP_BLOCKS_ENTRIES` if incomplete outside `acceptedDataGaps`), and resume on the current bar with zero backdated orders and preserved RF decision cache.
    - Futu OpenD trade context errors invoke bounded `futu_auto_trade.reconnect()` + `sync_from_broker(futuContractCode)` without repeating any uncertain order placement. If terminal IB attempt 14 fails while a Futu position is open, log a prominent manual-flatten warning naming `futuContractCode` and `trd_env`.
14. **Queued main-loop order dispatch & 17-column signal logging with Futu `OrderGroup` `parentOrderId`:**
    - IB callbacks only enqueue immutable `OrderRequest` snapshots; a callback-context guard rejects any direct `doTrade0` invocation inside IB/Futu callbacks.
    - Main loop captures fresh logging-time bid/ask via IB `reqMktData()` on the qualified IB `ES` contract (bounded wait + `cancelMktData` cleanup; blank fields + debug warning if IB quote is unavailable — never calling prohibited Futu quote APIs).
    - `FILL_ORDER` mapping: Futu `TrdSide.BUY` → `BUY`, `TrdSide.SELL` → `SELL`; `execId` uses Futu `deal_id` (`deal_list_query` in `REAL`) or deterministic `<order_id>:<dealt_qty>` (`order_list_query` in `SIMULATE` where paper deal queries are unsupported), deduplicated globally and persisted via `mariaDb.saveTradeExecution`.
    - **`parentOrderId` rule on `FILL_ORDER`:** for `BUY`, `SHORT`, `SELL`, or `COVER` parent/exit orders, `parentOrderId = orderId` (the order's own Futu `order_id`). For `STOP` or `PROFIT` protective child orders in a `futuAutotrade.OrderGroup`, `orderId` is the child's own Futu `order_id` and `parentOrderId` is `group.parent_order_id` from the persisted `OrderGroup` correlated by exact `FUTU:<group_id>:<role>` remark — never inferred from sequential IDs or timestamps. `parentOrderId` is empty on `PLACE_ORDER` and `CANCELLED_ORDER`.

## FR-4007-7A RF-Enhanced Live Trading (Mandatory for S4007)

Unlike S4003 (which has a legacy pure-AFL `S4003_live.py` plus `S4003_liveRF.py`), **RF-enhanced live trading is mandatory for S4007** (`VS_4007_prmopt1_live.txt` line 6): `6 liveTrade/S4007_liveRF.py` is the sole live program for S4007. Shared PRD FR-6A rules apply with these S4007 specializations:

1. **Concrete program & root wrapper mapping:**
    - Program: `VS_4000_strategy/VS_4007_20261210_ES/6 liveTrade/S4007_liveRF.py`.
    - Offline trainer/searcher: `3 BackTest/S4007_backtest.py` only (`S4007_liveRF.py` never runs grid search, fold training, report writing, or `fit()`).
    - Wrapper (`T8.6`): `python liveTrade.py --strategy S4007` auto-selects workspace `.venv` Python and explicitly dispatches to `6 liveTrade/S4007_liveRF.py`; if the file is missing, it raises an actionable `FileNotFoundError` with no fallback. Direct execution (`python "VS_4000_strategy/VS_4007_20261210_ES/6 liveTrade/S4007_liveRF.py"`) is also supported.
2. **Candidate & active RF bundle contract (`S4007_rf_model.pkl` → `Live Trade.rfModelPath`):**
    - `3 BackTest/S4007_backtest.py` writes `Backtest Test.outputFolder/S4007_rf_model.pkl` containing:
      `model` (`RandomForestClassifier`), `modelType='rf'`, `feature_names` (ordered list of 17 `S4007_v2` features, or `+ F6006` when `useGeneralFeatures=true`), `threshold_long`, `threshold_short`, `best_params` (complete `strategyS4007` parameter dict), `useGeneralFeatures` (bool), `symbol='ES'`, `timeFrame='1min'`, `trainingStart`, `trainingEnd`, `createdAt`, `entryPriceMode`, `featureVersion='S4007_v2'`, `oos_auc`, `folds`.
    - Startup validation in `S4007_liveRF.py` loads `Live Trade.rfModelPath` once via `joblib.load`, sets `model.n_jobs = 1`, computes SHA-256 of the file, and validates:
        - `modelType == 'rf'` and callable `model.predict_proba` (rejects `'lr'` or non-RF objects);
        - non-empty unique string `feature_names`;
        - `symbol == Live Trade.symbolName` (`'ES'`), `timeFrame == '1min'`, valid `trainingStart <= trainingEnd`, non-empty `createdAt`, `featureVersion == 'S4007_v2'`;
        - `entryPriceMode` matches `Live Trade.isMktOrder` (`'market'` ↔ `isMktOrder=true`; `'limit'` ↔ `isMktOrder=false`);
        - finite `threshold_long`, `threshold_short` in `[0.0, 1.0]`;
        - `best_params` passes `S4007_strategy.validateConfig({'Strategy': best_params})` (`nBars <= 60`, `profitAtrMult is None or < 4`, `stopAtrMult > 0`, `xBars < nBars`, valid `entryMode`/`exitMode`, `maxAtr >= minAtr` when both `> 0`).
    - Any missing, unreadable, invalid, or mismatched bundle stops startup before IB order streaming or Futu OpenD connection with an actionable error.
3. **Completed-signal-bar `S4007_v2` feature construction & single-row RF inference:**
    - On each `hasNewBar`, slice the latest `lookbackBars` rows (including the newly opened bar `cur_dt = index[-1]` for `buySig/shortSig` entry alignment, while indicators and features at completed signal bar `sig_dt = index[-2]` depend strictly on bars `<= sig_dt`).
    - Skip `build_s4007_features()` and `predict_proba()` altogether when no eligible `BUY` or `SHORT` entry exists on `cur_dt` after open-position/reversal, pending-parent, `gateTake`, session (`Mon 18:00..Fri 16:55 ET`), and data-gap checks. Exits (`SELL`/`COVER`, Friday flatten) never invoke RF.
    - For an eligible entry (flat entry or reversal entry), compute `feats = build_s4007_features(window_df, cache, bundle_params, use_general=bundle_use_general)`, select completed signal row `x_row = feats.loc[[sig_dt], feature_names]` (`iloc[[-2]]`), verify all values are finite, and call `p_win = float(model.predict_proba(x_row)[0, 1])` once:
        - Accept `BUY` iff `p_win >= threshold_long` (equality accepted); else veto (`decision='VETOED'`, `reason='BELOW_THRESHOLD'`).
        - Accept `SHORT` iff `p_win >= threshold_short` (equality accepted); else veto (`decision='VETOED'`, `reason='BELOW_THRESHOLD'`).
    - If feature construction raises an exception or `x_row` contains `NaN`/`inf`, fail open (preserve the base `strategyS4007` signal) and log `decision='RF_UNAVAILABLE'` with timestamps and error details (PRD FR-6A).
4. **Persistent entry-bar veto cache & simulation masking:**
    - Cache every decision by `(entry_bar_ts, direction, model_hash)` in `self.rf_decisions`.
    - Before calling `strategy.simulate(sig, simulate_stop_profit=False)`, zero `buy00[S]` / `buySig[F]` (or `short00[S]` / `shortSig[F]`) for every vetoed `(F, direction)` in `self.rf_decisions` so rolling recomputations can never resurrect an earlier vetoed entry or alter `open_trade` tracking. Never re-score old bars after reconnect.
5. **S4007 liveRF log files (under `Live Trade.outputFolder`):**
    - `S4007_liveRF_decisions.log` (UTF-8 CSV):
      `dateTime,entryBar,signalBar,symbolName,futuContractCode,trdEnv,direction,pWin,threshold,decision,reason,modelHash,entryMode,krsiTrigger,krsiPeriod,exitMode,nBars,stopAtrMult,profitAtrMult`
      (`decision`/`reason` values: `ACCEPTED`, `VETOED`, `RF_UNAVAILABLE`, `GATE_TAKE`, `SESSION_CLOSED`, `DATA_GAP_BLOCKED`, `PENDING_ORDER_BLOCKED`, `POSITION_ALREADY_OPEN`).
    - `S4007_liveRF_signals.log`: 17-column PRD FR-6 CSV with `programName=S4007_liveRF.py`.
    - `S4007_liveRF_debug.log`: always-on operational events + `isDebug=true` verbose bar evaluations.
    - `S4007_liveRF_doTrade0_debug.log` (plus `FutuTradeEvents.jsonl` and `futu_order_groups.json` written by `futuAutotrade.AutoTrade`).
6. **Daily offline training, walk-forward gate, and manual promotion SOP:**
    1. Run `python ingest.py --source 6003 --check` (and `python ingest.py --source 6003` if needed, per `VS_0001_docs/VS_6003_design.md`) so MariaDB `ticker1Min` has zero holes through the latest complete ET trading day.
    2. Optional daily gate update: set `WalkForward Test.endDateIsOOS=0` ending at the latest complete trading day, run `python walkforward.py --strategy S4007`, and if the PRD §4 aggregate check passes, copy the final blank-OOS row's `taken` flag to `Live Trade.gateTake` (reloaded automatically on the 15-min schedule).
    3. Rolling RF training: set `Backtest Test` `[startDate, endDate]` ending at the latest complete trading day, run `python backtest.py --strategy S4007`, and review `S4007_results.csv` (`enhanced_rf` & `enhanced_rf_meta`: `met_sharpe`, `met_trades`, sample/fold counts, OOS AUC, thresholds, and `best_params`).
    4. Only if `enhanced_rf` passes promotion review, manually copy `backTestResult/S4007_rf_model.pkl` to `Live Trade.rfModelPath` (retaining the previous active `.pkl` for rollback). If a daily run fails targets, leave the previous active model untouched.
    5. Restart `S4007_liveRF.py` **only while Futu position is flat with zero working orders**, verify startup SHA-256 hash, contract/account (`SIMULATE` vs `REAL`), and parameters in `S4007_liveRF_debug.log`.

## S4007 Acceptance Specialization

### Base strategy acceptance (Phases 0–7 — COMPLETE, 4/4 PASS)
- Protocol per PRD §4: SAME contiguous 12 months (`2025-12-12 00:00:00` .. `2026-12-11 16:59:00`) for `reference_base` backtest and walk-forward (`endDateIsOOS=1`), `>= 100` closed trades:
    - Backtest baseline: **PASS** (`506` trades, WR `47.04%`, net `+103.89%`, Sharpe `3.39 > 1.0`, Max DD `13.88%`).
    - Walk-forward: **PASS** (`439` OOS trades, WR `46.01%`, OOS net `+88.90% >= 15%`, OOS Sharpe `3.80 > 1.0`, OOS Max DD `7.13%`).
    - Look-ahead: **CLEAN**.
    - Monte Carlo: **PASS** (5,000 runs on `initCapital=40000`; bootstrap 95th-pct Max DD `17.21% <= 20%`, shuffle `15.07% <= 20%`).

### Live trade & RF-enhanced live acceptance (Phases 8–9 — OFFLINE, OBSERVE & SIMULATE PAPER PASS; REAL T9.4 NO-GO)
Matches PRD §4 ("Live trade" and "RF-enhanced live") and `futu_design.md` FR-FUTU-12/13:
1. **Order dispatch & price accuracy:** `S4007_liveRF.py` calls `futuAutotrade.doTrade0` from the main loop (never from callbacks) with `AutoTrade(supervised=True)`, pumps `supervise_once()`, maps `liveTrade=false -> trd_env="SIMULATE"` and `liveTrade=true -> trd_env="REAL"` (`enable_real_trading=True`), and computes `open_F`, `open_F -/+ stopAtrMult * atr15_S`, and `open_F +/- profitAtrMult * atr15_S` accurately for `BUY`, `SELL`, `SHORT`, `COVER`, and sequential exit-first reversals.
2. **Debug & 17-column signal-log acceptance:**
    - `isDebug=false` retains all required operational records, full `doTrade0` arguments/results/order IDs, masked Futu account IDs (zero credential/unlock leakage), and non-stream errors; `isDebug=true` logs every new-bar evaluation with New York DST offset timestamps, OHLCV, signals, RF decision, and positions before/after.
    - Every row in `S4007_liveRF_signals.log` parses as 17-column CSV (`PLACE_ORDER`, `FILL_ORDER`, `CANCELLED_ORDER`) with legacy header rotation, fresh IB `reqMktData` bid/ask capture + cleanup (and graceful blank fallback on unavailable quotes), deduplicated `execId` fills, independent MariaDB `tradeExecution` persistence, one `CANCELLED_ORDER` per completely unfilled cancelled/expired order, and exact `parentOrderId` (`orderId` for parent/exit fills; `OrderGroup.parent_order_id` for `STOP`/`PROFIT` child fills).
3. **Broker-authoritative exit reconciliation & Friday flatten:**
    - Offline tests prove for both long and short trades that simulated OHLC stop/profit crossings (`simulate_stop_profit=False`) produce no fake fills, flat state, or duplicate exits, and do **not** suppress a later `NBAR` (`nBars <= 60`) or `RSI_TRAIL` (`E1..E3`) `SELL`/`COVER` order when no Futu protector has filled; conversely, an actual Futu `STOP`/`PROFIT` child fill + flat reconciliation suppresses the later `NBAR`/`RSI_TRAIL` exit.
    - At Friday `16:55` ET (`T-5` before `17:00` ET), new entries are blocked, `cancel_pending_order(futuContractCode)` cancels every unfilled parent/protector even when flat, and any open position is exited cleanly.
4. **RF-enhanced live acceptance:**
    - Offline tests verify `S4007_v2` 17-feature alignment/ordering/warm-up (`lookbackBars >= 1000`), strict exclusion of the incomplete entry bar (`iloc[-2]` signal row only), directional threshold & equality (`pWin >= threshold`), persistent entry-bar vetoes across rolling windows and reconnects, `RF_UNAVAILABLE` fail-open logging, startup bundle validation/SHA-256 logging/invalid-bundle order blocking (`modelType == 'rf'`), `gateTake`/`isDebug`-only 15-min reload, frozen-model replay parity against an independent reference, and single-row inference latency well inside the 1-minute bar budget (`< 500 ms`).
    - Promotion candidate review (`S4007_rf_model.pkl`), paper validation (`observeOnly=true` + OpenD `SIMULATE` open-session order/cancel/timeout/cleanup verification with zero final positions/working orders), and separate explicit operator GO/NO-GO approval for `REAL` (`liveTrade=true`, native `STOP`/`GTC` + OCO verification on 1 contract) are mandatory before real-money trading.

## S4007 LiveRF Implementation Reference *(Implemented Phase 8)*

This section specifies the concrete `6 liveTrade/S4007_liveRF.py` architecture (modeled on `S4003_live.py` + `S4003_liveRF.py` and `futuAutotrade.py`) to be implemented after operator approval of this Markdown update.

### Configuration sources and constructor contract
- `loadLiveTradeConfig(config_path=None)` reads `Live Trade` from `VS_4000_strategy/VS_4007_20261210_ES/config.yaml`.
- Construction loads `Strategy` defaults via `S4007_strategy.loadStrategyConfig()`, applies `Live Trade` connection/order/session settings, loads and validates the active RF bundle at `Live Trade.rfModelPath` (which overrides all `strategyS4007` signal/exit parameters with `bundle['best_params']`), and constructs `futuAutotrade.AutoTrade(..., trd_env=("REAL" if liveTrade else "SIMULATE"), enable_real_trading=bool(liveTrade), supervised=True)` without connecting at import or `__init__` time.
- Complete dependency-injection signature for offline testing:
  `S4007LiveRFTrade(config=None, *, model_payload=None, model_loader=None, model_hash=None, futu_trade_factory=None, do_trade_fn=None, prepare_fn=None, feature_fn=None, fetch_history_fn=None, save_df_fn=None, ensure_execution_table_fn=None, save_execution_fn=None, ib_factory=None, sleep_fn=None, clock_fn=None)`.
- Optional CLI flag `--config <path>` selects an alternate YAML path (defaulting to local `config.yaml`) so `python liveTrade.py --strategy S4007 --config ...` forwards cleanly.

### Core lifecycle methods
- `start_stream()`:
    1. `load_initial_history()` loads `initMonths` of `ES` 1-min bars from MariaDB `ticker1Min` (stops on DB error).
    2. When `not observeOnly`: connects `futu_auto_trade.ensure_connected()`, verifies resolved `trd_env` (`SIMULATE` vs `REAL`) and masked account ID, enforces the flat/no-working-order startup guard on `futuContractCode` (`STARTUP_EXPOSURE_DETECTED` stops on existing exposure), and ensures MariaDB `executionTableName`.
    3. Connects IB with `_connect_with_retry()` (14-attempt PRD FR-6 schedule), qualifies the IB `ES` market-data contract, backfills `[last_db_bar + 1 min, prev_completed_et_min]` into memory and MariaDB, starts `reqHistoricalData(..., keepUpToDate=True)`, sets `trade_start_ts`, and binds `on_bar_update`.
- `on_bar_update(bars, has_new_bar)` -> `evaluate_latest_bar()`:
    - Merges/trims rolling ET-naive bars, checks `len >= MIN_BARS` (`500`), slices `lookbackBars` (`3000`), builds `IndicatorCache` + `build_signals`, checks `gateTake` / Monday `18:00`–Friday `16:55` ET session / `data_gap_blocked` / pending-order gates, runs single-row `S4007_v2` RF inference on `iloc[-2]` for eligible entries, caches/applies `rf_decisions` veto masks, runs `strategy.simulate(..., simulate_stop_profit=False)`, reconciles engine trades against `open_trade` / `seen_closed`, and enqueues immutable `OrderRequest` objects (never calling `doTrade0` or `sleep` in callback context).
- Main loop (`run()`):
    - Loops on `ib.sleep(1)` → `futu_auto_trade.supervise_once()` (when `not observeOnly`) → `check_friday_flatten()` → `process_order_queue()` (calls `futuAutotrade.doTrade0`) → `reconcile_futu_orders_and_fills()` (emits `FILL_ORDER`/`CANCELLED_ORDER` with `OrderGroup.parent_order_id` and clears adopted engine trade when broker-flat) → `process_signal_log_queue()` (bounded IB `reqMktData` bid/ask snapshot + cleanup) → `maybe_flush_db()` (every 8 min) → `maybe_reload_config()` (every 15 min at `:00/:15/:30/:45` ET for `gateTake` & `isDebug` only) → `maybe_repair_data_gap()` (every 60 s when latched).
- `stop()`: best-effort `futu_auto_trade.close()` (persisting active `futu_order_groups.json`), IB stream cancel/disconnect, and always-on New York shutdown log entry.
