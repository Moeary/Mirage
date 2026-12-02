import copy

import pytest

from backend.measurement import atlas_phase6 as p6
from backend.models import VantagePoint


def model():
    return {
        "records": [
            {"source_ip": "1.1.1.1", "country": "JP", "asn": 1, "baseline_min_ms": 10, "reference_min_ms": 80},
            {"source_ip": "2.2.2.2", "country": "SG", "asn": 2, "baseline_min_ms": 100, "reference_min_ms": 30},
        ],
        "unknown_baseline_min_ms": 10,
    }


def test_positive_table_respects_one_sided_cap_and_keeps_high_latency():
    assert p6.predict_delay(model(), "HistoryTablePositive", "1.1.1.1", {})["delay_ms"] == 25
    assert p6.predict_delay(model(), "HistoryTablePositive", "2.2.2.2", {})["delay_ms"] == 0
    assert p6.predict_delay(model(), "HistoryTablePositive", "3.3.3.3", {})["fallback"] == "unknown_profile_fixed25"


def test_predictions_ignore_current_rtt_and_atlas_policy_substitution():
    features = {"country": "JP", "asn": 1, "geo_lookup": {"lat": 35, "lon": 139}}
    altered = {**features, "current_rtt_ms": 0, "samples": [0], "atlas_country": "SG", "atlas_geometry": {"lat": 0, "lon": 0}}
    for strategy in p6.STRATEGIES:
        assert p6.predict_delay(model(), strategy, "1.1.1.1", features) == p6.predict_delay(model(), strategy, "1.1.1.1", altered)
    unknown_db = p6.predict_delay(model(), "HistoryPointFloor", "1.1.1.1", {"atlas_geometry": {"lat": 35, "lon": 139}})
    assert unknown_db["fallback"] == "missing_dbip_coordinates_or_history_fixed25"


def test_country_network_fallback_and_missing_history_are_explicit():
    rows, bucket = p6.history_bucket(model(), "3.3.3.3", {"country": "JP", "asn": 1})
    assert bucket == "country_asn" and len(rows) == 1
    assert p6.history_bucket(model(), "3.3.3.3", {"country": "JP", "asn": 7})[1] == "country"
    assert p6.history_bucket(model(), "3.3.3.3", {"country": "KR", "asn": 7})[1] == "unknown"
    decision = p6.predict_delay({"records": [], "unknown_baseline_min_ms": None}, "HistoryRegion500Floor", "3.3.3.3", {"geo_lookup": {"lat": 35, "lon": 139}})
    assert decision["delay_ms"] == 25 and decision["baseline_estimate_ms"] is None


def record(ip, probe, target, rtt):
    return {
        "target": target, "probe": probe, "sent": 3, "received": 3, "valid_received": 3,
        "actual_observed_source_ip": ip, "timestamp": "2026-10-10T14:15:00+00:00",
        "row": {
            "observer_id": f"atlas_{probe}", "family": "ipv4", "direction": "vp_to_endpoint",
            "finished_at": "2026-10-10T14:15:00+00:00",
            "samples": [{"status": "Success", "rtt_ms": rtt}] * 3,
        },
    }


def test_source_omission_removes_both_own_baseline_and_reference():
    pairs = [(record("1.1.1.1", 1, "target", 1), record("1.1.1.1", 1, p6.REFERENCE_IP, 2)),
             (record("2.2.2.2", 2, "target", 30), record("2.2.2.2", 2, p6.REFERENCE_IP, 40))]
    fitted = p6.fit_history(pairs, {}, exclude_ip="1.1.1.1")
    assert fitted["unknown_baseline_min_ms"] == 30
    assert [r["source_ip"] for r in fitted["records"]] == ["2.2.2.2"]
    changed = copy.deepcopy(pairs)
    for row in changed[0]:
        row["row"]["samples"][0]["rtt_ms"] = 99999
    assert p6.fit_history(changed, {}, exclude_ip="1.1.1.1") == fitted


def test_pairs_preserve_missing_partial_batches_and_time_gap():
    real, reference = record("1.1.1.1", 1, "target", 10), record("1.1.1.1", 1, p6.REFERENCE_IP, 40)
    assert len(p6.eligible_pairs([real, reference], "target")[0]) == 1
    partial = copy.deepcopy(real)
    partial["sent"] = 2
    assert not p6.eligible_pairs([partial, reference], "target")[0]
    delayed = copy.deepcopy(reference)
    delayed["row"]["finished_at"] = "2026-10-10T14:16:01+00:00"
    assert p6.eligible_pairs([real, delayed], "target")[1][0]["reason"] == "time_gap_exceeded"
    missing = {"probe": 1, "target": p6.REFERENCE_IP}
    assert p6.eligible_pairs([real, missing], "target")[1][0]["reason"] == "missing_batch"


def test_analytic_disk_coverage_distinguishes_point_from_whole_region():
    vp = VantagePoint(id="a", name="a", lat=p6.TARGET.lat, lon=p6.TARGET.lon)
    partial = p6.coverage([vp], [4.9], 500)
    assert partial["point_covered"] and not partial["whole_disk_covered"]
    assert partial["required_added_ms_diagnostic"]["a"] == pytest.approx(.1)
    assert p6.coverage([vp], [5], 500)["whole_disk_covered"]
    assert p6.floor_ms(p6.TARGET.lat, p6.TARGET.lon, 500) == pytest.approx(5)
