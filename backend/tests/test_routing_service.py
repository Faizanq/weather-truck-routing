import httpx
import pytest

from routing.domain.route import Route
from routing.services import routing as rs
from routing.services.http import UpstreamError


@pytest.fixture(autouse=True)
def fast(monkeypatch, settings):
    settings.CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "routing-tests"}}
    monkeypatch.setattr(rs.time, "sleep", lambda s: None)
    rs.cache.clear()


def straight(n=200):
    return Route([(40 + k * 0.01, -100.0) for k in range(n)], [k * 60.0 for k in range(n)])


def test_partial_result_is_cached_briefly(monkeypatch):
    def valhalla(stops, load_lb, alternates):
        if alternates:
            return [straight()]
        raise UpstreamError("HTTP 429")

    ttls = []
    monkeypatch.setattr(rs, "_valhalla", valhalla)
    class SpyCache:
        def get(self, key):
            return None

        def set(self, key, value, ttl):
            ttls.append(ttl)

    monkeypatch.setattr(rs, "cache", SpyCache())
    routes = rs.find_routes(rs.RouteRequest((40, -100), (42, -100), 42000))
    assert len(routes) == 1
    assert ttls == [rs.PARTIAL_CACHE_SECONDS]


def test_rate_limit_is_retried_once(monkeypatch):
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(429) if len(calls) == 1 else httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(rs, "client", lambda timeout=20.0: httpx.Client(transport=httpx.MockTransport(handler)))
    assert rs._post_paced({}).status_code == 200
    assert len(calls) == 2


@pytest.mark.parametrize("response", [
    httpx.Response(200, text="<html>bad gateway</html>"),
    httpx.Response(200, json={"unexpected": True}),
    httpx.Response(400, text="not json"),
])
def test_unusable_valhalla_response_is_upstream_error(monkeypatch, response):
    monkeypatch.setattr(rs, "client", lambda timeout=20.0: httpx.Client(transport=httpx.MockTransport(lambda r: response)))
    with pytest.raises(UpstreamError):
        rs._valhalla([(40, -100), (42, -100)], 42000, alternates=0)


def test_valhalla_failure_falls_back_to_osrm(monkeypatch):
    def valhalla(*args, **kwargs):
        raise UpstreamError("down")

    monkeypatch.setattr(rs, "_valhalla", valhalla)
    monkeypatch.setattr(rs, "_osrm", lambda req: [straight()])
    assert len(rs.find_routes(rs.RouteRequest((40, -100), (42, -100), 42000))) == 1


def line(a, b, n=400, seconds=36000.0):
    pts = [(a[0] + (b[0] - a[0]) * k / (n - 1), a[1] + (b[1] - a[1]) * k / (n - 1)) for k in range(n)]
    return Route(pts, [seconds * k / (n - 1) for k in range(n)])


def test_long_trip_is_routed_in_legs_under_the_cap(monkeypatch):
    seattle, miami = (47.61, -122.33), (25.76, -80.19)
    legs = []

    def valhalla(stops, load_lb, alternates):
        a, b = stops
        legs.append(rs.haversine_mi(a, b))
        return [line(a, b, n=60, seconds=rs.haversine_mi(a, b) * 60)]

    monkeypatch.setattr(rs, "_osrm", lambda req: [line(seattle, miami)])
    monkeypatch.setattr(rs, "_valhalla", valhalla)
    routes = rs.find_routes(rs.RouteRequest(seattle, miami, 40000))
    assert all(r.source == "valhalla" for r in routes)
    assert len(routes) == 3
    # The public server refuses legs over 1,500 km (932 mi).
    assert max(legs) < 932
    fastest = routes[0]
    assert fastest.points[0] == seattle and fastest.points[-1] == miami
    assert fastest.elapsed_s == sorted(fastest.elapsed_s)


def test_trip_under_the_cap_uses_native_alternates(monkeypatch):
    chicago, denver = (41.88, -87.63), (39.74, -104.99)  # ~920 miles apart
    calls = []

    def valhalla(stops, load_lb, alternates):
        calls.append(alternates)
        return [line(stops[0], stops[-1], seconds=50000 + 1000 * k) for k in range(3)]

    monkeypatch.setattr(rs, "_valhalla", valhalla)
    monkeypatch.setattr(rs, "_osrm", lambda req: pytest.fail("OSRM should not be needed"))
    rs.find_routes(rs.RouteRequest(chicago, denver, 38000))
    assert calls[0] == rs.TARGET_ROUTES - 1


def test_distance_cap_error_switches_to_legs(monkeypatch):
    a, b = (41.88, -87.63), (39.74, -104.99)

    def valhalla(stops, load_lb, alternates):
        if alternates:
            raise UpstreamError("Path distance exceeds the max distance limit: 1500000 meters")
        return [line(stops[0], stops[-1], n=60)]

    monkeypatch.setattr(rs, "_valhalla", valhalla)
    monkeypatch.setattr(rs, "_osrm", lambda req: [line(a, b)])
    routes = rs.find_routes(rs.RouteRequest(a, b, 38000))
    assert routes and all(r.source == "valhalla" for r in routes)


def test_candidate_lying_on_a_kept_route_is_a_duplicate_even_if_the_kept_route_is_longer():
    """README: a candidate is kept only if it shares under 85% of *its* length with every kept route."""
    import math

    def route(points, duration_s):
        n = len(points)
        return Route(points=points, elapsed_s=[duration_s * k / (n - 1) for k in range(n)])

    short = route([(40.0, -100.0 + i * 0.01) for i in range(101)], 3600.0)  # ~53 mi straight
    # The kept route follows the same road, then adds a loop far to the north and comes back.
    loop = [(40.0 + 0.5 * math.sin(math.pi * k / 60), -99.0) for k in range(1, 60)]
    long = route(short.points + loop + [short.points[-1]], 5000.0)
    kept = [long]
    rs._keep_if_distinct(kept, short, fastest=long)
    assert kept == [long], "the short route lies entirely on the kept one, so it is a duplicate"
