"""Alerts: find where the forecast meets an alert rule's conditions.

Models disagree, so each condition looks at the ``worst``-th worst model
(1 = the worst one, 2 = ignore the single most pessimistic model, ...).
Rain comes from the ensemble instead, as a probability, and waves from the
marine forecast, which has a single model.  The aurora comes from NOAA's Kp
forecast, and the sun's altitude is computed.

Nothing here touches a calendar; an :class:`Alert` says what the calendar
should get.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from .config import DIRECTIONAL, NOT_CHECKED, WIND_CONDITIONS, AlertRule
from .openmeteo import Ensemble, Forecast, Marine, value_at, window_indices
from .places import Place, Sector, compass_name
from .probability import probability_exceeds
from .sky import sun_altitude
from .swpc import KpForecast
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
# Summed over the window, the n-th worst model hour by hour
SUMMED = ("sunshine", "snow")
# How often the sun's altitude is looked at within a window
SUN_STEP = timedelta(minutes=10)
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
    still ignores a lone model that has the wind from the sector.
    """
    variable, highest = SERIES[condition]
    models = list(fc.models.values())
    pairs = [(value_at(m.get(variable), i), value_at(m.get(DIRECTION), i)) for m in models]
    if sector is not None and condition in WIND_CONDITIONS:
        pairs = [(v if d is not None and sector.contains(d) else 0.0, d) for v, d in pairs]
    if condition == "effective_gust":
        gust = nth_worst((v for v, _ in pairs), n)
        directions = sorted(
            (d for _, d in pairs if d is not None and (sector is None or sector.contains(d))), key=place.shelter_at
        )
        if gust is None or not directions:
            return None, None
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
    """A rule that could not be evaluated, which says nothing about the weather."""

    rule: AlertRule
    missing: list[str]  # the forecasts it needs that could not be had
    spans: Spans  # when it applies

    def to_json(self) -> dict[str, Any]:
        return {"name": self.rule.name, "missing": self.missing}


def unchecked_summary(unchecked: Sequence[Unchecked]) -> str:
    """One line naming the rules that were not evaluated, and why."""
    by_cause: dict[str, list[str]] = {}
    for u in unchecked:
        by_cause.setdefault(" or ".join(u.missing), []).append(u.rule.name)
    return "NOT CHECKED: " + "; ".join(f"{', '.join(names)} (no {cause} forecast)" for cause, names in by_cause.items())


def unchecked_notice(unchecked: Sequence[Unchecked], now: datetime) -> Alert:
    """The rules that were not evaluated, as an event for the calendar.

    One reaching the horizon lasts through that day, so that it is not
    rewritten every hour while the forecast stays away.
    """
    hour = _hour(now)
    ends = []
    for u in unchecked:
        for _, end in u.spans:
            midnight = end.replace(hour=0)
            if end >= hour + u.rule.horizon and end != midnight:
                end = midnight + timedelta(days=1)
            ends.append(end)
    start = max(hour, min(s for u in unchecked for s, _ in u.spans))
    note = (
        f"{unchecked_summary(unchecked)}\n"
        "These alerts could not be evaluated: that there is none does not mean there is no danger. "
        "Any already in the calendar come from an earlier forecast."
    )
    rule = AlertRule(NOT_CHECKED, {}, event=unchecked_summary(unchecked))
    return Alert(rule, start, max(ends), {}, note=note)


def _source(conditions: Iterable[str]) -> str | None:
    """The condition whose direction an alert reports."""
    present = set(conditions)
    return next((c for c in DIRECTIONAL if c in present), None)


def _waves(rule: AlertRule, marine: Marine, t0: datetime, t1: datetime) -> tuple[float, float | None] | None:
    """The highest wave in [t0, t1) and its direction; waves from outside ``direction`` count as none."""
    heights, directions = marine.values.get("wave_height"), marine.values.get("wave_direction")
    hours = []
    for i in window_indices(marine.times, t0, t1, "wave_height"):
        h, d = value_at(heights, i), value_at(directions, i)
        if h is None:
            continue
        if rule.direction is not None and (d is None or not rule.direction.contains(d)):
            h, d = 0.0, None
        hours.append((h, d))
    return max(hours, key=lambda p: p[0]) if hours else None


def wave_data_warning(marine: Marine, now: datetime, horizon: timedelta) -> str | None:
    """Why waves alerts may stay silent within *horizon* from *now*, or None.

    The marine model's grid is coarse: a point near the shore may sit in a
    land cell, which has no waves at all.
    """
    hour = now.replace(minute=0, second=0, microsecond=0)
    heights = marine.values.get("wave_height")
    stamps = [t for i, t in enumerate(marine.times) if value_at(heights, i) is not None and t >= hour]
    lat, lon = marine.grid_point
    if not stamps:
        return f"no wave data at the marine grid point {lat:.3f},{lon:.3f} (land?); waves alerts cannot fire"
    if stamps[-1] < hour + horizon - timedelta(hours=1):
        return f"wave data ends at {stamps[-1]:%a %d %H:%M} UTC, before the alert horizon"
    return None


def _worse(condition: str, a: float, b: float) -> bool:
    """Whether *a* is worse than *b*."""
    if condition in ("rain", "waves", "aurora"):
        return a > b
    if condition == "sun_below":
        return a < b
    return a > b if SERIES[condition][1] else a < b


def _window(
    rule: AlertRule,
    place: Place,
    fc: Forecast,
    ens: Ensemble | None,
    marine: Marine | None,
    t0: datetime,
    t1: datetime,
    kp: KpForecast | None = None,
) -> tuple[dict[str, float], float | None] | None:
    """The worst values in [t0, t1) if all conditions hold there, and the direction of the wind (or waves)."""
    values: dict[str, float] = {}
    directions: dict[str, float | None] = {}
    for condition, threshold in rule.conditions.items():
        if condition == "rain":
            if ens is None:
                raise ValueError(f"alert {rule.name}: rain needs the ensemble forecast")
            p = probability_exceeds(ens, "precipitation", threshold, t0, t1)
            if p is None or p < rule.probability:
                return None
            values[condition] = p
            continue
        if condition == "waves":
            if marine is None:
                raise ValueError(f"alert {rule.name}: waves need the marine forecast")
            found = _waves(rule, marine, t0, t1)
            if found is None or found[0] < threshold:
                return None
            values[condition], directions[condition] = found
            continue
        if condition == "aurora":
            if kp is None:
                raise ValueError(f"alert {rule.name}: aurora needs the Kp forecast")
            level = kp.max_in(t0, t1)
            if level is None or level < threshold:
                return None
            values[condition] = level
            continue
        if condition == "sun_below":
            steps = (t1 - t0) // SUN_STEP
            highest_sun = max(sun_altitude(place.position, t0 + k * SUN_STEP) for k in range(steps + 1))
            if highest_sun > threshold:
                return None
            values[condition] = highest_sun
            continue
        variable, highest = SERIES[condition]
        hours = [
            hourly(place, fc, condition, i, rule.worst, rule.direction)
            for i in window_indices(fc.times, t0, t1, variable)
        ]
        present = [(v, d) for v, d in hours if v is not None]
        if not present:
            return None
        totalled = rule.mean or condition in SUMMED
        if totalled and len(present) < rule.window // timedelta(hours=1):
            return None  # cut short by the horizon or the forecast's end: a sum or mean of part of it misleads
        value, direction = (max if highest else min)(present, key=lambda p: p[0])
        if condition == "sunshine":  # seconds per hour, summed to hours
            value = sum(v for v, _ in present) / 3600
        elif condition == "snow":  # cm per hour
            value = sum(v for v, _ in present)
        elif rule.mean:
            value = sum(v for v, _ in present) / len(present)
        if totalled:
            direction = None  # no one hour's direction stands for the window
        if (value < threshold) if highest else (value > threshold):
            return None
        values[condition] = value
        directions[condition] = direction
    source = _source(directions)
    return values, directions[source] if source else None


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
    """The alerts *rule* gives within its horizon, from the window holding *now* on.

    Windows sit on a fixed grid (their start is a multiple of the window
    length since the epoch, in UTC), so a run at any time of the hour or
    day sees the same windows.  Thresholds are inclusive.  Consecutive
    windows where all conditions hold merge into one alert, which keeps the
    worst value of each.
    """
    alerts: list[Alert] = []
    hour = now.replace(minute=0, second=0, microsecond=0)
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    t0 = hour - (hour - epoch) % rule.window
    end = hour + rule.horizon
    while t0 < end:
        t1 = min(t0 + rule.window, end)
        if not window_indices(fc.times, t0, t1, "wind_speed_10m"):
            break  # past the end of the forecast
        found = _window(rule, place, fc, ens, marine, t0, t1, kp)
        if found is not None:
            values, direction = found
            last = alerts[-1] if alerts else None
            if last is not None and last.end == t0:
                last.end = t1
                for condition, value in values.items():
                    if _worse(condition, value, last.values[condition]):
                        last.values[condition] = value
                        if condition == _source(values):
                            last.direction = direction
            else:
                alerts.append(Alert(rule, t0, t1, values, direction, wind_unit))
        t0 = t1
    return alerts
