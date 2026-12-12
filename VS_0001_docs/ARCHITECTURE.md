# ARCHITECTURE — ES Algo Trading System

## 1. Components

### Foundation
| Component | File/Folder | Responsibility |
| --- | --- | --- |
| Config | `config.yaml` | Global parameters applied to whole workspace |
| Ingest | ``VS_6003_GetMarketDataToDb` | Connect, request historical bars, subscribe live bars, save to Database|
| Strategy | `VS_4000_strategy` | Each sub folder is an individual strategy include prelimiary test, backtest, walkforward test, other test and live trade |
| Test | `VS_0003_test` | Include tools, generic function for different test |
| LiveTrade | `VS_0008_liveTrade` | Include tools, generic function for live trade or paper trade |
| Docs | `VS_0001_docs` | Include mark down file and text file to describe workspace |

### Strategy VS_4003
- **Role:** Implement trading strategy 4003
- **Owns:** test, trade using strategy 4003
- **Must NOT:** use an RF gate or stn1/sln1 daily stops in walk-forward or the existing pure-AFL `S4003_live.py`; never run backtest parameter search or RF training inside a live-bar callback.
- **RF variant (implemented T8.2 code; acceptance pending):** `S4003_liveRF.py` reuses the base live infrastructure but loads one offline-trained model bundle and applies inference-only RF vetoes plus the selected daily stops, as specified in PRD FR-6A. The model producer is `3 BackTest/S4003_backtest.py`; liveRF is only a consumer.
- **Depends on:** Maria Db data and data got from Interactive broker; liveRF additionally depends on a validated `Live Trade.rfModelPath` model bundle and the S0001 feature engineer.
- **Design:** [VS_0001_docs/VS_4003_design.md](VS_0001_docs/VS_4003_design.md)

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

`ingest.py` -> VS_6003_GetMarketDataToDb -> ibMarketData ->  getAllTypesTicketDataWithTimeFromIB -> IBClient.connect -> reqHistoricalData(1 min, range) -> save to DB -> disconnect

### Backtest

`backtest.py` --strategy <id> -> call VS_4000_strategy/VS_<id>_<YYYYMMDD>_<SYMBOL>/3 BackTest/S<id>_backtest.py, run back test of strategy <id>

### Walk-forward

`walkforward.py` --strategy <id> -> call VS_4000_strategy/VS_<id>_<YYYYMMDD>_<SYMBOL>/4 Walk Forward Test/S<id>_walkforward.py, run walkforward test of strategy <id>


### Other Test
`lookAhead.py` --strategy 4003 --name lookAhead -> call VS_4000_strategy/VS_<id>_<YYYYMMDD>_<SYMBOL>/5 OtherTest/S<id>_lookAhead, run look ahead test of strategy <id>
`monteCarlo.py` --strategy 4003 --name monteCarlo -> call VS_4000_strategy/VS_<id>_<YYYYMMDD>_<SYMBOL>/5 OtherTest/S<id>_monteCarlo.py, run monteCarlo test of strategy <id>


### Live

Implemented RF wrapper (T8.3): `liveTrade.py --strategy S4003` -> `VS_4000_strategy/VS_4003_20260827_ES/6 liveTrade/S4003_liveRF.py`. The RF target is explicit, with an actionable missing-file error and no silent fallback to base. The pure-AFL base remains available only through its direct program path for S4003; other strategy mappings are unchanged.

### Offline RF training and liveRF inference (implemented T8.2/T8.3 code; acceptance pending)

1. Operator completes DB ingestion/hole checks and sets a rolling `Backtest Test` window ending at the latest complete trading day.
2. `backtest.py --strategy S4003` -> `S4003_backtest.py` performs the two-phase parameter search and RF training offline, then writes `S4003_4_randomforest_model.pkl` to `Backtest Test.outputFolder`.
3. Operator reviews the targets/model metadata and promotes the validated candidate to the separate active path configured by `Live Trade.rfModelPath`; a failed candidate leaves the previous active model unchanged.
4. While flat with no pending orders, operator restarts `6 liveTrade/S4003_liveRF.py`. Startup atomically loads the model, feature names, thresholds, w1/n1/e1 and stn1/sln1 from that bundle.
5. Each new one-minute bar follows: append stream bar -> `_prepare` on the rolling window -> skip RF when there is no eligible entry -> otherwise build S0001 features through the completed signal bar -> one `predict_proba` call -> long/short threshold veto -> persist/reapply the decision -> `simulate_with_daily_stops` with the saved parameters and `simulate_stop_profit=False` -> existing reconciliation/`doTrade0`/DB/log paths. Stop/profit is broker-authoritative; simulated stop/profit crossings do not flatten state or consume n-bar eligibility, while actual broker-flat reconciliation clears adopted engine trades to prevent duplicate exits.
6. LiveRF never loads the candidate automatically, never trains or searches per bar, and never changes model parameters during an open trade. Detailed requirements are in PRD FR-6A and VS_4003_design.md.

### Queued order dispatch (T8.6/T4.13; offline- and paper-validated)
IB callbacks enqueue immutable, de-duplicated order requests rather than calling `doTrade0` directly. After callbacks return, the main IB event-loop path executes one request at a time on the existing connection, prioritizing safety exits and Friday flattening, then drains signal-log writes. A guard in `ibAutotrade.py` rejects callback-context order submission before any order is placed. Failed or uncertain submissions preserve last-known state, block new entries and reconcile actual IB positions/open orders/executions; exits and reversals remain unresolved until broker execution/position evidence confirms them. Reversal calls use independent one-contract Day exit and GTD entry orders with a one-contract bracket, preserving strategy leg/price semantics without a combined 2x bracket parent. This boundary applies to base live and liveRF.

