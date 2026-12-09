import pytest

from routing.domain.risk import RiskLevel as R
from routing.domain.risk import Weather, assess, classify_rain, classify_snow, classify_wind


@pytest.mark.parametrize(
    "mph, level",
    [(0, R.LOW), (24.9, R.LOW), (25, R.MODERATE), (34.9, R.MODERATE), (35, R.HIGH), (44.9, R.HIGH),
     (45, R.SEVERE), (54.9, R.SEVERE), (55, R.NO_TRAVEL), (80, R.NO_TRAVEL)],
)
def test_wind_bands_light_load(mph, level):
    assert classify_wind(mph, load_lb=10_000) == level


@pytest.mark.parametrize(
    "inches, level",
    [(0, R.LOW), (0.099, R.LOW), (0.10, R.MODERATE), (0.25, R.HIGH), (0.50, R.SEVERE),
     (1.00, R.SEVERE), (1.01, R.NO_TRAVEL)],
)
def test_rain_bands(inches, level):
    assert classify_rain(inches) == level


@pytest.mark.parametrize(
    "inches, level",
    [(0.49, R.LOW), (0.5, R.MODERATE), (1.0, R.HIGH), (2.0, R.SEVERE), (3.0, R.SEVERE), (3.01, R.NO_TRAVEL)],
)
def test_snow_bands(inches, level):
    assert classify_snow(inches) == level


@pytest.mark.parametrize(
    "mph, load, level",
    [
        (60, 0, R.NO_TRAVEL),           # >= 55 is No Travel for any load
        (50, 30_000, R.SEVERE),         # rule needs > 30,000
        (50, 30_001, R.NO_TRAVEL),
        (40, 40_000, R.HIGH),           # rule needs > 40,000
        (40, 40_001, R.SEVERE),
        (40, 35_000, R.HIGH),           # heavy but not very heavy: High stays High
        (30, 79_000, R.MODERATE),       # load rules only touch 35+ mph
    ],
)
def test_load_rules(mph, load, level):
    assert classify_wind(mph, load) == level


def test_overall_is_worst_factor_with_reasons():
    result = assess(Weather(wind_mph=40, rain_in_hr=0.6, snow_in_hr=0), load_lb=45_000)
    assert result.level == R.SEVERE
    assert result.wind == R.SEVERE and result.rain == R.SEVERE
    assert any("45,000 lb" in r for r in result.reasons)
    assert any("Rain" in r for r in result.reasons)


def test_calm_has_no_reasons():
    assert assess(Weather(5, 0, 0), 20_000).reasons == ()
