"""Offline tests for hole_check.py (FR-6 data-completeness SOP)."""

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

import hole_check  # noqa: E402


def day_bars(date, start="09:00", end="16:00"):
    return list(pd.date_range(f"{date} {start}", f"{date} {end}", freq="min"))


def test_missing_minute_reported():
    bars = day_bars("2026-09-01")
    bars.remove(pd.Timestamp("2026-09-01 10:05"))
    result = hole_check.find_holes(
        bars, pd.Timestamp("2026-09-01 09:00"), pd.Timestamp("2026-09-01 16:00"))
    day = bars[0].date()
    assert list(result["missing"].keys()) == [day]
    assert result["missing"][day] == [pd.Timestamp("2026-09-01 10:05")]
    assert result["zero_bar_weekdays"] == []
    assert result["stale_tail"] is None


def test_maintenance_break_not_counted_as_hole():
    bars = [b for b in day_bars("2026-09-01", start="16:00", end="18:30")
            if b.hour != 17]
    result = hole_check.find_holes(
        bars, pd.Timestamp("2026-09-01 16:00"), pd.Timestamp("2026-09-01 18:30"))
    assert result["missing"] == {}
    assert result["stale_tail"] is None


def test_zero_bar_weekday_flagged():
    bars = day_bars("2026-09-01") + day_bars("2026-09-03")
    result = hole_check.find_holes(
        bars, pd.Timestamp("2026-09-01 09:00"), pd.Timestamp("2026-09-03 16:00"))
    assert result["zero_bar_weekdays"] == [pd.Timestamp("2026-09-02").date()]
    assert hole_check.has_holes(result)


def test_stale_tail_flagged():
    bars = day_bars("2026-09-01", end="15:00")
    result = hole_check.find_holes(
        bars, pd.Timestamp("2026-09-01 09:00"), pd.Timestamp("2026-09-01 16:00"))
    assert result["stale_tail"] is not None
    assert hole_check.has_holes(result)


def test_complete_day_has_no_holes():
    bars = day_bars("2026-09-01")
    result = hole_check.find_holes(
        bars, pd.Timestamp("2026-09-01 09:00"), pd.Timestamp("2026-09-01 16:00"))
    assert not hole_check.has_holes(result)
