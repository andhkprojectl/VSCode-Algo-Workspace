# ARCHITECTURE — ES Algo Trading System

## 1. Components

### Foundation
| Component | File/Folder | Responsibility |
| --- | --- | --- |
| Config | `VS_0002_config/config.yaml` + local `config.yaml` | Shared workspace defaults (`VS_0002_config/config.yaml`), per-source ingestion config (`VS_0006_dataFunc/VS_<number>_<desc>/config.yaml`), and per-strategy config (`VS_4000_strategy/*/config.yaml`); credentials strictly in `VS_0002_config/.env` |
| Ingest | `ingest.py` + `VS_0006_dataFunc/VS_<number>_<desc>` | Multi-source data ingestion (`python ingest.py --source <number>`): dispatches via subfolder `config.yaml` (`Ingest.program_name`) across broker APIs (e.g. `6003` IB), external providers/CSV loaders (e.g. `6007` HKJC Mark Six), and future sources |
| Strategy | `VS_4000_strategy` | Each sub folder is an individual strategy include prelimiary test, backtest, walkforward test, other test and live trade |
| Test | `VS_0003_test` | Include tools, generic function for different test |
| LiveTrade | `VS_0008_liveTrade` | Include tools, generic function for live trade or paper trade |
| Docs | `VS_0001_docs` | Include mark down file and text file to describe workspace |

### Data Ingestion (Multi-Source & `VS_6003`)
- **Role:** Dispatch non-live ingestion across diverse data sources (brokers, external data companies, APIs, CSV/flat files) under `VS_0006_dataFunc/VS_<number>_<desc>`.
- **Owns:** Root wrapper `ingest.py --source <number>` (with workspace `.venv` Python auto-selection and extra-arg forwarding), `test_ingest.py`, and per-source subfolder `config.yaml` files (`Ingest.program_name`).
- **Configured sources:**
  - `6003` (`VS_0006_dataFunc/VS_6003_GetMarketDataToDb`, `Ingest.program_name: 1min/ingest.py`): fetches historical bars from IB TWS/Gateway (`formatDate=2` UTC -> naive US/Eastern `datetime1`) into MariaDB `ticker1Min`/`ticker5Min`, and provides DB-only 1-min hole checking via `python ingest.py --source 6003 --check` (`hole_check.py`). Design: [VS_0001_docs/VS_6003_design.md](VS_6003_design.md).
  - `6007` (`VS_0006_dataFunc/VS_6007_GetMarkSixDataToDb`, `Ingest.program_name: F6007_loadMarkSixCsvToDb.py`): loads HKJC Mark Six CSV history idempotently into MariaDB `IBTradingDb.HKMarkSix`.

### Strategy VS_4003
- **Role:** Implement trading strategy 4003
- **Owns:** test, trade using strategy 4003
- **Must NOT:** use an RF gate or stn1/sln1 daily stops in walk-forward or the existing pure-AFL `S4003_live.py`; never run backtest parameter search or RF training inside a live-bar callback.
- **RF variant (implemented T8.2 code; acceptance pending):** `S4003_liveRF.py` reuses the base live infrastructure but loads one offline-trained model bundle and applies inference-only RF vetoes plus the selected daily stops, as specified in PRD FR-6A. The model producer is `3 BackTest/S4003_backtest.py`; liveRF is only a consumer.
- **Depends on:** Maria Db data and data got from Interactive broker; liveRF additionally depends on a validated `Live Trade.rfModelPath` model bundle and the S0001 feature engineer.
- **Design:** [VS_0001_docs/VS_4003_design.md](VS_0001_docs/VS_4003_design.md)

### Strategy VS_4007
- **Role:** ES 1-minute Kalman-RSI strategy S4007 (folder `VS_4000_strategy/VS_4007_20261210_ES`): Kalman-RSI entries (`K1`–`K4`, `KM`, `KL`, `KML`; baseline `KML + K4` with multi-minute MACD, ATR-normalized LR slope, ATR15 `minAtr/maxAtr` expansion, and `maxKfDistAtr` extension cap); exits by max-hold `n <= 60` bars, RSI14/Kalman-RSI trailing exit (`E0`–`E3`), ATR15 stop-loss, optional ATR15 profit-take (`3.5` baseline), and Friday 17:00 ET week-close flatten. New entries only Monday 18:00 → Friday 17:00 ET.
- **Owns:** `strategyS4007` in `2 Strategy/S4007_strategy.py`, `3 BackTest/S4007_backtest.py` (grid search + RF/LR purged walk-forward trainer; producer of `S4007_rf_model.pkl`), `4 Walk Forward Test/S4007_walkforward.py` (60d IIS / 1d OOS + gate), `5 OtherTest/S4007_lookAhead.py`, `5 OtherTest/S4007_monteCarlo.py`, `6 liveTrade/S4007_liveRF.py` (mandatory RF-enhanced live trader: MariaDB + IB 1-min bar stream, `S4007_v2` completed-bar RF veto gate, and Futu OpenD order execution via `VS_0008_liveTrade/futu/futuAutotrade.py` with `Live Trade.liveTrade=false` → `SIMULATE` paper account and `liveTrade=true` → `REAL` live account), local `config.yaml`, `readme.txt`.
- **Must NOT:** place live orders to IB (`S4007_liveRF.py` uses IB strictly for market data and logging-time `reqMktData` quotes, routing all orders to Futu OpenD); use RF/LR-enhanced results as base §4 acceptance evidence; run grid search or `fit()` inside live callbacks; import from `1 Prelimary Test` at runtime; enable `REAL` (`liveTrade=true`) before T9.4 controlled real-account protection acceptance is explicitly approved.
- **Depends on:** MariaDB `IBTradingDb.ticker1Min` (ticker `ES`) via `VS_0002_config/.env`; for `S4007_liveRF.py`, additionally IB TWS/Gateway (1-min bar stream/backfill), a promoted `Live Trade.rfModelPath` RF bundle, and a running Futu OpenD instance (`VS_0008_liveTrade/futu/futuAutotrade.py`).
- **Status:** Phases 0–8 & T9.1–T9.3 complete (59 offline tests). 12-month (`2025-12-12..2026-12-11`) PRD §4 base acceptance: Backtest `PASS` (WR `47.04%`, Sharpe `3.39`, `+103.89%`, DD `13.88%`), Walk-Forward `PASS` (WR `46.01%`, Sharpe `3.80`, `+88.90%`, DD `7.13%`), Look-Ahead `CLEAN`, Monte Carlo `PASS` (bootstrap 95th-pct Max DD `17.21% <= 20%` at `$40,000` capital). Live RF validation: `T9.1` RF bundle promoted, `T9.2` IB `OBSERVE` `PASS` (`47.35 ms` RF inference), `T9.3` Futu OpenD `SIMULATE` paper lifecycle `PASS` on `US.ES2612` (`********0742`, zero final position/orders); `T9.4` `REAL` remains `NO-GO`.
- **Design/tasks:** [VS_4007_design.md](VS_4007_design.md), [TASKS/VS_4007_task.md](TASKS/VS_4007_task.md)

### Strategy VS_4006
- **Role:** Predict the six main Hong Kong Mark Six balls for a requested draw using only earlier draws.
- **Implementation:** `2 Strategy/S4006_strategy.py` orchestrates data, causal cutoff/features, ensemble evaluation and candidates; `S4006_mechanisms.py` implements M1-M10; `6 liveTrade/S4006_live.py` provides the direct on-demand CLI.
- **Depends on:** Read-only access to MariaDB `IBTradingDb.HKMarkSix`; no Interactive Brokers connection, root live wrapper mapping or order flow.
- **Verification/status:** 27 offline tests pass under `.venv`; real future/historical cutoff commands and reproducibility checks pass. The 300-draw causal walk-forward and shuffled control both return `NO_PREDICTIVE_EDGE`.
- **Design/tasks:** [VS_0001_docs/VS_4006_design.md](VS_4006_design.md), [TASKS/VS_4006_tasks.md](TASKS/VS_4006_tasks.md)

### Futu OpenD execution adapter
- **Role:** Provide an independent Futu `doTrade0` order-execution adapter without changing the IB path or selecting Futu in any existing strategy.
- **Implementation:** `VS_0008_liveTrade/futu/futuAutotrade.py` uses trade contexts only, caller prices/tick, exact account/order IDs, monotonic application timeouts, persistent parent/protection/OCO groups, and explicit `supervise_once()` pumping.
- **Verification/status:** 39 Futu offline tests plus 13 existing IB order-TIF regressions pass. Read-only SIMULATE reconnect/baseline checks pass. The 2026-12-07 market/limit DAY paper run was rejected during non-trading hours with zero accepted orders and zero final exposure/working test orders; open-session lifecycle acceptance and REAL approval remain pending.
- **Design/tasks:** [futu_design.md](futu_design.md), [TASKS/futu_tasks.md](TASKS/futu_tasks.md)


## 2. Data Model

Refer to `VS_0007_dbAndFile/mariaDB`, schema `IBTradingDb`: `ticker1Min` (1-min bars), `ticker5Min` (5-min bars)

## 3. Strategy structure

- Each sub-folder under VS_4000_strategy implements a strategy 
- Prelimary test: Prelimiary Testing program
- Strategy: actual strategy class for different test and live trade
- BackTest: Backtest strategy class
- Walk Forward Test: Walk-forward strategy class
- OtherTest: Look-ahead and Monte Carlo test classes
- LiveTrade: Live trading class


## 4. Flows

### Ingest

`ingest.py --source <number> [extra args]` -> resolve `VS_0006_dataFunc/VS_<number>_<desc>/config.yaml` (`Ingest.program_name`) -> run source program:
- `--source 6003`: `VS_6003_GetMarketDataToDb/1min/ingest.py` -> `ibMarketData.getAllTypesTicketDataWithTimeFromIB` -> IB TWS/Gateway `reqHistoricalData` -> MariaDB upsert (`--check` runs DB-only `hole_check.py`)
- `--source 6007`: `VS_6007_GetMarkSixDataToDb/F6007_loadMarkSixCsvToDb.py` -> read HKJC Mark Six CSV -> MariaDB `HKMarkSix` upsert

### Backtest

`backtest.py` --strategy <id> -> call VS_4000_strategy/VS_<id>_<YYYYMMDD>_<SYMBOL>/3 BackTest/S<id>_backtest.py, run back test of strategy <id>

### Walk-forward

`walkforward.py` --strategy <id> -> call VS_4000_strategy/VS_<id>_<YYYYMMDD>_<SYMBOL>/4 Walk Forward Test/S<id>_walkforward.py, run walkforward test of strategy <id>


### Other Test
`lookAhead.py` --strategy 4003 --name lookAhead -> call VS_4000_strategy/VS_<id>_<YYYYMMDD>_<SYMBOL>/5 OtherTest/S<id>_lookAhead, run look ahead test of strategy <id>
`monteCarlo.py` --strategy 4003 --name monteCarlo -> call VS_4000_strategy/VS_<id>_<YYYYMMDD>_<SYMBOL>/5 OtherTest/S<id>_monteCarlo.py, run monteCarlo test of strategy <id>


### Live

Implemented RF wrapper (T8.3/S4007 T8.6): `liveTrade.py --strategy S4003` -> `VS_4000_strategy/VS_4003_20260827_ES/6 liveTrade/S4003_liveRF.py` and `liveTrade.py --strategy S4007` -> `VS_4000_strategy/VS_4007_20261210_ES/6 liveTrade/S4007_liveRF.py` (IB 1-min stream + mandatory RF gate + Futu OpenD `futuAutotrade.doTrade0` execution). Both RF targets are explicit, with actionable missing-file errors and no silent fallback to base. The pure-AFL base remains available only through its direct program path for S4003; other strategy mappings are unchanged.

### Offline RF training and liveRF inference (implemented T8.2/T8.3 code; acceptance pending)

1. Operator completes DB ingestion/hole checks and sets a rolling `Backtest Test` window ending at the latest complete trading day.
2. `backtest.py --strategy S4003` -> `S4003_backtest.py` performs the two-phase parameter search and RF training offline, then writes `S4003_4_randomforest_model.pkl` to `Backtest Test.outputFolder`.
3. Operator reviews the targets/model metadata and promotes the validated candidate to the separate active path configured by `Live Trade.rfModelPath`; a failed candidate leaves the previous active model unchanged.
4. While flat with no pending orders, operator restarts `6 liveTrade/S4003_liveRF.py`. Startup atomically loads the model, feature names, thresholds, w1/n1/e1 and stn1/sln1 from that bundle.
5. Each new one-minute bar follows: append stream bar -> `_prepare` on the rolling window -> skip RF when there is no eligible entry -> otherwise build S0001 features through the completed signal bar -> one `predict_proba` call -> long/short threshold veto -> persist/reapply the decision -> `simulate_with_daily_stops` with the saved parameters and `simulate_stop_profit=False` -> existing reconciliation/`doTrade0`/DB/log paths. Stop/profit is broker-authoritative; simulated stop/profit crossings do not flatten state or consume n-bar eligibility, while actual broker-flat reconciliation clears adopted engine trades to prevent duplicate exits.
6. LiveRF never loads the candidate automatically, never trains or searches per bar, and never changes model parameters during an open trade. Detailed requirements are in PRD FR-6A and VS_4003_design.md.

### Queued order dispatch (T8.6/T4.13; offline- and paper-validated)
IB callbacks enqueue immutable, de-duplicated order requests rather than calling `doTrade0` directly. After callbacks return, the main IB event-loop path executes one request at a time on the existing connection, prioritizing safety exits and Friday flattening, then drains signal-log writes. A guard in `ibAutotrade.py` rejects callback-context order submission before any order is placed. Failed or uncertain submissions preserve last-known state, block new entries and reconcile actual IB positions/open orders/executions; exits and reversals remain unresolved until broker execution/position evidence confirms them. Reversal calls use independent one-contract Day exit and GTD entry orders with a one-contract bracket, preserving strategy leg/price semantics without a combined 2x bracket parent. This boundary applies to base live and liveRF.

