"""Bounded public Atlas reads and offline, paired Phase 3 evaluation.

This module NEVER creates measurements or injects network delay. First-round
artifacts are preserved. Policies can be frozen before reading the holdout.
"""

import argparse
import hashlib
import json
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import numpy as np

from backend.geolocation.geometry import distance_km
from backend.geolocation.locators import constraints, contains, weighted_least_squares
from backend.measurement.atlas import DIRECTORY, client, coordinate, get, normalize, now
from backend.measurement.atlas_audit import SPEEDS, digest, region_row
from backend.models import Location, StrategyConfig, VantagePoint
from backend.obfuscation.adaptive import optimize

PROBE_IDS = (6477, 6370, 7292, 6373, 81, 6427, 6569)
TRAIN_IDS = (6477, 6370, 7292, 81, 6569)
HOLDOUT_IDS = (6373, 6427)
REFERENCE_IP = "203.119.15.254"
START, STOP, INTERVAL = 1791634140, 1791636000, 900

# RFC 5737 documentation placeholders; real private endpoints and measurement IDs
# are loaded at runtime from gitignored experiments/private/atlas/private_targets.json.
_DEFAULT_TARGETS = {
    "198.51.100.11": "andnode",
    "198.51.100.12": "aliyun",
    "198.51.100.13": "datawave",
}
_DEFAULT_PING_IDS = (90000001, 90000002, 90000003, 90000004)
_DEFAULT_TRACE_IDS = (90000011, 90000012, 90000013)


def _load_private_targets(directory: Path = DIRECTORY):
    path = directory / "private_targets.json"
    if not path.is_file():
        return _DEFAULT_TARGETS, _DEFAULT_PING_IDS, _DEFAULT_TRACE_IDS
    data = json.loads(path.read_text(encoding="utf-8"))
    targets = data.get("targets", _DEFAULT_TARGETS)
    ping_ids = tuple(int(x) for x in data.get("ping_ids", _DEFAULT_PING_IDS))
    trace_ids = tuple(int(x) for x in data.get("trace_ids", _DEFAULT_TRACE_IDS))
    return targets, ping_ids, trace_ids


_PRIVATE_TARGETS, PING_IDS, TRACE_IDS = _load_private_targets()
LABELS = {
    **_PRIVATE_TARGETS,
    REFERENCE_IP: "Singapore Anchor 2497",
}
TARGET = Location(
    name="Singapore Anchor 2497 (Atlas reported)",
    lat=1.2951663,
    lon=103.7898406,
    source="estimated",
    verification_note="Public Atlas anchor coordinates, not independently surveyed ground truth",
)


def write(directory, name, value):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_text(
        json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False), encoding="utf-8"
    )


def read(directory, name):
    return json.loads((directory / name).read_text(encoding="utf-8"))


def fetch(directory=DIRECTORY, traces=False):
    """GET only. Exact IDs, exact time range; all windows, never latest-only."""
    probes = {str(p["id"]): p for p in read(directory, "phase3_probes.json")}
    bundles = []
    with client() as connection:
        for identifier in TRACE_IDS if traces else PING_IDS:
            definition = get(connection, f"measurements/{identifier}/")
            results = get(
                connection,
                f"measurements/{identifier}/results/",
                {"start": START - 60, "stop": STOP + 600} if not traces else None,
            )
            if not isinstance(results, list) or len(results) > 100:
                raise ValueError("Bounded Phase 3 import requires <=100 records per measurement")
            bundles.append(
                {
                    "measurement": definition,
                    "results": results,
                    "probes": probes,
                    "metadata_retrieved_at": now(),
                }
            )
    prefix = "phase3_trace" if traces else "phase3"
    write(directory, f"{prefix}_raw.json", bundles)
    if not traces:
        write(directory, "phase3_session.json", normalize(bundles))
    return {str(b["measurement"]["id"]): len(b["results"]) for b in bundles}


def values(row):
    return [
        float(s["rtt_ms"])
        for s in row["samples"]
        if s["status"] == "Success" and s.get("rtt_ms") is not None
    ]


def epoch(row):
    return datetime.fromisoformat(row["finished_at"]).timestamp()


def window_index(row):
    timestamp = epoch(row)
    # Measurement timestamp is the start of a probe's batch, despite the legacy
    # normalized field name "finished_at". Do not claim it is the last reply.
    window = round((timestamp - START) / INTERVAL)
    if 0 <= window < 3 and abs(timestamp - START - window * INTERVAL) <= 60:
        return window
    return None


def cohorts(session):
    grouped, rejected = defaultdict(list), []
    for row in session["observations"]:
        window = window_index(row)
        if window is None or row["atlas_probe_id"] not in PROBE_IDS:
            rejected.append({"reason": "unexpected window/source", "observation": row})
            continue
        grouped[(row["target_ip"], window, row["atlas_probe_id"])].append(row)
    # An ambiguous duplicate is excluded, never silently merged or overwritten.
    unique = {}
    for key, rows in grouped.items():
        if len(rows) != 1:
            rejected.append({"reason": "duplicate cohort", "key": list(key), "rows": rows})
        else:
            unique[key] = rows[0]
    return unique, rejected


def pair(real, reference, max_gap_seconds=60):
    """Same VP/family/direction/time; sample ranges are NOT confidence intervals."""
    if reference is None:
        return {"status": "missing_reference"}
    if (
        real["observer_id"] != reference["observer_id"]
        or real["family"] != reference["family"]
        or real.get("direction") != "vp_to_endpoint"
        or reference.get("direction") != "vp_to_endpoint"
    ):
        return {"status": "incompatible_pair"}
    gap = abs(epoch(real) - epoch(reference))
    if gap > max_gap_seconds:
        return {"status": "time_gap_exceeded", "gap_seconds": gap}
    raw, ref = values(real), values(reference)
    if len(raw) < 3 or len(ref) < 3:
        return {
            "status": "insufficient_replies",
            "real_received": len(raw),
            "reference_received": len(ref),
        }
    below = min(ref) < min(raw)
    robust = min(raw) > max(ref)
    required = max(0.0, min(ref) - min(raw))
    return {
        "status": "paired",
        "gap_seconds": gap,
        "real_timestamp": real["finished_at"],
        "reference_timestamp": reference["finished_at"],
        "real_min_ms": min(raw),
        "reference_min_ms": min(ref),
        "real_observed_range_ms": [min(raw), max(raw)],
        "reference_observed_range_ms": [min(ref), max(ref)],
        "delta_min_ms": min(ref) - min(raw),
        "point_target_below_original": below,
        "observed_range_target_below_original": robust,
        "required_nonnegative_delay_ms": required,
        "individual_budget_exceeded": required > 50,
        "point_feasible_within_50ms": not below and required <= 50,
        "observed_range_basis": "Five observed packets, not a confidence interval or physical lower bound",
    }


def vps_for(rows):
    result = []
    for row in rows:
        loc = coordinate(row["atlas_probe_metadata"])
        if loc and len(values(row)) >= 3:
            result.append(
                VantagePoint(
                    **loc.model_dump(),
                    id=row["observer_id"],
                    measured_samples_ms=values(row),
                    observer_ip=row.get("observer_ip"),
                    probe_type="atlas_probe",
                    country=row["atlas_probe_metadata"].get("country_code"),
                    asn=row["atlas_probe_metadata"].get("asn_v4"),
                )
            )
    return result


def matrix(vps):
    raw = np.full((len(vps), max(len(v.measured_samples_ms) for v in vps)), np.nan)
    for index, vp in enumerate(vps):
        raw[index, : len(vp.measured_samples_ms)] = vp.measured_samples_ms
    return raw


def freeze(session, frozen_at=None):
    """Only windows 0/1 and training sources enter the optimizer."""
    grouped, _ = cohorts(session)
    policies = {}
    training_records = []
    for ip in LABELS:
        if ip == REFERENCE_IP:
            continue
        rows = []
        for probe in TRAIN_IDS:
            history = [grouped.get((ip, w, probe)) for w in (0, 1)]
            history = [r for r in history if r and len(values(r)) >= 3]
            if len(history) != 2:
                continue
            # Historical packet samples are the only RTT input to this policy.
            merged = dict(history[0])
            merged["samples"] = [s for r in history for s in r["samples"]]
            rows.append(merged)
            training_records.extend(history)
        vps = vps_for(rows)
        delays, optimization = {}, None
        if vps:
            _, optimization = optimize(
                matrix(vps),
                vps,
                np.zeros(len(vps)),
                StrategyConfig(name="adaptive", delay_budget_ms=50, average_budget_ms=25),
                200,
            )
            # Static safety cap: any loss pattern / unknown-source mixture still
            # meets mean<=25. No runtime RTT or holdout samples repair the policy.
            delays = {k: min(25.0, v) for k, v in optimization["per_vp_delay_ms"].items()}
        source_map = {
            row["observer_ip"]: delays[row["observer_id"]]
            for row in rows
            if row.get("observer_ip") and row["observer_id"] in delays
        }
        policies[ip] = {
            "delays_ms": delays,
            "source_ip_delays_ms": source_map,
            "unknown_delay_ms": 25.0,
            "training_optimization": optimization,
        }
    input_hash = hashlib.sha256(
        json.dumps(training_records, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    return {
        "version": "phase3-historical-adaptive-v1",
        "frozen_at": frozen_at or now(),
        "training_windows": [0, 1],
        "training_probe_ids": list(TRAIN_IDS),
        "heldout_probe_ids": list(HOLDOUT_IDS),
        "evaluation_window": 2,
        "historical_input_sha256": input_hash,
        "seed": 42,
        "max_delay_ms": 50,
        "mean_budget_ms": 25,
        "static_per_source_cap_ms": 25,
        "unknown_source_fallback_ms": 25,
        "policies": policies,
        "current_rtt_used_at_runtime": False,
        "ground_truth_used": False,
        "note": "Historical region-surrogate optimization, frozen exact source-IP map with constant unknown fallback; conservative 25ms cap guarantees budget for arbitrary loss. GeoIP/ASN policy generalization and real packet handling are not deployed.",
    }


def project_budget(raw, added):
    added = np.minimum(50.0, np.maximum(0.0, added))
    mean = float(np.nanmean(added))
    if mean > 25:
        added *= 25 / mean
    return raw + added


def delay_for_source(policy, source_ip):
    """Runtime contract: only source IP, frozen table and constant fallback."""
    return policy.get("source_ip_delays_ms", {}).get(source_ip, policy["unknown_delay_ms"])


def strategy_samples(raw, vps, references, policy):
    target_rtts = np.array([references.get(v.id, np.nanmin(raw[i])) for i, v in enumerate(vps)])
    adaptive, optimization = optimize(
        raw,
        vps,
        target_rtts,
        StrategyConfig(name="adaptive", delay_budget_ms=50, average_budget_ms=25),
        200,
    )
    profile = project_budget(raw, np.maximum(0, target_rtts[:, None] - raw))
    frozen_delays = np.array([delay_for_source(policy, v.observer_ip) for v in vps])
    historical = raw + frozen_delays[:, None]
    result = {
        "Original": raw.copy(),
        "Fixed25": raw + 25,
        "OracleProfile": profile,
        "OracleAdaptive": adaptive,
        "FixedMatchedOracle": raw + float(np.nanmean(adaptive - raw)),
        "DeployableHistorical": historical,
        "FixedMatchedDeployable": raw + float(np.nanmean(historical - raw)),
    }
    # Independent per-source/per-packet draws; loss slots retain NaN. Seeds are
    # fixed in the protocol. Mean budget projection uses draws, not RTT values.
    for seed in range(10):
        draws = np.random.default_rng(seed).uniform(0, 50, raw.shape)
        draws[np.isnan(raw)] = np.nan
        result[f"Random{seed}"] = project_budget(raw, draws)
    return result, optimization


def locator_row(vps, samples, speed=200, depth=7):
    rtts = np.nanmin(samples, axis=1)
    caps = constraints(vps, rtts, speed)
    region = region_row(caps, depth)
    wls = weighted_least_squares(vps, rtts, speed)
    estimate = wls.get("estimate")
    return {
        "speed_km_per_ms": speed,
        "statistic": "min",
        "cbg": region,
        "cbg_contains_sg_reported_reference": contains(caps, TARGET.lat, TARGET.lon),
        "wls": wls,
        "wls_to_sg_reported_reference_km": float(
            distance_km(estimate["lat"], estimate["lon"], TARGET.lat, TARGET.lon)
        )
        if estimate
        else None,
        "ground_truth_coverage": None,
        "ground_truth_error_km": None,
    }


def clustered_rate_bands(pairs, field, seed=42, repetitions=2000):
    """Descriptive two-way cluster bootstrap; only 7 sources / 3 windows."""
    paired = [r for r in pairs if r["status"] == "paired"]
    if not paired:
        return None
    probes, windows = sorted({r["probe_id"] for r in paired}), sorted({r["window"] for r in paired})
    lookup = {(r["probe_id"], r["window"]): r[field] for r in paired}
    rng, rates = np.random.default_rng(seed), []
    for _ in range(repetitions):
        sampled_probes = rng.choice(probes, len(probes))
        sampled_windows = rng.choice(windows, len(windows))
        sampled = [
            lookup[(p, w)] for p in sampled_probes for w in sampled_windows if (p, w) in lookup
        ]
        if sampled:
            rates.append(float(np.mean(sampled)))
    return {
        "point_rate": float(np.mean([r[field] for r in paired])),
        "descriptive_95_percentile_band": np.percentile(rates, [2.5, 97.5]).tolist(),
        "probe_clusters": len(probes),
        "time_clusters": len(windows),
        "seed": seed,
        "resamples": repetitions,
        "note": "Two-way source/time resampling; tiny cluster counts, missing pairs and path dependence limit inference. Not a physical feasibility confidence interval.",
    }


def quality_rows(raw, session):
    original = {(r["msm_id"], r["prb_id"], r["timestamp"]): r for b in raw for r in b["results"]}
    result = []
    for r in session["observations"]:
        samples = values(r)
        source = original[(r["atlas_measurement_id"], r["atlas_probe_id"], int(epoch(r)))]
        result.append(
            {
                "endpoint": LABELS.get(r["target_ip"], r["target_ip"]),
                "ip": r["target_ip"],
                "measurement_id": r["atlas_measurement_id"],
                "probe_id": r["atlas_probe_id"],
                "country": r["atlas_probe_metadata"].get("country_code"),
                "window": window_index(r),
                "timestamp": r["finished_at"],
                "source_ip": r.get("observer_ip"),
                "fw": source.get("fw"),
                "mver": source.get("mver"),
                "last_time_synchronized_seconds": source.get("lts"),
                "sent": r["requested_count"],
                "configured_packets": 5,
                "configured_minus_reported_sent": 5 - r["requested_count"],
                "received": len(samples),
                "reported_received": source.get("rcvd"),
                "duplicates": source.get("dup", 0),
                "loss_fraction": r["loss_fraction"],
                "samples_ms": samples,
                "min_ms": min(samples) if samples else None,
                "median_ms": float(np.median(samples)) if samples else None,
                "p95_ms": float(np.percentile(samples, 95)) if samples else None,
                "range_ms": max(samples) - min(samples) if samples else None,
                "eligible": len(samples) >= 3,
            }
        )
    return result


def trace_summary(bundles):
    rows = []
    for bundle in bundles:
        definition = bundle["measurement"]
        for result in bundle["results"]:
            hops = []
            for hop in result.get("result", []):
                hops.append({"hop": hop.get("hop"), "replies": hop.get("result", [])})
            addresses = [p.get("from") for h in hops for p in h["replies"] if p.get("from")]
            destination = definition["target_ip"]
            rows.append(
                {
                    "measurement_id": definition["id"],
                    "target_ip": destination,
                    "probe_id": result.get("prb_id"),
                    "timestamp": result.get("timestamp"),
                    "hops": hops,
                    "destination_seen": destination in addresses,
                    "last_reply_ip": addresses[-1] if addresses else None,
                    "note": "Forward ICMP TTL path with one packet/hop; nonresponse is not proof of blocking, reverse route or geography.",
                }
            )
    return rows


def evaluate(directory=DIRECTORY):
    raw, session = read(directory, "phase3_raw.json"), read(directory, "phase3_session.json")
    frozen = read(directory, "phase3_frozen_policy.json")
    grouped, rejected = cohorts(session)
    quality = quality_rows(raw, session)
    pairs, runs, errors = [], [], []
    for ip in LABELS:
        if ip == REFERENCE_IP:
            continue
        for w in range(3):
            refs = {}
            for probe in PROBE_IDS:
                real, reference = grouped.get((ip, w, probe)), grouped.get((REFERENCE_IP, w, probe))
                paired = pair(real, reference) if real else {"status": "missing_real"}
                pairs.append(
                    {
                        "endpoint": LABELS[ip],
                        "ip": ip,
                        "window": w,
                        "probe_id": probe,
                        "heldout_source": probe in HOLDOUT_IDS,
                        **paired,
                    }
                )
                if paired["status"] == "paired":
                    refs[f"atlas_{probe}"] = paired["reference_min_ms"]
            rows = [grouped[(ip, w, p)] for p in PROBE_IDS if (ip, w, p) in grouped]
            vps = vps_for(rows)
            if len(vps) < 3:
                errors.append(
                    {"ip": ip, "window": w, "reason": "fewer than 3 eligible located VPs"}
                )
                continue
            original = matrix(vps)
            strategies, optimization = strategy_samples(original, vps, refs, frozen["policies"][ip])
            for name, observed in strategies.items():
                added = observed - original
                scopes = {
                    "all": list(range(len(vps))),
                    "heldout_sources": [
                        i for i, v in enumerate(vps) if int(v.id.split("_")[1]) in HOLDOUT_IDS
                    ],
                }
                scope_results = {}
                for scope, indices in scopes.items():
                    if not indices:
                        continue
                    points = [vps[i] for i in indices]
                    scope_results[scope] = locator_row(points, observed[indices], depth=7)
                deltas = {v.id: float(np.nanmean(added[i])) for i, v in enumerate(vps)}
                residuals = {
                    v.id: float(np.nanmin(observed[i]) - refs[v.id])
                    for i, v in enumerate(vps)
                    if v.id in refs
                }
                runs.append(
                    {
                        "endpoint": LABELS[ip],
                        "ip": ip,
                        "window": w,
                        "heldout_time": w == 2,
                        "strategy": name,
                        "oracle": name in {"OracleAdaptive", "OracleProfile"},
                        "vp_ids": [v.id for v in vps],
                        "received": int(np.isfinite(original).sum()),
                        "mean_added_ms": float(np.nanmean(added)),
                        "max_added_ms": float(np.nanmax(added)),
                        "nonnegative": bool(np.nanmin(added) >= -1e-7),
                        "within_budget": bool(
                            np.nanmean(added) <= 25 + 1e-7 and np.nanmax(added) <= 50 + 1e-7
                        ),
                        "per_vp_mean_delay_ms": deltas,
                        "paired_min_residual_ms": residuals,
                        "paired_mean_absolute_residual_ms": float(
                            np.mean(np.abs(list(residuals.values())))
                        )
                        if residuals
                        else None,
                        "locators": scope_results,
                        "optimizer": optimization if name == "OracleAdaptive" else None,
                        "unknown_source_ids": [
                            v.id
                            for v in vps
                            if v.observer_ip not in frozen["policies"][ip]["source_ip_delays_ms"]
                        ]
                        if name == "DeployableHistorical"
                        else [],
                        "actual_delay_injected": False,
                    }
                )
                # Sensitivity is an assumption sweep, not empirical bestline calibration.
                if name in {"Original", "Fixed25", "OracleAdaptive", "DeployableHistorical"}:
                    runs[-1]["speed_sensitivity"] = [
                        locator_row(vps, observed, speed=s, depth=7) for s in SPEEDS
                    ]
    cohort_counts = [
        {
            "ip": ip,
            "window": w,
            "eligible_vps": sum(
                q["ip"] == ip and q["window"] == w and q["eligible"] for q in quality
            ),
        }
        for ip in LABELS
        for w in range(3)
    ]
    frozen_time = datetime.fromisoformat(frozen["frozen_at"]).timestamp()
    all_seen = len(quality) == 84 and not rejected and not session["excluded"]
    counts_ok = all(
        1 <= q["sent"] <= 5 and q["received"] == q["reported_received"] for q in quality
    )
    source_time_gate = all(c["eligible_vps"] >= 5 for c in cohort_counts)
    policy_complete = all(len(p["delays_ms"]) >= 3 for p in frozen["policies"].values())
    heldout_evidence = frozen_time < START + 2 * INTERVAL and source_time_gate and policy_complete
    output = {
        "generated_at": now(),
        "measurement_ids": list(PING_IDS),
        "traceroute_ids": list(TRACE_IDS),
        "reference": {"ip": REFERENCE_IP, "location": TARGET.model_dump()},
        "raw_sha256": digest(directory / "phase3_raw.json"),
        "session_sha256": digest(directory / "phase3_session.json"),
        "frozen_policy_sha256": digest(directory / "phase3_frozen_policy.json"),
        "lossless_normalized_replay": normalize(raw)["observations"] == session["observations"],
        "expected_packets": 420,
        "recorded_sent": sum(q["sent"] for q in quality),
        "recorded_received": sum(q["received"] for q in quality),
        "configured_minus_reported_sent": sum(q["configured_minus_reported_sent"] for q in quality),
        "missing_result_batches": max(0, 84 - len(quality)),
        "measurement_status": {
            str(b["measurement"]["id"]): b["measurement"].get("status") for b in raw
        },
        "quality": quality,
        "cohort_counts": cohort_counts,
        "pairs": pairs,
        "runs": runs,
        "rejected": rejected,
        "normalization_excluded": session["excluded"],
        "errors": errors,
        "bootstrap": {
            LABELS[ip]: {
                field: clustered_rate_bands([r for r in pairs if r["ip"] == ip], field)
                for field in (
                    "point_target_below_original",
                    "observed_range_target_below_original",
                    "point_feasible_within_50ms",
                )
            }
            for ip in LABELS
            if ip != REFERENCE_IP
        },
        "gates": {
            "all_bounded_measurements_stopped": all(
                b["measurement"].get("status", {}).get("name") == "Stopped" for b in raw
            ),
            "trusted_packet_and_cohort_ingestion": all_seen and counts_ok,
            "five_eligible_sources_every_window": source_time_gate,
            "historical_policy_complete": policy_complete,
            "policy_frozen_before_holdout_time": frozen_time < START + 2 * INTERVAL,
            "heldout_evidence_available": heldout_evidence,
            "all_runs_nonnegative_and_within_budget": all(
                r["nonnegative"] and r["within_budget"] for r in runs
            ),
            "verified_server_ground_truth": False,
            "independent_bestline_calibration": False,
            "ready_for_real_injection": False,
        },
        "ground_truth_metrics": None,
        "bestline_calibration": None,
        "actual_delay_injected": False,
        "policy": frozen,
    }
    if (directory / "phase3_trace_raw.json").is_file():
        output["traceroutes"] = trace_summary(read(directory, "phase3_trace_raw.json"))
        if (directory / "phase3_route_metadata.json").is_file():
            metadata = read(directory, "phase3_route_metadata.json")
            output["route_metadata_sha256"] = digest(directory / "phase3_route_metadata.json")
            for trace in output["traceroutes"]:
                sequence = []
                for hop in trace["hops"]:
                    for reply in hop["replies"]:
                        record = metadata.get(reply.get("from"), {})
                        network = record.get("response", {}).get("data", {})
                        reply["ris_prefix"] = network.get("prefix")
                        reply["ris_origin_asns"] = network.get("asns")
                        if network.get("asns") and sequence[-1:] != [network["asns"]]:
                            sequence.append(network["asns"])
                trace["observed_ip_prefix_origin_asn_sequence"] = sequence
                trace["asn_basis"] = (
                    "RIPEstat/RIS prefix origin at lookup time, not router ownership, BGP AS_PATH or verified geography; gaps not filled"
                )
    write(directory, "phase3_analysis.json", output)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("fetch", "traces", "freeze", "evaluate"))
    parser.add_argument("--directory", type=Path, default=DIRECTORY)
    args = parser.parse_args()
    if args.action in {"fetch", "traces"}:
        print(json.dumps(fetch(args.directory, args.action == "traces")))
    elif args.action == "freeze":
        path = args.directory / "phase3_frozen_policy.json"
        if path.exists():
            raise ValueError(
                "Frozen policy already exists; do not replace it after reading the holdout"
            )
        result = freeze(read(args.directory, "phase3_session.json"))
        expected = {f"atlas_{p}" for p in TRAIN_IDS}
        if any(set(p["delays_ms"]) != expected for p in result["policies"].values()):
            raise ValueError(
                "Both training windows require >=3 replies for all five training sources; wait for upload completion before freezing"
            )
        write(args.directory, path.name, result)
        print(
            json.dumps(
                {
                    "frozen_at": result["frozen_at"],
                    "policy_sources": {
                        k: len(v["delays_ms"]) for k, v in result["policies"].items()
                    },
                }
            )
        )
    else:
        result = evaluate(args.directory)
        print(
            json.dumps(
                {
                    "packets": [result["recorded_received"], result["recorded_sent"]],
                    "gates": result["gates"],
                }
            )
        )


if __name__ == "__main__":
    main()
