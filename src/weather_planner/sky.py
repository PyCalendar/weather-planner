"""The sky: sunrise, sunset, twilight, moonrise, moonset and full moon, as calendar events.

Times follow the almanac convention for rising and setting: the upper limb
on a horizon of -0°34', i.e. standard refraction and no allowance for height
or the local horizon.  Twilight begins and ends when the sun's centre is 6°
(civil), 12° (nautical) or 18° (astronomical) below the horizon.  Times are
rounded to the minute.  A day without a moonrise or moonset (one a month or
so), or with the sun up or down all day (or never reaching a twilight's
depth), simply has no such event.

Each event is a moment (no duration), summarised with the compass bearing
of the body, and for the moon how much of it is lit::

    sunrise varna 118° ESE
    civil dawn tromso 150° SSE
    moonrise varna 76° ENE (87% lit)
    full moon oslo (az 229° SW, alt 50°)

Writing them to the calendar is :func:`weather_planner.calendar.sync_sky`'s job.

Needs ephem (``pip install ephem``).
"""

from __future__ import annotations

import math
from collections.abc import Collection
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from typing import Any

from .places import TWILIGHTS as TWILIGHT_NAMES
from .places import compass_name

TWILIGHTS = tuple(zip(TWILIGHT_NAMES, ("-6", "-12", "-18"), strict=True))  # the sun's centre at dawn and dusk
KINDS = (
    "sunrise",
    "sunset",
    "moonrise",
    "moonset",
    "full moon",
    *(f"{name} {edge}" for name, _ in TWILIGHTS for edge in ("dawn", "dusk")),
)


@dataclass(frozen=True)
class SkyEvent:
    time: datetime  # UTC, rounded to the minute
    kind: str  # one of KINDS
    azimuth: float  # degrees from true north
    altitude: float  # degrees; about the horizon (or the twilight's depth) except for the full moon
    phase: float | None = None  # per cent lit, for the moon


def _ephem() -> Any:
    try:
        import ephem
    except ImportError as e:  # pragma: no cover - a packaging problem
        raise ValueError("the sky needs ephem: pip install ephem") from e
    return ephem


def local_span(first: date, last: date, tz: tzinfo) -> tuple[datetime, datetime]:
    """From local midnight starting *first* to the local midnight ending *last*, in UTC."""
    start = datetime.combine(first, time(), tz)
    end = datetime.combine(last + timedelta(days=1), time(), tz)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def _observer(ephem: Any, position: tuple[float, float]) -> Any:
    o = ephem.Observer()
    o.lat, o.lon = str(position[0]), str(position[1])
    o.pressure = 0  # refraction is in the horizon, not computed
    return o


def _edate(ephem: Any, t: datetime) -> Any:
    return ephem.Date(t.astimezone(timezone.utc).replace(tzinfo=None))


def _utc(ephem: Any, d: Any) -> datetime:
    t: datetime = ephem.Date(d).datetime().replace(tzinfo=timezone.utc)
    return t


def sun_altitude(position: tuple[float, float], t: datetime) -> float:
    """The sun's altitude (degrees, centre, no refraction) at *position* and time *t*."""
    ephem = _ephem()
    o = _observer(ephem, position)
    o.date = _edate(ephem, t)
    return float(math.degrees(ephem.Sun(o).alt))


def sky_events(
    position: tuple[float, float], start: datetime, end: datetime, twilight: Collection[str] = TWILIGHT_NAMES
) -> list[SkyEvent]:
    """Every rise, set, full moon, and dawn and dusk of the *twilight* kinds, in [start, end), by time."""
    ephem = _ephem()
    o = _observer(ephem, position)
    e_start, e_end = _edate(ephem, start), _edate(ephem, end)

    def at(t: Any, body: Any, kind: str) -> SkyEvent:
        o.date = t
        b = body(o)
        moment = (_utc(ephem, t) + timedelta(seconds=30)).replace(second=0, microsecond=0)
        phase = float(b.phase) if body is ephem.Moon else None
        return SkyEvent(moment, kind, math.degrees(b.az), math.degrees(b.alt), phase)

    def crossings(body: Any, horizon: str, centre: bool, names: tuple[str, str]) -> list[SkyEvent]:
        o.horizon = horizon
        found = []
        for name, method in zip(names, ("next_rising", "next_setting"), strict=True):
            # an hour early: started seconds before a crossing, ephem may skip to the next day's
            d = ephem.Date(e_start - ephem.hour)
            while d < e_end:
                o.date = d
                try:
                    t = getattr(o, method)(body(), use_center=centre)
                except (ephem.AlwaysUpError, ephem.NeverUpError):
                    d = ephem.Date(d + 1)
                    continue
                if t >= e_end:
                    break
                if t >= e_start:
                    found.append(at(t, body, name))
                d = ephem.Date(t + ephem.minute)
        return found

    out = crossings(ephem.Sun, "-0:34", False, ("sunrise", "sunset"))
    out += crossings(ephem.Moon, "-0:34", False, ("moonrise", "moonset"))
    for name, depth in TWILIGHTS:
        if name in twilight:
            out += crossings(ephem.Sun, depth, True, (f"{name} dawn", f"{name} dusk"))
    t = ephem.next_full_moon(e_start)
    while t < e_end:
        out.append(at(t, ephem.Moon, "full moon"))
        t = ephem.next_full_moon(t + 1)
    # [start, end) holds the exact times; a rounded time may fall just outside it, which the
    # neighbouring span then does not repeat
    return sorted(out, key=lambda e: e.time)


def summary(ev: SkyEvent, label: str) -> str:
    where = f"{ev.azimuth:.0f}° {compass_name(ev.azimuth)}"
    if ev.kind == "full moon":
        return f"full moon {label} (az {where}, alt {ev.altitude:.0f}°)"
    lit = f" ({ev.phase:.0f}% lit)" if ev.phase is not None else ""
    return f"{ev.kind} {label} {where}{lit}"
