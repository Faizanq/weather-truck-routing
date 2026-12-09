"""Small geodesy helpers. Coordinates are (lat, lon) tuples in degrees."""

from __future__ import annotations

import math
from typing import Sequence

LatLon = tuple[float, float]

EARTH_RADIUS_MI = 3958.7613


def haversine_mi(a: LatLon, b: LatLon) -> float:
    lat1, lon1 = map(math.radians, a)
    lat2, lon2 = map(math.radians, b)
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * EARTH_RADIUS_MI * math.asin(min(1.0, math.sqrt(h)))


def decode_polyline(encoded: str, precision: int = 6) -> list[LatLon]:
    """Decode a Google-style encoded polyline (Valhalla uses precision 6)."""
    factor = 10**precision
    coords: list[LatLon] = []
    index = lat = lon = 0
    while index < len(encoded):
        deltas = []
        for _ in range(2):
            shift = result = 0
            while True:
                byte = ord(encoded[index]) - 63
                index += 1
                result |= (byte & 0x1F) << shift
                shift += 5
                if byte < 0x20:
                    break
            deltas.append(~(result >> 1) if result & 1 else result >> 1)
        lat += deltas[0]
        lon += deltas[1]
        coords.append((lat / factor, lon / factor))
    return coords


def cumulative_miles(points: Sequence[LatLon]) -> list[float]:
    total = 0.0
    out = [0.0]
    for prev, cur in zip(points, points[1:]):
        total += haversine_mi(prev, cur)
        out.append(total)
    return out


def lerp(a: LatLon, b: LatLon, t: float) -> LatLon:
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)


def offset_point(origin: LatLon, bearing_deg: float, distance_mi: float) -> LatLon:
    """Point reached by travelling `distance_mi` from `origin` on a bearing."""
    lat1, lon1 = map(math.radians, origin)
    brg = math.radians(bearing_deg)
    d = distance_mi / EARTH_RADIUS_MI
    lat2 = math.asin(math.sin(lat1) * math.cos(d) + math.cos(lat1) * math.sin(d) * math.cos(brg))
    lon2 = lon1 + math.atan2(
        math.sin(brg) * math.sin(d) * math.cos(lat1),
        math.cos(d) - math.sin(lat1) * math.sin(lat2),
    )
    return (math.degrees(lat2), (math.degrees(lon2) + 540) % 360 - 180)


def bearing_deg(a: LatLon, b: LatLon) -> float:
    lat1, lon1 = map(math.radians, a)
    lat2, lon2 = map(math.radians, b)
    dlon = lon2 - lon1
    x = math.sin(dlon) * math.cos(lat2)
    y = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(dlon)
    return (math.degrees(math.atan2(x, y)) + 360) % 360


def downsample(points: Sequence[LatLon], spacing_mi: float) -> list[LatLon]:
    """Keep roughly one point per `spacing_mi`, always keeping the endpoints."""
    if len(points) <= 2:
        return list(points)
    kept = [points[0]]
    since = 0.0
    for prev, cur in zip(points, points[1:]):
        since += haversine_mi(prev, cur)
        if since >= spacing_mi:
            kept.append(cur)
            since = 0.0
    if kept[-1] != points[-1]:
        kept.append(points[-1])
    return kept


class NearIndex:
    """Grid-bucketed points that returns the positions of every point within r miles."""

    def __init__(self, points: Sequence[LatLon], radius_mi: float):
        self.points = list(points)
        self.radius_mi = radius_mi
        max_lat = max((abs(p[0]) for p in points), default=0.0)
        self.dlat = radius_mi / 69.0
        self.dlon = radius_mi / (69.0 * max(math.cos(math.radians(min(max_lat, 85.0))), 0.05))
        self.buckets: dict[tuple[int, int], list[int]] = {}
        for i, p in enumerate(self.points):
            self.buckets.setdefault(self._cell(p), []).append(i)

    def _cell(self, p: LatLon) -> tuple[int, int]:
        return (math.floor(p[0] / self.dlat), math.floor(p[1] / self.dlon))

    def within(self, p: LatLon) -> list[int]:
        ci, cj = self._cell(p)
        found = []
        for di in (-1, 0, 1):
            for dj in (-1, 0, 1):
                for i in self.buckets.get((ci + di, cj + dj), ()):
                    if haversine_mi(p, self.points[i]) <= self.radius_mi:
                        found.append(i)
        return found


class PointIndex:
    """Grid-bucketed points for fast "is anything within r miles" checks."""

    def __init__(self, points: Sequence[LatLon], radius_mi: float):
        self.radius_mi = radius_mi
        max_lat = max((abs(p[0]) for p in points), default=0.0)
        # Size longitude buckets for the highest latitude so a radius never spans more than one bucket.
        self.dlat = radius_mi / 69.0
        self.dlon = radius_mi / (69.0 * max(math.cos(math.radians(min(max_lat, 85.0))), 0.05))
        self.buckets: dict[tuple[int, int], list[LatLon]] = {}
        for p in points:
            self.buckets.setdefault(self._cell(p), []).append(p)

    def _cell(self, p: LatLon) -> tuple[int, int]:
        return (math.floor(p[0] / self.dlat), math.floor(p[1] / self.dlon))

    def any_within(self, p: LatLon) -> bool:
        ci, cj = self._cell(p)
        for di in (-1, 0, 1):
            for dj in (-1, 0, 1):
                for q in self.buckets.get((ci + di, cj + dj), ()):
                    if haversine_mi(p, q) <= self.radius_mi:
                        return True
        return False
