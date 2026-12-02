"""Offline Phase 3 audit. Never fetches data or schedules network measurements."""

import hashlib
import json
from pathlib import Path

import numpy as np

from backend.geolocation.geometry import EARTH_AREA_KM2, EARTH_RADIUS_KM, distance_km
from backend.geolocation.locators import candidate_region, constraints, contains
from backend.measurement.atlas import DIRECTORY, normalize
from backend.models import ExperimentConfig, StrategyConfig
from backend.simulator.engine import simulate

SPEEDS = (100.0, 150.0, 200.0, 299.792458)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def exact_dominant_cap(caps):
    """Exact area when one cap is contained in every other cap (sufficient test)."""
    for cap in caps:
        radius = cap["radius_km"]
        if 0 <= radius <= np.pi * EARTH_RADIUS_KM and all(
            other["radius_km"] >= np.pi * EARTH_RADIUS_KM
            or float(distance_km(cap["lat"], cap["lon"], other["lat"], other["lon"])) + radius
            <= other["radius_km"] + 1e-7
            for other in caps
            if other is not cap
        ):
            area = 4 * np.pi * EARTH_RADIUS_KM**2 * np.sin(radius / EARTH_RADIUS_KM / 2) ** 2
            return {"id": cap["id"], "area_km2": float(area)}
    return None


def region_row(caps, depth):
    region = candidate_region(caps, depth, include_geometry=False)
    return {
        **region,
        "depth": depth,
        "earth_fraction": region["area_estimate_km2"] / EARTH_AREA_KM2,
        "exact_dominant_cap": exact_dominant_cap(caps),
    }


def audit(directory: Path = DIRECTORY):
    raw = json.loads((directory / "raw.json").read_text(encoding="utf-8"))
    session = json.loads((directory / "session.json").read_text(encoding="utf-8"))
    analysis = json.loads((directory / "analysis.json").read_text(encoding="utf-8"))
    replay = normalize(raw)
    errors, checks = [], {}
    # Collection timestamp is generated at import, not a measurement timestamp.
    checks["normalized_observations_losslessly_replayed"] = (
        replay["observations"] == session["observations"]
    )
    checks["target_and_coordinate_mapping_replayed"] = (
        replay["targets"] == session["targets"]
        and replay["observer_locations"] == session["observer_locations"]
        and replay["excluded"] == session["excluded"]
    )
    observations = session["observations"]
    quality = []
    raw_rows = {(r["msm_id"], r["prb_id"], r["timestamp"]): r for b in raw for r in b["results"]}
    for row in observations:
        values = [s["rtt_ms"] for s in row["samples"] if s["status"] == "Success"]
        probe = row["atlas_probe_metadata"] or {}
        original = next(
            r
            for key, r in raw_rows.items()
            if key[:2] == (row["atlas_measurement_id"], row["atlas_probe_id"])
        )
        if original.get("rcvd") is not None and original["rcvd"] != len(values):
            errors.append(
                f"Received count mismatch: {row['atlas_measurement_id']} / {row['atlas_probe_id']}"
            )
        quality.append(
            {
                "measurement_id": row["atlas_measurement_id"],
                "probe_id": row["atlas_probe_id"],
                "target_ip": row["target_ip"],
                "source_ip": row["observer_ip"],
                "timestamp": row["finished_at"],
                "fw": original.get("fw"),
                "mver": original.get("mver"),
                "country": probe.get("country_code"),
                "asn": probe.get("asn_v4"),
                "status": probe.get("status"),
                "geometry": probe.get("geometry"),
                "sent": row["requested_count"],
                "received": len(values),
                "duplicates": original.get("dup"),
                "loss_fraction": row["loss_fraction"],
                "samples_ms": values,
                "min_ms": min(values) if values else None,
                "median_ms": float(np.median(values)) if values else None,
                "p95_ms": float(np.percentile(values, 95)) if values else None,
                "range_ms": max(values) - min(values) if values else None,
                "window_stable_statistics_eligible": len(values) >= 3,
                "quality_label": "no_reply" if not values else "small_sample_single_window",
                "coordinate_basis": "Atlas public reference, not verified truth",
            }
        )
    sent = sum(r["requested_count"] for r in observations)
    received = sum(r["received"] for r in observations)
    checks["initial_counts_63_60"] = (sent, received) == (63, 60)
    checks["twelve_runs_no_errors"] = len(analysis["runs"]) == 12 and not analysis["errors"]
    runs, sensitivity, matched = [], [], []
    for run in analysis["runs"]:
        config = ExperimentConfig.model_validate(run["config"])
        result = run["result"]
        for measurement, vp in zip(result["measurements"], config.vps, strict=True):
            stored = next(
                r
                for r in observations
                if r["atlas_measurement_id"] == run["measurement_id"] and r["observer_id"] == vp.id
            )
            expected = [s["rtt_ms"] for s in stored["samples"] if s["status"] == "Success"]
            if measurement["original_samples_ms"] != expected or vp.measured_samples_ms != expected:
                errors.append(f"Strategy input mismatch: {run['measurement_id']} / {vp.id}")
            if any(
                b < a - 1e-8
                for a, b in zip(expected, measurement["observed_samples_ms"], strict=True)
            ):
                errors.append(f"Negative delay: {run['measurement_id']} / {vp.id}")
        group = result["obfuscated"][0]
        if (
            group["cbg"]["contains_endpoint"] is not None
            or group["wls"]["endpoint_error_km"] is not None
        ):
            errors.append("Unverified truth metric was not null")
        original_caps = result["baseline"][0]["constraints"]
        caps = group["constraints"]
        if any(
            b["radius_km"] < a["radius_km"] - 1e-7 for a, b in zip(original_caps, caps, strict=True)
        ):
            errors.append("Delay-only constraints violate mathematical inclusion")
        runs.append(
            {
                "measurement_id": run["measurement_id"],
                "policy": run["comparison_policy"],
                "information_class": "oracle_assisted"
                if run["comparison_policy"] in ("adaptive", "target_profile")
                else "rtt_independent",
                "default_grid": region_row(caps, config.region_depth),
                "refined_grid": region_row(caps, 7),
                "mean_added_ms": result["metrics"]["mean_added_latency_ms"],
                "truth_error_km": None,
                "truth_coverage": None,
            }
        )
        if run["comparison_policy"] != "original":
            continue
        rtts = [m["original_rtt_ms"] for m in result["measurements"]]
        for speed in SPEEDS:
            speed_caps = constraints(config.vps, rtts, speed)
            sensitivity.append(
                {
                    "measurement_id": run["measurement_id"],
                    "speed_km_per_ms": speed,
                    "basis": "vacuum_upper_limit"
                    if speed == 299.792458
                    else "uncalibrated_assumption",
                    "region": region_row(speed_caps, 7),
                    "contains_geoip_reference": contains(
                        speed_caps, config.client.lat, config.client.lon
                    ),
                    "truth_coverage": None,
                }
            )
        adaptive = next(
            r
            for r in analysis["runs"]
            if r["measurement_id"] == run["measurement_id"] and r["comparison_policy"] == "adaptive"
        )
        mean = adaptive["result"]["metrics"]["mean_added_latency_ms"]
        fixed_config = config.model_copy(
            update={
                "strategy": StrategyConfig(name="fixed", delay_ms=mean, delay_budget_ms=50),
                "region_depth": 7,
            }
        )
        fixed = simulate(fixed_config, include_geometry=False)
        matched.append(
            {
                "measurement_id": run["measurement_id"],
                "mean_added_ms": mean,
                "adaptive": region_row(adaptive["result"]["obfuscated"][0]["constraints"], 7),
                "fixed_matched": fixed["obfuscated"][0]["cbg"],
                "adaptive_wls_reference_distance_km": adaptive["result"]["obfuscated"][0]["wls"][
                    "reference_distance_km"
                ],
                "fixed_wls_reference_distance_km": fixed["obfuscated"][0]["wls"][
                    "reference_distance_km"
                ],
                "information_class": "exploratory_oracle_comparison_no_holdout",
                "truth_error_km": None,
            }
        )
    for name, passed in checks.items():
        if not passed:
            errors.append(name)
    return {
        "version": "atlas-phase3-audit-v1",
        "p0_passed": not errors,
        "sha256": {
            name: digest(directory / name)
            for name in ("raw.json", "session.json", "analysis.json", "plan.json")
        },
        "checks": checks,
        "errors": errors,
        "sent": sent,
        "received": received,
        "quality": quality,
        "runs": runs,
        "speed_sensitivity": sensitivity,
        "matched_cost_replay": matched,
        "independent_measured_calibration": "unavailable: no independently verified landmark distances",
        "heldout_evaluation": "unavailable: one window, no frozen training policy or Singapore measured pairs",
        "actual_delay_injected": False,
        "new_packets_scheduled": 0,
    }


def main():
    result = audit()
    (DIRECTORY / "phase3_audit.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "p0_passed": result["p0_passed"],
                "errors": result["errors"],
                "sent": result["sent"],
                "received": result["received"],
            }
        )
    )


if __name__ == "__main__":
    main()
