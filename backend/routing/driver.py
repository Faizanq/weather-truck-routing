"""Where and when the driver stops: a search over the whole trip, not rules applied in turn.

State at a checkpoint: clock time, driving since the last 10-h rest, driving since the
last 30-min break, and hours off duty in a row. From each state the driver can
- drive to the next checkpoint, if the legal clocks allow it (FMCSA 49 CFR 395.3:
  11 h after a 10-h rest, 8 h without a 30-min break),
- take a 30-min break, or
- wait one hour (off duty: it resets the break clock, and ten in a row are the rest).

So the 10-hour rest is not pinned to where the 11-hour clock runs out: the search can take
it earlier, where it sits out a storm, or wait for weather and count the wait as rest.

A plan is scored, in order: No Travel miles driven, Severe, unknown, High; then hours parked
where the forecast is No Travel (No Travel means "do not drive", so sitting out a storm is
better than driving through it, but parking clear of it is better still); then arrival
time. Mile-weighted risk only breaks ties: Low and Moderate weather are safe to drive, so
the truck never waits for them. Stops happen at checkpoints (towns, every 10-50 miles), which is
where a driver would pull over anyway. Forecasts are the ones already fetched for the
plan, so the search makes no extra API calls.
"""

from __future__ import annotations

import heapq
import math
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from .domain.geo import NearIndex
from .domain.hos import BREAK_AFTER_S, BREAK_S, MAX_DRIVING_S, REST_S, Hold
from .domain.risk import RiskLevel, assess
from .domain.route import Route

WAIT_S = 3600.0
EPS = 1e-6
STRETCH_STEP_MI = 2.0
# Hourly forecasts change only on the hour, so a parked window is checked every 15 min.
PARK_CHECK_S = 900.0
# Cost terms 0-3, in order: what a stop can keep the truck out of.
AVOIDED = ("No Travel", "Severe", "no forecast", "High")


@dataclass(order=True)
class _Label:
    t: float
    cost: tuple = field(compare=False)
    cp: int = field(compare=False)
    since_rest: float = field(compare=False)
    since_break: float = field(compare=False)
    off: float = field(compare=False)
    # Tie-break among equally good plans: stop as late as the law allows, as a driver does.
    # Sum of (stop start x stop length), negated, so later stops score lower.
    early: float = field(compare=False, default=0.0)
    parent: _Label | None = field(compare=False, default=None)
    action: str = field(compare=False, default="start")  # drive, break, wait
    dead: bool = field(compare=False, default=False)

    def dominates(self, other: _Label) -> bool:
        """Same checkpoint and time assumed. Exact rule: no worse so far, no more driving
        used on either legal clock, at least as long off duty: self can copy whatever
        `other` does from here, at the same cost, so `other` is never needed."""
        return (
            (self.cost, self.early) <= (other.cost, other.early)
            and self.since_rest <= other.since_rest + EPS
            and self.since_break <= other.since_break + EPS
            and (self.off >= other.off - EPS or self.since_rest == 0.0)
        )


class _Levels:
    """Forecast level at a location and time, memoised by the hours `HourlySeries.at` reads."""

    def __init__(self, series, departure: datetime, load_lb: float):
        self.series, self.load = series, load_lb
        self.dep = departure
        self.dep_h = departure.timestamp() / 3600
        self.cache: dict[tuple[int, int, int], RiskLevel | None] = {}

    def at(self, idx: int, seconds: float) -> RiskLevel | None:
        h = self.dep_h + seconds / 3600
        key = (idx, math.floor(h + 0.5), math.ceil(h - 1e-9))
        if key not in self.cache:
            w = self.series[idx].at(self.dep + timedelta(seconds=seconds))
            self.cache[key] = None if w is None else assess(w, self.load).level
        return self.cache[key]


def plan_stops(
    driving: Route,
    miles: list[float],
    cp_series_idx: list[int],
    near: NearIndex,
    series,
    departure: datetime,
    load_lb: float,
    max_extra_s: float,
) -> list[Hold]:
    """Stops (as holds at checkpoint miles) for the best plan over `driving`.

    `miles` are the checkpoint miles, `cp_series_idx[i]` the index in `series` of checkpoint
    i's forecast. Total stopped time is at most the legal stops plus `max_extra_s`.
    """
    n = len(miles)
    levels = _Levels(series, departure, load_lb)
    drive_at = [driving.at_mile(m)[1] for m in miles]  # driving seconds from the origin
    seg = [drive_at[i + 1] - drive_at[i] for i in range(n - 1)]
    # Each stretch's road samples: (fraction of the stretch, nearby forecast locations).
    samples: list[list[tuple[float, list[int]]]] = []
    for i in range(n - 1):
        steps = max(1, math.ceil((miles[i + 1] - miles[i]) / STRETCH_STEP_MI))
        row = []
        for k in range(steps + 1):
            f = k / steps
            point, _ = driving.at_mile(miles[i] + (miles[i + 1] - miles[i]) * f)
            row.append((f, list(near.within(point))))
        samples.append(row)

    def stretch_cost(i: int, t: float) -> tuple:
        a = levels.at(cp_series_idx[i], t)
        b = levels.at(cp_series_idx[i + 1], t + seg[i])
        floor = None
        for f, locs in samples[i]:
            when = t + seg[i] * f
            for j in locs:
                lv = levels.at(j, when)
                if lv is not None and (floor is None or lv > floor):
                    floor = lv
        length = miles[i + 1] - miles[i]
        parts = [(max(a, b), length)] if a is not None and b is not None else [(a, length / 2), (b, length / 2)]
        nt = sev = unk = high = weighted = 0.0
        for level, part in parts:
            if floor is not None and (level is None and floor > RiskLevel.LOW or level is not None and floor > level):
                level = floor
            if level is None:
                unk += part
            elif level == RiskLevel.NO_TRAVEL:
                nt += part
            elif level == RiskLevel.SEVERE:
                sev += part
            elif level == RiskLevel.HIGH:
                high += part
            if level is not None:
                weighted += int(level) * part
        return (nt, sev, unk, high, 0.0, weighted)

    def parked_cost(i: int, t: float, dur: float) -> tuple:
        steps = max(1, math.ceil(dur / PARK_CHECK_S))
        lv = [levels.at(cp_series_idx[i], t + dur * k / steps) for k in range(steps + 1)]
        bad = dur / 3600 if RiskLevel.NO_TRAVEL in lv else 0.0
        return (0.0, 0.0, 0.0, 0.0, bad, 0.0)

    def risk_ahead(cp: int, t: float) -> tuple[float, str] | None:
        """If the truck left checkpoint `cp` at `t` and drove on (up to 11 h, no stops), the
        mile where it would first meet weather the plan avoids, and which (worst first)."""
        when = t
        for i in range(cp, n - 1):
            if drive_at[i + 1] - drive_at[cp] > MAX_DRIVING_S + EPS:
                break
            c = stretch_cost(i, when)
            for k, name in enumerate(AVOIDED):
                if c[k] > 0:
                    return miles[i], name
            when += seg[i]
        return None

    def add(a: tuple, b: tuple) -> tuple:
        return tuple(round(x + y, 6) for x, y in zip(a, b))

    # Cap: the stops-only trip time plus the allowed extra.
    # Upper bound on a legal schedule with no weather stops: one break per 8 h of driving and
    # one rest per 11 h, beyond the first stretch of each.
    total = sum(seg)
    legal_only = total + BREAK_S * math.ceil(total / BREAK_AFTER_S) + REST_S * max(0, math.ceil(total / MAX_DRIVING_S) - 1)
    # Budget on total time stopped: the legal stops plus `max_extra_s` for weather.
    stop_budget = legal_only - total + max_extra_s

    # Non-dominated labels at each (checkpoint, time). Time is exact: driving time plus
    # whole half-hours of stops, so labels meet at identical moments.
    front: dict[tuple[int, float], list[_Label]] = {}
    heap: list[_Label] = []
    finals: list[_Label] = []

    def push(lb: _Label) -> None:
        slot = front.setdefault((lb.cp, round(lb.t, 3)), [])
        if any(o.dominates(lb) for o in slot):
            return
        for o in slot:
            if lb.dominates(o):
                o.dead = True
        slot[:] = [o for o in slot if not o.dead]
        slot.append(lb)
        heapq.heappush(heap, lb)

    push(_Label(0.0, (0.0,) * 6, 0, 0.0, 0.0, 0.0))
    while heap:
        lb = heapq.heappop(heap)
        if lb.dead:
            continue
        i = lb.cp
        if i == n - 1:
            finals.append(lb)
            continue
        d = seg[i]
        if lb.since_rest + d <= MAX_DRIVING_S + EPS and lb.since_break + d <= BREAK_AFTER_S + EPS:
            push(
                _Label(lb.t + d, add(lb.cost, stretch_cost(i, lb.t)), i + 1,
                       lb.since_rest + d, lb.since_break + d, 0.0, lb.early, lb, "drive")
            )
        for action, dur in (("break", BREAK_S), ("wait", WAIT_S)):
            if (lb.t - drive_at[i]) + dur > stop_budget + EPS:
                continue  # stopped time so far is clock time minus driving time
            if action == "break" and lb.since_break == 0.0:
                continue  # a break right after a break or wait changes nothing
            off = lb.off + dur
            push(
                _Label(lb.t + dur, add(lb.cost, parked_cost(i, lb.t, dur)), i,
                       0.0 if off >= REST_S - EPS else lb.since_rest, 0.0, off,
                       round(lb.early - lb.t * dur / 3600, 6), lb, action)
            )

    if not finals:
        # Cannot happen: driving with only legal stops always fits the stop budget.
        raise RuntimeError("no legal plan found")
    # Safety terms first, then arrival; weighted risk and stop placement only break ties.
    end = min(finals, key=lambda lb: (lb.cost[:5], lb.t, lb.cost[5], lb.early))
    # Walk back, merging consecutive breaks and waits at a checkpoint into one stop.
    path: list[_Label] = []
    node: _Label | None = end
    while node is not None:
        path.append(node)
        node = node.parent
    path.reverse()

    holds: list[Hold] = []
    k = 1
    while k < len(path):
        if path[k].action == "drive":
            k += 1
            continue
        before = path[k - 1]
        j = k
        while j < len(path) and path[j].action != "drive":
            j += 1
        # Sum the actions, not a difference of clock times: 10 x 3600 s must be exactly 10 h.
        dur = sum(WAIT_S if path[x].action == "wait" else BREAK_S for x in range(k, j))
        hold = _classify(miles[before.cp], dur, before, seg[before.cp] if before.cp < n - 1 else 0.0)
        if hold.reason != "law":
            # Why the plan stops here: check what driving on at this moment would meet.
            found = risk_ahead(before.cp, before.t)
            if found is not None:
                hold = replace(hold, reason="weather", avoids_mile=found[0], avoids=found[1])
            elif hold.kind != "weather" and hold.reason != "time":
                # Nothing to avoid and no break folded in: a legal stop, placed a little
                # before its limit where that costs no time (tie-break: less weather).
                hold = replace(hold, reason="law")
        holds.append(hold)
        k = j
    return holds


def _classify(mile: float, dur: float, before: _Label, next_drive: float) -> Hold:
    """Name a stop by why it is there. Plans stop as late as the law allows unless weather
    says otherwise (the tie-break), so a stop longer than the law needs, or taken before the
    clock forces it, is there for the weather."""
    forced_rest = before.since_rest + next_drive > MAX_DRIVING_S + EPS
    forced_break = before.since_break + next_drive > BREAK_AFTER_S + EPS
    if dur >= REST_S - EPS:
        extra = dur - REST_S
        if extra >= 1.0:
            return Hold(mile, dur, "weather", weather_s=extra)
        # Early rest when the break was due: it stands in for the break ("time"), unless the
        # weather check below finds it is there for weather.
        return Hold(mile, dur, "rest", reason="law" if forced_rest else "time" if forced_break else "weather")
    if abs(dur - BREAK_S) < 1.0:
        return Hold(mile, dur, "break", reason="law" if forced_break else "weather")
    return Hold(mile, dur, "weather", weather_s=dur)
