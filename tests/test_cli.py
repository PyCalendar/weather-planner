from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from weather_planner import cli
from weather_planner.cli import build_rows, forecast_days
from weather_planner.openmeteo import Forecast, parse_ensemble, parse_forecast, parse_marine
from weather_planner.places import parse_place

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)


def test_build_rows(forecast_json: dict[str, Any], ensemble_json: dict[str, Any], marine_json: dict[str, Any]) -> None:
    place = parse_place("bay", {"position": [60.39, 5.32], "shelter": dict.fromkeys(("N", "E", "S", "W"), 0.5)})
    fc = parse_forecast(forecast_json)
    now = datetime(2026, 11, 12, 6, tzinfo=timezone.utc)
    rows = build_rows(place, fc, parse_ensemble(ensemble_json), parse_marine(marine_json), step=3, hours=24, now=now)
    assert len(rows) == 8
    assert rows[0]["time"] == "2026-11-12T06:00:00+00:00"
    for r in rows:
        assert 0 <= r["p_rain"] <= 1
        assert set(r["wind"]) == {"ecmwf_ifs025", "icon_seamless"}
        assert r["effective_gust"] <= max(r["gust"].values())


def synthetic(gusts: list[float], directions: list[float], precip: list[float] | None = None) -> Forecast:
    n = len(gusts)
    series: dict[str, list[float | None]] = {
        "wind_gusts_10m": list(gusts),
        "wind_direction_10m": list(directions),
        "wind_speed_10m": [1.0] * n,
    }
    if precip is not None:
        series["precipitation"] = list(precip)
    return Forecast(times=[T0 + timedelta(hours=h) for h in range(n)], grid_point=(0, 0), models={"m": series})


def test_effective_gust_uses_direction_of_each_hour() -> None:
    # north is sheltered, south is open; the strong gust comes from the south in the step's last hour
    place = parse_place("bay", {"position": [0, 0], "shelter": {"N": 0.9}})
    fc = synthetic(gusts=[5, 5, 5, 20, 5, 5, 5], directions=[0, 0, 0, 180, 0, 0, 0])
    rows = build_rows(place, fc, None, None, step=3, hours=6, now=T0 + timedelta(minutes=30))
    assert rows[0]["time"] == T0.isoformat()
    assert rows[0]["effective_gust"] == pytest.approx(20)


def test_gust_and_rain_windows_use_preceding_hour() -> None:
    # value stamped T0 belongs to the hour before T0: not in the row starting at T0
    place = parse_place("open", {"position": [0, 0]})
    fc = synthetic(gusts=[30, 1, 1, 2, 1, 1, 1], directions=[0] * 7, precip=[0, 0, 0, 0, 0, 0, 0])
    rows = build_rows(place, fc, None, None, step=3, hours=6, now=T0)
    assert rows[0]["gust"]["m"] == 2


def test_single_model_path(forecast_json: dict[str, Any]) -> None:
    data = {
        "latitude": 1,
        "longitude": 2,
        "utc_offset_seconds": 0,
        "hourly": {
            "time": ["2026-01-01T00:00", "2026-01-01T01:00"],
            "wind_speed_10m": [3.0, 4.0],
            "wind_gusts_10m": [5.0, 6.0],
            "wind_direction_10m": [90.0, 90.0],
        },
    }
    fc = parse_forecast(data, models=["best_match"])
    place = parse_place("p", {"position": [1, 2]})
    rows = build_rows(place, fc, None, None, step=1, hours=2, now=T0)
    assert rows[0]["gust"] == {"best_match": 6.0}


@pytest.mark.parametrize(("hours", "days"), [(1, 2), (24, 2), (72, 4), (384, 16)])
def test_forecast_days(hours: int, days: int) -> None:
    assert forecast_days(hours) == days


@pytest.mark.parametrize("args", [["--step", "0"], ["--hours", "-5"], ["--hours", "385"]])
def test_bad_arguments_rejected(args: list[str]) -> None:
    with pytest.raises(SystemExit) as e:
        cli.main(["forecast", "1,2", *args])
    assert e.value.code == 2


def test_bad_config_is_an_error_not_a_traceback(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    f = tmp_path / "c.yaml"
    f.write_text("places:\n  x:\n    position: [100, 0]\n")
    assert cli.main(["--config", str(f), "forecast", "x"]) == 2
    assert "range" in capsys.readouterr().err


class FakeClient:
    def __init__(
        self, forecast_json: dict[str, Any], ensemble_json: dict[str, Any], marine_json: dict[str, Any]
    ) -> None:
        self.data = (forecast_json, ensemble_json, marine_json)

    def forecast(self, lat: float, lon: float, models: Any, days: int) -> Forecast:
        return parse_forecast(self.data[0])

    def ensemble(self, lat: float, lon: float, days: int) -> Any:
        return parse_ensemble(self.data[1])

    def marine(self, lat: float, lon: float, days: int) -> Any:
        return parse_marine(self.data[2])


def test_json_output(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    forecast_json: dict[str, Any],
    ensemble_json: dict[str, Any],
    marine_json: dict[str, Any],
) -> None:
    monkeypatch.setattr(cli, "Client", lambda: FakeClient(forecast_json, ensemble_json, marine_json))
    monkeypatch.setattr(cli, "_now", lambda: datetime(2026, 11, 12, 6, tzinfo=timezone.utc))
    assert cli.main(["--config", "/nonexistent", "forecast", "60.39,5.32", "--json", "--hours", "6"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["units"]["wind"] == "m/s"
    assert out["grid_point"]["forecast"] == [60.5, 5.25]
    assert out["grid_point"]["marine"] is not None
    assert len(out["rows"]) == 2


def test_table_output_has_legend_and_marine_grid(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    forecast_json: dict[str, Any],
    ensemble_json: dict[str, Any],
    marine_json: dict[str, Any],
) -> None:
    monkeypatch.setattr(cli, "Client", lambda: FakeClient(forecast_json, ensemble_json, marine_json))
    monkeypatch.setattr(cli, "_now", lambda: datetime(2026, 11, 12, 6, tzinfo=timezone.utc))
    assert cli.main(["--config", "/nonexistent", "forecast", "60.39,5.32", "--hours", "6"]) == 0
    out = capsys.readouterr().out
    assert "marine grid" in out
    assert "eff = " in out


ALERT_CONFIG = """
default_place: home
units: {wind: kn}
places:
  home: {position: [60.39, 5.32]}
alerts:
  calm:
    gust: 0
    task: enjoy it
    lead: 1h
  rain:
    rain: 0
    probability: 0.01
    event: false
    task: close hatches
  never:
    gust: 12 bft
"""


def _fake(
    monkeypatch: pytest.MonkeyPatch,
    forecast_json: dict[str, Any],
    ensemble_json: dict[str, Any],
    marine_json: dict[str, Any],
) -> None:
    monkeypatch.setattr(cli, "Client", lambda: FakeClient(forecast_json, ensemble_json, marine_json))
    monkeypatch.setattr(cli, "_now", lambda: datetime(2026, 11, 12, 6, tzinfo=timezone.utc))


def test_alerts_command(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    forecast_json: dict[str, Any],
    ensemble_json: dict[str, Any],
    marine_json: dict[str, Any],
) -> None:
    _fake(monkeypatch, forecast_json, ensemble_json, marine_json)
    f = tmp_path / "c.yaml"
    f.write_text(ALERT_CONFIG)
    assert cli.main(["--config", str(f), "alerts", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    by_name = {a["name"]: a for a in out["alerts"]}
    assert set(by_name) == {"calm", "rain"}
    calm = by_name["calm"]
    assert calm["start"] == "2026-11-12T06:00:00+00:00"
    assert calm["task_due"] == "2026-11-12T05:00:00+00:00"
    assert " kn" in calm["summary"]
    assert by_name["rain"]["summary"] is None
    assert cli.main(["--config", str(f), "alerts"]) == 0
    text = capsys.readouterr().out
    assert "calm" in text
    assert "enjoy it" in text
    assert "never" not in text


def test_alerts_command_without_alerts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    f = tmp_path / "c.yaml"
    f.write_text("places:\n  home: {position: [1, 2]}\n")
    assert cli.main(["--config", str(f), "alerts", "home"]) == 2
    assert "no alerts" in capsys.readouterr().err


def test_forecast_table_in_display_unit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    forecast_json: dict[str, Any],
    ensemble_json: dict[str, Any],
    marine_json: dict[str, Any],
) -> None:
    _fake(monkeypatch, forecast_json, ensemble_json, marine_json)
    f = tmp_path / "c.yaml"
    f.write_text("units: {wind: bft}\n")
    assert cli.main(["--config", str(f), "forecast", "60.39,5.32", "--hours", "6"]) == 0
    assert "in bft" in capsys.readouterr().out


def test_alerts_write_puts_them_in_the_calendar(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    forecast_json: dict[str, Any],
    ensemble_json: dict[str, Any],
    marine_json: dict[str, Any],
) -> None:
    from contextlib import contextmanager

    from calendaring import Backend, Component, Workspace

    from weather_planner.calendar import Calendars

    _fake(monkeypatch, forecast_json, ensemble_json, marine_json)
    backend = Backend.open(str(tmp_path))
    Workspace([backend])
    collection = backend.create_collection("w", components={Component.EVENT, Component.TASK})
    sections: list[str | None] = []

    @contextmanager
    def fake_open(section: str | None = None) -> Any:
        sections.append(section)
        yield Calendars(events=collection, tasks=collection)

    monkeypatch.setattr(cli, "open_calendars", fake_open)
    f = tmp_path / "c.yaml"
    f.write_text(ALERT_CONFIG)
    assert cli.main(["--config", str(f), "alerts", "--write"]) == 0
    out = capsys.readouterr().out
    assert "created" in out
    assert sections == [None]  # no calendar configured: the default section
    assert len(collection.events()) == 1
    assert {str(t.component["SUMMARY"]) for t in collection.tasks()} == {"enjoy it", "close hatches"}
    assert cli.main(["--config", str(f), "alerts", "--write"]) == 0
    assert "created" not in capsys.readouterr().out


WATCH_CONFIG = """
default_place: home
watch: [home, cabin]
places:
  home: {position: [60.39, 5.32], alerts: [calm]}
  cabin: {position: [60.0, 5.0], alerts: [rain]}
  old: {position: [43.2, 27.9], alerts: []}
alerts:
  calm:
    gust: 0
    task: enjoy it
  rain:
    rain: 0
    probability: 0.01
    event: false
    task: close hatches
"""


def test_alerts_command_checks_every_watched_place_with_its_own_alerts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    forecast_json: dict[str, Any],
    ensemble_json: dict[str, Any],
    marine_json: dict[str, Any],
) -> None:
    _fake(monkeypatch, forecast_json, ensemble_json, marine_json)
    f = tmp_path / "c.yaml"
    f.write_text(WATCH_CONFIG)
    assert cli.main(["--config", str(f), "alerts", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert [(p["place"], {a["name"] for a in p["alerts"]}) for p in out["places"]] == [
        ("home", {"calm"}),
        ("cabin", {"rain"}),
    ]
    assert cli.main(["--config", str(f), "alerts", "cabin", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["place"] == "cabin"  # one place: as before
    assert cli.main(["--config", str(f), "alerts"]) == 0
    text = capsys.readouterr().out
    assert "home:" in text
    assert "cabin:" in text


def test_alerts_write_clears_a_place_without_alerts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    forecast_json: dict[str, Any],
    ensemble_json: dict[str, Any],
    marine_json: dict[str, Any],
) -> None:
    from contextlib import contextmanager

    from calendaring import Backend, Component, Workspace

    from weather_planner.calendar import Calendars

    _fake(monkeypatch, forecast_json, ensemble_json, marine_json)
    backend = Backend.open(str(tmp_path))
    Workspace([backend])
    collection = backend.create_collection("w", components={Component.EVENT, Component.TASK})

    @contextmanager
    def fake_open(section: str | None = None) -> Any:
        yield Calendars(events=collection, tasks=collection)

    monkeypatch.setattr(cli, "open_calendars", fake_open)
    f = tmp_path / "c.yaml"
    f.write_text(WATCH_CONFIG)
    assert cli.main(["--config", str(f), "alerts", "--write"]) == 0
    assert {str(t.component["SUMMARY"]) for t in collection.tasks()} == {"enjoy it", "close hatches"}
    # the boat moves away from home: its items go, the cabin's stay
    f.write_text(WATCH_CONFIG.replace("alerts: [calm]", "alerts: []"))
    assert cli.main(["--config", str(f), "alerts", "--write"]) == 0
    assert "deleted" in capsys.readouterr().out
    assert {str(t.component["SUMMARY"]) for t in collection.tasks()} == {"close hatches"}


def test_a_failing_place_does_not_stop_the_others(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    forecast_json: dict[str, Any],
    ensemble_json: dict[str, Any],
    marine_json: dict[str, Any],
) -> None:
    from contextlib import contextmanager

    from calendaring import Backend, Component, Workspace

    from weather_planner.calendar import Calendars

    class Failing(FakeClient):
        def forecast(self, lat: float, lon: float, models: Any, days: int) -> Forecast:
            if lat == 60.0:
                raise ValueError("Open-Meteo error: cabin is down")
            return super().forecast(lat, lon, models, days)

    _fake(monkeypatch, forecast_json, ensemble_json, marine_json)
    monkeypatch.setattr(cli, "Client", lambda: Failing(forecast_json, ensemble_json, marine_json))
    backend = Backend.open(str(tmp_path))
    Workspace([backend])
    collection = backend.create_collection("w", components={Component.EVENT, Component.TASK})

    @contextmanager
    def fake_open(section: str | None = None) -> Any:
        yield Calendars(events=collection, tasks=collection)

    monkeypatch.setattr(cli, "open_calendars", fake_open)
    f = tmp_path / "c.yaml"
    f.write_text(WATCH_CONFIG)
    assert cli.main(["--config", str(f), "alerts", "--write"]) == 1
    captured = capsys.readouterr()
    assert "cabin: Open-Meteo error: cabin is down" in captured.err
    assert {str(t.component["SUMMARY"]) for t in collection.tasks()} == {"enjoy it"}  # home still synced


def test_a_single_failing_place_exits_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class Down:
        def forecast(self, *args: Any, **kwargs: Any) -> Forecast:
            raise ValueError("Open-Meteo error: down")

    monkeypatch.setattr(cli, "Client", Down)
    f = tmp_path / "c.yaml"
    f.write_text(WATCH_CONFIG)
    assert cli.main(["--config", str(f), "alerts", "home", "--json"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "down" in captured.err


SKY_CONFIG = """
default_place: tromso
places:
  tromso: {position: [69.6492, 18.9553]}
  oslo: {position: [59.9614, 10.8806]}
"""


def test_sky_lists_in_local_time(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    f = tmp_path / "c.yaml"
    f.write_text(SKY_CONFIG)
    assert cli.main(["--config", str(f), "sky", "2026-12-22", "--tz", "Europe/Oslo"]) == 0
    out = capsys.readouterr().out
    assert "civil dawn tromso" in out
    assert "sunrise" not in out  # polar night
    assert out.startswith("2026-12-22 ")
    assert cli.main(["--config", str(f), "sky", "2026-12-22", "--place", "oslo", "--no-twilight"]) == 0
    out = capsys.readouterr().out
    assert "sunrise oslo" in out
    assert "dawn" not in out


def test_sky_rejects_bad_dates_and_places(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    f = tmp_path / "c.yaml"
    f.write_text(SKY_CONFIG)
    assert cli.main(["--config", str(f), "sky", "2026-12-22", "2026-12-21"]) == 2
    assert "before" in capsys.readouterr().err
    assert cli.main(["--config", str(f), "sky", "2026-12-22", "--place", "nowhere"]) == 2
    assert cli.main(["--config", str(f), "sky", "2026-12-22", "--tz", "Mars/Olympus"]) == 2


def test_sky_write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from contextlib import contextmanager

    from calendaring import Backend, Component, Workspace

    from weather_planner.calendar import Calendars

    backend = Backend.open(str(tmp_path))
    Workspace([backend])
    collection = backend.create_collection("w", components={Component.EVENT, Component.TASK})

    @contextmanager
    def fake_open(section: str | None = None) -> Any:
        yield Calendars(events=collection, tasks=collection, searched=[collection])

    monkeypatch.setattr(cli, "open_calendars", fake_open)
    f = tmp_path / "c.yaml"
    f.write_text(SKY_CONFIG)
    args = ["--config", str(f), "sky", "2026-12-22", "2026-12-23", "--tz", "Europe/Oslo", "--write"]
    assert cli.main(args) == 0
    assert "created event: civil dawn tromso" in capsys.readouterr().out
    count = len(collection.events())
    assert count == 4  # the polar night: civil dawn and dusk, two days
    assert cli.main(args) == 0
    assert "created" not in capsys.readouterr().out
    assert len(collection.events()) == count
    assert cli.main([*args[:-1], "--clear"]) == 0
    assert "deleted event: civil dawn tromso" in capsys.readouterr().out
    assert collection.events() == []


def test_alerts_fetch_the_kp_forecast_only_for_aurora(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    forecast_json: dict[str, Any],
    ensemble_json: dict[str, Any],
    marine_json: dict[str, Any],
) -> None:
    from weather_planner.swpc import KpForecast

    _fake(monkeypatch, forecast_json, ensemble_json, marine_json)
    fetched: list[int] = []

    def fake_kp() -> KpForecast:
        fetched.append(1)
        start = datetime(2026, 11, 12, tzinfo=timezone.utc)
        return KpForecast([(start + timedelta(hours=3 * k), 5.0) for k in range(24)])

    monkeypatch.setattr(cli, "fetch_kp", fake_kp)
    f = tmp_path / "c.yaml"
    f.write_text("places:\n  home: {position: [60.39, 5.32]}\nalerts:\n  aurora: {aurora: 3}\n")
    assert cli.main(["--config", str(f), "alerts", "home", "--json"]) == 0
    assert fetched == [1]
    assert json.loads(capsys.readouterr().out)["alerts"][0]["summary"] == "aurora at Kp 5.0"
    f.write_text("places:\n  home: {position: [60.39, 5.32]}\nalerts:\n  calm: {gust: 0}\n")
    assert cli.main(["--config", str(f), "alerts", "home", "--json"]) == 0
    assert fetched == [1]


FOLLOW_CONFIG = """
default_place: home
watch: [boat]
places:
  home: {position: [60.39, 5.32]}
  boat: {position: [60.0, 5.0], alerts: [rain]}
  away: {position: [59.9, 10.9]}
alerts:
  calm:
    gust: 0
    task: enjoy it
  rain:
    rain: 0
    probability: 0.01
    event: false
    task: close hatches
follow: {alerts: [calm]}
"""


def _calendar_with(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    from contextlib import contextmanager

    from calendaring import Backend, Component, Workspace

    from weather_planner.calendar import Calendars

    backend = Backend.open(str(tmp_path))
    Workspace([backend])
    collection = backend.create_collection("w", components={Component.EVENT, Component.TASK})

    @contextmanager
    def fake_open(section: str | None = None) -> Any:
        yield Calendars(events=collection, tasks=collection, searched=[collection])

    monkeypatch.setattr(cli, "open_calendars", fake_open)
    return collection


def test_alerts_follow_the_itinerary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    forecast_json: dict[str, Any],
    ensemble_json: dict[str, Any],
    marine_json: dict[str, Any],
) -> None:
    _fake(monkeypatch, forecast_json, ensemble_json, marine_json)  # now: 2026-11-12 06:00 UTC
    collection = _calendar_with(tmp_path, monkeypatch)
    trip = collection.add_event(
        uid="trip",
        summary="train to away",
        start=datetime(2026, 11, 12, 10, tzinfo=timezone.utc),
        end=datetime(2026, 11, 12, 12, tzinfo=timezone.utc),
    )
    trip.component.add("GEO", (59.91, 10.75))  # 9 km from "away"
    trip.save()
    f = tmp_path / "c.yaml"
    f.write_text(FOLLOW_CONFIG)
    assert cli.main(["--config", str(f), "alerts", "--json"]) == 0
    out = {p["place"]: p["alerts"] for p in json.loads(capsys.readouterr().out)["places"]}
    assert set(out) == {"boat", "home", "away"}
    assert {a["name"] for a in out["boat"]} == {"rain"}  # the boat keeps its own, all the time
    [home] = out["home"]
    assert home["end"] == "2026-11-12T12:00:00+00:00"  # until the arrival away
    [away] = out["away"]
    assert away["start"] == "2026-11-12T12:00:00+00:00"
    assert cli.main(["--config", str(f), "alerts", "--write"]) == 0
    tasks = [t.component for t in collection.tasks()]
    assert sorted(str(t["LOCATION"]) for t in tasks if str(t["SUMMARY"]) == "enjoy it") == ["away", "home"]


def test_sky_follows_the_itinerary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    collection = _calendar_with(tmp_path, monkeypatch)
    trip = collection.add_event(
        uid="trip",
        summary="flight",
        start=datetime(2026, 12, 22, 12, tzinfo=timezone.utc),
        end=datetime(2026, 12, 22, 14, tzinfo=timezone.utc),
    )
    trip.component.add("GEO", (59.91, 10.75))
    trip.save()
    f = tmp_path / "c.yaml"
    f.write_text(FOLLOW_CONFIG)
    args = ["--config", str(f), "sky", "2026-12-22", "2026-12-23", "--tz", "Europe/Oslo", "--write"]
    assert cli.main(args) == 0
    out = capsys.readouterr().out
    assert "sunrise home" in out  # the morning at home
    assert "sunset away" in out  # the afternoon away
    assert "sunset home" not in out.split("2026-12-23")[0]
    assert "sunrise away" in out  # the next morning
    assert cli.main(args) == 0
    assert "created" not in capsys.readouterr().out


def test_a_place_on_the_itinerary_may_list_its_own_alerts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    forecast_json: dict[str, Any],
    ensemble_json: dict[str, Any],
    marine_json: dict[str, Any],
) -> None:
    _fake(monkeypatch, forecast_json, ensemble_json, marine_json)
    _calendar_with(tmp_path, monkeypatch)
    f = tmp_path / "c.yaml"
    f.write_text(
        FOLLOW_CONFIG.replace("home: {position: [60.39, 5.32]}", "home: {position: [60.39, 5.32], alerts: [rain]}")
    )
    assert cli.main(["--config", str(f), "alerts", "--json"]) == 0
    out = {p["place"]: p["alerts"] for p in json.loads(capsys.readouterr().out)["places"]}
    assert {a["name"] for a in out["home"]} == {"rain"}  # not follow's calm


def test_the_itinerary_does_not_snap_to_watched_places(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    collection = _calendar_with(tmp_path, monkeypatch)
    trip = collection.add_event(
        uid="trip",
        summary="to the boat",
        start=datetime(2026, 12, 22, 12, tzinfo=timezone.utc),
        end=datetime(2026, 12, 22, 14, tzinfo=timezone.utc),
    )
    trip.component.add("GEO", (60.0, 5.0))  # the boat's position exactly; "aboard" is a bit off
    trip.save()
    f = tmp_path / "c.yaml"
    f.write_text(FOLLOW_CONFIG.replace("  away: {position: [59.9, 10.9]}", "  aboard: {position: [60.001, 5.0]}"))
    assert cli.main(["--config", str(f), "sky", "2026-12-23", "--tz", "Europe/Oslo"]) == 0
    out = capsys.readouterr().out
    assert "aboard" in out
    assert "boat" not in out


def test_sky_twilight_from_config_place_and_command_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    f = tmp_path / "c.yaml"
    f.write_text(
        SKY_CONFIG.replace(
            "oslo: {position: [59.9614, 10.8806]}", "oslo: {position: [59.9614, 10.8806], twilight: [civil, nautical]}"
        )
    )
    assert cli.main(["--config", str(f), "sky", "2026-12-22", "--tz", "Europe/Oslo"]) == 0
    out = capsys.readouterr().out
    assert "civil dawn tromso" in out
    assert "nautical" not in out  # the default is civil only
    assert cli.main(["--config", str(f), "sky", "2026-12-22", "--place", "oslo"]) == 0
    out = capsys.readouterr().out
    assert "nautical dawn oslo" in out
    assert "astronomical" not in out
    assert cli.main(["--config", str(f), "sky", "2026-12-22", "--twilight", "astronomical"]) == 0
    out = capsys.readouterr().out
    assert "astronomical dawn tromso" in out
    assert "civil" not in out
    assert cli.main(["--config", str(f), "sky", "2026-12-22", "--twilight", "dusky"]) == 2


def test_the_default_timezone_keeps_summer_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TZ", "Europe/Oslo")
    zone = cli._zone(None)
    assert datetime(2027, 7, 1, 12, tzinfo=zone).utcoffset() == timedelta(hours=2)
    assert datetime(2027, 1, 1, 12, tzinfo=zone).utcoffset() == timedelta(hours=1)
    monkeypatch.setenv("TZ", ":Europe/Sofia")
    assert datetime(2027, 7, 1, 12, tzinfo=cli._zone(None)).utcoffset() == timedelta(hours=3)


def test_an_empty_twilight_list_means_none(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    f = tmp_path / "c.yaml"
    f.write_text(
        "twilight: [civil]\n"
        + SKY_CONFIG.replace(
            "tromso: {position: [69.6492, 18.9553]}", "tromso: {position: [69.6492, 18.9553], twilight: []}"
        )
    )
    assert cli.main(["--config", str(f), "sky", "2026-12-22"]) == 0
    assert "dawn" not in capsys.readouterr().out
    f.write_text(SKY_CONFIG)
    assert cli.main(["--config", str(f), "sky", "2026-12-22", "--twilight", ""]) == 0
    assert "dawn" not in capsys.readouterr().out


def test_alerts_with_follow_and_a_ragged_now_settle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    forecast_json: dict[str, Any],
    ensemble_json: dict[str, Any],
    marine_json: dict[str, Any],
) -> None:
    _fake(monkeypatch, forecast_json, ensemble_json, marine_json)
    _calendar_with(tmp_path, monkeypatch)
    f = tmp_path / "c.yaml"
    f.write_text(FOLLOW_CONFIG)
    now = datetime(2026, 11, 12, 6, 37, 12, 345678, tzinfo=timezone.utc)
    monkeypatch.setattr(cli, "_now", lambda: now)
    assert cli.main(["--config", str(f), "alerts", "--write"]) == 0
    assert "created" in capsys.readouterr().out
    # within the hour: an alert reaching the horizon still grows as the hour (and horizon) moves on
    monkeypatch.setattr(cli, "_now", lambda: now + timedelta(minutes=10, microseconds=11))
    assert cli.main(["--config", str(f), "alerts", "--write"]) == 0
    out = capsys.readouterr().out
    assert "updated" not in out
    assert "created" not in out


def test_alerts_with_follow_and_nowhere_to_be_is_quiet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _calendar_with(tmp_path, monkeypatch)
    f = tmp_path / "c.yaml"
    f.write_text("places:\n  home: {position: [60.39, 5.32]}\nalerts:\n  calm: {gust: 0}\nfollow: {alerts: [calm]}\n")
    assert cli.main(["--config", str(f), "alerts"]) == 0
    assert "itinerary" in capsys.readouterr().err


def test_sky_follow_removes_events_from_where_the_user_no_longer_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    collection = _calendar_with(tmp_path, monkeypatch)
    trip = collection.add_event(
        uid="trip",
        summary="flight",
        start=datetime(2026, 12, 22, 12, tzinfo=timezone.utc),
        end=datetime(2026, 12, 22, 14, tzinfo=timezone.utc),
    )
    trip.component.add("GEO", (59.91, 10.75))
    trip.save()
    f = tmp_path / "c.yaml"
    f.write_text(FOLLOW_CONFIG)
    args = ["--config", str(f), "sky", "2026-12-22", "2026-12-23", "--tz", "Europe/Oslo", "--write"]
    assert cli.main(args) == 0
    capsys.readouterr()
    trip.delete()  # the trip is off: home all the time
    assert cli.main(args) == 0
    capsys.readouterr()
    summaries = [str(e.component["SUMMARY"]) for e in collection.events()]
    assert not any(" away " in s for s in summaries)
    assert any("sunset home" in s for s in summaries)
