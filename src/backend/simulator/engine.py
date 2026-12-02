from collections import defaultdict
from typing import Any, Literal

import numpy as np

from backend.geolocation.geometry import distance_km
from backend.geolocation.locators import (
    candidate_region,
    constraints,
    contains,
    weighted_least_squares,
)
from backend.geolocation.statistical import rtt_centroid
from backend.models import ExperimentConfig, Location, StrategyConfig, VantagePoint
from backend.obfuscation import apply_strategy
from backend.obfuscation.adaptive import optimize
from backend.simulator.routing import routed_vps
from backend.types import FloatArray


def default_config() -> ExperimentConfig:
    cities = [
        ("beijing", "北京", 39.9042, 116.4074, 28, 65),
        ("shanghai", "上海", 31.2304, 121.4737, 20, 60),
        ("guangzhou", "广州", 23.1291, 113.2644, 5, 45),
        ("hongkong", "香港", 22.3193, 114.1694, 4, 40),
        ("tokyo", "东京", 35.6762, 139.6503, 55, 80),
        ("singapore", "新加坡", 1.3521, 103.8198, 45, 3),
        ("los_angeles", "洛杉矶", 34.0522, -118.2437, 165, 180),
    ]
    return ExperimentConfig(
        client={"name": "深圳", "lat": 22.5431, "lon": 114.0579, "source": "synthetic"},
        vpn={"name": "新加坡", "lat": 1.3521, "lon": 103.8198, "source": "synthetic"},
        vps=[
            dict(
                id=i,
                name=n,
                lat=a,
                lon=b,
                base_rtt_ms=r,
                reference_rtt_ms=t,
                source="synthetic",
                city=n,
                country={
                    "beijing": "CN",
                    "shanghai": "CN",
                    "guangzhou": "CN",
                    "hongkong": "HK",
                    "tokyo": "JP",
                    "singapore": "SG",
                    "los_angeles": "US",
                }[i],
            )
            for i, n, a, b, r, t in cities
        ],
    )


def endpoint(config: ExperimentConfig, vp: VantagePoint) -> Location:
    location = {"direct": config.client, "vpn": config.vpn, "relay": config.relay}[vp.route]
    assert location is not None  # Validated by ExperimentConfig.
    return location


def _aggregate(samples: FloatArray, statistic: Literal["min", "median", "mean"]) -> FloatArray:
    return {"min": np.nanmin, "median": np.nanmedian, "mean": np.nanmean}[statistic](
        samples, axis=1
    )


def _target(config: ExperimentConfig, strategy: StrategyConfig, vp: VantagePoint) -> float:
    if strategy.profile_override:
        return strategy.overrides.get(vp.id, strategy.default_rtt_ms)
    location = strategy.target or config.vpn
    if (
        vp.reference
        and float(
            distance_km(
                vp.reference.target.lat, vp.reference.target.lon, location.lat, location.lon
            )
        )
        < 1
    ):
        return vp.reference.rtt_ms
    if strategy.use_vpn_reference and strategy.target is None and vp.reference_rtt_ms is not None:
        return vp.reference_rtt_ms
    if (
        not vp.policy_known
        or strategy.training_vp_ids is not None
        and vp.id not in strategy.training_vp_ids
    ):
        return strategy.default_rtt_ms
    source_location = vp.policy_location or vp
    return (
        2
        * float(distance_km(source_location.lat, source_location.lon, location.lat, location.lon))
        / config.network_km_per_ms
        * vp.path_stretch
        + vp.processing_ms
        + vp.asymmetry_ms
    )


def _reference_source(config: ExperimentConfig, strategy: StrategyConfig, vp: VantagePoint) -> str:
    if strategy.name == "full_override":
        return "simulation_override"
    if strategy.profile_override:
        return "configured_profile"
    target = strategy.target or config.vpn
    if (
        vp.reference
        and float(
            distance_km(vp.reference.target.lat, vp.reference.target.lon, target.lat, target.lon)
        )
        < 1
    ):
        return vp.reference.source
    if strategy.use_vpn_reference and strategy.target is None and vp.reference_rtt_ms is not None:
        return "configured_profile"
    if (
        not vp.policy_known
        or strategy.training_vp_ids is not None
        and vp.id not in strategy.training_vp_ids
    ):
        return "unknown_fallback"
    return "synthetic_model"


def simulate(config: ExperimentConfig, include_geometry: bool = True) -> dict[str, Any]:
    saved_config = config
    effective_vps, routing_decisions = routed_vps(config)
    config = config.model_copy(update={"vps": effective_vps})
    # Separate noise streams keep baseline identical when only the strategy changes.
    noise_rng, policy_rng = [
        np.random.default_rng(s) for s in np.random.SeedSequence(config.seed).spawn(2)
    ]
    samples, floors, nominal, input_warnings = [], [], [], []
    for vp in config.vps:
        loc = endpoint(config, vp)
        floor = 2 * float(distance_km(vp.lat, vp.lon, loc.lat, loc.lon)) / config.network_km_per_ms
        base = (
            vp.base_rtt_ms
            if vp.base_rtt_ms is not None
            else floor * vp.path_stretch + vp.processing_ms + vp.asymmetry_ms
        )
        if config.data_source == "measured":
            row = np.array(vp.measured_samples_ms, dtype=float)
            base = float(np.min(row))
        else:
            row = (
                base
                + noise_rng.uniform(0, vp.jitter_ms, config.samples)
                + noise_rng.normal(0, vp.noise_ms, config.samples)
            )
        # Noise is bounded by the physical floor for generated/feasible input paths.
        # Impossible manual bases remain visible as synthetic inconsistent inputs.
        if config.data_source == "synthetic":
            row = np.maximum(row, floor if base >= floor else 0)
        if base < floor - 1e-7:
            input_warnings.append(
                f"{vp.id}: {'measured RTT / GeoIP reference' if config.data_source == 'measured' else 'manual base RTT'} is below the configured propagation floor"
            )
        samples.append(row)
        floors.append(floor)
        nominal.append(base)
    raw = np.full((len(samples), max(len(row) for row in samples)), np.nan)
    for i, row in enumerate(samples):
        raw[i, : len(row)] = row
    strategy = config.strategy
    protected = np.array(
        [
            config.routing is None or v.measurement_protocol in config.routing.protected_protocols
            for v in config.vps
        ]
    )
    optimization = None
    target_strategy = strategy
    if strategy.name == "composite":
        target_strategy = next((s for s in strategy.steps if s.name == "target_profile"), strategy)
    targets = np.array([_target(config, target_strategy, vp) for vp in config.vps])
    stage_infeasible = np.zeros(len(config.vps), dtype=bool)
    if strategy.name == "adaptive":
        observed, optimization = optimize(
            raw,
            config.vps,
            targets,
            strategy,
            config.propagation_km_per_ms,
            config.measurement_statistic,
            protected,
        )
    elif strategy.name == "composite":
        observed = raw.copy()
        for step in strategy.steps:
            step_targets = np.array([_target(config, step, vp) for vp in config.vps])
            if step.name == "target_profile":
                stage_infeasible |= step_targets < np.nanmax(observed, axis=1) - 1e-7
            observed = apply_strategy(
                observed, step_targets, step, policy_rng, [vp.id for vp in config.vps]
            )
    else:
        observed = apply_strategy(raw, targets, strategy, policy_rng, [vp.id for vp in config.vps])
    observed = np.asarray(observed, dtype=float)
    observed[~protected] = raw[~protected]
    if strategy.name in {"target_profile", "composite"}:
        unknown = np.array([not v.policy_known for v in config.vps]) & protected
        fallback = (
            min(strategy.unknown_delay_ms, strategy.delay_budget_ms)
            if strategy.delay_budget_ms is not None
            else strategy.unknown_delay_ms
        )
        observed[unknown] = raw[unknown] + fallback
    if strategy.name == "composite" and strategy.delay_budget_ms is not None:
        observed = np.minimum(observed, raw + strategy.delay_budget_ms)
    observed[np.isnan(raw)] = np.nan
    original_rtt = _aggregate(raw, config.measurement_statistic)
    achieved = _aggregate(observed, config.measurement_statistic)
    added = observed - raw
    measurements = []
    for i, vp in enumerate(config.vps):
        requested = (
            strategy.overrides.get(vp.id, strategy.default_rtt_ms)
            if strategy.name == "full_override"
            else float(targets[i])
        )
        has_target = bool(
            protected[i]
            and (vp.policy_known or strategy.name == "full_override")
            and (
                (
                    strategy.name in {"full_override", "target_profile"}
                    or strategy.name == "adaptive"
                    and strategy.objective == "target_profile"
                )
                or (
                    strategy.name == "composite"
                    and any(s.name == "target_profile" for s in strategy.steps)
                )
            )
        )
        infeasible = has_target and (
            stage_infeasible[i]
            or requested < float(np.nanmax(raw[i])) - 1e-7
            or requested < floors[i] - 1e-7
            or (
                strategy.delay_budget_ms is not None
                and requested > float(np.nanmin(raw[i])) + strategy.delay_budget_ms + 1e-7
            )
        )
        measurements.append(
            {
                "id": vp.id,
                "route": vp.route,
                "family": vp.family,
                "protocol": vp.measurement_protocol,
                "theoretical_rtt_ms": floors[i] * vp.path_stretch
                + vp.processing_ms
                + vp.asymmetry_ms,
                "reference_source": _reference_source(config, target_strategy, vp),
                "policy_known": vp.policy_known,
                "shaping_protected": bool(protected[i]),
                "base_rtt_ms": nominal[i],
                "propagation_floor_ms": floors[i],
                "original_rtt_ms": float(original_rtt[i]),
                "observed_rtt_ms": float(achieved[i]),
                "target_rtt_ms": requested if has_target else None,
                "reference_rtt_ms": requested,
                "residual_ms": float(achieved[i] - requested) if has_target else None,
                "added_latency_ms": float(np.nanmean(np.maximum(added[i], 0))),
                "signed_rtt_change_ms": float(achieved[i] - original_rtt[i]),
                "physically_infeasible": bool(infeasible or np.any(observed[i] < floors[i] - 1e-7)),
                "reason": "Target requires reducing an original/intermediate RTT sample, violates the propagation floor, or exceeds the delay budget"
                if infeasible
                else None,
                "original_samples_ms": raw[i][np.isfinite(raw[i])].tolist(),
                "observed_samples_ms": observed[i][np.isfinite(observed[i])].tolist(),
            }
        )
    grouped = defaultdict(list)
    for i, vp in enumerate(config.vps):
        key = f"{vp.route}:{vp.family}" + (
            f":{vp.measurement_protocol}"
            if config.routing is not None or vp.measurement_protocol != "icmp"
            else ""
        )
        grouped[key].append(i)
    baseline, obfuscated = [], []
    for group_id, indices in grouped.items():
        vps = [config.vps[i] for i in indices]
        truth = endpoint(config, vps[0])
        for readings, output in [(original_rtt, baseline), (achieved, obfuscated)]:
            caps = constraints(vps, readings[indices], config.propagation_km_per_ms)
            cbg = candidate_region(caps, config.region_depth, include_geometry)
            cbg["constraint_model"] = (
                "landmark_bestline"
                if all(v.calibration for v in vps)
                else "mixed_bestline_and_speed"
                if any(v.calibration for v in vps)
                else "uncalibrated_speed"
            )
            endpoint_truth = _truth_available(config, truth)
            client_truth = _truth_available(config, config.client)
            cbg["contains_reference_endpoint"] = contains(caps, truth.lat, truth.lon)
            cbg["contains_reference_client"] = contains(caps, config.client.lat, config.client.lon)
            cbg["contains_endpoint"] = (
                cbg["contains_reference_endpoint"] if endpoint_truth else None
            )
            cbg["contains_client"] = cbg["contains_reference_client"] if client_truth else None
            wls = weighted_least_squares(vps, readings[indices], config.propagation_km_per_ms)
            statistical = rtt_centroid(vps, readings[indices])
            for estimator in (wls, statistical):
                point = estimator["estimate"]
                reference_distance = (
                    float(distance_km(point["lat"], point["lon"], truth.lat, truth.lon))
                    if point
                    else None
                )
                client_distance = (
                    float(
                        distance_km(
                            point["lat"], point["lon"], config.client.lat, config.client.lon
                        )
                    )
                    if point
                    else None
                )
                estimator.update(
                    endpoint_error_km=reference_distance if endpoint_truth else None,
                    client_error_km=client_distance if client_truth else None,
                    reference_distance_km=reference_distance,
                    error_basis="synthetic_scenario"
                    if config.data_source == "synthetic" and endpoint_truth
                    else "verified_ground_truth"
                    if endpoint_truth
                    else "unavailable",
                )
            output.append(
                {
                    "id": group_id,
                    "endpoint": truth.model_dump(),
                    "vp_ids": [vp.id for vp in vps],
                    "constraints": caps,
                    "cbg": cbg,
                    "wls": wls,
                    "statistical": statistical,
                }
            )
    cost = np.maximum(added, 0)
    warnings = input_warnings + [
        (
            "Measured RTT samples with simulated delay shaping; no actual delays injected."
            if config.data_source == "measured"
            else "All RTTs are synthetic."
        )
        + (
            " CBG-inspired caps include empirical bestlines; their transfer to new paths is not guaranteed."
            if any(v.calibration for v in config.vps)
            else " CBG-inspired caps use an uncalibrated speed assumption."
        ),
        "Candidate-area growth does not imply relocation to the VPN city or hiding an IP.",
    ]
    if config.position_basis == "geoip_reference":
        warnings.append(
            "Unverified GeoIP coordinates are references, not ground truth; truth error/containment require verified coordinates and evidence. Reference distances/containment are labeled separately."
        )
    if strategy.name == "full_override":
        warnings.append(
            "Full override can reduce RTT: a simulation intervention, not a delay-only network policy."
        )
    if len(grouped) > 1:
        warnings.append(
            "Distinct route/family/protocol cohorts are localized independently; their constraints are not intersected."
        )
    return {
        "schema_version": 1,
        "data_source": config.data_source,
        "position_basis": config.position_basis,
        "config": saved_config.model_dump(),
        "effective_vps": [vp.model_dump() for vp in config.vps],
        "routing_decisions": routing_decisions,
        "optimization": optimization,
        "measurements": measurements,
        "baseline": baseline,
        "obfuscated": obfuscated,
        "metrics": {
            "mean_added_latency_ms": float(np.nanmean(cost)),
            "p95_added_latency_ms": float(np.nanpercentile(cost, 95)),
            "mean_signed_rtt_change_ms": float(np.nanmean(added)),
            "infeasible_vps": sum(m["physically_infeasible"] for m in measurements),
        },
        "warnings": warnings,
        "real_network_enabled": False,
        "algorithm_version": "mirage-phase2-v1",
    }


def _truth_available(config: ExperimentConfig, location: Location) -> bool:
    return (config.data_source == "synthetic" and config.position_basis == "scenario_truth") or (
        location.source == "verified" and location.verified and bool(location.verification_note)
    )


def compare(
    config: ExperimentConfig, strategies: list[StrategyConfig], repetitions: int = 10
) -> dict[str, Any]:
    """Paired repetitions: each strategy sees the same seeded underlying RTTs."""
    rows = []
    for strategy in strategies:
        runs = []
        for repetition in range(repetitions):
            payload = config.model_dump()
            payload.update(
                seed=(config.seed + repetition) % 2**32,
                strategy=strategy.model_dump(),
                physical_mode=strategy.name != "full_override",
            )
            run = simulate(ExperimentConfig.model_validate(payload), include_geometry=False)
            runs.append(run)
        for group in runs[0]["obfuscated"]:
            group_runs = [next(g for g in r["obfuscated"] if g["id"] == group["id"]) for r in runs]
            row = {
                "strategy": strategy.name,
                "strategy_config": strategy.model_dump(),
                "group": group["id"],
                "mode": "simulation_only" if strategy.name == "full_override" else "delay_only",
                "repetitions": repetitions,
            }
            for key, values in {
                "added_latency_ms": [r["metrics"]["mean_added_latency_ms"] for r in runs],
                "area_km2": [g["cbg"]["area_estimate_km2"] for g in group_runs],
                "wls_error_km": [g["wls"]["endpoint_error_km"] for g in group_runs],
                "statistical_error_km": [g["statistical"]["endpoint_error_km"] for g in group_runs],
            }.items():
                row[key] = confidence_interval(values)
            row["area_lower_km2"] = float(np.mean([g["cbg"]["area_lower_km2"] for g in group_runs]))
            row["area_upper_km2"] = float(np.mean([g["cbg"]["area_upper_km2"] for g in group_runs]))
            row["endpoint_containment_rate"] = confidence_interval(
                [g["cbg"]["contains_endpoint"] for g in group_runs]
            )["mean"]
            row["infeasible_vps_mean"] = float(
                np.mean([r["metrics"]["infeasible_vps"] for r in runs])
            )
            rows.append(row)
    return {
        "data_source": config.data_source,
        "seed": config.seed,
        "rows": rows,
        "ci_method": "Student-t 95% CI of paired-run means; null for n<2. Not geographic confidence.",
        "config": config.model_dump(),
    }


def confidence_interval(values: list[float | None]) -> dict[str, float | int | None]:
    from scipy.stats import t

    a = np.array([v for v in values if v is not None], dtype=float)
    if not len(a):
        return {"mean": None, "low": None, "high": None, "n": 0}
    mean = float(np.mean(a))
    if len(a) < 2:
        return {"mean": mean, "low": None, "high": None, "n": len(a)}
    margin = float(t.ppf(0.975, len(a) - 1) * np.std(a, ddof=1) / np.sqrt(len(a)))
    return {"mean": mean, "low": mean - margin, "high": mean + margin, "n": len(a)}
