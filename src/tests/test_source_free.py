"""Unit, property, zero-leakage, and stress model tests for source-free obfuscation."""

import copy

import numpy as np
import pytest

from backend.geolocation.geometry import distance_km
from backend.measurement import atlas_phase6 as p6
from backend.models import Location, StrategyConfig, VantagePoint
from backend.obfuscation.source_free import (
    fit_anchor_bestline_prior,
    optimize_source_free_adaptive,
    predict_hybrid_region_delay,
    predict_source_free_region_delay,
    region_case_verdict,
    target_floor_ms,
    triangle_upper_bound_ms,
)
from backend.phase2.experiments import scenario
from backend.simulator.engine import simulate


def test_anchor_bestline_prior_isolates_validation_anchors():
    rows = [
        {"anchor_id": 1, "distance_km": 1000.0, "min_ms": 14.0},
        {"anchor_id": 1, "distance_km": 4000.0, "min_ms": 48.0},
        {"anchor_id": 2, "distance_km": 8000.0, "min_ms": 96.0},
        {"anchor_id": 2, "distance_km": 12000.0, "min_ms": 150.0},
        # Held-out validation anchor (must NEVER enter fit)
        {"anchor_id": 99, "distance_km": 5000.0, "min_ms": 62.0},
    ]
    prior_a = fit_anchor_bestline_prior(rows, train_anchor_ids=[1, 2], speed=200.0)
    mutated = copy.deepcopy(rows)
    mutated[-1]["min_ms"] = 1.0  # Extreme mutation in validation anchor
    prior_b = fit_anchor_bestline_prior(mutated, train_anchor_ids=[1, 2], speed=200.0)
    assert prior_a["slope_ms_per_km"] == pytest.approx(prior_b["slope_ms_per_km"])
    assert prior_a["intercept_ms"] == pytest.approx(prior_b["intercept_ms"])
    assert prior_a["slope_ms_per_km"] >= 2.0 / 200.0 - 1e-12
    assert prior_a["intercept_ms"] >= -1e-12
    assert prior_a["validation_lower_bound_violations"] == 0
    assert prior_b["validation_lower_bound_violations"] == 1
    assert not prior_a["confidence_guarantee"]


def test_source_free_region_delay_ignores_current_rtt_and_atlas_truth():
    feature = {"country": "JP", "asn": 2497, "geo_lookup": {"lat": 35.69, "lon": 139.77}}
    altered = {
        **feature,
        "current_rtt_ms": 0.001,
        "samples": [0.001, 0.002],
        "atlas_geometry": {"lat": 1.3, "lon": 103.8},
    }
    a = predict_source_free_region_delay(feature, 22.32, 114.17, 1.30, 103.79, cap_ms=25.0)
    b = predict_source_free_region_delay(altered, 22.32, 114.17, 1.30, 103.79, cap_ms=25.0)
    assert a == b
    assert not a["current_rtt_used"] and not a["source_history_used"]


def test_source_free_zero_delay_for_target_side_probe():
    # Server in Hong Kong, target in Singapore (500 km disk), unseen probe in Singapore:
    # d(probe, target) + 500 km << d(probe, server), so 0 ms delay is needed without history.
    sg_feat = {"geo_lookup": {"lat": 1.35, "lon": 103.72}}
    dec = predict_source_free_region_delay(
        sg_feat,
        server_lat=22.32,
        server_lon=114.17,
        target_lat=1.30,
        target_lon=103.79,
        radius_km=500.0,
        speed=200.0,
        cap_ms=25.0,
    )
    assert dec["status"] == "READY_SOURCE_FREE"
    assert dec["delay_ms"] == 0.0
    assert dec["required_ms"] == 0.0


def test_source_free_physics_guarantees_whole_disk_coverage_when_uncapped():
    """Exact GeoIP + r_i >= 2 d(v_i, server)/s + non-binding cap => guaranteed whole-disk cover."""
    rng = np.random.default_rng(123)
    server_lat, server_lon = 22.32, 114.17
    target_lat, target_lon = 1.30, 103.79
    radius_km, speed = 500.0, 200.0
    tri_bound = triangle_upper_bound_ms(server_lat, server_lon, target_lat, target_lon, radius_km, speed)

    for _ in range(30):
        lat = float(np.rad2deg(np.arcsin(rng.uniform(-0.95, 0.95))))
        lon = float(rng.uniform(-180.0, 180.0))
        stretch = float(rng.uniform(1.0, 2.5))
        true_rtt = stretch * 2.0 * float(distance_km(lat, lon, server_lat, server_lon)) / speed
        dec = predict_source_free_region_delay(
            {"geo_lookup": {"lat": lat, "lon": lon}},
            server_lat,
            server_lon,
            target_lat,
            target_lon,
            radius_km=radius_km,
            speed=speed,
            cap_ms=100.0,  # Non-binding cap
        )
        assert dec["required_ms"] <= tri_bound + 1e-6
        floor = target_floor_ms(lat, lon, target_lat, target_lon, radius_km, speed)
        assert true_rtt + dec["delay_ms"] >= floor - 1e-6


def test_missing_geoip_uses_conservative_triangle_fallback_and_colocated_cap_is_flagged():
    missing = predict_source_free_region_delay(
        None, 22.32, 114.17, 1.30, 103.79, radius_km=500.0, speed=200.0, cap_ms=25.0
    )
    assert missing["status"] == "FALLBACK_NO_GEOIP"
    assert not missing["geo_available"]
    assert missing["delay_ms"] == 25.0
    assert missing["cap_limited"]

    # Co-located probe in HK (like Phase 3 datawave P7292): distance=0 => lower=0 => required~30.93 > 25
    colocated = predict_source_free_region_delay(
        {"geo_lookup": {"lat": 22.32, "lon": 114.17}},
        22.32,
        114.17,
        1.30,
        103.79,
        radius_km=500.0,
        speed=200.0,
        cap_ms=25.0,
    )
    assert colocated["status"] == "INFEASIBLE_UNDER_BOUND"
    assert colocated["cap_limited"]
    verdict = region_case_verdict([colocated], source_cap_ms=25.0, mean_budget_ms=25.0)
    assert verdict["status"] == "INFEASIBLE_UNDER_BOUND"
    assert not verdict["accepted"]


def test_hybrid_routes_known_ip_to_empirical_and_unseen_ip_to_source_free():
    history = {
        "records": [
            {"source_ip": "1.1.1.1", "country": "JP", "asn": 1, "baseline_min_ms": 50.0, "reference_min_ms": 80.0}
        ],
        "unknown_baseline_min_ms": 50.0,
    }
    margin = {"margin_ms": 4.0, "transition_count": 5}
    jp_feat = {"country": "JP", "asn": 1, "geo_lookup": {"lat": 35.69, "lon": 139.77}}
    in_feat = {"country": "IN", "asn": 9498, "geo_lookup": {"lat": 30.48, "lon": 74.51}}
    kr_feat = {"country": "KR", "asn": 202422, "geo_lookup": {"lat": 37.57, "lon": 126.98}}

    known = predict_hybrid_region_delay(
        history, jp_feat, "1.1.1.1", margin, 22.32, 114.17, 1.30, 103.79, cap_ms=25.0, slope_ms_per_km=0.0118
    )
    unseen_in = predict_hybrid_region_delay(
        history, in_feat, "2.2.2.2", margin, 22.32, 114.17, 1.30, 103.79, cap_ms=25.0, slope_ms_per_km=0.0118
    )
    unseen_kr = predict_hybrid_region_delay(
        history, kr_feat, "3.3.3.3", margin, 22.32, 114.17, 1.30, 103.79, cap_ms=25.0, slope_ms_per_km=0.0118
    )
    assert known["status"] == "READY_EMPIRICAL" and known["source_history_used"]
    assert unseen_in["status"] == "READY_SOURCE_FREE" and not unseen_in["source_history_used"]
    assert unseen_kr["status"] == "INFEASIBLE_UNDER_BOUND" and unseen_kr["cap_limited"]
    assert unseen_kr["delay_ms"] == 25.0
    assert 0.0 <= known["delay_ms"] <= 25.0 and 0.0 <= unseen_in["delay_ms"] <= 25.0


def test_source_free_public_results_sanitized_and_reproducible():
    import json
    import re
    from pathlib import Path

    summary_path = Path(__file__).resolve().parents[1] / "experiments/results/source_free/summary.json"
    text = summary_path.read_text(encoding="utf-8")
    # Never leak any IPv4 addresses into public git-tracked results
    assert not re.findall(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", text)
    data = json.loads(text)
    assert data["status"] == "SOURCE_FREE_EXPERIMENTS_COMPLETE"
    assert data["network_requests"] == 0
    assert not data["real_delay_injection"]
    assert data["anchor_prior"]["validation_lower_bound_violations"] == 0
    w2 = data["phase5_w2_region_admission_summary"]
    assert w2["SourceFreeGeoBound"]["omitted_2_successes"] == 2
    assert w2["SourceFreeAnchorBestline"]["omitted_2_successes"] == 2
    assert w2["HybridSourceFreeAware"]["all_4_successes"] == 4


def test_adversarial_geoip_mislocation_exposes_failure_boundary():
    """Explicit failure boundary: if GeoIP misplaces a tight KR probe into SG, model under-delays."""
    true_kr_lat, true_kr_lon = 37.57, 126.98
    true_rtt = 36.7  # Real KR->HK RTT (needs ~15 ms to cover SG 500km disk)
    wrong_sg_feature = {"geo_lookup": {"lat": 1.35, "lon": 103.72}}  # Adversarial GeoIP error
    dec = predict_source_free_region_delay(
        wrong_sg_feature, 22.32, 114.17, 1.30, 103.79, radius_km=500.0, speed=200.0, cap_ms=25.0
    )
    assert dec["delay_ms"] == 0.0
    vp = VantagePoint(id="kr", name="kr", lat=true_kr_lat, lon=true_kr_lon)
    cov = p6.coverage([vp], [true_rtt + dec["delay_ms"]], 500.0)
    assert not cov["whole_disk_covered"]
    assert cov["worst_margin_ms"] < -10.0


def test_source_free_adaptive_never_reads_unseen_raw_rtt_and_enforces_budgets():
    cfg = scenario(count=10, seed=42, budget=50, known_fraction=0.0)
    orig = cfg.model_copy(deep=True)
    orig.strategy = StrategyConfig(name="original")
    raw = np.array([m["original_samples_ms"] for m in simulate(orig, False)["measurements"]], dtype=float)
    server_loc = Location(name="Srv", lat=cfg.client.lat, lon=cfg.client.lon, source="estimated")
    s_cfg = StrategyConfig(name="adaptive", delay_budget_ms=50.0, average_budget_ms=25.0, max_iterations=40)

    _, rep_a = optimize_source_free_adaptive(raw, cfg.vps, server_loc, s_cfg, speed=200.0, slope_ms_per_km=0.0118)
    # Drastically mutate EVERY unseen VP's true RTT: delays MUST stay bit-for-bit identical!
    mutated_raw = raw * 10.0 + 500.0
    _, rep_b = optimize_source_free_adaptive(
        mutated_raw, cfg.vps, server_loc, s_cfg, speed=200.0, slope_ms_per_km=0.0118
    )
    assert rep_a["per_vp_delay_ms"] == rep_b["per_vp_delay_ms"]
    assert not rep_a["unseen_true_rtt_used"]
    delays = np.array([rep_a["per_vp_delay_ms"][v.id] for v in cfg.vps])
    assert np.all(delays >= -1e-9) and np.all(delays <= 50.0 + 1e-7)
    assert float(np.mean(delays)) <= 25.0 + 1e-6


def test_source_free_adaptive_handles_missing_geoip_subset_safely():
    cfg = scenario(count=7, seed=42, budget=50, known_fraction=0.0)
    orig = cfg.model_copy(deep=True)
    orig.strategy = StrategyConfig(name="original")
    raw = np.array([m["original_samples_ms"] for m in simulate(orig, False)["measurements"]], dtype=float)
    server_loc = Location(name="Srv", lat=cfg.client.lat, lon=cfg.client.lon, source="estimated")
    s_cfg = StrategyConfig(name="adaptive", delay_budget_ms=50.0, average_budget_ms=25.0, max_iterations=40)

    missing = {"vp0", "vp1"}
    _, rep = optimize_source_free_adaptive(
        raw, cfg.vps, server_loc, s_cfg, speed=200.0, slope_ms_per_km=0.0118, missing_geo_vp_ids=missing
    )
    assert rep["source_modes"]["vp0"] == "missing_geoip_fallback"
    assert rep["source_modes"]["vp2"] == "source_free_prior"
    assert rep["per_vp_delay_ms"]["vp0"] == pytest.approx(25.0)
    delays = np.array([rep["per_vp_delay_ms"][v.id] for v in cfg.vps])
    assert float(np.mean(delays)) <= 25.0 + 1e-6
