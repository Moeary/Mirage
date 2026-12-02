import csv
import io
import json
import zipfile
from pathlib import Path
from typing import Literal

import yaml
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from pydantic import Field

from backend.api.atlas import router as atlas_router
from backend.api.lab import router as lab_router
from backend.api.phase2 import router as phase2_router
from backend.config_io import dump_config, load_config, load_profile
from backend.models import (
    ComparisonRequest,
    ExperimentConfig,
    ImportRequest,
    ProfileImportRequest,
    StrategyConfig,
    StrictModel,
)
from backend.simulator.engine import compare, default_config, simulate

app = FastAPI(
    title="Mirage RTT Playground",
    version="0.1.0",
    description="Synthetic and explicitly measured RTT research. Simulated shaping only; no system network changes.",
)
app.include_router(lab_router)
app.include_router(atlas_router)
app.include_router(phase2_router)


class ExportRequest(StrictModel):
    config: ExperimentConfig
    include_comparison: bool = True
    repetitions: int = Field(default=5, ge=1, le=30)


def default_strategies(config):
    return [
        StrategyConfig(name="original"),
        StrategyConfig(
            name="fixed",
            delay_ms=config.strategy.delay_ms,
            delay_budget_ms=config.strategy.delay_budget_ms,
        ),
        StrategyConfig(
            name="randomized",
            distribution=config.strategy.distribution,
            low_ms=config.strategy.low_ms,
            high_ms=config.strategy.high_ms,
            mean_ms=config.strategy.mean_ms,
            std_ms=config.strategy.std_ms,
            log_mu=config.strategy.log_mu,
            log_sigma=config.strategy.log_sigma,
            delay_budget_ms=config.strategy.delay_budget_ms,
        ),
        StrategyConfig(
            name="full_override",
            simulation_only=True,
            default_rtt_ms=config.strategy.default_rtt_ms,
            overrides=config.strategy.overrides,
        ),
        StrategyConfig(
            name="target_profile",
            delay_budget_ms=config.strategy.delay_budget_ms,
            target=config.strategy.target,
            use_vpn_reference=config.strategy.use_vpn_reference,
            profile_override=config.strategy.profile_override,
            overrides=config.strategy.overrides,
            default_rtt_ms=config.strategy.default_rtt_ms,
        ),
    ]


@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "data_source": "synthetic",
        "real_network_enabled": False,
        "real_probes_supported": True,
        "live_shaping_enabled": False,
    }


@app.get("/api/default")
def defaults():
    return default_config()


@app.post("/api/simulate")
def run_simulation(config: ExperimentConfig):
    return simulate(config)


@app.post("/api/compare")
def run_comparison(request: ComparisonRequest):
    if len(request.config.vps) * len(request.strategies) * request.repetitions > 6000:
        raise HTTPException(422, "Comparison too large; reduce VPs, strategies, or repetitions")
    return compare(request.config, request.strategies, request.repetitions)


@app.post("/api/config/import")
def import_config(request: ImportRequest):
    try:
        return load_config(request.content, request.format)
    except (ValueError, TypeError, KeyError, yaml.YAMLError, csv.Error) as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/config/export")
def export_config(config: ExperimentConfig, format: Literal["json", "yaml", "csv"] = Query("json")):
    return Response(
        dump_config(config, format),
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="config.{format}"'},
    )


@app.post("/api/profile/import")
def import_profile(request: ProfileImportRequest):
    try:
        return load_profile(request.content, request.format, request.default_rtt_ms)
    except (ValueError, TypeError, KeyError, yaml.YAMLError, csv.Error) as exc:
        raise HTTPException(422, str(exc)) from exc


def comparison_svg(comparison):
    """SVG export via Matplotlib without a graphical backend."""
    from matplotlib.backends.backend_svg import FigureCanvasSVG
    from matplotlib.figure import Figure

    fig = Figure(figsize=(9, 5), layout="constrained")
    axis = fig.subplots()
    for row in comparison["rows"]:
        x, y = row["added_latency_ms"], row["area_km2"]
        if x["mean"] is None or y["mean"] is None:
            continue
        xerr = (
            [[max(0, x["mean"] - x["low"])], [max(0, x["high"] - x["mean"])]]
            if x["low"] is not None
            else None
        )
        yerr = (
            [[max(0, y["mean"] - y["low"])], [max(0, y["high"] - y["mean"])]]
            if y["low"] is not None
            else None
        )
        axis.errorbar(
            [x["mean"]],
            [y["mean"]],
            xerr=xerr,
            yerr=yerr,
            fmt="s" if row["mode"] == "simulation_only" else "o",
            label=f"{row['strategy']} / {row['group']} / {row['mode']}",
        )
    axis.set(
        xlabel="Mean positive added RTT (ms)",
        ylabel="Candidate area midpoint (km²)",
        title="Mirage delay simulation — 95% Student-t mean intervals",
    )
    axis.legend(fontsize=7)
    out = io.StringIO()
    FigureCanvasSVG(fig).print_svg(out, metadata={"Date": None})
    return out.getvalue()


@app.post("/api/export")
def export_result(request: ExportRequest):
    result = simulate(request.config)
    export_strategies = default_strategies(request.config)
    if request.config.strategy.name == "adaptive":
        export_strategies.append(request.config.strategy)
    comparison = (
        compare(request.config, export_strategies, request.repetitions)
        if request.include_comparison
        else None
    )
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("results.json", json.dumps(result, ensure_ascii=False, indent=2))
        archive.writestr("config.json", dump_config(request.config, "json"))
        archive.writestr("config.yaml", dump_config(request.config, "yaml"))
        archive.writestr("config.csv", dump_config(request.config, "csv"))
        table = io.StringIO(newline="")
        scalar_rows = [
            {k: v for k, v in m.items() if not isinstance(v, list)} for m in result["measurements"]
        ]
        writer = csv.DictWriter(table, fieldnames=list(scalar_rows[0]))
        writer.writeheader()
        writer.writerows(scalar_rows)
        archive.writestr("results.csv", table.getvalue())
        if comparison:
            archive.writestr(
                "comparison.json", json.dumps(comparison, ensure_ascii=False, indent=2)
            )
            archive.writestr("comparison.svg", comparison_svg(comparison))
        archive.writestr(
            "README.txt",
            (
                "MEASURED RTT; simulated shaping only. GeoIP labels are not ground truth.\n"
                if request.config.data_source == "measured"
                else "SYNTHETIC RTT.\n"
            )
            + "Full override is not physically realizable delay shaping.\n"
            "CBG area midpoint has deterministic lower/upper bounds in results.json.\n"
            "Comparison includes all five strategies using config parameters and paired seeds.\n",
        )
    return Response(
        out.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="mirage-experiment.zip"'},
    )


# A built frontend is served on the same origin; development uses Vite's /api proxy.
dist = Path(__file__).resolve().parents[2] / "frontend" / "dist"
if dist.is_dir():
    app.mount("/", StaticFiles(directory=dist, html=True), name="frontend")
