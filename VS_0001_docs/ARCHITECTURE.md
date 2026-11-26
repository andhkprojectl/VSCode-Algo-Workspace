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
5. Each new one-minute bar follows: append stream bar -> `_prepare` on the rolling window -> skip RF when there is no eligible entry -> otherwise build S0001 features through the completed signal bar -> one `predict_proba` call -> long/short threshold veto -> persist/reapply the decision -> `simulate_with_daily_stops` with the saved parameters -> existing reconciliation/`doTrade0`/DB/log paths.
6. LiveRF never loads the candidate automatically, never trains or searches per bar, and never changes model parameters during an open trade. Detailed requirements are in PRD FR-6A and VS_4003_design.md.

### Queued order dispatch (T8.6/T4.13; offline- and paper-validated)
IB callbacks enqueue immutable, de-duplicated order requests rather than calling `doTrade0` directly. After callbacks return, the main IB event-loop path executes one request at a time on the existing connection, prioritizing safety exits and Friday flattening, then drains signal-log writes. A guard in `ibAutotrade.py` rejects callback-context order submission before any order is placed. Failed or uncertain submissions preserve last-known state, block new entries and reconcile actual IB positions/open orders/executions; exits and reversals remain unresolved until broker execution/position evidence confirms them. Reversal calls use independent one-contract Day exit and GTD entry orders with a one-contract bracket, preserving strategy leg/price semantics without a combined 2x bracket parent. This boundary applies to base live and liveRF.

