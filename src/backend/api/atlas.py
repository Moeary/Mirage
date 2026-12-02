import json
import threading

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import Field

from backend.measurement.atlas import DIRECTORY, evaluate, fetch
from backend.models import StrictModel

router = APIRouter(
    prefix="/api/atlas", tags=["RIPE Atlas measured RTT import; no automatic probe scheduling"]
)
_lock = threading.Lock()


class AtlasImport(StrictModel):
    measurement_ids: list[int] = Field(min_length=1, max_length=3)


def cached():
    analysis = DIRECTORY / "analysis.json"
    submission_path = DIRECTORY / "submission.json"
    submission = (
        json.loads(submission_path.read_text(encoding="utf-8"))
        if submission_path.is_file()
        else None
    )
    return {
        "status": "ready" if analysis.is_file() else "not_imported",
        "plan": json.loads((DIRECTORY / "plan.json").read_text(encoding="utf-8"))
        if (DIRECTORY / "plan.json").is_file()
        else None,
        "analysis": json.loads(analysis.read_text(encoding="utf-8"))
        if analysis.is_file()
        else None,
        "session": json.loads((DIRECTORY / "session.json").read_text(encoding="utf-8"))
        if (DIRECTORY / "session.json").is_file()
        else None,
        "new_probes_scheduled": False,
        "submission": {
            "status": submission.get("status"),
            "measurement_ids": submission.get("measurement_ids", []),
        }
        if submission
        else None,
    }


@router.get("/latest")
def latest():
    return cached()


@router.post("/import")
def import_measurements(request: AtlasImport):
    if not _lock.acquire(blocking=False):
        raise HTTPException(409, "Atlas import already running")
    try:
        evaluate(fetch(request.measurement_ids))
        return cached()
    except (ValueError, OSError, httpx.HTTPError) as exc:
        raise HTTPException(422, str(exc)) from exc
    finally:
        _lock.release()
