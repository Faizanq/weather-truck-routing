"""Turn checkpoint risk into per-route mileage totals and pick a route.

Each stretch between two consecutive checkpoints takes the worse of its two
endpoint levels. Where one end has no forecast, each half of the stretch belongs
to its nearer checkpoint: the known half keeps its level and the other half is
unknown, so a known No Travel checkpoint next to a gap is never dropped. Only a
stretch with no forecast at either end is wholly unknown. A stretch also takes the
worst weather found anywhere along it between the checkpoints (its "floor"), so a
storm that falls between two samples still counts.
Ranking order, from the brief, with No Travel added first because the brief's
list does not mention it. Miles without a forecast could hide anything, so they
rank worse than known High weather:

  1. fewest No Travel miles
  2. fewest Severe miles
  3. fewest miles without a forecast
  4. fewest High miles
  5. lowest mile-weighted average risk (over miles with a forecast)
  6. shortest travel time

In tiers 1-4 any amount beats none before amounts are compared, so rounding can
never make a sliver of No Travel tie with zero.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from .risk import RiskLevel

EPSILON_MI = 1e-6


@dataclass(frozen=True)
class RouteRisk:
    miles_by_level: dict[RiskLevel, float]
    average_risk: float
    duration_s: float
    unknown_mi: float = 0.0

    @property
    def no_travel_mi(self) -> float:
        return self.miles_by_level[RiskLevel.NO_TRAVEL]

    @property
    def severe_mi(self) -> float:
        return self.miles_by_level[RiskLevel.SEVERE]

    @property
    def high_mi(self) -> float:
        return self.miles_by_level[RiskLevel.HIGH]

    def sort_key(self) -> tuple[float, ...]:
        # Amounts are rounded so float noise from interpolation can't decide a tie,
        # but "any vs none" is decided first, on the exact value.
        key: list[float] = []
        for miles in (self.no_travel_mi, self.severe_mi, self.unknown_mi, self.high_mi):
            key += [miles > EPSILON_MI, round(miles, 1)]
        return (*key, round(self.average_risk, 2), self.duration_s)


# Between checkpoints, the route is checked every STRETCH_STEP_MI against every weather
# sample within reach. Shared by the plan summary and the driver-stop search, which must agree.
STRETCH_STEP_MI = 2.0


def apply_floor(level: RiskLevel | None, floor: RiskLevel | None) -> RiskLevel | None:
    """The worst weather seen along a stretch overrides an endpoint level it exceeds.

    An unknown endpoint takes the floor only when it is above Low: a calm sample must not turn
    a stretch with no forecast into a known-calm one."""
    if floor is not None and (level is None and floor > RiskLevel.LOW or level is not None and floor > level):
        return floor
    return level


def summarize(
    miles: Sequence[float],
    levels: Sequence[RiskLevel | None],
    duration_s: float,
    floors: Sequence[RiskLevel | None] | None = None,
) -> RouteRisk:
    """`levels[i]` is None where checkpoint i has no forecast. `floors[i]`, if given, is the
    worst level seen along stretch i (between checkpoints i and i+1), or None if unseen."""
    if len(miles) != len(levels) or len(miles) < 2:
        raise ValueError("need matching miles and levels for at least two checkpoints")
    if floors is not None and len(floors) != len(miles) - 1:
        raise ValueError("need one floor per stretch")
    totals = {level: 0.0 for level in RiskLevel}
    weighted = known = unknown = 0.0
    for i in range(len(miles) - 1):
        length = miles[i + 1] - miles[i]
        a, b = levels[i], levels[i + 1]
        if a is not None and b is not None:
            parts = [(max(a, b), length)]
        else:
            parts = [(lv, length / 2) for lv in (a, b)]
        floor = floors[i] if floors is not None else None
        for level, part in parts:
            level = apply_floor(level, floor)
            if level is None:
                unknown += part
                continue
            totals[level] += part
            weighted += level * part
            known += part
    average = weighted / known if known > 0 else 0.0
    return RouteRisk(totals, average, duration_s, unknown)


def recommend(risks: Sequence[RouteRisk]) -> int:
    """Index of the preferred route."""
    if not risks:
        raise ValueError("no routes to rank")
    return min(range(len(risks)), key=lambda i: risks[i].sort_key())
