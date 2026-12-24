"""Alerts: find where the forecast meets an alert rule's conditions.

Models disagree, so each condition looks at the ``worst``-th worst model
(1 = the worst one, 2 = ignore the single most pessimistic model, ...).
Rain comes from the ensemble instead, as a probability, and waves from the
marine forecast, which has a single model.  The aurora comes from NOAA's Kp
forecast, and the sun's altitude is computed.

A forecast may lack data, for some hours or altogether.  That is not the
same as good weather: where the hours known do not settle whether a rule
holds, it is :class:`Unchecked`.

Nothing here touches a calendar; an :class:`Alert` says what the calendar
should get.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from .config import DIRECTIONAL, NOT_CHECKED, WIND_CONDITIONS, AlertRule
from .openmeteo import MAX_DAYS, PRECEDING_HOUR, Ensemble, Forecast, Marine, value_at, window_indices
from .places import Place, Sector, compass_name
from .probability import probability_exceeds
from .sky import sun_altitude
from .swpc import PERIOD, KpForecast
from .units import format_speed

# Condition -> (forecast variable, whether higher is worse)
SERIES = {
    "wind": ("wind_speed_10m", True),
    "gust": ("wind_gusts_10m", True),
    "effective_gust": ("wind_gusts_10m", True),
    "temperature_below": ("temperature_2m", False),
    "temperature_above": ("temperature_2m", True),
    "cape": ("cape", True),
    "sunshine": ("sunshine_duration", True),
    "snow": ("snowfall", True),
    "cloud_cover_below": ("cloud_cover", False),
}
# Condition -> the forecast it needs besides the main one
EXTRA_FORECASTS = {"rain": "ensemble", "waves": "marine", "aurora": "Kp"}
MAIN = "main"
# How far ahead each forecast can be counted on to reach, from any time of the
# day.  One that ends later than this is complete, and a rule with a longer
# horizon is not told every day that there is no more.
REACH = {
    MAIN: timedelta(days=15),
    "ensemble": timedelta(days=14),
    "marine": timedelta(days=8),
    "Kp": timedelta(hours=36),  # it has three days, but may be a day old, and the first is partly over
}
# Condition -> what to call its data
DATA = {
    "wind": "wind",
    "gust": "gust",
    "effective_gust": "gust",
    "temperature_below": "temperature",
    "temperature_above": "temperature",
    "cape": "CAPE",
    "sunshine": "sunshine",
    "snow": "snow",
    "cloud_cover_below": "cloud cover",
    "rain": "rain",
    "waves": "wave",
    "aurora": "Kp",
}
# Summed over the window, the n-th worst model hour by hour
SUMMED = ("sunshine", "snow")
# How often the sun's altitude is looked at within a window
SUN_STEP = timedelta(minutes=10)
HOUR = timedelta(hours=1)
DIRECTION = "wind_direction_10m"

Spans = list[tuple[datetime, datetime]]


def _hour(t: datetime) -> datetime:
    return t.replace(minute=0, second=0, microsecond=0)


def _nth(items: Sequence[Any], n: int) -> Any:
    """The *n*-th item, or the last one when there are fewer than *n*."""
    return items[min(n, len(items)) - 1]


def nth_worst(values: Iterable[float | None], n: int, highest: bool = True) -> float | None:
    """The *n*-th worst value; with fewer than *n* values, the least bad one."""
    present = sorted((v for v in values if v is not None), reverse=highest)
    return _nth(present, n) if present else None


def hourly(
    place: Place, fc: Forecast, condition: str, i: int, n: int, sector: Sector | None = None
) -> tuple[float | None, float | None]:
    """The *n*-th worst model's value for *condition* at index *i*, and its wind direction.

    The effective gust combines the *n*-th worst gust with the *n*-th least
    sheltered direction, even when they come from different models: the
    models disagree on both, and either can make the place uncomfortable.

    With a *sector*, a model whose wind comes from outside it counts as
    calm for a wind condition: it still counts towards *n*, so ``worst: 2``
    still ignores a lone model that has the wind from the sector.  One that
    does not give the direction counts as having no value.
    """
    variable, highest = SERIES[condition]
    models = list(fc.models.values())
    pairs = [(value_at(m.get(variable), i), value_at(m.get(DIRECTION), i)) for m in models]
    if sector is not None and condition in WIND_CONDITIONS:
        pairs = [(None if d is None else v if sector.contains(d) else 0.0, d) for v, d in pairs]
    if condition == "effective_gust":
        gust = nth_worst((v for v, _ in pairs), n)
        given = [d for _, d in pairs if d is not None]
        if gust is None or not given:
            return None, None
        directions = sorted((d for d in given if sector is None or sector.contains(d)), key=place.shelter_at)
        if not directions:
            return 0.0, None
        direction: float = _nth(directions, n)
        return place.effective_wind(gust, direction), direction
    present = sorted(((v, d) for v, d in pairs if v is not None), key=lambda p: p[0], reverse=highest)
    if not present:
        return None, None
    value, direction_ = _nth(present, n)
    return value, direction_


@dataclass
class Alert:
    rule: AlertRule
    start: datetime
    end: datetime
    values: dict[str, float]  # per condition, the worst over the alert (rain: the highest probability)
    direction: float | None = None
    wind_unit: str = "m/s"
    note: str | None = None  # the description, instead of one made from the values

    @property
    def name(self) -> str:
        return self.rule.name

    @property
    def summary(self) -> str | None:
        """The event's summary, or None for no event."""
        if isinstance(self.rule.event, str):
            return self.rule.event
        return self.describe(self.wind_unit) if self.rule.event else None

    @property
    def task(self) -> str | None:
        return self.rule.task

    @property
    def task_due(self) -> datetime | None:
        return self.start - self.rule.lead if self.rule.task is not None else None

    def describe(self, wind_unit: str = "m/s") -> str:
        if self.note is not None:
            return self.note
        source = _source(self.values)
        parts = []
        for condition, value in self.values.items():
            if condition in WIND_CONDITIONS:
                what = "wind" if condition == "wind" else "gusts"
                text = f"{what} {'averaging' if self.rule.mean else 'to'} {format_speed(value, wind_unit)}"
                if condition == source and self.direction is not None:
                    text += f" from {compass_name(self.direction)}"
                if condition == "effective_gust":
                    text += " (after shelter)"
            elif condition == "rain":
                hours = self.rule.window // timedelta(hours=1)
                text = f"rain over {self.rule.conditions['rain']:g} mm per {hours}h, {value:.0%} likely"
            elif condition == "waves":
                text = f"waves to {value:.1f} m"
                if condition == source and self.direction is not None:
                    text += f" from {compass_name(self.direction)}"
            elif condition in ("temperature_below", "temperature_above") and self.rule.mean:
                text = f"averaging {value:.0f} °C"
            elif condition == "temperature_below":
                text = f"down to {value:.0f} °C"
            elif condition == "temperature_above":
                text = f"up to {value:.0f} °C"
            elif condition == "sunshine":
                hours = self.rule.window // timedelta(hours=1)
                text = f"{value:.1f} h of sunshine per {hours}h"
            elif condition == "snow":
                hours = self.rule.window // timedelta(hours=1)
                text = f"{value:.1f} cm of snow per {hours}h"
            elif condition == "cloud_cover_below":
                text = f"cloud cover {value:.0f}%"
            elif condition == "sun_below":
                text = f"the sun below {self.rule.conditions['sun_below']:g}°"
            elif condition == "aurora":
                text = f"aurora at Kp {value:.1f}"
            else:
                text = f"CAPE to {value:.0f} J/kg"
            parts.append(text)
        text = ", ".join(parts)
        if text.lower().startswith(f"{self.name.lower()} "):
            return text  # "gusts: gusts to ..." says it twice
        return f"{self.name}: {text}"

    def to_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "values": self.values,
            "direction": self.direction,
            "summary": self.summary,
            "task": self.task,
            "task_due": self.task_due.isoformat() if self.task_due else None,
        }


@dataclass
class Unchecked:
    """A rule that could not be evaluated in some windows, which says nothing about the weather there."""

    rule: AlertRule
    missing: list[str]  # the forecasts that could not be had, or lack data
    cause: str
    spans: Spans  # where it was not evaluated
    beyond: Spans = field(default_factory=list)  # likewise, but only since no forecast reaches that far
    advice: str | None = None  # what the user may do about it

    def to_json(self) -> dict[str, Any]:
        return {
            "name": self.rule.name,
            "missing": self.missing,
            "reason": self.cause,
            "spans": [{"start": s.isoformat(), "end": e.isoformat()} for s, e in self.spans],
        }


def without_forecast(rule: AlertRule, now: datetime, since: datetime) -> Unchecked:
    """*rule* at a place where the main forecast has failed, or lacked data, *since* then."""
    return Unchecked(
        rule, [MAIN], f"no complete forecast since {since:%a %d %H:%M} UTC", [(_hour(now), _end(rule, now))]
    )


def unchecked_summary(unchecked: Sequence[Unchecked]) -> str:
    """One line naming the rules that were not evaluated, and why."""
    by_cause: dict[str, list[str]] = {}
    for u in unchecked:
        by_cause.setdefault(u.cause, []).append(u.rule.name)
    return "NOT CHECKED: " + "; ".join(f"{', '.join(names)} ({cause})" for cause, names in by_cause.items())


def unchecked_times(unchecked: Sequence[Unchecked], now: datetime) -> list[str]:
    """For each rule evaluated in part, a line saying where it was not.

    A span reaching the present or the horizon is left open there, since
    those move with the clock and the text should not.
    """
    hour = _hour(now)
    lines = []
    for u in unchecked:
        parts = []
        for start, end in u.spans:
            to_horizon = end >= _end(u.rule, now)
            if start <= hour and to_horizon:
                continue
            if start <= hour:
                parts.append(f"until {end:%a %d %H:%M} UTC")
            elif to_horizon:
                parts.append(f"from {start:%a %d %H:%M} UTC on")
            else:
                parts.append(f"{start:%a %d %H:%M} - {end:%a %d %H:%M} UTC")
        if parts:
            lines.append(f"{u.rule.name}: {', '.join(parts)}")
    return lines


def unchecked_notice(unchecked: Sequence[Unchecked], now: datetime) -> Alert:
    """The rules that were not evaluated, as an event for the calendar.

    One reaching the horizon lasts through that day, so that it is not
    rewritten every hour while the data stays away.
    """
    ends = []
    for u in unchecked:
        for _, end in u.spans:
            midnight = end.replace(hour=0)
            if end >= _end(u.rule, now) and end != midnight:
                end = midnight + timedelta(days=1)
            ends.append(end)
    start = max(_hour(now), min(s for u in unchecked for s, _ in u.spans))
    note = "\n".join(
        [
            unchecked_summary(unchecked),
            *unchecked_times(unchecked, now),
            "These alerts could not be evaluated: that there is none does not mean there is no danger. "
            "Any already in the calendar come from an earlier forecast.",
            *dict.fromkeys(u.advice for u in unchecked if u.advice is not None),
        ]
    )
    rule = AlertRule(NOT_CHECKED, {}, event=unchecked_summary(unchecked))
    return Alert(rule, start, max(ends), {}, note=note)


def _source(conditions: Iterable[str]) -> str | None:
    """The condition whose direction an alert reports."""
    present = set(conditions)
    return next((c for c in DIRECTIONAL if c in present), None)


def _worse(condition: str, a: float, b: float) -> bool:
    """Whether *a* is worse than *b*."""
    if condition in ("rain", "waves", "aurora"):
        return a > b
    if condition == "sun_below":
        return a < b
    return a > b if SERIES[condition][1] else a < b


@dataclass
class _Sources:
    """The forecasts to look in; None for one that could not be had."""

    fc: Forecast
    ens: Ensemble | None
    marine: Marine | None
    kp: KpForecast | None

    def failed(self, condition: str) -> bool:
        got = {"rain": self.ens, "waves": self.marine, "aurora": self.kp}
        return condition in got and got[condition] is None

    def known(self, rule: AlertRule, condition: str, place: Place) -> set[datetime]:
        """The hours (by their start) with data enough to judge *condition* by."""
        if self.failed(condition):
            return set()
        if condition == "aurora":
            assert self.kp is not None
            return {t + k * HOUR for t, _ in self.kp.periods for k in range(PERIOD // HOUR)}
        if condition == "rain":
            assert self.ens is not None
            members = self.ens.members.get("precipitation", [])
            return {t - HOUR for i, t in enumerate(self.ens.times) if any(value_at(m, i) is not None for m in members)}
        if condition == "waves":
            assert self.marine is not None
            heights, directions = self.marine.values.get("wave_height"), self.marine.values.get("wave_direction")
            hours = set()
            for i, t in enumerate(self.marine.times):
                h, d = value_at(heights, i), value_at(directions, i)
                # without its direction, a high wave may or may not count
                if h is not None and (rule.direction is None or d is not None or h < rule.conditions[condition]):
                    hours.add(t)
            return hours
        shift = HOUR if SERIES[condition][0] in PRECEDING_HOUR else timedelta(0)
        return {
            t - shift
            for i, t in enumerate(self.fc.times)
            if hourly(place, self.fc, condition, i, rule.worst, rule.direction)[0] is not None
        }


# What a condition comes to in a window: whether it holds, or None when the data
# there is does not tell; and if it does, its value and the wind's (or waves') direction.
_Outcome = tuple[bool | None, float, float | None]
_NOT_MET: _Outcome = (False, 0.0, None)
_UNKNOWN: _Outcome = (None, 0.0, None)


def _judge(
    rule: AlertRule, condition: str, place: Place, sources: _Sources, t0: datetime, t1: datetime, complete: bool
) -> _Outcome:
    """Whether *condition* holds in [t0, t1); *complete* tells if every hour still to come there has data.

    What is known may settle it: one bad hour is enough whatever the others are.
    """
    threshold = rule.conditions[condition]
    otherwise = _NOT_MET if complete else _UNKNOWN
    if condition == "sun_below":
        steps = (t1 - t0) // SUN_STEP
        highest_sun = max(sun_altitude(place.position, t0 + k * SUN_STEP) for k in range(steps + 1))
        return (True, highest_sun, None) if highest_sun <= threshold else _NOT_MET
    if sources.failed(condition):
        return _UNKNOWN
    if condition == "rain":
        assert sources.ens is not None
        p = probability_exceeds(sources.ens, "precipitation", threshold, t0, t1)
        return (True, p, None) if p is not None and p >= rule.probability else otherwise
    if condition == "aurora":
        assert sources.kp is not None
        level = sources.kp.max_in(t0, t1)
        return (True, level, None) if level is not None and level >= threshold else otherwise
    if condition == "waves":
        assert sources.marine is not None
        return _judge_waves(rule, sources.marine, t0, t1, otherwise)

    fc = sources.fc
    variable, highest = SERIES[condition]
    stamps = window_indices(fc.times, t0, t1, variable)
    hours = [hourly(place, fc, condition, i, rule.worst, rule.direction) for i in stamps]
    present = [(v, d) for v, d in hours if v is not None]
    if rule.mean or condition in SUMMED:
        # A sum or mean of part of a window misleads.  One cut short by the horizon is
        # whole on a later run; one that lacks data is unknown.
        if t1 - t0 < rule.window:
            return _NOT_MET
        whole = len(present) == rule.window // HOUR
        total = sum(v for v, _ in present)
        if condition in SUMMED:
            value = total / 3600 if condition == "sunshine" else total  # seconds, or cm, per hour
            # what is missing can only add to it
            return (True, value, None) if value >= threshold and present else otherwise
        if not whole:
            return otherwise
        value, direction = total / len(present), None  # no one hour's direction stands for the window
    elif present:
        value, direction = (max if highest else min)(present, key=lambda p: p[0])
    else:
        return otherwise
    met = value >= threshold if highest else value <= threshold
    if met:
        return True, value, direction
    return _NOT_MET if rule.mean else otherwise


def _judge_waves(rule: AlertRule, marine: Marine, t0: datetime, t1: datetime, otherwise: _Outcome) -> _Outcome:
    """The highest wave in [t0, t1) and its direction; waves from outside ``direction`` count as none."""
    threshold = rule.conditions["waves"]
    heights, directions = marine.values.get("wave_height"), marine.values.get("wave_direction")
    hours: list[tuple[float, float | None]] = []
    for i in window_indices(marine.times, t0, t1, "wave_height"):
        h, d = value_at(heights, i), value_at(directions, i)
        if h is None:
            continue
        if rule.direction is not None and (d is None or not rule.direction.contains(d)):
            h, d = 0.0, None
        hours.append((h, d))
    height, direction = max(hours, key=lambda p: p[0], default=(0.0, None))
    return (True, height, direction) if hours and height >= threshold else otherwise


def _end(rule: AlertRule, now: datetime) -> datetime:
    """The end of *rule*'s horizon, or of the days a forecast can be asked for."""
    hour = _hour(now)
    return min(hour + rule.horizon, hour.replace(hour=0) + timedelta(days=MAX_DAYS))


def _windows(rule: AlertRule, now: datetime) -> Iterator[tuple[datetime, datetime]]:
    """The windows *rule* is evaluated in: see :func:`check`."""
    hour = _hour(now)
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    t0 = hour - (hour - epoch) % rule.window
    end = _end(rule, now)
    while t0 < end:
        t1 = min(t0 + rule.window, end)
        yield t0, t1
        t0 = t1


def _add_span(spans: Spans, start: datetime, end: datetime) -> None:
    """Add a span later than those in *spans*, joining it to the last one if they touch."""
    if spans and spans[-1][1] == start:
        spans[-1] = (spans[-1][0], end)
    else:
        spans.append((start, end))


def _any_waves(marine: Marine) -> bool:
    return any(h is not None for h in marine.values.get("wave_height", []))


def _unchecked(
    rule: AlertRule, sources: _Sources, conditions: Sequence[str], whole: bool, spans: Spans, beyond: Spans
) -> Unchecked:
    """*rule*, left open by *conditions* in *spans*; *whole* when that is everywhere."""
    causes = []
    advice = None
    for c in conditions:
        if sources.failed(c):
            cause = f"no {EXTRA_FORECASTS[c]} forecast"
        elif c == "waves" and sources.marine is not None and not _any_waves(sources.marine):
            # The marine model's grid is coarse: a point near the shore may sit in a land cell.
            lat, lon = sources.marine.grid_point
            cause = f"no wave data at {lat:.3f},{lon:.3f}, probably on land"
            advice = (
                "The marine model's grid is coarse, and its point for this place has no waves. "
                "Unless this passes, move the place's forecast_point further out to sea."
            )
        else:
            cause = f"no {DATA[c]} data" if whole else f"{DATA[c]} data missing for some hours"
        causes.append(cause)
    missing = [EXTRA_FORECASTS.get(c, MAIN) for c in conditions]
    return Unchecked(rule, list(dict.fromkeys(missing)), ", ".join(dict.fromkeys(causes)), spans, beyond, advice)


def check(
    rule: AlertRule,
    place: Place,
    fc: Forecast,
    ens: Ensemble | None,
    now: datetime,
    wind_unit: str = "m/s",
    marine: Marine | None = None,
    kp: KpForecast | None = None,
) -> tuple[list[Alert], Unchecked | None]:
    """The alerts *rule* gives within its horizon, from the window holding *now* on, and where it could not tell.

    Windows sit on a fixed grid (their start is a multiple of the window
    length since the epoch, in UTC), so a run at any time of the hour or
    day sees the same windows.  Thresholds are inclusive.  Consecutive
    windows where all conditions hold merge into one alert, which keeps the
    worst value of each.

    A window where one condition fails gives no alert, whatever the others.
    Otherwise, one that cannot be judged for want of data leaves the window
    unchecked; None for a forecast that could not be had does so everywhere.
    """
    sources = _Sources(fc, ens, marine, kp)
    hour = _hour(now)
    known = {c: sources.known(rule, c, place) for c in rule.conditions if c != "sun_below"}
    # where a forecast that is as long as usual ends
    ends = {
        c: max(k) + HOUR for c, k in known.items() if k and max(k) + HOUR >= hour + REACH[EXTRA_FORECASTS.get(c, MAIN)]
    }
    alerts: list[Alert] = []
    spans: Spans = []
    beyond: Spans = []
    blamed: dict[str, None] = {}  # the conditions that left a window open, in order
    whole = True
    for t0, t1 in _windows(rule, now):
        start = max(t0, hour)
        ahead = [start + k * HOUR for k in range((t1 - start) // HOUR)]
        values: dict[str, float] = {}
        directions: dict[str, float | None] = {}
        unknown = []
        for condition in rule.conditions:
            gaps = [t for t in ahead if t not in known[condition]] if condition in known else []
            met, value, direction = _judge(rule, condition, place, sources, t0, t1, not gaps)
            if met is False:
                break
            if met is None:
                unknown.append((condition, bool(gaps) and condition in ends and gaps[0] >= ends[condition]))
            values[condition], directions[condition] = value, direction
        else:
            if any(past_end for _, past_end in unknown):
                _add_span(beyond, t0, t1)
                continue
            if unknown:
                blamed.update(dict.fromkeys(c for c, _ in unknown))
                _add_span(spans, t0, t1)
                continue
            source = _source(directions)
            _add_window(alerts, Alert(rule, t0, t1, values, directions[source] if source else None, wind_unit))
        whole = False
    if not spans and not beyond:
        return alerts, None
    return alerts, _unchecked(rule, sources, list(blamed), whole, spans, beyond)


def _add_window(alerts: list[Alert], a: Alert) -> None:
    """Add the alert of one window, merging it into the last one if they touch."""
    last = alerts[-1] if alerts else None
    if last is None or last.end != a.start:
        alerts.append(a)
        return
    last.end = a.end
    for condition, value in a.values.items():
        if _worse(condition, value, last.values[condition]):
            last.values[condition] = value
            if condition == _source(a.values):
                last.direction = a.direction


def evaluate(
    rule: AlertRule,
    place: Place,
    fc: Forecast,
    ens: Ensemble | None,
    now: datetime,
    wind_unit: str = "m/s",
    marine: Marine | None = None,
    kp: KpForecast | None = None,
) -> list[Alert]:
    """The alerts of :func:`check` alone; raises ValueError when a forecast *rule* needs is not given."""
    for condition in rule.conditions:
        if _Sources(fc, ens, marine, kp).failed(condition):
            raise ValueError(f"alert {rule.name}: {condition} needs the {EXTRA_FORECASTS[condition]} forecast")
    return check(rule, place, fc, ens, now, wind_unit, marine, kp)[0]
