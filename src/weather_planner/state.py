"""Since when each place has been without each of its forecasts, kept between runs.

The calendar holds all else there is to remember, but not this: a run that
fails has nothing to write there, and what it would write is seen by the
user.  The file only exists while a forecast is failing.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

Failing = dict[str, dict[str, datetime]]  # by place name and forecast, since when it has failed


def failing_path() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state"
    return Path(base) / "weather-planner" / "failing.json"


def load_failing() -> Failing:
    """What was remembered; an unreadable file or entry counts as none."""
    try:
        data = json.loads(failing_path().read_text())
    except (OSError, ValueError):
        return {}
    failing: Failing = {}
    for place, sources in data.items() if isinstance(data, dict) else ():
        for source, stamp in sources.items() if isinstance(sources, dict) else ():
            try:
                since = datetime.fromisoformat(stamp)
            except (TypeError, ValueError):
                continue
            if since.tzinfo is not None:
                failing.setdefault(place, {})[source] = since
    return failing


def save_failing(failing: Failing) -> None:
    """Remember *failing* instead of what was there; raises OSError."""
    path = failing_path()
    if not failing:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {place: {s: t.isoformat() for s, t in sources.items()} for place, sources in failing.items()}
    new = path.with_suffix(".tmp")
    new.write_text(json.dumps(data))
    new.replace(path)
