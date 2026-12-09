from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from routing import planner
from routing.domain.route import Route


def fake_routes(_req):
    """Three parallel north-south routes 0, 2 and 4 degrees east of the origin column."""
    routes = []
    for i, lon_shift in enumerate([0.0, 2.0, -2.0]):
        pts = [(38.0 + k * 0.05, -100.0 + lon_shift * min(k, 80 - k) / 40) for k in range(81)]
        r = Route(points=pts, elapsed_s=[0.0] * len(pts))
        r.elapsed_s = [m / (55 - 5 * i) * 3600 for m in r.miles]
        routes.append(r)
    return routes


@pytest.fixture(autouse=True)
def no_network(monkeypatch, settings):
    settings.CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
    monkeypatch.setattr(planner, "find_routes", fake_routes)


def body(**over):
    data = {
        "origin": {"label": "A", "lat": 38.0, "lon": -100.0},
        "destination": {"label": "B", "lat": 42.0, "lon": -100.0},
        "departure": (timezone.now() + timedelta(hours=1)).isoformat(),
        "load_lb": 42_000,
        "interval_mi": 25,
        "weather": "demo",
    }
    return data | over


def test_plan_with_demo_storm_avoids_the_storm():
    resp = APIClient().post("/api/plan", body(), format="json")
    assert resp.status_code == 200, resp.content
    data = resp.json()
    assert len(data["routes"]) == 3
    best = data["routes"][data["recommended"]]
    straight = data["routes"][0]
    # The storm sits on the straight line. The plan must avoid it, by detour or by stopping:
    # the recommended route meets no Severe or No Travel, and the straight route either
    # crosses the storm or stops for it.
    assert best["summary"]["severe_mi"] + best["summary"]["no_travel_mi"] == 0
    crosses = straight["summary"]["severe_mi"] + straight["summary"]["no_travel_mi"] > 0
    stops_for_it = any(s["reason"] == "weather" for s in straight["stops"])
    assert crosses or stops_for_it, straight["stops"]
    assert sum(r["recommended"] for r in data["routes"]) == 1
    cps = straight["checkpoints"]
    assert cps[0]["mile"] == 0 and cps[-1]["mile"] == straight["distance_mi"]
    hm = data["heatmap"]
    assert len(hm["risk"]) == len(hm["points"]) > 0
    assert all(len(row) == hm["hours"] + 1 for row in hm["risk"])
    # Slider hour 0 is the departure itself.
    assert hm["start"] == data["departure"]
    assert data["notes"] == []


@pytest.mark.parametrize(
    "over, field",
    [
        ({"interval_mi": 30}, "interval_mi"),
        ({"load_lb": -1}, "load_lb"),
        ({"departure": "2020-01-01T00:00:00Z"}, "departure"),
    ],
)
def test_plan_validation(over, field):
    resp = APIClient().post("/api/plan", body(**over), format="json")
    assert resp.status_code == 400
    assert field in resp.json()


def test_same_place_rejected():
    resp = APIClient().post("/api/plan", body(destination={"label": "A", "lat": 38.0, "lon": -100.0}), format="json")
    assert resp.status_code == 400


def test_geocode_accepts_coordinates_without_network():
    resp = APIClient().get("/api/geocode", {"q": "41.88, -87.63"})
    assert resp.json()["results"][0]["lat"] == 41.88


def test_departure_without_timezone_rejected():
    naive = (timezone.now() + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S")
    resp = APIClient().post("/api/plan", body(departure=naive), format="json")
    assert resp.status_code == 400
    assert "departure" in resp.json()


class NoForecast:
    """Weather service that answers but has data for no location (outage, quota, out of range)."""

    name = "open-meteo"

    def series(self, points, start, end):
        from routing.services.weather import HourlySeries

        return [HourlySeries({}, {}, {}, {}) for _ in points]


def test_plan_without_any_forecast_never_says_go(monkeypatch):
    monkeypatch.setattr(planner, "weather_provider", lambda _req: NoForecast())
    resp = APIClient().post("/api/plan", body(weather="live"), format="json")
    assert resp.status_code == 200, resp.content
    data = resp.json()
    assert data["verdict"]["status"] == "unknown"
    best = data["routes"][data["recommended"]]
    assert best["summary"]["unknown_mi"] == pytest.approx(best["distance_mi"], abs=0.2)
