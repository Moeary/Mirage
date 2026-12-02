import ipaddress
import os
from pathlib import Path
from typing import Any

import maxminddb

ROOT = Path(__file__).resolve().parents[3]
DB_DIR = ROOT / "data" / "geoip"
ATTRIBUTION = {
    "name": "IP Geolocation by DB-IP",
    "url": "https://db-ip.com",
    "license": "CC BY 4.0",
    "license_url": "https://creativecommons.org/licenses/by/4.0/",
}


def database_path() -> Path | None:
    configured = os.environ.get("MIRAGE_GEOIP_DB")
    if configured:
        path = Path(configured)
        return path if path.is_file() else None
    candidates = sorted(DB_DIR.glob("dbip-city-lite-*.mmdb"))
    return candidates[-1] if candidates else None


class MMDBGeoIPProvider:
    def __init__(self, path: Path | None = None):
        self.path = path or database_path()

    def status(self) -> dict[str, Any]:
        if self.path is None:
            return {
                "available": False,
                "provider": "DB-IP City Lite",
                "attribution": ATTRIBUTION,
                "message": "Run pixi run geoip-download to install a local city database",
            }
        with maxminddb.open_database(str(self.path)) as reader:
            metadata = reader.metadata()
            return {
                "available": True,
                "provider": "DB-IP City Lite",
                "database": self.path.name,
                "build_epoch": metadata.build_epoch,
                "ip_version": metadata.ip_version,
                "attribution": ATTRIBUTION,
                "coordinates_are_ground_truth": False,
            }

    def lookup(self, ip: str) -> dict[str, Any]:
        address = ipaddress.ip_address(ip)
        base = {
            "ip": str(address),
            "family": "ipv4" if address.version == 4 else "ipv6",
            "provider": "DB-IP City Lite",
            "ground_truth": False,
            "uncertainty_km": None,
            "attribution": ATTRIBUTION,
        }
        if not address.is_global or address.is_multicast or address.is_reserved:
            return {
                **base,
                "status": "non_public",
                "lat": None,
                "lon": None,
                "city": None,
                "country": None,
                "message": "Non-public addresses have no meaningful public GeoIP city",
            }
        if self.path is None:
            return {
                **base,
                "status": "database_unavailable",
                "lat": None,
                "lon": None,
                "city": None,
                "country": None,
            }
        with maxminddb.open_database(str(self.path)) as reader:
            entry, prefix = reader.get_with_prefix_len(str(address))
        if not entry:
            return {
                **base,
                "status": "not_found",
                "lat": None,
                "lon": None,
                "city": None,
                "country": None,
            }
        location = entry.get("location", {})
        names = entry.get("city", {}).get("names", {})
        city = names.get("zh-CN") or names.get("en")
        subdivision = (
            entry.get("subdivisions", [{}])[0].get("names", {}) if entry.get("subdivisions") else {}
        )
        return {
            **base,
            "status": "found",
            "lat": location.get("latitude"),
            "lon": location.get("longitude"),
            "city": city,
            "country": entry.get("country", {}).get("iso_code"),
            "region": subdivision.get("zh-CN") or subdivision.get("en"),
            "prefix_len": prefix,
            "database": self.path.name,
            "message": "Approximate city label; not packet-path location, not a geolocation confidence bound",
        }
