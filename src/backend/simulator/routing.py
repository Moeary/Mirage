"""Visibility/return-path policy simulation. These decisions never configure interfaces."""

import ipaddress

from backend.models import ExperimentConfig, VantagePoint


def decision(config: ExperimentConfig, vp: VantagePoint, protocol: str | None = None) -> dict:
    policy = config.routing
    protocol = protocol or vp.measurement_protocol
    if policy is None:
        return {"action": vp.route, "reason": "legacy VP route", "protocol": protocol}
    if vp.family == "ipv6" and not policy.ipv6_enabled:
        return {"action": "reject", "reason": "IPv6 disabled in simulation", "protocol": protocol}
    if policy.mode == "direct":
        action, reason = "direct", "direct mode"
    elif policy.mode == "full_tunnel":
        action, reason = "vpn", "full tunnel mode"
    elif policy.mode == "ipv6_leakage":
        action, reason = (
            ("direct", "simulated IPv6 bypass") if vp.family == "ipv6" else ("vpn", "IPv4 tunnel")
        )
    elif policy.mode == "split_tunnel":
        action, reason = (
            ("direct", "direct country list")
            if vp.country in policy.direct_countries
            else (policy.default_action, "split default; unknown country uses default")
        )
    else:
        action, reason = policy.default_action, "custom default"
        for rule in policy.rules:
            if (
                rule.protocol
                and rule.protocol != protocol
                or rule.family
                and rule.family != vp.family
            ):
                continue
            if (
                rule.country
                and rule.country != vp.country
                or rule.asn is not None
                and rule.asn != vp.asn
            ):
                continue
            if rule.port is not None and (protocol == "icmp" or rule.port != vp.port):
                continue
            if rule.cidr:
                if not vp.observer_ip:
                    continue
                try:
                    if ipaddress.ip_address(vp.observer_ip) not in ipaddress.ip_network(
                        rule.cidr, strict=False
                    ):
                        continue
                except ValueError:
                    continue
            action, reason = rule.action, rule.name
            break
    return {
        "action": action,
        "reason": reason,
        "protocol": protocol,
        "source_ip": vp.observer_ip,
        "port": vp.port if protocol != "icmp" else None,
        "shaping_protected": protocol in policy.protected_protocols,
        "simulated": True,
    }


def routed_vps(config: ExperimentConfig):
    decisions, vps = [], []
    for vp in config.vps:
        result = decision(config, vp)
        decisions.append({"id": vp.id, **result})
        if result["action"] != "reject":
            if config.data_source == "measured" and result["action"] != vp.route:
                raise ValueError(
                    "Measured RTT cannot be reassigned to another route endpoint; collect that endpoint separately or use a synthetic scenario"
                )
            vps.append(vp.model_copy(update={"route": result["action"]}))
    if not vps:
        raise ValueError("All measurements blocked by simulated routing; enable a route or IPv6")
    return vps, decisions


def leakage(config: ExperimentConfig) -> dict:
    from backend.simulator.engine import simulate

    results = []
    for protocol in ("icmp", "tcp", "udp"):
        payload = config.model_dump()
        if config.data_source == "measured" and any(
            v.measurement_protocol != protocol for v in config.vps
        ):
            results.append(
                {
                    "protocol": protocol,
                    "status": "not_measured",
                    "data_source": "unavailable",
                    "note": "No measured samples for this protocol; not fabricated from ICMP",
                }
            )
            continue
        for vp in payload["vps"]:
            vp["measurement_protocol"] = protocol
        try:
            result = simulate(ExperimentConfig.model_validate(payload), include_geometry=False)
            results.append(
                {
                    "protocol": protocol,
                    "status": "evaluated",
                    "data_source": config.data_source,
                    "groups": result["obfuscated"],
                    "metrics": result["metrics"],
                    "direct_vps": [
                        v["id"] for v in result["routing_decisions"] if v["action"] == "direct"
                    ],
                }
            )
        except ValueError as exc:
            results.append({"protocol": protocol, "status": "blocked", "note": str(exc)})
    routing = config.routing
    delays = [r["metrics"]["mean_added_latency_ms"] for r in results if r["status"] == "evaluated"]
    return {
        "data_source": config.data_source,
        "protocols": results,
        "consistency_spread_ms": max(delays) - min(delays) if delays else None,
        "dns": {
            "status": "simulation" if routing and routing.dns_route != "unknown" else "planned",
            "route": routing.dns_route if routing else "unknown",
            "client_location_inferred": False,
        },
        "webrtc": {
            "status": "simulation"
            if routing and routing.webrtc_exposure != "unknown"
            else "planned",
            "exposure": routing.webrtc_exposure if routing else "unknown",
            "detected": False,
        },
        "actual_tunnel_connected": False,
        "note": "Protocol timings are synthetic where labeled; same ICMP samples are never relabeled measured TCP/UDP. DNS resolver location is not client location; WebRTC exposure is not automatically assumed.",
    }
