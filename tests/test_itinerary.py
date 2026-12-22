from __future__ import annotations

from datetime import datetime, timedelta, timezone

from weather_planner.itinerary import Move, Stay, clip, timeline
from weather_planner.places import parse_place

T0 = datetime(2026, 12, 31, tzinfo=timezone.utc)
H = timedelta(hours=1)
TROMSO = parse_place("tromso", {"position": [69.645, 18.9207]})
OSLO = parse_place("oslo", {"position": [59.9614, 10.8806]})
PLACES = {"tromso": TROMSO, "oslo": OSLO}
SNAP = 25.0
MIN_STAY = 3 * H


def names(stays: list[Stay]) -> list[tuple[str, datetime, datetime | None]]:
    return [(s.place.name, s.start, s.end) for s in stays]


def test_moves_snap_to_configured_places() -> None:
    moves = [
        Move(T0 - 200 * H, (69.6833, 18.9189), "Tromsø lufthavn"),  # the airport, 4 km out: Tromsø
        Move(T0 + 15 * H, (59.95, 10.9), "Grorud"),
    ]
    stays = timeline(moves, PLACES, None, T0, T0 + 48 * H, SNAP, MIN_STAY)
    assert names(stays) == [("tromso", T0, T0 + 15 * H), ("oslo", T0 + 15 * H, T0 + 48 * H)]
    assert stays[1].place is OSLO


def test_a_far_point_is_an_ad_hoc_place_named_after_the_destination() -> None:
    moves = [Move(T0 + 10 * H, (43.8356, 25.9657), "Bucharest OTP -> Ruse, ul. Aleksandrovska 1")]
    [_, ruse] = timeline(moves, PLACES, TROMSO, T0, T0 + 48 * H, SNAP, MIN_STAY)
    assert ruse.place.name == "Ruse, ul. Aleksandrovska 1"
    assert ruse.place.position == (43.8356, 25.9657)
    nameless = timeline([Move(T0 + 10 * H, (43.8356, 25.9657), "")], PLACES, TROMSO, T0, T0 + 48 * H, SNAP, MIN_STAY)
    assert nameless[1].place.name == "43.836,25.966"
    slashed = timeline([Move(T0 + 10 * H, (43.8, 25.9), "a/b")], PLACES, TROMSO, T0, T0 + 48 * H, SNAP, MIN_STAY)
    assert "/" not in slashed[1].place.name


def test_short_stops_are_no_stay() -> None:
    moves = [
        Move(T0 + 15 * H, (60.1976, 11.1004), "OSL"),  # the airport, 35 km from Grorud: an hour there
        Move(T0 + 16 * H, (59.9614, 10.8806), "Grorud"),
    ]
    stays = timeline(moves, PLACES, TROMSO, T0, T0 + 48 * H, SNAP, MIN_STAY)
    assert names(stays) == [("tromso", T0, T0 + 16 * H), ("oslo", T0 + 16 * H, T0 + 48 * H)]


def test_errands_in_town_are_no_move() -> None:
    moves = [Move(T0 + 5 * H, (69.66, 18.95), "shop"), Move(T0 + 6 * H, (69.645, 18.92), "home")]
    assert names(timeline(moves, PLACES, None, T0 - 300 * H, T0 + 48 * H, SNAP, MIN_STAY)) == [
        ("tromso", T0 + 5 * H, T0 + 48 * H)
    ]


def test_without_a_move_before_the_start_the_fallback_place_holds() -> None:
    moves = [Move(T0 + 15 * H, (59.95, 10.9), "Grorud")]
    assert names(timeline(moves, PLACES, TROMSO, T0, T0 + 48 * H, SNAP, MIN_STAY))[0] == ("tromso", T0, T0 + 15 * H)
    assert names(timeline(moves, PLACES, None, T0, T0 + 48 * H, SNAP, MIN_STAY)) == [("oslo", T0 + 15 * H, T0 + 48 * H)]
    assert timeline([], PLACES, None, T0, T0 + 48 * H, SNAP, MIN_STAY) == []


def test_moves_after_the_end_are_ignored_and_order_does_not_matter() -> None:
    moves = [Move(T0 + 100 * H, (43.2, 27.9), "Varna"), Move(T0 + 15 * H, (59.95, 10.9), "Grorud")]
    assert names(timeline(moves, PLACES, TROMSO, T0, T0 + 48 * H, SNAP, MIN_STAY)) == [
        ("tromso", T0, T0 + 15 * H),
        ("oslo", T0 + 15 * H, T0 + 48 * H),
    ]


def test_clip() -> None:
    spans = [(T0, T0 + 10 * H), (T0 + 20 * H, T0 + 30 * H)]
    assert clip(T0 + 8 * H, T0 + 22 * H, spans) == [(T0 + 8 * H, T0 + 10 * H), (T0 + 20 * H, T0 + 22 * H)]
    assert clip(T0 + 11 * H, T0 + 19 * H, spans) == []


def test_a_move_just_before_the_end_still_counts() -> None:
    moves = [Move(T0 + 47 * H, (59.95, 10.9), "Grorud")]
    assert names(timeline(moves, PLACES, TROMSO, T0, T0 + 48 * H, SNAP, MIN_STAY))[-1] == (
        "oslo",
        T0 + 47 * H,
        T0 + 48 * H,
    )


def test_a_stay_lasts_until_the_next_departure() -> None:
    # a train to the airport, then a long flight: the airport is a stop, though the flight lands hours later
    moves = [
        Move(T0 + 1 * H, (60.1976, 11.1004), "OSL", departure=T0),
        Move(T0 + 6 * H, (43.8356, 25.9657), "Ruse", departure=T0 + 2 * H),
    ]
    stays = timeline(moves, PLACES, OSLO, T0 - H, T0 + 48 * H, SNAP, MIN_STAY)
    assert [s.place.name for s in stays] == ["oslo", "Ruse"]
    assert stays[0].end == T0 + 6 * H


def test_the_destination_after_a_unicode_arrow() -> None:
    moves = [Move(T0 + 10 * H, (43.8356, 25.9657), "Otopeni → Ruse")]
    assert timeline(moves, PLACES, TROMSO, T0, T0 + 48 * H, SNAP, MIN_STAY)[1].place.name == "Ruse"
