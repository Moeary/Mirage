import argparse
import json

from backend.measurement.probes import collect

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--observers", nargs="+", default=["local"])
    parser.add_argument("--targets", nargs="+", required=True)
    parser.add_argument("--count", type=int, default=4)
    args = parser.parse_args()
    result = collect(args.observers, args.targets, args.count)
    print(
        json.dumps(
            [
                {
                    "observer": r["observer_name"],
                    "target": r["target_ip"],
                    "received": r["received"],
                    "min_rtt_ms": r["min_rtt_ms"],
                    "error": r.get("error"),
                }
                for r in result["observations"]
            ],
            ensure_ascii=False,
            indent=2,
        )
    )
