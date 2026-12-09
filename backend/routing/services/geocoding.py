"""Place search via Photon (OpenStreetMap data, no API key)."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from django.core.cache import cache

from .http import UpstreamError, client

log = logging.getLogger(__name__)

PHOTON_URL = "https://photon.komoot.io/api/"
CACHE_SECONDS = 24 * 60 * 60
LATLON_RE = re.compile(r"^\s*(-?\d{1,2}(?:\.\d+)?)\s*,\s*(-?\d{1,3}(?:\.\d+)?)\s*$")


@dataclass(frozen=True)
class Place:
    label: str
    lat: float
    lon: float


def search(query: str, limit: int = 5) -> list[Place]:
    query = query.strip()
    if not query:
        return []
    if m := LATLON_RE.match(query):
        lat, lon = float(m.group(1)), float(m.group(2))
        if -90 <= lat <= 90 and -180 <= lon <= 180:
            return [Place(label=f"{lat:.4f}, {lon:.4f}", lat=lat, lon=lon)]

    key = f"geo:{query.lower()}:{limit}"
    if (cached := cache.get(key)) is not None:
        return cached
    try:
        with client(timeout=10.0) as http:
            resp = http.get(PHOTON_URL, params={"q": query, "limit": limit, "lang": "en"})
            resp.raise_for_status()
            features = resp.json().get("features", [])
    except Exception as exc:
        log.warning("photon search failed: %s", exc)
        raise UpstreamError("Place search is unavailable, try again shortly") from exc

    places = [_place(f) for f in features]
    cache.set(key, places, CACHE_SECONDS)
    return places


def _place(feature: dict) -> Place:
    props = feature.get("properties", {})
    lon, lat = feature["geometry"]["coordinates"]
    parts = [props.get("name"), props.get("city"), props.get("state"), props.get("countrycode")]
    seen: list[str] = []
    for p in parts:
        if p and p not in seen:
            seen.append(p)
    return Place(label=", ".join(seen) or f"{lat:.4f}, {lon:.4f}", lat=lat, lon=lon)
