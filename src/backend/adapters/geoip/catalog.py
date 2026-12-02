"""User supplied VP records and CIDR overrides, stored locally without credentials."""

import csv
import io
import ipaddress
import json
from pathlib import Path

from pydantic import Field, model_validator

from backend.adapters.geoip.provider import MMDBGeoIPProvider
from backend.models import StrictModel

CATALOG_PATH = Path(__file__).resolve().parents[3] / "experiments/private/vp_catalog.json"


class VPRecord(StrictModel):
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    cidr: str
    name: str = Field(min_length=1, max_length=100)
    lat: float | None = Field(default=None, ge=-90, le=90)
    lon: float | None = Field(default=None, ge=-180, le=180)
    country: str | None = Field(default=None, max_length=100)
    city: str | None = Field(default=None, max_length=100)
    asn: int | None = Field(default=None, ge=0, le=2**32 - 1)
    source: str = Field(default="manual", pattern=r"^(manual|estimated|verified|synthetic)$")
    verified: bool = False
    verification_note: str | None = Field(default=None, max_length=500)
    data_version: str = Field(default="user-supplied", max_length=100)
    probe_type: str = Field(
        default="simulation", pattern=r"^(simulation|local_agent|ssh_agent|atlas_probe)$"
    )

    @model_validator(mode="after")
    def validate_record(self):
        self.cidr = str(ipaddress.ip_network(self.cidr, strict=False))
        if self.verification_note is not None:
            self.verification_note = self.verification_note.strip() or None
        if (self.lat is None) != (self.lon is None):
            raise ValueError("Supply both latitude and longitude, or neither")
        if (
            self.verified != (self.source == "verified")
            or self.verified
            and not self.verification_note
        ):
            raise ValueError(
                "Verified records require source=verified, verified=true and verification_note"
            )
        return self


class Catalog(StrictModel):
    version: str = Field(default="custom-v1", max_length=100)
    records: list[VPRecord] = Field(default_factory=list, max_length=5000)

    @model_validator(mode="after")
    def unique(self):
        if len({r.id for r in self.records}) != len(self.records):
            raise ValueError("Duplicate catalog VP ids")
        if len({r.cidr for r in self.records}) != len(self.records):
            raise ValueError("Duplicate CIDR overrides")
        return self


def load_catalog(content=None, format="json", path=None):
    path = path or CATALOG_PATH
    if content is None:
        return (
            Catalog.model_validate_json(path.read_text(encoding="utf-8"))
            if path.is_file()
            else Catalog()
        )
    if format == "json":
        data = json.loads(content)
        return Catalog.model_validate({"records": data} if isinstance(data, list) else data)
    if format != "csv":
        raise ValueError("VP catalog supports JSON or CSV")
    rows = []
    for row in csv.DictReader(io.StringIO(content.lstrip("\ufeff"))):
        row = {k: v for k, v in row.items() if v != ""}
        if "verified" in row:
            if row["verified"].lower() not in ("true", "false", "0", "1"):
                raise ValueError("CSV verified must be true/false or 0/1")
            row["verified"] = row["verified"].lower() in ("true", "1")
        rows.append(row)
    return Catalog(records=rows)


def save_catalog(catalog, path=None):
    path = path or CATALOG_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(catalog.model_dump_json(indent=2), encoding="utf-8")
    temporary.replace(path)


def lookup(ip, catalog=None, fallback=None):
    address = ipaddress.ip_address(ip)
    catalog = catalog or load_catalog()
    matches = [r for r in catalog.records if address in ipaddress.ip_network(r.cidr)]
    if matches:
        record = max(matches, key=lambda r: ipaddress.ip_network(r.cidr).prefixlen)
        return {
            **record.model_dump(),
            "ip": str(address),
            "family": "ipv4" if address.version == 4 else "ipv6",
            "status": "found" if record.lat is not None else "location_unknown",
            "provider": "custom CIDR catalog",
            "catalog_version": catalog.version,
            "ground_truth": record.verified,
            "uncertainty_km": None,
        }
    return {
        **(fallback or MMDBGeoIPProvider()).lookup(str(address)),
        "source": "estimated",
        "verified": False,
    }


class CatalogGeoIPProvider:
    def __init__(self, fallback=None):
        self.catalog = load_catalog()
        self.fallback = fallback or MMDBGeoIPProvider()

    def lookup(self, ip):
        return lookup(ip, self.catalog, self.fallback)

    def status(self):
        base = self.fallback.status()
        return {
            **base,
            "available": base["available"] or any(r.lat is not None for r in self.catalog.records),
            "catalog_version": self.catalog.version,
            "custom_records": len(self.catalog.records),
        }


def filter_records(catalog, country=None, city=None, asn=None):
    return [
        r
        for r in catalog.records
        if (not country or r.country == country)
        and (not city or r.city == city)
        and (asn is None or r.asn == asn)
    ]
