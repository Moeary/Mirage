import json
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from backend.api.app import app
from backend.measurement import analysis, atlas


def bundle():
    return {
        "measurement": {"id": 123, "type": "ping", "af": 4, "target_ip": "8.8.8.8"},
        "results": [
            {
                "msm_id": 123,
                "prb_id": 7,
                "type": "ping",
                "af": 4,
                "proto": "ICMP",
                "dst_addr": "8.8.8.8",
                "from": "9.9.9.9",
                "sent": 3,
                "timestamp": 1700000000,
                "result": [{"rtt": 10.25}, {"x": "*"}, {"rtt": -1}],
            }
        ],
        "probes": {
            "7": {
                "id": 7,
                "country_code": "SG",
                "geometry": {"coordinates": [103.8, 1.3]},
                "asn_v4": 64512,
            }
        },
    }


def test_atlas_packet_loss_precision_direction_and_unverified_coordinates():
    data = atlas.normalize([bundle()])
    row = data["observations"][0]
    assert (
        row["received"] == 1
        and row["requested_count"] == 3
        and row["loss_fraction"] == pytest.approx(2 / 3)
    )
    assert row["direction"] == "vp_to_endpoint"
    assert row["samples"][0]["rtt_ms"] == 10.25 and row["samples"][0]["rtt_upper_ms"] is None
    assert data["observer_locations"]["atlas_7"]["source"] == "estimated"
    assert not data["observer_locations"]["atlas_7"]["verified"]


def test_atlas_mismatched_family_target_and_bad_coordinates_are_not_invented():
    raw = bundle()
    raw["results"][0]["af"] = 6
    assert not atlas.normalize([raw])["observations"]
    raw = bundle()
    raw["probes"]["7"]["geometry"] = {"coordinates": [181, 100]}
    data = atlas.normalize([raw])
    assert not data["observer_locations"] and len(data["observations"]) == 1
    raw = bundle()
    raw["results"][0]["result"] = [{"rtt": 12, "src_Addr": "1.1.1.1"}]
    assert atlas.normalize([raw])["observations"][0]["received"] == 0


def test_atlas_reported_rtt_flows_into_existing_engine_without_fake_truth(monkeypatch):
    from tests.test_measurement import FakeGeo

    monkeypatch.setattr(analysis, "MMDBGeoIPProvider", FakeGeo)
    with patch.object(atlas, "save"):
        result = atlas.evaluate(atlas.normalize([bundle()]))
    assert not result["errors"] and len(result["runs"]) == 4
    for run in result["runs"]:
        assert run["config"]["data_source"] == "measured"
        assert run["config"]["vps"][0]["measured_samples_ms"] == [10.25]
        assert run["config"]["vps"][0]["probe_type"] == "atlas_probe"
        assert run["result"]["obfuscated"][0]["wls"]["endpoint_error_km"] is None
        assert run["result"]["metrics"]["mean_added_latency_ms"] <= 50


def test_atlas_create_without_key_and_invalid_import_never_schedule_probes(monkeypatch):
    monkeypatch.setattr(atlas, "api_key", lambda: None)
    with patch.object(atlas, "client") as connection:
        with pytest.raises(ValueError, match="requires"):
            atlas.create({})
        connection.assert_not_called()
    client = TestClient(app)
    assert client.post("/api/atlas/import", json={"measurement_ids": [0]}).status_code == 422
    assert (
        client.post("/api/atlas/import", json={"measurement_ids": [1, 2, 3, 4]}).status_code == 422
    )


def test_atlas_submission_recomputes_packet_limit_and_blocks_duplicate(monkeypatch):
    monkeypatch.setattr(atlas, "api_key", lambda: "fixture")
    directory = MagicMock()
    monkeypatch.setattr(atlas, "DIRECTORY", directory)
    plan = {
        "echo_requests": 1,
        "payload": {
            "is_oneoff": True,
            "definitions": [{"target": "8.8.8.8", "type": "ping", "af": 4, "packets": 4}],
            "probes": [
                {"type": "probes", "value": ",".join(map(str, range(1, 27))), "requested": 26}
            ],
        },
    }
    with patch.object(atlas, "client") as connection:
        with pytest.raises(ValueError, match="100 Echo"):
            atlas.create(plan)
        plan["payload"]["probes"] = [{"type": "probes", "value": "7", "requested": 1}]
        directory.__truediv__.return_value.read_text.return_value = json.dumps(
            {"status": "submission_unknown", "plan": plan}
        )
        with pytest.raises(ValueError, match="already submitted"):
            atlas.create(plan)
        connection.assert_not_called()


def test_atlas_whole_probe_failure_retains_loss_record():
    raw = bundle()
    raw["measurement"]["packets"] = 3
    raw["results"][0].pop("sent")
    raw["results"][0]["result"] = []
    raw["results"][0]["error"] = "network unreachable"
    row = atlas.normalize([raw])["observations"][0]
    assert row["requested_count"] == 3 and row["received"] == 0
    assert row["loss_fraction"] == 1 and row["error"] == "network unreachable"
