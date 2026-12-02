import io
import json
import math
import zipfile

import numpy as np
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend.adapters.interfaces import DisabledNetworkAdapter
from backend.api.app import app, default_strategies
from backend.config_io import dump_config, load_config, load_profile
from backend.experiments import scenarios
from backend.geolocation.geometry import EARTH_AREA_KM2, EARTH_RADIUS_KM, distance_km, rtt_radius_km
from backend.geolocation.locators import (
    candidate_region,
    constraints,
    contains,
    weighted_least_squares,
)
from backend.models import ExperimentConfig, StrategyConfig
from backend.obfuscation import apply_strategy
from backend.simulator.engine import compare, confidence_interval, default_config, simulate


def configured(strategy, **kwargs):
    payload = default_config().model_dump()
    payload.update(strategy=strategy, **kwargs)
    return ExperimentConfig.model_validate(payload)


def test_full_override_and_fallback_are_exact():
    config = configured(
        dict(
            name="full_override",
            simulation_only=True,
            default_rtt_ms=101,
            overrides={"beijing": 75, "singapore": 1},
        ),
        physical_mode=False,
    )
    result = simulate(config, False)
    assert result["measurements"][0]["observed_samples_ms"] == [75] * config.samples
    assert result["measurements"][1]["observed_rtt_ms"] == 101
    assert result["measurements"][5]["physically_infeasible"]
    assert (
        result["metrics"]["mean_signed_rtt_change_ms"] != result["metrics"]["mean_added_latency_ms"]
    )


def test_fixed_is_nonnegative_and_baseline_is_paired():
    original = simulate(default_config(), False)
    fixed = simulate(configured(dict(name="fixed", delay_ms=30)), False)
    for a, b in zip(original["measurements"], fixed["measurements"], strict=True):
        assert a["original_samples_ms"] == b["original_samples_ms"]
        assert b["observed_rtt_ms"] == pytest.approx(a["original_rtt_ms"] + 30)
    assert fixed["metrics"]["mean_added_latency_ms"] == 30
    assert fixed["metrics"]["p95_added_latency_ms"] == 30
    with pytest.raises(ValidationError):
        StrategyConfig(name="fixed", delay_ms=-1)


@pytest.mark.parametrize("distribution", ["uniform", "normal", "lognormal"])
def test_random_delays_are_positive_seeded_and_samplewise(distribution):
    c = configured(dict(name="randomized", distribution=distribution))
    a, b = simulate(c, False), simulate(c, False)
    assert a == b
    for row in a["measurements"]:
        assert np.all(np.array(row["observed_samples_ms"]) >= row["original_samples_ms"])
    assert len(set(a["measurements"][0]["observed_samples_ms"])) > 1


def test_target_infeasible_is_clamped_and_explained():
    result = simulate(configured(dict(name="target_profile")), False)
    singapore = result["measurements"][5]
    assert singapore["target_rtt_ms"] == 3
    assert singapore["observed_rtt_ms"] == singapore["original_rtt_ms"]
    assert singapore["physically_infeasible"]
    assert singapore["residual_ms"] > 0
    assert "reducing" in singapore["reason"]
    assert result["metrics"]["mean_added_latency_ms"] >= 0
    beijing = result["measurements"][0]
    assert not beijing["physically_infeasible"]
    assert beijing["observed_rtt_ms"] == 65


def test_composition_never_reduces_rtt():
    c = configured(
        dict(
            name="composite",
            steps=[
                dict(name="target_profile"),
                dict(name="fixed", delay_ms=10),
                dict(name="randomized"),
            ],
        )
    )
    result = simulate(c, False)
    assert result["measurements"][5]["physically_infeasible"]
    for row in result["measurements"]:
        assert np.all(
            np.array(row["observed_samples_ms"]) >= np.array(row["original_samples_ms"]) + 10
        )
    with pytest.raises(ValidationError):
        StrategyConfig(name="composite", steps=[dict(name="full_override", simulation_only=True)])


def test_roundtrip_geometry_antimeridian_and_poles():
    assert distance_km(0, 0, 0, 90) == pytest.approx(math.pi * EARTH_RADIUS_KM / 2)
    assert distance_km(0, 179, 0, -179) == pytest.approx(2 * math.pi / 180 * EARTH_RADIUS_KM)
    assert distance_km(90, -100, 90, 170) == pytest.approx(0, abs=1e-8)
    assert rtt_radius_km(20, 200) == 2000
    assert rtt_radius_km(1e6, 200) == pytest.approx(math.pi * EARTH_RADIUS_KM)


@pytest.mark.parametrize("lat,lon", [(0, 0), (35, 179), (88, -80)])
def test_cbg_cap_area_bounds_enclose_analytic_area(lat, lon):
    radius = 1500
    exact = 2 * math.pi * EARTH_RADIUS_KM**2 * (1 - math.cos(radius / EARTH_RADIUS_KM))
    result = candidate_region([dict(lat=lat, lon=lon, radius_km=radius)], depth=4)
    assert result["area_lower_km2"] <= exact <= result["area_upper_km2"]
    assert result["estimate"] is None
    fine = candidate_region(
        [dict(lat=lat, lon=lon, radius_km=radius)], depth=5, include_geometry=False
    )
    assert fine["area_error_bound_km2"] <= result["area_error_bound_km2"]


def test_delay_only_region_is_superset_with_bounded_area():
    c = default_config()
    caps_before = constraints(c.vps, [vp.base_rtt_ms for vp in c.vps], 200)
    caps_after = constraints(c.vps, [vp.base_rtt_ms + 30 for vp in c.vps], 200)
    rng = np.random.default_rng(22)
    for lat, lon in zip(
        np.rad2deg(np.arcsin(rng.uniform(-1, 1, 500))), rng.uniform(-180, 180, 500)
    ):
        if contains(caps_before, lat, lon):
            assert contains(caps_after, lat, lon)
    a, b = candidate_region(caps_before, 4), candidate_region(caps_after, 4)
    assert b["area_upper_km2"] >= a["area_lower_km2"]
    assert contains(caps_after, c.client.lat, c.client.lon)


def test_uncertain_empty_and_global_regions_do_not_invent_coordinates():
    global_region = candidate_region([dict(lat=0, lon=0, radius_km=math.pi * EARTH_RADIUS_KM)])
    assert global_region["status"] == "unconstrained"
    assert global_region["area_lower_km2"] == pytest.approx(EARTH_AREA_KM2)
    empty = candidate_region([dict(lat=0, lon=0, radius_km=10), dict(lat=0, lon=90, radius_km=10)])
    assert empty["status"] == "inconsistent"
    assert empty["area_upper_km2"] == 0
    tiny = candidate_region([dict(lat=0, lon=0, radius_km=0.001)], depth=1)
    assert tiny["status"] == "resolution_limited"
    assert tiny["area_upper_km2"] > 0
    assert tiny["estimate"] is None


def test_wls_fits_ideal_data_without_access_to_truth():
    c = default_config()
    vps = c.vps[:5]
    rtt = [2 * distance_km(v.lat, v.lon, c.client.lat, c.client.lon) / 200 for v in vps]
    fit = weighted_least_squares(vps, rtt, 200)
    assert (
        distance_km(fit["estimate"]["lat"], fit["estimate"]["lon"], c.client.lat, c.client.lon) < 1
    )
    assert weighted_least_squares(vps[:2], rtt[:2], 200)["estimate"] is None
    assert weighted_least_squares([vps[0]] * 3, [5] * 3, 200)["status"] == "degenerate_geometry"


def test_noise_physical_floor_and_synthetic_bad_input():
    payload = default_config().model_dump()
    for vp in payload["vps"]:
        vp.update(base_rtt_ms=None, jitter_ms=5, noise_ms=100)
    run = simulate(ExperimentConfig.model_validate(payload), False)
    for row in run["measurements"]:
        assert min(row["original_samples_ms"]) >= row["propagation_floor_ms"] - 1e-7
    payload["vps"][0]["base_rtt_ms"] = 0
    bad = simulate(ExperimentConfig.model_validate(payload), False)
    assert any("manual base" in w for w in bad["warnings"])


def test_split_routes_are_not_intersected():
    data = default_config().model_dump()
    data["vps"][0].update(route="vpn", family="ipv6", base_rtt_ms=None)
    data["relay"] = {"name": "relay", "lat": 30, "lon": 100}
    data["vps"][1].update(route="relay", base_rtt_ms=None)
    result = simulate(ExperimentConfig.model_validate(data), False)
    groups = {g["id"]: g for g in result["baseline"]}
    assert set(groups) == {"vpn:ipv6", "relay:ipv4", "direct:ipv4"}
    assert groups["vpn:ipv6"]["endpoint"] == data["vpn"]
    assert groups["vpn:ipv6"]["wls"]["estimate"] is None


@pytest.mark.parametrize("format", ["json", "yaml", "csv"])
def test_config_roundtrip_is_lossless(format):
    c = default_config()
    assert load_config(dump_config(c, format), format) == c
    c = configured(dict(name="composite", steps=[dict(name="fixed"), dict(name="randomized")]))
    assert load_config(dump_config(c, format), format) == c


@pytest.mark.parametrize(
    "format,content",
    [
        ("csv", "id,rtt_ms\nbeijing,75\nsingapore,10\n"),
        (
            "json",
            '{"name":"full_override","simulation_only":true,"overrides":{"beijing":75,"singapore":10}}',
        ),
        (
            "yaml",
            "strategy: full_override\nsimulation_only: true\noverrides:\n  beijing: 75\n  singapore: 10\n",
        ),
    ],
)
def test_profile_formats(format, content):
    assert load_profile(content, format).overrides == {"beijing": 75, "singapore": 10}


def test_invalid_config_and_profile_errors():
    with pytest.raises(ValueError):
        load_profile("id,rtt_ms\nx,1\nx,2", "csv")
    with pytest.raises(ValueError):
        load_profile("id,rtt_ms\nx,-1", "csv")
    with pytest.raises(ValidationError):
        configured(dict(name="full_override", simulation_only=True))
    with pytest.raises(ValidationError):
        configured(dict(name="full_override"), physical_mode=False)
    with pytest.raises(ValidationError):
        configured(dict(name="original", overrides={"unknown": 2}))


def test_repeat_comparison_confidence_and_protocol_labels():
    c = default_config()
    comparison = compare(c, default_strategies(c), 2)
    assert len(comparison["rows"]) == 5
    assert comparison["rows"][0]["added_latency_ms"]["mean"] == 0
    assert comparison["rows"][3]["mode"] == "simulation_only"
    assert comparison["rows"][4]["infeasible_vps_mean"] > 0
    assert confidence_interval([1])["low"] is None
    assert confidence_interval([None])["mean"] is None
    ci = confidence_interval([0, 2, 4, 6])
    assert ci["low"] < 3 < ci["high"]


def test_scenario_suite_covers_required_dimensions():
    suite = list(scenarios())
    assert len(suite) == 16
    assert {len(c.vps) for c, m in suite} == {3, 5, 10, 20}
    assert {m["family"] for c, m in suite} == {"ipv4", "ipv6"}
    assert {m["outlier_count"] for c, m in suite} >= {0, 1, 3}
    assert len({c.propagation_km_per_ms for c, m in suite}) == 3


def test_api_import_export_validation_and_network_disabled():
    client = TestClient(app)
    assert client.get("/api/health").json()["real_network_enabled"] is False
    c = client.get("/api/default").json()
    response = client.post("/api/simulate", json=c)
    assert response.status_code == 200
    assert len(response.json()["measurements"]) == 7
    assert (
        client.post("/api/config/import", json=dict(format="yaml", content="a: [")).status_code
        == 422
    )
    assert client.post("/api/simulate", json={**c, "seed": -1}).status_code == 422
    exported = client.post(
        "/api/export", json={"config": c, "include_comparison": True, "repetitions": 2}
    )
    assert exported.status_code == 200
    with zipfile.ZipFile(io.BytesIO(exported.content)) as archive:
        assert {
            "results.csv",
            "results.json",
            "comparison.svg",
            "comparison.json",
            "config.yaml",
        } <= set(archive.namelist())
        result = json.loads(archive.read("results.json"))
        assert result["config"] == c
        assert b"<svg" in archive.read("comparison.svg")
    adapter = DisabledNetworkAdapter()
    assert not adapter.enabled
    with pytest.raises(RuntimeError, match="disabled"):
        adapter.apply({"delay_ms": 10})


def test_full_override_rejected_by_physical_mode_api():
    client = TestClient(app)
    c = default_config().model_dump()
    c["strategy"] = {"name": "full_override", "simulation_only": True}
    assert client.post("/api/simulate", json=c).status_code == 422
    c["physical_mode"] = False
    assert client.post("/api/simulate", json=c).status_code == 200


def test_raw_plugin_observations_are_not_mutated():
    raw = np.array([[10.0, 20.0], [30.0, 40.0]])
    copy = raw.copy()
    for name in ["original", "fixed", "randomized", "target_profile", "full_override"]:
        apply_strategy(
            raw,
            np.array([50.0, 10.0]),
            StrategyConfig(name=name, simulation_only=name == "full_override"),
            np.random.default_rng(4),
            ["a", "b"],
        )
        np.testing.assert_array_equal(raw, copy)


def test_target_after_fixed_detects_intermediate_infeasibility():
    c = configured(
        dict(
            name="composite", steps=[dict(name="fixed", delay_ms=100), dict(name="target_profile")]
        )
    )
    result = simulate(c, False)
    # Beijing's target 65 is feasible for original RTT 28, but not after adding 100.
    assert result["measurements"][0]["physically_infeasible"]
    assert result["measurements"][0]["observed_rtt_ms"] == 128


def test_physical_profile_preserves_arbitrary_override_targets():
    c = configured(
        dict(
            name="target_profile",
            profile_override=True,
            default_rtt_ms=80,
            overrides={"singapore": 1},
        )
    )
    result = simulate(c, False)
    singapore = result["measurements"][5]
    assert singapore["target_rtt_ms"] == 1
    assert singapore["observed_rtt_ms"] == 45
    assert singapore["physically_infeasible"]
    assert result["measurements"][0]["observed_rtt_ms"] == 80
