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
- **Must NOT:** use the backtest-only RF gate or stn1/sln1 daily stops in walk-forward or live (they are research-only per PRD FR-3); production uses the pure-AFL strategyS4003 engine (PRD FR-6).
- **Depends on:** Maria Db data and data got from Interactive broker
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

`liveTrade.py --strategy 4003` -> call VS_4000_strategy/VS_<id>_<YYYYMMDD>_<SYMBOL>/6 liveTrade/S<id>_live.py`, live trade strategy <id>

