import copy
from datetime import datetime, timezone

import numpy as np
import pytest

from backend.geolocation.calibration import fit_lower_envelope
from backend.measurement import atlas_phase4 as p4
from backend.measurement import atlas_phase4_public as public
from backend.measurement.atlas_phase3 import START, TRAIN_IDS
from backend.models import CalibrationSample, VantagePoint


def test_reference_lp_preserves_measured_truth_guard_and_physical_floor():
    fitted = fit_lower_envelope([100, 200, 300], [5, 6, 7])
    assert fitted["slope_ms_per_km"] >= 0.01
    assert all(
        fitted["slope_ms_per_km"] * d + fitted["intercept_ms"] <= r + 1e-7
        for d, r in zip([100, 200, 300], [5, 6, 7])
    )
    with pytest.raises(ValueError):
        CalibrationSample(
            distance_km=100, rtt_ms=5, data_source="measured", evidence="Atlas reported only"
        )
    for distances, rtts in [
        ([1, 2, 3], [np.nan, 2, 3]),
        ([1, 2], [2]),
        ([100, 200, 300], [0.1, 0.2, 0.3]),
    ]:
        with pytest.raises(ValueError):
            fit_lower_envelope(distances, rtts)


def test_ablation_uses_exact_dominant_area_and_separates_removal_from_delay():
    vps = [
        VantagePoint(id="a", name="a", lat=0, lon=0),
        VantagePoint(id="b", name="b", lat=0, lon=0),
    ]
    baseline = p4.area(vps, [1, 100])
    delayed = p4.area(vps, [6, 100])
    removed = p4.area(vps[1:], [100])
    assert baseline["comparison_interval_km2"][0] == baseline["comparison_interval_km2"][1]
    assert p4.gain(baseline, delayed)["positive_beyond_numeric_error"]
    assert p4.gain(baseline, removed)["estimate_km2"] > p4.gain(baseline, delayed)["estimate_km2"]


def history():
    observations = []
    for i, probe in enumerate(TRAIN_IDS):
        for window in range(3):
            observations.append(
                {
                    "target_ip": "198.51.100.11",
                    "atlas_probe_id": probe,
                    "observer_id": f"atlas_{probe}",
                    "observer_ip": f"1.1.1.{i + 1}",
                    "atlas_probe_metadata": {
                        "id": probe,
                        "geometry": {"coordinates": [i * 30, i * 5]},
                    },
                    "samples": [{"status": "Success", "rtt_ms": 10 + i * 20}] * 3,
                    "finished_at": datetime.fromtimestamp(
                        START + window * 900, timezone.utc
                    ).isoformat(),
                }
            )
    return {"observations": observations}


def test_simple_fit_and_feature_fit_ignore_current_and_holdout_samples(monkeypatch):
    # A deterministic surrogate speeds up the isolation check; geometry tested separately.
    def surrogate(vps, rtts):
        result = float(np.min(rtts)) if len(vps) else 9999
        return {"comparison_area_km2": result, "comparison_interval_km2": [result, result]}

    monkeypatch.setattr(p4, "area", surrogate)
    historical = {"delays_ms": {f"atlas_{p}": 10 for p in TRAIN_IDS}}
    session = history()
    fitted = p4.fit_simple(session, "198.51.100.11", historical)
    modified = copy.deepcopy(session)
    for row in modified["observations"]:
        if row["finished_at"] == datetime.fromtimestamp(START + 1800, timezone.utc).isoformat():
            row["samples"] = [{"status": "Success", "rtt_ms": 999}] * 3
    row = copy.deepcopy(modified["observations"][0])
    row["atlas_probe_id"], row["observer_id"] = 6373, "atlas_6373"
    modified["observations"].append(row)
    assert p4.fit_simple(modified, "198.51.100.11", historical) == fitted
    features = {"by_ip": {}}
    # No reference batches means missing reference remains None, never synthetic.
    model = p4.fit_features(session, "198.51.100.11", historical, features)
    assert all(r["reference_delay"] is None for r in model["records"])
    assert model["reference_global"] == 25
    assert p4.fit_features(modified, "198.51.100.11", historical, features) == model


def test_hierarchical_prediction_shrinks_by_unique_sources_and_records_evidence():
    model = {
        "records": [
            {
                "ip": "1.1.1.1",
                "country": "JP",
                "asn": 1,
                "historical_delay": 25,
                "reference_delay": 20,
            },
            {
                "ip": "2.2.2.2",
                "country": "SG",
                "asn": 2,
                "historical_delay": 0,
                "reference_delay": 0,
            },
        ],
        "historical_global": 12.5,
        "reference_global": 10,
    }
    feature = {"country": "JP", "asn": 3, "geo_status": "found"}
    geo = p4.predict(model, "GeoBucket", feature)
    assert geo["delay_ms"] == 18.75 and geo["source_count"] == 1
    asn = p4.predict(model, "ASNHierarchical", {**feature, "asn": 1})
    assert asn["evidence_level"] == "asn" and 18.75 < asn["delay_ms"] < 25
    assert p4.predict(model, "ReferencePrior", {})["delay_ms"] == 10
    assert p4.categorize(model, "9.9.9.9", feature)["primary"] == "Same country, different ASN"
    assert p4.categorize(model, "9.9.9.9", {})["unknown_asn"]


def test_fresh_selection_has_no_rtt_dependency_and_avoids_old_asn():
    countries = ("SG", "JP", "US", "AU", "KR", "IN")
    candidates = {
        country: [
            {
                "id": 20000 + i,
                "country_code": country,
                "asn_v4": 100 + i,
                "address_v4": "1.1.1.1",
                "is_public": True,
                "status": {"id": 1},
                "geometry": {"coordinates": [0, 0]},
            }
        ]
        for i, country in enumerate(countries)
    }
    chosen = public.select_fresh(candidates, [])
    assert len(chosen) == 6
    with pytest.raises(ValueError):
        public.select_fresh(candidates, [{"country_code": "SG", "asn_v4": 100}])


def test_reference_subset_rejects_self_missing_family_duplicate_and_out_of_window():
    anchor = {
        "id": 10,
        "probe": {"id": 3},
        "ip_v4": "8.8.8.8",
        "country": "JP",
        "as_v4": 2,
        "geometry": {"coordinates": [10, 10]},
    }
    probe = {"id": 1, "geometry": {"coordinates": [0, 0]}, "country_code": "SG", "asn_v4": 1}
    row = {
        "prb_id": 1,
        "af": 4,
        "dst_addr": "8.8.8.8",
        "proto": "ICMP",
        "timestamp": public.PUBLIC_START,
        "result": [{"rtt": 30}, {"rtt": 31}, {"rtt": 32}],
        "sent": 3,
        "dup": 0,
    }
    payload = {
        "source_probes": {"1": probe},
        "bundles": [{"anchor": anchor, "measurement": {"id": 20}, "results": [row]}],
    }
    assert len(public.reference_rows(payload)) == 1
    for key, value in (
        ("af", 6),
        ("dup", 1),
        ("timestamp", public.PUBLIC_START - 1),
        ("proto", "TCP"),
    ):
        bad = copy.deepcopy(payload)
        bad["bundles"][0]["results"][0][key] = value
        assert public.reference_rows(bad) == []
