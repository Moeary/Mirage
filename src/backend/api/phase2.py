import csv
import io
import json
import threading

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import Field

from backend.adapters.geoip.catalog import filter_records, load_catalog, lookup, save_catalog
from backend.adapters.namespace_lab import plan
from backend.geolocation.calibration import fit_bestline
from backend.models import CalibrationSample, ExperimentConfig, ImportRequest, StrictModel
from backend.phase2.experiments import OUTPUT, run
from backend.simulator.routing import leakage

router = APIRouter(
    prefix="/api/phase2", tags=["Adaptive policy, VP catalog, routing and experiments"]
)
_lock = threading.Lock()


class CatalogLookup(StrictModel):
    ips: list[str] = Field(min_length=1, max_length=100)


class RunRequest(StrictModel):
    seeds: list[int] = Field(default_factory=lambda: [42, 43, 44], min_length=2, max_length=5)


class CalibrationRequest(StrictModel):
    samples: list[CalibrationSample] = Field(min_length=3, max_length=200)
    baseline_speed_km_per_ms: float = Field(default=200, gt=0, le=299.792458)


@router.post("/calibration")
def calibration(request: CalibrationRequest):
    try:
        return fit_bestline(request.samples, request.baseline_speed_km_per_ms)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/catalog")
def catalog(
    country: str | None = Query(default=None, max_length=100),
    city: str | None = Query(default=None, max_length=100),
    asn: int | None = Query(default=None, ge=0, le=2**32 - 1),
):
    data = load_catalog()
    return {
        "version": data.version,
        "records": [r.model_dump() for r in filter_records(data, country, city, asn)],
    }


@router.post("/catalog/import")
def catalog_import(request: ImportRequest):
    try:
        data = load_catalog(request.content, request.format)
        save_catalog(data)
        return data.model_dump()
    except (ValueError, TypeError, csv.Error) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/catalog/lookup")
def catalog_lookup(request: CatalogLookup):
    try:
        data = load_catalog()
        return {"records": [lookup(ip, data) for ip in request.ips]}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/leakage")
def evaluate(config: ExperimentConfig):
    try:
        return leakage(config)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/namespace-plan")
def namespace_plan(delay_ms: float = Query(default=30, ge=0, le=1000)):
    return plan(delay_ms)


@router.get("/experiments")
def results():
    path = OUTPUT / "summary.json"
    return (
        json.loads(path.read_text(encoding="utf-8"))
        if path.is_file()
        else {"summary": [], "seeds": [], "errors": [], "status": "not_run"}
    )


@router.post("/experiments/run")
def experiments(request: RunRequest):
    if len(set(request.seeds)) != len(request.seeds) or any(
        s < 0 or s >= 2**32 for s in request.seeds
    ):
        raise HTTPException(422, "Use distinct seeds from 0 to 2^32-1")
    if not _lock.acquire(blocking=False):
        raise HTTPException(409, "Experiment suite already running")
    try:
        data = run(seeds=request.seeds)
        return {k: v for k, v in data.items() if k != "runs"}
    finally:
        _lock.release()


@router.get("/experiments/figure")
def figure():
    path = OUTPUT / "figures.png"
    if not path.is_file():
        raise HTTPException(404, "Run Phase 2 experiments first")
    return FileResponse(path, media_type="image/png")


@router.get("/experiments/download")
def export():
    import zipfile

    from fastapi.responses import Response

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in ("results.json", "summary.json", "results.csv", "figures.png", "figures.svg"):
            path = OUTPUT / name
            if not path.is_file():
                raise HTTPException(404, "Run Phase 2 experiments first")
            archive.writestr(name, path.read_bytes())
    return Response(
        buffer.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="mirage-phase2.zip"'},
    )
