"""Replay the existing private ICMP matrix; never send network probes."""

import json

from backend.measurement.analysis import analyze_session
from backend.measurement.probes import PRIVATE_DIR
from backend.models import Location


def report():
    session = json.loads((PRIVATE_DIR / "latest.json").read_text(encoding="utf-8"))
    target = Location(name="Singapore model reference", lat=1.3521, lon=103.8198, source="manual")
    runs, errors, summary = [], [], []
    for endpoint in session["targets"]:
        for mode in ("original", "fixed", "target_profile", "adaptive"):
            try:
                value = analyze_session(
                    session,
                    endpoint["ip"],
                    target,
                    "fixed" if mode == "original" else mode,
                    0 if mode == "original" else 25,
                    50,
                    average_budget_ms=25,
                )
                runs.append({"comparison_policy": mode, **value})
                result = value["result"]
                group = result["obfuscated"][0]
                summary.append(
                    {
                        "endpoint_label": value["target_geoip"].get("city"),
                        "strategy": mode,
                        "usable_vps": len(value["config"]["vps"]),
                        "mean_added_ms": result["metrics"]["mean_added_latency_ms"],
                        "area_midpoint_km2": group["cbg"]["area_estimate_km2"],
                        "wls_status": group["wls"]["status"],
                        "endpoint_error_km": group["wls"]["endpoint_error_km"],
                    }
                )
            except ValueError as exc:
                errors.append({"endpoint_ip": endpoint["ip"], "strategy": mode, "error": str(exc)})
    payload = {
        "data_source": "measured",
        "actual_delay_injected": False,
        "new_probes_sent": False,
        "source_collected_at": session["collected_at"],
        "runs": runs,
        "errors": errors,
        "summary": summary,
        "note": "GeoIP is a reference label. Singapore references are synthesized from coordinates, not measured Singapore endpoints. Fewer than three distinct usable VPs cannot validate point localization.",
    }
    (PRIVATE_DIR / "phase2_measured.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8"
    )
    return {k: v for k, v in payload.items() if k not in {"runs", "errors"}} | {
        "error_count": len(errors)
    }


if __name__ == "__main__":
    print(json.dumps(report(), ensure_ascii=False, indent=2))
