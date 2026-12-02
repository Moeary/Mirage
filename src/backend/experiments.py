"""Deterministic covering suite rather than an expensive full Cartesian product."""

import argparse
import csv
import json
from pathlib import Path

import numpy as np

from backend.api.app import ExportRequest, comparison_svg, default_strategies, export_result
from backend.config_io import load_config
from backend.models import ExperimentConfig
from backend.simulator.engine import compare, default_config


def scenarios(seed=42):
    """Cover each dimension for every VP count; metadata states the chosen combinations."""
    for count in [3, 5, 10, 20]:
        for case, layout, family, anomalies, jitter, speed, budget in [
            ("regional_clean", "regional", "ipv4", 0, 0, 200, 20),
            ("regional_noisy", "regional", "ipv6", 1, 3, 150, 50),
            ("global_noisy", "global", "ipv4", 3, 3, 200, 50),
            ("global_clean", "global", "ipv6", 0, 0, 250, 0),
        ]:
            rng = np.random.default_rng(seed + count)
            config = default_config().model_dump()
            config.update(
                title=f"{count}vp_{case}",
                seed=seed,
                region_depth=4,
                propagation_km_per_ms=speed,
                samples=8,
            )
            config["strategy"].update(
                delay_ms=budget, high_ms=2 * budget, default_rtt_ms=100, overrides={"vp0": 0}
            )
            config["vps"] = []
            for i in range(count):
                if layout == "regional":
                    lat, lon = rng.uniform(5, 50), rng.uniform(95, 150)
                else:
                    lat, lon = np.rad2deg(np.arcsin(rng.uniform(-1, 1))), rng.uniform(-180, 180)
                config["vps"].append(
                    dict(
                        id=f"vp{i}",
                        name=f"VP {i}",
                        lat=float(lat),
                        lon=float(lon),
                        family=family,
                        jitter_ms=jitter,
                        noise_ms=jitter / 2,
                        processing_ms=60 if i < anomalies else 2,
                    )
                )
            yield (
                ExperimentConfig.model_validate(config),
                {
                    "vp_count": count,
                    "layout": layout,
                    "family": family,
                    "outlier_count": min(count, anomalies),
                    "jitter_ms": jitter,
                    "speed_km_per_ms": speed,
                    "delay_budget_ms": budget,
                },
            )


def run(output: Path, seed=42, repetitions=3):
    output.mkdir(parents=True, exist_ok=True)
    results, configs, rows = [], [], []
    for config, metadata in scenarios(seed):
        comparison = compare(config, default_strategies(config), repetitions)
        comparison["scenario"] = metadata
        results.append(comparison)
        configs.append(config.model_dump())
        for row in comparison["rows"]:
            rows.append(
                {
                    "scenario": config.title,
                    **metadata,
                    "strategy": row["strategy"],
                    "mode": row["mode"],
                    "repetitions": repetitions,
                    "area_lower_km2": row["area_lower_km2"],
                    "area_upper_km2": row["area_upper_km2"],
                    "area_km2": row["area_km2"]["mean"],
                    "area_ci_low": row["area_km2"]["low"],
                    "area_ci_high": row["area_km2"]["high"],
                    "wls_error_km": row["wls_error_km"]["mean"],
                    "wls_error_ci_low": row["wls_error_km"]["low"],
                    "wls_error_ci_high": row["wls_error_km"]["high"],
                    "added_latency_ms": row["added_latency_ms"]["mean"],
                    "containment_rate": row["endpoint_containment_rate"],
                    "infeasible_vps": row["infeasible_vps_mean"],
                }
            )
        print(f"Completed {config.title}", flush=True)
    (output / "results.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (output / "configs.json").write_text(
        json.dumps(configs, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    with (output / "results.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    (output / "comparison.svg").write_text(comparison_svg(results[0]), encoding="utf-8")
    from matplotlib.backends.backend_svg import FigureCanvasSVG
    from matplotlib.figure import Figure

    fig = Figure(figsize=(10, 5), layout="constrained")
    axis = fig.subplots()
    for strategy in ["original", "fixed", "randomized", "full_override", "target_profile"]:
        selected = [
            r
            for r in rows
            if r["strategy"] == strategy and r["layout"] == "regional" and r["jitter_ms"] == 0
        ]
        axis.plot(
            [r["vp_count"] for r in selected],
            [r["area_km2"] for r in selected],
            "o-",
            label=strategy,
        )
    axis.set(
        xlabel="Number of VPs (regional clean synthetic scenario)",
        ylabel="Candidate area midpoint (km²)",
        title="VP count sensitivity — full override is simulation-only",
    )
    axis.legend()
    FigureCanvasSVG(fig).print_svg(str(output / "vp-stability.svg"), metadata={"Date": None})
    (output / "README.md").write_text(
        f"# Synthetic baseline run\n\nSeed: {seed}; repetitions: {repetitions}. "
        "16 covering scenarios × 5 strategies. These are synthetic model outputs, not Internet measurements.\n\n"
        "See configs.json for complete replay inputs. This is a covering suite, not a full factorial design. "
        "Area lower/upper bounds describe numerical resolution; Student-t CIs describe repetition means. "
        "Full override includes a deliberately impossible zero RTT. Target profile includes infeasible requests. "
        "IPv4/IPv6 are routing labels; the model does not invent family-specific physics.\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--output", type=Path,
        default=Path(__file__).resolve().parents[1] / "experiments/results/baseline",
    )
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument(
        "--config", type=Path, help="Replay a JSON/YAML/CSV config instead of the covering suite"
    )
    args = parser.parse_args()
    if not 0 <= args.seed < 2**32 or not 1 <= args.repetitions <= 30:
        parser.error("seed must fit uint32 and repetitions must be 1–30")
    if args.config:
        config_format = args.config.suffix.lower().lstrip(".")
        if config_format == "yml":
            config_format = "yaml"
        config = load_config(args.config.read_text(encoding="utf-8"), config_format)
        # A replay preserves its saved seed; --seed controls the generated covering suite.
        response = export_result(ExportRequest(config=config, repetitions=args.repetitions))
        args.output.mkdir(parents=True, exist_ok=True)
        (args.output / "mirage-experiment.zip").write_bytes(response.body)
        print(f"Replayed {config.title} with saved seed {config.seed}", flush=True)
    else:
        run(args.output, args.seed, args.repetitions)
