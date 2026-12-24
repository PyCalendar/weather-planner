"""Command-line interface."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import Any, TypeVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from calendaring.errors import CalendaringError

from .alerts import (
    EXTRA_FORECASTS,
    MAIN,
    Alert,
    Spans,
    Unchecked,
    check,
    hourly,
    unchecked_notice,
    unchecked_summary,
    unchecked_times,
    without_forecast,
)
from .calendar import Report, find_moves, open_calendars, prune_notices, prune_sky, sync, sync_notice, sync_sky
from .config import AlertRule, Config, load_config
from .itinerary import LOOKBACK, Stay, clip, timeline
from .openmeteo import (
    DEFAULT_MODELS,
    MAX_DAYS,
    UNITS,
    Client,
    Ensemble,
    Forecast,
    Marine,
    value_at,
    window_indices,
)
from .places import Place, compass_name, parse_twilight
from .probability import probability_exceeds
from .sky import local_span, sky_events, summary
from .state import Failing, load_failing, save_failing
from .swpc import KpForecast, fetch_kp
from .units import to_unit

RAIN_THRESHOLD_MM = 0.1
# How long a place may be without a forecast, or data in it, before the calendar says so: a short dropout is no news
FORECAST_GRACE = timedelta(hours=6)
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
FOREVER = datetime.max.replace(tzinfo=timezone.utc)
MAX_HOURS = MAX_DAYS * 24


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _compass(direction: float | None) -> str:
    return "-" if direction is None else compass_name(direction)


def _fmt(value: float | None, spec: str = ".0f") -> str:
    if value is None:
        return "-"
    text = format(value, spec)
    return text[1:] if text.startswith("-") and float(text) == 0 else text  # no "-0"


def _speed(ms: float | None, unit: str) -> float | None:
    return None if ms is None else to_unit(ms, unit)


def _window_max(series: Sequence[float | None] | None, idx: Sequence[int]) -> float | None:
    values = [v for v in (value_at(series, i) for i in idx) if v is not None]
    return max(values) if values else None


def forecast_days(hours: int) -> int:
    """Days to request so that *hours* from now are covered, wherever in today "now" is."""
    return min(MAX_DAYS, -(-hours // 24) + 1)


def build_rows(
    place: Place,
    fc: Forecast,
    ens: Ensemble | None,
    marine: Marine | None,
    step: int,
    hours: int,
    now: datetime,
) -> list[dict[str, Any]]:
    """One row per *step* hours from the current hour on.

    Wind, gusts, CAPE, humidity and waves are maxima over the step;
    temperature and directions are at its start.  The effective gust is the
    worst hour's gust after the place's shelter, combining the worst model's
    gust with the least sheltered model's direction, as alerts do.
    """
    if not fc.models:
        raise ValueError("the forecast holds no models")
    rows: list[dict[str, Any]] = []
    current_hour = now.replace(minute=0, second=0, microsecond=0)
    primary = fc.models[next(iter(fc.models))]
    directions = primary.get("wind_direction_10m")
    t0 = current_hour
    end = current_hour + timedelta(hours=hours)
    while t0 < end:
        t1 = t0 + timedelta(hours=step)
        inst = window_indices(fc.times, t0, t1, "wind_speed_10m")
        gust_idx = window_indices(fc.times, t0, t1, "wind_gusts_10m")
        if not inst:
            break
        row: dict[str, Any] = {"time": t0.isoformat(), "wind": {}, "gust": {}}
        for model, series in fc.models.items():
            row["wind"][model] = _window_max(series.get("wind_speed_10m"), inst)
            row["gust"][model] = _window_max(series.get("wind_gusts_10m"), gust_idx)
        direction = value_at(directions, inst[0])
        row["direction"] = direction
        row["shelter"] = place.shelter_at(direction) if direction is not None else None
        effective = [e for e, _ in (hourly(place, fc, "effective_gust", i, 1) for i in gust_idx) if e is not None]
        row["effective_gust"] = max(effective) if effective else None
        row["cape"] = _window_max(primary.get("cape"), inst)
        row["temperature"] = value_at(primary.get("temperature_2m"), inst[0])
        row["humidity"] = _window_max(primary.get("relative_humidity_2m"), inst)
        row["p_rain"] = probability_exceeds(ens, "precipitation", RAIN_THRESHOLD_MM, t0, t1) if ens else None
        if marine is not None:
            mi = window_indices(marine.times, t0, t1, "wave_height")
            row["wave_height"] = _window_max(marine.values.get("wave_height"), mi)
            row["swell_height"] = _window_max(marine.values.get("swell_wave_height"), mi)
            row["swell_direction"] = value_at(marine.values.get("swell_wave_direction"), mi[0]) if mi else None
        rows.append(row)
        t0 = t1
    return rows


def _place_json(place: Place) -> dict[str, Any]:
    data = asdict(place)
    data["shelter"] = {compass_name(b): v for b, v in place.shelter.items()}
    data["swell_exposure"] = [f"{s.start:g}-{s.end:g}" for s in place.swell_exposure]
    return data


def print_table(
    place: Place, fc: Forecast, marine: Marine | None, rows: list[dict[str, Any]], wind_unit: str = "m/s"
) -> None:
    models = list(fc.models)
    marine_grid = f"{marine.grid_point[0]:.3f},{marine.grid_point[1]:.3f}" if marine else "-"
    print(
        f"{place.name}: forecast point {place.forecast_point[0]:.3f},{place.forecast_point[1]:.3f};"
        f" forecast grid {fc.grid_point[0]:.3f},{fc.grid_point[1]:.3f}; marine grid {marine_grid}"
    )
    print(
        f"wind/gust per model ({'/'.join(models)}) in {wind_unit}; eff = worst gust after this place's shelter;"
        f" rain% = ensemble chance of > {RAIN_THRESHOLD_MM} mm"
    )
    w = 3 * len(models)
    print(
        f"{'UTC':<11} {'dir':>3} {'wind':>{w}} {'gust':>{w}} {'eff':>3} {'cape':>4} {'T':>3} {'RH':>3}"
        f" {'rain%':>5} {'wave':>4} {'swell':>9}"
    )
    for r in rows:
        t = datetime.fromisoformat(r["time"]).strftime("%a %d %H")
        wind = "/".join(_fmt(_speed(r["wind"][m], wind_unit)) for m in models)
        gust = "/".join(_fmt(_speed(r["gust"][m], wind_unit)) for m in models)
        p_rain = "-" if r["p_rain"] is None else f"{100 * r['p_rain']:.0f}"
        swell = f"{_fmt(r.get('swell_height'), '.1f')} {_compass(r.get('swell_direction'))}"
        print(
            f"{t:<11} {_compass(r['direction']):>3} {wind:>{w}} {gust:>{w}}"
            f" {_fmt(_speed(r['effective_gust'], wind_unit)):>3} {_fmt(r['cape']):>4} {_fmt(r['temperature']):>3} {_fmt(r['humidity']):>3}"
            f" {p_rain:>5} {_fmt(r.get('wave_height'), '.1f'):>4} {swell:>9}"
        )


def _config_and_place(args: argparse.Namespace) -> tuple[Config, Place]:
    """Raises KeyError or ValueError with a message for the user."""
    config = load_config(args.config)
    spec = args.place or config.default_place
    if spec is None:
        raise ValueError("no place given and no default_place configured")
    return config, config.resolve_place(spec)


def cmd_forecast(args: argparse.Namespace) -> int:
    try:
        config, place = _config_and_place(args)
    except (KeyError, ValueError) as e:
        print(e.args[0] if e.args else e, file=sys.stderr)
        return 2
    client = Client()
    lat, lon = place.forecast_point
    days = forecast_days(args.hours)
    models = args.models.split(",") if args.models else list(DEFAULT_MODELS)
    try:
        fc = client.forecast(lat, lon, models=models, days=days)
        ens = client.ensemble(lat, lon, days=days)
        marine = None if args.no_marine else client.marine(lat, lon, days=days)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 1
    rows = build_rows(place, fc, ens, marine, args.step, args.hours, _now())
    if args.json:
        output = {
            "place": _place_json(place),
            "grid_point": {"forecast": fc.grid_point, "marine": marine.grid_point if marine else None},
            "units": UNITS,
            "rows": rows,
        }
        json.dump(output, sys.stdout, indent=1)
        print()
    else:
        print_table(place, fc, marine, rows, config.wind_unit)
    return 0


def _time(t: datetime) -> str:
    return t.strftime("%a %d %H:%M")


def print_alerts(alerts: list[Alert]) -> None:
    for a in alerts:
        print(f"{a.name}: {_time(a.start)} - {_time(a.end)} UTC")
        if a.summary is not None:
            print(f"  event: {a.summary}")
        if a.task is not None and a.task_due is not None:
            print(f"  task:  {a.task} (due {_time(a.task_due)})")


T = TypeVar("T")


def _extra_forecast(place: Place, name: str, fetch: Callable[[], T]) -> T | None:
    """What *fetch* returns, or None, with a warning, when that forecast cannot be had."""
    try:
        return fetch()
    except Exception as e:  # network, HTTP or a malformed answer: the other rules must be checked all the same
        print(f"warning: {place.name}: no {name} forecast ({type(e).__name__}: {e})", file=sys.stderr)
        return None


def _place_alerts(
    client: Client, place: Place, rules: list[AlertRule], wind_unit: str, now: datetime, kp: KpForecast | None = None
) -> tuple[list[Alert], list[Unchecked], set[str]]:
    """The alerts *rules* give at *place*, and the rules left unchecked somewhere for want of data,
    and the forecasts besides the main one that could not be had.

    Raises ValueError when the main forecast fails."""
    if not rules:
        return [], [], set()
    horizon = max(r.horizon for r in rules)
    days = forecast_days(-(-horizon // timedelta(hours=1)))
    lat, lon = place.forecast_point
    fc = client.forecast(lat, lon, models=list(DEFAULT_MODELS), days=days)
    wanted = {EXTRA_FORECASTS[c] for r in rules for c in r.conditions if c in EXTRA_FORECASTS}
    ens = marine = None
    if "ensemble" in wanted:
        ens = _extra_forecast(place, "ensemble", lambda: client.ensemble(lat, lon, days=days))
    if "marine" in wanted:
        marine = _extra_forecast(place, "marine", lambda: client.marine(lat, lon, days=days))
    alerts = []
    unchecked = []
    for r in rules:
        found, left = check(r, place, fc, ens, now, wind_unit, marine, kp)
        alerts += found
        if left is not None:
            unchecked.append(left)
    extra = {"ensemble": ens, "marine": marine, "Kp": kp}
    return alerts, unchecked, {name for name in wanted if extra[name] is None}


@dataclass
class Target:
    """A place to check, and its alerts: each with the spans it applies in, or None for all the time."""

    place: Place
    rules: dict[str, tuple[AlertRule, Spans | None]] = field(default_factory=dict)

    def add(self, rule: AlertRule, span: tuple[datetime, datetime] | None) -> None:
        _, spans = self.rules.get(rule.name, (rule, []))
        self.rules[rule.name] = (rule, None if span is None or spans is None else [*spans, span])

    def restrict(self, alerts: list[Alert]) -> list[Alert]:
        """The parts of *alerts* within their rule's spans."""
        out = []
        for a in alerts:
            spans = self.rules[a.name][1]
            if spans is None:
                out.append(a)
            else:
                out += [replace(a, start=s, end=e) for s, e in clip(a.start, a.end, spans)]
        return out

    def restrict_unchecked(self, unchecked: list[Unchecked]) -> list[Unchecked]:
        """The same for what was not checked: where the rule does not apply, nothing is amiss."""

        def within(name: str, given: Spans) -> Spans:
            spans = self.rules[name][1]
            return given if spans is None else [part for s, e in given for part in clip(s, e, spans)]

        out = [replace(u, spans=within(u.rule.name, u.spans), beyond=within(u.rule.name, u.beyond)) for u in unchecked]
        return [u for u in out if u.spans or u.beyond]


def _stays(config: Config, start: datetime, end: datetime) -> list[Stay]:
    """Where the calendar puts the user from *start* to *end*; raises CalendaringError or ValueError."""
    assert config.follow is not None
    with open_calendars(config.config_section) as calendars:
        moves = find_moves(calendars, start - LOOKBACK, end)
    fallback = config.places.get(config.default_place) if config.default_place else None
    # the watched places are fixed things (a boat), not where the user is
    places = {name: place for name, place in config.places.items() if name not in config.watch}
    return timeline(moves, places, fallback, start, end, config.follow.snap_km, config.follow.min_stay)


def _remember(before: Failing, failing: Failing) -> bool:
    """Store *failing* if it differs from *before*, what is stored; whether that went well."""
    if failing != before:
        try:
            save_failing(failing)
        except OSError as e:
            print(f"warning: cannot remember since when the forecast fails: {e}", file=sys.stderr)
            return False
    return True


def _note_unchecked(names: Iterable[str], now: datetime) -> None:
    """Remember that the places had no forecast at *now*, as the run ends before asking for one."""
    before = load_failing()
    failing = {name: dict(sources) for name, sources in before.items()}
    for name in names:
        failing.setdefault(name, {}).setdefault(MAIN, now)
    _remember(before, failing)


def _targets(config: Config, spec: str | None, now: datetime, write: bool = False) -> list[Target]:
    """The places to check, with their alerts; raises KeyError, ValueError or CalendaringError.

    With *write*, a calendar that cannot be read is remembered as a failed check of the places known without it."""
    if spec is not None:
        target = Target(config.resolve_place(spec))
        for rule in config.rules_for(spec):
            target.add(rule, None)
        return [target]
    targets: dict[str, Target] = {}
    for name in config.watched():
        target = targets.setdefault(name, Target(config.resolve_place(name)))
        for rule in config.rules_for(name):
            target.add(rule, None)
    if config.follow is not None:
        # a configured place's own list of alerts, else follow's
        names = {*config.follow.alerts, *(n for names in config.place_alerts.values() for n in names)}
        horizon = max((config.alerts[n].horizon for n in names), default=timedelta(0))
        end = now + horizon
        try:
            stays = _stays(config, now, end)
        except (CalendaringError, ValueError):
            if write:
                _note_unchecked([*targets, *([config.default_place] if config.default_place else [])], now)
            raise
        for stay in stays:
            target = targets.setdefault(stay.place.name, Target(stay.place))
            # The stays are cut to [now, end); an alert should not be, or its start and end
            # would move with the clock and every run rewrite it.
            span = (EPOCH if stay.start <= now else stay.start, FOREVER if stay.end >= end else stay.end)
            for name in config.place_alerts.get(stay.place.name, config.follow.alerts):
                target.add(config.alerts[name], span)
    return list(targets.values())


def cmd_alerts(args: argparse.Namespace) -> int:
    now = _now()
    try:
        config = load_config(args.config)
        if not config.alerts:
            raise ValueError("no alerts configured")
        targets = _targets(config, args.place, now, args.write)
        if not targets and config.follow is not None:
            print("nowhere on the itinerary, and no default_place: nothing to check", file=sys.stderr)
            return 0
        if not targets:
            raise ValueError("no place given, and neither watch, follow nor default_place configured")
    except (KeyError, ValueError) as e:
        print(e.args[0] if e.args else e, file=sys.stderr)
        return 2
    except CalendaringError as e:
        print(f"calendar: {e}", file=sys.stderr)
        return 1
    client = Client()
    found = []
    failed = False
    remembered = load_failing() if args.write else {}
    names = {t.place.name for t in targets}
    # A run for all places forgets those no longer checked.  A time to come is from a clock that was ahead.
    failing = {
        name: {source: min(since, now) for source, since in sources.items()}
        for name, sources in remembered.items()
        if args.place is not None or name in names
    }
    down = []  # without the main forecast
    kp = None
    if any("aurora" in r.conditions for t in targets for r, _ in t.rules.values()):
        try:
            kp = fetch_kp()
        except ValueError as e:  # the aurora alerts are left unchecked below
            print(f"warning: {e}", file=sys.stderr)
    for target in targets:  # one place's failure leaves the others' calendar items current
        place = target.place
        rules = [r for r, _ in target.rules.values()]
        try:
            alerts, unchecked, troubled = _place_alerts(client, place, rules, config.wind_unit, now, kp)
            unchecked = target.restrict_unchecked(unchecked)
            # Their items are kept, but that no forecast reaches so far is no news
            keep = {u.rule.name: u.spans + u.beyond for u in unchecked}
            unchecked = [u for u in unchecked if u.spans]
            if unchecked:
                print(f"warning: {place.name}: {unchecked_summary(unchecked)}", file=sys.stderr)
                failed = True
            found.append((place, target.restrict(alerts), unchecked, keep))
            troubled.update(source for u in unchecked for source in u.missing)
            earlier = failing.pop(place.name, {})
            if troubled:
                failing[place.name] = {source: earlier.get(source, now) for source in troubled}
        except ValueError as e:
            print(f"{place.name}: {e}" if len(targets) > 1 else e, file=sys.stderr)
            failed = True
            failing.setdefault(place.name, {}).setdefault(MAIN, now)  # the others were not tried
            down.append(target)
    stored = _remember(remembered, failing) if args.write else True

    def tell(place: Place, source: str) -> bool:
        """Whether the calendar should say that *source* fails: after a while, or now if that will be forgotten."""
        since = failing[place.name][source]
        return now - since >= FORECAST_GRACE or not (stored or remembered.get(place.name, {}).get(source) == since)

    overdue = []
    for target in down:
        place = target.place
        if tell(place, MAIN):
            since = failing[place.name][MAIN]
            unchecked = target.restrict_unchecked([without_forecast(r, now, since) for r, _ in target.rules.values()])
            if unchecked:
                overdue.append((place, unchecked_notice(unchecked, now)))
    if not found:
        if not (args.write and overdue):
            return 1
    elif args.json:
        output = [
            {
                "place": place.name,
                "alerts": [a.to_json() for a in alerts],
                "not_checked": [u.to_json() for u in unchecked],
            }
            for place, alerts, unchecked, _ in found
        ]
        json.dump(output[0] if len(targets) == 1 else {"places": output}, sys.stdout, indent=1)
        print()
    else:
        for place, alerts, unchecked, _ in found:
            if len(targets) > 1:
                print(f"{place.name}:")
            if unchecked:
                print("\n  ".join([unchecked_summary(unchecked), *unchecked_times(unchecked, now)]))
            print_alerts(alerts)
    if args.write:
        try:
            with open_calendars(config.config_section) as calendars:
                for place, alerts, unchecked, keep in found:
                    # whoever reads the calendar must not take silence for good weather
                    lasting = [u for u in unchecked if any(tell(place, source) for source in u.missing)]
                    if lasting:
                        alerts = [*alerts, unchecked_notice(lasting, now)]
                    report = sync(calendars, place, alerts, now, keep)
                    print_report(report, sys.stderr if args.json else sys.stdout)
                for place, notice in overdue:
                    report = sync_notice(calendars, place, notice, now)
                    print_report(report, sys.stderr if args.json else sys.stdout)
                if args.place is None:
                    places = [*config.places.values(), *(t.place for t in targets)]
                    print_report(prune_notices(calendars, places, now), sys.stderr if args.json else sys.stdout)
        except (CalendaringError, ValueError) as e:
            print(f"calendar: {e}", file=sys.stderr)
            return 1
    return 1 if failed else 0


def _local_zone() -> tzinfo:
    """This computer's timezone, with its summer time: from $TZ or /etc/localtime, else today's offset."""
    name = os.environ.get("TZ", "").lstrip(":")
    if not name:
        path = os.path.realpath("/etc/localtime")
        name = path.split("/zoneinfo/", 1)[1] if "/zoneinfo/" in path else ""
    try:
        return ZoneInfo(name) if name else _fixed_zone()
    except (ZoneInfoNotFoundError, ValueError):
        return _fixed_zone()


def _fixed_zone() -> tzinfo:
    return datetime.now().astimezone().tzinfo or timezone.utc


def _zone(name: str | None) -> tzinfo:
    """The named timezone, or this computer's."""
    if name is None:
        return _local_zone()
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(f"unknown timezone {name!r}") from None


def _twilight(args: argparse.Namespace, place: Place, config: Config) -> list[str]:
    """The twilights to give: none with --no-twilight, else --twilight, the place's, the configuration's (an empty list counts)."""
    if args.no_twilight:
        return []
    for choice in (args.twilight, place.twilight):
        if choice is not None:
            return list(choice)
    return config.twilight


def cmd_sky(args: argparse.Namespace) -> int:
    last = args.to or args.frm
    try:
        if last < args.frm:
            raise ValueError("the last date is before the first")
        config = load_config(args.config)
        place: Place | None
        if args.place is None and config.follow is not None:
            if args.clear:
                raise ValueError("--clear needs --place")
            place = None
        else:
            config, place = _config_and_place(args)
        tz = _zone(args.tz)
        if args.twilight is not None:
            args.twilight = parse_twilight(args.twilight.split(",") if args.twilight else [], "--twilight")
    except (KeyError, ValueError) as e:
        print(e.args[0] if e.args else e, file=sys.stderr)
        return 2
    start, end = local_span(args.frm, last, tz)
    if place is None:  # follow the calendar
        try:
            stays = [(s.place, s.start, s.end) for s in _stays(config, start, end)]
        except (CalendaringError, ValueError) as e:
            print(f"calendar: {e}", file=sys.stderr)
            return 1
    else:
        stays = [(place, start, end)]
    plan = []
    for where, s0, s1 in stays:
        twilight = _twilight(args, where, config)
        events = [] if args.clear else sky_events(where.position, s0, s1, twilight=twilight)
        plan.append((where, events, s0, s1))
        for ev in events:
            print(f"{ev.time.astimezone(tz):%Y-%m-%d %H:%M}\t{summary(ev, where.name)}")
    if args.write or args.clear:
        try:
            with open_calendars(config.config_section) as calendars:
                if place is None:  # following: the sky goes away from wherever the user no longer is
                    keep = [(where.name, s0, s1) for where, _, s0, s1 in plan]
                    print_report(prune_sky(calendars, keep, start, end), sys.stdout)
                for where, events, s0, s1 in plan:
                    print_report(sync_sky(calendars, where, events, s0, s1), sys.stdout)
        except (CalendaringError, ValueError) as e:
            print(f"calendar: {e}", file=sys.stderr)
            return 1
    return 0


def print_report(report: Report, file: Any) -> None:
    for what, items in (("created", report.created), ("updated", report.updated), ("deleted", report.deleted)):
        for item in items:
            print(f"{what} {item}", file=file)


def _hours(text: str) -> int:
    value = int(text)
    if not 1 <= value <= MAX_HOURS:
        raise argparse.ArgumentTypeError(f"must be between 1 and {MAX_HOURS}")
    return value


def _step(text: str) -> int:
    value = int(text)
    if not 1 <= value <= 24:
        raise argparse.ArgumentTypeError("must be between 1 and 24")
    return value


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="weather-planner", description=__doc__)
    parser.add_argument("--config", help="configuration file (default: ~/.config/weather-planner/config.yaml)")
    sub = parser.add_subparsers(dest="command", required=True)
    fc = sub.add_parser("forecast", help="show the forecast for a place")
    fc.add_argument("place", nargs="?", help="a configured place, or LAT,LON")
    fc.add_argument("--hours", type=_hours, default=72, help=f"how far ahead, 1-{MAX_HOURS} (default 72)")
    fc.add_argument("--step", type=_step, default=3, help="hours per row (default 3)")
    fc.add_argument("--models", help=f"comma-separated Open-Meteo models (default {','.join(DEFAULT_MODELS)})")
    fc.add_argument("--no-marine", action="store_true", help="skip waves and swell")
    fc.add_argument("--json", action="store_true", help="machine-readable output")
    fc.set_defaults(func=cmd_forecast)
    al = sub.add_parser("alerts", help="show the alerts the forecast gives, and with --write put them in the calendar")
    al.add_argument("place", nargs="?", help="a configured place, or LAT,LON")
    al.add_argument("--json", action="store_true", help="machine-readable output")
    al.add_argument(
        "--write", action="store_true", help="create, update and delete the calendar's events and tasks to match"
    )
    al.set_defaults(func=cmd_alerts)
    sk = sub.add_parser(
        "sky",
        help="show sunrise, sunset, twilight, moonrise, moonset and full moon, and with --write put them in the calendar",
    )
    sk.add_argument("frm", metavar="FROM", type=date.fromisoformat, help="the first date, YYYY-MM-DD")
    sk.add_argument("to", metavar="TO", nargs="?", type=date.fromisoformat, help="the last date (default: FROM)")
    sk.add_argument(
        "--place",
        help="a configured place, or LAT,LON (default: where the calendar puts you with follow, else default_place)",
    )
    sk.add_argument("--tz", help="the timezone the dates and times are in (default: this computer's)")
    sk.add_argument(
        "--twilight",
        help="the dawns and dusks to give, comma-separated: civil, nautical, astronomical"
        " (default: the place's twilight, else the configuration's, else civil)",
    )
    sk.add_argument("--no-twilight", action="store_true", help="leave out dawn and dusk")
    sk.add_argument(
        "--write",
        action="store_true",
        help="put them in the calendar, replacing the place's earlier sky events on these dates",
    )
    sk.add_argument(
        "--clear", action="store_true", help="delete the place's sky events on these dates from the calendar"
    )
    sk.set_defaults(func=cmd_sky)
    args = parser.parse_args(argv)
    result: int = args.func(args)
    return result


if __name__ == "__main__":
    sys.exit(main())
