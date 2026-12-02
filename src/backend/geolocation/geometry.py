import numpy as np
from numpy.typing import ArrayLike

from backend.types import FloatArray

EARTH_RADIUS_KM = 6371.0088
EARTH_AREA_KM2 = 4 * np.pi * EARTH_RADIUS_KM**2


def distance_km(
    lat1: ArrayLike, lon1: ArrayLike, lat2: ArrayLike, lon2: ArrayLike
) -> np.float64 | FloatArray:
    """Vectorized great-circle distance, stable at poles and the antimeridian."""
    p1, p2 = np.deg2rad(lat1), np.deg2rad(lat2)
    dp, dl = p2 - p1, np.deg2rad(np.asarray(lon2) - np.asarray(lon1))
    a = np.sin(dp / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_KM * np.arcsin(np.sqrt(np.clip(a, 0, 1)))


def rtt_radius_km(rtt_ms: ArrayLike, speed_km_per_ms: float) -> np.float64 | FloatArray:
    """RTT/2 is a travel-time bound, not an exact one-way delay measurement."""
    return np.minimum(np.asarray(rtt_ms) * speed_km_per_ms / 2, np.pi * EARTH_RADIUS_KM)
