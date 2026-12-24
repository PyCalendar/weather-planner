# weather-planner

Weather alerts and planning from free forecast data, delivered through your
calendar or task list.

weather-planner is also an **example application utilizing the
[calendaring](https://github.com/pycalendar/calendaring) and
[calendaring-config](https://github.com/pycalendar/calendaring-config)
packages**: weather alerts will be written to whatever calendar server you
already use, as events ("bad forecast") and tasks ("prepare for weather"),
with the connection configured in the shared calendaring-config file.

This application is a side-project which will be mostly vibe-coded.

**Status:** pre-alpha. The `forecast` command shows the forecast, and
`alerts` shows what alerts it gives; `alerts --write` puts them in the
calendar.
Work windows and passage planning are planned.

## Personal motivation

I'm a sailor, but I hope this project can also be useful for landlubbers.  Most of the time I'm a nomad, quite often at anchor.  I'm spending lots of time checking the forecast; it's important for planning and preparation.  Like, sometimes a nice and quiet anchorage can turn into a mess in a very short time if the wind direction changes, other times simple things have to be done like "take in the laundry due to rain" or "It's going to be windy, remember to tie up or stow away all loose items on deck".  With this project I hope to:

* Spend less time searching and interpreting relevant information
* Get notified about significant weather events without actively having to search for them (particularly the CAPE index, I rarely check that one - but it may give a hint that it's likely to be rough and unexpected weather changes).
* Plan the day, like some maintenance tasks can only be done in dry or warm or calm weather

## Implemented feature: Alerts

The forecast is checked hourly by a systemd timer and compared with the configured thresholds.  Weather alerts are issued through the calendar - an event describing the alert as the weather is supposed to happen, and/or a task with a DUE before the event advising the user to prepare for the weather.

Some example use-cases:

* Temperature: Ensuring water pipes (e.g. the garden outlet) are closed before the frost comes, reminding people to change the tires on the car/bike before the roads get icy, reminder to turn on cooling systems or heating systems.
* Rain: Reminder to take in the air-dried laundry or protect other things that shouldn't get wet.  Reminder to locate the umbrella and/or rain clothes.
* Wind: Tie up or stow away anything that can fly away before the wind picks up, and (personally most important), remind me to change anchorage before a cosy cove turns nasty due to change of wind/wave direction.
* Snow: Shovel the deck, clear the solar panels, or go skiing.
* Clear sky and aurora: Where the aurora is common, a dark, clear sky and a geomagnetic forecast of Kp 2-3 or more is a chance worth going out for.
* CAPE: High CAPE means unpredictable and often violent weather.  For me, that means checking the anchor sits well, ensure things like engine, rigging ropes and dinghy are prepared in case I need to leave an anchorage in a hurry, and preparing for possible rainfall and strong wind gusts even if none of the forecast models predicts it.

## Implemented feature: The sky

`weather-planner sky` puts sunrise, sunset, twilight (civil, and if
asked for nautical and astronomical, dawn and dusk), moonrise, moonset and the full
moon in the calendar, as moments at the place, with the compass bearing
and, for the moon, how much of it is lit:

    sunrise oslo 140° SE
    civil dawn tromso 150° SSE
    moonrise oslo 28° NNE (96% lit)
    full moon oslo (az 229° SW, alt 50°)

Rising and setting follow the almanac convention: the upper limb on a
horizon of -0°34' (standard refraction), with no allowance for height or
the local horizon; twilight begins and ends with the sun's centre 6°, 12°
or 18° below the horizon. Times are rounded to the minute. A day where
the sun or moon stays up or down (the polar night, the midnight sun, a
circumpolar winter full moon), or never gets as deep as a twilight, simply
lacks those events. They are computed with
[PyEphem](https://rhodesmill.org/pyephem/).

## Planned features

* First feature - weather alerts: Possibility to create weather events and tasks on the calendar - like 12:00 task: "prepare for strong winds", 14:00 event: "strong winds expected from NNE, 46 knots in the gusts".
* Second feature: various tasks and activities can be weather-dependent, the tool should be able to suggest a time/date for a task and pin it to the calendar.
* Route planning is also something I'm considering that could fit here.  Sometimes the destination is a variable that can be tuned according to the forecast, other times the date and time can be tuned, yet other times one just has to make the best of the situation there is.

## Data

All forecasts come from [Open-Meteo](https://open-meteo.com/): the forecast,
ensemble and marine APIs. Open-Meteo's free API is for **non-commercial use
only**. Commercial users need an Open-Meteo subscription.

The planetary K-index forecast for `aurora` alerts comes from NOAA's
[Space Weather Prediction Center](https://www.swpc.noaa.gov/), in the
public domain. It is only fetched when an alert asks for it.

## Installation

```shell
make install
```

installs weather-planner for the current user (with uv, pipx or pip), and
a systemd user timer that runs `weather-planner alerts --write` every hour.
The timer is only enabled when the configuration file exists; otherwise
enable it later with `systemctl --user enable --now weather-planner.timer`.
`make install-systemd` installs just the timer, `make uninstall-systemd`
removes it.

## Usage

```shell
weather-planner forecast 60.39,5.32           # ad hoc coordinates
weather-planner forecast home --hours 120     # a configured place
weather-planner forecast home --json          # for scripts and AI assistants
weather-planner alerts                        # alerts for the default place
weather-planner alerts --json
weather-planner alerts --write                # and put them in the calendar
weather-planner sky 2026-12-22 2027-01-01     # the sky where you are (see follow), in local time
weather-planner sky 2026-12-22 --place home --no-twilight
weather-planner sky 2026-12-22 --twilight civil,nautical,astronomical
weather-planner sky 2026-12-22 2027-01-01 --write   # and put it in the calendar
weather-planner sky 2026-12-22 2027-01-01 --place home --clear   # gone from home
```

Of the twilights, only civil dawn and dusk are given unless the
configuration says otherwise: `twilight: [civil, nautical]` at the top
level, or in a place (an anchorage, where nautical twilight matters);
`--twilight nautical,astronomical` or `--no-twilight` on the command line
overrides both.

`sky` takes the dates in this computer's timezone, or `--tz`. With
`--write`, the place's sky events on those dates are replaced by the
ones computed, so a rerun adds nothing twice. Having left a place early,
`--clear` deletes its sky events on the dates given, without writing new
ones. The sky is not on the hourly timer; run it for the days ahead
whenever you move.

## Configuration

`~/.config/weather-planner/config.yaml`:

```yaml
config_section: weather  # a section in the calendaring-config file; default: its default section
default_place: home
units: {wind: kn}          # display unit for wind: m/s (default), kn, km/h or bft
places:
  home:
    position: [60.39, 5.32]
    forecast_point: [60.35, 5.10]   # optional, defaults to position
    shelter: {N: 0.9, NE: 0.8, E: 0.5, S: 0.0}   # 0 = open, 1 = fully sheltered
    # parsed, but not used yet:
    swell_exposure: ["150-240"]     # directions swell can reach the place from
    comfortable_with: fine in strong northerlies
    holding: good
    depth: 4.5
```

Times are UTC. Wind, gusts and waves in a row are the maxima over its
period; `eff` is the worst effective gust (see below). `--json` is always
in m/s, whatever the display unit. `--json` includes the units and the grid points that the forecast and
marine models actually used.

Shelter values are matched to the nearest compass point within 22.5°.
Directions without a value count as open, so a missing value errs towards an
alert.

## Alerts

Alerts are checked for the place given on the command line or, without
one, for every place in `watch` (default: the default place). A place
may list the alerts that apply to it; without such a list all of them do.
An empty list makes a run remove the place's remaining items from the
calendar, e.g. after leaving it.

```yaml
watch: [boat, home]
places:
  boat: {position: [43.21, 27.87], alerts: [frost]}
  home: {position: [59.96, 10.88], alerts: [rain, frost]}
  old-harbour: {position: [43.19, 27.92], alerts: []}
alerts:
  rain: {rain: 1 mm}
  frost: {temperature_below: 0}
```

A name in `watch` or in a place's list may be given only once. If one
place's forecast fails, the others are still checked and written, and
the run exits with 1. The place's own items stay as they are.

Missing data is not good weather. When the ensemble forecast (for `rain`),
the marine forecast (for `waves`) or the Kp forecast (for `aurora`) cannot be
fetched, or any forecast lacks data for some hours or altogether, the alerts
that can be decided without it still are: one bad hour in a window is enough
for an alert, and one condition known to fail is enough for none. The rest
are named, with the times and the reason, in a `NOT CHECKED` line, and under
`not_checked` with `--json`; their items from earlier runs stay in the
calendar at those times. Such a run also exits with 1, so the systemd service
shows as failed; the timer still starts the next run.

Once a place has been without one of its forecasts, the main one included, or
some of the data in it, for 6 hours, `alerts --write` also puts a
`NOT CHECKED` event at the place. It goes away when the alerts have been
checked again. No alert may be called `not-checked`.

If the marine model has the `forecast_point` on land, the event stays until you
move the point. A `horizon` longer than a forecast reaches gives no such
notice: about 8 days for waves, 14 for rain, 15 for the rest of the weather,
and 1.5 to 3 for the aurora.

### Following the calendar

The places in `watch` stay put, like a boat left in a marina. For the
user, who travels, `follow` lets the calendar say where they will be:

```yaml
default_place: home          # where the user is before the first move found
follow:
  alerts: [rain, snow]       # the alerts that go with the user
  snap: 25 km                # a point this close to a configured place is that place (default 25 km)
  min_stay: 3h               # shorter stays are stops on the way (default 3h)
```

Every event with a `GEO` (weather-planner's own excepted) is a move: when
it ends, the user is at that point. So each leg of a trip should carry
its destination's GEO, the last one where the user stays, not the
airport. A point within `snap` of a configured place (other than those
in `watch`: a boat at the place stays its own) is that place, so
an errand in town is no move; one further from all of them becomes a
place of its own, named after the destination in the event's `LOCATION`
(the part after `->` or `→`, if any). A stay shorter than `min_stay`, from
arriving to the start of the next leg, counts as still being at the
previous place. The calendar is read back 90 days
for the move that brought the user to where they are.

Each place on the itinerary within the alerts' horizon gets the `follow`
alerts (or, for a configured place, its own `alerts` list: an aurora at
Kp 2 is worth an alert in Tromsø, not in Oslo), cut to the time the user
is there; a task still falls due before
the alert, at the previous place, which is the point of it. A place both
watched and on the itinerary gets both sets of alerts. With `follow`,
`watch` no longer defaults to the default place, and `sky` without
`--place` follows the itinerary too.

An all-day event with a GEO is a stay from its first day; a recurring
one is a move at each occurrence.

`sky --write` without `--place` also deletes its sky events on those
dates from wherever the itinerary no longer puts the user, so a changed
or cancelled trip takes its sunrises along.

Not handled yet:

* **A one-way trip that was really a round trip.** Any event with a GEO
  further than `snap` from where the user is counts as going there, until
  the next event with a GEO. A concert or a day trip 40 km away with no
  "back home" event moves the user (alerts, sky and all) to the concert
  hall for days. `min_stay` cannot help, since it only drops a stop that
  another move follows. Until this is settled, give such an event no
  GEO, or add the trip home. Ideas: an event shorter than `min_stay`
  with no move in the next day counts as a round trip; or only events
  marked as travel (a category) count as moves.
* **A trip removed from the calendar** leaves the alerts already written
  for its places until they pass.

With several places, `--json` gives `{"places": [{"place": ..., "alerts":
[...], "not_checked": [...]}, ...]}`; with one, that place's object as before.

```yaml
horizon: 48h                  # how far ahead to look; default for all alerts
alerts:
  strong-wind:
    effective_gust: 25 kn     # gust after this place's shelter
    task: prepare for strong winds
    lead: 6h                  # the task is due this long before the alert starts
  rain:
    rain: 1 mm                # per window (default 3h) ...
    probability: 0.6          # ... in at least 60% of the ensemble members
    task: close hatches, take in the laundry
    lead: 2h
    event: false              # a task only, no event
  frost:
    temperature_below: 0
    event: frost              # the event's summary instead of a generated one
    horizon: 4d
```

Conditions, all of which must hold within a window (make two alerts for
"either"): `wind`, `gust`, `effective_gust` (a number in m/s, or with a
unit: `25 kn`, `90 km/h`, `7 bft` meaning force 7 or more), `rain` (mm,
with `probability`, default 0.5), `temperature_below`, `temperature_above`
(°C), `cape` (J/kg), `waves` (significant wave height in m, from the
marine forecast at the place's `forecast_point`), `sunshine` (hours of
sunshine in the window, e.g. `2h` or `90m`), `snow` (cm of snowfall in
the window), `cloud_cover_below` (per cent; a clear sky), `sun_below`
(degrees: the sun no higher than this all through the window; `-6`,
`-12` and `-18` are the ends of civil, nautical and astronomical
twilight) and `aurora` (the planetary K-index, 0-9, from NOAA's
three-day forecast). Thresholds are inclusive. Like the temperature,
`cloud_cover_below` holds when any hour of the window is clear enough
(in the `worst`-th clearest model), unless `mean` averages the window.

Settings: `window` (1h-24h, default 3h), `horizon` (up to 16d), `lead`,
`event` (true by default, false, a summary, or a mapping of properties),
`task` (a summary, or a mapping of properties with a `summary`; no task
without it), `worst`, `mean` (true: the mean over the window of the
wind, gust, temperature or CAPE conditions instead of the worst hour,
e.g. a whole day's mean temperature with `window: 24h`, or the mean
cloud cover), and
`direction`: a sector such as `135-225` or `315-45`, clockwise and
inclusive, outside which wind (for `wind`, `gust` and `effective_gust`)
and waves (for `waves`, by the wave direction) do not count; with
`mean`, an hour of wind from outside the sector counts as calm.

A `mean`, `sunshine` or `snow` alert only looks at whole windows: one cut short
by the horizon or the end of the forecast does not count, since part of
a day says little about its mean. Such an alert reports no wind
direction.

For a harbour, put `forecast_point` out at sea and alert on the waves
outside that make the harbour uncomfortable. The one point serves the
wind as well, which out there is a bit stronger than inside: an alert
errs towards coming. The marine model's grid is coarse; when its point
falls on land there are no waves, and `alerts` reports the waves alerts
as not checked.

```yaml
alerts:
  easterly-waves:
    waves: 3 m
    direction: 45-135
    task: double the mooring lines
    lead: 6h
```

Given as a mapping, `event` and `task` set other iCalendar properties of
the items as well, such as `priority` or `class`. They are written when
the item is created and not touched afterwards, so a priority changed in
the calendar is kept (and a changed configuration reaches new items only).
The properties weather-planner manages itself (`dtstart`, `due`,
`categories` and the like) cannot be set. YAML anchors save repeating them:

```yaml
alerts:
  strong-wind:
    effective_gust: 25 kn
    task: &task {summary: prepare for strong winds, priority: 3}
  rain:
    rain: 1 mm
    task: {<<: *task, summary: take in the laundry}
    event: {summary: rain, class: PRIVATE}   # an event mapping without a summary gets the generated one
```

The forecast models disagree. Each condition looks at the `worst`-th worst
model: 1 (the default) alerts if any model says so, 2 ignores the single
most pessimistic model, and so on. With fewer models than that, the least
bad one counts. The marine forecast has only one model, so `worst` does
not apply to `waves`. For `mean`, `sunshine` and `snow`, each hour takes the
`worst`-th worst model, and those hours are averaged or summed; for
`sunshine` the worst model is the sunniest one, so `worst: 2` ignores
the sunniest, and for `cloud_cover_below` the worst model is the
clearest. The effective gust combines the `worst`-th strongest gust
with the `worst`-th least sheltered direction, even when they come from
different models. Rain is taken from the ensemble instead, as the share of
members with more than the given amount in the window.

The aurora needs the dark and a clear sky as much as a high Kp. Under the
auroral oval (northern Scandinavia, Iceland, Alaska) Kp 2 or 3 will often
do; further south it takes more. Kp is given per three hours, like the
default window:

```yaml
alerts:
  aurora:
    aurora: 2
    sun_below: -12            # dark enough
    cloud_cover_below: 30
    mean: true                # the window's mean cloud cover
    worst: 2
    horizon: 3d               # as far as the Kp forecast goes
```

Consecutive windows that meet the conditions merge into one alert, which
reports the worst values. Windows sit on a fixed grid of their own length
(a 3h window starts at 00, 03, 06, ... UTC), so an alert spans whole
windows, starting with the one that holds the current time.

### In the calendar

`alerts --write` writes to the calendars of the section of the
calendaring-config file that `config_section` names: events to the first calendar that takes events,
tasks to the first that takes tasks. They may well end up in different
calendars.
Events are transparent (free time), span
the alert, and are named after it; tasks are due `lead` before it starts.
Both carry the category `weather-planner`.

Each run brings the calendar in step with the latest forecast. An item is
the same alert as before when it is at the same place (`LOCATION` is the
place's name, `GEO` its position, and a `GEO` more than 5 km off is another
place), was written for the same alert name and overlaps in time; it is updated in place. Items for alerts that are gone
are deleted, if they lie wholly in the future and, for tasks, are still
open; not when the alert could not be checked. Completed and cancelled tasks are never touched, and a deadline that
was moved after weather-planner set it is kept. When weather-planner
moves a deadline, a task's `DTSTART` (if any) moves along with it. An
alert that has begun keeps its start, and its task its deadline.

A closed task only holds back a new one while it overlaps the alert, and an
event deleted by hand comes back on the next run while the alert lasts.

Sky events (`sky --write`) carry the category too, but are kept apart from
the alerts by an `X-PYCAL-WEATHER-PLANNER-SKY` property naming the kind of
event; an alert run never touches them, and a `sky --write` run only
replaces the place's sky events on the dates it was given.

Why it works this way is in
[docs/design/CALENDAR_SYNC.md](docs/design/CALENDAR_SYNC.md).

Not handled here, on purpose:

* **Task deadlines at awkward hours.** A task due at 03:00 is a
  general calendar problem, not a weather problem, so it belongs in
  the calendar system (plann has the "panic planning mode",
  combined with a recurring "bedtime" event it will give a warning if
  some task should be done before bedtime). weather-planner must instead tolerate the user
  (or the calendar system) moving deadlines and priorities of the
  tasks it creates.
* **Cancelled tasks and events,** e.g. the user cancelling a task because the
  forecast wasn't that bad, followed by a forecast that got worse. Left for
  a later release, if ever.

## Licence

AGPL-3.0-or-later

That's for the software itself.  As noted above, the software depends on Open-Meteo, and commercial usage requires a subscription with Open-Meteo.
