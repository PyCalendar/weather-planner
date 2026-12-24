"""``alerts`` when the ensemble or marine forecast cannot be had, but the main one can."""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import niquests
import pytest
from calendaring import Backend, Component, Workspace

from weather_planner import cli
from weather_planner.calendar import Calendars
from weather_planner.config import parse_alert
from weather_planner.openmeteo import ENSEMBLE_URL, FORECAST_URL, MARINE_URL, Client
from weather_planner.swpc import KpForecast

NOW = datetime(2026, 11, 12, 6, tzinfo=timezone.utc)
CONFIG = """
default_place: home
places:
  home: {position: [60.39, 5.32]}
alerts:
  calm: {gust: 0, task: enjoy it}
  rain: {rain: 0, probability: 0.01, event: false, task: close hatches}
  swell: {waves: 0, task: double the lines}
  blow: {gust: 0, waves: 0, event: false, task: stay in port}
"""
ALL_TASKS = {"enjoy it", "close hatches", "double the lines", "stay in port"}


class Response:
    def __init__(self, data: Any, status: int = 200) -> None:
        self.data, self.status = data, status

    def json(self) -> Any:
        if self.data is None:
            raise ValueError("not JSON")
        return self.data

    def raise_for_status(self) -> None:
        if self.status >= 400:
            raise niquests.HTTPError(f"{self.status} Server Error")


class Web:
    """The HTTP layer: a response, or an exception to raise, per URL."""

    def __init__(self, answers: dict[str, Any]) -> None:
        self.good = {url: Response(data) for url, data in answers.items()}
        self.answers: dict[str, Any] = dict(self.good)
        self.only: float | None = None  # fail at this latitude only

    def get(self, url: str, params: dict[str, Any], timeout: float) -> Response:
        answers = self.good if self.only not in (None, params["latitude"]) else self.answers
        answer = answers[url]
        if isinstance(answer, Exception):
            raise answer
        assert isinstance(answer, Response)
        return answer

    def fail(self, *urls: str, how: Any = None) -> None:
        for url in urls:
            self.answers[url] = how or Response({"error": True, "reason": "overloaded"}, 400)

    def recover(self) -> None:
        self.answers = dict(self.good)


@pytest.fixture
def web(
    monkeypatch: pytest.MonkeyPatch,
    forecast_json: dict[str, Any],
    ensemble_json: dict[str, Any],
    marine_json: dict[str, Any],
) -> Web:
    web = Web({FORECAST_URL: forecast_json, ENSEMBLE_URL: ensemble_json, MARINE_URL: marine_json})
    monkeypatch.setattr(cli, "Client", lambda: Client(session=web))
    monkeypatch.setattr(cli, "_now", lambda: NOW)
    return web


@pytest.fixture
def collection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    from contextlib import contextmanager

    (tmp_path / "cal").mkdir()
    backend = Backend.open(str(tmp_path / "cal"))
    Workspace([backend])
    collection = backend.create_collection("w", components={Component.EVENT, Component.TASK})

    @contextmanager
    def fake_open(section: str | None = None) -> Any:
        yield Calendars(events=collection, tasks=collection, searched=[collection])

    monkeypatch.setattr(cli, "open_calendars", fake_open)
    return collection


@pytest.fixture
def config(tmp_path: Path) -> str:
    f = tmp_path / "c.yaml"
    f.write_text(CONFIG)
    return str(f)


@pytest.fixture
def no_grace(monkeypatch: pytest.MonkeyPatch) -> None:
    """Have the calendar tell at once what was not checked."""
    monkeypatch.setattr(cli, "FORECAST_GRACE", timedelta(0))


def tasks(collection: Any) -> set[str]:
    return {str(t.component["SUMMARY"]) for t in collection.tasks()}


def notices(collection: Any) -> list[Any]:
    return [e.component for e in collection.events() if str(e.component["SUMMARY"]).startswith("NOT CHECKED")]


every_failure = pytest.mark.parametrize(
    "how",
    [
        Response({"error": True, "reason": "overloaded"}, 400),
        Response(None, 502),
        Response(None),
        Response({"latitude": 1, "longitude": 2}),
        Response({"latitude": 1, "longitude": 2, "hourly": {"time": [], "wind_gusts_10m_gfs_seamless": []}}),
        niquests.ConnectionError("no route to api.invalid"),
    ],
    ids=["api-error", "http-error", "not-json", "malformed", "empty", "network"],
)


@every_failure
@pytest.mark.parametrize(
    ("url", "source", "checked", "skipped"),
    [
        (ENSEMBLE_URL, "ensemble", {"calm", "swell", "blow"}, ["rain"]),
        (MARINE_URL, "marine", {"calm", "rain"}, ["swell", "blow"]),
    ],
    ids=["ensemble", "marine"],
)
def test_rules_not_needing_the_failed_forecast_are_still_checked(
    web: Web,
    config: str,
    capsys: pytest.CaptureFixture[str],
    url: str,
    source: str,
    checked: set[str],
    skipped: list[str],
    how: Any,
) -> None:
    web.fail(url, how=how)
    assert cli.main(["--config", config, "alerts", "--json"]) == 1
    captured = capsys.readouterr()
    out = json.loads(captured.out)
    assert {a["name"] for a in out["alerts"]} == checked
    reason = f"no {source} forecast"
    spans = [{"start": NOW.isoformat(), "end": (NOW + timedelta(hours=48)).isoformat()}]
    assert out["not_checked"] == [{"name": n, "missing": [source], "reason": reason, "spans": spans} for n in skipped]
    assert f"warning: home: no {source} forecast" in captured.err
    assert f"NOT CHECKED: {', '.join(skipped)}" in captured.err
    assert cli.main(["--config", config, "alerts"]) == 1
    assert f"NOT CHECKED: {', '.join(skipped)}" in capsys.readouterr().out


def test_nothing_is_reported_unchecked_when_all_is_well(
    web: Web, config: str, collection: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["--config", config, "alerts", "--write", "--json"]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["not_checked"] == []
    assert "NOT CHECKED" not in captured.err
    assert notices(collection) == []


@pytest.mark.usefixtures("no_grace")
def test_both_failing_leaves_the_plain_rules(web: Web, config: str, collection: Any) -> None:
    web.fail(ENSEMBLE_URL, MARINE_URL)
    assert cli.main(["--config", config, "alerts", "--write"]) == 1
    assert tasks(collection) == {"enjoy it"}
    [notice] = notices(collection)
    for name in ("rain", "swell", "blow", "ensemble", "marine"):
        assert name in str(notice["SUMMARY"])


def test_the_main_forecast_failing_leaves_the_calendar_alone(web: Web, config: str, collection: Any) -> None:
    assert cli.main(["--config", config, "alerts", "--write"]) == 0
    web.fail(FORECAST_URL)
    assert cli.main(["--config", config, "alerts", "--write"]) == 1
    assert tasks(collection) == ALL_TASKS
    assert notices(collection) == []


@every_failure
def test_the_main_forecast_failing_at_one_place_leaves_the_others(
    web: Web, config: str, collection: Any, capsys: pytest.CaptureFixture[str], how: Any
) -> None:
    text = CONFIG.replace("places:\n", "watch: [cabin, home]\nplaces:\n  cabin: {position: [60.0, 5.0]}\n")
    Path(config).write_text(text)
    web.fail(FORECAST_URL, how=how)
    web.only = 60.0
    assert cli.main(["--config", config, "alerts", "--write"]) == 1
    assert "cabin: " in capsys.readouterr().err
    assert {str(t.component["LOCATION"]) for t in collection.tasks()} == {"home"}
    assert tasks(collection) == ALL_TASKS


@pytest.mark.usefixtures("no_grace")
def test_an_ensemble_without_rain_at_one_place_leaves_the_others(
    web: Web, config: str, collection: Any, ensemble_json: dict[str, Any]
) -> None:
    text = CONFIG.replace("places:\n", "watch: [cabin, home]\nplaces:\n  cabin: {position: [60.0, 5.0]}\n")
    Path(config).write_text(text)
    hourly = {k: v for k, v in ensemble_json["hourly"].items() if not k.startswith("precipitation")}
    web.fail(ENSEMBLE_URL, how=Response({**ensemble_json, "hourly": hourly}))
    web.only = 60.0
    assert cli.main(["--config", config, "alerts", "--write"]) == 1
    rainy = {str(t.component["LOCATION"]) for t in collection.tasks() if str(t.component["SUMMARY"]) == "close hatches"}
    assert rainy == {"home"}
    assert tasks(collection) == ALL_TASKS
    [notice] = notices(collection)
    assert str(notice["LOCATION"]) == "cabin"


def test_earlier_items_of_an_unchecked_rule_are_kept(
    web: Web, config: str, collection: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert cli.main(["--config", config, "alerts", "--write"]) == 0
    assert tasks(collection) == ALL_TASKS
    swell = {e.uid for e in collection.events() if "swell" in str(e.component["SUMMARY"])}
    assert swell
    # seen from earlier, every item lies wholly in the future, where stale ones are deleted
    monkeypatch.setattr(cli, "_now", lambda: NOW - timedelta(hours=6))
    web.fail(ENSEMBLE_URL, MARINE_URL)
    # a rule that was checked, and no longer fires, loses its items as usual
    Path(config).write_text(CONFIG.replace("calm: {gust: 0,", "calm: {gust: 90,"))
    assert cli.main(["--config", config, "alerts", "--write"]) == 1
    assert tasks(collection) == ALL_TASKS - {"enjoy it"}
    assert swell <= {e.uid for e in collection.events()}


@pytest.mark.usefixtures("no_grace")
def test_the_calendar_says_what_was_not_checked_until_it_is(
    web: Web, config: str, collection: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    web.fail(MARINE_URL)
    assert cli.main(["--config", config, "alerts", "--write"]) == 1
    [notice] = notices(collection)
    assert str(notice["SUMMARY"]) == "NOT CHECKED: swell, blow (no marine forecast)"
    assert str(notice["LOCATION"]) == "home"
    assert "does not mean" in str(notice["DESCRIPTION"])
    assert notice.decoded("DTSTART") == NOW
    assert notice.decoded("DTEND") >= NOW + timedelta(hours=48)

    # still failing an hour later: the same event, not rewritten
    capsys.readouterr()
    monkeypatch.setattr(cli, "_now", lambda: NOW + timedelta(hours=1))
    assert cli.main(["--config", config, "alerts", "--write"]) == 1
    assert [n["UID"] for n in notices(collection)] == [notice["UID"]]
    assert "event: NOT CHECKED" not in capsys.readouterr().out

    # back again: the notice goes, though it has begun
    web.recover()
    monkeypatch.setattr(cli, "_now", lambda: NOW + timedelta(hours=2))
    assert cli.main(["--config", config, "alerts", "--write"]) == 0
    assert notices(collection) == []


@pytest.mark.usefixtures("no_grace")
def test_no_notice_from_where_the_user_is_not(
    web: Web, config: str, collection: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = CONFIG.replace("{position: [60.39, 5.32]}", "{position: [60.39, 5.32], alerts: [swell]}")
    Path(config).write_text(text + "follow: {alerts: [calm]}\n")
    leaving = collection.add_event(
        uid="trip", summary="train", start=NOW + timedelta(hours=8), end=NOW + timedelta(hours=9)
    )
    leaving.component.add("GEO", (62.0, 6.0))
    leaving.component.add("LOCATION", "Elsewhere")
    leaving.save()
    web.fail(MARINE_URL)
    assert cli.main(["--config", config, "alerts", "--write"]) == 1
    [notice] = notices(collection)
    assert str(notice["LOCATION"]) == "home"
    assert notice.decoded("DTEND") == NOW + timedelta(hours=9)  # when home is left
    # on the way there is nothing left to check at home
    notice_uid = notice["UID"]
    monkeypatch.setattr(cli, "_now", lambda: NOW + timedelta(hours=10))
    assert cli.main(["--config", config, "alerts", "--write"]) == 0
    assert [n["UID"] for n in notices(collection)] == [notice_uid]  # past


def test_the_notices_name_is_reserved() -> None:
    with pytest.raises(ValueError, match="reserved"):
        parse_alert("not-checked", {"gust": 1})


@pytest.mark.usefixtures("no_grace")
def test_a_failed_kp_forecast_leaves_the_other_alerts(
    web: Web, config: str, collection: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    kp = KpForecast([(NOW + timedelta(hours=3 * k), 5.0) for k in range(24)])
    monkeypatch.setattr(cli, "fetch_kp", lambda: kp)
    Path(config).write_text(CONFIG + "  aurora: {aurora: 3, event: false, task: look up}\n")
    assert cli.main(["--config", config, "alerts", "--write"]) == 0
    assert tasks(collection) == ALL_TASKS | {"look up"}
    capsys.readouterr()

    def no_kp() -> KpForecast:
        raise ValueError("the Kp forecast from SWPC: down")

    monkeypatch.setattr(cli, "fetch_kp", no_kp)
    monkeypatch.setattr(cli, "_now", lambda: NOW - timedelta(hours=6))  # all items are ahead, so may be deleted
    assert cli.main(["--config", config, "alerts", "--write", "--json"]) == 1
    captured = capsys.readouterr()
    out = json.loads(captured.out)
    assert {a["name"] for a in out["alerts"]} == {"calm", "rain", "swell", "blow"}
    assert [u["name"] for u in out["not_checked"]] == ["aurora"]
    assert "SWPC: down" in captured.err
    assert tasks(collection) == ALL_TASKS | {"look up"}
    [notice] = notices(collection)
    assert str(notice["SUMMARY"]) == "NOT CHECKED: aurora (no Kp forecast)"


# --- A marine forecast with holes: from midnight on, 3 m in the hours given, else calm ---

MIDNIGHT = datetime(2026, 11, 12, tzinfo=timezone.utc)
WAVES_CONFIG = """
places:
  home: {position: [60.39, 5.32]}
default_place: home
alerts:
  swell: {waves: 2, task: double the lines}
  calm: {gust: 0, event: false, task: enjoy it}
"""


def at(hour: int) -> datetime:
    return MIDNIGHT + timedelta(hours=hour)


@pytest.fixture
def waves(web: Web, config: str, marine_json: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> Any:
    Path(config).write_text(WAVES_CONFIG)
    monkeypatch.setattr(cli, "_now", lambda: MIDNIGHT)

    def set_waves(high: Iterable[int] = (), unknown: Iterable[int] = ()) -> None:
        high, unknown = set(high), set(unknown)
        n = len(marine_json["hourly"]["time"])
        heights = [None if h in unknown else 3.0 if h in high else 0.0 for h in range(n)]
        hourly = {**marine_json["hourly"], "wave_height": heights}
        web.answers[MARINE_URL] = Response({**marine_json, "hourly": hourly})

    return set_waves


def swells(collection: Any) -> list[tuple[datetime, datetime]]:
    """The spans of the swell events; each must have its task."""
    found = [e.component for e in collection.events() if str(e.component["SUMMARY"]).startswith("swell")]
    assert len([t for t in tasks_list(collection) if t == "double the lines"]) == len(found)
    return sorted((c.decoded("DTSTART"), c.decoded("DTEND")) for c in found)


def tasks_list(collection: Any) -> list[str]:
    return [str(t.component["SUMMARY"]) for t in collection.tasks()]


@pytest.mark.usefixtures("no_grace")
def test_no_wave_data_at_all_is_not_calm_weather(
    waves: Any, config: str, collection: Any, capsys: pytest.CaptureFixture[str], marine_json: dict[str, Any]
) -> None:
    waves(high=range(12, 15))
    assert cli.main(["--config", config, "alerts", "--write"]) == 0
    capsys.readouterr()
    waves(unknown=range(72))
    assert cli.main(["--config", config, "alerts", "--write", "--json"]) == 1
    captured = capsys.readouterr()
    out = json.loads(captured.out)
    lat, lon = marine_json["latitude"], marine_json["longitude"]
    why = f"no wave data at {lat:.3f},{lon:.3f}, probably on land"
    assert {a["name"] for a in out["alerts"]} == {"calm"}
    [u] = out["not_checked"]
    assert (u["name"], u["missing"], u["reason"]) == ("swell", ["marine"], why)
    assert why in captured.err
    assert swells(collection) == [(at(12), at(15))]
    [notice] = notices(collection)
    assert str(notice["SUMMARY"]) == f"NOT CHECKED: swell ({why})"
    assert "forecast_point" in str(notice["DESCRIPTION"])


@pytest.mark.usefixtures("no_grace")
def test_items_are_kept_only_where_the_wave_data_is_missing(
    waves: Any, config: str, collection: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    waves(high=[*range(12, 15), *range(30, 33)])
    assert cli.main(["--config", config, "alerts", "--write"]) == 0
    assert swells(collection) == [(at(12), at(15)), (at(30), at(33))]
    waves(unknown=range(10, 17))
    capsys.readouterr()
    assert cli.main(["--config", config, "alerts", "--write", "--json"]) == 1
    [u] = json.loads(capsys.readouterr().out)["not_checked"]
    assert u["spans"] == [{"start": at(9).isoformat(), "end": at(18).isoformat()}]  # in whole windows
    assert swells(collection) == [(at(12), at(15))]
    [notice] = notices(collection)
    assert "swell: Thu 12 09:00 - Thu 12 18:00 UTC" in str(notice["DESCRIPTION"])
    assert notice.decoded("DTSTART") == at(9)
    waves()
    assert cli.main(["--config", config, "alerts", "--write"]) == 0
    assert swells(collection) == []
    assert notices(collection) == []


def test_an_item_does_not_shrink_where_the_wave_data_is_missing(waves: Any, config: str, collection: Any) -> None:
    waves(high=range(12, 24))
    assert cli.main(["--config", config, "alerts", "--write"]) == 0
    waves(high=range(15, 18), unknown=[*range(12, 15), *range(18, 21)])  # calm again from 21
    assert cli.main(["--config", config, "alerts", "--write"]) == 1
    assert swells(collection) == [(at(12), at(21))]


def test_a_missing_hour_does_not_matter_when_another_in_the_window_is_bad(
    waves: Any, config: str, collection: Any
) -> None:
    waves(high=[13], unknown=[12, 14])
    assert cli.main(["--config", config, "alerts", "--write"]) == 0
    assert swells(collection) == [(at(12), at(15))]
    assert notices(collection) == []


@pytest.mark.usefixtures("no_grace")
def test_wave_data_ending_early_gives_a_notice_that_keeps_still(
    waves: Any, config: str, collection: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "_now", lambda: at(1))
    waves(unknown=range(24, 72))
    assert cli.main(["--config", config, "alerts", "--write"]) == 1
    assert "swell: from Fri 13 00:00 UTC on" in capsys.readouterr().out
    [notice] = notices(collection)
    assert notice.decoded("DTSTART") == at(24)
    monkeypatch.setattr(cli, "_now", lambda: at(4))
    assert cli.main(["--config", config, "alerts", "--write"]) == 1
    assert "event: NOT CHECKED" not in capsys.readouterr().out
    assert [n["UID"] for n in notices(collection)] == [notice["UID"]]


def test_a_gap_does_not_matter_where_another_condition_fails(
    waves: Any, web: Web, config: str, collection: Any
) -> None:
    Path(config).write_text(WAVES_CONFIG.replace("swell: {waves: 2,", "swell: {gust: 90, waves: 2,"))
    waves(unknown=range(10, 17))
    assert cli.main(["--config", config, "alerts", "--write"]) == 0
    web.fail(MARINE_URL)
    assert cli.main(["--config", config, "alerts", "--write"]) == 0
    assert notices(collection) == []


def test_an_ongoing_item_is_not_cut_short_by_missing_data(
    waves: Any, config: str, collection: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    waves(high=range(12, 24))
    assert cli.main(["--config", config, "alerts", "--write"]) == 0
    monkeypatch.setattr(cli, "_now", lambda: at(14))
    waves(high=[12, 13], unknown=range(14, 72))
    assert cli.main(["--config", config, "alerts", "--write"]) == 1
    assert swells(collection) == [(at(12), at(24))]


@pytest.mark.usefixtures("no_grace")
def test_the_notice_ends_with_the_gap(waves: Any, config: str, collection: Any) -> None:
    waves(unknown=range(18, 24))
    assert cli.main(["--config", config, "alerts", "--write"]) == 1
    [notice] = notices(collection)
    assert (notice.decoded("DTSTART"), notice.decoded("DTEND")) == (at(18), at(24))


@pytest.mark.usefixtures("no_grace")
def test_the_main_forecast_lacking_a_variable_keeps_the_items(
    web: Web, config: str, collection: Any, forecast_json: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert cli.main(["--config", config, "alerts", "--write"]) == 0
    monkeypatch.setattr(cli, "_now", lambda: MIDNIGHT)
    hourly = {k: [None] * len(v) if "gust" in k else v for k, v in forecast_json["hourly"].items()}
    web.answers[FORECAST_URL] = Response({**forecast_json, "hourly": hourly})
    assert cli.main(["--config", config, "alerts", "--write"]) == 1
    assert tasks(collection) == ALL_TASKS
    [notice] = notices(collection)
    assert str(notice["SUMMARY"]) == "NOT CHECKED: calm, blow (no gust data)"
    # or it is an old one, with nothing about the time to come
    web.recover()
    monkeypatch.setattr(cli, "_now", lambda: at(96))
    assert cli.main(["--config", config, "alerts", "--json"]) == 1


# --- Something missing for long ---


@pytest.fixture
def run_at(config: str, monkeypatch: pytest.MonkeyPatch) -> Any:
    def run(hour: float, *args: str) -> int:
        monkeypatch.setattr(cli, "_now", lambda: MIDNIGHT + timedelta(hours=hour))
        return cli.main(["--config", config, "alerts", *(args or ["--write"])])

    return run


def test_a_long_outage_is_told_in_the_calendar(web: Web, run_at: Any, collection: Any, state_home: Path) -> None:
    assert run_at(0) == 0
    before = {i.uid for i in [*collection.events(), *collection.tasks()]}
    web.fail(FORECAST_URL)
    for hour in (1, 2, 5, 6.9):
        assert run_at(hour) == 1
        assert notices(collection) == []
    assert run_at(7) == 1
    [notice] = notices(collection)
    assert (
        str(notice["SUMMARY"]) == "NOT CHECKED: calm, rain, swell, blow (no complete forecast since Thu 12 01:00 UTC)"
    )
    assert str(notice["LOCATION"]) == "home"
    assert notice.decoded("DTSTART") == at(7)
    assert run_at(8) == 1
    assert [n["UID"] for n in notices(collection)] == [notice["UID"]]
    assert before <= {i.uid for i in [*collection.events(), *collection.tasks()]}  # nothing else touched
    web.recover()
    assert run_at(9) == 0
    assert notices(collection) == []
    assert list(state_home.rglob("*.json")) == []
    # a new outage starts from scratch
    web.fail(FORECAST_URL)
    assert run_at(10) == 1
    assert notices(collection) == []


def test_only_a_run_that_writes_remembers_an_outage(web: Web, run_at: Any, state_home: Path) -> None:
    web.fail(FORECAST_URL)
    assert run_at(1, "--json") == 1
    assert list(state_home.rglob("*")) == []


def test_an_outage_at_one_place_is_told_there_only(web: Web, config: str, run_at: Any, collection: Any) -> None:
    text = CONFIG.replace("places:\n", "watch: [cabin, home]\nplaces:\n  cabin: {position: [60.0, 5.0]}\n")
    Path(config).write_text(text)
    web.fail(FORECAST_URL)
    web.only = 60.0
    assert run_at(1) == 1
    assert run_at(3, "home", "--write") == 0  # says nothing about the cabin
    assert run_at(8) == 1
    assert [str(n["LOCATION"]) for n in notices(collection)] == ["cabin"]


@pytest.mark.parametrize(
    "content", ["", "[1]", '{"home": 3}', '{"home": {"main": 3}}', '{"home": {"main": "2026-11-12"}}']
)
def test_unreadable_state_starts_afresh(web: Web, run_at: Any, collection: Any, state_home: Path, content: str) -> None:
    web.fail(FORECAST_URL)
    assert run_at(1) == 1
    [f] = state_home.rglob("*.json")
    f.write_text(content)
    assert run_at(8) == 1
    assert notices(collection) == []
    assert run_at(14) == 1
    assert len(notices(collection)) == 1


def test_state_that_cannot_be_written_gives_the_notice_at_once(
    web: Web,
    run_at: Any,
    collection: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / "file").write_text("")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "file"))
    web.fail(MARINE_URL)
    for hour in (1, 2):
        assert run_at(hour) == 1
        assert "warning: cannot remember" in capsys.readouterr().err
        assert len(notices(collection)) == 1  # there is no telling later
    web.fail(FORECAST_URL)
    web.answers[MARINE_URL] = web.good[MARINE_URL]
    assert run_at(3) == 1
    assert "no complete forecast" in str(notices(collection)[0]["SUMMARY"])


def test_an_unreachable_calendar_during_an_outage_fails_as_before(
    web: Web, run_at: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def unreachable(section: str | None = None) -> Any:
        raise ValueError("no route to cal.invalid")

    monkeypatch.setattr(cli, "open_calendars", unreachable)
    web.fail(FORECAST_URL)
    assert run_at(1) == 1
    assert "cal.invalid" not in capsys.readouterr().err  # nothing to write yet
    assert run_at(8) == 1
    assert "calendar: no route to cal.invalid" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("url", "names"), [(ENSEMBLE_URL, "rain"), (MARINE_URL, "swell, blow")], ids=["ensemble", "marine"]
)
def test_a_short_dropout_of_any_forecast_is_no_news(
    web: Web, run_at: Any, collection: Any, capsys: pytest.CaptureFixture[str], url: str, names: str
) -> None:
    assert run_at(0) == 0
    for hour in range(1, 13):  # every other fetch fails
        web.fail(url) if hour % 2 else web.recover()
        capsys.readouterr()
        assert run_at(hour) == hour % 2
        assert (f"NOT CHECKED: {names}" in capsys.readouterr().err) == bool(hour % 2)
        assert notices(collection) == []
        assert tasks(collection) == ALL_TASKS
    web.fail(url)
    for hour in range(13, 19):
        assert run_at(hour) == 1
        assert notices(collection) == []
    assert run_at(19) == 1
    [notice] = notices(collection)
    assert str(notice["SUMMARY"]).startswith(f"NOT CHECKED: {names} (")


def test_each_forecast_has_its_own_clock(web: Web, run_at: Any, collection: Any) -> None:
    web.fail(MARINE_URL)
    assert run_at(1) == 1
    web.fail(FORECAST_URL)  # which leaves the marine one untried
    assert run_at(3) == 1
    web.recover()
    web.fail(MARINE_URL, ENSEMBLE_URL)
    assert run_at(5) == 1
    assert notices(collection) == []
    assert run_at(7) == 1
    [notice] = notices(collection)
    assert str(notice["SUMMARY"]) == "NOT CHECKED: swell, blow (no marine forecast)"
    assert run_at(11) == 1
    [notice] = notices(collection)
    assert "rain" in str(notice["SUMMARY"])


def test_a_failed_fetch_counts_also_while_it_does_not_matter(
    waves: Any, web: Web, config: str, run_at: Any, collection: Any
) -> None:
    Path(config).write_text(WAVES_CONFIG.replace("swell: {waves: 2,", "swell: {gust: 90, waves: 2,"))
    web.fail(MARINE_URL)
    assert run_at(1) == 0
    Path(config).write_text(WAVES_CONFIG)  # as if the wind had risen
    assert run_at(7) == 1
    assert len(notices(collection)) == 1


def test_one_odd_answer_never_reaches_the_calendar(waves: Any, run_at: Any, collection: Any) -> None:
    waves(unknown=range(10, 17))
    assert run_at(1) == 1
    waves()
    assert run_at(2) == 0
    waves(unknown=range(72))  # land
    for hour in (3, 8):
        assert run_at(hour) == 1
        assert notices(collection) == []
    assert run_at(9) == 1
    [notice] = notices(collection)
    assert "probably on land" in str(notice["SUMMARY"])


def test_a_clock_that_was_ahead_does_not_silence_the_notice(web: Web, run_at: Any, collection: Any) -> None:
    web.fail(FORECAST_URL)
    assert run_at(1000) == 1
    assert run_at(1) == 1
    assert run_at(6) == 1
    assert notices(collection) == []
    assert run_at(7) == 1
    assert len(notices(collection)) == 1


def test_the_notice_goes_with_its_place(web: Web, config: str, run_at: Any, collection: Any) -> None:
    text = CONFIG.replace("places:\n", "watch: [cabin, home]\nplaces:\n  cabin: {position: [60.0, 5.0]}\n")
    Path(config).write_text(text)
    web.fail(MARINE_URL)
    assert run_at(1) == 1
    assert run_at(7) == 1
    assert sorted(str(n["LOCATION"]) for n in notices(collection)) == ["cabin", "home"]

    def others() -> set[str]:
        items = [*collection.events(), *collection.tasks()]
        return {i.uid for i in items if not str(i.component["SUMMARY"]).startswith("NOT CHECKED")}

    before = others()
    Path(config).write_text(text.replace("cabin", "hut"))
    assert run_at(8, "home", "--write") == 1  # says nothing about other places
    assert len(notices(collection)) == 2
    assert run_at(8) == 1
    assert [str(n["LOCATION"]) for n in notices(collection)] == ["home"]
    assert before <= others()


def test_an_outage_that_takes_the_calendar_along_is_remembered(
    web: Web, config: str, run_at: Any, collection: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    Path(config).write_text(CONFIG + "follow: {alerts: [calm]}\n")

    def unreachable(section: str | None = None) -> Any:
        raise ValueError("no route to cal.invalid")

    web.fail(FORECAST_URL)
    with monkeypatch.context() as m:
        m.setattr(cli, "open_calendars", unreachable)
        assert run_at(1) != 0
    assert run_at(7) == 1
    assert len(notices(collection)) == 1
