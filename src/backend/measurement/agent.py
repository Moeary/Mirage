"""Optional command-line agent. Disabled endpoints never initiate network probes."""

import argparse
import ipaddress
import json
import os
import subprocess
import urllib.request
from pathlib import Path

import numpy as np
import yaml
from pydantic import Field, model_validator

from backend.measurement.probes import PRIVATE_DIR, collect, ssh_nodes, validate_public_ip
from backend.models import Location, StrictModel


class Endpoint(StrictModel):
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    observer_id: str = Field(default="local", max_length=100)
    type: str = Field(default="local_agent", pattern=r"^(local_agent|ssh_agent)$")
    enabled: bool = False
    location: Location | None = None
    targets: list[str] = Field(default_factory=list, max_length=3)

    @model_validator(mode="after")
    def validate_targets(self):
        self.targets = [validate_public_ip(ip) for ip in self.targets]
        if self.enabled and not self.targets:
            raise ValueError("Enabled endpoint requires explicit public target whitelist")
        if self.type == "local_agent" and self.observer_id != "local":
            raise ValueError("local_agent must use local observer")
        if (
            self.enabled
            and self.type == "ssh_agent"
            and self.observer_id not in {n["id"] for n in ssh_nodes()}
        ):
            raise ValueError("SSH agent alias not found in local SSH configuration")
        return self


class AgentConfig(StrictModel):
    endpoints: list[Endpoint] = Field(default_factory=list, max_length=5)
    count: int = Field(default=4, ge=1, le=6)
    timeout_ms: int = Field(default=1500, ge=100, le=3000)

    @model_validator(mode="after")
    def validate_ids(self):
        if len({e.id for e in self.endpoints}) != len(self.endpoints):
            raise ValueError("Duplicate endpoint ids")
        return self


def statistics(samples, requested_count):
    values = [
        s["rtt_ms"] for s in samples if s.get("status") == "Success" and s.get("rtt_ms") is not None
    ]
    return {
        "received": len(values),
        "loss_fraction": 1 - len(values) / requested_count,
        "min_ms": min(values) if values else None,
        "mean_ms": float(np.mean(values)) if values else None,
        "p50_ms": float(np.median(values)) if values else None,
        "p95_ms": float(np.percentile(values, 95)) if values else None,
        "jitter_ms": float(np.mean(np.abs(np.diff(values)))) if len(values) > 1 else None,
        "jitter_definition": "mean absolute difference of successive successful RTT samples",
    }


def local_interfaces():
    command = (
        [
            "pwsh",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "Get-NetIPAddress | Select-Object InterfaceAlias,AddressFamily,IPAddress | ConvertTo-Json -Compress",
        ]
        if os.name == "nt"
        else ["ip", "-json", "address", "show"]
    )
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=8, check=True, encoding="utf-8"
        )
        return {
            "status": "collected",
            "records": json.loads(result.stdout.lstrip("\ufeff")),
            "public_egress_verified": False,
        }
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return {"status": "unavailable", "error": str(exc)[:300]}


def discover_public():
    # Explicit CLI flag only. HTTPS service egress is not assumed to be ICMP egress.
    records = []
    for family, url in [("ipv4", "https://api.ipify.org"), ("ipv6", "https://api6.ipify.org")]:
        try:
            with urllib.request.urlopen(url, timeout=5) as response:
                address = str(ipaddress.ip_address(response.read(100).decode().strip()))
            records.append(
                {"family": family, "ip": address, "source": url, "icmp_egress_verified": False}
            )
        except (OSError, ValueError) as exc:
            records.append({"family": family, "status": "unavailable", "error": str(exc)[:200]})
    return records


def run_agent(config: AgentConfig, endpoint_id: str):
    endpoint = next((e for e in config.endpoints if e.id == endpoint_id), None)
    if endpoint is None:
        raise ValueError("Endpoint id is not configured")
    if not endpoint.enabled:
        from backend.simulator.engine import default_config

        return {
            "status": "disabled",
            "data_source": "synthetic",
            "actual_probes_sent": False,
            "fallback_config": default_config().model_dump(),
            "note": "Optional simulation configuration; no synthesized samples inserted into measured sessions",
        }
    result = collect([endpoint.observer_id], endpoint.targets, config.count, config.timeout_ms)
    result["agent_endpoint"] = endpoint.model_dump()
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=PRIVATE_DIR.parent / "configs/endpoints.yaml")
    parser.add_argument("--endpoint")
    parser.add_argument("--inventory", action="store_true")
    parser.add_argument("--discover-public", action="store_true")
    args = parser.parse_args()
    config = AgentConfig.model_validate(yaml.safe_load(args.config.read_text(encoding="utf-8")))
    output = (
        run_agent(config, args.endpoint)
        if args.endpoint
        else {"status": "configuration_only", "config": config.model_dump()}
    )
    if args.inventory:
        output["interfaces"] = local_interfaces()
    if args.discover_public:
        output["https_egress"] = discover_public()
    PRIVATE_DIR.mkdir(parents=True, exist_ok=True)
    (PRIVATE_DIR / "agent-report.json").write_text(
        json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(output, ensure_ascii=False, indent=2))
