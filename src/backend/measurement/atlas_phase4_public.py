"""Bounded public GETs for reference calibration and six-source dry-run.

No POST/PATCH, Atlas credits, SSH, ping or injection. Cached inputs are reused.
"""

import argparse
import json
from collections import defaultdict

import httpx
import numpy as np

from backend.adapters.geoip.provider import MMDBGeoIPProvider
from backend.geolocation.calibration import fit_lower_envelope
from backend.geolocation.geometry import distance_km
from backend.geolocation.locators import constraints, contains
from backend.measurement.atlas import DIRECTORY, client, coordinate, get, now
from backend.measurement.atlas_audit import digest, region_row
from backend.measurement.atlas_phase3 import LABELS, PROBE_IDS, read, write
from backend.models import VantagePoint

PUBLIC_START, PUBLIC_STOP = 1791633600, 1791635400  # Fixed 2026-10-10 12:00–12:30 UTC.


def cached(directory, name, loader):
    path = directory / name
    if path.is_file():
        return read(directory, name)
    value = loader()
    write(directory, name, value)
    return value


def select_fresh(candidates, old):
    chosen = []
    for country in ("SG", "JP", "US", "AU", "KR", "IN"):
        old_asns = {p.get("asn_v4") for p in old if p.get("country_code") == country}
        eligible = sorted(
            [
                p
                for p in candidates[country]
                if p.get("id") not in PROBE_IDS
                and p.get("country_code") == country
                and p.get("asn_v4")
                and p.get("asn_v4") not in old_asns
                and p.get("is_public")
                and p.get("status", {}).get("id") == 1
                and p.get("address_v4")
                and coordinate(p)
            ],
            key=lambda p: p["id"],
        )
        if not eligible:
            raise ValueError(f"No eligible metadata-only candidate for {country}")
        chosen.append(eligible[0])
    return chosen


def sources(directory=DIRECTORY):
    old = read(directory, "phase3_probes.json")
    with client() as connection:
        candidates = {}
        for country in ("SG", "JP", "US", "AU", "KR", "IN"):
            candidates[country] = cached(
                directory,
                f"phase4_candidates_{country}.json",
                lambda country=country: get(
                    connection,
                    "probes/",
                    {
                        "country_code": country,
                        "status": 1,
                        "is_public": "true",
                        "tags": "system-ipv4-works",
                        "page_size": 100,
                    },
                ),
            )["results"]
    fresh = select_fresh(candidates, old)
    cached(
        directory,
        "phase4_fresh_sources.json",
        lambda: {
            "selected_at": now(),
            "probes": fresh,
            "selection_basis": "Connected, public IPv4, metadata coordinates, different ASN from same-country old probe; smallest ID in bounded first 100 metadata entries. No new target RTT inspected.",
            "categories": ["seen region different ASN"] * 2
            + ["diagnosed region new network"] * 2
            + ["unseen region"] * 2,
        },
    )
    provider = MMDBGeoIPProvider()
    ips = {
        r["observer_ip"]
        for r in read(directory, "phase3_session.json")["observations"]
        if r.get("observer_ip")
    }
    ips.update(p["address_v4"] for p in fresh)
    result = {"generated_at": now(), "geoip_database": provider.status(), "by_ip": {}}
    with httpx.Client(timeout=20) as connection:
        for ip in sorted(ips):
            geo = provider.lookup(ip)

            def fetch_asn(ip=ip):
                response = connection.get(
                    "https://stat.ripe.net/data/network-info/data.json", params={"resource": ip}
                )
                response.raise_for_status()
                return {"retrieved_at": now(), "response": response.json()}

            origin = cached(directory, f"phase4_origin_{ip.replace(':', '_')}.json", fetch_asn)
            data = origin["response"].get("data", {})
            asns = data.get("asns", [])
            result["by_ip"][ip] = {
                "country": geo.get("country"),
                "geo_status": geo["status"],
                "geo_lookup": geo,
                "asn": int(asns[0]) if len(asns) == 1 else None,
                "origin_asns": asns,
                "prefix": data.get("prefix"),
                "asn_basis": "RIPEstat/RIS prefix origin at retrieval, not path or verified router owner",
                "retrieved_at": origin["retrieved_at"],
            }
    cached(directory, "phase4_source_features.json", lambda: result)
    return {"fresh_ids": [p["id"] for p in fresh], "feature_ips": len(ips)}


def anchor_data(directory=DIRECTORY):
    anchors = read(directory, "phase4_selected_anchors.json")
    probes = {p["id"]: p for p in read(directory, "phase3_probes.json")}
    probes.update({a["probe"]["id"]: a["probe"] for a in anchors})
    probe_query = ",".join(map(str, sorted(probes)))
    bundles = []
    with client() as connection:
        for anchor in anchors:
            identifier = anchor["id"]
            definitions = cached(
                directory,
                f"phase4_anchor_{identifier}_definitions.json",
                lambda anchor=anchor: get(
                    connection,
                    "measurements/",
                    {
                        "target_ip": anchor["ip_v4"],
                        "type": "ping",
                        "af": 4,
                        "is_public": "true",
                        "tags": "anchoring",
                        "page_size": 25,
                    },
                ),
            )
            selected = [
                m
                for m in definitions["results"]
                if m["type"] == "ping"
                and m["af"] == 4
                and m["target_ip"] == anchor["ip_v4"]
                and m.get("protocol") in (None, "ICMP")
                and m.get("status", {}).get("id") == 2
            ]
            # Small bounded subset: mesh + probes measurement, if available.
            selected = sorted(selected, key=lambda m: m["id"])[:2]
            for measurement in selected:
                mid = measurement["id"]
                results = cached(
                    directory,
                    f"phase4_anchor_{identifier}_{mid}_raw.json",
                    lambda mid=mid: get(
                        connection,
                        f"measurements/{mid}/results/",
                        {"start": PUBLIC_START, "stop": PUBLIC_STOP, "probe_ids": probe_query},
                    ),
                )
                if not isinstance(results, list) or len(results) > 1500:
                    raise ValueError("Bounded reference subset exceeded 1500 batches/measurement")
                if any(r.get("prb_id") not in probes for r in results):
                    raise ValueError("Atlas did not honor source subset; refuse unbounded import")
                bundles.append({"anchor": anchor, "measurement": measurement, "results": results})
    payload = {
        "retrieved_at": now(),
        "start": PUBLIC_START,
        "stop": PUBLIC_STOP,
        "anchors": anchors,
        "source_probes": probes,
        "bundles": bundles,
        "georesolver_subset": "Reviewed README; artifacts are FTP ClickHouse tables, full set ~9.4GB. No documented small-subset query. Use bounded Atlas GETs instead; nothing installed or downloaded.",
        "new_icmp_requests": 0,
        "coordinate_uncertainty_km": None,
    }
    if not bundles:
        raise ValueError("No selected reference measurements; do not freeze an empty import")
    cached(directory, "phase4_anchor_raw.json", lambda: payload)
    return {
        "anchors": len(anchors),
        "measurements": len(bundles),
        "batches": sum(len(b["results"]) for b in bundles),
    }


def reference_rows(payload):
    grouped = defaultdict(list)
    for bundle in payload["bundles"]:
        a, m = bundle["anchor"], bundle["measurement"]
        for row in bundle["results"]:
            p = payload["source_probes"][str(row["prb_id"])]
            rtts = [
                s["rtt"]
                for s in row.get("result", [])
                if isinstance(s.get("rtt"), (int, float))
                and np.isfinite(s["rtt"])
                and s["rtt"] >= 0
            ]
            if (
                row.get("af") != 4
                or row.get("dst_addr") != a["ip_v4"]
                or row.get("proto") != "ICMP"
                or len(rtts) < 3
                or not PUBLIC_START <= row.get("timestamp", 0) < PUBLIC_STOP
                or row.get("dup", 0) != 0
                or p["id"] == a["probe"]["id"]
            ):
                continue
            source, target = coordinate(p), coordinate({"id": a["id"], **a})
            if source is None or target is None:
                continue
            grouped[(a["id"], p["id"])].append(
                {
                    "anchor_id": a["id"],
                    "target_probe_id": a["probe"]["id"],
                    "measurement_id": m["id"],
                    "source_probe_id": p["id"],
                    "source_ip": row.get("from"),
                    "target_ip": a["ip_v4"],
                    "source_asn": p.get("asn_v4"),
                    "target_asn": a.get("as_v4"),
                    "source_country": p.get("country_code"),
                    "target_country": a["country"],
                    "source_lat": source.lat,
                    "source_lon": source.lon,
                    "target_lat": target.lat,
                    "target_lon": target.lon,
                    "timestamp": row["timestamp"],
                    "family": "ipv4",
                    "direction": "vp_to_anchor",
                    "distance_km": float(
                        distance_km(source.lat, source.lon, target.lat, target.lon)
                    ),
                    "min_ms": min(rtts),
                    "samples_ms": rtts,
                    "sent": row.get("sent"),
                    "received": len(rtts),
                    "coordinates_basis": "Atlas public reported metadata retrieved now; no historical coordinate snapshot or independent survey",
                    "coordinate_uncertainty_km": None,
                }
            )
    rows = []
    for batches in grouped.values():
        selected = min(batches, key=lambda r: (r["min_ms"], r["timestamp"], r["measurement_id"]))
        rows.append({**selected, "batches": len(batches), "all_batch_evidence": batches})
    return rows


def calibrate(directory=DIRECTORY):
    payload = read(directory, "phase4_anchor_raw.json")
    rows = reference_rows(payload)
    train_ids = [a["id"] for a in payload["anchors"][:6]]
    validation_ids = [a["id"] for a in payload["anchors"][6:]]
    models, fit_errors = {}, {}
    for probe in sorted({r["source_probe_id"] for r in rows}):
        train = [r for r in rows if r["source_probe_id"] == probe and r["anchor_id"] in train_ids]
        try:
            models[str(probe)] = fit_lower_envelope(
                [r["distance_km"] for r in train], [r["min_ms"] for r in train], 200
            )
        except ValueError as exc:
            fit_errors[str(probe)] = str(exc)
    evaluated = []
    for anchor in payload["anchors"]:
        subset = [r for r in rows if r["anchor_id"] == anchor["id"]]
        if len(subset) < 3:
            continue
        vps = [
            VantagePoint(
                id=f"atlas_{r['source_probe_id']}",
                name=f"Atlas {r['source_probe_id']}",
                lat=r["source_lat"],
                lon=r["source_lon"],
                source="estimated",
            )
            for r in subset
        ]
        rtts = [r["min_ms"] for r in subset]
        entries = {}
        for name, speed in (("Default200", 200), ("Vacuum299", 299.792458)):
            caps = constraints(vps, rtts, speed)
            entries[name] = {
                "region": region_row(caps, 7),
                "contains_reported_reference": contains(
                    caps, subset[0]["target_lat"], subset[0]["target_lon"]
                ),
                "violations": sum(
                    not contains([c], subset[0]["target_lat"], subset[0]["target_lon"])
                    for c in caps
                ),
            }
        common = [r for r in subset if str(r["source_probe_id"]) in models]
        if len(common) >= 3:
            caps = [
                {
                    "id": f"atlas_{r['source_probe_id']}",
                    "lat": r["source_lat"],
                    "lon": r["source_lon"],
                    "radius_km": (r["min_ms"] - models[str(r["source_probe_id"])]["intercept_ms"])
                    / models[str(r["source_probe_id"])]["slope_ms_per_km"],
                }
                for r in common
            ]
            entries["ReferenceBestline"] = {
                "region": region_row(caps, 7),
                "contains_reported_reference": contains(
                    caps, common[0]["target_lat"], common[0]["target_lon"]
                ),
                "violations": sum(
                    not contains([c], common[0]["target_lat"], common[0]["target_lon"])
                    for c in caps
                ),
                "source_count": len(common),
                "coordinates_verified": False,
            }
            # Same successfully fitted sources for fair model comparison.
            for name, speed in (("CommonDefault200", 200), ("CommonVacuum299", 299.792458)):
                points = [
                    VantagePoint(
                        id=f"atlas_{r['source_probe_id']}",
                        name=f"Atlas {r['source_probe_id']}",
                        lat=r["source_lat"],
                        lon=r["source_lon"],
                        source="estimated",
                    )
                    for r in common
                ]
                caps = constraints(points, [r["min_ms"] for r in common], speed)
                entries[name] = {
                    "region": region_row(caps, 7),
                    "contains_reported_reference": contains(
                        caps, common[0]["target_lat"], common[0]["target_lon"]
                    ),
                    "violations": sum(
                        not contains([c], common[0]["target_lat"], common[0]["target_lon"])
                        for c in caps
                    ),
                    "source_count": len(common),
                }
        evaluated.append(
            {
                "anchor_id": anchor["id"],
                "country": anchor["country"],
                "asn": anchor.get("as_v4"),
                "target_ip": anchor["ip_v4"],
                "source_count": len(subset),
                "heldout_target": anchor["id"] in validation_ids,
                "models": entries,
            }
        )
    result = {
        "generated_at": now(),
        "raw_sha256": digest(directory / "phase4_anchor_raw.json"),
        "train_anchor_ids": train_ids,
        "validation_anchor_ids": validation_ids,
        "rows": rows,
        "models": models,
        "fit_errors": fit_errors,
        "evaluation": evaluated,
        "status": "REFERENCE_CALIBRATED" if models else "REFERENCE_CALIBRATION_UNAVAILABLE",
        "validation_is_pilot": True,
        "ground_truth_metrics": None,
        "coordinate_uncertainty_km": None,
        "reference_rtt_aggregation": "Minimum across >=3-reply batches in fixed 30min interval; no packet-level random split",
        "geoip_prior_attacker": "unavailable: DB-IP point labels provide no validated spatial uncertainty prior",
        "verified_ground_truth": False,
        "actual_delay_injected": False,
        "new_icmp_requests": 0,
    }
    write(directory, "phase4_anchor_calibration.json", result)
    return {
        "rows": len(rows),
        "fitted_sources": len(models),
        "fit_errors": len(fit_errors),
        "status": result["status"],
    }


def protocol(directory=DIRECTORY):
    fresh = read(directory, "phase4_fresh_sources.json")
    policy = read(directory, "phase4_frozen_policy.json")
    result = {
        "version": "phase4-fresh-blind-dry-run-v1",
        "frozen_at": now(),
        "dry_run_only": True,
        "policy_sha256": digest(directory / "phase4_frozen_policy.json"),
        "source_selection_sha256": digest(directory / "phase4_fresh_sources.json"),
        "training_inputs": {
            k: policy[k]
            for k in ("training_session_sha256", "parent_frozen_policy_sha256", "feature_sha256")
        },
        "probe_ids": [p["id"] for p in fresh["probes"]],
        "targets": [ip for ip in LABELS],
        "source_selection": fresh["selection_basis"],
        "windows": 2,
        "minimum_window_gap_seconds": 86400,
        "packets_per_source_target_window": 3,
        "configured_request_count": 144,
        "actual_sent": None,
        "definitions": [
            {
                "target": ip,
                "type": "ping",
                "af": 4,
                "packets": 3,
                "size": 48,
                "packet_interval": 1000,
                "is_oneoff": True,
                "resolve_on_probe": False,
                "description": f"Mirage Phase4 frozen pilot {label}",
            }
            for ip, label in LABELS.items()
        ],
        "baselines": [
            "Fixed0",
            "Fixed25",
            "Random0-9",
            "Historical",
            "TopK1-5",
            "Greedy",
            "GeoBucket",
            "ASNHierarchical",
            "ReferencePrior",
        ],
        "fixed_matched": "Posthoc diagnostic per policy and cohort at actual received-packet weighted mean delay; not runtime policy",
        "analysis": {
            "rtt_statistic": "min",
            "source_minimum_received": 3,
            "family": "ipv4",
            "direction": "vp_to_endpoint",
            "pair_gap_seconds": 60,
            "speed": 200,
            "depth": 7,
            "unknown_wls_minimum_sources": 3,
            "truth_error": None,
            "primary": [
                "numeric-error-aware matched-cost area",
                "reference residual",
                "known/unknown/combined mean and max added delay",
            ],
            "failure_handling": "Keep all loss/missing/duplicates; no source replacement or imputation",
        },
        "source_ip_evidence": "Atlas from remains reported metadata; actual inbound source not independently captured",
        "generalization_status": "GENERALIZATION_NOT_VALIDATED",
        "new_results_observed": False,
        "scheduled": False,
        "credit_cost": None,
        "note": "Fresh policies fixed before any new source RTT. Window times and permission/credit check remain before submission. No new jobs created by this command.",
    }
    cached(directory, "phase4_blind_protocol.json", lambda: result)
    return {"requests": 144, "probe_ids": result["probe_ids"], "scheduled": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("sources", "anchors", "calibrate", "protocol"))
    args = parser.parse_args()
    action = {
        "sources": sources,
        "anchors": anchor_data,
        "calibrate": calibrate,
        "protocol": protocol,
    }[args.action]
    print(json.dumps(action()))


if __name__ == "__main__":
    main()
