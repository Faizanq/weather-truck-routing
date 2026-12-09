"""Driver hours-of-service stops, so ETAs match when a truck can really be somewhere.

US property-carrying rules (FMCSA, 49 CFR 395.3): at most 11 hours of driving after
10 consecutive hours off duty, and a 30-minute break once 8 hours of driving have
accumulated without one. The routing engine's times are pure driving; this inserts the
stops the law requires and returns the route on a clock-time timeline.

Not modelled: the 14-hour on-duty window (a weather wait under 10 h would also use it
up), the 60/70-hour weekly limit, split sleeper-berth periods, and fuel or loading stops.
"""

from __future__ import annotations

from dataclasses import dataclass

from .geo import LatLon, lerp
from .route import Route

MAX_DRIVING_S = 11 * 3600
REST_S = 10 * 3600
BREAK_AFTER_S = 8 * 3600
BREAK_S = 30 * 60


@dataclass(frozen=True)
class Stop:
    kind: str  # "break" (30 min), "rest" (10 h) or "weather" (waiting for No Travel ahead to clear)
    mile: float
    point: LatLon
    start_s: float  # clock seconds after departure when the truck stops
    duration_s: float
    # Of the stop, how long is waiting for weather; the rest of a merged stop is the legal rest.
    weather_s: float = 0.0
    # "law": required here by the driving clocks. "weather": placed or lengthened so the truck
    # misses the weather in `avoids`. "time": a rest taken before the clock forces it because
    # it then also covers the 30-min break, for an earlier arrival.
    reason: str = "law"
    # For a weather stop: the mile ahead where the truck would meet No Travel if it drove on
    # when this stop starts. None: driving on would meet none (the stop is placed for timing).
    avoids_mile: float | None = None
    avoids: str | None = None  # "No Travel", "Severe", "no forecast" or "High"

    @property
    def end_s(self) -> float:
        return self.start_s + self.duration_s


@dataclass(frozen=True)
class Hold:
    """A stop the planner asks for at a given mile, on top of the legal ones."""

    mile: float
    duration_s: float
    kind: str  # "weather", or "rest"/"break" moved earlier to stay out of a storm
    weather_s: float = 0.0  # for "weather": the wait the storm needs (duration may add the rest)
    reason: str = "law"
    avoids_mile: float | None = None
    avoids: str | None = None


def with_hos(route: Route, holds: list[Hold] | tuple[Hold, ...] = (), auto: bool = True) -> tuple[Route, list[Stop]]:
    """`route` on a clock timeline with the required stops, and the stops themselves.

    `holds` are extra stops at given miles. Off-duty time counts as it would for a driver:
    a stop of 10 h or more resets both clocks (it is the rest), one of 30 min or more resets
    the break clock. With `auto=False` the holds are the whole plan: no stop is added, and a
    plan that would break a driving limit raises ValueError. Each stop is two vertices at the same spot (arrive, leave), so anything
    that interpolates the timeline holds the truck still for the whole stop.
    """
    pending = sorted(((route.at_mile(h.mile)[1], h) for h in holds), key=lambda x: x[0])
    points = [route.points[0]]
    clock = [0.0]
    stops: list[Stop] = []
    now = 0.0
    since_rest = since_break = 0.0

    def stop_here(
        kind: str, duration: float, point: LatLon, mile: float, weather: float = 0.0, reason: str = "law", hold: Hold | None = None
    ) -> None:
        nonlocal now, since_rest, since_break
        avoids = (hold.avoids_mile, hold.avoids) if hold else (None, None)
        stops.append(Stop(kind, mile, point, now, duration, weather, reason, *avoids))
        points.append(point)
        clock.append(now)
        now += duration
        points.append(point)
        clock.append(now)
        if duration >= REST_S:
            since_rest = since_break = 0.0
        elif duration >= BREAK_S:
            since_break = 0.0

    for i in range(len(route.points) - 1):
        a, b = route.points[i], route.points[i + 1]
        seg = route.elapsed_s[i + 1] - route.elapsed_s[i]
        done = 0.0  # driving seconds of this segment already covered
        while True:
            at = route.elapsed_s[i] + done
            if pending and pending[0][0] <= at + 1e-9:
                _, hold = pending.pop(0)
                f = done / seg if seg > 0 else 0.0
                mile = route.miles[i] + (route.miles[i + 1] - route.miles[i]) * f
                weather = (hold.weather_s or hold.duration_s) if hold.kind == "weather" else 0.0
                reason = "weather" if hold.kind == "weather" else hold.reason
                stop_here(hold.kind, hold.duration_s, lerp(a, b, f), mile, weather, reason, hold)
                continue
            if seg - done <= 0:
                break
            room = seg - done
            if auto:
                room = min(room, MAX_DRIVING_S - since_rest, BREAK_AFTER_S - since_break)
            if pending:
                room = min(room, pending[0][0] - at)
            done += room
            now += room
            since_rest += room
            since_break += room
            if not auto:
                # The holds are the plan: check it, never repair it.
                if since_rest > MAX_DRIVING_S + 1.0 or since_break > BREAK_AFTER_S + 1.0:
                    raise ValueError("planned stops break a driving limit")
                continue
            if since_rest >= MAX_DRIVING_S or since_break >= BREAK_AFTER_S:
                # A legal limit is reached here: stop.
                f = done / seg
                mile = route.miles[i] + (route.miles[i + 1] - route.miles[i]) * f
                rest = since_rest >= MAX_DRIVING_S
                stop_here("rest" if rest else "break", REST_S if rest else BREAK_S, lerp(a, b, f), mile)
        points.append(b)
        clock.append(now)
    # Holds at the very end (none expected) are ignored: the truck has arrived.
    return Route(points=points, elapsed_s=clock, source=route.source), stops
