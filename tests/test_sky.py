from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from calendaring import Backend, Component, Workspace

from weather_planner.calendar import CATEGORY, Calendars, sync_sky
from weather_planner.places import Place
from weather_planner.sky import SkyEvent, local_span, sky_events, summary, sun_altitude

TROMSO = Place("tromso", (69.6492, 18.9553), (69.6492, 18.9553))
OSLO = Place("oslo", (59.9614, 10.8806), (59.9614, 10.8806))
OSLO_TZ = ZoneInfo("Europe/Oslo")


def _local(events: list[SkyEvent], kind: str) -> list[str]:
    return [e.time.astimezone(OSLO_TZ).strftime("%m-%d %H:%M") for e in events if e.kind == kind]


def test_polar_night_has_twilight_but_no_sunrise() -> None:
    start, end = local_span(date(2026, 12, 22), date(2026, 12, 22), OSLO_TZ)
    evs = sky_events(TROMSO.position, start, end)
    kinds = {e.kind for e in evs}
    assert "sunrise" not in kinds
    assert "sunset" not in kinds
    # the sun peaks around -3°: civil twilight around noon, from about 09:30 to 13:55 local time
    [dawn] = _local(evs, "civil dawn")
    [dusk] = _local(evs, "civil dusk")
    assert "12-22 09:25" <= dawn <= "12-22 09:40"
    assert "12-22 13:45" <= dusk <= "12-22 14:00"
    assert {"nautical dawn", "nautical dusk", "astronomical dawn", "astronomical dusk"} <= kinds


def test_the_sun_returns_to_tromso_in_mid_january() -> None:
    start, end = local_span(date(2027, 1, 10), date(2027, 1, 20), OSLO_TZ)
    rises = _local(sky_events(TROMSO.position, start, end), "sunrise")
    assert rises
    assert "01-14" <= rises[0][:5] <= "01-17"


def test_oslo_sun_and_moon_on_a_winter_day() -> None:
    start, end = local_span(date(2026, 12, 22), date(2026, 12, 22), OSLO_TZ)
    evs = sky_events(OSLO.position, start, end)
    # the almanac's figures for Oslo on the winter solstice: about 09:18 and 15:12
    assert _local(evs, "sunrise") == ["12-22 09:18"]
    assert _local(evs, "sunset") == ["12-22 15:12"]
    assert all(start <= e.time < end for e in evs)
    assert [e.time for e in evs] == sorted(e.time for e in evs)
    moon = next(e for e in evs if e.kind == "moonrise")
    assert moon.phase is not None
    assert 90 < moon.phase <= 100  # full moon on the 24th


def test_no_twilight_when_not_asked_for() -> None:
    start, end = local_span(date(2026, 12, 22), date(2026, 12, 22), OSLO_TZ)
    assert not [e for e in sky_events(OSLO.position, start, end, twilight=()) if "dawn" in e.kind]
    civil = {e.kind for e in sky_events(TROMSO.position, start, end, twilight=("civil",))}
    assert {"civil dawn", "civil dusk"} <= civil
    assert not any(k.startswith(("nautical", "astronomical")) for k in civil)


def test_full_moon() -> None:
    start, end = local_span(date(2026, 12, 20), date(2026, 12, 28), OSLO_TZ)
    [full] = [e for e in sky_events(OSLO.position, start, end) if e.kind == "full moon"]
    assert full.time.astimezone(OSLO_TZ).date() == date(2026, 12, 24)


def test_summary() -> None:
    t = datetime(2026, 12, 22, tzinfo=timezone.utc)
    assert summary(SkyEvent(t, "sunrise", 118.0, 0.0), "varna") == "sunrise varna 118° ESE"
    assert summary(SkyEvent(t, "moonrise", 76.0, 0.0, 87.4), "varna") == "moonrise varna 76° ENE (87% lit)"
    assert summary(SkyEvent(t, "full moon", 229.0, 50.2, 100.0), "oslo") == "full moon oslo (az 229° SW, alt 50°)"
    assert summary(SkyEvent(t, "civil dawn", 150.0, -6.0), "tromso") == "civil dawn tromso 150° SSE"


def test_sun_altitude() -> None:
    noon = datetime(2026, 12, 22, 10, 40, tzinfo=timezone.utc)  # local noon in Tromsø
    assert -4 < sun_altitude(TROMSO.position, noon) < -2
    assert sun_altitude(TROMSO.position, noon + timedelta(hours=12)) < -40


@pytest.fixture
def collection(tmp_path: Path) -> Any:
    backend = Backend.open(str(tmp_path))
    with Workspace([backend]):
        yield backend.create_collection("sky", components={Component.EVENT, Component.TASK})


def _summaries(collection: Any) -> list[str]:
    return sorted(str(e.component["SUMMARY"]) for e in collection.events())


def test_sync_creates_moments_then_is_quiet(collection: Any) -> None:
    cals = Calendars(events=collection, tasks=collection, searched=[collection])
    start, end = local_span(date(2026, 12, 22), date(2026, 12, 23), OSLO_TZ)
    evs = sky_events(TROMSO.position, start, end)
    report = sync_sky(cals, TROMSO, evs, start, end)
    assert len(report.created) == len(evs)
    [first, *_] = sorted(collection.events(), key=lambda e: e.component.decoded("DTSTART"))
    c = first.component
    assert CATEGORY in [str(x) for x in c.categories]
    assert c["TRANSP"] == "TRANSPARENT"
    assert str(c["LOCATION"]) == "tromso"
    assert c.decoded("DTSTART") == c.decoded("DTEND")  # a moment
    again = sync_sky(cals, TROMSO, evs, start, end)
    assert (again.created, again.updated, again.deleted) == ([], [], [])


def test_sync_replaces_within_the_range_only_and_leaves_other_places(collection: Any) -> None:
    cals = Calendars(events=collection, tasks=collection, searched=[collection])
    start, end = local_span(date(2026, 12, 22), date(2026, 12, 24), OSLO_TZ)
    sync_sky(cals, OSLO, sky_events(OSLO.position, start, end), start, end)
    sync_sky(cals, TROMSO, sky_events(TROMSO.position, start, end), start, end)
    oslo_before = [s for s in _summaries(collection) if " oslo" in s]
    # clearing a day in the middle for Oslo leaves the other days, and Tromsø, alone
    mid_start, mid_end = local_span(date(2026, 12, 23), date(2026, 12, 23), OSLO_TZ)
    report = sync_sky(cals, OSLO, [], mid_start, mid_end)
    assert report.deleted
    oslo_after = [s for s in _summaries(collection) if " oslo" in s]
    assert len(oslo_after) == len(oslo_before) - len(report.deleted)
    assert any(" tromso" in s for s in _summaries(collection))


def test_no_event_is_lost_or_doubled_at_a_boundary() -> None:
    # splitting a span at any event's (rounded) minute gives the same events as the whole span
    start, end = local_span(date(2026, 12, 20), date(2026, 12, 22), OSLO_TZ)

    def keys(evs: list[SkyEvent]) -> list[tuple[datetime, str]]:
        return [(e.time, e.kind) for e in evs]  # ephem's search lands milliseconds apart from another start

    whole = keys(sky_events(OSLO.position, start, end))
    for t, _ in whole:
        assert keys(sky_events(OSLO.position, start, t)) + keys(sky_events(OSLO.position, t, end)) == whole
