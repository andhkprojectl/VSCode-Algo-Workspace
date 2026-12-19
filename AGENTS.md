# AGENTS.md — Project Context for AI Assistant

## Project Overview
Automated trading and research system for Multiple strategies, each strategy trades or analyzes its own symbols/datasets, timeframe, broker.
Data ingestion supports multiple sources via `python ingest.py --source <number>` (brokers such as Interactive Brokers, external providers such as HKJC, APIs, and CSV files); live streaming market data for intraday strategies comes from Interactive Brokers (IB) via the TWS/Gateway API.
The system supports 5 modes: data ingestion, backtesting, walk forward test, other test, and live trading.
Some files already exists in the workspace. Keep files unchanged if file name not specific in project structure

## Tech Stack
- Language: Python 3.13+
- IB connectivity: Either via IB gateway or IB TWS
- Data storage: MariaDB. Already exists MariaDB. Schema, user and table structure refer to `VS_0007_dbAndFile\mariaDB`
- Data processing: pandas, numpy
- Config: Global configuration (`VS_0002_config/config.yaml`), per-source ingestion `config.yaml` (`VS_0006_dataFunc/VS_<number>_<desc>/config.yaml`), and local strategy `config.yaml` (never hardcode credentials)
- Tests: pytest

## Project Structure
```
VSCode Algo Workspace/
├── AGENTS.md
├── .gitignore                        # excludes .env, __pycache__, .venv
├── ingest.py                         # multi-source CLI wrapper: python ingest.py --source <number> -> reads VS_0006_dataFunc/VS_<number>_<desc>/config.yaml (Ingest.program_name); auto-selects workspace .venv Python
├── test_ingest.py                    # offline unit & workspace-resolution tests for multi-source ingest.py (6003 & 6007)
├── backtest.py                         
├── walkforward.py                      
├── lookAhead.py                        
├── monteCarlo.py                       
├── liveTrade.py                        # CLI wrapper (implemented T8.3/S4007 T8.6): auto-selects workspace .venv Python; explicitly maps S4003 -> S4003_liveRF.py and S4007 -> S4007_liveRF.py with actionable missing-RF-file errors and no base fallback
├── test_liveTrade.py                   # 8 wrapper tests: project-venv relaunch/no-loop, S4003 & S4007 RF selection, missing-RF no-fallback errors, unrelated strategy regression, main argv/subprocess forwarding
├── VS_0001_docs
│   ├── PRD.md
│   ├── ARCHITECTURE.md
│   ├── TASKS.md
│   ├── VS_6003_design.md   # Source 6003 (VS_6003_GetMarketDataToDb) IB -> MariaDB ingestion & --check hole-checker design
│   ├── VS_4007_design.md   # S4007 design (Phases 0-8 & T9.1-T9.3 complete; 4/4 base PASS, IB OBSERVE & Futu SIMULATE paper PASS; REAL T9.4 NO-GO)
│   ├── TASKS
│   │   ├── VS_4003.md      # fucntion spec of strategy in VS_4003_20260827_ES 
│   │   └── VS_4007_task.md # S4007 task breakdown (Phases 0-8 & T9.1-T9.3 complete; REAL T9.4 NO-GO)
├── VS_0002_config
│   ├── .env                          # IB / MariaDB credentials (never commit)
│   ├── .env.example                  # template of the .env keys
│   └── config.yaml                   # global configuration
├── VS_0003_test
│   ├── backtest.py             # backtest functions, called from strategy files in VS_4000_strategy
│   ├── monteCarloSimulation.py # Monte Carlo functions, called from strategy files in VS_4000_strategy
│   ├── walkForwardTest.py     # walk-forward test functions, called from strategy files in VS_4000_strategy
│   └── otherTest.py            # other tests (e.g. look-ahead test), called from strategy files in VS_4000_strategy
├── VS_0006_dataFunc            # data/feature programs that serve other programs in the workspace
│   ├── VS_6000_DataSource
│   │   ├── ibMarketData.py               # get market data from IB and save to local MariaDB
│   │   └── yFinanceMarketData.py         # get market data from yFinance
│   ├── VS_6001_GetMarketDataToCsv
│   │   ├── NVDA_20250101_20260430_5Min.py      # get 5-min NVDA data from IB, save to csv
│   │   └── NVDA_20260101_20260615_1Min.py      # get 1-min NVDA data from IB, save to csv
│   ├── VS_6002_findAlpha
│   │   └── 2 Strategy
│   │       ├── S6002_1_GenStatisticsRelationCsvFile.py      # generate statistics-relation csv for alpha research
│   │       └── test_S6002_1_GenStatisticsRelationCsvFile.py
│   ├── VS_6003_GetMarketDataToDb
│   │   ├── config.yaml                         # source 6003 config: Ingest.program_name=1min/ingest.py + IB/MariaDB params
│   │   ├── 1min
│   │   │   ├── ingest.py                       # source 6003 program: params from VS_6003_GetMarketDataToDb/config.yaml; --check = DB-only hole check
│   │   │   ├── hole_check.py                   # pure CME 1-min hole-detection logic
│   │   │   ├── test_ingest_holes.py            # offline hole_check unit tests
│   │   │   └── DB_NQ_20250101_20260702_1Min.py # 1-min NQ data from IB -> MariaDB ticker1Min
│   │   └── 5min
│   │       ├── DB_NQ_20250101_20260702_5Min.py   # 5-min NQ data from IB -> MariaDB ticker5Min
│   │       └── DB_NVDA_20250101_20260430_5Min.py # 5-min NVDA data from IB -> MariaDB ticker5Min
│   ├── VS_6004_GetDataFromMariaDb
│   │   └── VS_6004_GetDataFromMariaDb.py   # load_1Min_data_from_db: read 1-min bars from MariaDB
│   ├── VS_6005_GetLiveTradeData
│   │   ├── VS_6005_0_desc.txt            # overall description of the live-trade data programs
│   │   ├── VS_6005_1_1min_glm.py         # getLiveTradeIB1MinData: consolidate MariaDB + IB live 1-min bars into df
│   │   ├── VS_6005_2_1min_glm.md         # requirement doc for VS_6005_1
│   │   └── test
│   │       └── test_VS_6005_1.py
│   ├── VS_6006_FeatureEngineering
│   │   ├── F6006_FeatureScoreRanker_1_glm.py   # feature score ranker for strategies in VS_4000_strategy
│   │   ├── F6006_GeneralFeature_1_kimi.py      # feature engineering (kimi variant)
│   │   ├── F6006_GeneralFeature_2_glm.py       # feature engineering (glm variant)
│   │   └── F6006_GeneralFeature_2_glm.md       # requirement doc for F6006_GeneralFeature_2_glm.py
│   └── VS_6007_GetMarkSixDataToDb
│       ├── config.yaml                         # source 6007 config: Ingest.program_name=F6007_loadMarkSixCsvToDb.py + CSV/table params
│       ├── F6007_loadMarkSixCsvToDb.py         # load HKJC Mark Six CSV draws into MariaDB IBTradingDb.HKMarkSix
│       └── F6007_prompt_1.txt
├── VS_0007_dbAndFile
│   ├── mariaDB
│   │   ├── mariaDb.md              # doc for mariaDb.py
│   │   ├── mariaDb.py              # MariaDB bar upserts and idempotent live-trade execution persistence
│   │   └── sql
│   │       ├── createIBDbUser.sql      # create database schema, user and privileges for IBTradingDb
│   │       ├── createTicker1Min.sql    # create ticker1Min table
│   │       ├── createTicker5Min.sql    # create ticker5Min table
│   │       ├── createTradeExecution.sql # create tradeExecution table for actual IB fills
│   │       └── migrateTicker5Min_datetime1.sql  # migration: adjust datetime column of ticker5Min
│   └── sqlIte
│       ├── sql
│       │   ├── SQLite1.sql
│       │   └── ticker.sql
│       └── ticker.db               # local SQLite ticker database
├── VS_4000_strategy
│   ├── VS_4002_20260620_NVDA
│   │   ├── 1 Prelimary Test
│   │   │   ├── open_router_token_cost.docx
│   │   │   ├── plan_backtest_S8002_V1.txt
│   │   │   └── plan_strategy_S8002_V1.txt
│   │   ├── 2 Strategy
│   │   │   └── S8002_1_BB.py           # Bollinger Band strategy
│   │   └── 3 BackTest                  # (empty - reserved)
│   ├── VS_4003_20260827_ES             # ES intraday strategy family
│   │   ├── 1 Prelimary Test
│   │   │   ├── prompt_strategy_S4003_V1.txt        # original requirement
│   │   │   ├── prompt_strategy_S4003_kimi_V1.md    # kimi plan doc
│   │   │   └── prompt_strategy_S4003_fm_glm_V1.md  # glm plan doc
│   │   │   ├── S4003_1_glm.py                  # base engine: strategy logic + MariaDB loader (AFL parity port)
│   │   │   ├── S4003_1_kimi.py                 # kimi variant of the base engine
│   │   │   ├── S4003_2_randomforest_glm.py     # RandomForest ML gate on base signals
│   │   │   ├── S4003_2_randomforest_kimi.py    # kimi variant
│   │   │   ├── S4003_3_randomforest_glm.py     # shared helpers: param grids, walk-forward utils, exit cost
│   │   │   ├── S4003_3_randomforest_kimi.py    # kimi variant
│   │   │   ├── S4003_4_linearRegression_glm.py # OLS gate variant
│   │   │   ├── S4003_4_randomforest_glm.py     # daily stop-loss/take-profit test (stn1/sln1)
│   │   │   ├── S4003_5_randomforest_glm.py     # walk-forward helpers: simulate_window, metrics, sharpe
│   │   │   ├── S4003_6_randomforest_glm.py     # target-driven WF with OOS-day gate
│   │   │   ├── S4003_7_randomforest_glm.py     # WF with OOS-day gate + calibration window (IS 14d)
│   │   │   ├── S4003_8_randomforest_glm.py     # rolling WF: IIS 60d -> OOS 7d, step 1 day, 1-year span
│   │   │   ├── kimi variants: S4003_{4_linearRegression,4_randomforest,5_linearRegression,5_randomforest,6_randomforest}_kimi.py, S4003_{7,8}_randomforest_kimi.py
│   │   │   ├── S4003_9_randomforest_kimi.py      # speed-optimized port of the pre-determinism S4003_walkforward.py (outputs NOT identical after the FR-4 determinism rules)
│   │   │   ├── amibroker
│   │   │   │   ├── backtest_4003_1 trim_4_python.afl   # AmiBroker AFL source of the port
│   │   │   │   ├── backtest_4003_1 trim_4_python.apx   # AmiBroker analysis project
│   │   │   │   └── backtest_4003_1 - Backtest Report.html
│   │   │   ├── run_log.txt
│   │   │   └── requirement variants: S4003_{2..8}_*.txt (glm/kimi ur, OLS/RF per program)
│   │   ├── 2 Strategy
│   │   │   └── S4003_strategy.py             # strategy class strategyS4003 + loadStrategyConfig (TASKS.md T1.1)
│   │   ├── 3 BackTest
│   │   │   └── S4003_backtest.py             # offline two-phase search + RF trainer; model bundle now includes symbol/timeframe/training window/createdAt/entryPriceMode/featureVersion for liveRF (TASKS.md T2.2/T8.2)
│   │   ├── 4 Walk Forward Test
│   │   │   └── S4003_walkforward.py          # rolling IIS/OOS walk-forward with OOS-day gate, speed-optimized engine path (_simulate_fast + warm-up truncation) (TASKS.md T2.1)
│   │   ├── 5 OtherTest
│   │   │   ├── S4003_lookAhead.py            # look-ahead bias test, verdict CLEAN (TASKS.md T3.1)
│   │   │   └── S4003_monteCarlo.py           # Monte Carlo over trade P&L, percentile html (TASKS.md T3.2)
│   │   ├── 6 liveTrade
│   │   │   ├── S4003_live.py                 # live loop: 3-month MariaDB init + IB gap backfill; keepUpToDate bars -> fixed-parameter _simulate_fast with simulate_stop_profit=False -> immutable order queue -> main-loop doTrade0 on the same IB connection; broker-only stop/profit brackets with n-bar preserved; callback-order guard, failure-safe broker position/order/execution reconciliation and no automatic retry; 8-min bar flush; 17-column PLACE_ORDER/FILL_ORDER/CANCELLED_ORDER CSV with parentOrderId on fills and main-loop reqMktData snapshots; config reload, session gates, Friday flatten, 14-attempt reconnect and data-gap repair; T4.14 parentOrderId and T4.15 broker-authoritative exits offline- and paper-validated (TASKS.md T4.1/T4.4/T4.7/T4.8/T4.11/T4.12/T4.13/T4.14/T4.15/T8.1/T8.4/T8.5/T8.6)
│   │   │   ├── test_S4003_live.py            # 103 offline tests: order mapping/OBSERVE, 17-column logs/parentOrderId/quotes/cancellations, stop/profit crossing followed by n-bar, actual child-fill/broker-flat reconciliation, debug/DB/reconnect/data-gap coverage, plus T8.6 immutable callback queue, both reversals, cancellation+IB.sleep, dedup/priority, stale/pending suppression, failure-safe reconciliation and no retry
│   │   │   ├── S4003_liveRF.py               # IMPLEMENTED T8.2 code; go-live acceptance pending: subclass of base live with startup-validated rfModelPath bundle + SHA-256, completed-signal-bar S0001 inference only, persistent RF vetoes, simulate_with_daily_stops with simulated stop/profit disabled and n-bar preserved, separate decision/signal/debug/doTrade0 logs, queued non-nested quote capture, model-owned w1/n1/e1 and gateTake/isDebug-only reload (PRD FR-6A)
│   │   │   ├── test_S4003_liveRF.py          # 34 offline tests: model validation/hash/joblib, feature alignment/order, thresholds, frozen replay, persistent vetoes, RF_UNAVAILABLE, daily stops, config ownership, queued quotes/order model snapshots, 17-column parentOrderId logging/header rotation, stop/profit crossing followed by n-bar, real feature latency, trainer metadata, retry and reconnect/data-gap preservation
│   │   │   └── L4003_1_randomForest_glm.txt  # SUPERSEDED tombstone for base live only: S4003_live.py loads no RF model; separate liveRF inference is implemented under PRD FR-6A/T8.2 with go-live acceptance still pending
│   │   └── config.yaml                       # local strategy configuration (TASKS.md T0.1)
│   ├── VS_4004_20260204_NVDA           # NVDA intraday strategy family
│       ├── 1 Prelimary Test
│       │   ├── plan-nvdaFeatureAnalysis.prompt.md
│       │   ├── prompt_backtest_S8001.md            # backtest requirement
│       │   ├── prompt_lookAheadTest_S8001_V1.md    # look-ahead test requirement
│       │   ├── prompt_montecarlo_S8001_V1.md       # Monte Carlo test requirement
│       │   ├── prompt_strategy_S8001.md            # strategyIRB1000_V1 consolidated requirement (V1-V3)
│       │   └── readMe.md
│       ├── 2 Strategy
│       │   ├── S8001_1_ConvertInCubationNVDAByGemini.py
│       │   ├── S8001_2_ConvertFromGemini.py        # NVDA port of the IB autotrade program
│       │   ├── S8001_3_TestConvertPromptGemini.py
│       │   ├── S8001_4_GenerateFromPromptQwen37Max.py  # strategyIRB1000_V1 implementation
│       ├── 3 BackTest
│       │   ├── backtest_S8004_V1.py
│       ├── 4 Walk Forward Test             # (empty - reserved)
│       ├── 5 OtherTest
│       │   ├── lookAheadTest_S8004_v1.py   # look-ahead test for S8001_4
│       │   └── test_terminal.py
│       ├── 6 liveTrade                     # (empty - reserved)
│       ├── config.yaml                     # local strategy configuration
│       └── readMe.txt
│   ├── VS_4007_20261210_ES           # IMPLEMENTED Phases 0-8 & T9.1-T9.3 (59 offline tests; 12m Backtest/WF/LookAhead/MonteCarlo 4/4 PASS; IB OBSERVE & Futu SIMULATE paper PASS; REAL T9.4 NO-GO)
│   │   ├── 1 Prelimary Test          # S4007_research_log.md + temp/testing files only
│   │   ├── 2 Strategy
│   │   │   ├── S4007_strategy.py     # strategyS4007 + IndicatorCache + validateConfig + simulate_stop_profit flag (T1.1-T1.5, T8.2)
│   │   │   └── test_S4007_strategy.py # 24 offline unit tests
│   │   ├── 3 BackTest
│   │   │   ├── S4007_backtest.py     # reference_base + Phase A/B grid + RF/LR purged WF gate + dedicated S4007_rf_model.pkl (T2.1-T2.3, T8.2)
│   │   │   └── test_S4007_backtest.py # 5 offline unit tests
│   │   ├── 4 Walk Forward Test
│   │   │   ├── S4007_walkforward.py  # rolling 60d IIS / 1d OOS + gate (implemented T2.4-T2.5)
│   │   │   └── test_S4007_walkforward.py # 4 offline unit tests
│   │   ├── 5 OtherTest
│   │   │   ├── S4007_lookAhead.py    # 4-check look-ahead verifier (implemented T3.1)
│   │   │   ├── S4007_monteCarlo.py   # 5000-run bootstrap & shuffle Monte Carlo (implemented T3.2)
│   │   │   └── test_S4007_otherTest.py # 3 offline tests (CLEAN, shift(-1) LEAK, MC)
│   │   ├── 6 liveTrade
│   │   │   ├── S4007_liveRF.py       # IMPLEMENTED T8.3-T8.5 & T9.1-T9.3 verified (REAL T9.4 NO-GO): IB 1-min stream + mandatory S4007_v2 RF gate + Futu OpenD doTrade0 (liveTrade=false SIMULATE paper, liveTrade=true REAL live, observeOnly dry-run)
│   │   │   └── test_S4007_liveRF.py  # 20 offline tests (fake IB + fake Futu; bundle/SIMULATE/REAL/OBSERVE/veto/NBAR/RSI_TRAIL/reversals/Friday/17-col/14-attempt/gaps)
│   │   ├── test_S4007_wrappers.py    # 3 root-wrapper resolution & CLI forwarding tests (T4.1/T8.6)
│   │   ├── readme.txt
│   │   └── config.yaml               # Strategy/Backtest/WalkForward/LookAhead/MonteCarlo/Live Trade sections (T8.1)
│   └── VS_4006_20261128_MarkSix1     # Mark Six research prediction; no IB/order flow or root live wrapper
│       ├── 1 Prelimary Test          # S4006 source prompts
│       ├── 2 Strategy
│       │   ├── S4006_strategy.py     # strategyS4006, strict DB/cutoff/features, causal OOS ensemble, candidates and evaluation
│       │   └── S4006_mechanisms.py   # M1-M10 mechanisms; NumPy ensemble optimizer; M6 defaults to sklearn hist (LightGBM optional)
│       ├── 6 liveTrade
│       │   ├── S4006_live.py         # direct --draw_id/--output_num/-n CLI; optional --evaluate research report
│       │   └── test_S4006_live.py    # CLI output/error tests
│       ├── config.yaml               # poolSize=49 for current history, model/evaluation parameters; no credentials
│       └── test_S4006_strategy.py    # data/cutoff/all-mechanism/ensemble/candidate/evaluation tests
├── VS_0008_liveTrade
│   ├── ibAutotrade.py              # doTrade0: IB bracket-order trading (port of autoTrade.afl doTrade00)
│   ├── futu
│   │   ├── futuAutotrade.py          # Futu OpenD doTrade0: trade-only contexts, supervised groups/OCO/timeouts; REAL acceptance pending
│   │   ├── test_futuAutotrade.py     # 39 offline fake-context tests; no OpenD/quote/paper/real orders
│   │   ├── phase5_paper_validation.py # SIMULATE-only manual market/limit DAY harness with exact-ID cleanup
│   │   └── futu_prompt1.txt         # original Futu documentation requirement
│   ├── IB
│   │   ├── displayIBLiveInfo.py    # display IB live info (see displayLiveInfo.txt)
│   │   ├── displayLiveInfo.txt     # description for displayIBLiveInfo.py
│   │   └── autotrade
│   │       ├── ibAutotrade.md            # doc for ibAutotrade.py
│   │       ├── L8001_autotrade_step.txt  # build notes
│   │       ├── amibroker
│   │       │   └── autoTrade.afl         # AmiBroker AFL source of doTrade0
│   │       └── test                      # T1001_x order tests (buy/sell/short/cover ES)
│   └── test
│       └── convert_autoTrade_by_gemini.py
```

## Commands
(under workspace root)
- Ingest data (multi-source): `python ingest.py --source <number>` (resolves `VS_0006_dataFunc/VS_<number>_<desc>/config.yaml` -> `Ingest.program_name`, e.g. `python ingest.py --source 6003` for IB -> MariaDB bars, `python ingest.py --source 6003 --check` for DB-only 1-min hole check, `python ingest.py --source 6007` for HKJC Mark Six CSV -> MariaDB; see TASKS.md Phase T7.1 and `VS_0001_docs/VS_6003_design.md`)
- Backtest: `backtest.py`, see TASKS.md Phase T7.2
- Walk-forward: `walkforward.py`, see TASKS.md Phase T7.3
- Other Test (Look Ahead): `lookAhead.py`, see TASKS.md Phase T7.4
- Other Test (MonteCarlo): `monteCarlo.py`, see TASKS.md Phase T7.5 
- live trade RF wrapper (implemented T8.3; go-live acceptance pending): `python liveTrade.py --strategy S4003` automatically re-runs with workspace `.venv` Python when needed, then explicitly selects `S4003_liveRF.py` rather than `S4003_live.py`, with an actionable missing-file error and no base fallback; model comes from `Live Trade.rfModelPath` after daily offline training/manual promotion (PRD FR-6A)
- live trade RF direct (implemented T8.2): `python "VS_4000_strategy/VS_4003_20260827_ES/6 liveTrade/S4003_liveRF.py"`; requires the same validated operator-promoted model
- base live trade (existing pure-AFL direct command only): `python "VS_4000_strategy/VS_4003_20260827_ES/6 liveTrade/S4003_live.py"`; the S4003 wrapper no longer selects base after T8.3
- S4006 Mark Six research prediction (direct only, no IB/orders): `python "VS_4000_strategy/VS_4006_20261128_MarkSix1/6 liveTrade/S4006_live.py" --draw_id 2026125N --output_num 8 -n 10`; append `--evaluate` with `--output_num 6 -n 1` for the causal walk-forward report. Current research verdict: NO_PREDICTIVE_EDGE
- S4007 (Phases 0-8 & T9.1-T9.3 complete, 59 offline tests, 12m Backtest/WF/LookAhead/MonteCarlo 4/4 PRD §4 PASS, IB OBSERVE & Futu SIMULATE paper PASS; REAL T9.4 NO-GO): `python backtest.py --strategy S4007`, `python walkforward.py --strategy S4007`, `python lookAhead.py --strategy S4007`, `python monteCarlo.py --strategy S4007`, `python liveTrade.py --strategy S4007` (explicitly selects `6 liveTrade/S4007_liveRF.py`; `Live Trade.liveTrade: false` = Futu `SIMULATE` paper, `true` = Futu `REAL` live).
- Futu offline adapter tests: `python -m pytest VS_0008_liveTrade/futu/test_futuAutotrade.py -q`; 39 fake-context tests, no OpenD/orders.
- Futu SIMULATE-only manual paper harness: `python VS_0008_liveTrade/futu/phase5_paper_validation.py --output "C:/Project/ProjectLife/VSCode Algo Workspace DataFile/trade_log/futu_phase5/paper_validation_20261207.json"`; use only during paper trading hours, inspect zero final exposure/working test orders. Open-session acceptance and REAL approval remain pending; no root wrapper selects Futu.

               



## Code Conventions
- snake_case for folder, PascalCase for classes, camelCase for functions
- Every strategy has a individual folder under VS_4000_strategy. The strategy is an individual class within a py program
- Each strategy folder has its own config.yaml configuration file and its own readme.txt to describe the strategy
- Each strategy folder has its own backtest, walkforward test, other test folder, generate output to its own folder
- Each strategy folder has its own live trade folder, run its own strategy class for live trade
- Backtet, walkforward, other test, live trade are indvidual functions and able to run strategy class
- Signal enum: `BUY`, `SELL`, `SHORT`, `COVER`, `HOLD` (long/short both supported).
- Never commit IB credentials. Use `.env` + `config.yaml`.
- ignore holiday, weekend of CME, no trade and no data got for these days


## Safety / Constraints
- folder VS_0005_monitor, VS_9999_test_program reserved, ignore 
- Before live trade, must pass backtest, walkforward test, other test
