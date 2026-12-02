import io
import json
import subprocess
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend.adapters.geoip import provider
from backend.api.app import app
from backend.measurement import analysis, probes
from backend.models import ExperimentConfig, Location, StrategyConfig
from backend.simulator.engine import compare, default_config, simulate


def measured_config():
    payload = default_config().model_dump()
    payload.update(data_source="measured", position_basis="geoip_reference", samples=99)
    payload["vps"] = payload["vps"][:3]
    for vp, samples in zip(payload["vps"], [[40.1, 55.2], [25.0], [20.2, 21.3, 20.4]], strict=True):
        vp.update(measured_samples_ms=samples, jitter_ms=999, noise_ms=999)
    return ExperimentConfig.model_validate(payload)


def test_measured_ragged_rows_preserved_without_noise_or_fabrication():
    config = measured_config()
    config.strategy = StrategyConfig(name="fixed", delay_ms=30, delay_budget_ms=8)
    result = simulate(config)
    assert result["data_source"] == "measured"
    for vp, row in zip(config.vps, result["measurements"], strict=True):
        assert row["original_samples_ms"] == vp.measured_samples_ms
        assert row["observed_samples_ms"] == pytest.approx([r + 8 for r in vp.measured_samples_ms])
        assert row["original_rtt_ms"] == min(vp.measured_samples_ms)
    json.dumps(result, allow_nan=False)
    for statistic in ("median", "mean"):
        config.measurement_statistic = statistic
        json.dumps(simulate(config), allow_nan=False)


def test_measured_override_and_composite_budget():
    config = measured_config()
    config.physical_mode = False
    config.strategy = StrategyConfig(name="full_override", simulation_only=True)
    assert [len(m["observed_samples_ms"]) for m in simulate(config)["measurements"]] == [2, 1, 3]
    config.physical_mode = True
    config.strategy = StrategyConfig(
        name="composite", delay_budget_ms=10, steps=[StrategyConfig(name="fixed", delay_ms=8)] * 2
    )
    assert simulate(config)["metrics"]["mean_added_latency_ms"] == pytest.approx(10)


def test_target_budget_and_lower_rtt_remain_unattainable():
    config = measured_config()
    config.strategy = StrategyConfig(
        name="target_profile",
        profile_override=True,
        overrides={config.vps[0].id: 1},
        default_rtt_ms=100,
        delay_budget_ms=10,
    )
    result = simulate(config)
    assert all(row["physically_infeasible"] for row in result["measurements"])
    assert result["measurements"][0]["observed_rtt_ms"] == 40.1
    assert result["measurements"][1]["observed_rtt_ms"] == 35
    assert "budget" in result["measurements"][1]["reason"]


def test_measured_compare_and_export_do_not_claim_synthetic():
    config = measured_config()
    data = compare(config, [StrategyConfig(name="original")], 2)
    assert data["data_source"] == "measured"
    assert data["rows"][0]["added_latency_ms"]["mean"] == 0
    response = TestClient(app).post(
        "/api/export", json={"config": config.model_dump(), "include_comparison": False}
    )
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert "MEASURED RTT" in archive.read("README.txt").decode()
        assert json.loads(archive.read("config.json"))["vps"][0]["measured_samples_ms"] == [
            40.1,
            55.2,
        ]


def test_measured_and_synthetic_cannot_be_mixed():
    payload = default_config().model_dump()
    payload["data_source"] = "measured"
    with pytest.raises(ValidationError, match="actual RTT"):
        ExperimentConfig.model_validate(payload)
    payload["data_source"] = "synthetic"
    payload["vps"][0]["measured_samples_ms"] = [10]
    with pytest.raises(ValidationError, match="Actual measured"):
        ExperimentConfig.model_validate(payload)


@pytest.mark.parametrize(
    "ip", ["127.0.0.1", "192.168.1.1", "198.18.0.1", "::1", "ff02::1", "224.0.0.1", "0.0.0.0"]
)
def test_private_multicast_probe_targets_rejected(ip):
    with pytest.raises(ValueError):
        probes.validate_public_ip(ip)


def test_shell_input_rejected_before_dns_or_ping():
    with patch.object(probes.socket, "getaddrinfo") as dns:
        for host in ["8.8.8.8; whoami", "$(whoami)", "--help", "https://example.org"]:
            with pytest.raises((ValueError, OSError)):
                probes.resolve_target(host)
        with pytest.raises(ValueError):
            probes.probe(
                {"id": "local", "name": "local", "kind": "local", "ip": None}, "--help", 1, 100
            )
        dns.assert_not_called()


def test_ping_parser_preserves_loss_precision_and_reply_address():
    output = """64 bytes from 8.8.8.8: icmp_seq=1 ttl=50 time=12.34 ms
64 bytes from 8.8.8.8: icmp_seq=3 ttl=50 time<1 ms
From 8.8.8.8 icmp_seq=2 Destination Host Unreachable
64 bytes from 1.1.1.1: icmp_seq=4 ttl=50 time=0.9 ms"""
    values = probes.parse_linux_ping(output, 4, "8.8.8.8")
    assert values[0]["rtt_upper_ms"] == pytest.approx(12.35)
    assert values[1]["status"] == "NoReply"
    assert values[1]["rtt_ms"] is None
    assert values[2]["rtt_upper_ms"] == 1
    assert values[3]["reply_ip"] == "1.1.1.1"


def test_ssh_only_public_literal_aliases_and_no_users_or_keys():
    config = Path("fixture-config")
    text = "Host lab\n HostName 8.8.8.8\n User hidden\n IdentityFile secret\nHost router\n HostName 192.168.1.1\nHost *.x\n HostName 1.1.1.1\nMatch all\n HostName 9.9.9.9\n"
    with (
        patch.object(Path, "is_file", return_value=True),
        patch.object(Path, "read_text", return_value=text),
    ):
        nodes = probes.ssh_nodes(config)
    assert nodes == [{"id": "ssh:lab", "name": "lab", "ip": "8.8.8.8", "kind": "ssh"}]


def test_process_timeout_keeps_partial_replies_and_bounded_ssh_options():
    def timed_out(command, **kwargs):
        assert command[:3] == ["ssh", "-n", "-T"]
        assert "StrictHostKeyChecking=yes" in command
        assert "-w" in command[-1]
        assert "ServerAliveCountMax=2" in command
        raise subprocess.TimeoutExpired(
            command,
            kwargs["timeout"],
            output=b"64 bytes from 8.8.8.8: icmp_seq=1 ttl=50 time=10.2 ms",
        )

    with patch.object(probes.subprocess, "run", side_effect=timed_out):
        row = probes.probe(
            {"id": "ssh:lab", "name": "lab", "ip": "1.1.1.1", "kind": "ssh"}, "8.8.8.8", 4, 1000
        )
    assert row["received"] == 1
    assert row["loss_fraction"] == 0.75
    assert row["min_rtt_ms"] == 10.2


def test_missing_geoip_and_nonpublic_do_not_fabricate_city(monkeypatch):
    monkeypatch.setattr(provider, "database_path", lambda: None)
    geo = provider.MMDBGeoIPProvider()
    assert geo.status()["available"] is False
    assert geo.lookup("8.8.8.8")["status"] == "database_unavailable"
    assert geo.lookup("192.168.1.1")["status"] == "non_public"
    assert geo.lookup("2001:4860:4860::8888")["lat"] is None


class FakeGeo:
    def lookup(self, ip):
        return {
            "ip": ip,
            "status": "found",
            "city": "Test label",
            "lat": 30,
            "lon": 120,
            "ground_truth": False,
        }


def test_analysis_excludes_unlocated_lost_and_wrong_reply_nodes(monkeypatch):
    monkeypatch.setattr(analysis, "MMDBGeoIPProvider", FakeGeo)
    base = {
        "target_ip": "8.8.8.8",
        "observer_name": "VP",
        "family": "ipv4",
        "observer_ip": None,
        "loss_fraction": 0,
    }
    sample = {"status": "Success", "rtt_upper_ms": 10.21, "reply_ip": "8.8.8.8"}
    session = {
        "observations": [
            {**base, "observer_id": "local", "samples": [sample]},
            {**base, "observer_id": "ssh:good", "observer_ip": "1.1.1.1", "samples": [sample]},
            {**base, "observer_id": "ssh:lost", "samples": []},
            {**base, "observer_id": "ssh:wrong", "samples": [{**sample, "reply_ip": "9.9.9.9"}]},
        ]
    }
    result = analysis.analyze_session(session, "8.8.8.8", Location(name="SG", lat=1.35, lon=103.8))
    assert len(result["config"]["vps"]) == 1
    assert len(result["excluded"]) == 3
    assert result["config"]["vps"][0]["measured_samples_ms"] == [10.21]
    assert result["actual_delay_injected"] is False
    assert result["result"]["obfuscated"][0]["wls"]["estimate"] is None
    with_local = analysis.analyze_session(
        session,
        "8.8.8.8",
        Location(name="SG", lat=1.35, lon=103.8),
        local_location=Location(name="manual", lat=39, lon=116),
    )
    assert len(with_local["config"]["vps"]) == 2


def test_source_plan_does_not_change_database_or_reduce_rtt(monkeypatch):
    monkeypatch.setattr(analysis, "MMDBGeoIPProvider", FakeGeo)
    same = Location(name="same", lat=30, lon=120)
    result = analysis.plan_source("8.8.8.8", 100, same, 10)
    assert result["reason"] == "target_below_original"
    assert result["achieved_rtt_ms"] == 100
    assert result["label_changes_geoip"] is False
    result = analysis.plan_source("8.8.8.8", 1, Location(name="far", lat=-40, lon=-60), 5)
    assert result["reason"] == "budget_exceeded"
    assert result["added_delay_ms"] == 5


def test_api_readonly_does_not_probe_and_validates_requests(monkeypatch):
    from backend.api import lab

    client = TestClient(app)
    monkeypatch.setattr(lab, "inventory", lambda: {"nodes": [], "geoip": {"available": False}})
    monkeypatch.setattr(lab, "PRIVATE_DIR", Path("nonexistent-fixture-directory"))
    with patch.object(lab, "collect") as collect:
        assert client.get("/api/lab/inventory").status_code == 200
        assert client.get("/api/lab/latest").json()["observations"] == []
        assert (
            client.post(
                "/api/lab/probe",
                json={"observers": ["local"], "targets": ["8.8.8.8"], "count": 500},
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/lab/source-plan",
                json={
                    "source_ip": "8.8.8.8",
                    "baseline_ms": -1,
                    "target": {"name": "x", "lat": 0, "lon": 0},
                },
            ).status_code
            == 422
        )
        collect.assert_not_called()
