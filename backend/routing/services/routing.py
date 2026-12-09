"""Truck routes from Valhalla, with detour alternatives and an OSRM fallback.

Valhalla's truck costing often returns fewer than three alternatives on long
lanes. When it does, extra candidates are made by forcing the route through a
via point offset to either side of the fastest route's midpoint, and kept
only if they are genuinely different and not absurdly slower.

The public Valhalla server refuses requests whose locations are more than
1,500 km apart. Longer trips are routed as truck legs between waypoints taken
from OSRM's fastest road path, and detours shift those waypoints sideways.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass

from django.core.cache import cache

from ..domain.geo import LatLon, bearing_deg, decode_polyline, haversine_mi, offset_point
from ..domain.route import Route, overlap_ratio
from .http import UpstreamError, client

log = logging.getLogger(__name__)

VALHALLA_URL = "https://valhalla1.openstreetmap.de/route"
OSRM_URL = "https://router.project-osrm.org/route/v1/driving"

TARGET_ROUTES = 3
MAX_OVERLAP = 0.85  # a candidate sharing more than this with a kept route is a duplicate
MAX_SLOWDOWN = 1.6  # drop detours more than 60% slower than the fastest route
DETOUR_FRACTIONS = (0.12, -0.12, 0.25, -0.25)
TRUCK_TARE_LB = 35_000  # tractor + empty trailer, added to the load for Valhalla
LB_PER_TONNE = 2204.62
CACHE_SECONDS = 60 * 60
PARTIAL_CACHE_SECONDS = 5 * 60  # don't pin a short list for an hour after a transient failure
MIN_REQUEST_GAP_S = 1.05  # the public Valhalla server allows about one request per second
DIRECT_MAX_MI = 925  # the public server refuses locations over 1,500 km (932 mi) apart, straight line
LEG_MAX_MI = 600  # leg length when a trip has to be split
DETOUR_BUDGET_S = 35.0  # stop hunting for alternatives past this, to stay inside the function timeout

_pace_lock = threading.Lock()
_last_request_at = 0.0


@dataclass(frozen=True)
class RouteRequest:
    origin: LatLon
    destination: LatLon
    load_lb: float

    def cache_key(self) -> str:
        o, d = self.origin, self.destination
        return f"routes:{o[0]:.4f},{o[1]:.4f}:{d[0]:.4f},{d[1]:.4f}:{round(self.load_lb, -3):.0f}"


def find_routes(req: RouteRequest) -> list[Route]:
    """Up to three distinct routes, fastest first."""
    cached = cache.get(req.cache_key())
    if cached is not None:
        return cached
    try:
        routes = _valhalla_with_detours(req)
    except UpstreamError as exc:
        log.warning("valhalla failed, falling back to OSRM: %s", exc)
        routes = _osrm(req)
    if not routes:
        raise UpstreamError("No drivable route found between those places")
    routes.sort(key=lambda r: r.duration_s)
    # Fallback car routes and short lists are cached briefly, so truck routing gets retried soon.
    full = len(routes) >= TARGET_ROUTES and all(r.source == "valhalla" for r in routes)
    ttl = CACHE_SECONDS if full else PARTIAL_CACHE_SECONDS
    cache.set(req.cache_key(), routes, ttl)
    return routes


def _valhalla_with_detours(req: RouteRequest) -> list[Route]:
    if haversine_mi(req.origin, req.destination) > DIRECT_MAX_MI:
        return _long_trip_routes(req)
    try:
        routes = _valhalla([req.origin, req.destination], req.load_lb, alternates=TARGET_ROUTES - 1)
    except UpstreamError as exc:
        if "distance" not in str(exc).lower():
            raise
        return _long_trip_routes(req)
    kept: list[Route] = []
    for r in routes:
        _keep_if_distinct(kept, r, fastest=routes[0])

    if len(kept) < TARGET_ROUTES:
        started = time.monotonic()
        fastest = kept[0]
        mid, heading = _heading_at(fastest, fastest.distance_mi / 2)
        span = haversine_mi(req.origin, req.destination)
        for fraction in DETOUR_FRACTIONS:
            if len(kept) >= TARGET_ROUTES or time.monotonic() - started > DETOUR_BUDGET_S:
                break
            via = offset_point(mid, heading + _side(fraction), _detour_miles(fraction, span))
            try:
                candidate = _route_through([req.origin, via, req.destination], req.load_lb)
            except UpstreamError as exc:
                log.info("detour via %s failed: %s", via, exc)
                continue
            _keep_if_distinct(kept, candidate, fastest=fastest)
    return kept


def _long_trip_routes(req: RouteRequest) -> list[Route]:
    """Truck routes for trips past the server's distance cap, built leg by leg."""
    guide = _osrm(req)[0]
    marks = _leg_marks(guide)
    waypoints = [guide.at_mile(m)[0] for m in marks]
    fastest = _route_through([req.origin, *waypoints, req.destination], req.load_lb)
    kept = [fastest]

    started = time.monotonic()
    span = haversine_mi(req.origin, req.destination)
    for fraction in DETOUR_FRACTIONS:
        if len(kept) >= TARGET_ROUTES or time.monotonic() - started > DETOUR_BUDGET_S:
            break
        distance = _detour_miles(fraction, span)
        shifted = []
        for mile in marks:
            point, heading = _heading_at(guide, mile)
            shifted.append(offset_point(point, heading + _side(fraction), distance))
        try:
            candidate = _route_through([req.origin, *shifted, req.destination], req.load_lb)
        except UpstreamError as exc:
            log.info("long-trip detour %+.2f failed: %s", fraction, exc)
            continue
        _keep_if_distinct(kept, candidate, fastest=fastest)
    return kept


def _leg_marks(guide: Route) -> list[float]:
    """Miles along `guide` where a new leg starts, so no leg spans more than LEG_MAX_MI."""
    marks: list[float] = []
    last = guide.points[0]
    for point, mile in zip(guide.points, guide.miles):
        if haversine_mi(last, point) >= LEG_MAX_MI:
            marks.append(mile)
            last = point
    return marks


def _route_through(stops: list[LatLon], load_lb: float) -> Route:
    """One truck route visiting `stops` in order, one request per leg so each stays under the distance cap."""
    legs = [_valhalla([a, b], load_lb, alternates=0)[0] for a, b in zip(stops, stops[1:])]
    points, elapsed = list(legs[0].points), list(legs[0].elapsed_s)
    for leg in legs[1:]:
        offset = elapsed[-1]
        points += leg.points[1:]
        elapsed += [offset + t for t in leg.elapsed_s[1:]]
    return Route(points=points, elapsed_s=elapsed, source="valhalla")


def _side(fraction: float) -> float:
    return 90.0 if fraction > 0 else -90.0


def _detour_miles(fraction: float, span_mi: float) -> float:
    return min(max(abs(fraction) * span_mi, 5.0), 180.0)


def _keep_if_distinct(kept: list[Route], candidate: Route, fastest: Route) -> None:
    if candidate.duration_s > fastest.duration_s * MAX_SLOWDOWN:
        return
    for r in kept:
        if overlap_ratio(candidate, r) > MAX_OVERLAP:
            return
    kept.append(candidate)


def _heading_at(route: Route, mile: float) -> tuple[LatLon, float]:
    point, _ = route.at_mile(mile)
    ahead, _ = route.at_mile(min(mile + 10, route.distance_mi))
    behind, _ = route.at_mile(max(mile - 10, 0))
    return point, bearing_deg(behind, ahead)


def _valhalla(stops: list[LatLon], load_lb: float, alternates: int) -> list[Route]:
    # Detour waypoints can fall well away from roads; let them snap up to 80 km out.
    locations = [{"lat": lat, "lon": lon, "type": "break", "search_cutoff": 80_000} for lat, lon in stops]
    for loc in locations[1:-1]:
        loc["type"] = "through"
    payload = {
        "locations": locations,
        "costing": "truck",
        "costing_options": {"truck": {"weight": round((load_lb + TRUCK_TARE_LB) / LB_PER_TONNE, 2)}},
        "units": "miles",
        "directions_type": "maneuvers",
    }
    if alternates:
        payload["alternates"] = alternates
    resp = _post_paced(payload)
    try:
        body = resp.json()
        if resp.status_code == 400:
            raise UpstreamError(body.get("error", "no route found"))
        trips = [body["trip"]] + [alt["trip"] for alt in body.get("alternates", [])]
        return [_route_from_trip(trip) for trip in trips]
    except UpstreamError:
        raise
    except (ValueError, KeyError, TypeError, IndexError) as exc:  # malformed body or degenerate route
        raise UpstreamError(f"routing service returned an unusable response: {exc}") from exc


def _post_paced(payload: dict):
    """POST to Valhalla at most about once a second, retrying once on rate limits and server errors."""
    global _last_request_at
    for attempt in (1, 2):
        with _pace_lock:
            wait = _last_request_at + MIN_REQUEST_GAP_S - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            _last_request_at = time.monotonic()
        try:
            with client(timeout=20.0) as http:
                resp = http.post(VALHALLA_URL, json=payload)
        except Exception as exc:
            log.warning("valhalla request failed (attempt %d): %s", attempt, type(exc).__name__)
            if attempt == 2:
                raise UpstreamError(f"routing request failed: {exc}") from exc
            continue
        if resp.status_code == 429 or resp.status_code >= 500:
            if attempt == 2:
                raise UpstreamError(f"routing service returned HTTP {resp.status_code}")
            time.sleep(1.5)
            continue
        if resp.status_code >= 400 and resp.status_code != 400:
            raise UpstreamError(f"routing service returned HTTP {resp.status_code}")
        return resp
    raise UpstreamError("routing service unavailable")


def _route_from_trip(trip: dict) -> Route:
    """Concatenate legs and spread each maneuver's time over its own shape points."""
    points: list[LatLon] = []
    elapsed: list[float] = []
    clock = 0.0
    for leg in trip["legs"]:
        shape = decode_polyline(leg["shape"], precision=6)
        leg_elapsed = [0.0] * len(shape)
        leg_clock = 0.0
        for m in leg["maneuvers"]:
            begin, end = m["begin_shape_index"], m["end_shape_index"]
            seg = shape[begin : end + 1]
            seg_miles = [0.0]
            for a, b in zip(seg, seg[1:]):
                seg_miles.append(seg_miles[-1] + haversine_mi(a, b))
            total = seg_miles[-1]
            for offset, miles in enumerate(seg_miles):
                share = miles / total if total > 0 else 0.0
                leg_elapsed[begin + offset] = leg_clock + m["time"] * share
            leg_clock += m["time"]
        skip = 1 if points else 0  # leg n starts where leg n-1 ended
        points.extend(shape[skip:])
        elapsed.extend(clock + t for t in leg_elapsed[skip:])
        clock += leg_clock
    return Route(points=points, elapsed_s=_monotonic(elapsed), source="valhalla")


def _monotonic(values: list[float]) -> list[float]:
    out, peak = [], 0.0
    for v in values:
        peak = max(peak, v)
        out.append(peak)
    return out


def _osrm(req: RouteRequest) -> list[Route]:
    """Car-profile fallback: no truck restrictions, time spread evenly by distance."""
    (olat, olon), (dlat, dlon) = req.origin, req.destination
    url = f"{OSRM_URL}/{olon},{olat};{dlon},{dlat}"
    params = {"alternatives": TARGET_ROUTES, "overview": "full", "geometries": "polyline6"}
    try:
        with client() as http:
            resp = http.get(url, params=params)
            resp.raise_for_status()
            body = resp.json()
    except Exception as exc:
        log.warning("osrm request failed: %s", type(exc).__name__)
        raise UpstreamError("Routing services are unavailable, try again shortly") from exc
    if body.get("code") != "Ok" or not body.get("routes"):
        raise UpstreamError("No drivable route found between those places")

    routes = []
    for r in body["routes"][:TARGET_ROUTES]:
        points = decode_polyline(r["geometry"], precision=6)
        if len(points) < 2:
            continue
        miles = [0.0]
        for a, b in zip(points, points[1:]):
            miles.append(miles[-1] + haversine_mi(a, b))
        total = miles[-1] or 1.0
        elapsed = [r["duration"] * m / total for m in miles]
        routes.append(Route(points=points, elapsed_s=elapsed, source="osrm"))
    if not routes:
        raise UpstreamError("No drivable route found between those places")
    return routes
