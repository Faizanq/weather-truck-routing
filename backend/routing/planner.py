"""Builds a trip plan: routes, checkpoint weather and risk, recommendation, heatmap."""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from datetime import datetime, timedelta

from .domain.corridor import corridor_grid
from .domain.geo import LatLon, NearIndex, haversine_mi
from .domain.hos import Stop, with_hos
from .driver import plan_stops
from .domain.ranking import EPSILON_MI, STRETCH_STEP_MI, RouteRisk, recommend, summarize
from .domain.risk import RiskLevel, assess
from .domain.route import Route, sample_checkpoints
from .services.routing import RouteRequest, find_routes
from .services.weather import HOURLY_VARS, DemoStorm, OpenMeteo, WeatherProvider

# The slider runs from departure to the latest arrival (it is the trip), up to a week.
MAX_HEATMAP_HOURS = 168
# When the best route meets Severe or No Travel, look for a later departure that avoids it.
MAX_HOLD_HOURS = 24
# The driver's plan may run at most this much longer than driving plus legal stops: waiting
# for weather beyond it, the route is reported as crossing what it meets.
MAX_WAIT_HOURS = 24
MAX_GEOMETRY_POINTS = 2500  # per route; ~0.3 mi spacing up to 750 mi, coarser beyond
TARGET_ROUTES = 3
NO_DATA = -1
# Open-Meteo weights a multi-location request at (hourly variables / 10) calls per location.
# Measured 2026-12-08 on the free tier: 1,000 locations x 5 variables in one minute passed the
# 600-call limit, 1,500 did not, so a location costs 0.5 calls here. One plan spends at most
# WEATHER_CALL_BUDGET calls; with a paid key, raise it (env) and every checkpoint reads exactly.
WEATHER_CALL_BUDGET = int(os.environ.get("WEATHER_CALL_BUDGET", "450"))
CALLS_PER_LOCATION = len(HOURLY_VARS.split(",")) / 10
LOCATION_BUDGET = int(WEATHER_CALL_BUDGET / CALLS_PER_LOCATION)
# Split: checkpoints first, then the heatmap grid, and a reserve for re-reading, at their exact
# position, checkpoints whose first reading came from a nearby point where weather is active.
MAX_CHECKPOINT_LOCATIONS = int(LOCATION_BUDGET * 0.55)
REFINE_RESERVE = int(LOCATION_BUDGET * 0.15)
MAX_GRID_POINTS = 300
MIN_GRID_POINTS = 150
# Between checkpoints, the route is checked every STRETCH_STEP_MI (domain.ranking) against every
# weather location within a grid cell's reach, so a storm between two samples still counts.
MIN_REACH_MI = 5.0
# Checkpoints whose forecast is read further than this from their own position say so.
OFFSET_NOTE_MI = 1.0
ACTIVE_GUST_MPH = 30.0


@dataclass(frozen=True)
class TripRequest:
    origin: LatLon
    destination: LatLon
    origin_label: str
    destination_label: str
    departure: datetime
    load_lb: float
    interval_mi: int
    weather: str = "live"  # "live" or "demo"


def weather_provider(req: TripRequest) -> WeatherProvider:
    if req.weather == "demo":
        return DemoStorm(req.origin, req.destination, req.departure)
    return OpenMeteo()


def plan_trip(req: TripRequest) -> dict:
    driving = find_routes(RouteRequest(req.origin, req.destination, req.load_lb))
    # From here on every route runs on clock time, with the driver's legally required stops.
    scheduled = [with_hos(r) for r in driving]
    routes = [r for r, _ in scheduled]
    checkpoints = [sample_checkpoints(r, req.departure, req.interval_mi) for r in routes]

    # Slider hour 0 is the departure itself, so the heatmap and the truck marker agree.
    start = req.departure
    latest_eta = max(cps[-1].eta for cps in checkpoints)
    hours = min(MAX_HEATMAP_HOURS, max(1, math.ceil((latest_eta - start).total_seconds() / 3600)))
    # Fetch enough forecast to score later departures too (the hold search below).
    end = max(start + timedelta(hours=hours), latest_eta) + timedelta(hours=MAX_HOLD_HOURS + MAX_WAIT_HOURS)

    provider = weather_provider(req)
    if isinstance(provider, DemoStorm):
        # Centre the storm on the fastest route's real halfway point and ETA, so it always shows.
        provider.pin_to(routes[0], req.departure)
    all_points = [cp.point for cps in checkpoints for cp in cps]
    etas = [cp.eta for cps in checkpoints for cp in cps]
    cp_points = weather_locations(all_points, MAX_CHECKPOINT_LOCATIONS)
    used = len(set(cp_points))
    grid_budget = LOCATION_BUDGET - used - REFINE_RESERVE
    grid = corridor_grid(routes, max_points=min(MAX_GRID_POINTS, max(MIN_GRID_POINTS, grid_budget)))
    series = provider.series(cp_points + grid, start, end)
    cp_series, grid_series = series[: len(cp_points)], series[len(cp_points) :]

    # Second pass: where a borrowed reading shows active weather, read the checkpoint itself.
    refine = _refine_targets(all_points, cp_points, cp_series, etas, LOCATION_BUDGET - used - len(grid), req.load_lb)
    if refine:
        exact = provider.series([all_points[i] for i in refine], start, end)
        for i, s in zip(refine, exact):
            cp_series[i], cp_points[i] = s, all_points[i]
        # Other checkpoints at the same spot share the exact reading.
        exact_at = {all_points[i]: cp_series[i] for i in refine}
        for i, p in enumerate(all_points):
            if p in exact_at:
                cp_series[i], cp_points[i] = exact_at[p], p
    series = cp_series + grid_series

    locations = cp_points + grid
    near = NearIndex(locations, _reach_mi(grid))
    route_payloads = []
    risks: list[RouteRisk] = []
    max_offset = 0.0
    cursor = 0
    for index, cps0 in enumerate(checkpoints):
        own = cp_series[cursor : cursor + len(cps0)]
        read_at = cp_points[cursor : cursor + len(cps0)]
        idx = list(range(cursor, cursor + len(cps0)))
        cursor += len(cps0)
        # Drive it as a driver would: stops chosen by a search over the whole trip.
        route, stops, cps = _drive(driving[index], cps0, idx, near, series, req)
        routes[index], checkpoints[index] = route, cps
        rows, levels = [], []
        for cp, ser, at in zip(cps, own, read_at):
            weather = ser.at(cp.eta)
            offset = haversine_mi(cp.point, at)
            max_offset = max(max_offset, offset)
            result = None if weather is None else assess(weather, req.load_lb)
            levels.append(None if result is None else result.level)
            rows.append(_checkpoint_row(cp, weather, result, offset))
        floors, hazards = _stretch_floors(route, cps, levels, near, series, req.departure, req.load_lb)
        risk = summarize([cp.mile for cp in cps], levels, route.duration_s, floors)
        risks.append(risk)
        route_payloads.append(_route_row(index, route, req.departure, risk, rows, hazards, stops, driving[index].duration_s))

    # Weather waits make trips longer: the heatmap covers every truck until it arrives.
    arrive = max(r.duration_s for r in routes)
    hours = min(MAX_HEATMAP_HOURS, max(1, math.ceil(arrive / 3600)))
    best = recommend(risks)
    hold = _departure_hold(routes, checkpoints, cp_series, near, series, req, risks[best])
    for i, payload in enumerate(route_payloads):
        payload["recommended"] = i == best

    return {
        "origin": {"label": req.origin_label, "lat": req.origin[0], "lon": req.origin[1]},
        "destination": {"label": req.destination_label, "lat": req.destination[0], "lon": req.destination[1]},
        "departure": req.departure.isoformat(),
        "load_lb": req.load_lb,
        "interval_mi": req.interval_mi,
        "weather_source": provider.name,
        "recommended": best,
        "verdict": _with_waits(_verdict(risks[best]), route_payloads[best]["stops"]),
        "hold": hold,
        "notes": _notes(routes, risks, max_offset),
        "routes": route_payloads,
        "heatmap": _heatmap(grid, grid_series, start, req.load_lb, hours),
    }


def _drive(driving: Route, cps0, series_idx: list[int], near, series, req: TripRequest):
    """Schedule one route as a driver would: the stops come from a search over the whole
    trip (`routing/driver.py`), then the timeline is rebuilt with exactly those stops."""
    holds = plan_stops(
        driving, [cp.mile for cp in cps0], series_idx, near, series, req.departure, req.load_lb, MAX_WAIT_HOURS * 3600.0
    )
    route, stops = with_hos(driving, holds, auto=False)
    cps = sample_checkpoints(route, req.departure, req.interval_mi)
    return route, stops, cps


def _with_waits(verdict: dict, stops: list[dict]) -> dict:
    """The plan is only safe if the driver stops where it says: say so in the verdict.

    A stop placed or lengthened for weather is advice the driver must follow (driving on
    instead would meet the No Travel it avoids), so a "go" becomes "caution" naming it."""
    timed = [s for s in stops if s["reason"] == "weather"]
    if not timed or verdict["status"] in ("delay", "unknown"):
        return verdict
    # Name the first stop that holds the truck back from No Travel, and where that is.
    key = next((s for s in timed if s["avoids_mile"] is not None), timed[0])
    at = f"mile {key['mile']:.0f}"
    if key["mile"] == 0:
        what = "Leave later"
    elif key["kind"] == "rest":
        what = f"Take the 10-h rest at {at}"
    elif key["kind"] == "break":
        what = f"Take the 30-min break at {at}"
    else:
        hours = round((datetime.fromisoformat(key["weather_until"]) - datetime.fromisoformat(key["start"])).total_seconds() / 3600)
        what = f"Wait {hours} h at {at}"
    if key["avoids_mile"] is not None:
        why = f"{key['avoids']} weather is forecast near mile {key['avoids_mile']:.0f} until then"
    else:
        why = "weather ahead clears meanwhile"
    more = f" ({len(timed)} stops are timed for weather)" if len(timed) > 1 else ""
    message = f"{what}: {why}.{more}"
    if verdict["status"] != "go":
        message += f" {verdict['message']}"
    return {"status": "caution", "message": message}


def _departure_hold(routes, checkpoints, cp_series, near, series, req: TripRequest, base: RouteRisk) -> dict | None:
    """Earliest later departure (whole hours, up to MAX_HOLD_HOURS) whose best route has no
    Severe or No Travel and no more unforecast miles than now. Uses forecasts already fetched."""
    if base.no_travel_mi <= EPSILON_MI and base.severe_mi <= EPSILON_MI:
        return None
    for delay in range(1, MAX_HOLD_HOURS + 1):
        shift = timedelta(hours=delay)
        risks, cursor = [], 0
        for route, cps in zip(routes, checkpoints):
            levels = []
            for cp in cps:
                weather = cp_series[cursor].at(cp.eta + shift)
                cursor += 1
                levels.append(None if weather is None else assess(weather, req.load_lb).level)
            floors, _ = _stretch_floors(route, cps, levels, near, series, req.departure + shift, req.load_lb)
            risks.append(summarize([cp.mile for cp in cps], levels, route.duration_s, floors))
        best = recommend(risks)
        r = risks[best]
        if r.no_travel_mi <= EPSILON_MI and r.severe_mi <= EPSILON_MI and r.unknown_mi <= base.unknown_mi + EPSILON_MI:
            departure = req.departure + shift
            return {
                "delay_h": delay,
                "departure": departure.isoformat(),
                "route": best,
                "high_mi": _up(r.high_mi),
                "message": f"Leaving {delay} h later avoids Severe and No Travel weather on Route {chr(ord('A') + best)}.",
            }
    return None


def weather_locations(points: list[LatLon], limit: int) -> list[LatLon]:
    """Where to read each checkpoint's forecast, using at most `limit` distinct locations.

    Short trips keep exact checkpoint positions. Otherwise forecast points are real checkpoints
    picked greedily so every checkpoint lies within r miles of one, with r as small as the
    limit allows (binary search). Many checkpoints are read exactly; the rest borrow a reading
    from at most r miles away. Coast to coast, three routes at 10-mile spacing: r is about 10 mi.
    """
    if len(set(points)) <= limit:
        return points
    lo, hi = 0.25, 500.0
    best = _cover(points, hi)
    for _ in range(16):
        mid = (lo + hi) / 2
        reps = _cover(points, mid)
        if len(set(reps)) <= limit:
            best, hi = reps, mid
        else:
            lo = mid
    return best


def _cover(points: list[LatLon], radius_mi: float) -> list[LatLon]:
    """For each point, the first already-chosen point within `radius_mi`, else itself."""
    max_lat = max(abs(p[0]) for p in points)
    dlat = radius_mi / 69.0
    dlon = radius_mi / (69.0 * max(math.cos(math.radians(min(max_lat, 85.0))), 0.05))
    buckets: dict[tuple[int, int], list[LatLon]] = {}
    out = []
    for p in points:
        ci, cj = math.floor(p[0] / dlat), math.floor(p[1] / dlon)
        rep = next(
            (
                q
                for di in (-1, 0, 1)
                for dj in (-1, 0, 1)
                for q in buckets.get((ci + di, cj + dj), ())
                if haversine_mi(p, q) <= radius_mi
            ),
            None,
        )
        if rep is None:
            rep = p
            buckets.setdefault((ci, cj), []).append(p)
        out.append(rep)
    return out


def _active(weather, load_lb: float) -> bool:
    """Weather worth a precise reading: anything above Low, any precipitation, or gusty."""
    if weather is None:
        return False
    return (
        assess(weather, load_lb).level > RiskLevel.LOW
        or weather.rain_in_hr > 0
        or weather.snow_in_hr > 0
        or (weather.gust_mph or 0) >= ACTIVE_GUST_MPH
    )


def _refine_targets(points, read_at, series, etas, budget: int, load_lb: float) -> list[int]:
    """Checkpoints read from elsewhere whose reading, or a neighbour's, shows active weather;
    furthest-borrowed first, at most `budget` distinct positions."""
    if budget <= 0:
        return []
    active = [_active(s.at(t), load_lb) for s, t in zip(series, etas)]
    offsets = [haversine_mi(p, q) for p, q in zip(points, read_at)]
    candidates = [
        i
        for i in range(len(points))
        if offsets[i] > OFFSET_NOTE_MI and any(active[j] for j in (i - 1, i, i + 1) if 0 <= j < len(points))
    ]
    candidates.sort(key=lambda i: -offsets[i])
    chosen, seen = [], set()
    for i in candidates:
        if points[i] not in seen:
            seen.add(points[i])
            chosen.append(i)
            if len(chosen) == budget:
                break
    return chosen


def _reach_mi(grid: list[LatLon]) -> float:
    """How far one grid sample speaks for: about a grid cell's half-diagonal."""
    if len(grid) < 2:
        return MIN_REACH_MI
    nearest = sorted(min(haversine_mi(p, q) for q in grid if q is not p) for p in grid[:: max(1, len(grid) // 40)])
    return max(MIN_REACH_MI, nearest[len(nearest) // 2] * 0.75)


def _stretch_floors(route, cps, levels, near: NearIndex, series, departure: datetime, load_lb: float):
    """Worst level seen along each stretch between checkpoints, and the stretches where it is
    worse than both ends (a hazard the checkpoints alone would miss)."""
    floors: list[RiskLevel | None] = []
    hazards: list[dict] = []
    for i in range(len(cps) - 1):
        start_mi, end_mi = cps[i].mile, cps[i + 1].mile
        steps = max(1, math.ceil((end_mi - start_mi) / STRETCH_STEP_MI))
        worst: RiskLevel | None = None
        why: tuple[str, ...] = ()
        for k in range(steps + 1):
            point, elapsed = route.at_mile(start_mi + (end_mi - start_mi) * k / steps)
            when = departure + timedelta(seconds=elapsed)
            for j in near.within(point):
                weather = series[j].at(when)
                if weather is None:
                    continue
                result = assess(weather, load_lb)
                if worst is None or result.level > worst:
                    worst, why = result.level, result.reasons
        floors.append(worst)
        ends = [lv for lv in (levels[i], levels[i + 1]) if lv is not None]
        if worst is not None and worst > RiskLevel.LOW and (not ends or worst > max(ends)):
            hazards.append(
                {
                    "from_mi": round(start_mi, 1),
                    "to_mi": round(end_mi, 1),
                    "level": int(worst),
                    "label": worst.label,
                    "reasons": list(why),
                }
            )
    return floors, hazards


def _checkpoint_row(cp, weather, result, offset_mi: float = 0.0) -> dict:
    row = {
        "mile": round(cp.mile, 1),
        "lat": round(cp.point[0], 5),
        "lon": round(cp.point[1], 5),
        "eta": cp.eta.isoformat(),
        "forecast_offset_mi": round(offset_mi, 1) if offset_mi > OFFSET_NOTE_MI else 0,
    }
    if weather is None:
        return row | {"level": None, "label": "No forecast", "reasons": ["Beyond forecast range"]}
    return row | {
        "level": int(result.level),
        "label": result.level.label,
        "wind_mph": round(weather.wind_mph, 1),
        "gust_mph": None if weather.gust_mph is None else round(weather.gust_mph, 1),
        "rain_in_hr": round(weather.rain_in_hr, 3),
        "snow_in_hr": round(weather.snow_in_hr, 3),
        "reasons": list(result.reasons),
    }


def _up(miles: float) -> float:
    """Round up to 0.1 mi, so a sliver of danger never shows as 0."""
    return math.ceil(miles * 10 - 1e-9) / 10


def _route_row(
    index: int,
    route: Route,
    departure: datetime,
    risk: RouteRisk,
    checkpoints: list[dict],
    hazards: list[dict],
    stops: list[Stop],
    driving_s: float,
) -> dict:
    spacing = max(0.3, route.distance_mi / MAX_GEOMETRY_POINTS)
    marks = [(m, *route.at_mile(m)) for m in _miles(route.distance_mi, spacing)]
    # Both ends of every stop, so the map holds the truck still while the driver rests.
    marks += [(s.mile, s.point, s.start_s) for s in stops] + [(s.mile, s.point, s.end_s) for s in stops]
    marks.sort(key=lambda m: (m[0], m[2]))
    samples = [(point, seconds) for _, point, seconds in marks]
    return {
        "id": index,
        "name": f"Route {chr(ord('A') + index)}",
        "source": route.source,
        "distance_mi": round(route.distance_mi, 1),
        "duration_s": round(route.duration_s),
        "driving_s": round(driving_s),
        "stops": [
            {
                "kind": s.kind,
                # "law", "weather" or "time": see routing.domain.hos.Stop.
                "reason": s.reason,
                "avoids_mile": None if s.avoids_mile is None else round(s.avoids_mile, 1),
                "avoids": s.avoids,
                "mile": round(s.mile, 1),
                "lat": round(s.point[0], 5),
                "lon": round(s.point[1], 5),
                "start": (departure + timedelta(seconds=s.start_s)).isoformat(),
                "end": (departure + timedelta(seconds=s.end_s)).isoformat(),
                # When the weather ahead clears; a longer stop is the driver's rest after that.
                "weather_until": (departure + timedelta(seconds=s.start_s + s.weather_s)).isoformat()
                if s.weather_s
                else None,
            }
            for s in stops
        ],
        "arrival": (departure + timedelta(seconds=route.duration_s)).isoformat(),
        "summary": {
            "no_travel_mi": _up(risk.no_travel_mi),
            "severe_mi": _up(risk.severe_mi),
            "high_mi": _up(risk.high_mi),
            "moderate_mi": round(risk.miles_by_level[RiskLevel.MODERATE], 1),
            "low_mi": round(risk.miles_by_level[RiskLevel.LOW], 1),
            "unknown_mi": _up(risk.unknown_mi),
            "average_risk": round(risk.average_risk, 2),
            # None when nothing on the route has a forecast: unknown is not Low.
            "worst_level": _worst_level(risk),
        },
        "hazards": hazards,
        "geometry": [[round(lon, 5), round(lat, 5)] for (lat, lon), _ in samples],
        "elapsed_s": [round(seconds) for _, seconds in samples],
        "checkpoints": checkpoints,
    }


def _worst_level(risk: RouteRisk) -> int | None:
    known = [level for level, miles in risk.miles_by_level.items() if miles > 0]
    return int(max(known)) if known else None


def _miles(total: float, step: float) -> list[float]:
    count = max(int(total / step), 1)
    return [total * i / count for i in range(count + 1)]


def _notes(routes: list[Route], risks: list[RouteRisk], max_offset_mi: float = 0.0) -> list[str]:
    notes = []
    if len(routes) < TARGET_ROUTES:
        notes.append(f"Only {len(routes)} distinct truck route(s) found between these places.")
    if any(r.source != "valhalla" for r in routes):
        notes.append(
            "Truck routing was unavailable, so these are car routes without truck restrictions. "
            "Arrival times use car speeds, so weather is read earlier than a truck would get there."
        )
    if any(r.unknown_mi > 0 for r in risks):
        notes.append("Some checkpoints have no forecast (beyond the forecast range or the weather service failed).")
    if max_offset_mi > OFFSET_NOTE_MI:
        notes.append(
            f"Long trip: to stay within the weather service's limits, some checkpoint forecasts are read up to "
            f"{max_offset_mi:.0f} mi away. A storm smaller than that can be missed; check local conditions."
        )
    return notes


def _verdict(risk: RouteRisk) -> dict:
    if risk.no_travel_mi > 0:
        return {
            "status": "delay",
            "message": "Every route crosses No Travel conditions at this departure time. Delay the trip.",
        }
    if risk.severe_mi > 0:
        return {"status": "caution", "message": "Best route still has Severe weather. Drive with caution or delay."}
    if risk.high_mi > 0:
        return {"status": "caution", "message": "Best route has some High-risk stretches."}
    known_mi = sum(risk.miles_by_level.values())
    if known_mi == 0:
        return {"status": "unknown", "message": "No forecast is available for this route. Check conditions before you leave."}
    if risk.unknown_mi > 0:
        return {
            "status": "caution",
            "message": f"No High or Severe weather where forecast, but {risk.unknown_mi:,.0f} mi have no forecast.",
        }
    return {"status": "go", "message": "No High or Severe weather expected on the recommended route."}


def _heatmap(grid: list[LatLon], series, start: datetime, load_lb: float, hours: int) -> dict:
    risk_rows = []
    for s in series:
        row = []
        for h in range(hours + 1):
            weather = s.at(start + timedelta(hours=h))
            row.append(NO_DATA if weather is None else int(assess(weather, load_lb).level))
        risk_rows.append(row)
    return {
        "start": start.isoformat(),
        "hours": hours,
        "points": [[lon, lat] for lat, lon in grid],
        "risk": risk_rows,
    }
