"""Bounded RIPEstat public GET metadata for already-observed traceroute IPs."""

import ipaddress
from concurrent.futures import ThreadPoolExecutor

import httpx

from backend.measurement.atlas import DIRECTORY, now
from backend.measurement.atlas_phase3 import read, trace_summary, write


def fetch_metadata(directory=DIRECTORY):
    traces = trace_summary(read(directory, "phase3_trace_raw.json"))
    addresses = sorted(
        {
            p["from"]
            for trace in traces
            for hop in trace["hops"]
            for p in hop["replies"]
            if p.get("from") and ipaddress.ip_address(p["from"]).is_global
        }
    )
    if len(addresses) > 64:
        raise ValueError("At most 64 already-observed public hop IPs")
    with httpx.Client(timeout=20, follow_redirects=False) as connection:

        def lookup(address):
            try:
                response = connection.get(
                    "https://stat.ripe.net/data/network-info/data.json",
                    params={"resource": address},
                )
                response.raise_for_status()
                return address, {"retrieved_at": now(), "response": response.json()}
            except httpx.HTTPError as exc:
                # Preserve missing metadata; it is not a reason to probe again.
                return address, {
                    "retrieved_at": now(),
                    "status": "unavailable",
                    "error_type": type(exc).__name__,
                }

        with ThreadPoolExecutor(max_workers=4) as pool:
            result = dict(pool.map(lookup, addresses))
    write(directory, "phase3_route_metadata.json", result)
    return result


if __name__ == "__main__":
    result = fetch_metadata()
    print(
        {
            "queried_public_hop_ips": len(result),
            "metadata_missing": sum("response" not in r for r in result.values()),
        }
    )
