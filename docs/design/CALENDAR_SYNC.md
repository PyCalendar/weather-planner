# Calendar sync: design decisions

How `weather-planner alerts --write` keeps the calendar in step with the
forecast, and why it is built this way. The code is in
`src/weather_planner/calendar.py`; the user-facing rules are in the README
("In the calendar").

## The problem

The tool runs unattended (hourly, from a systemd timer), and every run sees a
new forecast. An alert from the last run may now start an hour later, last
longer, have gone away, or be split in two. Meanwhile the user may have
completed the task, moved its deadline or changed its priority, or another
calendar client may have rewritten the item. The calendar has to end up
showing the current forecast without:

* piling up duplicates,
* deleting and recreating an item every time a number changes, which loses
  the user's edits and triggers change notifications,
* undoing what the user did.

## The calendar is the state

weather-planner keeps no local database of what it wrote. Everything it needs
to find its items again is stored in the items themselves. A local cache would
go stale as soon as the user edits or deletes an item, would not be shared
between machines, and would be lost together with the laptop. The calendar is
already synchronised and backed up.

There is one exception, `~/.local/state/weather-planner/failing.json`: since
when each place has been without each of its forecasts, or data in it. A run
that fails has nothing to write in the calendar, where the user would see it,
and nothing there tells when the last good run was, since a run that changes
nothing writes nothing. The file is gone as soon as all forecasts are back.
Losing it only delays a notice; when it cannot be written, the notice comes at
once instead.

## Identity: random UIDs, matched by key and overlap

A UID derived from the alert (place, alert name, start time) looks attractive,
since a run could then find "its" item by UID. But the start time moves between
runs, so a moved alert would get a new UID: the old item would be deleted and a
new one created. That is exactly the churn we want to avoid. A UID without the
start time (place and alert name only) cannot tell two separate gales in the
same 48 hours apart.

So a UID is random (`weather-planner-<place>-<alert>-<uuid4>`, readable only
for debugging) and is never used for matching. Instead, an existing item
belongs to a new alert when:

* it is at the same place: `LOCATION` is the place's name, and `GEO`, if
  present, is within 5 km of the place's position,
* its key (`X-PYCAL-WEATHER-PLANNER`, below) is the alert's name, and
* its stored span overlaps the alert's span.

Each existing item is matched at most once. When a match is found, the item is
updated in place and keeps its UID.

## The X-properties

iCalendar allows private `X-` properties, and CalDAV servers are required to
store them. They are named in the vendor style RFC 5545 suggests, with
`X-PYCAL-` for the pycalendar family of packages that weather-planner is an
example application of (a registry of the `X-PYCAL-` properties is
planned). weather-planner uses three (the place is in `LOCATION` and `GEO`):

| property | value | why it is needed |
|---|---|---|
| `X-PYCAL-WEATHER-PLANNER` | `<alert>` | The rule the item was written for. Together with the category it marks an item as weather-planner's. The category alone cannot do that: it is a user-visible label the user may also put on their own items (the author's project category is literally `weather-planner`). The place is not part of the key; it is the standard `LOCATION` (the place's name) and `GEO` (its position), which the calendar clients show and understand. |
| `X-PYCAL-WEATHER-PLANNER-START`, `-END` | the alert's span, ISO 8601 UTC | Overlap matching needs the span. A task has no span of its own, only a deadline (`DUE` = start − lead), and once the user moves the deadline even the start cannot be worked out from it. An event's `DTSTART`/`DTEND` may be edited by the user, and the start is held fixed once the alert has begun (below), so they are not a reliable record either. Storing the span explicitly gives tasks and events the same matching rule. |
| `X-PYCAL-WEATHER-PLANNER-DUE` | the deadline weather-planner last wrote | Tells a deadline the user (or a planner like plann) moved apart from one weather-planner set. If `DUE` still equals this instant, the tool may move it along with the alert. If not, it has been moved by someone else and is left alone. It is compared as an instant, not as a string, because clients re-serialise `DUE` in local time with a `TZID`. |

**Risk:** editing `LOCATION` (or moving `GEO` far away) detaches an item from
its place. It is then no longer ours: it is neither updated nor deleted, and
the next run creates a new one. The same happens when the place's configured
position is changed by more than 5 km, or its name changed: the old items are
no longer at the place. Matching on `GEO` alone would survive such an
edit but not two places close to each other, so both are checked.

The category `weather-planner` is set as well. It is for the user (to see or
filter what the tool made), and it narrows the search the tool runs to find
its own items. The place (`LOCATION`, `GEO`), the key and the span then decide.

**Risk:** a server or client that drops unknown `X-` properties breaks the
matching. Every run would then see no items of its own, create new ones, and
never delete the old ones. Xandikos and Radicale keep them. Some groupware
servers are known to drop other properties (Zimbra drops `RELATED-TO`), so
this should be watched when supporting more backends.

## Windows on a fixed grid, and a start that holds

Alerts are evaluated in windows (default 3h). The windows sit on a fixed UTC
grid, at multiples of the window length since the epoch. If windows were
aligned to the time of the run instead, the reported span would shift by up
to window − 1 hours from one hourly run to the next, and rain totals would
cover different hours each time, so a probability could flap across its
threshold.

A run evaluates from the window that holds the current time. Once an alert
has begun, a later run therefore sees it starting at the current window. A
matched item whose stored start is already in the past keeps that start, and
the task keeps its deadline. Otherwise both would creep forward every few
hours, and an overdue "prepare for …" task would never look overdue.

## What is updated, what is deleted

* **Matched events** get summary, description, span and `TRANSP` rewritten
  when they differ. Events are `TRANSPARENT` (free time): a weather alert is
  information, not a commitment that should block the user's free/busy.
* **Matched open tasks** get summary, description and span rewritten, and the
  deadline only while the user has not moved it. A `DTSTART` set on the
  task (by the user or a planner like plann) moves along with the deadline,
  keeping its distance to it and its time zone; a date-only one is left
  alone. Priority and other properties configured for the task are set when
  it is created only, so a priority the user (or plann) changes is never
  overwritten; the same goes for an event's configured properties. The
  price: a changed configuration reaches new items only.
* **Closed tasks** (`STATUS:COMPLETED`/`CANCELLED`, a `COMPLETED` property, or
  `PERCENT-COMPLETE:100`) are never touched. They hold back a new task only
  while they overlap the alert.
* **Unmatched items** whose span lies wholly in the future are deleted, open
  tasks included. Items that have started, or are in the past, stay as
  history.
* **Items of a rule that could not be evaluated**, because a forecast it needs
  could not be fetched or lacks data, are not deleted where they overlap the
  windows left open, and one that is updated keeps the part of its span that
  lies in them. No alert then means no answer, not good weather.

Since the tool runs unattended, a warning on stderr would only reach the
journal. The rules not evaluated are therefore also named in an event at the
place, matched like an alert's, with the reserved key `not-checked`. It covers
the time not evaluated, as far as the rule applies there (the user may be
leaving). Where that reaches the horizon, which moves with the clock, the event
lasts to the end of that day instead, or every run would rewrite it. It is the
one item that is deleted after it has begun: once the rules are evaluated
again, it is wrong. A marine grid point on land never gets better by itself,
so there the event stays, and its text says why and what to do. A run for all
places deletes such events at places no longer in the configuration (nor on the
itinerary); other items there are left alone.

An hour offline, or one odd answer, is common and no news. The event therefore
comes only when the same forecast has failed, or lacked data the alerts need,
in every run for 6 hours; a good answer starts the count afresh. The items are
kept, and the run exits with 1, from the first failure.

A notice that is always there is soon ignored, so there is none for windows
beyond the usual reach of a forecast (the Kp forecast ends within three days,
whatever the horizon). Items there are still kept.

When the main forecast cannot be fetched, nothing at the place is evaluated,
and its items are left alone. The other forecasts are not asked for then, so
their counts go on. With `follow`, a calendar that cannot be read ends the run
before any forecast is asked for; that counts as a failure of the main one, for
the places known without the calendar.

Deleting an open task whose alert vanished also deletes whatever the user
changed on it (priority, notes, a moved deadline). That is a known open
question, to be raised as an issue: options are to keep tasks the user
touched, or to require an alert to be gone on two runs in a row.

No `VALARM` is added: notification is left to the user's calendar client or
task planner.

## Which calendar

The `config_section` setting names a section of the shared calendaring-config file.
Without it, the default section is used. Events go to the first calendar
(in the order calendaring lists them) that takes events, tasks to the first
that takes tasks. They need not share a calendar: some servers, and some
groupware, keep them apart.

"First" is a guess, and it moves if calendars are added or reordered, or
the server lists them in another order. Only the place for *new* items
moves with it: our items are looked for in every calendar of the section that
takes that kind, and updated or deleted where they are. There is deliberately
no setting to name a calendar. A section with an unreachable backend is an
error, rather than a reason to silently pick another calendar.

## Alternatives not taken

* **Deterministic UIDs:** they churn when the start moves (above).
* **Linking task and event with `RELATED-TO`:** it would help clients show
  them together, but matching does not need it, and not every server keeps it.
* **Rewriting everything on each run** (delete all of ours, add afresh):
  simplest, but it throws away every user edit and notifies on every run.
