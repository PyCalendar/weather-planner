"""The planetary K-index (Kp) forecast of NOAA's Space Weather Prediction Center, for aurora alerts.

Kp (0-9) measures the disturbance of the Earth's magnetic field over a
three-hour period, in UTC from midnight.  The higher it is, the further from
the poles the aurora reaches: under the auroral oval (northern Norway,
Iceland, northern Alaska) Kp 2-3 often does; further south it takes more.
The forecast covers three days, the observed and estimated values of the
past few days included.  NOAA's data is in the public domain.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

KP_FORECAST_URL = "https://services.swpc.noaa.gov/products/noaa-planetary-k-index-forecast.json"
PERIOD = timedelta(hours=3)


@dataclass
class KpForecast:
    periods: list[tuple[datetime, float]]  # each three-hour period's start (UTC) and its Kp

    def max_in(self, start: datetime, end: datetime) -> float | None:
        """The highest Kp of the periods overlapping [start, end), or None when none is known."""
        values = [kp for t, kp in self.periods if t < end and start < t + PERIOD]
        return max(values) if values else None


def parse_kp(data: Sequence[Any]) -> KpForecast:
    """Parse SWPC's JSON: a list of {"time_tag", "kp", ...}, or (its older form) of rows after a header row."""
    periods = []
    for row in data:
        if isinstance(row, dict):
            tag, kp = row.get("time_tag"), row.get("kp")
        elif isinstance(row, list) and len(row) >= 2:
            tag, kp = row[0], row[1]
        else:
            raise ValueError("unexpected Kp forecast from SWPC")
        try:
            value = float(kp)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue  # the header row, or a missing value
        t = datetime.fromisoformat(str(tag).replace(" ", "T"))
        periods.append((t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t, value))
    if not periods:
        raise ValueError("no Kp values in SWPC's forecast")
    return KpForecast(periods)


def fetch_kp(session: Any | None = None, timeout: float = 30.0) -> KpForecast:
    """The current Kp forecast; raises ValueError when it cannot be had."""
    if session is None:
        import niquests

        session = niquests.Session()
    try:
        response = session.get(KP_FORECAST_URL, timeout=timeout)
        response.raise_for_status()
        data = response.json()
    except Exception as e:  # network, HTTP or JSON: all mean no forecast
        raise ValueError(f"the Kp forecast from SWPC: {e}") from e
    if not isinstance(data, list):
        raise ValueError("unexpected Kp forecast from SWPC")
    return parse_kp(data)
