from datetime import datetime, timezone

import pytest

from routing.domain.geo import decode_polyline, haversine_mi
from routing.domain.ranking import recommend, summarize
from routing.domain.risk import RiskLevel as R
from routing.domain.route import Route, overlap_ratio, sample_checkpoints

DEPART = datetime(2026, 12, 9, 8, 0, tzinfo=timezone.utc)


def straight_route(miles=100.0, mph=50.0, n=101):
    # Due north along a meridian: 1 degree of latitude is ~69.09 miles.
    step = miles / 69.093 / (n - 1)
    points = [(35.0 + i * step, -100.0) for i in range(n)]
    route = Route(points=points, elapsed_s=[0.0] * n)
    route.elapsed_s = [m / mph * 3600 for m in route.miles]
    return route


def test_checkpoints_every_interval_plus_destination():
    route = straight_route(100)
    cps = sample_checkpoints(route, DEPART, 25)
    assert [round(c.mile) for c in cps] == [0, 25, 50, 75, 100]


def test_partial_last_stretch_is_kept():
    route = straight_route(60)
    cps = sample_checkpoints(route, DEPART, 25)
    assert [round(c.mile) for c in cps] == [0, 25, 50, 60]


def test_eta_follows_route_timeline():
    route = straight_route(100, mph=50)
    cps = sample_checkpoints(route, DEPART, 50)
    assert abs((cps[1].eta - datetime(2026, 12, 9, 9, 0, tzinfo=timezone.utc)).total_seconds()) < 1
    assert abs((cps[2].eta - datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)).total_seconds()) < 1


def test_eta_uses_uneven_speeds():
    route = straight_route(100, n=3)
    route.elapsed_s = [0.0, 3600.0, 3 * 3600.0]  # 50 mph, then 25 mph
    cp = sample_checkpoints(route, DEPART, 75)[1]
    expected = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
    assert abs((cp.eta - expected).total_seconds()) < 1


def test_polyline6_decode():
    # Two points: (38.5, -120.2), (40.7, -120.95) at precision 6
    pts = decode_polyline("_izlhA~rlgdF_{geC~ywl@", precision=6)
    assert pts == [(38.5, -120.2), (40.7, -120.95)]


def test_haversine_one_degree_latitude():
    assert haversine_mi((0, 0), (1, 0)) == pytest.approx(69.09, abs=0.05)


def test_segment_takes_worse_endpoint_and_weights_by_miles():
    risk = summarize([0, 25, 50, 60], [R.LOW, R.HIGH, R.LOW, R.LOW], duration_s=3600)
    assert risk.high_mi == 50
    assert risk.miles_by_level[R.LOW] == 10
    assert risk.average_risk == pytest.approx(2 * 50 / 60)


def test_recommendation_order():
    def rr(nt=0, sev=0, high=0, avg=0.0, dur=0):
        levels = {R.LOW: 0, R.MODERATE: 0, R.HIGH: high, R.SEVERE: sev, R.NO_TRAVEL: nt}
        from routing.domain.ranking import RouteRisk
        return RouteRisk(levels, avg, dur)

    assert recommend([rr(nt=5), rr(sev=100)]) == 1          # No Travel first
    assert recommend([rr(sev=10), rr(high=500)]) == 1        # then Severe
    assert recommend([rr(high=10, avg=0.1), rr(high=5, avg=2)]) == 1
    assert recommend([rr(avg=0.5, dur=10), rr(avg=0.2, dur=99)]) == 1
    assert recommend([rr(dur=500), rr(dur=400)]) == 1        # finally time


def test_overlap_ratio_identical_and_disjoint():
    a = straight_route(100)
    b = Route(points=[(p[0], p[1] + 3) for p in a.points], elapsed_s=list(a.elapsed_s))
    assert overlap_ratio(a, a) == 1.0
    assert overlap_ratio(a, b) == 0.0


def test_unknown_forecast_ranks_below_known_moderate():
    known = summarize([0, 50, 100], [R.MODERATE] * 3, 3600)
    unknown = summarize([0, 50, 100], [R.LOW, None, R.LOW], 3600)
    assert unknown.unknown_mi == 50 and unknown.miles_by_level[R.LOW] == 50
    assert recommend([unknown, known]) == 1


# Regression: a stretch touching a gap used to drop its known level entirely, so a
# No Travel checkpoint between gaps counted as 0 No Travel miles and scored "go".
@pytest.mark.parametrize(
    "levels, no_travel_mi, unknown_mi",
    [
        ([None, R.NO_TRAVEL, None], 25, 25),
        ([R.NO_TRAVEL, None, R.LOW], 12.5, 25),
        ([R.LOW, None, R.NO_TRAVEL], 12.5, 25),
        ([None, None, None], 0, 50),
    ],
)
def test_known_level_next_to_a_gap_is_kept(levels, no_travel_mi, unknown_mi):
    risk = summarize([0, 25, 50], levels, 3600)
    assert risk.no_travel_mi == no_travel_mi
    assert risk.unknown_mi == unknown_mi
    assert sum(risk.miles_by_level.values()) + risk.unknown_mi == 50


def test_hidden_no_travel_is_not_recommended_over_high():
    hidden = summarize([0, 25, 50], [None, R.NO_TRAVEL, None], 3600)
    high = summarize([0, 25, 50], [R.LOW, R.HIGH, R.LOW], 3600)
    assert recommend([hidden, high]) == 1


@pytest.mark.parametrize(
    "levels, status",
    [
        ([None, None, None], "unknown"),
        ([None, R.NO_TRAVEL, None], "delay"),
        ([R.NO_TRAVEL, None, R.LOW], "delay"),
        ([R.LOW, None, R.LOW], "caution"),
        ([R.LOW, R.LOW, R.LOW], "go"),
    ],
)
def test_verdict_never_says_go_without_a_full_forecast(levels, status):
    from routing.planner import _verdict

    assert _verdict(summarize([0, 25, 50], levels, 3600))["status"] == status


def test_weather_locations_are_capped():
    from routing.planner import weather_locations

    short = [(40.0 + i * 0.1, -100.0) for i in range(50)]
    assert weather_locations(short, 200) == short
    long = [(25.0 + i * 0.03, -120.0 + i * 0.05) for i in range(900)]
    capped = weather_locations(long, 300)
    assert len(capped) == len(long) and len(set(capped)) <= 300
    # ~3,000 miles over 300 locations: each forecast is read within half a cell of its checkpoint.
    assert max(haversine_mi(a, b) for a, b in zip(long, capped)) < 12


def test_verdict_and_mileage_invariants_over_every_level_sequence():
    """Every combination of 4 checkpoints (5 levels or no forecast): miles add up,
    a known level is never dropped, and "go" needs a full, calm forecast."""
    from itertools import product

    from routing.planner import _verdict

    options = [*R, None]
    for levels in product(options, repeat=4):
        risk = summarize([0, 10, 20, 30], list(levels), 3600)
        assert sum(risk.miles_by_level.values()) + risk.unknown_mi == pytest.approx(30)
        for lv in set(levels) - {None}:
            assert risk.miles_by_level[lv] > 0 or any(
                other is not None and other > lv for other in levels
            ), levels
        known = [lv for lv in levels if lv is not None]
        if not known:
            expected = "unknown"
        elif max(known) == R.NO_TRAVEL:
            expected = "delay"
        elif max(known) >= R.HIGH or None in levels:
            expected = "caution"
        else:
            expected = "go"
        assert _verdict(risk)["status"] == expected, levels


def test_overlap_ratio_partial():
    """`a` runs 100 mi north; `b` shares its first 50 mi, then turns east."""
    a = straight_route(100)
    half = [p for p in a.points if p[0] <= a.points[50][0]]
    lat, lon = half[-1]
    b = Route(points=half + [(lat, lon + 0.02 * k) for k in range(1, 80)], elapsed_s=[0.0] * (len(half) + 79))
    # Probes every 5 mi: miles 0..50 lie on `b` (11 of 21); mile 55 is ~5 mi from it.
    assert overlap_ratio(a, b) == pytest.approx(11 / 21)


def test_overlap_ratio_respects_tolerance():
    a = straight_route(100)
    # Parallel road about 1 mi to the east (1 mi of longitude at 35N is ~0.0177 degrees).
    b = Route(points=[(lat, lon + 0.0177) for lat, lon in a.points], elapsed_s=[0.0] * len(a.points))
    assert overlap_ratio(a, b, tolerance_mi=1.25) == 1.0
    assert overlap_ratio(a, b, tolerance_mi=0.5) == 0.0
