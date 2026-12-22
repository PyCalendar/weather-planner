"""Where the user is when: the itinerary, read from the calendar.

An event with a ``GEO`` is a move: at its end, the user is at that point
(the travel legs of a trip each carry their destination's GEO); until then,
at the previous one.  An all-day event with a GEO is a stay from its first
day on.  The start of the next move only decides whether a stay was long
enough to count (``min_stay``).  A point
within ``snap`` km of a configured place is that place, so an errand in
town or the airport outside it is no move at all; a point further from all
of them is a place of its own, named after the event's destination.  A stay
shorter than ``min_stay`` (a layover, a lunch out of town), from one
arrival to the next departure, is left out: the
user counts as still at the previous place until the next real stay.

Before the first move found, the user is at the fallback place (the
configured ``default_place``), if any.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from .places import Place, distance_km, parse_place

DEFAULT_SNAP_KM = 25.0
DEFAULT_MIN_STAY = timedelta(hours=3)
LOOKBACK = timedelta(days=90)  # how far back to look for the move that brought the user here


@dataclass(frozen=True)
class Move:
    time: datetime  # the arrival
    position: tuple[float, float]
    location: str  # the event's LOCATION, "from -> to" or just the destination
    departure: datetime | None = None  # the event's start, when the user leaves the previous place


@dataclass(frozen=True)
class Stay:
    place: Place
    start: datetime
    end: datetime


def _name(move: Move) -> str:
    """A place name from the destination part of LOCATION, or the coordinates; never with '/' (it goes into UIDs)."""
    name = re.split(r"->|→", move.location)[-1].strip().replace("/", "-")
    return name or f"{move.position[0]:.3f},{move.position[1]:.3f}"


def _place(move: Move, places: dict[str, Place], snap_km: float) -> Place:
    near = [(distance_km(p.position, move.position), p) for p in places.values()]
    near = [(d, p) for d, p in near if d <= snap_km]
    if near:
        return min(near, key=lambda dp: dp[0])[1]
    return parse_place(_name(move), {"position": list(move.position)})


def timeline(
    moves: list[Move],
    places: dict[str, Place],
    fallback: Place | None,
    start: datetime,
    end: datetime,
    snap_km: float = DEFAULT_SNAP_KM,
    min_stay: timedelta = DEFAULT_MIN_STAY,
) -> list[Stay]:
    """The stays from *start* to *end*, in order; consecutive ones at the same place merged."""
    first = datetime.min.replace(tzinfo=start.tzinfo)
    # (arrival, departure of this move, place)
    arrivals: list[tuple[datetime, datetime, Place | None]] = [(first, first, fallback)]
    arrivals += sorted(
        ((m.time, m.departure or m.time, _place(m, places, snap_km)) for m in moves if m.time < end),
        key=lambda a: a[0],
    )
    # (place, from, to) between one arrival and the next; short ones dropped
    spans: list[tuple[Place, datetime, datetime]] = []
    for (t, _, place), (t_next, leaving, _) in zip(arrivals, [*arrivals[1:], (end, end, None)], strict=True):
        if place is None:
            continue
        if spans and t_next < end and leaving - t < min_stay and t > start:
            continue  # a stop on the way: still at the previous place
        spans.append((place, t, t_next))
    stays: list[Stay] = []
    for place, t, _ in spans:
        if stays and stays[-1].place.name == place.name:
            continue  # back at the same place, or an errand in town
        if stays:
            stays[-1] = Stay(stays[-1].place, stays[-1].start, t)
        stays.append(Stay(place, t, end))
    return [Stay(s.place, max(s.start, start), s.end) for s in stays if s.end > start and s.start < end]


def clip(start: datetime, end: datetime, spans: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    """The parts of [start, end) within *spans*."""
    return [(max(start, a), min(end, b)) for a, b in spans if a < end and start < b]
