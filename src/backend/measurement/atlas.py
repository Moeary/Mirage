"""Bounded RIPE Atlas one-off ping plans and loss-preserving result ingestion.

Public reads need no key. Only the explicit --create command schedules probes.
Credentials are sent as headers and never stored in measurement artifacts.
"""

import argparse
import ipaddress
import json
import math
import os
from datetime import datetime, timezone

import httpx

from backend.measurement.analysis import analyze_session
from backend.measurement.probes import PRIVATE_DIR, ssh_nodes, validate_public_ip
from backend.models import ExperimentConfig, Location
from backend.simulator.engine import simulate

BASE = "https://atlas.ripe.net/api/v2/"
DIRECTORY = PRIVATE_DIR / "atlas"
COUNTRIES = ("SG", "JP", "HK", "US", "DE", "AU", "ZA")


def now():
    return datetime.now(timezone.utc).isoformat()


def save(name, data):
    DIRECTORY.mkdir(parents=True, exist_ok=True)
    (DIRECTORY / name).write_text(
        json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8"
    )


def api_key():
    value = os.environ.get("RIPE_ATLAS_API_KEY") or os.environ.get("ATLAS_API_KEY")
    path = PRIVATE_DIR / "ripe_atlas_api_key.txt"
    if not value and path.is_file():
        value = path.read_text(encoding="utf-8-sig").strip()
    if value and any(c.isspace() for c in value):
        raise ValueError("Atlas key must be a single token")
    return value


def client(auth=False):
    key = api_key() if auth else None
    return httpx.Client(
        base_url=BASE,
        timeout=30,
        follow_redirects=False,
        headers={"Authorization": f"Key {key}"} if key else {},
    )


def get(connection, path, params=None):
    response = connection.get(path, params=params)
    if response.status_code != 200:
        raise ValueError(
            f"Atlas GET failed with HTTP {response.status_code}; check measurement visibility or credentials"
        )
    return response.json()


def coordinate(probe):
    values = (probe.get("geometry") or {}).get("coordinates")
    if not values or len(values) != 2:
        return None
    lon, lat = values
    if (
        not isinstance(lat, (int, float))
        or not isinstance(lon, (int, float))
        or not math.isfinite(lat)
        or not math.isfinite(lon)
        or not -90 <= lat <= 90
        or not -180 <= lon <= 180
    ):
        return None
    return Location(
        name=f"Atlas {probe['id']} · {probe.get('country_code') or 'unknown'}",
        lat=lat,
        lon=lon,
        source="estimated",
        verification_note="Public RIPE Atlas reported probe coordinates, not independently surveyed ground truth",
    )


def prepare(countries=COUNTRIES, packets=3):
    targets = ssh_nodes()
    if not 1 <= len(targets) <= 3:
        raise ValueError("Use one to three existing public SSH server targets")
    if (
        not 1 <= len(countries) <= 12
        or len(set(countries)) != len(countries)
        or not 1 <= packets <= 4
    ):
        raise ValueError("Use 1–12 distinct countries and 1–4 packets per probe")
    probes, missing = [], []
    with client() as connection:
        for country in countries:
            data = get(
                connection,
                "probes/",
                {
                    "status": 1,
                    "country_code": country,
                    "is_public": "true",
                    "tags": "system-ipv4-works",
                    "page_size": 25,
                },
            )
            eligible = [
                p
                for p in data["results"]
                if p.get("is_public")
                and p.get("address_v4")
                and coordinate(p)
                and p.get("status", {}).get("id") == 1
            ]
            eligible.sort(key=lambda p: (not p.get("is_anchor", False), p["id"]))
            if eligible:
                probes.append(eligible[0])
            else:
                missing.append(country)
    if len(probes) < 3:
        raise ValueError("Fewer than three located connected IPv4 probes available")
    total = len(targets) * len(probes) * packets
    if total > 100:
        raise ValueError("This first-round plan is capped at 100 Echo Requests")
    payload = {
        "definitions": [
            {
                "type": "ping",
                "target": validate_public_ip(t["ip"]),
                "af": 4,
                "description": f"Mirage one-off RTT experiment {now()}",
                "packets": packets,
                "size": 48,
                "packet_interval": 1000,
                "is_public": True,
                "resolve_on_probe": False,
            }
            for t in targets
        ],
        "probes": [
            {
                "type": "probes",
                "value": ",".join(str(p["id"]) for p in probes),
                "requested": len(probes),
            }
        ],
        "is_oneoff": True,
    }
    result = {
        "prepared_at": now(),
        "targets": targets,
        "probes": probes,
        "missing_countries": missing,
        "payload": payload,
        "echo_requests": total,
        "estimated_credits": total * 2,
        "actual_probes_scheduled": False,
        "note": "Public one-off measurements; probe coordinates are Atlas reports, not independently verified; no automatic submission or recurring schedule",
    }
    save("plan.json", result)
    return result


def create(plan):
    if not api_key():
        raise ValueError(
            "Atlas creation requires a configured key; the web UI may instead use your logged-in session"
        )
    payload = plan["payload"]
    definitions, selections = payload.get("definitions", []), payload.get("probes", [])
    if (
        payload.get("is_oneoff") is not True
        or not 1 <= len(definitions) <= 3
        or len(selections) != 1
    ):
        raise ValueError("Only bounded one-off plans may be submitted")
    selection = selections[0]
    ids = selection.get("value", "").split(",")
    if (
        selection.get("type") != "probes"
        or not all(i.isdigit() and int(i) > 0 for i in ids)
        or len(set(ids)) != len(ids)
        or selection.get("requested") != len(ids)
    ):
        raise ValueError("Use one exact set of distinct positive probe IDs")
    for definition in definitions:
        validate_public_ip(definition["target"])
        if (
            definition["type"] != "ping"
            or definition["af"] != 4
            or not 1 <= definition["packets"] <= 4
        ):
            raise ValueError("Invalid ping plan")
    total = sum(d["packets"] for d in definitions) * len(ids)
    if total > 100 or len({d["target"] for d in definitions}) != len(definitions):
        raise ValueError("At most 100 Echo Requests and three distinct targets are allowed")
    submission = DIRECTORY / "submission.json"
    if submission.is_file():
        previous = json.loads(submission.read_text(encoding="utf-8"))
        if (
            previous.get("status") in {"created", "submission_pending", "submission_unknown"}
            and previous.get("plan", {}).get("payload") == payload
        ):
            raise ValueError(
                "Plan already submitted or outcome unknown; inspect Atlas before creating a new plan"
            )
    pending = {"submitted_at": now(), "status": "submission_pending", "plan": plan}
    save("submission.json", pending)
    # No retry: an ambiguous timeout must not silently create a duplicate experiment.
    with client(auth=True) as connection:
        try:
            response = connection.post("measurements/", json=payload)
        except httpx.RequestError as exc:
            pending["status"] = "submission_unknown"
            save("submission.json", pending)
            raise ValueError(
                "Atlas submission response unavailable; inspect your account before retrying"
            ) from exc
    if response.status_code != 201:
        pending.update(status="rejected", http_status=response.status_code)
        save("submission.json", pending)
        raise ValueError(
            f"Atlas submission rejected with HTTP {response.status_code}; check credits, key permission and account quotas"
        )
    pending.update(status="created", measurement_ids=response.json()["measurements"])
    save("submission.json", pending)
    return pending


def normalize(bundles):
    observations, targets, locations, excluded = [], {}, {}, []
    for bundle in bundles:
        definition = bundle["measurement"]
        if definition.get("type") != "ping":
            raise ValueError("Only ICMP ping measurements can be imported")
        target = validate_public_ip(definition["target_ip"])
        targets[target] = {"ip": target, "measurement_id": definition["id"]}
        for raw in bundle["results"]:
            identifier = raw.get("prb_id")
            probe = bundle["probes"].get(str(identifier))
            loc = coordinate(probe) if probe else None
            if (
                raw.get("type") != "ping"
                or raw.get("msm_id") != definition["id"]
                or raw.get("proto") != "ICMP"
                or raw.get("af") != definition["af"]
                or raw.get("dst_addr") != target
            ):
                excluded.append(
                    {
                        "probe_id": identifier,
                        "reason": "measurement/target/protocol/family mismatch",
                    }
                )
                continue
            timestamp = raw.get("timestamp")
            if not isinstance(timestamp, (int, float)):
                excluded.append({"probe_id": identifier, "reason": "missing timestamp"})
                continue
            observer = f"atlas_{identifier}"
            if loc:
                locations[observer] = loc.model_dump()
            samples = []
            for packet in raw.get("result", []):
                if packet.get("dup"):
                    continue
                rtt = packet.get("rtt")
                reply = packet.get("src_Addr", packet.get("src_addr", target))
                success = (
                    isinstance(rtt, (int, float))
                    and math.isfinite(rtt)
                    and 0 <= rtt <= 1_000_000
                    and not packet.get("error")
                    and not packet.get("x")
                )
                try:
                    success = success and ipaddress.ip_address(reply) == ipaddress.ip_address(
                        target
                    )
                except ValueError:
                    success = False
                samples.append(
                    {
                        "sequence": len(samples) + 1,
                        "status": "Success" if success else "NoReply",
                        "rtt_ms": float(rtt) if success else None,
                        "rtt_upper_ms": None,
                        "reply_ip": reply if success else None,
                        "resolution_ms": None,
                        "precision_basis": "Atlas reported floating RTT; timer resolution not asserted",
                        "atlas_packet": packet,
                    }
                )
            sent = raw.get("sent", definition.get("packets", len(samples)))
            if not isinstance(sent, int) or not 1 <= sent <= 16 or len(samples) > sent:
                excluded.append({"probe_id": identifier, "reason": "invalid packet counts"})
                continue
            while len(samples) < sent:
                samples.append(
                    {
                        "sequence": len(samples) + 1,
                        "status": "NoReply",
                        "rtt_ms": None,
                        "rtt_upper_ms": None,
                        "reply_ip": None,
                    }
                )
            received = sum(s["status"] == "Success" for s in samples)
            observations.append(
                {
                    "observer_id": observer,
                    "observer_name": loc.name if loc else observer,
                    "observer_ip": raw.get("from"),
                    "target_ip": target,
                    "family": "ipv4" if raw["af"] == 4 else "ipv6",
                    "protocol": "ICMP Echo",
                    "direction": "vp_to_endpoint",
                    "requested_count": sent,
                    "received": received,
                    "loss_fraction": 1 - received / sent,
                    "samples": samples,
                    "finished_at": datetime.fromtimestamp(timestamp, timezone.utc).isoformat(),
                    "atlas_measurement_id": definition["id"],
                    "atlas_probe_id": identifier,
                    "atlas_probe_metadata": probe,
                    "error": raw.get("error"),
                }
            )
    return {
        "data_source": "measured",
        "collected_at": now(),
        "provider": "RIPE Atlas",
        "targets": list(targets.values()),
        "observations": observations,
        "observer_locations": locations,
        "excluded": excluded,
        "note": "Packet RTT and failure records retained; probe-reported coordinates and GeoIP target labels are references, not verified ground truth",
    }


def fetch(ids):
    if (
        not 1 <= len(ids) <= 3
        or len(set(ids)) != len(ids)
        or any(not isinstance(i, int) or i <= 0 for i in ids)
    ):
        raise ValueError("Use one to three distinct positive measurement IDs")
    bundles = []
    with client(auth=bool(api_key())) as connection:
        for measurement_id in ids:
            definition = get(connection, f"measurements/{measurement_id}/")
            if definition.get("type") != "ping":
                raise ValueError("Only ping measurements are supported")
            results = get(connection, f"measurements/{measurement_id}/latest/")
            if not isinstance(results, list) or len(results) > 100:
                raise ValueError("Latest result import is limited to 100 probes per measurement")
            probes = {}
            for identifier in sorted({r["prb_id"] for r in results if r.get("prb_id")}):
                probes[str(identifier)] = get(connection, f"probes/{identifier}/")
            bundles.append(
                {
                    "measurement": definition,
                    "results": results,
                    "probes": probes,
                    "metadata_retrieved_at": now(),
                }
            )
    session = normalize(bundles)
    save("raw.json", bundles)
    save("session.json", session)
    return session


def evaluate(session, target=None):
    target = target or Location(
        name="Singapore model reference", lat=1.3521, lon=103.8198, source="manual"
    )
    locations = {k: Location.model_validate(v) for k, v in session["observer_locations"].items()}
    runs, errors = [], []
    for endpoint in session["targets"]:
        for strategy in ("original", "fixed", "target_profile", "adaptive"):
            try:
                data = analyze_session(
                    session,
                    endpoint["ip"],
                    target,
                    "fixed" if strategy == "original" else strategy,
                    0 if strategy == "original" else 25,
                    50,
                    observer_locations=locations,
                    average_budget_ms=25,
                )
                config = ExperimentConfig.model_validate(data["config"])
                config.measurement_provenance.update(
                    provider="RIPE Atlas",
                    measurement_id=str(endpoint["measurement_id"]),
                    probe_coordinate_basis="Atlas publicly reported; not independently verified",
                    sample_basis="Atlas packet RTT as reported, no asserted timer upper bound",
                )
                for vp in config.vps:
                    record = next(
                        r
                        for r in session["observations"]
                        if r["observer_id"] == vp.id and r["target_ip"] == endpoint["ip"]
                    )
                    p = record["atlas_probe_metadata"] or {}
                    vp.probe_type = "atlas_probe"
                    vp.country = p.get("country_code")
                    vp.asn = p.get("asn_v4" if vp.family == "ipv4" else "asn_v6")
                data.update(config=config.model_dump(), result=simulate(config))
                runs.append(
                    {
                        "comparison_policy": strategy,
                        "measurement_id": endpoint["measurement_id"],
                        **data,
                    }
                )
            except ValueError as exc:
                errors.append(
                    {"target_ip": endpoint["ip"], "strategy": strategy, "error": str(exc)}
                )
    output = {
        "data_source": "measured",
        "actual_delay_injected": False,
        "runs": runs,
        "errors": errors,
        "session_excluded": session["excluded"],
        "reference_profile_source": "synthetic_model",
        "note": "Real Atlas ICMP input; added delays are simulations. No verified endpoint truth or measured Singapore reference is assumed",
    }
    save("analysis.json", output)
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--prepare", action="store_true")
    parser.add_argument("--create", action="store_true")
    parser.add_argument("--measurement-ids", nargs="+", type=int)
    args = parser.parse_args()
    if args.measurement_ids:
        output = evaluate(fetch(args.measurement_ids))
        print(
            json.dumps(
                {"runs": len(output["runs"]), "errors": output["errors"]}, ensure_ascii=False
            )
        )
    elif args.create:
        output = create(json.loads((DIRECTORY / "plan.json").read_text(encoding="utf-8")))
        print(
            json.dumps(
                {"status": output["status"], "measurement_ids": output.get("measurement_ids")},
                ensure_ascii=False,
            )
        )
    else:
        output = prepare()
        print(
            json.dumps(
                {
                    "probe_ids": [p["id"] for p in output["probes"]],
                    "countries": [p["country_code"] for p in output["probes"]],
                    "echo_requests": output["echo_requests"],
                    "estimated_credits": output["estimated_credits"],
                    "created": False,
                },
                ensure_ascii=False,
            )
        )
