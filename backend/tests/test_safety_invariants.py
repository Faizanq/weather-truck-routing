"""Safety invariant: dangerous or unknown conditions are never shown to the driver as safe.

Each test came from an adversarial review and failed before its fix."""

from datetime import datetime, timedelta, timezone

import pytest

from routing import planner
from routing.domain.geo import haversine_mi
from routing.domain.ranking import recommend, summarize
from routing.domain.risk import RiskLevel, Weather, assess
from routing.domain.route import Route
from routing.services.weather import HourlySeries, _hours, floor_hour, ceil_hour

DEP = datetime(2026, 12, 9, 14, 0, tzinfo=timezone.utc)
L, M, H, S, NT = (RiskLevel(i) for i in range(5))


@pytest.fixture(autouse=True)
def locmem(settings):
    settings.CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}


def straight_route(lat0=38.0, lon=-100.0, n=201, step=0.0145, mph=55.0, lon_shift=0.0):
    # ~1 mi per vertex northbound
    pts = [(lat0 + k * step, lon + lon_shift) for k in range(n)]
    r = Route(points=pts, elapsed_s=[0.0] * n)
    r.elapsed_s = [m / mph * 3600 for m in r.miles]
    return r


class PointStorm:
    """Steady weather field: `bad` inside `radius_mi` of `center`, calm elsewhere, all hours."""

    name = "open-meteo"

    def __init__(self, center, radius_mi, bad: Weather):
        self.center, self.radius, self.bad = center, radius_mi, bad
        self.calm = Weather(5.0, 0.0, 0.0, 10.0)

    def series(self, points, start, end):
        hours = list(_hours(floor_hour(start), ceil_hour(end) + timedelta(hours=1)))
        out = []
        for p in points:
            w = self.bad if haversine_mi(p, self.center) <= self.radius else self.calm
            out.append(HourlySeries({h: w.wind_mph for h in hours}, {h: w.gust_mph or 0 for h in hours},
                                    {h: w.rain_in_hr for h in hours}, {h: w.snow_in_hr for h in hours}))
        return out


def run(monkeypatch, routes, provider, interval):
    monkeypatch.setattr(planner, "find_routes", lambda _r: routes)
    monkeypatch.setattr(planner, "weather_provider", lambda _r: provider)
    req = planner.TripRequest(routes[0].points[0], routes[0].points[-1], "A", "B", DEP, 0, interval)
    return planner.plan_trip(req)


# P1: a storm between checkpoints is invisible to verdict and ranking, while the heatmap shows it.
def test_storm_between_checkpoints_still_says_go(monkeypatch):
    route = straight_route()
    storm_center = route.at_mile(25)[0]  # halfway between the mile-0 and mile-50 checkpoints
    storm = PointStorm(storm_center, 12.0, Weather(wind_mph=58, rain_in_hr=1.5, snow_in_hr=0))  # No Travel
    plan = run(monkeypatch, [route], storm, interval=50)
    cells = [max(r) for r in plan["heatmap"]["risk"]]
    assert max(cells) == NT, "precondition: heatmap sees No Travel on the route"
    assert plan["verdict"]["status"] != "go", plan["verdict"]


# P1b: same with the smallest allowed interval (10 mi) and a 4-mi-radius thunderstorm cell.
def test_small_cell_between_10mi_checkpoints_says_go(monkeypatch):
    route = straight_route()
    storm = PointStorm(route.at_mile(15)[0], 4.0, Weather(wind_mph=58, rain_in_hr=1.5, snow_in_hr=0))
    plan = run(monkeypatch, [route], storm, interval=10)
    assert plan["verdict"]["status"] != "go", plan["verdict"]


# P2: gusts never affect the level.
def test_70mph_gusts_are_low():
    a = assess(Weather(wind_mph=24, rain_in_hr=0, snow_in_hr=0, gust_mph=70), load_lb=0)
    assert a.level > L, a


# P3: checkpoint reads a snapped neighbour cell on long multi-route trips, missing a cell over it.
def test_storm_on_a_checkpoint_is_caught_on_a_long_trip(monkeypatch):
    """3 x ~1,200 mi at 10-mi checkpoints now fits the location budget, so every checkpoint is
    read on the spot and a 3 mi No Travel cell centred on one is seen."""
    routes = [straight_route(n=1200, lon_shift=s) for s in (0.0, 0.6, -0.6)]
    cps = planner.sample_checkpoints(routes[0], DEP, 10)
    storm = PointStorm(cps[37].point, 3.0, Weather(wind_mph=58, rain_in_hr=0, snow_in_hr=0))
    plan = run(monkeypatch, routes, storm, interval=10)
    assert plan["routes"][0]["checkpoints"][37]["level"] == NT
    assert plan["recommended"] != 0


class StormWithHalo(PointStorm):
    """A small No Travel core inside a wider band of light rain, as real cells have."""

    def __init__(self, center, core_mi, halo_mi):
        super().__init__(center, core_mi, Weather(wind_mph=58, rain_in_hr=0.6, snow_in_hr=0))
        self.halo = halo_mi

    def series(self, points, start, end):
        hours = list(_hours(floor_hour(start), ceil_hour(end) + timedelta(hours=1)))
        out = []
        for p in points:
            d = haversine_mi(p, self.center)
            w = self.bad if d <= self.radius else Weather(12, 0.02, 0, 18) if d <= self.halo else self.calm
            out.append(HourlySeries({h: w.wind_mph for h in hours}, {h: w.gust_mph or 0 for h in hours},
                                    {h: w.rain_in_hr for h in hours}, {h: w.snow_in_hr for h in hours}))
        return out


HUGE = [(0.0), (0.6), (-0.6)]  # 3 x ~2,000 mi at 10-mi checkpoints: more checkpoints than the budget


def huge_routes():
    return [straight_route(n=2000, lon_shift=s) for s in HUGE]


def test_borrowed_reading_near_active_weather_is_reread_exactly(monkeypatch):
    routes = huge_routes()
    cps = planner.sample_checkpoints(routes[0], DEP, 10)
    reads = planner.weather_locations([cp.point for r in routes for cp in planner.sample_checkpoints(r, DEP, 10)],
                                      planner.MAX_CHECKPOINT_LOCATIONS)
    target = next(i for i, cp in enumerate(cps) if haversine_mi(cp.point, reads[i]) > 3)
    storm = StormWithHalo(cps[target].point, core_mi=2.0, halo_mi=30.0)
    plan = run(monkeypatch, routes, storm, interval=10)
    row = plan["routes"][0]["checkpoints"][target]
    assert row["forecast_offset_mi"] == 0 and row["level"] == NT, row


def test_borrowed_readings_are_disclosed(monkeypatch):
    routes = huge_routes()
    storm = PointStorm((0.0, 0.0), 1.0, Weather(wind_mph=58, rain_in_hr=0, snow_in_hr=0))  # calm everywhere on route
    plan = run(monkeypatch, routes, storm, interval=10)
    offsets = [c["forecast_offset_mi"] for r in plan["routes"] for c in r["checkpoints"]]
    assert max(offsets) > 1 and max(offsets) < 12, max(offsets)
    assert any("read up to" in n for n in plan["notes"]), plan["notes"]


# P4: unknown (could be anything) ranks safer than a fraction of a mile of known High.
def test_unknown_preferred_over_known_high():
    a = summarize([0, 100, 200], [L, H, L], 3600)  # 100 mi High (endpoint rule), all forecast
    b = summarize([0, 100, 200], [L, None, None], 3600)  # 150 mi no forecast
    assert recommend([a, b]) == 0, (a, b)


# P5: rounding in sort_key drops a short No Travel stretch, so it beats a route with no No Travel.
def test_rounded_no_travel_beats_severe():
    a = summarize([0, 50, 99.94, 100.0], [L, L, None, NT], 7000)  # 0.03 mi NT next to a gap
    b = summarize([0, 50, 100], [L, S, L], 7200)  # 100 mi Severe, no NT anywhere
    assert a.no_travel_mi > 0 and b.no_travel_mi == 0
    best = recommend([a, b])
    assert best == 1, "route with No Travel recommended"
    assert planner._verdict([a, b][best])["status"] == "caution"


# P6: verdict says 'Every route crosses No Travel' when the alternative has none.
def test_delay_message_false_claim():
    a = summarize([0, 50, 99.94, 100.0], [L, L, None, NT], 7000)
    b = summarize([0, 50, 100], [L, S, L], 7200)
    v = planner._verdict([a, b][recommend([a, b])])
    assert "Every route" not in v["message"] or b.no_travel_mi > 0, v


def test_gusts_through_plan_says_go(monkeypatch):
    route = straight_route()
    storm = PointStorm(route.at_mile(100)[0], 500.0, Weather(wind_mph=24, rain_in_hr=0, snow_in_hr=0, gust_mph=70))
    plan = run(monkeypatch, [route], storm, interval=25)
    assert plan["verdict"]["status"] != "go", plan["verdict"]


def test_storm_bigger_than_snap_distance_is_caught_on_long_trip(monkeypatch):
    routes = huge_routes()
    target = planner.sample_checkpoints(routes[0], DEP, 10)[37].point
    storm = PointStorm(target, 12.0, Weather(wind_mph=58, rain_in_hr=0, snow_in_hr=0))
    plan = run(monkeypatch, routes, storm, interval=10)
    assert plan["routes"][0]["summary"]["no_travel_mi"] > 0
    assert plan["recommended"] != 0, plan["verdict"]


def test_hazard_between_checkpoints_is_listed(monkeypatch):
    route = straight_route()
    storm = PointStorm(route.at_mile(25)[0], 12.0, Weather(wind_mph=58, rain_in_hr=1.5, snow_in_hr=0))
    plan = run(monkeypatch, [route], storm, interval=50)
    hazards = plan["routes"][0]["hazards"]
    assert hazards and hazards[0]["from_mi"] == 0 and hazards[0]["label"] == "No Travel", hazards


def test_all_unknown_beats_short_high():
    a = summarize([0, 10, 20, 300], [L, H, L, L], 3600)  # 20 mi High, rest forecast Low
    b = summarize([0, 150, 300], [None, None, None], 3600)  # no forecast at all
    best = recommend([a, b])
    assert best == 0


def test_nan_and_sentinel_wind(monkeypatch):
    from routing.services.weather import OpenMeteo
    import json
    times = [(DEP + timedelta(hours=h)).strftime("%Y-%m-%dT%H:00") for h in range(-2, 80)]
    raw = json.loads(json.dumps({"time": times, "wind_speed_10m": [float("nan")] * len(times),
                                 "wind_gusts_10m": [-999.0] * len(times), "rain": [0.0] * len(times),
                                 "showers": [0.0] * len(times), "snowfall": [0.0] * len(times)}))
    s = OpenMeteo._parse(raw)
    w = s.at(DEP)
    assert w is None or assess(w, 0).level != L


def test_worst_level_with_no_forecast(monkeypatch):
    class Empty:
        name = "open-meteo"
        def series(self, points, start, end):
            return [HourlySeries({}, {}, {}, {}) for _ in points]
    plan = run(monkeypatch, [straight_route()], Empty(), interval=50)
    assert plan["routes"][0]["summary"]["worst_level"] is None
