"""Offline constraint diagnostics and frozen source-feature policy pilot.

Phase 3 W3/US/AU are development data now, never a new blind test.
No network requests, measurement creation or delay injection in this module.
"""

import argparse
import itertools
import json
from pathlib import Path

import numpy as np

from backend.geolocation.locators import constraints
from backend.measurement.atlas import DIRECTORY, now
from backend.measurement.atlas_audit import digest, region_row
from backend.measurement.atlas_phase3 import (
    HOLDOUT_IDS,
    LABELS,
    PROBE_IDS,
    REFERENCE_IP,
    TRAIN_IDS,
    cohorts,
    delay_for_source,
    locator_row,
    matrix,
    read,
    values,
    vps_for,
    write,
)
from backend.measurement.atlas_phase3 import (
    pair as paired_observation,
)

STEPS = (5, 10, 15, 20, 25)
SHRINKAGE = 1.0  # One prior pseudo-source; packets/windows are not new sources.


def area(vps, rtts):
    row = region_row(constraints(vps, rtts, 200), 7)
    exact = row["exact_dominant_cap"]
    row["comparison_area_km2"] = exact["area_km2"] if exact else row["area_estimate_km2"]
    row["comparison_interval_km2"] = (
        [exact["area_km2"]] * 2 if exact else [row["area_lower_km2"], row["area_upper_km2"]]
    )
    return row


def gain(before, after):
    a, b = before["comparison_interval_km2"], after["comparison_interval_km2"]
    return {
        "estimate_km2": after["comparison_area_km2"] - before["comparison_area_km2"],
        "interval_km2": [max(0.0, b[0] - a[1]), max(0.0, b[1] - a[0])],
        "positive_beyond_numeric_error": bool(b[0] > a[1]),
    }


def training_rows(session, ip):
    grouped, _ = cohorts(session)
    rows = []
    for probe in TRAIN_IDS:
        history = [grouped.get((ip, w, probe)) for w in (0, 1)]
        if any(r is None or len(values(r)) < 3 for r in history):
            raise ValueError("Complete W1/W2 five-source history required")
        merged = dict(history[0])
        merged["samples"] = [s for r in history for s in r["samples"]]
        rows.append(merged)
    return rows


def fit_simple(session, ip, historical):
    """Training-only ranking and greedy allocation with historical total cost.

    Greedy scores 5ms finite differences in the historical region. Ties use VP
    ID. Every source is capped at 25ms, including the fixed unknown fallback.
    """
    vps = vps_for(training_rows(session, ip))
    rtts = np.nanmin(matrix(vps), axis=1)
    original = area(vps, rtts)
    scores = []
    for i, vp in enumerate(vps):
        other = [v for j, v in enumerate(vps) if j != i]
        scores.append((gain(original, area(other, np.delete(rtts, i)))["estimate_km2"], vp.id))
    ranking = [identifier for _, identifier in sorted(scores, key=lambda x: (-x[0], x[1]))]
    # Equal training-source budget to Phase 3; rounded down to the 5ms grid.
    budget = 5 * int((sum(historical["delays_ms"].values()) + 1e-6) / 5)
    delays = np.zeros(len(vps))
    history = []
    while float(delays.sum()) + 5 <= budget:
        before = area(vps, rtts + delays)
        candidates = []
        for i, vp in enumerate(vps):
            if delays[i] >= 25:
                continue
            updated = delays.copy()
            updated[i] += 5
            candidates.append((gain(before, area(vps, rtts + updated)), vp.id, i))
        if not candidates:
            break
        best = sorted(candidates, key=lambda x: (-x[0]["estimate_km2"], x[1]))[0]
        if best[0]["estimate_km2"] <= 0:
            break  # Do not allocate unused budget after area saturation.
        delays[best[2]] += 5
        history.append(
            {"id": best[1], "gain": best[0], "total_source_delay_ms": float(delays.sum())}
        )
    policies = {
        f"TopK{k}": {v.id: 25.0 if v.id in ranking[:k] else 0.0 for v in vps} for k in range(1, 6)
    }
    policies["Greedy"] = {v.id: float(delays[i]) for i, v in enumerate(vps)}
    return {"ranking": ranking, "scores": scores, "policies": policies, "greedy_steps": history}


def shrink(records, field, fallback):
    if not records:
        return {"delay_ms": fallback, "source_count": 0}
    # Each record is one independently located source, not one RTT packet.
    delay = (sum(r[field] for r in records) + SHRINKAGE * fallback) / (len(records) + SHRINKAGE)
    return {"delay_ms": float(np.clip(delay, 0, 25)), "source_count": len(records)}


def fit_features(session, ip, historical, features):
    grouped, _ = cohorts(session)
    records = []
    for row in training_rows(session, ip):
        feature = features["by_ip"].get(row["observer_ip"], {})
        reference = []
        for w in (0, 1):
            ref = grouped.get((REFERENCE_IP, w, row["atlas_probe_id"]))
            real = grouped[(ip, w, row["atlas_probe_id"])]
            if paired_observation(real, ref)["status"] == "paired":
                reference.append(ref)
        ref_values = [v for r in reference if r is not None for v in values(r)]
        raw_values = values(row)
        records.append(
            {
                "ip": row["observer_ip"],
                "probe_id": row["atlas_probe_id"],
                "country": feature.get("country"),
                "asn": feature.get("asn"),
                "historical_delay": historical["delays_ms"][row["observer_id"]],
                "reference_delay": float(np.clip(np.min(ref_values) - np.min(raw_values), 0, 25))
                if ref_values
                else None,
            }
        )
    available = [r["reference_delay"] for r in records if r["reference_delay"] is not None]
    return {
        "records": records,
        "shrinkage_pseudo_sources": SHRINKAGE,
        "historical_global": float(np.mean([r["historical_delay"] for r in records])),
        "reference_global": float(np.mean(available)) if available else 25.0,
    }


def predict(model, policy, feature):
    """Only frozen training model and IP-derived features; no RTT argument."""
    field = "reference_delay" if policy == "ReferencePrior" else "historical_delay"
    fallback = model["reference_global" if policy == "ReferencePrior" else "historical_global"]
    records = [r for r in model["records"] if r[field] is not None]
    country, asn = feature.get("country"), feature.get("asn")
    geo = [r for r in records if country is not None and r["country"] == country]
    geo_stat = shrink(geo, field, fallback)
    selected, level, prior = geo, "geo" if geo else "global", fallback
    if policy in {"ASNHierarchical", "ReferencePrior"} and asn is not None:
        same = [r for r in records if r["asn"] == asn]
        if same:
            selected, level, prior = same, "asn", geo_stat["delay_ms"]
    stat = shrink(selected, field, prior)
    return {
        **stat,
        "evidence_level": level,
        "geo_status": feature.get("geo_status"),
        "country": country,
        "asn": asn,
        "current_rtt_used": False,
    }


def categorize(model, ip, feature):
    records = model["records"]
    if ip in {r["ip"] for r in records}:
        primary = "Exact IP seen"
    elif feature.get("asn") is not None and feature["asn"] in {r["asn"] for r in records}:
        primary = "Same ASN, different probe"
    elif feature.get("country") is not None and feature["country"] in {
        r["country"] for r in records
    }:
        primary = "Same country, different ASN"
    else:
        primary = "Unseen country or region"
    return {
        "primary": primary,
        "unknown_geoip": feature.get("country") is None,
        "unknown_asn": feature.get("asn") is None,
    }


def ablation(session):
    grouped, _ = cohorts(session)
    result = []
    for ip in LABELS:
        if ip == REFERENCE_IP:
            continue
        for window in range(3):
            vps = vps_for(
                [grouped[(ip, window, p)] for p in PROBE_IDS if (ip, window, p) in grouped]
            )
            rtts = np.nanmin(matrix(vps), axis=1)
            original = area(vps, rtts)
            sources = []
            for i, vp in enumerate(vps):
                removed = area([v for j, v in enumerate(vps) if j != i], np.delete(rtts, i))
                changes = []
                for delta in STEPS:
                    added = np.zeros(len(vps))
                    added[i] = delta
                    region = area(vps, rtts + added)
                    g = gain(original, region)
                    changes.append(
                        {
                            "delta_ms": delta,
                            "region": region,
                            "gain": g,
                            "gain_per_ms_km2": g["estimate_km2"] / delta,
                            "mean_added_ms": float(
                                np.average(added, weights=[len(v.measured_samples_ms) for v in vps])
                            ),
                        }
                    )
                sources.append(
                    {
                        "id": vp.id,
                        "country": vp.country,
                        "leave_one_out": removed,
                        "influence": gain(original, removed),
                        "single_source_delays": changes,
                    }
                )
            # Every pair is only 21 combinations, reported as oracle diagnostics.
            joint = []
            for pair in itertools.combinations(range(len(vps)), 2):
                d = np.zeros(len(vps))
                d[list(pair)] = 25
                region = area(vps, rtts + d)
                joint.append(
                    {
                        "ids": [vps[i].id for i in pair],
                        "region": region,
                        "gain": gain(original, region),
                    }
                )
            result.append(
                {
                    "ip": ip,
                    "endpoint": LABELS[ip],
                    "window": window,
                    "original": original,
                    "sources": sources,
                    "joint25": joint,
                    "fixed25": area(vps, rtts + 25),
                    "oracle_diagnostic": True,
                }
            )
    return result


def development(directory=DIRECTORY):
    session = read(directory, "phase3_session.json")
    old = read(directory, "phase3_frozen_policy.json")
    features = read(directory, "phase4_source_features.json")
    grouped, _ = cohorts(session)
    fitted, runs = {}, []
    for ip, historical in old["policies"].items():
        simple = fit_simple(session, ip, historical)
        model = fit_features(session, ip, historical, features)
        source_maps = {
            name: {r["observer_ip"]: delays[r["observer_id"]] for r in training_rows(session, ip)}
            for name, delays in simple["policies"].items()
        }
        fitted[ip] = {"simple": simple, "source_maps": source_maps, "feature_model": model}
        for window in range(3):
            vps = vps_for(
                [grouped[(ip, window, p)] for p in PROBE_IDS if (ip, window, p) in grouped]
            )
            raw = matrix(vps)
            allocations = {
                "Fixed0": np.zeros(len(vps)),
                "Fixed25": np.full(len(vps), 25.0),
                "Historical": np.array([delay_for_source(historical, v.observer_ip) for v in vps]),
            }
            for name, mapping in source_maps.items():
                allocations[name] = np.array([mapping.get(v.observer_ip, 25.0) for v in vps])
            decisions = {}
            for name in ("GeoBucket", "ASNHierarchical", "ReferencePrior"):
                decisions[name] = {
                    v.id: predict(model, name, features["by_ip"].get(v.observer_ip, {}))
                    for v in vps
                }
                allocations[name] = np.array([decisions[name][v.id]["delay_ms"] for v in vps])
            for name, delay in allocations.items():
                observed = raw + delay[:, None]
                cost = float(np.nanmean(observed - raw))
                scopes = {}
                for scope, indices in {
                    "all": list(range(len(vps))),
                    "known": [i for i, v in enumerate(vps) if int(v.id.split("_")[1]) in TRAIN_IDS],
                    "unknown": [
                        i for i, v in enumerate(vps) if int(v.id.split("_")[1]) in HOLDOUT_IDS
                    ],
                }.items():
                    if not indices:
                        continue
                    points = [vps[i] for i in indices]
                    scope_cost = float(np.nanmean(observed[indices] - raw[indices]))
                    scopes[scope] = {
                        "source_count": len(indices),
                        "mean_added_ms": scope_cost,
                        "locators": locator_row(points, observed[indices]),
                        "fixed_matched": locator_row(points, raw[indices] + scope_cost),
                        "fixed_matched_is_posthoc": True,
                    }
                runs.append(
                    {
                        "ip": ip,
                        "endpoint": LABELS[ip],
                        "window": window,
                        "strategy": name,
                        "mean_added_ms": cost,
                        "max_added_ms": float(delay.max()),
                        "within_budget": bool(
                            delay.min() >= 0 and delay.max() <= 25 and cost <= 25 + 1e-7
                        ),
                        "delays_ms": {v.id: float(delay[i]) for i, v in enumerate(vps)},
                        "decisions": decisions.get(name),
                        "scopes": scopes,
                        "categories": {
                            v.id: categorize(
                                model, v.observer_ip, features["by_ip"].get(v.observer_ip, {})
                            )
                            for v in vps
                        },
                        "current_rtt_used_for_policy": False,
                        "development_diagnostic": True,
                        "actual_delay_injected": False,
                    }
                )
    policy = {
        "version": "phase4-pilot-v1",
        "frozen_at": now(),
        "models": fitted,
        "training_windows": [0, 1],
        "training_probe_ids": list(TRAIN_IDS),
        "training_session_sha256": digest(directory / "phase3_session.json"),
        "parent_frozen_policy_sha256": digest(directory / "phase3_frozen_policy.json"),
        "feature_sha256": digest(directory / "phase4_source_features.json"),
        "hyperparameters": {
            "shrinkage_pseudo_sources": SHRINKAGE,
            "greedy_step_ms": 5,
            "static_per_source_cap_ms": 25,
            "unknown_exact_ip_fallback_ms": 25,
            "top_k_values": [1, 2, 3, 4, 5],
            "speed": 200,
            "depth": 7,
        },
        "development_data_seen": True,
        "new_blind_test_results_seen": False,
        "current_rtt_used_at_runtime": False,
        "actual_delay_injected": False,
    }
    frozen_path = directory / "phase4_frozen_policy.json"
    if frozen_path.exists():
        previous = read(directory, frozen_path.name)
        policy["frozen_at"] = previous["frozen_at"]
        if json.dumps(policy, sort_keys=True, allow_nan=False) != json.dumps(
            previous, sort_keys=True, allow_nan=False
        ):
            raise ValueError(
                "Phase 4 frozen policy differs; retain it and create a versioned successor"
            )
    else:
        write(directory, frozen_path.name, policy)
    output = {
        "generated_at": now(),
        "ablation": ablation(session),
        "runs": runs,
        "fitted": fitted,
        "policy_sha256": digest(frozen_path),
        "all_within_budget": all(r["within_budget"] for r in runs),
        "generalization_status": "GENERALIZATION_NOT_VALIDATED",
        "ground_truth": None,
        "random_baselines": "Reuse Random0–9 in phase3_analysis.json, same inputs; not relabelled as blind data",
    }
    write(directory, "phase4_development.json", output)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=DIRECTORY)
    args = parser.parse_args()
    result = development(args.directory)
    print(
        json.dumps(
            {
                "runs": len(result["runs"]),
                "ablation": len(result["ablation"]),
                "budget_ok": result["all_within_budget"],
                "status": result["generalization_status"],
            }
        )
    )


if __name__ == "__main__":
    main()
