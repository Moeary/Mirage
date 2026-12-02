"""Per-landmark lower-envelope bestline LP, following Gueye et al. Section 3.2."""

import numpy as np
from scipy.optimize import linprog

from backend.models import Bestline, CalibrationSample


def fit_bestline(samples: list[CalibrationSample], speed=200):
    fitted = fit_lower_envelope(
        [p.distance_km for p in samples], [p.rtt_ms for p in samples], speed
    )
    return Bestline(**fitted, samples=samples)


def fit_lower_envelope(distances, rtts, speed=200):
    """Numerical LP only; caller retains and labels the location evidence level.

    This does not create a verified Bestline or bypass CalibrationSample rules.
    """
    distances, rtts = np.asarray(distances, float), np.asarray(rtts, float)
    if (
        distances.ndim != 1
        or distances.shape != rtts.shape
        or not np.all(np.isfinite(distances))
        or not np.all(np.isfinite(rtts))
        or np.any(distances < 0)
        or np.any(rtts < 0)
        or not np.isfinite(speed)
        or speed <= 0
    ):
        raise ValueError("Finite, nonnegative matching one-dimensional calibration arrays required")
    if len(distances) < 3 or len(set(distances[distances > 0])) < 2:
        raise ValueError(
            "Bestline needs at least three samples and two distinct positive distances"
        )
    matrix = np.column_stack((distances, np.ones(len(distances))))
    result = linprog(
        -matrix.sum(axis=0),
        A_ub=matrix,
        b_ub=rtts,
        bounds=[(2 / speed, None), (0, None)],
        method="highs",
    )
    if not result.success:
        raise ValueError(f"Calibration contradicts configured baseline slope: {result.message}")
    return {"slope_ms_per_km": float(result.x[0]), "intercept_ms": float(result.x[1])}
