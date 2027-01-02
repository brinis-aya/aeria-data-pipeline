import os
from datetime import date

import pandas as pd
import pytest
from test_clean import noisy, series

from aeria_pipeline import cli
from aeria_pipeline.load import warehouse


@pytest.fixture
def run_cli(monkeypatch, tmp_path):
    """Runs `aeria-pipeline run` on generated data instead of the network."""
    def go(data, *extra, sources=("lcsqa",)):
        monkeypatch.setattr(cli.lcsqa, "fetch_range", lambda *a: data)
        cli.main(["run", "--start", "2026-01-01", "--end", "2026-01-02", "--sources", *sources,
                  "--cache", str(tmp_path / "cache"), "--out", str(tmp_path / "out"), *extra])
        return tmp_path / "out"
    return go


def test_no_load_writes_the_reports_and_never_connects(run_cli, monkeypatch):
    monkeypatch.setattr(warehouse, "connect", lambda dsn: pytest.fail("--no-load must not connect"))
    out = run_cli(series(noisy()), "--no-load")
    assert sorted(p.name for p in out.iterdir()) == ["completeness.csv", "daily_atmo_index.csv", "quality_report.csv",
                                                     "validation.csv"]
    assert pd.read_csv(out / "quality_report.csv").loc[0, "rows"] == 48
    assert pd.read_csv(out / "daily_atmo_index.csv").atmo_label.isin(["Bon", "Moyen"]).all()


def test_incomplete_data_is_reported_but_does_not_stop_the_run(run_cli, caplog):
    out = run_cli(series(noisy(24)), "--no-load")  # the second day could not be downloaded
    assert "no lcsqa data at all on 1 day(s): 2026-01-02" in caplog.text
    assert "1 of 1 series with a warning" in caplog.text
    assert pd.read_csv(out / "validation.csv").loc[0, ["absent_hours", "status"]].tolist() == [24, "missing"]


def test_nothing_extracted_stops_with_a_message(run_cli):
    with pytest.raises(SystemExit, match="Nothing extracted"):
        run_cli(pd.DataFrame(), "--no-load")


def test_unreachable_iot_platform_does_not_stop_the_run(run_cli, monkeypatch, caplog):
    def down(*args):
        raise ConnectionError("no IoT database")
    monkeypatch.setattr(cli.sensors, "from_database", down)
    out = run_cli(series(noisy()), "--no-load", sources=("lcsqa", "aeria-iot"))
    assert "aeria-iot source skipped: no IoT database" in caplog.text
    assert (out / "quality_report.csv").exists()


def test_iot_period_covers_the_whole_last_day(run_cli, monkeypatch):
    seen = {}

    def fake(url, start, end):
        seen.update(start=start, end=end)
        return pd.DataFrame(), pd.DataFrame()
    monkeypatch.setattr(cli.sensors, "from_database", fake)
    run_cli(series(noisy()), "--no-load", sources=("lcsqa", "aeria-iot"))
    assert seen["start"].isoformat() == "2026-01-01T00:00:00+00:00"
    assert seen["end"].isoformat() == "2026-01-03T00:00:00+00:00"  # exclusive bound


@pytest.mark.parametrize("argv", [["run", "--start", "01/02/2026"], ["run", "--sources", "openaq"], []])
def test_bad_arguments_are_refused(argv):
    with pytest.raises(SystemExit) as exc:
        cli.main(argv)
    assert exc.value.code == 2


@pytest.mark.skipif(not os.getenv("DW_TEST_URL"), reason="needs a PostgreSQL (DW_TEST_URL)")
def test_failed_load_is_recorded_and_leaves_no_facts(run_cli, monkeypatch):
    copy = warehouse._copy_upsert

    def fail_on_daily(conn, table, df, pk):  # the hourly facts are already written at that point
        if table == "dw.fact_daily_index":
            raise RuntimeError("disk full")
        return copy(conn, table, df, pk)

    monkeypatch.setattr(warehouse, "_copy_upsert", fail_on_daily)
    dsn = os.environ["DW_TEST_URL"]
    with pytest.raises(RuntimeError, match="disk full"):
        run_cli(series(noisy(), station="TEST-FAILED"), "--dw", dsn)
    with warehouse.connect(dsn) as conn:
        run = conn.execute("SELECT status, rows_extracted, rows_loaded, period_start, finished_at IS NOT NULL "
                           "FROM dw.etl_run ORDER BY run_id DESC LIMIT 1").fetchone()
        stations = conn.execute("SELECT count(*) FROM dw.dim_station WHERE station_code = 'TEST-FAILED'").fetchone()[0]
    assert run == ("failed", 48, 0, date(2026, 1, 1), True)
    assert stations == 0  # dimensions are rolled back with the facts
