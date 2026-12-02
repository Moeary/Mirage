"""Spherical CBG-inspired caps with optional per-landmark bestlines and naive WLS.

Uncalibrated landmarks use an explicit speed assumption. Optional empirical
calibration does not make this implementation a full replication of CBG.
"""

from collections.abc import Sequence

import numpy as np
from numpy.typing import ArrayLike
from scipy.optimize import least_squares

from backend.geolocation.geometry import (
    EARTH_AREA_KM2,
    EARTH_RADIUS_KM,
    distance_km,
    rtt_radius_km,
)
from backend.models import VantagePoint
from backend.types import Cap, PointEstimate, Region


def constraints(vps: Sequence[VantagePoint], rtts: ArrayLike, speed: float) -> list[Cap]:
    radii = rtt_radius_km(rtts, speed)
    return [
        {
            "id": vp.id,
            "lat": vp.lat,
            "lon": vp.lon,
            "radius_km": float((rtt - vp.calibration.intercept_ms) / vp.calibration.slope_ms_per_km)
            if vp.calibration
            else float(r),
        }
        for vp, r, rtt in zip(vps, radii, rtts, strict=True)
    ]


def contains(caps: Sequence[Cap], lat: float, lon: float) -> bool:
    return all(
        float(distance_km(c["lat"], c["lon"], lat, lon)) <= c["radius_km"] + 1e-7 for c in caps
    )


def candidate_region(caps: Sequence[Cap], depth: int = 5, include_geometry: bool = True) -> Region:
    """Conservative adaptive cover over the ENTIRE sphere, with exact cell areas.

    Cells use sin(latitude), longitude. The max center-to-cell path length
    bounds geodesic distance by triangle inequality. Accepted cells give an
    area lower bound; unresolved boundary cells give the upper bound. No
    sampled point is used to claim a unique location or an empty intersection.
    """
    if any(c["radius_km"] < 0 for c in caps):
        return _region_result([], [], "inconsistent", include_geometry)
    if not caps or all(c["radius_km"] >= np.pi * EARTH_RADIUS_KM for c in caps):
        return {
            "status": "unconstrained",
            "area_lower_km2": float(EARTH_AREA_KM2),
            "area_upper_km2": float(EARTH_AREA_KM2),
            "area_estimate_km2": float(EARTH_AREA_KM2),
            "area_error_bound_km2": 0.0,
            "estimate": None,
            "cells": [],
        }
    # Pairwise disjoint caps prove inconsistency without resolution dependence.
    for i, a in enumerate(caps):
        for b in caps[i + 1 :]:
            if (
                float(distance_km(a["lat"], a["lon"], b["lat"], b["lon"]))
                > a["radius_km"] + b["radius_km"] + 1e-7
            ):
                return _region_result([], [], "inconsistent", include_geometry)
    ss, ll = np.linspace(-1, 1, 13), np.linspace(-180, 180, 25)
    cells = np.array(
        [(s0, s1, l0, l1) for s0, s1 in zip(ss[:-1], ss[1:]) for l0, l1 in zip(ll[:-1], ll[1:])]
    )
    accepted, boundary = [], []
    for level in range(depth + 1):
        if not len(cells):
            break
        s0, s1, l0, l1 = cells.T
        lat = np.rad2deg(np.arcsin((s0 + s1) / 2))
        lat0, lat1 = np.rad2deg(np.arcsin(s0)), np.rad2deg(np.arcsin(s1))
        lon = (l0 + l1) / 2
        # A path via meridian then parallel is always an upper bound, including at poles.
        rho = EARTH_RADIUS_KM * np.deg2rad(np.maximum(lat - lat0, lat1 - lat) + (l1 - l0) / 2)
        inside, possible = np.ones(len(cells), bool), np.ones(len(cells), bool)
        for cap in caps:
            d = distance_km(cap["lat"], cap["lon"], lat, lon)
            inside &= d + rho <= cap["radius_km"]
            possible &= d - rho <= cap["radius_km"] + 1e-7
        accepted.extend(cells[inside].tolist())
        unresolved = cells[possible & ~inside]
        if level == depth:
            boundary.extend(unresolved.tolist())
            break
        if not len(unresolved):
            cells = np.empty((0, 4))
            continue
        a, b, c, d = unresolved.T
        sm, lm = (a + b) / 2, (c + d) / 2
        cells = np.concatenate(
            [
                np.column_stack(z)
                for z in [(a, sm, c, lm), (a, sm, lm, d), (sm, b, c, lm), (sm, b, lm, d)]
            ]
        )
    status = (
        "candidate_region" if accepted else ("resolution_limited" if boundary else "inconsistent")
    )
    return _region_result(accepted, boundary, status, include_geometry)


def _region_result(
    accepted: list[list[float]], boundary: list[list[float]], status: str, include_geometry: bool
) -> Region:
    def area(cells):
        return sum(EARTH_RADIUS_KM**2 * (s1 - s0) * np.deg2rad(l1 - l0) for s0, s1, l0, l1 in cells)

    lower, upper = area(accepted), area(accepted) + area(boundary)
    geometry = []
    if include_geometry:
        for kind, cells in [("inside", accepted), ("boundary", boundary)]:
            for s0, s1, l0, l1 in cells:
                geometry.append(
                    {
                        "bounds": [
                            float(np.rad2deg(np.arcsin(s0))),
                            l0,
                            float(np.rad2deg(np.arcsin(s1))),
                            l1,
                        ],
                        "kind": kind,
                    }
                )
    return {
        "status": status,
        "area_lower_km2": lower,
        "area_upper_km2": upper,
        "area_estimate_km2": (lower + upper) / 2,
        "area_error_bound_km2": (upper - lower) / 2,
        "estimate": None,
        "cells": geometry,
    }


def weighted_least_squares(
    vps: Sequence[VantagePoint], rtts: ArrayLike, speed: float
) -> PointEstimate:
    """Heuristic attacker treating upper bounds as distances; no accuracy guarantee."""
    if len(vps) < 3:
        return {
            "status": "insufficient_vps",
            "estimate": None,
            "reason": "At least three VPs required",
        }
    if len({(vp.lat, vp.lon) for vp in vps}) < 3:
        return {
            "status": "degenerate_geometry",
            "estimate": None,
            "reason": "At least three distinct VP coordinates required",
        }
    if np.all(rtt_radius_km(rtts, speed) >= np.pi * EARTH_RADIUS_KM):
        return {"status": "unconstrained", "estimate": None}
    lat = np.array([vp.lat for vp in vps])
    lon = np.array([vp.lon for vp in vps])
    radii = rtt_radius_km(rtts, speed)
    weights = 1 / np.maximum(radii, 100)

    def residual(x):
        return (distance_km(lat, lon, x[0], x[1]) - radii) * weights

    # Coarse global starts avoid silently restricting the answer to the true location.
    starts = np.array(
        [(p, longitude) for p in [-75, -45, -15, 15, 45, 75] for longitude in range(-180, 180, 30)]
        + list(zip(lat, lon))
    )
    costs = np.array([np.sum(residual(x) ** 2) for x in starts])
    fits = [
        least_squares(
            residual,
            np.clip(start, [-89.999, -179.999], [89.999, 179.999]),
            bounds=([-90, -180], [90, 180]),
            max_nfev=150,
        )
        for start in starts[np.argsort(costs)[:4]]
    ]
    best = min(fits, key=lambda fit: float(np.sum(fit.fun**2)))
    return {
        "status": "heuristic" if best.success else "optimization_incomplete",
        "estimate": {"lat": float(best.x[0]), "lon": float(best.x[1])},
        "weighted_residual": float(np.sum(best.fun**2)),
        "reason": "Uncalibrated RTT-as-distance WLS; a point estimate is not ground truth",
    }
