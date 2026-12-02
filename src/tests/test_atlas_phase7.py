import copy
from datetime import datetime, timezone

import pytest

from backend.measurement import atlas_phase7 as p7
from backend.measurement.atlas_phase3 import START, TRAIN_IDS


def test_margin_uses_only_old_first_two_windows_and_training_sources():
    rows = []
    for window, rtt in [(0, 10), (1, 7), (2, .001)]:
        rows.append({
            "target_ip": "target", "atlas_probe_id": TRAIN_IDS[0],
            "finished_at": datetime.fromtimestamp(START + window*900, timezone.utc).isoformat(),
            "samples": [{"status": "Success", "rtt_ms": rtt}] * 3,
        })
    nontraining = copy.deepcopy(rows[0])
    nontraining["atlas_probe_id"] = 99999
    nontraining["samples"] = [{"status": "Success", "rtt_ms": 100000}] * 3
    fitted = p7.fit_margin({"observations": rows + [nontraining]}, "target")
    assert fitted["margin_ms"] == 3 and fitted["transition_count"] == 1
    rows[2]["samples"][0]["rtt_ms"] = 999999
    assert p7.fit_margin({"observations": rows}, "target") == fitted


def test_missing_margin_evidence_cannot_become_reliable_advice():
    model = {"records": [], "unknown_baseline_min_ms": None}
    d = p7.predict(model, {}, "1.1.1.1", {"margin_ms": 0, "transition_count": 0})
    assert not d["advice_evidence_available"] and d["safety_delay_ms"] == 25
    assert p7.failure_verdict([d])["status"] == "UNCERTAIN"


def test_empirical_margin_does_not_read_current_rtt_and_is_not_a_guarantee():
    model = {"records": [{"source_ip": "1.1.1.1", "country": "JP", "asn": 1,
                          "baseline_min_ms": 40, "reference_min_ms": 100}], "unknown_baseline_min_ms": 40}
    feature = {"country": "JP", "asn": 1, "geo_lookup": {"lat": 35, "lon": 139}}
    margin = {"margin_ms": 4, "transition_count": 5}
    a = p7.predict(model, feature, "1.1.1.1", margin)
    assert a == p7.predict(model, {**feature, "current_rtt_ms": .001}, "1.1.1.1", margin)
    assert a["empirical_lower_ms"] == 36 and not a["confidence_guarantee"]
    assert a["safety_delay_ms"] >= a["historical_delay_ms"]


def test_budget_failure_is_conditional_and_mean_constraint_is_checked():
    def decision(required):
        return {"advice_evidence_available": True, "required_under_empirical_bound_ms": required}
    assert p7.failure_verdict([decision(26)])["status"] == "INFEASIBLE_UNDER_EMPIRICAL_BOUND"
    assert p7.failure_verdict([decision(10), decision(0)], mean_budget=4)["status"] == "INFEASIBLE_UNDER_EMPIRICAL_BOUND"
    ready = p7.failure_verdict([decision(10), decision(0)], mean_budget=5)
    assert ready["status"] == "READY_EMPIRICAL" and not ready["confidence_guarantee"]


def test_unknown_evidence_is_uncertain_even_if_heuristic_budget_looks_impossible():
    d = {"advice_evidence_available": False, "required_under_empirical_bound_ms": 100}
    assert p7.failure_verdict([d])["status"] == "UNCERTAIN"


def test_warning_metrics_use_unrejected_counterfactual_and_keep_every_case():
    records = [
        {"accepted": False, "counterfactual_safety_covered": False},
        {"accepted": False, "counterfactual_safety_covered": True},
        {"accepted": True, "counterfactual_safety_covered": False},
        {"accepted": True, "counterfactual_safety_covered": True},
    ]
    metrics = p7.summarize_detection(records, records)
    assert metrics["whole_region_case"] == {"TP": 1, "FP": 1, "FN": 1, "TN": 1}
    assert sum(metrics["source_constraint"].values()) == 4
    assert sum(r["accepted"] and r["counterfactual_safety_covered"] for r in records)/len(records) == pytest.approx(.25)
