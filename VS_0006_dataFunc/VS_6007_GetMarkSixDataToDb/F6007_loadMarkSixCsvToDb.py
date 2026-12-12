import csv
import os
from datetime import datetime
from pathlib import Path

import mysql.connector
from dotenv import load_dotenv


WORKSPACE_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CSV_PATH = Path(
    r"C:\Project\ProjectLife\VSCode Algo Workspace DataFile\csvExcelAll"
    r"\hkjc_marksix_results_VS_6007_20261128 V3.csv"
)
TABLE_NAME = "HKMarkSix"
BATCH_SIZE = 1000
CSV_COLUMNS = [
    "draw_id",
    "draw_year",
    "draw_number_in_year",
    "draw_date",
    "is_snowball_draw",
    "ball_1",
    "ball_2",
    "ball_3",
    "ball_4",
    "ball_5",
    "ball_6",
    "extra_ball",
    "total_sales",
]
INTEGER_COLUMNS = [
    "draw_year",
    "draw_number_in_year",
    "is_snowball_draw",
    "ball_1",
    "ball_2",
    "ball_3",
    "ball_4",
    "ball_5",
    "ball_6",
    "extra_ball",
    "total_sales",
]

CREATE_TABLE_SQL = """
    CREATE TABLE IF NOT EXISTS HKMarkSix (
        draw_id              VARCHAR(16)      NOT NULL,
        draw_year            SMALLINT UNSIGNED NOT NULL,
        draw_number_in_year  SMALLINT UNSIGNED NOT NULL,
        draw_date            DATE             NOT NULL,
        is_snowball_draw     BOOLEAN          NOT NULL,
        ball_1               TINYINT UNSIGNED NOT NULL,
        ball_2               TINYINT UNSIGNED NOT NULL,
        ball_3               TINYINT UNSIGNED NOT NULL,
        ball_4               TINYINT UNSIGNED NOT NULL,
        ball_5               TINYINT UNSIGNED NOT NULL,
        ball_6               TINYINT UNSIGNED NOT NULL,
        extra_ball           TINYINT UNSIGNED NOT NULL,
        total_sales          BIGINT UNSIGNED  NULL,
        created_at           TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (draw_id),
        UNIQUE KEY uk_hkmarksix_year_draw (draw_year, draw_number_in_year),
        KEY idx_hkmarksix_draw_date (draw_date)
    ) ENGINE=InnoDB
      DEFAULT CHARSET=utf8mb4
      COLLATE=utf8mb4_unicode_ci
"""

UPSERT_SQL = """
    INSERT INTO HKMarkSix (
        draw_id, draw_year, draw_number_in_year, draw_date, is_snowball_draw,
        ball_1, ball_2, ball_3, ball_4, ball_5, ball_6, extra_ball, total_sales
    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    ON DUPLICATE KEY UPDATE
        draw_year = VALUES(draw_year),
        draw_number_in_year = VALUES(draw_number_in_year),
        draw_date = VALUES(draw_date),
        is_snowball_draw = VALUES(is_snowball_draw),
        ball_1 = VALUES(ball_1),
        ball_2 = VALUES(ball_2),
        ball_3 = VALUES(ball_3),
        ball_4 = VALUES(ball_4),
        ball_5 = VALUES(ball_5),
        ball_6 = VALUES(ball_6),
        extra_ball = VALUES(extra_ball),
        total_sales = VALUES(total_sales)
"""


def _loadDbEnv():
    dotenv_path = WORKSPACE_ROOT / "VS_0002_config" / ".env"
    if dotenv_path.exists():
        load_dotenv(dotenv_path=dotenv_path, override=False)


def _connectDb():
    _loadDbEnv()
    return mysql.connector.connect(
        host=os.getenv("DB_HOST", "localhost"),
        port=int(os.getenv("DB_PORT", "3306")),
        user=os.getenv("DB_USER", "ibUser1"),
        password=os.getenv("DB_PASSWORD", ""),
        database=os.getenv("DB_NAME", "IBTradingDb"),
    )


def _readMarkSixCsv(csv_path):
    csv_path = Path(csv_path)
    records = []
    with csv_path.open("r", newline="", encoding="utf-8-sig") as csv_file:
        reader = csv.DictReader(csv_file)
        if reader.fieldnames != CSV_COLUMNS:
            raise ValueError(
                f"Unexpected CSV columns in {csv_path}: {reader.fieldnames!r}; "
                f"expected {CSV_COLUMNS!r}"
            )

        for row_number, row in enumerate(reader, start=2):
            try:
                draw_id = row["draw_id"].strip()
                if not draw_id:
                    raise ValueError("draw_id cannot be blank")

                values = {"draw_id": draw_id}
                for column in INTEGER_COLUMNS:
                    raw_value = row[column].strip()
                    if not raw_value:
                        if column == "total_sales":
                            values[column] = None
                            continue
                        raise ValueError(f"{column} cannot be blank")
                    values[column] = int(raw_value)

                if values["is_snowball_draw"] not in (0, 1):
                    raise ValueError("is_snowball_draw must be 0 or 1")
                values["draw_date"] = datetime.strptime(
                    row["draw_date"].strip(), "%d/%m/%Y"
                ).date()
            except ValueError as error:
                raise ValueError(f"Invalid data at CSV row {row_number}: {error}") from error

            records.append(tuple(values[column] for column in CSV_COLUMNS))

    draw_ids = [record[0] for record in records]
    if len(draw_ids) != len(set(draw_ids)):
        raise ValueError(f"Duplicate draw_id values found in {csv_path}")
    return records


def loadMarkSixCsvToDb(csv_path=DEFAULT_CSV_PATH):
    records = _readMarkSixCsv(csv_path)
    connection = _connectDb()
    cursor = connection.cursor()
    try:
        cursor.execute(CREATE_TABLE_SQL)
        for start in range(0, len(records), BATCH_SIZE):
            cursor.executemany(UPSERT_SQL, records[start:start + BATCH_SIZE])
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        cursor.close()
        connection.close()

    print(f"Loaded {len(records)} Mark Six draws into IBTradingDb.{TABLE_NAME}.")
    return len(records)


if __name__ == "__main__":
    loadMarkSixCsvToDb()
