"""Source-free latency obfuscation models for unseen probe IPs.

All predictors operate without current-RTT access and without exact-IP history
for unseen sources. Delays rely strictly on propagation geometry, optional
public-anchor lower-envelope stretch calibration, and DB-IP/GeoIP coordinates.
"""

from collections.abc import Sequence

import numpy as np

from backend.geolocation.calibration import fit_lower_envelope
from backend.geolocation.geometry import EARTH_RADIUS_KM, distance_km
from backend.models import Location, StrategyConfig, VantagePoint
from backend.obfuscation.adaptive import optimize as optimize_adaptive

VERSION = "source-free-geo-bestline-v1"
DEFAULT_SPEED_KM_PER_MS = 200.0


def fit_anchor_bestline_prior(
    calibration_rows: Sequence[dict],
    train_anchor_ids: Sequence[int],
    speed: float = DEFAULT_SPEED_KM_PER_MS,
    min_distance_km: float = 50.0,
) -> dict:
    """Fit a global lower-envelope RTT(distance) prior on training anchors only.

    Uses the existing ``fit_lower_envelope`` LP (``slope >= 2/speed, intercept >= 0``).
    Validation anchors never enter the fit and are audited separately for lower-bound
    violations.
    """
    train_set = set(train_anchor_ids)
    train_rows = [
        r
        for r in calibration_rows
        if r["anchor_id"] in train_set and float(r["distance_km"]) > min_distance_km
    ]
    val_rows = [
        r
        for r in calibration_rows
        if r["anchor_id"] not in train_set and float(r["distance_km"]) > min_distance_km
    ]
    distances = [float(r["distance_km"]) for r in train_rows]
    rtts = [float(r["min_ms"]) for r in train_rows]
    envelope = fit_lower_envelope(distances, rtts, speed=speed)
    slope = envelope["slope_ms_per_km"]
    intercept = envelope["intercept_ms"]
    val_violations = sum(
        1 for r in val_rows if slope * float(r["distance_km"]) + intercept > float(r["min_ms"]) + 1e-6
    )
    train_ratios = [float(r["min_ms"]) / (2.0 * float(r["distance_km"]) / speed) for r in train_rows]
    val_ratios = [float(r["min_ms"]) / (2.0 * float(r["distance_km"]) / speed) for r in val_rows]
    return {
        "algorithm_version": "cbg-bestline-lp-v1",
        "speed_km_per_ms": float(speed),
        "slope_ms_per_km": slope,
        "intercept_ms": intercept,
        "effective_speed_km_per_ms": 2.0 / slope,
        "stretch_factor": slope * speed / 2.0,
        "train_anchor_ids": sorted(train_set),
        "train_sample_count": len(train_rows),
        "validation_sample_count": len(val_rows),
        "validation_lower_bound_violations": val_violations,
        "train_min_stretch": float(min(train_ratios)) if train_ratios else None,
        "validation_min_stretch": float(min(val_ratios)) if val_ratios else None,
        "empirical_only": True,
        "confidence_guarantee": False,
    }


def target_floor_ms(
    probe_lat: float,
    probe_lon: float,
    target_lat: float,
    target_lon: float,
    radius_km: float,
    speed: float = DEFAULT_SPEED_KM_PER_MS,
) -> float:
    """Minimum RTT required for a probe cap to cover the entire geodesic disk B(target, radius)."""
    farthest = min(
        np.pi * EARTH_RADIUS_KM,
        float(distance_km(probe_lat, probe_lon, target_lat, target_lon)) + float(radius_km),
    )
    return 2.0 * farthest / float(speed)


def triangle_upper_bound_ms(
    server_lat: float,
    server_lon: float,
    target_lat: float,
    target_lon: float,
    radius_km: float,
    speed: float = DEFAULT_SPEED_KM_PER_MS,
) -> float:
    """GeoIP-free worst-case required delay via spherical triangle inequality.

    For any probe coordinate v satisfying r_i >= 2 d(v, server) / speed,
    T_i(Q) - r_i <= 2 (d(server, target) + radius_km) / speed.
    """
    return target_floor_ms(server_lat, server_lon, target_lat, target_lon, radius_km, speed)


def _extract_geo(source_feature: dict | None) -> tuple[float | None, float | None]:
    if not source_feature:
        return None, None
    geo = source_feature.get("geo_lookup", source_feature)
    lat, lon = geo.get("lat"), geo.get("lon")
    if lat is None or lon is None:
        return None, None
    return float(lat), float(lon)


def predict_source_free_region_delay(
    source_feature: dict | None,
    server_lat: float,
    server_lon: float,
    target_lat: float,
    target_lon: float,
    radius_km: float = 500.0,
    speed: float = DEFAULT_SPEED_KM_PER_MS,
    cap_ms: float = 25.0,
    slope_ms_per_km: float | None = None,
    intercept_ms: float = 0.0,
) -> dict:
    """Predict non-negative delay for an unseen probe IP without reading current RTT.

    When ``slope_ms_per_km`` is None, uses pure physical propagation speed ``2 / speed``
    with zero historical RTT inputs (``SourceFreeGeoBound``). When fitted from public
    anchors, uses ``slope_ms_per_km * d + intercept_ms`` (``SourceFreeAnchorBestline``).
    Missing GeoIP falls back conservatively to ``min(cap_ms, triangle_upper_bound_ms)``.
    """
    eff_slope = float(2.0 / speed) if slope_ms_per_km is None else float(slope_ms_per_km)
    eff_intercept = float(intercept_ms)
    mode = "physics" if slope_ms_per_km is None else "anchor_bestline"
    tri_bound = triangle_upper_bound_ms(
        server_lat, server_lon, target_lat, target_lon, radius_km, speed
    )
    lat, lon = _extract_geo(source_feature)
    if lat is None or lon is None:
        required = tri_bound
        delay = min(float(cap_ms), required)
        return {
            "mode": mode,
            "status": "FALLBACK_NO_GEOIP",
            "delay_ms": float(delay),
            "required_ms": float(required),
            "baseline_lower_ms": None,
            "desired_floor_ms": None,
            "triangle_upper_bound_ms": float(tri_bound),
            "distance_to_server_km": None,
            "cap_limited": bool(required > cap_ms + 1e-7),
            "geo_available": False,
            "source_history_used": False,
            "current_rtt_used": False,
            "confidence_guarantee": False,
        }
    dist_server = float(distance_km(lat, lon, server_lat, server_lon))
    lower_rtt = max(0.0, eff_slope * dist_server + eff_intercept)
    desired = target_floor_ms(lat, lon, target_lat, target_lon, radius_km, speed)
    required = max(0.0, desired - lower_rtt)
    cap_limited = bool(required > cap_ms + 1e-7)
    delay = min(float(cap_ms), required)
    status = "INFEASIBLE_UNDER_BOUND" if cap_limited else "READY_SOURCE_FREE"
    return {
        "mode": mode,
        "status": status,
        "delay_ms": float(delay),
        "required_ms": float(required),
        "baseline_lower_ms": float(lower_rtt),
        "desired_floor_ms": float(desired),
        "triangle_upper_bound_ms": float(tri_bound),
        "distance_to_server_km": dist_server,
        "cap_limited": cap_limited,
        "geo_available": True,
        "policy_coordinates": {"lat": lat, "lon": lon},
        "source_history_used": False,
        "current_rtt_used": False,
        "confidence_guarantee": False,
    }


def region_case_verdict(
    decisions: Sequence[dict],
    source_cap_ms: float = 25.0,
    mean_budget_ms: float = 25.0,
) -> dict:
    """Aggregate per-source statuses into a region-level feasibility verdict."""
    if not decisions:
        return {"status": "UNCERTAIN", "accepted": False, "confidence_guarantee": False}
    required = [float(d["required_ms"]) for d in decisions]
    if max(required) > source_cap_ms + 1e-7 or float(np.mean(required)) > mean_budget_ms + 1e-7:
        return {
            "status": "INFEASIBLE_UNDER_BOUND",
            "reason": "required delay under lower bound exceeds per-source cap or mean budget",
            "accepted": False,
            "confidence_guarantee": False,
        }
    if any(not d.get("geo_available", True) for d in decisions):
        return {
            "status": "FALLBACK_NO_GEOIP",
            "reason": "missing source GeoIP; conservative triangle bound applied",
            "accepted": True,
            "confidence_guarantee": False,
        }
    if all(d.get("source_history_used") for d in decisions):
        return {
            "status": "READY_EMPIRICAL",
            "reason": "known exact-IP history and empirical margin within budget",
            "accepted": True,
            "confidence_guarantee": False,
        }
    return {
        "status": "READY_SOURCE_FREE",
        "reason": "source-free geometric/anchor lower bound within budget; empirical only",
        "accepted": True,
        "confidence_guarantee": False,
    }


def predict_hybrid_region_delay(
    history_model: dict,
    source_feature: dict | None,
    source_ip: str,
    margin: dict,
    server_lat: float,
    server_lon: float,
    target_lat: float,
    target_lon: float,
    radius_km: float = 500.0,
    speed: float = DEFAULT_SPEED_KM_PER_MS,
    cap_ms: float = 25.0,
    slope_ms_per_km: float | None = None,
    intercept_ms: float = 0.0,
) -> dict:
    """Source-aware exact-IP + safety margin when known; source-free bound when unseen."""
    exact = [r for r in history_model.get("records", []) if r.get("source_ip") == source_ip]
    lat, lon = _extract_geo(source_feature)
    if exact and lat is not None and lon is not None and margin.get("transition_count", 0) >= 2:
        baseline = min(float(r["baseline_min_ms"]) for r in exact)
        lower_rtt = max(0.0, baseline - float(margin["margin_ms"]))
        desired = target_floor_ms(lat, lon, target_lat, target_lon, radius_km, speed)
        required = max(0.0, desired - lower_rtt)
        cap_limited = bool(required > cap_ms + 1e-7)
        return {
            "mode": "hybrid_known_exact_ip",
            "status": "INFEASIBLE_UNDER_BOUND" if cap_limited else "READY_EMPIRICAL",
            "delay_ms": float(min(cap_ms, required)),
            "required_ms": float(required),
            "baseline_lower_ms": float(lower_rtt),
            "desired_floor_ms": float(desired),
            "cap_limited": cap_limited,
            "geo_available": True,
            "source_history_used": True,
            "current_rtt_used": False,
            "confidence_guarantee": False,
        }
    return predict_source_free_region_delay(
        source_feature=source_feature,
        server_lat=server_lat,
        server_lon=server_lon,
        target_lat=target_lat,
        target_lon=target_lon,
        radius_km=radius_km,
        speed=speed,
        cap_ms=cap_ms,
        slope_ms_per_km=slope_ms_per_km,
        intercept_ms=intercept_ms,
    )


def optimize_source_free_adaptive(
    raw: np.ndarray,
    vps: Sequence[VantagePoint],
    server_location: Location,
    config: StrategyConfig,
    speed: float = DEFAULT_SPEED_KM_PER_MS,
    slope_ms_per_km: float | None = None,
    intercept_ms: float = 0.0,
    statistic: str = "min",
    protected: np.ndarray | None = None,
    missing_geo_vp_ids: set[str] | None = None,
) -> tuple[np.ndarray, dict]:
    """Source-free multi-VP area expansion via geometric/bestline RTT surrogate.

    Known VPs (``vp.policy_known`` and in ``config.training_vp_ids`` if provided)
    use their observed baseline RTT. Unseen VPs NEVER touch ``raw[i]``: their
    baseline RTT is predicted purely from ``vp.policy_location`` (or ``vp`` when
    no separate policy_location is set) to ``server_location`` using
    ``slope_ms_per_km * distance + intercept_ms``. VPs marked in
    ``missing_geo_vp_ids`` receive a conservative constant fallback capped by
    budget instead of distance prediction.
    """
    raw = np.asarray(raw, dtype=float)
    budget = config.delay_budget_ms if config.delay_budget_ms is not None else 50.0
    eff_slope = float(2.0 / speed) if slope_ms_per_km is None else float(slope_ms_per_km)
    eff_intercept = float(intercept_ms)
    missing_ids = set(missing_geo_vp_ids or ())
    trained = (
        set(config.training_vp_ids) if config.training_vp_ids is not None else {v.id for v in vps}
    )

    surrogate_raw = np.zeros_like(raw, dtype=float)
    opt_vps: list[VantagePoint] = []
    source_modes: dict[str, str] = {}
    predicted_rtts: dict[str, float | None] = {}

    for i, vp in enumerate(vps):
        is_known = bool(vp.policy_known and vp.id in trained)
        if is_known:
            surrogate_raw[i] = raw[i]
            opt_vps.append(vp)
            source_modes[vp.id] = "known_history"
            predicted_rtts[vp.id] = None
        elif vp.id in missing_ids:
            # Missing GeoIP: keep unseen so adaptive assigns constant unknown fallback
            # without touching raw[i].
            surrogate_raw[i] = np.nan
            finite_count = int(np.sum(np.isfinite(raw[i])))
            surrogate_raw[i, : max(1, finite_count)] = 100.0
            opt_vps.append(vp.model_copy(update={"policy_known": False}))
            source_modes[vp.id] = "missing_geoip_fallback"
            predicted_rtts[vp.id] = None
        else:
            pos = vp.policy_location or vp
            dist = float(distance_km(pos.lat, pos.lon, server_location.lat, server_location.lon))
            pred = max(0.0, eff_slope * dist + eff_intercept)
            finite_mask = np.isfinite(raw[i])
            if np.any(finite_mask):
                surrogate_raw[i] = np.where(finite_mask, pred, np.nan)
            else:
                surrogate_raw[i] = pred
            opt_vps.append(vp.model_copy(update={"policy_known": True}))
            source_modes[vp.id] = "source_free_prior"
            predicted_rtts[vp.id] = pred

    fallback_delay = min(budget, config.average_budget_ms)
    opt_config = config.model_copy(
        update={
            "name": "adaptive",
            "training_vp_ids": None,
            "unknown_delay_ms": fallback_delay if missing_ids else config.unknown_delay_ms,
        }
    )
    _, opt_report = optimize_adaptive(
        surrogate_raw,
        opt_vps,
        np.zeros(len(opt_vps)),
        opt_config,
        speed=speed,
        statistic=statistic,
        protected=protected,
    )
    delays = np.array([opt_report["per_vp_delay_ms"][v.id] for v in vps], dtype=float)
    report = {
        **opt_report,
        "algorithm_version": VERSION,
        "prior_slope_ms_per_km": eff_slope,
        "prior_intercept_ms": eff_intercept,
        "source_modes": source_modes,
        "predicted_baseline_rtt_ms": predicted_rtts,
        "unseen_true_rtt_used": False,
        "truth_used_by_optimizer": False,
    }
    return raw + delays[:, None], report
