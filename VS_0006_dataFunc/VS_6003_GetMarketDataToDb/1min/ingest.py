import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml
from dotenv import load_dotenv

# Add local 1min dir to sys.path so hole_check can be imported from any cwd
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

# Add VS_6000_DataSource dir to sys.path so ibMarketData can be imported
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "VS_6000_DataSource"))

# Add VS_0007_dbAndFile/mariaDB dir to sys.path so mariaDb can be imported
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent.parent / "VS_0007_dbAndFile" / "mariaDB"))

import ibMarketData
import mariaDb
import hole_check

WORKSPACE_ROOT = Path(__file__).resolve().parents[3]
SOURCE_DIR = Path(__file__).resolve().parents[1]
CONFIG_PATH = SOURCE_DIR / "config.yaml"


def _load_bars_for_check(cfg, start_dt, end_dt):
    """DB-only query for the hole checker: datetime1 values for the symbol,
    table and coverage window (no IB connection needed)."""
    import os
    import mysql.connector
    conn = mysql.connector.connect(
        host=os.getenv("DB_HOST", "localhost"),
        port=int(os.getenv("DB_PORT", "3306")),
        user=os.getenv("DB_USER", "ibUser1"),
        password=os.getenv("DB_PASSWORD", ""),
        database=os.getenv("DB_NAME", "IBTradingDb"),
    )
    try:
        cur = conn.cursor()
        cur.execute(
            f"SELECT datetime1 FROM {cfg['tableName']} "
            "WHERE ticker = %s AND datetime1 >= %s AND datetime1 <= %s "
            "ORDER BY datetime1 ASC",
            (cfg["symbolName"], str(start_dt), str(end_dt)))
        return [r[0] for r in cur.fetchall()]
    finally:
        conn.close()


def loadIngestConfig(configPath=CONFIG_PATH):
    """Read the `Ingest` section from VS_6003_GetMarketDataToDb/config.yaml."""
    with open(configPath, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    ingest = cfg.get("Ingest") if isinstance(cfg, dict) else None
    if not isinstance(ingest, dict) or not ingest:
        raise KeyError(f"Section 'Ingest' not found in {configPath}")
    return ingest


# ==========================================
# Ingest (source 6003): fetch market data from IB and save to MariaDB.
# Dispatched via: python ingest.py --source 6003
# Also: python ingest.py --source 6003 --check  (data-completeness SOP hole
# check, DB-only, exit 1 when holes remain so it can gate live startup).
# Parameters come from VS_0006_dataFunc/VS_6003_GetMarketDataToDb/config.yaml
# section `Ingest` (VS_0001_docs/VS_6003_design.md).
# ==========================================
if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(
        description="IB -> MariaDB market-data ingestion (source 6003).")
    ap.add_argument("--check", action="store_true",
                    help="Run DB-only 1-min hole check (exit 1 if holes remain)")
    ap.add_argument("--config", default=None,
                    help="Override path to VS_6003 config.yaml")
    args = ap.parse_args()
    active_config_path = Path(args.config) if args.config else CONFIG_PATH

    # Load credentials (DB_HOST, DB_USER, DB_PASSWORD, ...) from VS_0002_config/.env
    dotenv_path = WORKSPACE_ROOT / "VS_0002_config" / ".env"
    if dotenv_path.exists():
        load_dotenv(dotenv_path=dotenv_path, override=False)
        print(f"Loaded .env from: {dotenv_path}")
    else:
        print(f"ERROR: .env file not found at {dotenv_path}")

    cfg = loadIngestConfig(active_config_path)
    print(f"Ingest parameters from {active_config_path}:")
    for k, v in cfg.items():
        print(f"  {k}: {v}")

    if args.check:
        # FR-6 data-completeness SOP: DB-only hole check, exit 1 when holes
        # remain so it can gate live startup. Fill via normal ingest upsert.
        start_dt = datetime.strptime(f"{cfg['startDate']}{cfg['startTime']}",
                                     "%Y%m%d%H%M")
        end_dt = datetime.strptime(f"{cfg['endDate']}{cfg['endTime']}",
                                   "%Y%m%d%H%M")
        now_et = datetime.now(ZoneInfo("America/New_York")).replace(tzinfo=None)
        check_end = min(end_dt, now_et)
        bars = _load_bars_for_check(cfg, start_dt, check_end)
        result = hole_check.find_holes(bars, start_dt, check_end)
        print(hole_check.format_report(result, cfg["symbolName"],
                                       cfg["tableName"]))
        sys.exit(1 if hole_check.has_holes(result) else 0)

    # Fetch data from IB; conn1=None -> the function creates the connection
    df = ibMarketData.getAllTypesTicketDataWithTimeFromIB(
        conn1=None,
        symbolName=cfg["symbolName"],
        startDate=str(cfg["startDate"]),
        startTime=str(cfg["startTime"]),
        endDate=str(cfg["endDate"]),
        endTime=str(cfg["endTime"]),
        period1=cfg["period1"],
        tickerType=cfg["tickerType"],       # "ST" for stock, "FU" for future
        isConFuture=cfg["isConFuture"],     # True for continuous future
        futureExpireDate=cfg["futureExpireDate"],  # e.g. "202609" for specific contract
        futureExchange=cfg["futureExchange"],      # NQ/ES/RTY = CME; YM = CBOT
        port=cfg["port"],
    )

    print(df.head())
    if df.empty:
        print("ERROR: No data fetched from IB - nothing saved to DB.")
        sys.exit(1)

    # --------------------------------------------------------------------------------------------
    # Save to MariaDB (IBTradingDb)
    # isOverride=True  -> update existing (ticker, datetime1) rows; insert new rows
    # isOverride=False -> skip existing (ticker, datetime1) rows; insert new rows
    # --------------------------------------------------------------------------------------------
    mariaDb.saveDfToTicker5Min(df, tableName=cfg["tableName"], isOverride=cfg["isOverride"])
