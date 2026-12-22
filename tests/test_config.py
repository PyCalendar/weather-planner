from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from weather_planner.config import load_config


def test_load_config(tmp_path: Path) -> None:
    f = tmp_path / "config.yaml"
    f.write_text(
        """
config_section: weather
default_place: home
places:
  home:
    position: [60.39, 5.32]
    shelter: {N: 0.5}
"""
    )
    cfg = load_config(f)
    assert cfg.config_section == "weather"
    assert cfg.default_place == "home"
    assert cfg.places["home"].shelter_at(0) == 0.5


def test_unknown_default_place(tmp_path: Path) -> None:
    f = tmp_path / "config.yaml"
    f.write_text("default_place: nowhere\nplaces: {}\n")
    with pytest.raises(ValueError, match="nowhere"):
        load_config(f)


def test_missing_file_gives_empty_config(tmp_path: Path) -> None:
    cfg = load_config(tmp_path / "absent.yaml")
    assert cfg.places == {}


def test_resolve_place_by_name_or_coordinates(tmp_path: Path) -> None:
    f = tmp_path / "c.yaml"
    f.write_text("places:\n  home:\n    position: [1, 2]\n")
    cfg = load_config(f)
    assert cfg.resolve_place("home").position == (1.0, 2.0)
    assert cfg.resolve_place("3.5,4.25").position == (3.5, 4.25)
    with pytest.raises(KeyError):
        cfg.resolve_place("elsewhere")


ALERTS = """
default_place: home
places:
  home:
    position: [60.39, 5.32]
units: {wind: kn}
horizon: 48h
alerts:
  strong-wind:
    effective_gust: 25 kn
    task: prepare for strong winds
    lead: 6h
    worst: 2
  rain:
    rain: 1 mm
    probability: 0.6
    window: 6h
    task: close hatches
    event: false
  frost:
    temperature_below: -2
    horizon: 4d
    event: frost tonight
"""


def test_load_alerts(tmp_path: Path) -> None:
    f = tmp_path / "c.yaml"
    f.write_text(ALERTS)
    cfg = load_config(f)
    assert cfg.wind_unit == "kn"
    wind, rain, frost = (cfg.alerts[n] for n in ("strong-wind", "rain", "frost"))
    assert wind.conditions == {"effective_gust": pytest.approx(25 * 0.514444, abs=1e-3)}
    assert wind.task == "prepare for strong winds"
    assert wind.lead == timedelta(hours=6)
    assert wind.worst == 2
    assert wind.horizon == timedelta(hours=48)
    assert wind.window == timedelta(hours=3)
    assert wind.event is True
    assert rain.conditions == {"rain": 1.0}
    assert rain.probability == 0.6
    assert rain.window == timedelta(hours=6)
    assert rain.event is False
    assert frost.conditions == {"temperature_below": -2.0}
    assert frost.horizon == timedelta(days=4)
    assert frost.event == "frost tonight"
    assert frost.task is None
    assert frost.lead == timedelta(0)


def test_defaults_without_alerts(tmp_path: Path) -> None:
    f = tmp_path / "c.yaml"
    f.write_text("places: {}\n")
    cfg = load_config(f)
    assert cfg.alerts == {}
    assert cfg.wind_unit == "m/s"


@pytest.mark.parametrize(
    ("alert", "message"),
    [
        ("{gust: 20, colour: red}", "colour"),
        ("{task: do something}", "condition"),
        ("{gust: 20, event: false}", "neither"),
        ("{gust: 20, worst: 0}", "worst"),
        ("{gust: 20, window: 25h}", "window"),
        ("{gust: 20, horizon: 17d}", "horizon"),
        ("{gust: 20, probability: 0.5}", "probability"),
        ("{rain: 1, probability: 1.5}", "probability"),
        ("{rain: -1}", "rain"),
        ("{gust: 20 mph}", "speed"),
        ("{gust: 20, task: [a, b]}", "task"),
        ("[gust]", "mapping"),
        ("{rain: 1, direction: 135-225}", "direction"),
        ("{wind: 5, direction: south}", "sector"),
        ("{gust: 20, task: {priority: 3}}", "summary"),
        ("{gust: 20, task: {summary: x, due: 2026-11-17}}", "DUE"),
        ("{gust: 20, event: {categories: x}}", "CATEGORIES"),
        ("{gust: 20, task: {summary: x, x-pycal-weather-planner-due: y}}", "X-PYCAL-WEATHER-PLANNER-DUE"),
        ("{gust: 20, task: {summary: x, priority: [1, 2]}}", "PRIORITY"),
        ("{gust: 20, task: {summary: x, priority: high}}", "PRIORITY"),
        ("{gust: 20, task: {summary: x, end: y}}", "END"),
        ("{gust: 20, task: {summary: x, begin: y}}", "BEGIN"),
        ("{gust: 20, task: {summary: x, sequence: 2}}", "SEQUENCE"),
        ("{gust: 20, task: {summary: x, last-modified: 2026-01-01}}", "LAST-MODIFIED"),
        ("{gust: 20, task: {summary: x, created: 2026-01-01}}", "CREATED"),
        ("{gust: 20, task: {summary: x, priority: yes}}", "PRIORITY"),
        ("{gust: 20, task: {summary: x, priority: 10}}", "PRIORITY"),
        ("{gust: 20, task: x, event: {summary: false, class: PRIVATE}}", "event"),
        ("{gust: 20, mean: 1}", "mean"),
        ("{rain: 1, mean: true}", "mean"),
        ("{sunshine: 2h, mean: true}", "mean"),
        ("{sunshine: -1h}", "sunshine"),
        ("{snow: 1 mm}", "cm"),
        ("{snow: -1}", "snow"),
        ("{cloud_cover_below: 120}", "cloud_cover_below"),
        ("{sun_below: -100}", "sun_below"),
        ("{aurora: 10}", "aurora"),
        ("{aurora: 2, sun_below: -12, mean: true}", "mean"),
        ("{snow: 1, mean: true}", "mean"),
    ],
)
def test_bad_alert_rejected(tmp_path: Path, alert: str, message: str) -> None:
    f = tmp_path / "c.yaml"
    f.write_text(f"alerts:\n  a: {alert}\n")
    with pytest.raises(ValueError, match=message):
        load_config(f)


def test_bad_wind_unit_rejected(tmp_path: Path) -> None:
    f = tmp_path / "c.yaml"
    f.write_text("units: {wind: mph}\n")
    with pytest.raises(ValueError, match="mph"):
        load_config(f)


def test_unknown_top_level_key_rejected(tmp_path: Path) -> None:
    f = tmp_path / "c.yaml"
    f.write_text("alert: {}\n")
    with pytest.raises(ValueError, match="alert"):
        load_config(f)


def test_direction_limits_wind_alerts_to_a_sector(tmp_path: Path) -> None:
    f = tmp_path / "c.yaml"
    f.write_text("alerts:\n  southerly: {wind: 5 kn, direction: 135-225}\n")
    rule = load_config(f).alerts["southerly"]
    assert rule.direction is not None
    assert rule.direction.contains(180)
    assert not rule.direction.contains(90)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("units: kn\n", "units"),
        ("places: [a, b]\n", "places"),
        ("- a\n", "mapping"),
        ("places:\n  a/b: {position: [1, 2]}\n", "/"),
        ("alerts:\n  a/b: {gust: 20}\n", "/"),
        ("alerts:\n  a: {gust: 20, task: true}\n", "task"),
        ("alerts:\n  a: {gust: 20, event: '', task: x}\n", "event"),
        ("alerts:\n  a: {rain: 1, probability: true}\n", "probability"),
        ("alerts:\n  a: {rain: 1, probability: abc}\n", "probability"),
    ],
)
def test_malformed_config_rejected(tmp_path: Path, text: str, message: str) -> None:
    f = tmp_path / "c.yaml"
    f.write_text(text)
    with pytest.raises(ValueError, match=message):
        load_config(f)


def test_task_and_event_may_set_other_properties(tmp_path: Path) -> None:
    f = tmp_path / "c.yaml"
    f.write_text(
        "alerts:\n"
        "  a: {gust: 20, task: {summary: secure the deck, priority: 3}, event: {class: PRIVATE}}\n"
        "  b: {gust: 20, task: secure the deck, event: {summary: windy, priority: 5}}\n"
    )
    a, b = load_config(f).alerts.values()
    assert (a.task, a.task_properties) == ("secure the deck", {"PRIORITY": 3})
    assert (a.event, a.event_properties) == (True, {"CLASS": "PRIVATE"})
    assert (b.task, b.task_properties) == ("secure the deck", {})
    assert (b.event, b.event_properties) == ("windy", {"PRIORITY": 5})


def test_mean_and_sunshine(tmp_path: Path) -> None:
    f = tmp_path / "c.yaml"
    f.write_text("alerts:\n  frost: {temperature_below: -3, window: 24h, mean: true}\n  sun: {sunshine: 90m}\n")
    cfg = load_config(f)
    assert cfg.alerts["frost"].mean is True
    assert cfg.alerts["sun"].mean is False
    assert cfg.alerts["sun"].conditions == {"sunshine": 1.5}


PLACES = """
default_place: home
watch: [boat, home]
places:
  home: {position: [59.9, 10.8], alerts: [rain]}
  boat: {position: [43.2, 27.9], alerts: [frost, rain]}
  old: {position: [43.1, 27.9], alerts: []}
  any: {position: [1, 2]}
alerts:
  rain: {rain: 1}
  frost: {temperature_below: -3}
"""


def test_alerts_per_place(tmp_path: Path) -> None:
    f = tmp_path / "c.yaml"
    f.write_text(PLACES)
    cfg = load_config(f)
    assert cfg.watched() == ["boat", "home"]
    assert [r.name for r in cfg.rules_for("home")] == ["rain"]
    assert [r.name for r in cfg.rules_for("boat")] == ["frost", "rain"]
    assert cfg.rules_for("old") == []
    assert [r.name for r in cfg.rules_for("any")] == ["rain", "frost"]  # no list: all of them
    assert [r.name for r in cfg.rules_for("1,2")] == ["rain", "frost"]  # ad hoc coordinates too


def test_watch_defaults_to_the_default_place(tmp_path: Path) -> None:
    f = tmp_path / "c.yaml"
    f.write_text("default_place: home\nplaces:\n  home: {position: [1, 2]}\n")
    assert load_config(f).watched() == ["home"]
    f.write_text("places:\n  home: {position: [1, 2]}\n")
    assert load_config(f).watched() == []


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("places:\n  a: {position: [1, 2], alerts: [nope]}\n", "nope"),
        ("places:\n  a: {position: [1, 2], alerts: rain}\n", "list"),
        ("watch: [nowhere]\nplaces:\n  a: {position: [1, 2]}\n", "nowhere"),
        ("watch: a\nplaces:\n  a: {position: [1, 2]}\n", "list"),
        ("watch: [a, a]\nplaces:\n  a: {position: [1, 2]}\n", "twice"),
        ("places:\n  a: {position: [1, 2], alerts: [r, r]}\nalerts:\n  r: {rain: 1}\n", "twice"),
        ("places:\n  a: {position: [1, 2], alert: [r]}\nalerts:\n  r: {rain: 1}\n", "alert"),
    ],
)
def test_bad_place_alerts_rejected(tmp_path: Path, text: str, message: str) -> None:
    f = tmp_path / "c.yaml"
    f.write_text(text)
    with pytest.raises(ValueError, match=message):
        load_config(f)


def test_mean_goes_with_aurora_and_darkness(tmp_path: Path) -> None:
    f = tmp_path / "c.yaml"
    f.write_text("alerts:\n  a: {aurora: 2, sun_below: -12, cloud_cover_below: 30, mean: true}\n")
    rule = load_config(f).alerts["a"]
    assert rule.mean is True
    assert rule.conditions == {"aurora": 2, "sun_below": -12, "cloud_cover_below": 30}


def test_follow(tmp_path: Path) -> None:
    f = tmp_path / "c.yaml"
    f.write_text("alerts:\n  rain: {rain: 1}\nfollow: {alerts: [rain], snap: 10 km, min_stay: 2h}\n")
    follow = load_config(f).follow
    assert follow is not None
    assert (follow.alerts, follow.snap_km, follow.min_stay) == (["rain"], 10, timedelta(hours=2))
    f.write_text("alerts:\n  rain: {rain: 1}\nfollow: {alerts: [rain]}\n")
    follow = load_config(f).follow
    assert follow is not None
    assert (follow.snap_km, follow.min_stay) == (25, timedelta(hours=3))
    assert load_config(tmp_path / "none.yaml").follow is None


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("follow: {alerts: [nope]}", "nope"),
        ("follow: {alerts: rain}", "list"),
        ("follow: {snap: 10}", "alerts"),
        ("follow: {alerts: [], colour: red}", "colour"),
        ("follow: [rain]", "mapping"),
    ],
)
def test_bad_follow_rejected(tmp_path: Path, text: str, message: str) -> None:
    f = tmp_path / "c.yaml"
    f.write_text(f"alerts:\n  rain: {{rain: 1}}\n{text}\n")
    with pytest.raises(ValueError, match=message):
        load_config(f)


def test_twilight(tmp_path: Path) -> None:
    f = tmp_path / "c.yaml"
    f.write_text("places:\n  a: {position: [1, 2]}\n  b: {position: [1, 2], twilight: [civil, nautical]}\n")
    cfg = load_config(f)
    assert cfg.twilight == ["civil"]  # the default
    assert cfg.places["a"].twilight is None
    assert cfg.places["b"].twilight == ["civil", "nautical"]
    f.write_text("twilight: []\n")
    assert load_config(f).twilight == []


@pytest.mark.parametrize(
    "text",
    ["twilight: [civilian]", "twilight: civil", "places:\n  a: {position: [1, 2], twilight: [dusk]}"],
)
def test_bad_twilight_rejected(tmp_path: Path, text: str) -> None:
    f = tmp_path / "c.yaml"
    f.write_text(text + "\n")
    with pytest.raises(ValueError, match="twilight"):
        load_config(f)
