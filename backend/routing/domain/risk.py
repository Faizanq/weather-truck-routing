"""Weather risk classification from the assessment's risk and load tables.

Bands are read as half-open ranges: each band includes its lower bound and
excludes its upper bound, so 25 mph is Moderate and 0.25 in/hr of rain is
High. Rain and snow above 1.00 / 3.00 in/hr are No Travel; exactly 1.00 /
3.00 stays Severe, because the table writes those cells as ">".

Gusts are not in the brief's table. A high-sided trailer is pushed over by gusts,
not by the average, so gusts get their own bands 10 mph above the sustained ones
(our assumption, in line with common high-profile-vehicle advisories) and the
same load adjustment. The overall level is the worst of wind, gusts, rain, snow.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum


class RiskLevel(IntEnum):
    LOW = 0
    MODERATE = 1
    HIGH = 2
    SEVERE = 3
    NO_TRAVEL = 4

    @property
    def label(self) -> str:
        return self.name.replace("_", " ").title()


# Lower bounds of Moderate, High and Severe. The No Travel bound sits apart
# because wind treats it as inclusive and rain/snow as exclusive.
WIND_BANDS_MPH = (25.0, 35.0, 45.0)
WIND_NO_TRAVEL_MPH = 55.0
GUST_BANDS_MPH = (35.0, 45.0, 55.0)
GUST_NO_TRAVEL_MPH = 65.0
RAIN_BANDS_IN_HR = (0.10, 0.25, 0.50)
RAIN_NO_TRAVEL_IN_HR = 1.00
SNOW_BANDS_IN_HR = (0.5, 1.0, 2.0)
SNOW_NO_TRAVEL_IN_HR = 3.0

HEAVY_LOAD_LB = 30_000
VERY_HEAVY_LOAD_LB = 40_000


@dataclass(frozen=True)
class Weather:
    wind_mph: float
    rain_in_hr: float
    snow_in_hr: float
    gust_mph: float | None = None


@dataclass(frozen=True)
class Assessment:
    level: RiskLevel
    wind: RiskLevel
    gust: RiskLevel
    rain: RiskLevel
    snow: RiskLevel
    reasons: tuple[str, ...]


def _banded(value: float, bands: tuple[float, float, float]) -> RiskLevel:
    level = RiskLevel.LOW
    for step, lower in enumerate(bands, start=1):
        if value >= lower:
            level = RiskLevel(step)
    return level


def classify_wind(
    wind_mph: float,
    load_lb: float,
    bands: tuple[float, float, float] = WIND_BANDS_MPH,
    no_travel: float = WIND_NO_TRAVEL_MPH,
) -> RiskLevel:
    if wind_mph >= no_travel:
        return RiskLevel.NO_TRAVEL
    level = _banded(wind_mph, bands)
    if level == RiskLevel.SEVERE and load_lb > HEAVY_LOAD_LB:
        return RiskLevel.NO_TRAVEL
    if level == RiskLevel.HIGH and load_lb > VERY_HEAVY_LOAD_LB:
        return RiskLevel.SEVERE
    return level


def classify_gust(gust_mph: float | None, load_lb: float) -> RiskLevel:
    if gust_mph is None:
        return RiskLevel.LOW
    return classify_wind(gust_mph, load_lb, GUST_BANDS_MPH, GUST_NO_TRAVEL_MPH)


def classify_rain(rain_in_hr: float) -> RiskLevel:
    if rain_in_hr > RAIN_NO_TRAVEL_IN_HR:
        return RiskLevel.NO_TRAVEL
    return _banded(rain_in_hr, RAIN_BANDS_IN_HR)


def classify_snow(snow_in_hr: float) -> RiskLevel:
    if snow_in_hr > SNOW_NO_TRAVEL_IN_HR:
        return RiskLevel.NO_TRAVEL
    return _banded(snow_in_hr, SNOW_BANDS_IN_HR)


def assess(weather: Weather, load_lb: float) -> Assessment:
    """Overall level is the worst of wind and gusts (load-adjusted), rain and snow."""
    wind = classify_wind(weather.wind_mph, load_lb)
    gust = classify_gust(weather.gust_mph, load_lb)
    rain = classify_rain(weather.rain_in_hr)
    snow = classify_snow(weather.snow_in_hr)
    level = max(wind, gust, rain, snow)

    reasons: list[str] = []
    if level > RiskLevel.LOW:
        if wind == level:
            unadjusted = classify_wind(weather.wind_mph, 0)
            note = f" with {load_lb:,.0f} lb load" if unadjusted != wind else ""
            reasons.append(f"Wind {weather.wind_mph:.0f} mph{note}")
        if gust == level:
            unadjusted = classify_gust(weather.gust_mph, 0)
            note = f" with {load_lb:,.0f} lb load" if unadjusted != gust else ""
            reasons.append(f"Gusts {weather.gust_mph:.0f} mph{note}")
        if rain == level:
            reasons.append(f"Rain {weather.rain_in_hr:.2f} in/hr")
        if snow == level:
            reasons.append(f"Snow {weather.snow_in_hr:.2f} in/hr")
    return Assessment(level, wind, gust, rain, snow, tuple(reasons))
