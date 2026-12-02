import copy
from datetime import datetime, timezone

import numpy as np
import pytest

from backend.measurement import atlas_phase3 as phase3


def _sample_target_ip():
    return next(ip for ip, name in phase3.LABELS.items() if name == "andnode")


def observation(ip=None, probe=6477, window=0, rtts=(10, 11, 12, 13, 14)):
    ip = ip or _sample_target_ip()
    return {
        "target_ip": ip,
        "observer_id": f"atlas_{probe}",
        "observer_ip": f"1.1.1.{phase3.PROBE_IDS.index(probe) + 1}",
        "atlas_probe_id": probe,
        "atlas_probe_metadata": {"id": probe, "geometry": {"coordinates": [103.8, 1.3]}},
        "family": "ipv4",
        "direction": "vp_to_endpoint",
        "samples": [{"status": "Success", "rtt_ms": r} for r in rtts],
        "finished_at": datetime.fromtimestamp(
            phase3.START + window * 900, timezone.utc
        ).isoformat(),
    }


def test_pairs_preserve_time_direction_family_and_missingness():
    raw = observation()
    ref = observation(phase3.REFERENCE_IP, rtts=(8, 9, 10, 11, 12))
    paired = phase3.pair(raw, ref)
    assert paired["point_target_below_original"]
    assert not paired["observed_range_target_below_original"]
    ref["samples"] = [{"status": "Success", "rtt_ms": r} for r in (5, 6, 7)]
    assert phase3.pair(raw, ref)["observed_range_target_below_original"]
    assert phase3.pair(raw, None)["status"] == "missing_reference"
    assert phase3.pair(raw, observation(window=1))["status"] == "time_gap_exceeded"
    ref["direction"] = "endpoint_to_vp"
    assert phase3.pair(raw, ref)["status"] == "incompatible_pair"
    ref["direction"], ref["family"] = "vp_to_endpoint", "ipv6"
    assert phase3.pair(raw, ref)["status"] == "incompatible_pair"
    ref["family"], ref["samples"] = "ipv4", ref["samples"][:2]
    assert phase3.pair(raw, ref)["status"] == "insufficient_replies"


def test_duplicate_cohort_is_rejected_and_all_windows_remain_distinct():
    first = observation()
    session = {
        "observations": [first, copy.deepcopy(first), observation(window=1), observation(window=2)]
    }
    unique, rejected = phase3.cohorts(session)
    assert len(unique) == 2 and len(rejected) == 1
    assert (first["target_ip"], 0, 6477) not in unique
    assert phase3.window_index(observation(window=3)) is None


def test_frozen_policy_cannot_see_holdout_source_or_current_window(monkeypatch):
    seen = []

    def optimizer(raw, vps, targets, config, speed):
        seen.append(([v.id for v in vps], raw.copy()))
        return raw, {"per_vp_delay_ms": {v.id: 40.0 for v in vps}}

    monkeypatch.setattr(phase3, "optimize", optimizer)
    train = [observation(probe=p, window=w) for p in phase3.TRAIN_IDS for w in (0, 1)]
    heldout = [
        observation(probe=p, window=w, rtts=(999,) * 5)
        for p in phase3.HOLDOUT_IDS
        for w in range(3)
    ]
    current = [observation(probe=p, window=2, rtts=(888,) * 5) for p in phase3.TRAIN_IDS]
    session = {"observations": train + heldout + current}
    policy = phase3.freeze(session, "2026-10-10T12:25:00+00:00")
    baseline = phase3.freeze({"observations": train}, "2026-10-10T12:25:00+00:00")
    assert policy == baseline
    for ids, samples in seen:
        assert not set(ids).intersection(f"atlas_{p}" for p in phase3.HOLDOUT_IDS)
        assert np.max(samples) == 14
    assert all(d <= 25 for p in policy["policies"].values() for d in p["delays_ms"].values())
    assert policy["unknown_source_fallback_ms"] == 25


def test_all_comparisons_keep_same_raw_packets_and_enforce_budget():
    rows = [
        observation(probe=p, rtts=(10 + i, 11 + i, 12 + i)) for i, p in enumerate(phase3.PROBE_IDS)
    ]
    rows[-1]["samples"].append({"status": "Success", "rtt_ms": 20})
    vps = phase3.vps_for(rows)
    raw = phase3.matrix(vps)
    original = raw.copy()
    policy = {"source_ip_delays_ms": {v.observer_ip: 15 for v in vps[:5]}, "unknown_delay_ms": 25}
    strategies, _ = phase3.strategy_samples(raw, vps, {v.id: 1000 for v in vps}, policy)
    np.testing.assert_array_equal(raw, original)
    for name, observed in strategies.items():
        added = observed - raw
        assert np.nanmin(added) >= -1e-7, name
        assert np.nanmax(added) <= 50 + 1e-7, name
        assert np.nanmean(added) <= 25 + 1e-7, name
        assert np.isnan(observed).tolist() == np.isnan(raw).tolist()
    assert np.nanmean(strategies["FixedMatchedOracle"] - raw) == pytest.approx(
        np.nanmean(strategies["OracleAdaptive"] - raw)
    )
    assert np.nanmean(strategies["FixedMatchedDeployable"] - raw) == pytest.approx(
        np.nanmean(strategies["DeployableHistorical"] - raw)
    )


def test_runtime_lookup_needs_only_frozen_source_ip_and_falls_back_for_changed_ip():
    policy = {"source_ip_delays_ms": {"1.1.1.1": 8.0}, "unknown_delay_ms": 25.0}
    assert phase3.delay_for_source(policy, "1.1.1.1") == 8
    assert phase3.delay_for_source(policy, "9.9.9.9") == 25
    assert phase3.delay_for_source(policy, None) == 25


def test_configured_packet_shortfall_is_not_fabricated_as_loss():
    from backend.measurement.atlas import normalize
    from tests.test_atlas import bundle

    raw = bundle()
    raw["measurement"]["packets"] = 5
    session = normalize([raw])
    row = session["observations"][0]
    assert row["requested_count"] == 3 and len(row["samples"]) == 3
    quality = phase3.quality_rows([raw], session)[0]
    assert quality["configured_minus_reported_sent"] == 2
    assert quality["loss_fraction"] == pytest.approx(2 / 3)


def test_trace_destination_does_not_turn_ttl255_into_path_length():
    rows = phase3.trace_summary(
        [
            {
                "measurement": {"id": 1, "target_ip": "8.8.8.8"},
                "results": [
                    {
                        "prb_id": 6477,
                        "timestamp": phase3.START,
                        "result": [
                            {"hop": 2, "result": [{"x": "*"}]},
                            {"hop": 255, "result": [{"from": "8.8.8.8", "rtt": 10}]},
                        ],
                    }
                ],
            }
        ]
    )
    assert rows[0]["destination_seen"]
    assert rows[0]["hops"][-1]["hop"] == 255
