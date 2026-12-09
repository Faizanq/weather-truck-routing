import math
import pytest
from datetime import datetime, timedelta

from routing import planner
from routing.domain.hos import BREAK_S, REST_S, Hold, with_hos
from routing.domain.risk import Weather
from routing.domain.route import Route
from routing.services.weather import HourlySeries, _hours, ceil_hour, floor_hour

from .test_safety_invariants import DEP, run, straight_route

H = 3600


def drive(hours: float, n: int = 400) -> Route:
    pts = [(38.0 + k * 0.01, -100.0) for k in range(n)]
    return Route(points=pts, elapsed_s=[hours * H * k / (n - 1) for k in range(n)])


def test_short_trip_has_no_stops():
    route, stops = with_hos(drive(7.5))
    assert stops == [] and route.duration_s == 7.5 * H


def test_16_hour_drive_gets_a_break_and_a_rest():
    route, stops = with_hos(drive(16))
    assert [s.kind for s in stops] == ["break", "rest"]
    assert stops[0].start_s == 8 * H and stops[0].duration_s == BREAK_S
    # The rest starts after 11 h of driving: 8 h + 30 min break + 3 h.
    assert stops[1].start_s == pytest.approx(11.5 * H) and stops[1].duration_s == REST_S
    assert route.duration_s == pytest.approx(16 * H + BREAK_S + REST_S)
    assert route.distance_mi == drive(16).distance_mi


def test_truck_stands_still_during_a_stop():
    route, stops = with_hos(drive(16))
    rest = stops[1]
    i = route.elapsed_s.index(rest.start_s)
    assert route.points[i] == route.points[i + 1] and route.elapsed_s[i + 1] == rest.end_s


def test_long_trip_alternates_rests_and_breaks():
    _, stops = with_hos(drive(45))
    kinds = [s.kind for s in stops]
    assert kinds.count("rest") == 4  # 45 h of driving needs four 10 h rests
    driving_between_rests = [stops[0].start_s] + [
        b.start_s - a.end_s for a, b in zip(stops, stops[1:]) if a.kind == "rest"
    ]
    assert all(d <= 11 * H + BREAK_S + 1 for d in driving_between_rests)


def test_plan_reports_stops_and_driving_time(monkeypatch):
    route = straight_route(n=1000, mph=55.0)  # ~1,000 mi, about 18 h of driving

    class Calm:
        name = "open-meteo"

        def series(self, points, start, end):
            hours = list(_hours(floor_hour(start), ceil_hour(end) + timedelta(hours=1)))
            return [HourlySeries(*({h: v for h in hours} for v in (5.0, 10.0, 0.0, 0.0))) for _ in points]

    plan = run(monkeypatch, [route], Calm(), interval=50)
    r = plan["routes"][0]
    # 18 h: break at 8 h, rest at 11 h, then 7 h more (under 8, so no second break).
    assert [s["kind"] for s in r["stops"]] == ["break", "rest"]
    assert abs(r["duration_s"] - (r["driving_s"] + BREAK_S + REST_S)) <= 1
    # The geometry holds the truck at the rest stop for the full 10 hours.
    rest = r["stops"][1]
    held = [e for g, e in zip(r["geometry"], r["elapsed_s"]) if (g[1], g[0]) == (rest["lat"], rest["lon"])]
    assert max(held) - min(held) == REST_S
    assert plan["heatmap"]["hours"] == math.ceil(r["duration_s"] / 3600)
    assert plan["hold"] is None


class StormUntil:
    """No Travel inside a radius until `clears`, calm after and elsewhere."""

    name = "open-meteo"

    def __init__(self, center, radius_mi, clears):
        self.center, self.radius, self.clears = center, radius_mi, clears

    def series(self, points, start, end):
        from routing.domain.geo import haversine_mi

        hours = list(_hours(floor_hour(start), ceil_hour(end) + timedelta(hours=1)))
        out = []
        for p in points:
            inside = haversine_mi(p, self.center) <= self.radius
            wind = {h: (60.0 if inside and h < self.clears else 5.0) for h in hours}
            out.append(HourlySeries(wind, {h: 10.0 for h in hours}, {h: 0.0 for h in hours}, {h: 0.0 for h in hours}))
        return out


def test_driver_waits_before_no_travel_then_drives_on(monkeypatch):
    route = straight_route()  # 200 mi, about 3.6 h
    storm = StormUntil(route.at_mile(100)[0], 20.0, clears=DEP + timedelta(hours=6))
    plan = run(monkeypatch, [route], storm, interval=25)
    r = plan["routes"][0]
    waits = [s for s in r["stops"] if s["kind"] == "weather"]
    # Stops at a checkpoint short of the storm (mile 80-120); the planner is conservative
    # about stretches next to it, so that may be one checkpoint earlier than 75.
    assert len(waits) == 1 and 25.0 <= waits[0]["mile"] <= 75.0, r["stops"]
    assert r["summary"]["no_travel_mi"] == 0
    assert plan["verdict"]["status"] == "caution" and "Wait" in plan["verdict"]["message"]
    # Moving off only once the stretch ahead is clear at the new arrival time.
    assert all(c["level"] < 4 for c in r["checkpoints"])


def test_storm_at_the_origin_means_leave_later(monkeypatch):
    route = straight_route()
    storm = StormUntil(route.points[0], 20.0, clears=DEP + timedelta(hours=6))
    plan = run(monkeypatch, [route], storm, interval=25)
    r = plan["routes"][0]
    assert r["summary"]["no_travel_mi"] == 0
    first = r["stops"][0]
    assert first["mile"] == 0 and first["reason"] == "weather", r["stops"]
    assert plan["verdict"]["status"] == "caution" and plan["verdict"]["message"].startswith("Leave later")

def test_waiting_ten_hours_counts_as_the_rest():
    route, stops = with_hos(drive(16), [Hold(150.0, 12 * H, "weather")])
    kinds = [s.kind for s in stops]
    assert "rest" not in kinds and kinds.count("weather") == 1, kinds


def test_rest_is_moved_out_of_a_storm(monkeypatch):
    # ~1,000 mi: the 10-h rest falls near mile 605. A storm builds there just after the truck
    # would park and clears hours later, so the road is clear when driven but not when parked.
    route = straight_route(n=1000, mph=55.0)
    plain, stops = with_hos(route)
    rest = next(s for s in stops if s.kind == "rest")

    class StormAtRest(StormUntil):
        def series(self, points, start, end):
            from routing.domain.geo import haversine_mi

            hours = list(_hours(floor_hour(start), ceil_hour(end) + timedelta(hours=1)))
            t0 = DEP + timedelta(seconds=rest.start_s)
            out = []
            for p in points:
                inside = haversine_mi(p, rest.point) <= 15
                wind = {h: (60.0 if inside and t0 + timedelta(minutes=30) <= h <= t0 + timedelta(hours=8) else 5.0) for h in hours}
                out.append(HourlySeries(wind, {h: 10.0 for h in hours}, {h: 0.0 for h in hours}, {h: 0.0 for h in hours}))
            return out

    plan = run(monkeypatch, [route], StormAtRest(None, 0, None), interval=25)
    r = plan["routes"][0]
    rests = [s for s in r["stops"] if s["kind"] == "rest"]
    assert rests and rests[0]["mile"] < rest.mile - 15, (r["stops"], rest.mile, r["summary"])
    assert r["summary"]["no_travel_mi"] == 0


def test_rest_is_taken_early_to_sleep_through_a_storm(monkeypatch):
    """The screenshot case: a storm sits ahead around the time the rest falls due. A driver
    takes the 10-h rest before the storm, so it passes while they sleep, instead of driving
    up to it, waiting, then resting as well."""
    route = straight_route(n=1000, mph=55.0)  # rest due near mile 600 if driven straight
    storm = StormUntil(route.at_mile(560)[0], 20.0, clears=DEP + timedelta(hours=12, minutes=30))
    plan = run(monkeypatch, [route], storm, interval=25)
    r = plan["routes"][0]
    assert r["summary"]["no_travel_mi"] == 0
    long_stops = [s for s in r["stops"] if s["kind"] in ("rest", "weather")]
    assert len(long_stops) == 1, r["stops"]  # one stop covers both the storm and the rest
    stop = long_stops[0]
    assert stop["mile"] < 540 and stop["reason"] == "weather", stop  # before the storm, for it
    # It names the storm it sits out: driving on instead would meet No Travel near mile 560.
    assert stop["avoids_mile"] is not None and 500 <= stop["avoids_mile"] <= 560, stop
    held = (datetime.fromisoformat(stop["end"]) - datetime.fromisoformat(stop["start"])).total_seconds()
    assert held == REST_S, stop
