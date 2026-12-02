"""Analyze saved measurements without sending new probes or altering the network."""

import json
from pathlib import Path

from backend.measurement.analysis import analyze_session
from backend.measurement.probes import PRIVATE_DIR
from backend.models import Location


def report(path: Path = PRIVATE_DIR / "latest.json") -> dict:
    session = json.loads(path.read_text(encoding="utf-8"))
    target = Location(name="新加坡", lat=1.3521, lon=103.8198)
    results, errors = [], []
    for endpoint in session["targets"]:
        for mode, delay in [("fixed", 0), ("fixed", 30), ("target_profile", 0)]:
            try:
                data = analyze_session(session, endpoint["ip"], target, mode, delay, 200)
                results.append(data)
            except ValueError as exc:
                errors.append({"ip": endpoint["ip"], "error": str(exc)})
    output = {
        "data_source": "measured",
        "actual_delay_injected": False,
        "collected_at": session["collected_at"],
        "analyses": results,
        "errors": errors,
    }
    PRIVATE_DIR.mkdir(parents=True, exist_ok=True)
    (PRIVATE_DIR / "analysis.json").write_text(
        json.dumps(output, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8"
    )
    summary = []
    for data in results:
        before, after = data["result"]["baseline"][0], data["result"]["obfuscated"][0]
        summary.append(
            {
                "ip": data["target_geoip"]["ip"],
                "city": data["target_geoip"]["city"],
                "policy": data["config"]["strategy"]["name"],
                "delay_setting_ms": data["config"]["strategy"]["delay_ms"],
                "measurements": [
                    {
                        k: m[k]
                        for k in (
                            "id",
                            "original_rtt_ms",
                            "observed_rtt_ms",
                            "added_latency_ms",
                            "physically_infeasible",
                        )
                    }
                    for m in data["result"]["measurements"]
                ],
                "area_before_km2": before["cbg"]["area_estimate_km2"],
                "area_after_km2": after["cbg"]["area_estimate_km2"],
                "target_regions": data["target_regions"],
                "wls_status": after["wls"]["status"],
            }
        )
    (PRIVATE_DIR / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return {"summary": summary, "errors": errors}


if __name__ == "__main__":
    print(json.dumps(report(), ensure_ascii=False, indent=2))
