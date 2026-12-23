"""The weather-planner configuration file (YAML).

Calendar credentials are not kept here: ``config_section`` names a section of the
shared calendaring-config file.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import icalendar
import yaml

from .itinerary import DEFAULT_MIN_STAY, DEFAULT_SNAP_KM
from .places import Place, Sector, parse_place, parse_twilight
from .units import check_wind_unit, parse_amount, parse_duration, parse_speed

MAX_HORIZON = timedelta(days=16)  # what Open-Meteo forecasts
DEFAULT_HORIZON = timedelta(hours=48)
DEFAULT_WINDOW = timedelta(hours=3)

# Condition key -> parser of its threshold (to m/s, mm, cm, °C, J/kg, %, degrees, Kp)
CONDITIONS: dict[str, Callable[[Any], float]] = {
    "wind": parse_speed,
    "gust": parse_speed,
    "effective_gust": parse_speed,
    "rain": lambda v: parse_amount(v, "mm"),
    "temperature_below": lambda v: parse_amount(v, "°C"),
    "temperature_above": lambda v: parse_amount(v, "°C"),
    "cape": lambda v: parse_amount(v, "J/kg"),
    "waves": lambda v: parse_amount(v, "m"),
    "sunshine": lambda v: _sunshine_hours(v),
    "snow": lambda v: parse_amount(v, "cm"),
    "cloud_cover_below": lambda v: _within(parse_amount(v, "%"), 0, 100, "cloud_cover_below", "%"),
    "sun_below": lambda v: _within(parse_amount(v, "°"), -90, 90, "sun_below", "°"),
    "aurora": lambda v: _within(parse_amount(v, "Kp"), 0, 9, "aurora", " (Kp)"),
}
_SETTINGS = {"probability", "worst", "window", "horizon", "lead", "event", "task", "direction", "mean"}
# Conditions taken hour by hour from the forecast models, which `mean` may average over the window
HOURLY = ("wind", "gust", "effective_gust", "temperature_below", "temperature_above", "cape", "cloud_cover_below")
# Conditions `mean` may go with, though it does not average them
UNAVERAGED = ("aurora", "sun_below")
WIND_CONDITIONS = ("effective_gust", "gust", "wind")
# Conditions a direction applies to; an alert reports the direction of the first one it has
DIRECTIONAL = (*WIND_CONDITIONS, "waves")
# weather-planner's private X-properties all start with this.
OWN_PREFIX = "X-PYCAL-WEATHER-PLANNER"
# The name of the calendar notice about alerts that could not be checked; no alert may have it.
NOT_CHECKED = "not-checked"
# Properties weather-planner (or the calendar client or server) writes or relies on itself,
# and the component delimiters; the configuration may not set them.
MANAGED_PROPERTIES = {
    "BEGIN", "END", "UID", "DTSTAMP", "SEQUENCE", "CREATED", "LAST-MODIFIED", "SUMMARY", "DESCRIPTION", "LOCATION", "GEO", "CATEGORIES", "DTSTART", "DTEND",
    "DUE", "DURATION", "TRANSP", "STATUS", "COMPLETED", "PERCENT-COMPLETE", "RRULE", "RDATE", "EXDATE",
    "RECURRENCE-ID",
}  # fmt: skip
_TOP_LEVEL = {"config_section", "default_place", "watch", "places", "units", "horizon", "alerts", "follow", "twilight"}
DEFAULT_TWILIGHT = ["civil"]
_FOLLOW_KEYS = {"alerts", "snap", "min_stay"}


def _within(value: float, low: float, high: float, what: str, unit: str) -> float:
    if not low <= value <= high:
        raise ValueError(f"{what} must be between {low:g} and {high:g}{unit}")
    return value


def _sunshine_hours(value: Any) -> float:
    """Hours of sunshine, from a duration ('2h', '90m'; a bare number is hours)."""
    try:
        return parse_duration(value) / timedelta(hours=1)
    except ValueError as e:
        raise ValueError(f"sunshine: {e}") from None


def default_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "weather-planner" / "config.yaml"


@dataclass
class AlertRule:
    """When to warn, and how.

    All *conditions* must hold in a *window* for it to count; consecutive
    counting windows within *horizon* make one alert.
    """

    name: str
    conditions: dict[str, float]
    probability: float = 0.5  # share of ensemble members, for rain
    worst: int = 1  # use the N-th worst model
    window: timedelta = DEFAULT_WINDOW
    horizon: timedelta = DEFAULT_HORIZON
    lead: timedelta = timedelta(0)  # the task is due this long before the alert starts
    event: bool | str = True  # a string is the event's summary
    task: str | None = None  # the task's summary; None for no task
    # Other iCalendar properties to give new events and tasks, by upper-case name.
    event_properties: dict[str, Any] = field(default_factory=dict)
    task_properties: dict[str, Any] = field(default_factory=dict)
    direction: Sector | None = None  # only wind (and waves) from here count
    mean: bool = False  # the window's mean of the hourly conditions instead of its worst hour


def parse_alert(name: str, data: Any, horizon: timedelta = DEFAULT_HORIZON) -> AlertRule:
    _check_name("alert", name)
    if name == NOT_CHECKED:
        raise ValueError(f"alert {name}: the name is reserved")
    if not isinstance(data, dict):
        raise ValueError(f"alert {name}: must be a mapping of conditions and settings")
    unknown = set(data) - set(CONDITIONS) - _SETTINGS
    if unknown:
        raise ValueError(
            f"alert {name}: unknown key(s) {', '.join(sorted(map(str, unknown)))};"
            f" conditions are {', '.join(CONDITIONS)}, settings {', '.join(sorted(_SETTINGS))}"
        )
    try:
        conditions = {k: CONDITIONS[k](v) for k, v in data.items() if k in CONDITIONS}
    except ValueError as e:
        raise ValueError(f"alert {name}: {e}") from None
    if not conditions:
        raise ValueError(f"alert {name}: no condition given; use one or more of {', '.join(CONDITIONS)}")
    for amount in ("rain", "snow"):
        if conditions.get(amount, 0) < 0:
            raise ValueError(f"alert {name}: {amount} must not be negative")
    rule = AlertRule(name, conditions, horizon=horizon)
    if "probability" in data:
        if "rain" not in conditions:
            raise ValueError(f"alert {name}: probability only applies to rain")
        p = data["probability"]
        if isinstance(p, bool) or not isinstance(p, (int, float)):
            raise ValueError(f"alert {name}: probability must be a number above 0 and at most 1")
        rule.probability = float(p)
        if not 0 < rule.probability <= 1:
            raise ValueError(f"alert {name}: probability must be above 0 and at most 1")
    if "direction" in data:
        if not any(c in conditions for c in DIRECTIONAL):
            raise ValueError(f"alert {name}: direction only applies to {', '.join(DIRECTIONAL)}")
        try:
            rule.direction = Sector.parse(str(data["direction"]))
        except ValueError as e:
            raise ValueError(f"alert {name}: direction: {e}") from None
    if "mean" in data:
        if not isinstance(data["mean"], bool):
            raise ValueError(f"alert {name}: mean must be true or false")
        rule.mean = data["mean"]
        # the aurora and the sun's altitude are not per model, and a mean leaves them be
        if rule.mean and not (set(conditions) & set(HOURLY) and set(conditions) <= {*HOURLY, *UNAVERAGED}):
            raise ValueError(f"alert {name}: mean only applies to {', '.join(HOURLY)}")
    if "worst" in data:
        worst = data["worst"]
        if isinstance(worst, bool) or not isinstance(worst, int) or worst < 1:
            raise ValueError(f"alert {name}: worst must be a whole number, 1 or more")
        rule.worst = worst
    for key in ("window", "horizon", "lead"):
        if key in data:
            try:
                setattr(rule, key, parse_duration(data[key]))
            except ValueError as e:
                raise ValueError(f"alert {name}: {key}: {e}") from None
    if not timedelta(hours=1) <= rule.window <= timedelta(hours=24) or rule.window % timedelta(hours=1):
        raise ValueError(f"alert {name}: window must be whole hours, 1h-24h")
    if not timedelta(0) < rule.horizon <= MAX_HORIZON:
        raise ValueError(f"alert {name}: horizon must be above 0 and at most {MAX_HORIZON.days}d")
    event = data.get("event", True)
    if isinstance(event, dict):
        rule.event_properties = _properties(name, "event", icalendar.Event, event)
        event = event.get("summary", True)
        if event is False:
            raise ValueError(f"alert {name}: event: a summary of false would drop the event and its properties")
    if not isinstance(event, (str, bool)) or event == "":
        raise ValueError(f"alert {name}: event must be a summary text, true/false or a mapping of properties")
    task = data.get("task")
    if isinstance(task, dict):
        rule.task_properties = _properties(name, "task", icalendar.Todo, task)
        task = task.get("summary")
        if task is None:
            raise ValueError(f"alert {name}: task needs a summary")
    if task is not None and (not isinstance(task, str) or task == ""):
        raise ValueError(f"alert {name}: task must be a summary text or a mapping of properties with a summary")
    rule.event = event
    rule.task = task
    if not rule.event and rule.task is None:
        raise ValueError(f"alert {name}: neither an event nor a task; it would never show up")
    return rule


def _properties(name: str, what: str, kind: type[icalendar.Component], data: dict[Any, Any]) -> dict[str, Any]:
    """The iCalendar properties in *data* other than ``summary``, checked by giving them to a *kind* component."""
    properties = {}
    for key, value in data.items():
        prop = str(key).upper()
        if prop == "SUMMARY":
            continue
        if prop in MANAGED_PROPERTIES or prop.startswith(OWN_PREFIX):
            raise ValueError(f"alert {name}: {what}: {prop} is set by weather-planner itself")
        if isinstance(value, (list, dict, bool)) or value is None:  # YAML's yes/no would pass as 1/0
            raise ValueError(f"alert {name}: {what}: {prop} must be a single value, not a list or yes/no")
        if prop == "PRIORITY" and not (isinstance(value, int) and 0 <= value <= 9):
            raise ValueError(f"alert {name}: {what}: PRIORITY must be a whole number 0-9")
        try:
            kind().add(prop, value)
        except (ValueError, TypeError) as e:
            raise ValueError(f"alert {name}: {what}: {prop}: {e}") from None
        properties[prop] = value
    return properties


@dataclass
class Follow:
    """Alerts for wherever the calendar's itinerary puts the user (see the itinerary module)."""

    alerts: list[str]
    snap_km: float = DEFAULT_SNAP_KM
    min_stay: timedelta = DEFAULT_MIN_STAY


def parse_follow(data: Any, alerts: dict[str, AlertRule]) -> Follow:
    if not isinstance(data, dict):
        raise ValueError("follow must be a mapping")
    unknown = set(data) - _FOLLOW_KEYS
    if unknown:
        raise ValueError(f"follow: unknown key(s) {', '.join(sorted(map(str, unknown)))}")
    if "alerts" not in data:
        raise ValueError("follow: alerts is missing (the alerts for wherever the calendar puts you)")
    names = _names(data["alerts"], "follow: alerts")
    missing = [n for n in names if n not in alerts]
    if missing:
        raise ValueError(f"follow: alerts: no alert named {', '.join(map(repr, missing))}")
    follow = Follow(names)
    if "snap" in data:
        follow.snap_km = parse_amount(data["snap"], "km")
        if follow.snap_km < 0:
            raise ValueError("follow: snap must not be negative")
    if "min_stay" in data:
        follow.min_stay = parse_duration(data["min_stay"])
    return follow


@dataclass
class Config:
    places: dict[str, Place] = field(default_factory=dict)
    default_place: str | None = None
    config_section: str | None = None
    wind_unit: str = "m/s"
    alerts: dict[str, AlertRule] = field(default_factory=dict)
    watch: list[str] = field(default_factory=list)  # places checked when none is given
    place_alerts: dict[str, list[str]] = field(default_factory=dict)  # by place; a place without: all
    follow: Follow | None = None
    twilight: list[str] = field(default_factory=lambda: list(DEFAULT_TWILIGHT))  # in the sky, unless a place says

    def watched(self) -> list[str]:
        """The places to check when none is given: ``watch``, else the default place (unless following the calendar)."""
        if self.watch or self.follow:
            return list(self.watch)
        return [self.default_place] if self.default_place else []

    def rules_for(self, place: str) -> list[AlertRule]:
        """The alerts that apply to *place*: those it lists, or all of them."""
        names = self.place_alerts.get(place)
        if names is None:
            return list(self.alerts.values())
        return [self.alerts[n] for n in names]

    def resolve_place(self, spec: str) -> Place:
        """A configured place by name, or an ad-hoc one from 'LAT,LON'."""
        if spec in self.places:
            return self.places[spec]
        try:
            lat, lon = (float(x) for x in spec.split(","))
        except ValueError:
            raise KeyError(f"no place named {spec!r} in the configuration") from None
        return parse_place(spec, {"position": [lat, lon]})  # range-checked there


def _check_name(what: str, name: Any) -> None:
    # Names go into the UIDs of calendar items, which some servers use as file names.
    if not isinstance(name, str) or not name or "/" in name:
        raise ValueError(f"{what} name {name!r} must be a non-empty text without '/'")


def _mapping(raw: dict[str, Any], key: str) -> dict[Any, Any]:
    value = raw.get(key) or {}
    if not isinstance(value, dict):
        raise ValueError(f"{key} must be a mapping")
    return value


def load_config(path: str | Path | None = None) -> Config:
    path = Path(path) if path else default_path()
    if not path.exists():
        return Config()
    raw: Any = yaml.safe_load(path.read_text()) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: must be a mapping of settings")
    unknown = set(raw) - _TOP_LEVEL
    if unknown:
        raise ValueError(f"{path}: unknown key(s) {', '.join(sorted(map(str, unknown)))}")
    places_raw = _mapping(raw, "places")
    for name in places_raw:
        _check_name("place", name)
    places = {
        name: parse_place(name, {k: v for k, v in (data or {}).items() if k != "alerts"})
        for name, data in places_raw.items()
    }
    default = raw.get("default_place")
    if default is not None and default not in places:
        raise ValueError(f"default_place {default!r} is not among the configured places")
    wind_unit = check_wind_unit(_mapping(raw, "units").get("wind", "m/s"))
    horizon = parse_duration(raw["horizon"]) if "horizon" in raw else DEFAULT_HORIZON
    alerts = {name: parse_alert(name, data, horizon) for name, data in _mapping(raw, "alerts").items()}
    place_alerts: dict[str, list[str]] = {}
    for name, data in places_raw.items():
        if "alerts" not in (data or {}):
            continue
        names = _names(data["alerts"], f"place {name}: alerts")
        missing = [n for n in names if n not in alerts]
        if missing:
            raise ValueError(f"place {name}: alerts: no alert named {', '.join(map(repr, missing))}")
        place_alerts[name] = names
    watch = _names(raw.get("watch") or [], "watch")
    missing = [n for n in watch if n not in places]
    if missing:
        raise ValueError(f"watch: no place named {', '.join(map(repr, missing))}")
    return Config(
        places=places,
        default_place=default,
        config_section=raw.get("config_section"),
        wind_unit=wind_unit,
        alerts=alerts,
        watch=watch,
        place_alerts=place_alerts,
        follow=parse_follow(raw["follow"], alerts) if raw.get("follow") is not None else None,
        twilight=parse_twilight(raw["twilight"]) if "twilight" in raw else list(DEFAULT_TWILIGHT),
    )


def _names(value: Any, what: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError(f"{what}: must be a list of names")
    twice = sorted({v for v in value if value.count(v) > 1})
    if twice:
        raise ValueError(f"{what}: {', '.join(map(repr, twice))} given twice")
    return value
