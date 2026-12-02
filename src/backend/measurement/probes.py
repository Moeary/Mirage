import ipaddress
import json
import os
import re
import shlex
import socket
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.adapters.geoip.catalog import CatalogGeoIPProvider
from backend.adapters.geoip.provider import MMDBGeoIPProvider

ROOT = Path(__file__).resolve().parents[2]
PRIVATE_DIR = ROOT / "experiments" / "private"


def ssh_nodes(config_path: Path | None = None) -> list[dict[str, Any]]:
    """Expose literal public-IP Host aliases only, never usernames or key material."""
    config_path = config_path or Path.home() / ".ssh" / "config"
    if not config_path.is_file():
        return []
    aliases: list[str] = []
    nodes = []
    for line in config_path.read_text(encoding="utf-8-sig").splitlines():
        parts = shlex.split(line, comments=True, posix=False)
        if len(parts) < 2:
            continue
        if parts[0].lower() == "host":
            aliases = [alias for alias in parts[1:] if re.fullmatch(r"[a-zA-Z0-9_-]+", alias)]
        elif parts[0].lower() == "match":
            aliases = []
        elif parts[0].lower() == "hostname":
            try:
                address = ipaddress.ip_address(parts[1])
            except ValueError:
                continue
            if address.is_global:
                nodes.extend(
                    {"id": f"ssh:{alias}", "name": alias, "ip": str(address), "kind": "ssh"}
                    for alias in aliases
                )
    unique = {node["id"]: node for node in nodes}
    return list(unique.values())


def inventory() -> dict[str, Any]:
    geo = CatalogGeoIPProvider(MMDBGeoIPProvider())
    nodes = [{"id": "local", "name": "本机", "ip": None, "kind": "local", "geoip": None}]
    for node in ssh_nodes():
        nodes.append({**node, "geoip": geo.lookup(node["ip"])})
    return {
        "nodes": nodes,
        "geoip": geo.status(),
        "live_shaping_enabled": False,
        "message": "Local location/egress unknown; SSH endpoint city labels are approximate. Explicit probes only.",
    }


def validate_public_ip(value: str) -> str:
    address = ipaddress.ip_address(value)
    if not address.is_global or address.is_multicast or address.is_reserved:
        raise ValueError("Probe destinations must be public unicast IPs")
    return str(address)


def resolve_target(host: str) -> list[str]:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:-]{0,252}", host):
        raise ValueError("Invalid IP or hostname")
    try:
        return [validate_public_ip(host)]
    except ValueError:
        pass
    addresses = sorted(
        {record[4][0] for record in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)}
    )
    return [validate_public_ip(address) for address in addresses][:8]


def parse_linux_ping(output: str, count: int, target: str) -> list[dict[str, Any]]:
    samples = [
        {"sequence": i + 1, "status": "NoReply", "rtt_ms": None, "rtt_upper_ms": None}
        for i in range(count)
    ]
    for line in output.splitlines():
        match = re.search(r"icmp_seq=(\d+).*?time([=<])([0-9.]+)\s*ms", line)
        if not match:
            continue
        seq, operator, text = int(match[1]), match[2], match[3]
        if not 1 <= seq <= count:
            continue
        value = float(text)
        resolution = 10 ** (-len(text.split(".")[1])) if "." in text else 1.0
        reply = re.search(r"bytes from ([0-9a-fA-F:.]+)", line)
        samples[seq - 1] = {
            "sequence": seq,
            "status": "Success",
            "rtt_ms": value,
            "rtt_upper_ms": value if operator == "<" else value + resolution,
            "resolution_ms": resolution,
            "less_than": operator == "<",
            "reply_ip": reply[1].rstrip(":") if reply else target,
        }
    return samples


def probe(node: dict[str, Any], target: str, count: int, timeout_ms: int) -> dict[str, Any]:
    target = validate_public_ip(target)
    family = "ipv6" if ipaddress.ip_address(target).version == 6 else "ipv4"
    row = {
        "observer_id": node["id"],
        "observer_name": node["name"],
        "observer_ip": node["ip"],
        "target_ip": target,
        "family": family,
        "protocol": "ICMP Echo",
        "direction": "vp_to_endpoint",
        "requested_count": count,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "samples": [],
        "local_route": None,
    }
    timeout = count * (timeout_ms / 1000 + 0.3) + 10
    try:
        if node["kind"] == "local" and os.name == "nt":
            command = [
                "pwsh",
                "-NoProfile",
                "-NonInteractive",
                "-File",
                str(Path(__file__).with_name("windows_ping.ps1")),
                "-TargetIP",
                target,
                "-Count",
                str(count),
                "-TimeoutMs",
                str(timeout_ms),
            ]
            result = subprocess.run(
                command, capture_output=True, text=True, timeout=timeout, encoding="utf-8"
            )
            if result.returncode:
                raise RuntimeError(result.stderr[-500:])
            parsed = json.loads(result.stdout.lstrip("\ufeff"))
            row.update(samples=parsed["samples"], local_route=parsed.get("local_route"))
        else:
            ping = [
                "ping",
                "-n",
                "-6" if family == "ipv6" else "-4",
                "-c",
                str(count),
                "-W",
                str(max(1, (timeout_ms + 999) // 1000)),
                "-w",
                str(int(timeout - 7)),
                "-i",
                "0.5",
                target,
            ]
            if node["kind"] == "ssh":
                alias = node["id"].removeprefix("ssh:")
                if not re.fullmatch(r"[a-zA-Z0-9_-]+", alias):
                    raise ValueError("Invalid SSH alias")
                command = [
                    "ssh",
                    "-n",
                    "-T",
                    "-o",
                    "BatchMode=yes",
                    "-o",
                    "StrictHostKeyChecking=yes",
                    "-o",
                    "ConnectTimeout=6",
                    "-o",
                    "ConnectionAttempts=1",
                    "-o",
                    "ServerAliveInterval=3",
                    "-o",
                    "ServerAliveCountMax=2",
                    alias,
                    "LC_ALL=C " + shlex.join(ping),
                ]
            else:
                command = ping
            result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
            row["samples"] = parse_linux_ping(result.stdout, count, target)
            if result.returncode not in (0, 1):
                row["error"] = result.stderr[-500:] or result.stdout[-500:]
            row["raw_output"] = result.stdout[-8000:]
        success = [s for s in row["samples"] if s.get("status") == "Success"]
        row.update(
            received=len(success),
            loss_fraction=1 - len(success) / count,
            min_rtt_ms=min((s["rtt_ms"] for s in success), default=None),
        )
    except subprocess.TimeoutExpired as exc:
        output = exc.stdout or ""
        if isinstance(output, bytes):
            output = output.decode("utf-8", errors="replace")
        row["raw_output"] = output[-8000:]
        # Linux ping prints individual replies before the summary. Preserve them on timeout.
        row["samples"] = parse_linux_ping(output, count, target)
        success = [s for s in row["samples"] if s.get("status") == "Success"]
        row.update(
            error="Probe process timed out; partial replies retained",
            received=len(success),
            loss_fraction=1 - len(success) / count,
            min_rtt_ms=min((s["rtt_ms"] for s in success), default=None),
        )
    except (OSError, RuntimeError, ValueError) as exc:
        row.update(error=str(exc)[:500], received=0, loss_fraction=1.0, min_rtt_ms=None)
    row["finished_at"] = datetime.now(timezone.utc).isoformat()
    from backend.measurement.agent import statistics

    row["statistics"] = statistics(row["samples"], count)
    return row


def collect(
    observer_ids: list[str], targets: list[str], count: int = 4, timeout_ms: int = 1500
) -> dict[str, Any]:
    if (
        not 1 <= count <= 6
        or not 100 <= timeout_ms <= 3000
        or not 1 <= len(targets) <= 3
        or not 1 <= len(observer_ids) <= 5
    ):
        raise ValueError("Use 1–5 observers, 1–3 targets, 1–6 packets and 100–3000ms timeout")
    if len(set(observer_ids)) != len(observer_ids) or len(set(targets)) != len(targets):
        raise ValueError("Observers and targets must be unique")
    available = {node["id"]: node for node in inventory()["nodes"]}
    if any(node not in available for node in observer_ids):
        raise ValueError("Observer is not an available local/SSH node")
    targets = [validate_public_ip(ip) for ip in targets]
    jobs = [(available[node], target) for node in observer_ids for target in targets]
    with ThreadPoolExecutor(max_workers=4) as executor:
        futures = [executor.submit(probe, node, target, count, timeout_ms) for node, target in jobs]
        rows = [future.result() for future in futures]
    geo = CatalogGeoIPProvider(MMDBGeoIPProvider())
    result = {
        "schema_version": 1,
        "data_source": "measured",
        "collected_at": datetime.now(timezone.utc).isoformat(),
        "observations": rows,
        "nodes": [available[node] for node in observer_ids],
        "targets": [{"ip": ip, "geoip": geo.lookup(ip)} for ip in targets],
        "authorized_targets": targets,
        "probe_rate_note": "Explicit per-session target whitelist; local 300ms/SSH 500ms spacing, bounded packet counts and timeout",
        "actual_delay_injected": False,
        "warnings": [
            "Real RTTs; later delay shaping is simulated only.",
            "GeoIP labels are approximate, not ground truth. Local egress may traverse a TUN or NAT.",
            "Non-response is not a zero RTT. Anycast/relayed endpoints need independent location verification.",
        ],
    }
    PRIVATE_DIR.mkdir(parents=True, exist_ok=True)
    temporary = PRIVATE_DIR / "latest.json.tmp"
    temporary.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(PRIVATE_DIR / "latest.json")
    return result
