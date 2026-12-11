"""Hourly forecasts from Open-Meteo, plus a deterministic demo storm.

Rain is Open-Meteo's `rain` (large-scale systems) plus `showers` (convective
cells); thunderstorm downpours only appear in `showers`.

Open-Meteo reports rain and snowfall as the total over the hour *ending* at
each timestamp, and wind as the value *at* the timestamp. So a truck passing
at 14:20 gets precipitation from the 15:00 row and wind from the 14:00 row.
"""

from __future__ import annotations

import math

import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Iterable, Protocol, Sequence

from django.core.cache import cache

from ..domain.geo import LatLon, haversine_mi, offset_point
from ..domain.risk import Weather
from .http import UpstreamError, client

if TYPE_CHECKING:
    from ..domain.route import Route

log = logging.getLogger(__name__)

OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
OPEN_METEO_PAID_URL = "https://customer-api.open-meteo.com/v1/forecast"
CHUNK = 100  # locations per request
CACHE_SECONDS = 30 * 60
HOURLY_VARS = "wind_speed_10m,wind_gusts_10m,rain,showers,snowfall"
WINDOW_HOURS = 6  # fetch windows snap to 6 h so nearby departures share cache entries
ATTEMPTS = 2


def floor_hour(when: datetime) -> datetime:
    return when.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)


def ceil_hour(when: datetime) -> datetime:
    floored = floor_hour(when)
    return floored if floored == when.astimezone(timezone.utc) else floored + timedelta(hours=1)


def round_hour(when: datetime) -> datetime:
    floored = floor_hour(when)
    return floored + timedelta(hours=1) if when.astimezone(timezone.utc) - floored >= timedelta(minutes=30) else floored


@dataclass
class HourlySeries:
    """One location's forecast, keyed by UTC hour."""

    wind: dict[datetime, float]
    gust: dict[datetime, float]
    rain: dict[datetime, float]
    snow: dict[datetime, float]

    def at(self, when: datetime) -> Weather | None:
        wind_hour, precip_hour = round_hour(when), ceil_hour(when)
        # Missing any required value means unknown weather, never "calm".
        if (
            wind_hour not in self.wind
            or wind_hour not in self.gust
            or precip_hour not in self.rain
            or precip_hour not in self.snow
        ):
            return None
        return Weather(
            wind_mph=self.wind[wind_hour],
            gust_mph=self.gust[wind_hour],
            rain_in_hr=self.rain[precip_hour],
            snow_in_hr=self.snow[precip_hour],
        )


def _snap_down(when: datetime) -> datetime:
    return when.replace(hour=when.hour - when.hour % WINDOW_HOURS)


class WeatherProvider(Protocol):
    name: str

    def series(self, points: Sequence[LatLon], start: datetime, end: datetime) -> list[HourlySeries]:
        """Hourly series for each point, covering [start, end] in UTC."""


def _key(point: LatLon) -> tuple[float, float]:
    # Two decimals (~1 km) is finer than the forecast model grid.
    return (round(point[0], 2), round(point[1], 2))


class OpenMeteo:
    name = "open-meteo"

    def series(self, points: Sequence[LatLon], start: datetime, end: datetime) -> list[HourlySeries]:
        start_h = _snap_down(floor_hour(start))
        end_h = _snap_down(ceil_hour(end) + timedelta(hours=WINDOW_HOURS))
        keys = [_key(p) for p in points]
        unique = list(dict.fromkeys(keys))
        found: dict[tuple[float, float], HourlySeries] = {}

        missing = []
        for k in unique:
            cached = cache.get(self._cache_key(k, start_h, end_h))
            if cached is None:
                missing.append(k)
            else:
                found[k] = cached

        chunks = [missing[i : i + CHUNK] for i in range(0, len(missing), CHUNK)]
        with ThreadPoolExecutor(max_workers=4) as pool:
            for chunk, result in zip(chunks, pool.map(lambda c: self._fetch(c, start_h, end_h), chunks)):
                for k, s in zip(chunk, result):
                    found[k] = s
                    cache.set(self._cache_key(k, start_h, end_h), s, CACHE_SECONDS)
        return [found[k] for k in keys]

    @staticmethod
    def _cache_key(k: tuple[float, float], start: datetime, end: datetime) -> str:
        return f"wx:{k[0]}:{k[1]}:{start:%Y%m%d%H}:{end:%Y%m%d%H}"

    def _fetch(self, chunk: list[tuple[float, float]], start: datetime, end: datetime) -> list[HourlySeries]:
        params = {
            "latitude": ",".join(f"{lat}" for lat, _ in chunk),
            "longitude": ",".join(f"{lon}" for _, lon in chunk),
            "hourly": HOURLY_VARS,
            "wind_speed_unit": "mph",
            "precipitation_unit": "inch",
            "timezone": "GMT",
            "start_hour": start.strftime("%Y-%m-%dT%H:00"),
            "end_hour": end.strftime("%Y-%m-%dT%H:00"),
        }
        url = OPEN_METEO_URL
        if api_key := os.environ.get("OPEN_METEO_API_KEY"):
            url, params["apikey"] = OPEN_METEO_PAID_URL, api_key
        body = None
        for attempt in range(1, ATTEMPTS + 1):
            try:
                with client() as http:
                    resp = http.get(url, params=params)
                    resp.raise_for_status()
                    body = resp.json()
                break
            except Exception as exc:  # network, HTTP or JSON failure
                # Log the status, not the exception text: it carries the URL, which may hold the API key.
                status = getattr(getattr(exc, "response", None), "status_code", None)
                log.warning("open-meteo request failed (attempt %d): %s %s", attempt, type(exc).__name__, status or "")
                # A 429 means the quota is spent; retrying would only spend more of it.
                if attempt == ATTEMPTS or status == 429:
                    raise UpstreamError("Weather service unavailable, try again shortly") from exc
                time.sleep(1.0)

        items = body if isinstance(body, list) else [body]
        if len(items) != len(chunk):
            raise UpstreamError("Weather service returned an unexpected number of locations")
        return [self._parse(item["hourly"]) for item in items]

    @staticmethod
    def _parse(hourly: dict) -> HourlySeries:
        times = [datetime.fromisoformat(t).replace(tzinfo=timezone.utc) for t in hourly["time"]]

        def column(name: str) -> dict[datetime, float]:
            # Missing, NaN, infinite or negative readings are no data, never "calm".
            out = {}
            for t, v in zip(times, hourly.get(name, [])):
                if v is None:
                    continue
                value = float(v)
                if math.isfinite(value) and value >= 0:
                    out[t] = value
            return out

        rain, showers = column("rain"), column("showers")
        return HourlySeries(
            wind=column("wind_speed_10m"),
            gust=column("wind_gusts_10m"),
            rain={t: rain[t] + showers[t] for t in rain.keys() & showers.keys()},
            snow=column("snowfall"),
        )


class DemoStorm:
    """Synthetic winter storm for demos and tests, so every risk level shows up.

    A storm cell crosses the straight line between origin and destination at
    about the time a truck would get there, drifting east at 15 mph, with a
    calm edge and a No Travel core.
    """

    name = "demo-storm"

    def __init__(
        self,
        origin: LatLon,
        destination: LatLon,
        departure: datetime,
        radius_mi: float = 110.0,
        on_route: Route | None = None,
    ):
        self.center = ((origin[0] + destination[0]) / 2, (origin[1] + destination[1]) / 2)
        # Road distance is ~1.2x straight-line; trucks average ~55 mph.
        hours_to_mid = haversine_mi(origin, destination) / 2 * 1.2 / 55
        self.t_mid = departure + timedelta(hours=hours_to_mid)
        self.radius_mi = radius_mi
        if on_route is not None:
            self.pin_to(on_route, departure)

    def pin_to(self, route: Route, departure: datetime) -> None:
        """Put the core where the truck really is halfway along this route, when it really
        gets there (driver stops included). The straight-line guess misses by 80+ miles on
        interstate routes that bow away from the chord, and by hours once a rest break lands
        before the midpoint; then the demo shows nothing worse than Moderate."""
        self.center, seconds = route.at_mile(route.distance_mi / 2)
        self.t_mid = departure + timedelta(seconds=seconds)

    def center_at(self, when: datetime) -> LatLon:
        hours = (when - self.t_mid).total_seconds() / 3600
        return offset_point(self.center, 90.0, 15.0 * hours)

    def weather_at(self, point: LatLon, when: datetime) -> Weather:
        d = haversine_mi(point, self.center_at(when))
        k = max(0.0, 1.0 - d / self.radius_mi)  # 1 at the core, 0 at the edge
        shaped = k**1.3
        return Weather(
            wind_mph=12 + 50 * shaped,
            gust_mph=20 + 65 * shaped,
            rain_in_hr=round(0.6 * shaped * (1 - shaped), 3),
            snow_in_hr=round(3.4 * shaped**2, 3),
        )

    def series(self, points: Sequence[LatLon], start: datetime, end: datetime) -> list[HourlySeries]:
        hours = list(_hours(floor_hour(start), ceil_hour(end) + timedelta(hours=1)))
        out = []
        for p in points:
            rows = {h: self.weather_at(p, h) for h in hours}
            out.append(
                HourlySeries(
                    wind={h: w.wind_mph for h, w in rows.items()},
                    gust={h: w.gust_mph or 0.0 for h, w in rows.items()},
                    rain={h: w.rain_in_hr for h, w in rows.items()},
                    snow={h: w.snow_in_hr for h, w in rows.items()},
                )
            )
        return out


def _hours(start: datetime, end: datetime) -> Iterable[datetime]:
    t = start
    while t <= end:
        yield t
        t += timedelta(hours=1)


