"""Shared numerical shapes and locator results for third-party strategy/locator plugins."""

from typing import NotRequired, TypedDict

import numpy as np
from numpy.typing import NDArray

FloatArray = NDArray[np.float64]


class Cap(TypedDict):
    id: NotRequired[str]
    lat: float
    lon: float
    radius_km: float


class Cell(TypedDict):
    bounds: list[float]
    kind: str


class Point(TypedDict):
    lat: float
    lon: float


class Region(TypedDict):
    status: str
    area_lower_km2: float
    area_upper_km2: float
    area_estimate_km2: float
    area_error_bound_km2: float
    estimate: None
    cells: list[Cell]
    contains_endpoint: NotRequired[bool | None]
    contains_client: NotRequired[bool | None]
    contains_reference_endpoint: NotRequired[bool]
    contains_reference_client: NotRequired[bool]
    constraint_model: NotRequired[str]


class PointEstimate(TypedDict):
    status: str
    estimate: Point | None
    reason: NotRequired[str]
    weighted_residual: NotRequired[float]
    endpoint_error_km: NotRequired[float | None]
    client_error_km: NotRequired[float | None]
    reference_distance_km: NotRequired[float | None]
    error_basis: NotRequired[str]
