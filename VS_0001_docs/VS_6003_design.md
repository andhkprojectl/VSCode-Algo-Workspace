# Design — VS_6003 Interactive Brokers Market-Data Ingestion (`VS_6003_GetMarketDataToDb`)

This document owns all source-specific design and operational contracts for data-ingestion source `6003` (`VS_0006_dataFunc/VS_6003_GetMarketDataToDb`). Generic multi-source Data Ingestion dispatch rules (`python ingest.py --source <number>`) live in `VS_0001_docs/PRD.md` (FR-1).

## FR-6003-1 Objective, Identity, and Scope

- Ingestion source ID: `6003` (`VS_6003`).
- Source folder: `VS_0006_dataFunc/VS_6003_GetMarketDataToDb`.
- Source configuration: `VS_0006_dataFunc/VS_6003_GetMarketDataToDb/config.yaml` (`Ingest.program_name: 1min/ingest.py`).
- Root CLI commands:
  - Ingest historical bars from IB to MariaDB: `python ingest.py --source 6003`
  - Run DB-only data-completeness hole check: `python ingest.py --source 6003 --check`
  - Optional custom config override: `python ingest.py --source 6003 --config <path>`
- Active ingestion entry point: `VS_0006_dataFunc/VS_6003_GetMarketDataToDb/1min/ingest.py`.
- Pure hole-checker module: `VS_0006_dataFunc/VS_6003_GetMarketDataToDb/1min/hole_check.py` (unit tests in `1min/test_ingest_holes.py`).
- Existing standalone historical scripts (retained unchanged):
  - `1min/DB_NQ_20250101_20260702_1Min.py` (1-min NQ -> `ticker1Min`)
  - `5min/DB_NQ_20250101_20260702_5Min.py` (5-min NQ -> `ticker5Min`)
  - `5min/DB_NVDA_20250101_20260430_5Min.py` (5-min NVDA -> `ticker5Min`)
- Shared dependencies:
  - `VS_0006_dataFunc/VS_6000_DataSource/ibMarketData.py` (`getAllTypesTicketDataWithTimeFromIB`)
  - `VS_0007_dbAndFile/mariaDB/mariaDb.py` (`saveDfToTicker5Min`)
  - `VS_0002_config/.env` (`DB_HOST`, `DB_PORT`, `DB_USER`, `DB_PASSWORD`, `DB_NAME`)

## FR-6003-2 Interactive Brokers Connection and Bar Timestamp Contract

- Connect to Interactive Brokers TWS or IB Gateway (paper account first: IB Gateway paper `4002`, TWS paper `7497`; live ports `4001` / `7496`).
- Multiple programs/configurations are supported under `VS_6003_GetMarketDataToDb` for different symbols, date/time windows, and bar timeframes (such as 1-minute or 5-minute bars). The active program executed by `python ingest.py --source 6003` is selected by `Ingest.program_name` in `VS_0006_dataFunc/VS_6003_GetMarketDataToDb/config.yaml`.
- Fetch bounded historical intraday chunks via `ibMarketData.getAllTypesTicketDataWithTimeFromIB(conn1=None, symbolName=..., startDate=..., startTime=..., endDate=..., endTime=..., period1=..., tickerType=..., isConFuture=..., futureExpireDate=..., futureExchange=..., port=...)`, which handles stock (`ST`), dated future (`FU`, `isConFuture=false`), and continuous front-month future (`FU`, `isConFuture=true`) contracts and disconnects cleanly when it owns the connection.
- Bar timestamp contract (`datetime1`, all IB ticker tables `ticker1Min` and `ticker5Min`):
  - Every bar timestamp is the bar **OPEN** time stored as naive US/Eastern (`America/New_York`) wall-clock time, with second precision and no timezone suffix.
  - Batch ingestion requests historical bars with `formatDate=2` (UTC) and converts `UTC -> America/New_York -> timezone-naive` before saving (`ibMarketData.py`). Downstream readers (backtest, walk-forward, look-ahead, Monte Carlo, and live startup history loaders) must treat `datetime1` values as ET-naive and must never re-convert or reinterpret them as UTC.
  - "Trading day" everywhere (walk-forward windows, live evaluation, and daily counters) means the ET calendar date (`YYYY-MM-DD`) of `datetime1`, not the exchange session date.
  - Exchange maintenance breaks, weekends, and holidays follow the exchange calendar specified by the strategy design (for CME Globex equity-index futures, daily maintenance break is `17:00–17:59` ET). No synthetic bars are created for periods with no trading.
  - `formatDate=1` is reserved strictly for live `keepUpToDate=True` bar streams; never copy `formatDate=1` into batch ingestion, which always uses `formatDate=2` plus UTC-to-ET conversion.

## FR-6003-3 MariaDB Persistence and Data Integrity

- Load database credentials from `VS_0002_config/.env` using `python-dotenv` with `override=False` so existing process environment variables take precedence. Never store passwords or credentials in `config.yaml` or Python source files.
- Persist fetched bars into MariaDB (`IBTradingDb`, tables `ticker1Min` or `ticker5Min`) through `mariaDb.saveDfToTicker5Min(df, tableName=cfg["tableName"], isOverride=cfg["isOverride"])` (which writes to any configured ticker `tableName` despite its historical function name).
- If IB returns an empty DataFrame, log an actionable error and exit with status `1` without writing to MariaDB.
- Duplicate-bar and integrity handling:
  - A duplicate bar is identified by the composite key `(ticker, datetime1)` within the target table.
  - When `isOverride: true`, upserting replaces existing `(ticker, datetime1)` OHLCV values idempotently and inserts missing bars (safe for gap-filling reruns).
  - When `isOverride: false`, existing `(ticker, datetime1)` records are preserved and only new timestamps are inserted.

## FR-6003-4 Data-Completeness Hole Checker (`--check`)

- `python ingest.py --source 6003 --check` executes the DB-only hole checker used by the PRD FR-6 live-trading data-completeness SOP. No IB connection is opened during `--check`.
- Query `datetime1` from `cfg["tableName"]` for `cfg["symbolName"]` across `[startDate + startTime, min(endDate + endTime, current_ET_wall_clock)]` in ascending order and evaluate `hole_check.find_holes(bars, start_dt, check_end)`:
  1. **Intra-day missing bars (`missing`):** For each ET date with bars, report any missing 1-minute timestamp between that day's first and last observed bar, excluding the CME daily maintenance break (`17:00 <= t < 18:00` ET).
  2. **Zero-bar weekdays (`zero_bar_weekdays`):** Report Monday–Friday dates inside the window that have zero bars so the operator explicitly confirms CME holiday versus missing history.
  3. **Stale tail (`stale_tail`):** Flag when the table is empty or the latest bar precedes `floor_to_minute(check_end) - 1 minute`.
- Print the formatted hole report (`hole_check.format_report`) and exit `1` when any missing bars, zero-bar weekdays, or stale tail remain (`0` when complete).
- Gap-filling workflow (supports PRD FR-6 SOP): configure or narrow `startDate`/`endDate` in `VS_0006_dataFunc/VS_6003_GetMarketDataToDb/config.yaml` with `isOverride: true`, run `python ingest.py --source 6003`, and rerun `python ingest.py --source 6003 --check` until zero holes remain.

## FR-6003-5 Configuration (`VS_0006_dataFunc/VS_6003_GetMarketDataToDb/config.yaml`)

All parameters live under top-level section `Ingest`:

| Key | Type / Example | Description |
| --- | --- | --- |
| `program_name` | `1min/ingest.py` | Relative path (under `VS_6003_GetMarketDataToDb`) executed by `python ingest.py --source 6003`. |
| `port` | `4002` | IB socket port (`4002` Gateway paper, `7497` TWS paper, `4001` Gateway live, `7496` TWS live). |
| `symbolName` | `ES`, `NQ`, `NVDA` | IB underlying ticker symbol. |
| `startDate` | `"20251231"` | Inclusive start date (`YYYYMMDD`, US/Eastern). |
| `startTime` | `"0000"` | Inclusive start time (`HHMM`, US/Eastern). |
| `endDate` | `"20260802"` | Inclusive end date (`YYYYMMDD`, US/Eastern). |
| `endTime` | `"2359"` | Inclusive end time (`HHMM`, US/Eastern). |
| `period1` | `1` | Bar size in minutes (`1` -> 1-min bars, `5` -> 5-min bars). |
| `tickerType` | `FU` or `ST` | `FU` = future, `ST` = stock. |
| `isConFuture` | `true` or `false` | `true` = continuous front-month future (`ContFuture`); `false` = specific expiry (`Future`). |
| `futureExpireDate` | `null` or `"202703"` | Contract expiry (`YYYYMM` or `YYYYMMDD`) used only when `isConFuture: false`. |
| `futureExchange` | `CME` | Futures exchange (`CME` for ES/NQ/RTY, `CBOT` for YM). |
| `tableName` | `ticker1Min` | Target MariaDB table in `IBTradingDb` (`ticker1Min` or `ticker5Min`). |
| `isOverride` | `true` | `true` = upsert/update existing `(ticker, datetime1)` rows; `false` = skip existing rows. |

## FR-6003-6 Verification

- Offline hole-checker unit tests: `python -m pytest "VS_0006_dataFunc/VS_6003_GetMarketDataToDb/1min/test_ingest_holes.py" -q` (covers missing minutes, CME `17:00–17:59` maintenance break exclusion, zero-bar weekdays, stale coverage tail, and complete day).
- Multi-source wrapper and config resolution tests: `python -m pytest test_ingest.py -q` (covers `--source 6003` resolution, `config.yaml` schema validation, `.venv` relaunch, and `--check`/`--config` forwarding).
