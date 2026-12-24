"""``alerts`` when the ensemble or marine forecast cannot be had, but the main one can."""

from __future__ import annotations

import json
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
    assert out["not_checked"] == [{"name": n, "missing": [source]} for n in skipped]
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
