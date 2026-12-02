"""Paired multi-seed experiments: counts, budgets, label error, unknown VPs, protocols."""

import argparse
import csv
import json
import time
from collections import defaultdict
from pathlib import Path

import numpy as np

from backend.models import ExperimentConfig, RouteRule, RoutingConfig, StrategyConfig
from backend.simulator.engine import confidence_interval, default_config, simulate
from backend.simulator.routing import leakage

OUTPUT = Path(__file__).resolve().parents[2] / "experiments/results/phase2"
VERSION = "mirage-phase2-v1"


def scenario(count=7, seed=42, budget=50, label_error="none", known_fraction=1):
    payload = default_config().model_dump()
    rng = np.random.default_rng(seed)
    # Nested sets ensure changing VP count retains earlier observations for a given seed.
    points = [
        (22.3, 114.2),
        (23.1, 113.3),
        (31.2, 121.5),
        (39.9, 116.4),
        (1.35, 103.8),
        (35.7, 139.6),
        (-33.9, 151.2),
    ]
    points += [
        (float(np.rad2deg(np.arcsin(rng.uniform(-1, 1)))), float(rng.uniform(-180, 180)))
        for _ in range(50)
    ]
    payload.update(
        vps=[],
        seed=seed,
        region_depth=3,
        samples=4,
        title=f"Phase2 n={count} budget={budget} error={label_error} known={known_fraction}",
    )
    for i, (lat, lon) in enumerate(points[:count]):
        entry = {
            "id": f"vp{i}",
            "name": f"VP {i}",
            "lat": lat,
            "lon": lon,
            "source": "synthetic",
            "jitter_ms": 2,
            "noise_ms": 0.5,
            "processing_ms": 2,
            "path_stretch": 1.2,
            "country": "CN" if i < 4 else "SG" if i == 4 else "ZZ",
            "asn": 64512 + i,
            "policy_known": i < int(np.ceil(count * known_fraction)),
        }
        if label_error == "city":
            entry["policy_location"] = {
                "name": "Estimated city offset",
                "lat": min(89, lat + 0.5),
                "lon": lon,
                "source": "estimated",
            }
        elif label_error == "wrong_country":
            entry["policy_location"] = {
                "name": "Wrong city label",
                "lat": min(89, lat + 15),
                "lon": ((lon + 30 + 180) % 360) - 180,
                "source": "estimated",
            }
            entry["country"] = "ZZ"
        elif label_error == "asn":
            entry["asn"] = 65000
        elif label_error == "unknown" and i % 2 == 0:
            entry["policy_known"] = False
        payload["vps"].append(entry)
    return ExperimentConfig.model_validate(payload)


def designs():
    for n in (3, 5, 10, 20, 50):
        yield {"experiment": "A_count", "count": n, "budget": 50}
    for b in (0, 10, 20, 50, 100, 200):
        yield {"experiment": "B_budget", "count": 7, "budget": b}
    for error in ("none", "city", "wrong_country", "asn", "unknown"):
        yield {"experiment": "C_geoip", "count": 10, "budget": 50, "label_error": error}
    for fraction in (0.5, 0.8, 1):
        yield {"experiment": "D_unknown", "count": 20, "budget": 50, "known_fraction": fraction}


def summarize(runs):
    cohorts = defaultdict(list)
    for r in runs:
        cohorts[(r["design_id"], r["strategy"])].append(r)
    summary = []
    for (design_id, strategy), rows in cohorts.items():
        item = {
            "design_id": design_id,
            "strategy": strategy,
            "design": rows[0]["design"],
            "seeds": [r["seed"] for r in rows],
        }
        for metric in (
            "area_km2",
            "wls_error_km",
            "statistical_error_km",
            "mean_added_ms",
            "holdout_wls_error_km",
            "holdout_area_km2",
            "target_residual_ms",
            "runtime_s",
        ):
            item[metric] = confidence_interval([r["metrics"].get(metric) for r in rows])
        item["convergence_rate"] = float(np.mean([r["converged"] for r in rows]))
        summary.append(item)
    # Non-dominated candidates within the SAME experiment/design (larger region, less delay).
    for row in summary:
        peers = [p for p in summary if p["design_id"] == row["design_id"]]
        row["pareto"] = not any(
            p["mean_added_ms"]["mean"] <= row["mean_added_ms"]["mean"]
            and p["area_km2"]["mean"] >= row["area_km2"]["mean"]
            and (
                p["mean_added_ms"]["mean"] < row["mean_added_ms"]["mean"]
                or p["area_km2"]["mean"] > row["area_km2"]["mean"]
            )
            for p in peers
        )
    return summary


def run(output=OUTPUT, seeds=(42, 43, 44)):
    output.mkdir(parents=True, exist_ok=True)
    runs, errors = [], []
    for design_id, design in enumerate(designs()):
        for seed in seeds:
            base = scenario(seed=seed, **{k: v for k, v in design.items() if k != "experiment"})
            previous_samples = None
            for mode in ("original", "fixed", "target_profile", "adaptive"):
                config = base.model_copy(deep=True)
                budget = design["budget"]
                # Utility-matched fixed/adaptive max=B, mean<=B/2; Target only caps each sample.
                config.strategy = StrategyConfig(
                    name=mode,
                    delay_ms=budget / 2,
                    delay_budget_ms=budget,
                    average_budget_ms=budget / 2,
                    max_iterations=50,
                    use_vpn_reference=False,
                    latency_weight=0.2,
                )
                started = time.perf_counter()
                try:
                    result = simulate(config, False)
                    samples = [m["original_samples_ms"] for m in result["measurements"]]
                    if previous_samples is not None and samples != previous_samples:
                        raise RuntimeError("Paired original samples changed between strategies")
                    previous_samples = samples
                    group = result["obfuscated"][0]
                    holdout = [i for i, v in enumerate(config.vps) if not v.policy_known]
                    holdout_metrics = {"holdout_area_km2": None, "holdout_wls_error_km": None}
                    if holdout:
                        from backend.geolocation.geometry import distance_km
                        from backend.geolocation.locators import (
                            candidate_region,
                            constraints,
                            weighted_least_squares,
                        )

                        vps = [config.vps[i] for i in holdout]
                        rtts = [result["measurements"][i]["observed_rtt_ms"] for i in holdout]
                        cap = constraints(vps, rtts, config.propagation_km_per_ms)
                        estimate = weighted_least_squares(vps, rtts, config.propagation_km_per_ms)[
                            "estimate"
                        ]
                        holdout_metrics["holdout_area_km2"] = candidate_region(cap, 3, False)[
                            "area_estimate_km2"
                        ]
                        holdout_metrics["holdout_wls_error_km"] = (
                            float(
                                distance_km(
                                    estimate["lat"],
                                    estimate["lon"],
                                    config.client.lat,
                                    config.client.lon,
                                )
                            )
                            if estimate
                            else None
                        )
                    residuals = [
                        abs(m["residual_ms"])
                        for m in result["measurements"]
                        if m["residual_ms"] is not None
                    ]
                    runs.append(
                        {
                            "design_id": design_id,
                            "design": design,
                            "seed": seed,
                            "strategy": mode,
                            "data_source": "synthetic",
                            "algorithm_version": VERSION,
                            "config": config.model_dump(),
                            "measurements": result["measurements"],
                            "localization": group,
                            "optimization": result["optimization"],
                            "converged": result["optimization"]["converged"]
                            if result["optimization"]
                            else True,
                            "metrics": {
                                "area_km2": group["cbg"]["area_estimate_km2"],
                                "area_lower_km2": group["cbg"]["area_lower_km2"],
                                "area_upper_km2": group["cbg"]["area_upper_km2"],
                                "wls_error_km": group["wls"]["endpoint_error_km"],
                                "statistical_error_km": group["statistical"]["endpoint_error_km"],
                                "mean_added_ms": result["metrics"]["mean_added_latency_ms"],
                                "region_coverage": group["cbg"]["contains_endpoint"],
                                "target_residual_ms": float(np.mean(residuals))
                                if residuals
                                else None,
                                "runtime_s": time.perf_counter() - started,
                                **holdout_metrics,
                            },
                        }
                    )
                except (ValueError, RuntimeError) as exc:
                    errors.append(
                        {"design": design, "seed": seed, "strategy": mode, "error": str(exc)}
                    )
        print(f"Completed {design['experiment']} {design_id + 1}/19", flush=True)
    protocol_results = []
    for mode in ("direct", "full_tunnel", "split_tunnel", "ipv6_leakage", "custom"):
        c = scenario()
        c.routing = RoutingConfig(
            mode=mode,
            dns_route="direct",
            rules=[RouteRule(name="TCP direct", protocol="tcp", action="direct")]
            if mode == "custom"
            else [],
        )
        for i, v in enumerate(c.vps):
            v.family = "ipv6" if i % 2 else "ipv4"
        c.strategy = StrategyConfig(name="fixed", delay_ms=30)
        protocol_results.append({"mode": mode, **leakage(c)})
    summary = summarize(runs)
    data = {
        "algorithm_version": VERSION,
        "data_source": "synthetic",
        "seeds": list(seeds),
        "runs": runs,
        "summary": summary,
        "protocols": protocol_results,
        "errors": errors,
        "note": "Fixed and adaptive are utility-matched; target-profile obeys maximum budget only. No universal superiority claim; GeoIP ASN errors affect routing separately.",
    }
    (output / "results.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8"
    )
    (output / "summary.json").write_text(
        json.dumps({k: v for k, v in data.items() if k != "runs"}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    flat = [
        {
            "design_id": r["design_id"],
            "experiment": r["design"]["experiment"],
            "seed": r["seed"],
            "strategy": r["strategy"],
            "data_source": r["data_source"],
            **r["metrics"],
        }
        for r in runs
    ]
    with (output / "results.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(flat[0]))
        writer.writeheader()
        writer.writerows(flat)
    plots(data, output)
    return data


def plots(data, output):
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.backends.backend_svg import FigureCanvasSVG
    from matplotlib.figure import Figure

    fig = Figure(figsize=(14, 10), layout="constrained")
    axes = fig.subplots(2, 3).ravel()
    colors = {
        "original": "#68768c",
        "fixed": "#289981",
        "target_profile": "#bc8940",
        "adaptive": "#7964ca",
    }
    for mode, color in colors.items():
        runs = [r for r in data["runs"] if r["strategy"] == mode]
        for ax, key in [(axes[0], "wls_error_km"), (axes[1], "mean_added_ms")]:
            values = np.sort([r["metrics"][key] for r in runs if r["metrics"][key] is not None])
            ax.step(
                values,
                np.arange(1, len(values) + 1) / max(1, len(values)),
                where="post",
                label=mode,
                color=color,
            )
        for ax, experiment, key, xkey in [
            (axes[2], "B_budget", "wls_error_km", "budget"),
            (axes[3], "A_count", "wls_error_km", "count"),
        ]:
            rows = [
                r
                for r in data["summary"]
                if r["strategy"] == mode and r["design"]["experiment"] == experiment
            ]
            x = [r["design"][xkey] for r in rows]
            y = [r[key]["mean"] for r in rows]
            ci = np.array(
                [
                    [
                        max(0, r[key]["mean"] - r[key]["low"]),
                        max(0, r[key]["high"] - r[key]["mean"]),
                    ]
                    if r[key]["low"] is not None
                    else [0, 0]
                    for r in rows
                ]
            ).T
            ax.errorbar(x, y, yerr=ci, marker="o", label=mode, color=color)
        budgetrows = [
            r
            for r in data["summary"]
            if r["strategy"] == mode and r["design"]["experiment"] == "B_budget"
        ]
        axes[4].plot(
            [r["mean_added_ms"]["mean"] for r in budgetrows],
            [r["area_km2"]["mean"] / 1e6 for r in budgetrows],
            marker="o",
            label=mode,
            color=color,
        )
        errorrows = [
            r
            for r in data["summary"]
            if r["strategy"] == mode and r["design"]["experiment"] == "C_geoip"
        ]
        axes[5].plot(
            [r["design"].get("label_error", "none") for r in errorrows],
            [r["area_km2"]["mean"] / 1e6 for r in errorrows],
            marker="o",
            label=mode,
            color=color,
        )
    labels = [
        ("WLS localization error CDF", "Synthetic ground truth error (km)", "CDF"),
        ("Additional RTT CDF", "Per-run mean added RTT (ms)", "CDF"),
        ("Budget vs localization error", "Maximum budget (ms)", "WLS error (km)"),
        ("VP count vs localization error", "VP count", "WLS error (km)"),
        ("Privacy–utility / region area", "Mean added RTT (ms)", "Area midpoint (M km²)"),
        ("GeoIP label robustness", "Policy label perturbation", "Area midpoint (M km²)"),
    ]
    for ax, (title, xlabel, ylabel) in zip(axes, labels, strict=True):
        ax.set(title=title, xlabel=xlabel, ylabel=ylabel)
        ax.grid(alpha=0.2)
        ax.legend(fontsize=7)
    fig.suptitle(
        "Mirage Phase 2 — synthetic multi-seed experiments; region bounds stored separately"
    )
    FigureCanvasAgg(fig).print_png(str(output / "figures.png"))
    FigureCanvasSVG(fig).print_svg(str(output / "figures.svg"), metadata={"Date": None})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--seeds", type=int, nargs="+", default=[42, 43, 44])
    args = parser.parse_args()
    run(args.output, args.seeds)
