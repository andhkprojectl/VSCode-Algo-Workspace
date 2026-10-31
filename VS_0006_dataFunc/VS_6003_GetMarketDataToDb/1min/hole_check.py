"""hole_check.py - data-completeness hole checker for the FR-6 SOP.

Pure, DB-free logic: given 1-min bar timestamps (naive US/Eastern, per the
FR-1 timestamp contract), report missing 1-min bars per ET trading day,
zero-bar weekdays, and a stale coverage tail. Used by ingest.py --check.
"""

import pandas as pd

_BREAK_START = pd.Timestamp("17:00").time()  # CME daily break 17:00-17:59 ET
_BREAK_END = pd.Timestamp("18:00").time()


def _in_maintenance_break(dt):
    return _BREAK_START <= dt.time() < _BREAK_END


def find_holes(bar_datetimes, start_dt, end_dt):
    """Return the holes for the required coverage window [start_dt, end_dt].

    bar_datetimes: iterable of naive ET datetimes (ticker datetime1 values).
    start_dt / end_dt: naive ET datetimes bounding the required coverage.
    Result keys:
      missing: {date: [pd.Timestamp, ...]}  per-day missing 1-min bars
      zero_bar_weekdays: [date, ...]        weekdays with no bars at all
      stale_tail: (last_bar, expected_latest) or None
    """
    start_dt = pd.Timestamp(start_dt)
    end_dt = pd.Timestamp(end_dt)
    bars = sorted(pd.Timestamp(b) for b in bar_datetimes)
    by_day = {}
    for b in bars:
        by_day.setdefault(b.date(), []).append(b)

    expected_latest = end_dt.floor("min") - pd.Timedelta(minutes=1)
    stale_tail = None
    if not bars or bars[-1] < expected_latest:
        stale_tail = ((bars[-1] if bars else None), expected_latest)

    zero_weekdays = []
    for d in pd.date_range(start_dt.date(), end_dt.date(), freq="D"):
        date = d.date()
        if date.weekday() < 5 and date not in by_day:
            zero_weekdays.append(date)

    missing = {}
    for date, day_bars in by_day.items():
        present = {b.floor("min") for b in day_bars}
        expected = [t for t in pd.date_range(day_bars[0].floor("min"),
                                            day_bars[-1].floor("min"), freq="min")
                    if not _in_maintenance_break(t)]
        gaps = [t for t in expected if t not in present]
        if gaps:
            missing[date] = gaps
    return {"missing": missing,
            "zero_bar_weekdays": zero_weekdays,
            "stale_tail": stale_tail}


def has_holes(result):
    return bool(result["missing"] or result["zero_bar_weekdays"]
                or result["stale_tail"])


def format_report(result, symbol, table):
    n_missing_bars = sum(len(v) for v in result["missing"].values())
    lines = [f"Hole check {symbol} / {table}: "
             f"{n_missing_bars} missing 1-min bars on "
             f"{len(result['missing'])} day(s), "
             f"{len(result['zero_bar_weekdays'])} zero-bar weekday(s), "
             f"stale tail: {result['stale_tail'] is not None}"]
    for date, gaps in result["missing"].items():
        preview = ", ".join(str(t) for t in gaps[:8])
        lines.append(f"  {date}: {len(gaps)} missing bars "
                     f"({preview}{' ...' if len(gaps) > 8 else ''})")
    for date in result["zero_bar_weekdays"]:
        lines.append(f"  {date}: zero bars - confirm CME holiday vs missing data")
    if result["stale_tail"] is not None:
        last, expected = result["stale_tail"]
        lines.append(f"  coverage tail stale: last bar {last} < expected latest {expected}")
    return "\n".join(lines)
