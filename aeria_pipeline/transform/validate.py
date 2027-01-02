"""Validation of a cleaned batch against the period that was requested.

Cleaning flags the rows that exist. This step looks for what is not there (a day that could not be
downloaded, a station that stopped publishing) and for series with implausible values. It only
warns: a broken station must not block the load of the others.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

import pandas as pd

from aeria_pipeline.transform.clean import KEY, CleaningConfig


def _period(start: date, end: date, now: datetime | None) -> tuple[pd.Timestamp, pd.Timestamp]:
    """UTC bounds [first, last) of the requested days, without the hours still to come."""
    now = pd.Timestamp(now or datetime.now(timezone.utc))
    last = pd.Timestamp(datetime.combine(end + timedelta(days=1), time.min, timezone.utc))
    return (pd.Timestamp(datetime.combine(start, time.min, timezone.utc)),
            min(last, now.floor("h") + pd.Timedelta(hours=1)))


def validate(cleaned: pd.DataFrame, start: date, end: date, now: datetime | None = None) -> pd.DataFrame:
    """One row per series: hours expected, absent, invalid and out of range, and a ``status``.

    ``status`` is ``missing`` when fewer hours than the 75 % coverage rule have a valid value,
    ``range`` when a value is physically implausible, ``missing+range`` for both, else ``ok``.
    """
    first, last = _period(start, end, now)
    expected = int((last - first) / pd.Timedelta(hours=1))
    df = cleaned[(cleaned["measured_at"] >= first) & (cleaned["measured_at"] < last)]
    out = df.groupby(KEY)["quality"].agg(
        absent_hours=lambda q: expected - len(q),
        invalid_hours=lambda q: (q == "invalid").sum(),
        range_hours=lambda q: (q == "range").sum(),
    ).reset_index()
    out.insert(len(KEY), "expected_hours", expected)
    missing = (out["absent_hours"] + out["invalid_hours"]) / expected
    out["missing_pct"] = (100 * missing).round(2)
    too_few = missing > 1 - CleaningConfig.min_hourly_coverage
    implausible = out["range_hours"] > 0
    out["status"] = "ok"
    out.loc[too_few, "status"] = "missing"
    out.loc[implausible, "status"] = "range"
    out.loc[too_few & implausible, "status"] = "missing+range"
    return out


def missing_days(cleaned: pd.DataFrame, start: date, end: date, sources: list[str],
                 now: datetime | None = None) -> dict[str, list[date]]:
    """UTC days of the period without a single row, for each requested source with such days."""
    first, last = _period(start, end, now)
    days = pd.date_range(first, last, freq="D", inclusive="left").date
    found = cleaned.groupby("source")["measured_at"].agg(lambda s: set(s.dt.date)).to_dict()
    gaps = {source: [d for d in days if d not in found.get(source, ())] for source in sources}
    return {source: gap for source, gap in gaps.items() if gap}
