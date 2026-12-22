from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from weather_planner.alerts import evaluate, nth_worst, wave_data_warning
from weather_planner.config import AlertRule, parse_alert
from weather_planner.openmeteo import Ensemble, Forecast, Marine
from weather_planner.places import parse_place
from weather_planner.swpc import KpForecast, parse_kp

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
OPEN = parse_place("open", {"position": [0, 0]})
NORTH_SHELTERED = parse_place("bay", {"position": [0, 0], "shelter": {"N": 0.9}})


def forecast(hours: int = 24, **models: dict[str, Any]) -> Forecast:
    """Models given as {variable: constant or list}; wind speed defaults to 1, direction to N."""
    out: dict[str, dict[str, list[float | None]]] = {}
    for name, variables in models.items():
        series = {"wind_speed_10m": 1.0, "wind_direction_10m": 0.0, **variables}
        out[name] = {k: list(v) if isinstance(v, list) else [v] * hours for k, v in series.items()}
    return Forecast(times=[T0 + timedelta(hours=h) for h in range(hours)], grid_point=(0, 0), models=out)


def rule(**data: Any) -> AlertRule:
    return parse_alert("test", data, horizon=timedelta(hours=48))


def test_nth_worst() -> None:
    assert nth_worst([1, 5, None, 3], 1) == 5
    assert nth_worst([1, 5, None, 3], 2) == 3
    assert nth_worst([1, 5, None, 3], 2, highest=False) == 3
    assert nth_worst([1, 5], 3) == 1  # fewer models than N: the least bad one
    assert nth_worst([None, None], 1) is None


def test_effective_gust_combines_worst_gust_with_least_sheltered_direction() -> None:
    fc = forecast(
        a={"wind_gusts_10m": 20.0, "wind_direction_10m": 0.0},  # strong, but from the sheltered north
        b={"wind_gusts_10m": 10.0, "wind_direction_10m": 180.0},  # weaker, from the open south
    )
    [alert] = evaluate(rule(effective_gust=15), NORTH_SHELTERED, fc, None, T0)
    assert alert.values["effective_gust"] == pytest.approx(20)
    assert alert.direction == 180
    # second worst: 10 m/s gust with the second least shelter (0.9) -> 1 m/s
    assert evaluate(rule(effective_gust=0.5, worst=2), NORTH_SHELTERED, fc, None, T0)[0].values[
        "effective_gust"
    ] == pytest.approx(1)
    assert evaluate(rule(effective_gust=15, worst=2), NORTH_SHELTERED, fc, None, T0) == []


def test_worst_n_ignores_one_outlier_model() -> None:
    fc = forecast(a={"wind_gusts_10m": 30.0}, b={"wind_gusts_10m": 10.0}, c={"wind_gusts_10m": 12.0})
    assert evaluate(rule(gust=20), OPEN, fc, None, T0)
    assert not evaluate(rule(gust=20, worst=2), OPEN, fc, None, T0)


def test_consecutive_windows_merge_and_gaps_split() -> None:
    gusts = [5.0] * 24
    for h in (2, 3, 4, 5, 11):  # gusts are stamped at the end of their hour
        gusts[h] = 25.0
    fc = forecast(a={"wind_gusts_10m": gusts})
    alerts = evaluate(rule(gust=20, task="reef", lead="2h"), OPEN, fc, None, T0)
    assert [(a.start, a.end) for a in alerts] == [
        (T0, T0 + timedelta(hours=6)),
        (T0 + timedelta(hours=9), T0 + timedelta(hours=12)),
    ]
    assert alerts[0].task == "reef"
    assert alerts[0].task_due == T0 - timedelta(hours=2)


def test_horizon_limits_the_search() -> None:
    gusts = [5.0] * 24
    gusts[20] = 25.0
    fc = forecast(a={"wind_gusts_10m": gusts})
    assert evaluate(rule(gust=20), OPEN, fc, None, T0)
    assert not evaluate(rule(gust=20, horizon="12h"), OPEN, fc, None, T0)


def test_windows_start_at_the_current_hour() -> None:
    fc = forecast(a={"wind_gusts_10m": 25.0})
    [alert] = evaluate(rule(gust=20, horizon="6h"), OPEN, fc, None, T0 + timedelta(minutes=40))
    assert alert.start == T0
    assert alert.end == T0 + timedelta(hours=6)


def test_all_conditions_must_hold() -> None:
    fc = forecast(a={"wind_gusts_10m": 25.0, "temperature_2m": 5.0})
    assert evaluate(rule(gust=20), OPEN, fc, None, T0)
    assert not evaluate(rule(gust=20, temperature_below=0), OPEN, fc, None, T0)


def test_temperature_below_uses_the_coldest_models() -> None:
    fc = forecast(a={"temperature_2m": -3.0}, b={"temperature_2m": 2.0})
    [alert] = evaluate(rule(temperature_below=0), OPEN, fc, None, T0)
    assert alert.values["temperature_below"] == -3
    assert not evaluate(rule(temperature_below=0, worst=2), OPEN, fc, None, T0)


def test_temperature_above_and_cape() -> None:
    fc = forecast(a={"temperature_2m": 30.0, "cape": 1500.0})
    [alert] = evaluate(rule(temperature_above=25, cape=1000), OPEN, fc, None, T0)
    assert alert.values == {"temperature_above": 30, "cape": 1500}


def ensemble(per_member_hourly: list[float], hours: int = 24) -> Ensemble:
    return Ensemble(
        times=[T0 + timedelta(hours=h) for h in range(hours)],
        grid_point=(0, 0),
        members={"precipitation": [[p] * hours for p in per_member_hourly]},
    )


def test_rain_uses_ensemble_probability_over_the_window() -> None:
    fc = forecast(a={})
    # 0.4 mm/h is 1.2 mm per 3-hour window: 3 of 4 members exceed 1 mm
    ens = ensemble([0.4, 0.4, 0.4, 0.0])
    [alert] = evaluate(rule(rain=1, probability=0.7), OPEN, fc, ens, T0)
    assert alert.values["rain"] == pytest.approx(0.75)
    assert not evaluate(rule(rain=1, probability=0.8), OPEN, fc, ens, T0)
    # a 1-hour window holds only 0.4 mm
    assert not evaluate(rule(rain=1, window="1h"), OPEN, fc, ens, T0)


def test_rain_without_ensemble_is_an_error() -> None:
    with pytest.raises(ValueError, match="ensemble"):
        evaluate(rule(rain=1), OPEN, forecast(a={}), None, T0)


def test_summary() -> None:
    fc = forecast(a={"wind_gusts_10m": 16.0, "wind_direction_10m": 180.0})
    [alert] = evaluate(rule(effective_gust="25 kn"), OPEN, fc, None, T0, wind_unit="kn")
    assert alert.summary == "test: gusts to 31 kn from S (after shelter)"
    [alert] = evaluate(rule(gust=10, event="Blows"), OPEN, fc, None, T0)
    assert alert.summary == "Blows"
    [alert] = evaluate(rule(gust=10, event=False, task="x"), OPEN, fc, None, T0)
    assert alert.summary is None
    assert alert.describe("bft") == "test: gusts to 7 bft from S"


@pytest.mark.parametrize(
    ("name", "conditions", "summary"),
    [
        ("gusts", {"gust": 10}, "gusts to 31 kn from S"),
        ("CAPE", {"cape": 100}, "CAPE to 500 J/kg"),
        ("cape-high", {"cape": 100}, "cape-high: CAPE to 500 J/kg"),
        ("gale", {"gust": 10}, "gale: gusts to 31 kn from S"),
    ],
)
def test_summary_without_redundant_name(name: str, conditions: dict[str, Any], summary: str) -> None:
    fc = forecast(a={"wind_gusts_10m": 16.0, "wind_direction_10m": 180.0, "cape": 500.0})
    [alert] = evaluate(parse_alert(name, conditions, horizon=timedelta(hours=48)), OPEN, fc, None, T0, "kn")
    assert alert.summary == summary


def test_direction_only_counts_models_with_wind_from_the_sector() -> None:
    fc = forecast(
        a={"wind_speed_10m": 9.0, "wind_direction_10m": 0.0},  # strong, but northerly
        b={"wind_speed_10m": 4.0, "wind_direction_10m": 190.0},  # southerly
    )
    [alert] = evaluate(rule(wind=3, direction="135-225"), OPEN, fc, None, T0)
    assert alert.values["wind"] == pytest.approx(4)
    assert alert.direction == 190
    assert evaluate(rule(wind=5, direction="135-225"), OPEN, fc, None, T0) == []
    # no model from the sector at all: no alert
    assert evaluate(rule(wind=1, direction="90-100"), OPEN, fc, None, T0) == []


def test_direction_with_worst_ignores_a_lone_in_sector_outlier() -> None:
    fc = forecast(
        a={"wind_speed_10m": 8.0, "wind_direction_10m": 0.0},  # the outlier, from the north
        b={"wind_speed_10m": 6.0, "wind_direction_10m": 180.0},
        c={"wind_speed_10m": 6.0, "wind_direction_10m": 190.0},
    )
    assert evaluate(rule(wind=5, direction="315-45"), OPEN, fc, None, T0)
    assert evaluate(rule(wind=5, direction="315-45", worst=2), OPEN, fc, None, T0) == []


@pytest.mark.parametrize("minutes", [0, 50, 110, 170])
def test_windows_sit_on_a_fixed_grid_whatever_the_time_of_the_run(minutes: int) -> None:
    gusts = [0.0] * 6 + [30.0] * 4 + [0.0] * 14  # stamped 06-09: the hours 05:00-09:00
    fc = forecast(a={"wind_gusts_10m": gusts})
    now = T0 + timedelta(hours=3, minutes=minutes)  # all within the 03-06 window
    [alert] = evaluate(rule(gust=20, window="3h"), OPEN, fc, None, now)
    assert (alert.start, alert.end) == (T0 + timedelta(hours=3), T0 + timedelta(hours=9))


def marine(
    heights: float | list[float | None], directions: float | list[float | None] = 90.0, hours: int = 24
) -> Marine:
    def series(v: float | list[float | None]) -> list[float | None]:
        return list(v) if isinstance(v, list) else [v] * hours

    return Marine(
        times=[T0 + timedelta(hours=h) for h in range(hours)],
        grid_point=(0, 0),
        values={"wave_height": series(heights), "wave_direction": series(directions)},
    )


def test_waves_alert_from_the_marine_forecast() -> None:
    heights: list[float | None] = [1.0] * 24
    heights[7] = 3.4  # 06:00-09:00 window
    [alert] = evaluate(rule(waves="3 m"), OPEN, forecast(a={}), None, T0, marine=marine(heights))
    assert (alert.start, alert.end) == (T0 + timedelta(hours=6), T0 + timedelta(hours=9))
    assert alert.values["waves"] == pytest.approx(3.4)
    assert alert.direction == 90
    assert alert.describe() == "test: waves to 3.4 m from E"


def test_waves_direction_filters_on_wave_direction() -> None:
    fc = forecast(a={})  # wind from the north does not matter for waves
    assert evaluate(rule(waves=3, direction="45-135"), OPEN, fc, None, T0, marine=marine(3.5, 90.0))
    assert not evaluate(rule(waves=3, direction="45-135"), OPEN, fc, None, T0, marine=marine(3.5, 270.0))


def test_waves_need_the_marine_forecast() -> None:
    with pytest.raises(ValueError, match="marine"):
        evaluate(rule(waves=3), OPEN, forecast(a={}), None, T0)


def test_waves_threshold_in_metres_only() -> None:
    assert rule(waves="2.5 m").conditions["waves"] == 2.5
    with pytest.raises(ValueError, match="expected a number in m"):
        rule(waves="3 ft")


def test_consecutive_wave_windows_merge_keeping_the_highest_and_its_direction() -> None:
    heights: list[float | None] = [1.0] * 24
    directions: list[float | None] = [90.0] * 24
    heights[1], heights[4], directions[4] = 3.2, 3.8, 120.0  # windows 00-03 and 03-06
    [alert] = evaluate(rule(waves=3), OPEN, forecast(a={}), None, T0, marine=marine(heights, directions))
    assert (alert.start, alert.end) == (T0, T0 + timedelta(hours=6))
    assert alert.values["waves"] == pytest.approx(3.8)
    assert alert.direction == 120


def test_mixed_rule_reports_wind_direction_and_needs_both() -> None:
    fc = forecast(a={"wind_gusts_10m": 20.0, "wind_direction_10m": 270.0})
    [alert] = evaluate(rule(gust=15, waves=3), OPEN, fc, None, T0, marine=marine(3.5, 90.0))
    assert alert.direction == 270
    assert alert.describe() == "test: gusts to 20 m/s from W, waves to 3.5 m"
    assert not evaluate(rule(gust=15, waves=3), OPEN, fc, None, T0, marine=marine(2.0))


def test_missing_wave_values_are_skipped() -> None:
    heights: list[float | None] = [None] * 24
    heights[2] = 3.5
    assert evaluate(rule(waves=3), OPEN, forecast(a={}), None, T0, marine=marine(heights))
    assert not evaluate(rule(waves=3), OPEN, forecast(a={}), None, T0, marine=marine([None] * 24))


def test_out_of_sector_wave_reports_no_direction() -> None:
    [alert] = evaluate(rule(waves=0, direction="45-135"), OPEN, forecast(a={}), None, T0, marine=marine(3.5, 270.0))
    assert alert.direction is None


def test_wave_data_warning() -> None:
    horizon = timedelta(hours=24)
    assert wave_data_warning(marine(1.0), T0, horizon) is None
    assert "no wave data" in (wave_data_warning(marine([None] * 24), T0, horizon) or "")
    assert "ends" in (wave_data_warning(marine(1.0, hours=12), T0, horizon) or "")


def test_mean_averages_the_window_instead_of_the_worst_hour() -> None:
    temps = [-10.0] * 12 + [2.0] * 12  # mean -4
    fc = forecast(a={"temperature_2m": temps})
    [alert] = evaluate(rule(temperature_below=-3, window="24h", mean=True, horizon="24h"), OPEN, fc, None, T0)
    assert alert.values["temperature_below"] == pytest.approx(-4)
    assert alert.describe() == "test: averaging -4 °C"
    mild = forecast(a={"temperature_2m": [-10.0] * 12 + [5.0] * 12})  # mean -2.5, coldest hour -10
    assert not evaluate(rule(temperature_below=-3, window="24h", mean=True, horizon="24h"), OPEN, mild, None, T0)
    assert evaluate(rule(temperature_below=-3, window="24h", horizon="24h"), OPEN, mild, None, T0)


def test_mean_takes_the_worst_model_hour_by_hour() -> None:
    fc = forecast(a={"wind_speed_10m": [20.0, 0.0, 0.0] * 8}, b={"wind_speed_10m": [0.0, 20.0, 20.0] * 8})
    [alert] = evaluate(rule(wind=19, mean=True), OPEN, fc, None, T0)
    assert alert.values["wind"] == pytest.approx(20)


def sunny(hours: list[float], total: int = 24) -> Forecast:
    """Hours of sunshine for the hours from T0 on; Open-Meteo stamps them at the end of the hour, in seconds."""
    seconds = [0.0] + [h * 3600 for h in hours] + [0.0] * (total - len(hours) - 1)
    return forecast(total, a={"sunshine_duration": seconds})


def test_sunshine_sums_the_hours_of_sun_in_the_window() -> None:
    [alert] = evaluate(rule(sunshine="2h"), OPEN, sunny([1, 1, 0]), None, T0)
    assert (alert.start, alert.end) == (T0, T0 + timedelta(hours=3))
    assert alert.values["sunshine"] == pytest.approx(2)
    assert alert.describe() == "test: 2.0 h of sunshine per 3h"
    assert not evaluate(rule(sunshine="2h"), OPEN, sunny([1, 0.5, 0]), None, T0)
    assert not evaluate(rule(sunshine="2h"), OPEN, forecast(a={}), None, T0)  # no data: no alert


def test_mean_and_sunshine_skip_a_window_cut_short() -> None:
    # cold nights, mild days: no whole day averages below -3, but the night alone does
    temps = ([-10.0] * 10 + [3.0] * 14) * 3
    fc = forecast(72, a={"temperature_2m": temps})
    frost = rule(temperature_below=-3, window="24h", mean=True, horizon="48h")
    assert evaluate(frost, OPEN, fc, None, T0 + timedelta(hours=10)) == []  # the last window ends at 10:00
    short = forecast(10, a={"temperature_2m": -10.0})  # the forecast ends early
    assert evaluate(rule(temperature_below=-3, window="24h", mean=True), OPEN, short, None, T0) == []
    assert evaluate(rule(sunshine="1h", horizon="2h"), OPEN, sunny([1, 1, 1]), None, T0) == []


def test_mean_reports_no_direction() -> None:
    fc = forecast(a={"wind_speed_10m": 20.0, "wind_direction_10m": 180.0})
    [alert] = evaluate(rule(wind=19, mean=True), OPEN, fc, None, T0)
    assert alert.direction is None
    assert "from" not in alert.describe()


def test_snow_sums_the_snowfall_in_the_window() -> None:
    snow = [0.0, 0.5, 1.0, 0.0] + [0.0] * 20  # cm, stamped at the end of the hour
    fc = forecast(a={"snowfall": snow}, b={"snowfall": 0.0})
    [alert] = evaluate(rule(snow="1 cm"), OPEN, fc, None, T0)
    assert (alert.start, alert.end) == (T0, T0 + timedelta(hours=3))
    assert alert.values["snow"] == pytest.approx(1.5)
    assert alert.describe() == "test: 1.5 cm of snow per 3h"
    assert not evaluate(rule(snow="1 cm", worst=2), OPEN, fc, None, T0)


def test_clear_sky_from_the_cloud_cover() -> None:
    clouds = [100.0] * 3 + [10.0] * 3 + [100.0] * 18
    fc = forecast(a={"cloud_cover": clouds}, b={"cloud_cover": clouds})
    [alert] = evaluate(rule(cloud_cover_below=20, mean=True), OPEN, fc, None, T0)
    assert (alert.start, alert.end) == (T0 + timedelta(hours=3), T0 + timedelta(hours=6))
    assert alert.describe() == "test: cloud cover 10%"
    # one model's cloud is enough to spoil it with worst: 2
    cloudy = forecast(a={"cloud_cover": clouds}, b={"cloud_cover": 100.0})
    assert not evaluate(rule(cloud_cover_below=20, worst=2), OPEN, cloudy, None, T0)


H = timedelta(hours=1)
TROMSO = parse_place("tromso", {"position": [69.6492, 18.9553]})


def test_sun_below_holds_only_when_dark_all_through_the_window() -> None:
    day = datetime(2026, 12, 22, tzinfo=timezone.utc)
    fc = Forecast(times=[day + timedelta(hours=h) for h in range(24)], grid_point=(0, 0), models={"a": {}})
    alerts = evaluate(rule(sun_below=-12, horizon="24h"), TROMSO, fc, None, day)
    # in Tromsø, nautical twilight lasts from about 06:45 to 14:40 UTC on the solstice
    assert [(a.start - day, a.end - day) for a in alerts] == [(0 * H, 6 * H), (15 * H, 24 * H)]
    assert alerts[0].describe() == "test: the sun below -12°"


def test_aurora_from_the_kp_forecast() -> None:
    kp = KpForecast([(T0 + timedelta(hours=h), v) for h, v in ((0, 1.0), (3, 2.67), (6, 4.33), (9, 1.0))])
    fc = forecast(a={})
    [alert] = evaluate(rule(aurora=2.5), OPEN, fc, None, T0, kp=kp)
    assert (alert.start, alert.end) == (T0 + timedelta(hours=3), T0 + timedelta(hours=9))
    assert alert.values["aurora"] == pytest.approx(4.33)
    assert alert.describe() == "test: aurora at Kp 4.3"
    with pytest.raises(ValueError, match="Kp"):
        evaluate(rule(aurora=2.5), OPEN, fc, None, T0)


def test_kp_forecast_from_swpc() -> None:
    data = [
        {"time_tag": "2026-01-01T00:00:00", "kp": 2.0, "observed": "observed", "noaa_scale": None},
        {"time_tag": "2026-01-01T03:00:00", "kp": 3.33, "observed": "predicted", "noaa_scale": None},
    ]
    kp = parse_kp(data)
    assert kp.max_in(T0, T0 + timedelta(hours=3)) == pytest.approx(2.0)
    assert kp.max_in(T0 + timedelta(hours=2), T0 + timedelta(hours=4)) == pytest.approx(3.33)
    assert kp.max_in(T0 + timedelta(hours=6), T0 + timedelta(hours=9)) is None
