import subprocess
from unittest.mock import patch

import numpy as np
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend.adapters.geoip.catalog import Catalog, VPRecord, filter_records, load_catalog, lookup
from backend.adapters.namespace_lab import execute, plan
from backend.api.app import app
from backend.geolocation.calibration import fit_bestline
from backend.geolocation.locators import candidate_region, constraints
from backend.geolocation.statistical import rtt_centroid
from backend.measurement import analysis
from backend.measurement.agent import AgentConfig, run_agent, statistics
from backend.models import (
    Bestline,
    CalibrationSample,
    Location,
    RouteRule,
    RoutingConfig,
    StrategyConfig,
)
from backend.obfuscation.adaptive import optimize
from backend.phase2.experiments import designs, scenario, summarize
from backend.simulator.engine import default_config, simulate
from backend.simulator.routing import decision, leakage


def test_adaptive_hard_budgets_ragged_data_unknown_holdout_and_determinism():
    c = default_config()
    vps = c.vps[:4]
    vps[2].policy_known = False
    raw = np.array(
        [[10.0, 12.0, np.nan], [20.0, np.nan, np.nan], [25.0, 27.0, 30.0], [35.0, 36.0, np.nan]]
    )
    policy = StrategyConfig(
        name="adaptive",
        delay_budget_ms=15,
        average_budget_ms=6,
        training_vp_ids=[v.id for v in vps[:3]],
        unknown_delay_ms=2,
    )
    observed, info = optimize(raw, vps, np.array([40.0, 50.0, 50.0, 60.0]), policy, 200)
    again, again_info = optimize(raw, vps, np.array([40.0, 50.0, 50.0, 60.0]), policy, 200)
    np.testing.assert_allclose(observed, again, equal_nan=True)
    assert info == again_info
    delta = observed - raw
    assert np.nanmin(delta) >= 0 and np.nanmax(delta) <= 15 + 1e-7
    assert np.nanmean(delta) <= 6 + 1e-7
    assert info["unknown_ids"] == [vps[2].id, vps[3].id]
    assert info["truth_used_by_optimizer"] is False
    assert info["objective_after"] <= info["objective_before"] + 1e-7
    assert np.allclose(delta[2, :3], 2)


@pytest.mark.parametrize("maximum,average", [(0, 10), (30, 0)])
def test_zero_budget_adaptive_exact_baseline(maximum, average):
    c = default_config()
    c.strategy = StrategyConfig(name="adaptive", delay_budget_ms=maximum, average_budget_ms=average)
    result = simulate(c, False)
    assert result["metrics"]["mean_added_latency_ms"] == 0
    assert all(m["original_samples_ms"] == m["observed_samples_ms"] for m in result["measurements"])


def test_adaptive_ignores_unprotected_protocols_and_reports_solver_limit():
    c = default_config()
    c.routing = RoutingConfig()
    c.vps[0].measurement_protocol = "tcp"
    c.strategy = StrategyConfig(
        name="adaptive", delay_budget_ms=50, average_budget_ms=25, max_iterations=1
    )
    result = simulate(c, False)
    assert result["measurements"][0]["added_latency_ms"] == 0
    assert result["optimization"]["converged"] is False
    assert result["optimization"]["iterations"] == 1
    assert result["metrics"]["mean_added_latency_ms"] <= 25 + 1e-7


def test_reference_limit_and_target_unknown_are_conservative():
    c = default_config()
    c.vps[0].policy_known = False
    c.strategy = StrategyConfig(name="target_profile", unknown_delay_ms=3, delay_budget_ms=2)
    r = simulate(c, False)
    assert r["measurements"][0]["added_latency_ms"] == 2
    raw = np.array([[10.0, 20.0], [30.0, 35.0]])
    policy = StrategyConfig(
        name="adaptive",
        objective="target_profile",
        limit_to_reference=True,
        delay_budget_ms=50,
        average_budget_ms=50,
    )
    result, _ = optimize(raw, c.vps[:2], np.array([15.0, 40.0]), policy, 200)
    assert np.allclose(result[0], raw[0])
    assert np.max(result[1] - raw[1]) <= 5 + 1e-7


def test_measured_geoip_has_reference_distance_but_no_truth_error():
    c = default_config()
    c.data_source = "measured"
    c.position_basis = "geoip_reference"
    c.client = Location(name="estimated", lat=22.54, lon=114.05, source="estimated")
    for v in c.vps:
        v.measured_samples_ms = [v.base_rtt_ms + 10]
    r = simulate(c, False)
    g = r["obfuscated"][0]
    assert g["wls"]["reference_distance_km"] is not None
    assert g["wls"]["endpoint_error_km"] is None
    assert g["statistical"]["endpoint_error_km"] is None
    assert g["cbg"]["contains_endpoint"] is None
    c.client = Location(
        name="verified endpoint",
        lat=22.54,
        lon=114.05,
        source="verified",
        verified=True,
        verification_note="Controlled lab surveyed coordinates",
    )
    g = simulate(c, False)["obfuscated"][0]
    assert g["wls"]["endpoint_error_km"] is not None
    assert g["wls"]["error_basis"] == "verified_ground_truth"


def test_verified_coordinates_cannot_be_claimed_without_evidence():
    with pytest.raises(ValidationError):
        Location(name="x", lat=0, lon=0, verified=True)
    with pytest.raises(ValidationError):
        Location(name="x", lat=0, lon=0, source="verified", verified=True)
    with pytest.raises(ValidationError):
        Location(name="x", lat=0, lon=0, source="verified", verified=True, verification_note=" ")


def test_longest_prefix_ipv4_ipv6_unknown_and_filters():
    catalog = Catalog(
        version="test",
        records=[
            VPRecord(id="wide", name="wide", cidr="8.8.0.0/16", lat=30, lon=120, country="CN"),
            VPRecord(
                id="narrow",
                name="narrow",
                cidr="8.8.8.0/24",
                lat=1,
                lon=103,
                country="SG",
                city="S",
                asn=123,
            ),
            VPRecord(id="v6", name="v6", cidr="2001:db8::/32"),
        ],
    )
    assert lookup("8.8.8.8", catalog)["id"] == "narrow"
    assert lookup("8.8.9.9", catalog)["id"] == "wide"
    assert lookup("2001:db8::1", catalog)["status"] == "location_unknown"
    assert len(filter_records(catalog, "SG", "S", 123)) == 1
    assert lookup("8.8.8.8", catalog)["ground_truth"] is False


def test_catalog_csv_provenance_and_duplicate_validation():
    catalog = load_catalog(
        "id,cidr,name,lat,lon,source,verified,data_version\nx,8.8.8.8/32,test,1,103,manual,false,v2\n",
        "csv",
    )
    assert catalog.records[0].data_version == "v2"
    with pytest.raises(ValidationError):
        Catalog(records=[catalog.records[0]] * 2)
    with pytest.raises(ValidationError):
        VPRecord(id="x", cidr="1.1.1.1", name="x", verified=True)


@pytest.mark.parametrize(
    "mode,ipv4,ipv6",
    [
        ("direct", "direct", "direct"),
        ("full_tunnel", "vpn", "vpn"),
        ("ipv6_leakage", "vpn", "direct"),
    ],
)
def test_routing_modes_separate_endpoints(mode, ipv4, ipv6):
    c = default_config()
    c.routing = RoutingConfig(mode=mode)
    v = c.vps[0]
    assert decision(c, v)["action"] == ipv4
    v.family = "ipv6"
    assert decision(c, v)["action"] == ipv6
    c.routing.ipv6_enabled = False
    assert decision(c, v)["action"] == "reject"


def test_custom_routing_cidr_asn_protocol_port_first_match_and_unknown_country():
    c = default_config()
    v = c.vps[0]
    v.observer_ip = "8.8.8.8"
    v.asn = 123
    c.routing = RoutingConfig(
        mode="custom",
        rules=[
            RouteRule(
                name="tcp443", cidr="8.8.8.0/24", asn=123, protocol="tcp", port=443, action="direct"
            ),
            RouteRule(name="reject", action="reject"),
        ],
    )
    assert decision(c, v, "tcp")["action"] == "direct"
    assert decision(c, v, "icmp")["action"] == "reject"
    c.routing = RoutingConfig(mode="split_tunnel", default_action="vpn")
    v.country = None
    assert decision(c, v)["action"] == "vpn"


def test_icmp_only_shaping_leaves_tcp_udp_and_measured_unavailable():
    c = default_config()
    c.routing = RoutingConfig(mode="direct")
    c.strategy = StrategyConfig(name="fixed", delay_ms=30)
    result = leakage(c)
    assert [r["metrics"]["mean_added_latency_ms"] for r in result["protocols"]] == [30, 0, 0]
    assert (
        result["webrtc"]["detected"] is False and result["dns"]["client_location_inferred"] is False
    )
    c.data_source = "measured"
    for v in c.vps:
        v.measured_samples_ms = [30]
    r = leakage(c)
    assert r["protocols"][1]["status"] == "not_measured"
    assert r["protocols"][2]["data_source"] == "unavailable"


def test_statistical_baseline_no_truth_and_polar_dateline_safe():
    c = default_config()
    vps = c.vps[:3]
    for i, v in enumerate(vps):
        v.lat = 70 + i
        v.lon = 179 if i % 2 else -179
    result = rtt_centroid(vps, [10, 20, 30])
    assert abs(result["estimate"]["lon"]) > 170
    assert rtt_centroid(vps[:1], [10])["estimate"] is None
    duplicate = vps[0].model_copy(update={"id": "same_city"})
    selected = rtt_centroid([vps[0], duplicate, *vps[1:]], [1, 2, 3, 4])
    assert selected["selected_vp_ids"] == [v.id for v in vps]


def test_disabled_agent_does_not_connect_and_stats_ignore_loss():
    with patch("backend.measurement.agent.collect") as collect:
        result = run_agent(AgentConfig(endpoints=[{"id": "local"}]), "local")
        assert result["actual_probes_sent"] is False and result["data_source"] == "synthetic"
        collect.assert_not_called()
    stats = statistics(
        [
            {"status": "Success", "rtt_ms": 10},
            {"status": "TimedOut", "rtt_ms": None},
            {"status": "Success", "rtt_ms": 20},
        ],
        3,
    )
    assert (
        stats["mean_ms"] == 15
        and stats["jitter_ms"] == 10
        and stats["loss_fraction"] == pytest.approx(1 / 3)
    )
    with pytest.raises(ValidationError):
        AgentConfig(endpoints=[{"id": "local", "enabled": True}])


def test_namespace_plan_only_isolated_echo_reply_filters():
    spec = plan(30, "abcdef01")
    assert spec["actual_delay_injected"] is False
    assert all(
        command[:4] == ["ip", "netns", "exec", spec["namespaces"][1]] for command in spec["shaping"]
    )
    assert "icmp" in spec["shaping"][-1] and "0" in spec["shaping"][-1]
    assert all("replace" not in command for command in spec["setup"] + spec["shaping"])
    with pytest.raises(ValueError):
        plan(30, "shell;xx")
    with pytest.raises(RuntimeError):
        with patch("backend.adapters.namespace_lab.sys.platform", "win32"):
            execute(spec)


def test_namespace_partial_failure_cleans_only_owned_resources():
    spec = plan(30, "abcdef01")
    commands = []

    def fake(command, **kwargs):
        commands.append(command)
        if command == ["ip", "netns", "list"]:
            return subprocess.CompletedProcess(command, 0, "existing_namespace\n", "")
        if command == ["ip", "-json", "link", "show"]:
            return subprocess.CompletedProcess(command, 0, "[]", "")
        if command == spec["shaping"][0]:
            raise subprocess.CalledProcessError(2, command)
        return subprocess.CompletedProcess(command, 0, "", "")

    with (
        patch("backend.adapters.namespace_lab.sys.platform", "linux"),
        patch("backend.adapters.namespace_lab.os.geteuid", return_value=0, create=True),
        patch("backend.adapters.namespace_lab.shutil.which", return_value="/bin/tool"),
        patch("backend.adapters.namespace_lab.subprocess.run", side_effect=fake),
    ):
        report = execute(spec)
    assert report["status"] == "failed" and report["cleanup_status"] == "completed"
    assert set(tuple(c) for c in commands if c[:3] == ["ip", "netns", "delete"]) == {
        tuple(c) for c in spec["rollback"]
    }


def test_reference_pair_direction_and_provenance(monkeypatch):
    from tests.test_measurement import FakeGeo

    monkeypatch.setattr(analysis, "MMDBGeoIPProvider", FakeGeo)
    rows = []
    for ip, rtt in [("8.8.8.8", 10), ("1.1.1.1", 80)]:
        rows.append(
            {
                "target_ip": ip,
                "observer_id": "ssh:vp",
                "observer_name": "vp",
                "observer_ip": "9.9.9.9",
                "family": "ipv4",
                "direction": "vp_to_endpoint",
                "loss_fraction": 0,
                "samples": [{"status": "Success", "reply_ip": ip, "rtt_upper_ms": rtt}],
                "finished_at": "2026-10-10T00:00:00Z",
            }
        )
    session = {"collected_at": "2026-10-10T00:00:00Z", "observations": rows}
    result = analysis.paired_reference(
        session, "8.8.8.8", "1.1.1.1", Location(name="q", lat=1, lon=103)
    )
    assert result["pairs"][0]["reference_endpoint_rtt_ms"] == 80
    assert result["config"]["vps"][0]["reference"]["source"] == "measured"
    rows[1]["direction"] = "endpoint_to_vp"
    with pytest.raises(ValueError, match="paired"):
        analysis.paired_reference(session, "8.8.8.8", "1.1.1.1", Location(name="q", lat=1, lon=103))


def test_phase2_designs_paired_generation_and_seed_ci():
    designs_list = list(designs())
    assert len(designs_list) == 19
    assert {d["count"] for d in designs_list if d["experiment"] == "A_count"} == {3, 5, 10, 20, 50}
    assert {d["budget"] for d in designs_list if d["experiment"] == "B_budget"} == {
        0,
        10,
        20,
        50,
        100,
        200,
    }
    assert [v.model_dump() for v in scenario(3).vps] == [
        v.model_dump() for v in scenario(5).vps[:3]
    ]
    metrics = {"area_km2": 2, "wls_error_km": 4, "statistical_error_km": 3, "mean_added_ms": 1}
    data = summarize(
        [
            {
                "design_id": 0,
                "strategy": "original",
                "design": {},
                "seed": s,
                "converged": True,
                "metrics": metrics,
            }
            for s in (42, 43, 44)
        ]
    )
    assert data[0]["wls_error_km"]["n"] == 3 and data[0]["wls_error_km"]["mean"] == 4


def test_phase2_api_readonly_catalog_and_adaptive_validations(monkeypatch):
    from backend.api import phase2

    monkeypatch.setattr(phase2, "load_catalog", lambda: Catalog())
    client = TestClient(app)
    assert client.get("/api/phase2/catalog").status_code == 200
    c = default_config().model_dump()
    c["strategy"] = {"name": "adaptive", "delay_budget_ms": 10, "average_budget_ms": 5}
    result = client.post("/api/simulate", json=c)
    assert (
        result.status_code == 200
        and result.json()["optimization"]["truth_used_by_optimizer"] is False
    )
    c["strategy"]["average_budget_ms"] = -1
    assert client.post("/api/simulate", json=c).status_code == 422
    assert client.get("/api/phase2/namespace-plan").json()["actual_delay_injected"] is False


def calibration_samples():
    return [
        CalibrationSample(
            distance_km=d,
            rtt_ms=2 + 0.01 * d,
            data_source="synthetic",
            evidence="known synthetic anchors",
        )
        for d in (100, 500, 1000)
    ]


def test_bestline_lp_lower_envelope_radius_and_impossible_constraints():
    fit = fit_bestline(calibration_samples())
    assert fit.slope_ms_per_km == pytest.approx(0.01)
    assert fit.intercept_ms == pytest.approx(2)
    vp = default_config().vps[0].model_copy(update={"calibration": fit})
    assert constraints([vp], [7], 200)[0]["radius_km"] == pytest.approx(500)
    assert candidate_region(constraints([vp], [1], 200))["status"] == "inconsistent"
    with pytest.raises(ValidationError, match="below"):
        Bestline(slope_ms_per_km=0.02, intercept_ms=2, samples=calibration_samples())
    with pytest.raises(ValueError, match="contradicts"):
        fit_bestline([s.model_copy(update={"rtt_ms": 0.001}) for s in calibration_samples()])


def test_bestline_measured_truth_gate_and_calibration_api():
    client = TestClient(app)
    payload = {"samples": [s.model_dump() for s in calibration_samples()]}
    result = client.post("/api/phase2/calibration", json=payload)
    assert result.status_code == 200 and result.json()["algorithm_version"] == "cbg-bestline-lp-v1"
    payload["samples"][0]["data_source"] = "measured"
    assert client.post("/api/phase2/calibration", json=payload).status_code == 422
    payload["samples"][0]["ground_truth_verified"] = True
    assert client.post("/api/phase2/calibration", json=payload).status_code == 200


def test_unknown_target_profile_has_fallback_without_claiming_geographic_target():
    c = default_config()
    c.vps[0].policy_known = False
    c.strategy = StrategyConfig(name="target_profile", unknown_delay_ms=3, delay_budget_ms=10)
    row = simulate(c, False)["measurements"][0]
    assert row["added_latency_ms"] == pytest.approx(3)
    assert row["target_rtt_ms"] is None and row["residual_ms"] is None


def test_measured_route_endpoint_cannot_be_reassigned_to_vpn():
    c = default_config()
    c.data_source = "measured"
    c.position_basis = "geoip_reference"
    for v in c.vps:
        v.measured_samples_ms = [50, 51]
    c.routing = RoutingConfig(mode="full_tunnel")
    with pytest.raises(ValueError, match="reassigned"):
        simulate(c, False)


def test_reference_source_matches_actual_target_priority_and_unknown_fallback():
    c = default_config()
    c.strategy = StrategyConfig(name="target_profile")
    assert simulate(c, False)["measurements"][0]["reference_source"] == "configured_profile"
    c.strategy.use_vpn_reference = False
    c.vps[0].policy_known = False
    result = simulate(c, False)["measurements"][0]
    assert result["reference_source"] == "unknown_fallback"
    c.strategy.profile_override = True
    assert simulate(c, False)["measurements"][0]["reference_source"] == "configured_profile"
