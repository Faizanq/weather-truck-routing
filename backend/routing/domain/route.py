"""A drivable route with a per-vertex timeline, and checkpoint sampling along it."""

from __future__ import annotations

import bisect
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .geo import LatLon, PointIndex, cumulative_miles, downsample, lerp


@dataclass
class Route:
    """Polyline plus the elapsed driving seconds at every vertex."""

    points: list[LatLon]
    elapsed_s: list[float]
    source: str = "valhalla"
    miles: list[float] = field(init=False)

    def __post_init__(self) -> None:
        if len(self.points) < 2 or len(self.points) != len(self.elapsed_s):
            raise ValueError("route needs >= 2 points with one timestamp each")
        self.miles = cumulative_miles(self.points)

    @property
    def distance_mi(self) -> float:
        return self.miles[-1]

    @property
    def duration_s(self) -> float:
        return self.elapsed_s[-1]

    def at_mile(self, mile: float) -> tuple[LatLon, float]:
        """Position and elapsed seconds at a distance along the route."""
        mile = min(max(mile, 0.0), self.distance_mi)
        i = bisect.bisect_right(self.miles, mile) - 1
        i = min(i, len(self.points) - 2)
        span = self.miles[i + 1] - self.miles[i]
        t = 0.0 if span <= 0 else (mile - self.miles[i]) / span
        point = lerp(self.points[i], self.points[i + 1], t)
        seconds = self.elapsed_s[i] + (self.elapsed_s[i + 1] - self.elapsed_s[i]) * t
        return point, seconds


@dataclass(frozen=True)
class Checkpoint:
    mile: float
    point: LatLon
    eta: datetime


def sample_checkpoints(route: Route, departure: datetime, interval_mi: float) -> list[Checkpoint]:
    """Checkpoints every `interval_mi` from the origin, plus the destination."""
    if interval_mi <= 0:
        raise ValueError("interval must be positive")
    marks: list[float] = []
    mile = 0.0
    # Skip a mark that would land within a few yards of the destination.
    while mile < route.distance_mi - 0.05:
        marks.append(mile)
        mile += interval_mi
    marks.append(route.distance_mi)

    out = []
    for m in marks:
        point, seconds = route.at_mile(m)
        out.append(Checkpoint(mile=m, point=point, eta=departure + timedelta(seconds=seconds)))
    return out


def overlap_ratio(a: Route, b: Route, tolerance_mi: float = 1.25, step_mi: float = 5.0) -> float:
    """Share of `a` (sampled every `step_mi`) that lies within `tolerance_mi` of `b`."""
    probes = [a.at_mile(m)[0] for m in _frange(0, a.distance_mi, step_mi)]
    if not probes:
        return 1.0
    index = PointIndex(downsample(b.points, tolerance_mi / 2), tolerance_mi)
    return sum(1 for p in probes if index.any_within(p)) / len(probes)


def _frange(start: float, stop: float, step: float) -> list[float]:
    values = []
    x = start
    while x <= stop:
        values.append(x)
        x += step
    return values
