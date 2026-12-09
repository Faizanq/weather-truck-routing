"""The stop planner against brute force: on small trips, every possible set of stops is
scheduled and scored through the real scheduler and ranking code (an independent path from
the search's own scoring), and the search must find the best one."""

import itertools
from datetime import timedelta

import pytest

from routing import planner
from routing.domain.geo import NearIndex, haversine_mi
from routing.domain.hos import Hold, with_hos
from routing.domain.ranking import summarize
from routing.domain.risk import RiskLevel, Weather, assess
from routing.driver import plan_stops
from routing.services.weather import HourlySeries, _hours, ceil_hour, floor_hour

from .test_safety_invariants import DEP, straight_route

HALF = 1800.0


def storm_series(points, center, radius_mi, start_h, end_h, horizon_h=40, storm_mph=60.0):
    hours = list(_hours(floor_hour(DEP), ceil_hour(DEP + timedelta(hours=horizon_h))))
    out = []
    for p in points:
        inside = haversine_mi(p, center) <= radius_mi
        wind = {
            h: storm_mph if inside and DEP + timedelta(hours=start_h) <= h < DEP + timedelta(hours=end_h) else 5.0
            for h in hours
        }
        out.append(HourlySeries(wind, {h: 10.0 for h in hours}, {h: 0.0 for h in hours}, {h: 0.0 for h in hours}))
    return out


def score(route, holds, cps0, series, near, interval=50):
    """Rank a plan the way the product does: the route's risk order (No Travel, Severe,
    unknown, High miles), then hours parked in No Travel, then arrival time."""
    timed, stops = with_hos(route, holds, auto=False)
    cps = planner.sample_checkpoints(timed, DEP, interval)
    lv = []
    for k, cp in enumerate(cps):
        w = series[k].at(cp.eta)
        lv.append(None if w is None else assess(w, 0).level)
    floors, _ = planner._stretch_floors(timed, cps, lv, near, series, DEP, 0)
    risk = summarize([cp.mile for cp in cps], lv, timed.duration_s, floors)
    parked = 0.0
    for s in stops:
        k = next(i for i, cp in enumerate(cps0) if abs(cp.mile - s.mile) < 1e-6)
        marks = [DEP + timedelta(seconds=s.start_s + x * 900) for x in range(int(s.duration_s // 900) + 1)]
        if any((w := series[k].at(m)) is not None and assess(w, 0).level == RiskLevel.NO_TRAVEL for m in marks):
            parked += s.duration_s / 3600
    return (round(risk.no_travel_mi, 6), round(risk.severe_mi, 6), round(risk.unknown_mi, 6),
            round(risk.high_mi, 6), round(parked, 6), round(timed.duration_s, 3))


@pytest.mark.parametrize(
    "storm_mile,start_h,end_h",
    [(120, 0, 4), (120, 1, 6), (175, 2, 5), (60, 0, 3), (200, 3, 7)],
)
def test_search_matches_brute_force(storm_mile, start_h, end_h):
    route = straight_route(n=250, mph=55.0)  # ~250 mi, ~4.5 h: no legal stop needed
    cps0 = planner.sample_checkpoints(route, DEP, 50)
    pts = [cp.point for cp in cps0]
    series = storm_series(pts, route.at_mile(storm_mile)[0], 22.0, start_h, end_h)
    near = NearIndex(pts, 5.0)
    extra = 3.0 * 3600
    holds = plan_stops(route, [cp.mile for cp in cps0], list(range(len(cps0))), near, series, DEP, 0, extra)
    found = score(route, holds, cps0, series, near)

    # Every plan: at each checkpoint before the last, stop 0 to 3.5 h in half-hours, 3.5 h in all
    # (the search's budget here: 0.5 h legal break allowance + 3 h extra).
    options = [x * HALF for x in range(8)]
    best = None
    for durs in itertools.product(options, repeat=len(cps0) - 1):
        if sum(durs) > 3.5 * 3600:
            continue
        plan = [Hold(cps0[i].mile, d, "weather") for i, d in enumerate(durs) if d > 0]
        s = score(route, plan, cps0, series, near)
        best = s if best is None or s < best else best
    assert found == best, (holds, found, best)


@pytest.mark.parametrize("storm_mile,start_h,end_h", [(300, 4, 8), (450, 6, 9), (200, 2, 6)])
def test_search_matches_brute_force_with_a_required_break(storm_mile, start_h, end_h):
    """~9.3 h of driving: the law needs a 30-min break, so legal and weather stops mix."""
    route = straight_route(n=510, mph=55.0)
    cps0 = planner.sample_checkpoints(route, DEP, 100)
    pts = [cp.point for cp in cps0]
    series = storm_series(pts, route.at_mile(storm_mile)[0], 30.0, start_h, end_h)
    near = NearIndex(pts, 5.0)
    extra = 2.0 * 3600
    holds = plan_stops(route, [cp.mile for cp in cps0], list(range(len(cps0))), near, series, DEP, 0, extra)
    found = score(route, holds, cps0, series, near, 100)

    budget = 0.5 * 3600 + extra  # one legal break + extra
    options = [x * HALF for x in range(int(budget // HALF) + 1)]
    best = None
    for durs in itertools.product(options, repeat=len(cps0) - 1):
        if sum(durs) > budget:
            continue
        plan = [Hold(cps0[i].mile, d, "weather") for i, d in enumerate(durs) if d > 0]
        try:
            s = score(route, plan, cps0, series, near, 100)
        except ValueError:
            continue  # breaks the 8-h rule: not a legal plan
        best = s if best is None or s < best else best
    assert found == best, (holds, found, best)


def test_moderate_weather_never_costs_a_wait():
    """Moderate is safe to drive: the truck drives through it rather than wait, even though
    waiting would lower the weighted risk. Only High and worse can buy time."""
    route = straight_route(n=250, mph=55.0)
    cps0 = planner.sample_checkpoints(route, DEP, 50)
    pts = [cp.point for cp in cps0]
    series = storm_series(pts, route.at_mile(120)[0], 22.0, 0, 6, storm_mph=30.0)  # Moderate
    assert assess(series[2].at(cps0[2].eta), 0).level == RiskLevel.MODERATE
    holds = plan_stops(route, [cp.mile for cp in cps0], list(range(len(cps0))), NearIndex(pts, 5.0), series, DEP, 0, 6 * 3600.0)
    assert holds == []


def _calm_plan(drive_h: int):
    """Calm weather, checkpoints exactly one hour of driving apart."""
    route = straight_route(n=600, mph=55.0)
    miles = [55.0 * h for h in range(drive_h + 1)]
    pts = [route.at_mile(m)[0] for m in miles]
    series = storm_series(pts, (0.0, 0.0), 1.0, 0, 0)
    return plan_stops(route, miles, list(range(len(miles))), NearIndex(pts, 5.0), series, DEP, 0, 3 * 3600)


def test_driving_exactly_8_hours_needs_no_break():
    assert _calm_plan(8) == []


def test_required_break_is_taken_as_late_as_the_law_allows():
    """9 h of calm driving: plans that break after hour 1..8 all score the same, and the
    tie-break must pick the last legal moment, as a driver would."""
    holds = _calm_plan(9)
    assert len(holds) == 1
    (hold,) = holds
    assert (hold.kind, hold.duration_s, hold.reason) == ("break", 1800.0, "law")
    assert hold.mile == pytest.approx(440.0)
