from datetime import datetime, timedelta, timezone

import httpx
import pytest

from routing.domain.risk import RiskLevel, assess
from routing.services import weather as wx
from routing.services.http import UpstreamError

T = datetime(2026, 12, 9, 14, 0, tzinfo=timezone.utc)


def series():
    hours = [T + timedelta(hours=h) for h in range(3)]
    return wx.HourlySeries(
        wind={h: 10.0 * (i + 1) for i, h in enumerate(hours)},
        gust={h: 20.0 for h in hours},
        rain={h: 0.1 * i for i, h in enumerate(hours)},
        snow={h: 0.0 for h in hours},
    )



def test_gust_only_sentinel_is_no_data():
    """A missing or NaN gust with a valid wind is unknown weather, never calm (README: safety rule)."""
    series = wx.OpenMeteo._parse({
        "time": ["2026-12-09T14:00", "2026-12-09T15:00"],
        "wind_speed_10m": [5.0, 5.0], "wind_gusts_10m": [float("nan"), -999.0],
        "rain": [0.0, 0.0], "showers": [0.0, 0.0], "snowfall": [0.0, 0.0],
    })
    assert series.at(datetime(2026, 12, 9, 14, 20, tzinfo=timezone.utc)) is None
    assert series.at(datetime(2026, 12, 9, 15, 0, tzinfo=timezone.utc)) is None

def test_wind_from_nearest_hour_precip_from_hour_ending_after():
    w = series().at(T + timedelta(minutes=20))
    assert w.wind_mph == 10.0          # 14:00 row
    assert w.rain_in_hr == pytest.approx(0.1)  # 15:00 row covers 14:00-15:00
    w = series().at(T + timedelta(minutes=40))
    assert w.wind_mph == 20.0          # rounds to 15:00


def test_outside_range_is_none():
    assert series().at(T + timedelta(hours=5)) is None


def test_open_meteo_parses_multi_location(monkeypatch, settings):
    settings.CACHES = {"default": {"BACKEND": "django.core.cache.backends.dummy.DummyCache"}}
    hourly = {
        "time": ["2026-12-09T14:00", "2026-12-09T15:00", "2026-12-09T16:00"],
        "wind_speed_10m": [30.0, 31.0, 32.0], "wind_gusts_10m": [40.0, 41.0, 42.0],
        "rain": [0.0, 0.2, 0.0], "showers": [0.0, 0.1, 0.0], "snowfall": [0.0, 0.0, None],
    }

    def handler(request):
        n = len(request.url.params["latitude"].split(","))
        return httpx.Response(200, json=[{"hourly": hourly}] * n)

    monkeypatch.setattr(wx, "client", lambda timeout=20.0: httpx.Client(transport=httpx.MockTransport(handler)))
    out = wx.OpenMeteo().series([(40.0, -100.0), (41.0, -101.0)], T, T + timedelta(hours=1))
    assert len(out) == 2
    w = out[0].at(T + timedelta(minutes=10))
    # Rain is large-scale rain plus convective showers.
    assert (w.wind_mph, w.gust_mph) == (30.0, 40.0)
    assert w.rain_in_hr == pytest.approx(0.3)
    # A null snowfall value means unknown weather, not zero snow.
    assert out[0].at(T + timedelta(minutes=70)) is None


def test_open_meteo_failure_raises_upstream(monkeypatch, settings):
    monkeypatch.setattr(wx.time, "sleep", lambda s: None)
    settings.CACHES = {"default": {"BACKEND": "django.core.cache.backends.dummy.DummyCache"}}
    monkeypatch.setattr(
        wx, "client", lambda timeout=20.0: httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    )
    with pytest.raises(UpstreamError):
        wx.OpenMeteo().series([(40.0, -100.0)], T, T)


def test_demo_storm_core_is_no_travel_and_edge_is_calm():
    storm = wx.DemoStorm((40.0, -105.0), (40.0, -95.0), T)
    core = storm.weather_at(storm.center_at(T), T)  # any time: the core moves with it
    far = storm.weather_at((48.0, -100.0), T)
    assert assess(core, 20_000).level == RiskLevel.NO_TRAVEL
    assert assess(far, 20_000).level == RiskLevel.LOW


def test_open_meteo_short_response_raises_upstream(monkeypatch, settings):
    """Fewer locations back than asked for: refuse, never pair a forecast with the wrong place."""
    settings.CACHES = {"default": {"BACKEND": "django.core.cache.backends.dummy.DummyCache"}}
    hourly = {
        "time": ["2026-12-09T14:00"], "wind_speed_10m": [5.0], "wind_gusts_10m": [8.0],
        "rain": [0.0], "showers": [0.0], "snowfall": [0.0],
    }
    monkeypatch.setattr(
        wx, "client",
        lambda timeout=20.0: httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=[{"hourly": hourly}]))),
    )
    with pytest.raises(UpstreamError):
        wx.OpenMeteo().series([(40.0, -100.0), (41.0, -101.0)], T, T)


def test_demo_storm_pinned_to_route_hits_its_midpoint_at_the_real_eta():
    """Interstate routes bow away from the chord and rest stops delay the truck; the storm
    must still sit on the fastest route where and when the truck is halfway along it."""
    from routing.domain.route import Route

    # A route that bends far north of the straight line and dawdles: 4 points, 40 h total.
    route = Route(
        points=[(40.0, -105.0), (43.0, -102.0), (43.0, -98.0), (40.0, -95.0)],
        elapsed_s=[0.0, 15 * 3600.0, 25 * 3600.0, 40 * 3600.0],
    )
    storm = wx.DemoStorm((40.0, -105.0), (40.0, -95.0), T, on_route=route)
    mid_point, mid_s = route.at_mile(route.distance_mi / 2)
    assert assess(storm.weather_at(mid_point, T + timedelta(seconds=mid_s)), 20_000).level == RiskLevel.NO_TRAVEL
    # The chord midpoint, 200 mi south of the route, stays calm at that time.
    assert assess(storm.weather_at((40.0, -100.0), T + timedelta(seconds=mid_s)), 20_000).level == RiskLevel.LOW
