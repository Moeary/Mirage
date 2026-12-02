import ipaddress
import json
import threading
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import Field

from backend.adapters.geoip.catalog import CatalogGeoIPProvider
from backend.adapters.geoip.provider import MMDBGeoIPProvider
from backend.measurement.analysis import analyze_session, paired_reference, plan_source
from backend.measurement.probes import PRIVATE_DIR, collect, inventory, resolve_target
from backend.models import Location, Nonnegative, StrictModel

router = APIRouter(prefix="/api/lab", tags=["GeoIP and real ICMP measurements"])
_probe_lock = threading.Lock()


class LookupRequest(StrictModel):
    ips: list[str] = Field(min_length=1, max_length=100)


class ProbeRequest(StrictModel):
    observers: list[str] = Field(min_length=1, max_length=5)
    targets: list[str] = Field(min_length=1, max_length=3)
    count: int = Field(default=4, ge=1, le=6)
    timeout_ms: int = Field(default=1500, ge=100, le=3000)


class ResolveRequest(StrictModel):
    host: str = Field(min_length=1, max_length=253)


class AnalysisRequest(StrictModel):
    target_ip: str
    target: Location
    strategy: Literal["target_profile", "fixed", "adaptive"] = "target_profile"
    delay_ms: Nonnegative = 30
    budget_ms: Nonnegative = 200
    average_budget_ms: Nonnegative = 25
    local_location: Location | None = None
    observer_locations: dict[str, Location] = Field(default_factory=dict, max_length=5)
    speed_km_per_ms: float = Field(default=200, gt=0, le=299.792458)


class SourcePlanRequest(StrictModel):
    source_ip: str
    baseline_ms: Nonnegative
    target: Location
    budget_ms: Nonnegative = 200


class PairRequest(StrictModel):
    real_ip: str
    reference_ip: str
    target: Location
    local_location: Location | None = None
    observer_locations: dict[str, Location] = Field(default_factory=dict, max_length=5)


@router.post("/paired-reference")
def pair(request: PairRequest):
    try:
        return paired_reference(
            latest_session(),
            request.real_ip,
            request.reference_ip,
            request.target,
            request.local_location,
            request.observer_locations,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def latest_session() -> dict:
    path = PRIVATE_DIR / "latest.json"
    if not path.is_file():
        raise ValueError("No measurements yet; explicitly run a probe first")
    return json.loads(path.read_text(encoding="utf-8"))


@router.get("/inventory")
def nodes():
    return inventory()


@router.get("/geoip/status")
def geoip_status():
    return MMDBGeoIPProvider().status()


@router.post("/geoip/lookup")
def geoip_lookup(request: LookupRequest):
    try:
        return {
            "records": [CatalogGeoIPProvider(MMDBGeoIPProvider()).lookup(ip) for ip in request.ips]
        }
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/resolve")
def resolve(request: ResolveRequest):
    try:
        return {"addresses": resolve_target(request.host)}
    except (ValueError, OSError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/probe")
def run_probe(request: ProbeRequest):
    if not _probe_lock.acquire(blocking=False):
        raise HTTPException(409, "A measurement session is already running")
    try:
        return collect(request.observers, request.targets, request.count, request.timeout_ms)
    except (ValueError, OSError) as exc:
        raise HTTPException(422, str(exc)) from exc
    finally:
        _probe_lock.release()


@router.get("/latest")
def last_probe():
    try:
        data = latest_session()
        from backend.measurement.agent import statistics

        for row in data["observations"]:
            row.setdefault("statistics", statistics(row["samples"], row["requested_count"]))
        return data
    except ValueError:
        return {"observations": [], "targets": [], "nodes": []}


@router.post("/analyze")
def analyze(request: AnalysisRequest):
    try:
        return analyze_session(
            latest_session(),
            **request.model_dump(
                exclude={"speed_km_per_ms", "target", "local_location", "observer_locations"}
            ),
            target=request.target,
            local_location=request.local_location,
            observer_locations=request.observer_locations,
            speed=request.speed_km_per_ms,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/source-plan")
def source_plan(request: SourcePlanRequest):
    try:
        ipaddress.ip_address(request.source_ip)
        return plan_source(
            request.source_ip, request.baseline_ms, request.target, request.budget_ms
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
