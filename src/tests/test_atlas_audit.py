import numpy as np
import pytest

from backend.geolocation.geometry import EARTH_AREA_KM2, EARTH_RADIUS_KM, distance_km, rtt_radius_km
from backend.geolocation.locators import candidate_region, constraints, contains
from backend.measurement.atlas_audit import exact_dominant_cap
from backend.models import VantagePoint


def test_rtt_units_spherical_distance_and_global_area():
    assert rtt_radius_km(10, 200) == 1000
    assert distance_km(0, 0, 0, 90) == pytest.approx(np.pi * EARTH_RADIUS_KM / 2)
    assert distance_km(0, 179, 0, -179) == pytest.approx(np.pi * EARTH_RADIUS_KM / 90)
    assert distance_km(90, 0, 90, 180) == pytest.approx(0, abs=1e-8)
    assert EARTH_AREA_KM2 == pytest.approx(510_065_880.9728718)
    assert candidate_region([], include_geometry=False)["area_estimate_km2"] == EARTH_AREA_KM2
    assert (
        candidate_region([dict(id="bad", lat=0, lon=0, radius_km=-1)])["status"] == "inconsistent"
    )


@pytest.mark.parametrize("lat,lon,radius", [(0, 179.5, 500), (89, 0, 500), (22.31, 114.16, 64)])
def test_grid_bounds_contain_analytic_cap_area(lat, lon, radius):
    caps = [dict(id="cap", lat=lat, lon=lon, radius_km=radius)]
    analytic = exact_dominant_cap(caps)["area_km2"]
    previous = candidate_region(caps, depth=3, include_geometry=False)
    refined = candidate_region(caps, depth=5, include_geometry=False)
    assert previous["area_lower_km2"] <= analytic <= previous["area_upper_km2"]
    assert refined["area_lower_km2"] <= analytic <= refined["area_upper_km2"]
    assert refined["area_lower_km2"] >= previous["area_lower_km2"] - 1e-7
    assert refined["area_upper_km2"] <= previous["area_upper_km2"] + 1e-7


def test_delay_only_region_inclusion_at_poles_and_antimeridian():
    vps = [
        VantagePoint(id="a", name="a", lat=60, lon=179),
        VantagePoint(id="b", name="b", lat=80, lon=-179),
    ]
    before = constraints(vps, [50, 70], 200)
    after = constraints(vps, [55, 75], 200)
    # Deterministic points check inclusion, never use them to estimate area.
    for lat in range(-90, 91, 10):
        for lon in range(-180, 181, 10):
            if contains(before, lat, lon):
                assert contains(after, lat, lon)
    a, b = (candidate_region(c, depth=4, include_geometry=False) for c in (before, after))
    assert b["area_lower_km2"] >= a["area_lower_km2"] - 1e-7
    assert b["area_upper_km2"] >= a["area_upper_km2"] - 1e-7


def test_dominant_cap_requires_proven_containment():
    small = dict(id="small", lat=0, lon=0, radius_km=100)
    large = dict(id="large", lat=0, lon=1, radius_km=1000)
    assert exact_dominant_cap([small, large])["id"] == "small"
    assert exact_dominant_cap([small, {**large, "radius_km": 100}]) is None
