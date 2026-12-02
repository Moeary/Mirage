"""Real samples are preserved; only subsequent shaping is a simulation."""

import ipaddress
import re
from typing import Any

from backend.adapters.geoip.catalog import CatalogGeoIPProvider
from backend.adapters.geoip.provider import MMDBGeoIPProvider
from backend.geolocation.geometry import distance_km
from backend.geolocation.locators import contains
from backend.models import ExperimentConfig, Location, ReferenceRTT, StrategyConfig, VantagePoint
from backend.simulator.engine import simulate


def plan_source(
    source_ip: str, baseline_ms: float, target: Location, budget_ms: float, speed: float = 200
) -> dict[str, Any]:
    geo = CatalogGeoIPProvider(MMDBGeoIPProvider()).lookup(source_ip)
    if geo.get("lat") is None or geo.get("lon") is None:
        return {"source": geo, "status": "location_unknown", "baseline_rtt_ms": baseline_ms}
    requested = 2 * float(distance_km(geo["lat"], geo["lon"], target.lat, target.lon)) / speed + 2
    required = max(0.0, requested - baseline_ms)
    added = min(required, budget_ms)
    return {
        "source": geo,
        "status": "planned",
        "baseline_rtt_ms": baseline_ms,
        "target_rtt_ms": requested,
        "required_delay_ms": required,
        "added_delay_ms": added,
        "achieved_rtt_ms": baseline_ms + added,
        "residual_ms": baseline_ms + added - requested,
        "physically_infeasible": requested < baseline_ms or required > budget_ms,
        "reason": "target_below_original"
        if requested < baseline_ms
        else "budget_exceeded"
        if required > budget_ms
        else None,
        "label": target.model_dump(),
        "label_changes_geoip": False,
        "actual_delay_injected": False,
    }


def analyze_session(
    session: dict[str, Any],
    target_ip: str,
    target: Location,
    strategy: str = "target_profile",
    delay_ms: float = 30,
    budget_ms: float = 200,
    local_location: Location | None = None,
    observer_locations: dict[str, Location] | None = None,
    speed: float = 200,
    average_budget_ms: float = 25,
) -> dict[str, Any]:
    geo = CatalogGeoIPProvider(MMDBGeoIPProvider())
    client_geo = geo.lookup(target_ip)
    if client_geo.get("lat") is None or client_geo.get("lon") is None:
        raise ValueError(
            "Target has no GeoIP coordinates; provide a locatable target for this demo"
        )
    client = Location(
        name=f"{client_geo.get('city') or target_ip} · GeoIP参考",
        lat=client_geo["lat"],
        lon=client_geo["lon"],
        source=client_geo.get("source", "estimated"),
        verified=client_geo.get("verified", False),
        verification_note=client_geo.get("verification_note"),
    )
    vps, plans, excluded = [], [], []
    observer_locations = observer_locations or {}

    def sample_rtt(sample):
        value = sample.get("rtt_upper_ms")
        return (
            value
            if value is not None
            else sample.get("rtt_ms")
            if session.get("provider") == "RIPE Atlas"
            else None
        )

    for observation in session.get("observations", []):
        if (
            observation["target_ip"] != target_ip
            or observation.get("direction", "vp_to_endpoint") != "vp_to_endpoint"
        ):
            continue
        samples = [
            float(sample_rtt(s))
            for s in observation["samples"]
            if s.get("status") == "Success"
            and sample_rtt(s) is not None
            and s.get("reply_ip") is not None
            and ipaddress.ip_address(s["reply_ip"]) == ipaddress.ip_address(target_ip)
        ]
        if not samples:
            excluded.append(
                {"observer": observation["observer_name"], "reason": "no_successful_echo_reply"}
            )
            continue
        record = geo.lookup(observation["observer_ip"]) if observation.get("observer_ip") else {}
        location = observer_locations.get(observation["observer_id"])
        if not location and observation["observer_id"] == "local":
            location = local_location
        if not location and observation.get("observer_ip"):
            if record.get("lat") is not None and record.get("lon") is not None:
                location = Location(
                    name=observation["observer_name"],
                    lat=record["lat"],
                    lon=record["lon"],
                    source=record.get("source", "estimated"),
                    verified=record.get("verified", False),
                    verification_note=record.get("verification_note"),
                )
        if location is None:
            excluded.append(
                {"observer": observation["observer_name"], "reason": "observer_location_unknown"}
            )
            continue
        identifier = re.sub(r"[^a-zA-Z0-9_-]", "_", observation["observer_id"])
        vps.append(
            VantagePoint(
                id=identifier,
                name=observation["observer_name"],
                lat=location.lat,
                lon=location.lon,
                family=observation["family"],
                measured_samples_ms=samples,
                observer_ip=observation.get("observer_ip"),
                path_stretch=1,
                processing_ms=2,
                source=location.source,
                verified=location.verified,
                verification_note=location.verification_note,
                country=record.get("country"),
                city=record.get("city"),
                asn=record.get("asn"),
                data_version=record.get("data_version"),
                probe_type="local_agent" if observation["observer_id"] == "local" else "ssh_agent",
            )
        )
        requested = (
            2 * float(distance_km(location.lat, location.lon, target.lat, target.lon)) / speed + 2
        )
        plans.append(
            {
                "id": identifier,
                "observer": observation["observer_name"],
                "target_rtt_ms": requested,
                "original_min_ms": min(samples),
                "received": len(samples),
                "loss_fraction": observation["loss_fraction"],
                "budget_ms": budget_ms,
            }
        )
    if not vps:
        raise ValueError(
            "No successful probes with known VP coordinates; set local coordinates or retry another observer"
        )
    # A per-sample budget is enforced explicitly, not by relabeling the physical mode.
    config = ExperimentConfig(
        title=f"Measured ICMP · {target_ip}",
        data_source="measured",
        position_basis="geoip_reference",
        client=client,
        vpn=target,
        vps=vps,
        samples=max(len(v.measured_samples_ms) for v in vps),
        strategy=StrategyConfig(name="fixed", delay_ms=delay_ms)
        if strategy == "fixed"
        else StrategyConfig(
            name=strategy,
            target=target,
            use_vpn_reference=False,
            average_budget_ms=average_budget_ms,
        ),
        propagation_km_per_ms=speed,
        network_km_per_ms=speed,
        measurement_provenance={
            "target_ip": target_ip,
            "protocol": "ICMP Echo",
            "collected_at": session.get("collected_at", "unknown"),
            "sample_basis": "successful replies + conservative timer resolution; no fabricated samples",
        },
    )
    # Preserve original samples in config; budget-aware shaping belongs in the strategy plugin.
    config.strategy.delay_budget_ms = budget_ms
    result = simulate(config)
    return {
        "config": config.model_dump(),
        "result": result,
        "plans": plans,
        "excluded": excluded,
        "target_geoip": client_geo,
        "target_regions": [
            {
                "group": after["id"],
                "before_contains_target": contains(before["constraints"], target.lat, target.lon),
                "after_contains_target": contains(after["constraints"], target.lat, target.lon),
            }
            for before, after in zip(result["baseline"], result["obfuscated"], strict=True)
        ],
        "actual_delay_injected": False,
        "notes": [
            "GeoIP errors and coverage refer to database labels, not verified physical positions.",
            "Matching a target RTT profile is not equivalent to making every attacker report that city.",
        ],
    }


def paired_reference(
    session: dict,
    real_ip: str,
    reference_ip: str,
    target: Location,
    local_location: Location | None = None,
    observer_locations=None,
) -> dict:
    if real_ip == reference_ip:
        raise ValueError("Real and reference endpoints must differ")
    data = analyze_session(
        session,
        real_ip,
        target,
        local_location=local_location,
        observer_locations=observer_locations,
    )
    config = ExperimentConfig.model_validate(data["config"])
    pairs, excluded = [], []
    for vp in config.vps:
        reference = next(
            (
                r
                for r in session["observations"]
                if r["target_ip"] == reference_ip
                and re.sub(r"[^a-zA-Z0-9_-]", "_", r["observer_id"]) == vp.id
                and r.get("direction", "vp_to_endpoint") == "vp_to_endpoint"
                and r["family"] == vp.family
            ),
            None,
        )
        samples = (
            [
                s["rtt_upper_ms"]
                for s in reference["samples"]
                if s.get("status") == "Success"
                and s.get("rtt_upper_ms") is not None
                and s.get("reply_ip")
                and ipaddress.ip_address(s["reply_ip"]) == ipaddress.ip_address(reference_ip)
            ]
            if reference
            else []
        )
        if not samples:
            excluded.append(
                {"id": vp.id, "reason": "no_same_direction_same_family_reference_replies"}
            )
            continue
        vp.reference = ReferenceRTT(
            source="measured",
            rtt_ms=min(samples),
            low_ms=min(samples),
            high_ms=max(samples),
            timestamp=reference.get("finished_at", session.get("collected_at", "unknown")),
            endpoint_ip=reference_ip,
            target=target,
            provenance="Same VP, same family, VP→endpoint, same stored collection session; endpoint location is declared separately",
        )
        pairs.append(
            {
                "id": vp.id,
                "real_endpoint_rtt_ms": min(vp.measured_samples_ms),
                "reference_endpoint_rtt_ms": min(samples),
                "timestamp": vp.reference.timestamp,
                "measurement_type": "icmp",
                "ground_truth_verified": target.verified,
                "reference": vp.reference.model_dump(),
            }
        )
    if not pairs:
        raise ValueError("No paired successful same-direction observations")
    # Keep unpaired VPs labeled; their fallback remains the explicit synthetic model.
    return {
        "config": config.model_dump(),
        "pairs": pairs,
        "excluded": excluded,
        "data_source": "measured",
        "note": "No reverse-path equivalence assumed; declared reference city is not automatically verified",
    }
