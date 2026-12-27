from datetime import date, datetime, timezone

import pandas as pd
import pytest
import requests

from aeria_pipeline.extract import lcsqa

HEADER = ("Date de début;Date de fin;Organisme;code zas;Zas;code site;nom site;type d'implantation;"
          "Polluant;type d'influence;discriminant;Réglementaire;type d'évaluation;procédure de mesure;"
          "type de valeur;valeur;valeur brute;unité de mesure;taux de saisie;couverture temporelle;"
          "couverture de données;code qualité;validité")


def row(agency="ATMO NORMANDIE", pollutant="NO2", value="12,5", validity="1", start="2026/11/11 05:00:00",
        value_type="moyenne horaire brute", site="FR05089"):
    return (f"{start};2026/11/11 06:00:00;{agency};FR28ZAR01;ZAR LE-HAVRE;{site};Le Havre Lafaurie-montant;"
            f"Urbaine;{pollutant};Trafic;A;Oui;mesures fixes;x;{value_type};{value};{value};µg-m3;;;;A;{validity}")


def csv(*rows):
    return ("﻿" + "\n".join([HEADER, *rows])).encode("utf-8")


def test_parse_filters_agency_pollutant_and_value_type():
    df = lcsqa.parse(csv(row(), row(agency="AIRPARIF"), row(pollutant="CO"),
                         row(value_type="moyenne journalière")))
    assert len(df) == 1
    r = df.iloc[0]
    assert r.station_code == "FR05089" and r.pollutant == "no2"
    assert r.value == 12.5  # French decimal comma
    assert r.unit == "µg/m³"


def test_timestamps_are_utc():
    df = lcsqa.parse(csv(row(start="2026/07/01 05:00:00")))
    assert str(df.measured_at.dt.tz) == "UTC"
    assert df.measured_at.iloc[0] == pd.Timestamp("2026-07-01 05:00", tz="UTC")


def test_validity_codes_1_and_4_are_valid_minus_1_is_not():
    df = lcsqa.parse(csv(row(validity="1"), row(validity="4", start="2026/11/11 06:00:00"),
                         row(validity="-1", value="", start="2026/11/11 07:00:00")))
    assert df.valid.tolist() == [True, True, False]
    assert df.validity.tolist() == [1, 4, -1]


def test_cache_round_trip(tmp_path):
    class Resp:
        status_code = 200
        content = csv(row(), row(validity="-1", value="", start="2026/11/11 06:00:00"))

        def raise_for_status(self):
            pass

    class Session:
        calls = 0

        def get(self, url, timeout):
            Session.calls += 1
            assert url.endswith("/2026/FR_E2_2026-11-11.csv")
            return Resp()

    first = lcsqa.fetch_day(date(2026, 11, 11), tmp_path, session=Session())
    second = lcsqa.fetch_day(date(2026, 11, 11), tmp_path, session=Session())
    assert Session.calls == 1  # second read comes from the gzip cache
    assert second.valid.tolist() == first.valid.tolist() == [True, False]
    assert second.station_code.iloc[0] == "FR05089"


class FakeSession:
    """Plays a list of responses: bytes = 200 with that body, int = status code, exception = raised."""

    def __init__(self, *answers):
        self.answers = list(answers)

    def get(self, url, timeout):
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        resp = requests.Response()
        resp.status_code = answer if isinstance(answer, int) else 200
        resp._content = answer if isinstance(answer, bytes) else b""
        return resp


@pytest.fixture
def sleeps(monkeypatch):
    calls = []
    monkeypatch.setattr(lcsqa.time, "sleep", calls.append)
    return calls


DAY = date(2026, 11, 11)


def test_cache_is_not_shared_between_filters(tmp_path):
    body = csv(row(), row(agency="AIRPARIF", site="FR04143"))
    airparif = lcsqa.LcsqaFilter(agencies=("AIRPARIF",))
    lcsqa.fetch_day(DAY, tmp_path, session=FakeSession(body))
    df = lcsqa.fetch_day(DAY, tmp_path, airparif, session=FakeSession(body))
    assert df.agency.tolist() == ["AIRPARIF"]
    # both are now cached side by side, the default one under its historical name
    assert (tmp_path / "FR_E2_2026-11-11.csv.gz").exists()
    assert lcsqa.fetch_day(DAY, tmp_path, session=FakeSession()).agency.tolist() == ["ATMO NORMANDIE"]
    assert lcsqa.fetch_day(DAY, tmp_path, airparif, session=FakeSession()).agency.tolist() == ["AIRPARIF"]


def test_cache_does_not_depend_on_the_agency_order(tmp_path):
    a = lcsqa._cache_path(tmp_path, DAY, lcsqa.LcsqaFilter(agencies=("AIRPARIF", "ATMO NORMANDIE")))
    b = lcsqa._cache_path(tmp_path, DAY, lcsqa.LcsqaFilter(agencies=("ATMO NORMANDIE", "AIRPARIF")))
    assert a == b


def test_unfinished_day_is_not_cached(tmp_path):
    today = datetime.now(timezone.utc).date()
    first = lcsqa.fetch_day(today, tmp_path, session=FakeSession(csv(row())))
    second = lcsqa.fetch_day(today, tmp_path, session=FakeSession(csv(row(), row(site="FR05090"))))
    assert (len(first), len(second)) == (1, 2)


def test_missing_file_is_not_retried(tmp_path, sleeps):
    assert lcsqa.fetch_day(DAY, tmp_path, session=FakeSession(404)) is None
    assert sleeps == [] and not list(tmp_path.iterdir())


def test_download_is_retried_after_errors(tmp_path, sleeps):
    session = FakeSession(requests.ConnectionError("down"), 503, csv(row()))
    assert len(lcsqa.fetch_day(DAY, tmp_path, session=session)) == 1
    assert sleeps == [2, 4]


def test_download_gives_up_without_caching(tmp_path, sleeps):
    assert lcsqa.fetch_day(DAY, tmp_path, session=FakeSession(500, 500, 500)) is None
    assert sleeps == [2, 4]  # no pointless wait after the last attempt
    assert not list(tmp_path.iterdir())


def test_day_without_matching_rows_survives_the_cache(tmp_path):
    first = lcsqa.fetch_day(DAY, tmp_path, session=FakeSession(csv(row(agency="AIRPARIF"))))
    assert first.empty and lcsqa.fetch_day(DAY, tmp_path, session=FakeSession()).empty


def test_fetch_range_includes_both_ends_and_skips_missing_days(tmp_path, monkeypatch):
    asked = []

    def fake(day, cache_dir, flt, session):
        asked.append(day.day)
        return None if day.day == 2 else lcsqa.parse(csv(row(start=f"2026/11/0{day.day} 05:00:00")))

    monkeypatch.setattr(lcsqa, "fetch_day", fake)
    df = lcsqa.fetch_range(date(2026, 11, 1), date(2026, 11, 3), tmp_path)
    assert asked == [1, 2, 3]
    assert df.measured_at.dt.day.tolist() == [1, 3]
    assert lcsqa.fetch_range(date(2026, 11, 2), date(2026, 11, 2), tmp_path).empty
