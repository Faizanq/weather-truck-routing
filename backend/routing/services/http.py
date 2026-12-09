"""Shared HTTP client settings for the third-party APIs."""

from __future__ import annotations

import httpx

USER_AGENT = "weather-truck-routing/1.0 (assessment demo)"


class UpstreamError(RuntimeError):
    """A routing, geocoding or weather provider failed or returned nothing usable."""


def client(timeout: float = 20.0) -> httpx.Client:
    return httpx.Client(timeout=timeout, headers={"User-Agent": USER_AGENT}, follow_redirects=True)
