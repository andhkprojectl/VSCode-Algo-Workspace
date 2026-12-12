# VSCode Algo Workspace

Automated trading system: multiple strategies, each trading its own symbols,
timeframe and broker. Market data comes from Interactive Brokers (IB) via
TWS/Gateway; data is stored in MariaDB.

## Setup

- Python 3.13+, virtual env in `.venv` (`pip install -r` the deps used by the
  programs: pandas, numpy, pyyaml, ib_insync, mysql-connector-python,
  scikit-learn, joblib, python-dotenv, pytest).
- Credentials live in `VS_0002_config/.env` (`DB_HOST`, `DB_PORT`, `DB_USER`,
  `DB_PASSWORD`, `DB_NAME` — see `VS_0002_config/.env.example`). Never commit it.
- MariaDB `IBTradingDb` must exist (schema/user: `VS_0007_dbAndFile/mariaDB/sql`).
- For IB access, TWS or IB Gateway must be running and logged in:
  paper ports 7497 (TWS) / 4002 (Gateway); live ports 7496 / 4001.

All commands below run from the workspace root, e.g.
`.venv/Scripts/python.exe <command>` (Windows) or `python <command>`.

## The five modes

### 1. Data ingestion

Fetches 1-min bars from IB and saves them to MariaDB. Parameters from the
`Ingest` section of the root `config.yaml` (symbol, date/time range, bar size,
contract type, output table).

```
python ingest.py
```

### 2. Backtesting

```
python backtest.py --strategy S4003
```

Runs `VS_4000_strategy/VS_4003_20260827_ES/3 BackTest/S4003_backtest.py`.
Parameters from the strategy's `config.yaml` section `Backtest Test`; data from
MariaDB `ticker1Min`. Extra args are forwarded (e.g. `--config <path>`).
Output: the strategy's `backTestResult` folder.

### 3. Walk-forward test

```
python walkforward.py --strategy S4003
```

Runs `VS_4000_strategy/VS_4003_20260827_ES/4 Walk Forward Test/S4003_walkforward.py`.
Parameters from section `WalkForward Test`; data from MariaDB `ticker1Min`.
Extra args forwarded (e.g. `--ticker ES`). Output: the strategy's
`walkForwardTestResult` folder.

### 4. Other tests

Look-ahead bias test:

```
python lookAhead.py --strategy S4003
```

Monte Carlo simulation:

```
python monteCarlo.py --strategy S4003
```

Both run the programs in `5 OtherTest/`, read parameters from sections
`LookAhead Test` / `MonteCarlo Test`, use MariaDB `ticker1Min`, and write html
reports to the strategy's `lookAheadTestResult` / `monteCarloResult` folders.

### 5. Live trading (RF variant — implemented T8.2/T8.3; acceptance pending)

Run S4003 with the RF wrapper:

```
python liveTrade.py --strategy S4003
```

This command explicitly runs
`VS_4000_strategy/VS_4003_20260827_ES/6 liveTrade/S4003_liveRF.py`, **rather than**
`S4003_live.py`. Extra args are forwarded to the RF live program. If the RF file is
absent, the wrapper raises an actionable error and never silently falls back to base.
A valid operator-promoted model must exist at `Live Trade.rfModelPath` before the RF
program can start.

**Current status:** wrapper dispatch is implemented with 4 tests, and the RF program
has 24 offline tests. Go-live acceptance remains pending. The RF program can also be
run directly:

```
python "VS_4000_strategy/VS_4003_20260827_ES/6 liveTrade/S4003_liveRF.py"
```

The existing pure-AFL base program remains available only through direct execution:

```
python "VS_4000_strategy/VS_4003_20260827_ES/6 liveTrade/S4003_live.py"
```

The RF variant loads the operator-promoted model once at startup. It reuses the base
MariaDB/IB initialization and one-minute stream, but performs only
completed-signal-bar feature generation and one RF probability inference for each
eligible entry. The model bundle supplies w1/n1/e1, daily stops, and long/short
thresholds. It does not run backtest search or training per bar. Orders use
`doTrade0` through the existing IB connection; recent bars and actual fills are
persisted as in base live.

RF outputs in the strategy's `liveTrade` output folder are
`S4003_liveRF_decisions.log`, `S4003_liveRF_signals.log`,
`S4003_liveRF_debug.log`, and `S4003_liveRF_doTrade0_debug.log`.

SAFETY: `Live Trade.liveTrade: false` = OBSERVE mode — signals are computed and
logged but NO orders are placed. RF startup validation must succeed before any
order dispatch. Enable orders only after base and RF-specific acceptance checks,
including OOS/look-ahead/risk review and paper validation, and use paper ports
before live ones.

## Futu OpenD order adapter

`VS_0008_liveTrade/futu/futuAutotrade.py` provides the Futu `doTrade0` adapter.
It uses `futu-api==10.12.7208`, caller-supplied prices/tick, trade contexts only,
and no market-data subscription or quote API. Entries require an explicitly
persistent `AutoTrade(supervised=True)` caller that repeatedly invokes
`supervise_once()`.

Run the offline suite:

```
python -m pytest VS_0008_liveTrade/futu/test_futuAutotrade.py -q
```

The SIMULATE-only manual paper harness is:

```
python VS_0008_liveTrade/futu/phase5_paper_validation.py --output "C:/Project/ProjectLife/VSCode Algo Workspace DataFile/trade_log/futu_phase5/paper_validation_20261207.json"
```

It selects the unique active US paper futures account, uses one-contract
market/limit DAY requests on `US.ES2612`, suppresses duplicates, and cleans up
only exact test order IDs/remarks. Run it only during paper trading hours and
inspect the final JSON for zero positions/working test orders. The 2026-12-07
closed-session run was rejected by OpenD and is not order-lifecycle acceptance.
Native stop/GTC paper validation and REAL trading remain unverified. No existing
strategy or root wrapper selects Futu automatically.

## S4006 Mark Six research prediction

S4006 is an on-demand, read-only Mark Six prediction program. It does not use IB,
place orders, or have a root `liveTrade.py` mapping. Run it directly:

```
python "VS_4000_strategy/VS_4006_20261128_MarkSix1/6 liveTrade/S4006_live.py" --draw_id 2026125N --output_num 8 -n 10
```

The target draw and all later draws are excluded. Output contains exactly `n`
unique CSV selections of `output_num` ascending numbers. The implementation uses
pandas, numpy, scikit-learn, mysql-connector-python, PyYAML and python-dotenv.
M6 defaults to scikit-learn's `hist` backend, so LightGBM is optional rather than
required. Ensemble optimization uses NumPy directly and does not import SciPy's
`minimize`; S4006 has no direct SciPy import. Credentials remain in
`VS_0002_config/.env`. A full ten-mechanism/300-draw run can take several
minutes; the verified `.venv` command took about five minutes.

Run the configured 300-draw causal walk-forward research report with:

```
python "VS_4000_strategy/VS_4006_20261128_MarkSix1/6 liveTrade/S4006_live.py" --draw_id 2026125N --output_num 6 -n 1 --evaluate
```

The report is written to the S4006 `otherTestResult` folder configured in its
YAML. Current result: `NO_PREDICTIVE_EDGE`; this is not evidence of betting edge
or guaranteed winnings. The S4006 suites contain 27 passing offline tests under `.venv`.

## Strategy id convention

`--strategy <id>` (e.g. `S4003`, case-insensitive) selects the strategy folder
`VS_4000_strategy/VS_<num>_*/` and the program `<id>_<mode>.py` inside the
mode's subfolder (`3 BackTest`, `4 Walk Forward Test`, `5 OtherTest`,
`6 liveTrade`). Live S4003 is the implemented T8.3 exception: the wrapper explicitly
selects `S4003_liveRF.py`, with no base fallback if that file is missing.
Currently available: `S4003` (ES 1-min intraday). Its RF live variant and wrapper
dispatch are implemented and offline-tested; go-live acceptance remains pending.

## Tests

```
python -m pytest
```

See `AGENTS.md` for the full project structure and `VS_0001_docs/TASKS.md`
for the build order.
