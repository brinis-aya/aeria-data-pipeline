from datetime import date, datetime, timezone

import numpy as np
import pandas as pd
import pytest
from test_clean import noisy, series

from aeria_pipeline.transform import clean, validate

START, END = date(2026, 1, 1), date(2026, 1, 2)


def check(df, start=START, end=END, **kw):
    return validate.validate(clean.clean(df), start, end, **kw).iloc[0]


def test_complete_series_is_ok():
    r = check(series(noisy(48)))
    assert (r.expected_hours, r.absent_hours, r.invalid_hours, r.range_hours) == (48, 0, 0, 0)
    assert (r.missing_pct, r.status) == (0, "ok")


@pytest.mark.parametrize("kept", [slice(13, None), slice(None, -13)], ids=["start", "end"])
def test_hours_absent_at_the_edges_are_counted(kept):
    df = series(noisy(48)).iloc[kept]
    assert clean.completeness(clean.clean(df)).iloc[0].completeness_pct == 100  # cannot see them
    r = check(df)
    assert (r.absent_hours, r.missing_pct, r.status) == (13, 27.08, "missing")


def test_exactly_75_percent_is_enough():
    assert check(series(noisy(48)).iloc[:36]).status == "ok"


def test_rows_without_a_value_count_as_missing():
    values = noisy(48)
    values[0:13] = [np.nan] * 13
    r = check(series(values))
    assert (r.absent_hours, r.invalid_hours, r.status) == (0, 13, "missing")


def test_one_implausible_value_is_reported():
    values = noisy(48)
    values[7] = 5000.0
    r = check(series(values))
    assert (r.range_hours, r.missing_pct, r.status) == (1, 0, "range")
    assert check(series(values).iloc[:20]).status == "missing+range"


def test_series_are_judged_separately():
    df = pd.concat([series(noisy(48), station="A"), series(noisy(10), station="B")])
    out = validate.validate(clean.clean(df), START, END)
    assert out.set_index("station_code").status.to_dict() == {"A": "ok", "B": "missing"}


def test_hours_still_to_come_are_not_expected():
    now = datetime(2026, 1, 2, 5, 30, tzinfo=timezone.utc)
    r = check(series(noisy(30)), now=now)
    assert (r.expected_hours, r.absent_hours) == (30, 0)


def test_missing_days_per_source():
    df = series(noisy(72))
    df = clean.clean(df[df.measured_at.dt.day != 2])
    end = date(2026, 1, 3)
    assert validate.missing_days(df, START, end, ["lcsqa"]) == {"lcsqa": [date(2026, 1, 2)]}
    assert validate.missing_days(df, START, START, ["lcsqa"]) == {}
    # a source that returned nothing at all
    assert validate.missing_days(df, START, START, ["lcsqa", "aeria-iot"]) == {"aeria-iot": [START]}
