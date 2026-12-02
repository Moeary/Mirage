"""Opt-in Linux-only ICMP lab; fresh namespaces/veth, no host qdisc or routes."""

import argparse
import json
import os
import shutil
import subprocess
import sys
import uuid

from backend.measurement.probes import PRIVATE_DIR, parse_linux_ping


def plan(delay_ms=30, token=None):
    if not 0 <= delay_ms <= 1000:
        raise ValueError("Use a delay between 0 and 1000ms")
    token = token or uuid.uuid4().hex[:8]
    if len(token) != 8 or any(c not in "0123456789abcdef" for c in token):
        raise ValueError("Namespace token must be eight lowercase hex characters")
    client, server, a, b = f"mirage_c_{token}", f"mirage_s_{token}", f"mc{token}", f"ms{token}"
    setup = [
        ["ip", "netns", "add", client],
        ["ip", "netns", "add", server],
        ["ip", "link", "add", a, "type", "veth", "peer", "name", b],
        ["ip", "link", "set", a, "netns", client],
        ["ip", "link", "set", b, "netns", server],
    ]
    for ns, interface, address in [(client, a, "10.203.0.1/30"), (server, b, "10.203.0.2/30")]:
        setup += [
            ["ip", "-n", ns, "link", "set", "lo", "up"],
            ["ip", "-n", ns, "address", "add", address, "dev", interface],
            ["ip", "-n", ns, "link", "set", interface, "up"],
        ]
    prefix = ["ip", "netns", "exec", server, "tc"]
    shaping = [
        prefix
        + ["qdisc", "add", "dev", b, "root", "handle", "1:", "prio", "bands", "3", "priomap"]
        + ["0"] * 16,
        prefix
        + [
            "qdisc",
            "add",
            "dev",
            b,
            "parent",
            "1:3",
            "handle",
            "30:",
            "netem",
            "delay",
            f"{delay_ms}ms",
        ],
        prefix
        + [
            "filter",
            "add",
            "dev",
            b,
            "protocol",
            "ip",
            "parent",
            "1:",
            "prio",
            "1",
            "flower",
            "ip_proto",
            "icmp",
            "type",
            "0",
            "code",
            "0",
            "classid",
            "1:3",
        ],
    ]
    # flower's documented ICMP keys are type/code; only IPv4 Echo Reply reaches netem.
    probe = [
        "ip",
        "netns",
        "exec",
        client,
        "ping",
        "-n",
        "-c",
        "4",
        "-W",
        "2",
        "-w",
        "8",
        "-i",
        "0.3",
        "10.203.0.2",
    ]
    return {
        "status": "plan_only",
        "namespaces": [client, server],
        "interfaces": [a, b],
        "setup": setup,
        "before_probe": probe,
        "shaping": shaping,
        "after_probe": probe,
        "rollback": [["ip", "netns", "delete", client], ["ip", "netns", "delete", server]],
        "host_routes_or_existing_qdisc_modified": False,
        "fresh_veth_temporarily_created_on_host": True,
        "actual_delay_injected": False,
        "note": "Fresh isolated veth only; no default route or existing qdisc changed. Echo Reply filtering leaves TCP/UDP and ICMPv6 ND/PMTUD outside the delay queue. Linux execution requires explicit --execute.",
    }


def execute(spec):
    if sys.platform != "linux" or not hasattr(os, "geteuid") or os.geteuid() != 0:
        raise RuntimeError(
            "Isolated execution requires Linux root/CAP_NET_ADMIN; plan remains available"
        )
    if any(not shutil.which(name) for name in ("ip", "tc", "ping")):
        raise RuntimeError("iproute2 and ping are required")

    def run(cmd):
        return subprocess.run(cmd, capture_output=True, text=True, timeout=15, check=True)

    existing = run(["ip", "netns", "list"]).stdout
    links = json.loads(run(["ip", "-json", "link", "show"]).stdout)
    if any(ns in existing.split() for ns in spec["namespaces"]) or any(
        r["ifname"] in spec["interfaces"] for r in links
    ):
        raise RuntimeError("Generated resource already exists; refuse to overwrite")
    created_namespaces, link_created, cleanup_errors = [], False, []
    report = {"plan": spec, "status": "failed", "actual_delay_injected": False, "errors": []}
    try:
        for command in spec["setup"]:
            run(command)
            if command[:3] == ["ip", "netns", "add"]:
                created_namespaces.append(command[3])
            if command[:3] == ["ip", "link", "add"]:
                link_created = True
        before = run(spec["before_probe"]).stdout
        for command in spec["shaping"]:
            run(command)
        report["actual_delay_injected"] = True
        after = run(spec["after_probe"]).stdout
        report.update(
            status="completed",
            data_source="measured",
            before_raw=before,
            after_raw=after,
            before=parse_linux_ping(before, 4, "10.203.0.2"),
            after=parse_linux_ping(after, 4, "10.203.0.2"),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        report["errors"].append(str(exc)[:1000])
    finally:
        # Only resources successfully created by THIS run are eligible for removal.
        for namespace in reversed(created_namespaces):
            try:
                run(["ip", "netns", "delete", namespace])
            except (OSError, subprocess.SubprocessError) as exc:
                cleanup_errors.append({"resource": namespace, "error": str(exc)[:500]})
        if link_created:
            try:
                remaining = json.loads(run(["ip", "-json", "link", "show"]).stdout)
                for row in remaining:
                    if row["ifname"] in spec["interfaces"]:
                        run(["ip", "link", "delete", row["ifname"]])
                        break  # deleting one end removes the veth pair
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                cleanup_errors.append({"resource": "new veth pair", "error": str(exc)[:500]})
        report["cleanup_errors"] = cleanup_errors
        report["cleanup_status"] = "failed" if cleanup_errors else "completed"
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--delay-ms", type=float, default=30)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    spec = plan(args.delay_ms)
    result = execute(spec) if args.execute else spec
    PRIVATE_DIR.mkdir(parents=True, exist_ok=True)
    (PRIVATE_DIR / "namespace-report.json").write_text(
        json.dumps(result, indent=2), encoding="utf-8"
    )
    print(json.dumps(result, indent=2))
