import pandas as pd

from aeria_pipeline.extract import sensors
from aeria_pipeline.transform import clean

META = pd.DataFrame({"sensor_id": ["MG-001", "MG-002"], "name": ["Port", "Centre"],
                     "latitude": [35.93, 35.94], "longitude": [0.08, 0.09],
                     "environment": ["traffic", "urban"]})


def wide(times, values, sensor="MG-001"):
    return pd.DataFrame({"sensor_id": sensor, "measured_at": times,
                         "pm25": values, "pm10": 20.0, "no2": 30.0, "o3": 40.0})


def test_to_long_has_one_row_per_pollutant_and_drops_missing_values():
    out = sensors.to_long(wide(["2026-01-01T00:00Z", "2026-01-01T00:15Z"], [10.0, None]), META)
    assert out.groupby("pollutant").size().to_dict() == {"pm25": 1, "pm10": 2, "no2": 2, "o3": 2}
    assert out.valid.all()
    assert set(out.station_name) == {"Port"} and set(out.area_type) == {"traffic"}
    assert str(out.measured_at.dt.tz) == "UTC"


def test_period_without_readings_gives_an_empty_hourly_frame():
    assert clean.to_hourly(sensors.to_long(wide([], []), META)).empty


def test_reading_delivered_twice_counts_once():
    times = ["2026-01-01T00:00Z", "2026-01-01T00:15Z", "2026-01-01T00:15Z"]
    out = clean.to_hourly(sensors.to_long(wide(times, [10.0, 40.0, 40.0]), META))
    pm25 = out[out.pollutant == "pm25"].iloc[0]
    assert pm25.value == 25.0
    assert not pm25.valid  # two distinct readings out of four, below the 75 % rule


def test_from_api_pages_overlap_without_losing_or_repeating_readings(monkeypatch):
    # 20,001 readings: a full page, then the rest. The last timestamp of the first page is shared
    # by two sensors and the page ends between them.
    times = [t.isoformat() for t in pd.date_range("2026-01-01", periods=20_000, freq="15min", tz="UTC")]
    rows = [{"sensorId": "MG-001", "measuredAt": t, "pm25": 1.0, "pm10": 1.0, "no2": 1.0, "o3": 1.0} for t in times]
    rows.append({**rows[-1], "sensorId": "MG-002"})
    stamps = [pd.Timestamp(r["measuredAt"]) for r in rows]
    cursors = []

    class Session:
        def get(self, url, params=None, timeout=None):
            if url.endswith("/api/sensors"):
                body = META.rename(columns={"sensor_id": "id"}).to_dict("records")
            else:
                after = pd.Timestamp(params["after"])
                cursors.append(after)
                body = [r for r, t in zip(rows, stamps) if t > after][:params["limit"]]
            return type("Resp", (), {"json": lambda self: body})()

    monkeypatch.setattr(sensors.requests, "Session", Session)
    out, meta = sensors.from_api("http://iot")
    assert len(cursors) == 2 and cursors[1] == stamps[-1] - pd.Timedelta(seconds=1)
    assert meta.sensor_id.tolist() == ["MG-001", "MG-002"]
    assert (out.station_code == "MG-002").sum() == 4
    hourly = clean.to_hourly(out)
    assert hourly[hourly.station_code == "MG-001"].valid.all()
    assert not hourly[hourly.station_code == "MG-002"].valid.any()
