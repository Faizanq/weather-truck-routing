"""Grid of weather sample points covering the band around a set of routes."""

from __future__ import annotations

import math
from typing import Sequence

from .geo import LatLon, PointIndex, downsample
from .route import Route


def corridor_grid(routes: Sequence[Route], half_width_mi: float = 40.0, max_points: int = 300) -> list[LatLon]:
    """Regular lat/lon grid clipped to `half_width_mi` of any route.

    Spacing grows until the clipped grid fits in `max_points`, so a cross-country
    trip and a metro hop both cost a bounded number of weather lookups.
    """
    anchors: list[LatLon] = []
    for route in routes:
        anchors.extend(downsample(route.points, 5.0))
    if not anchors:
        return []

    lats = [p[0] for p in anchors]
    lons = [p[1] for p in anchors]
    mid_lat = math.radians(sum(lats) / len(lats))
    pad_lat = half_width_mi / 69.0
    pad_lon = half_width_mi / (69.0 * max(math.cos(mid_lat), 0.2))
    south, north = min(lats) - pad_lat, max(lats) + pad_lat
    west, east = min(lons) - pad_lon, max(lons) + pad_lon

    spacing_mi = max(half_width_mi / 3, 8.0)
    while True:
        grid = _clipped_grid(anchors, (south, west, north, east), spacing_mi, half_width_mi, mid_lat)
        if len(grid) <= max_points:
            return grid
        spacing_mi *= 1.25


def _clipped_grid(
    anchors: list[LatLon],
    bbox: tuple[float, float, float, float],
    spacing_mi: float,
    half_width_mi: float,
    mid_lat: float,
) -> list[LatLon]:
    south, west, north, east = bbox
    dlat = spacing_mi / 69.0
    dlon = spacing_mi / (69.0 * max(math.cos(mid_lat), 0.2))
    index = PointIndex(downsample(anchors, spacing_mi / 2) if len(anchors) > 2 else anchors, half_width_mi)
    points: list[LatLon] = []
    lat = south
    while lat <= north:
        lon = west
        while lon <= east:
            p = (round(lat, 3), round(lon, 3))
            if index.any_within(p):
                points.append(p)
            lon += dlon
        lat += dlat
    return points
