"""Explicit local database setup; downloads a pinned release with provenance."""

import argparse
import gzip
import hashlib
import json
import re
import shutil
import subprocess
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import maxminddb

from backend.adapters.geoip.provider import ATTRIBUTION, DB_DIR


def install(release: str, expected_sha1: str | None = None) -> Path:
    if not re.fullmatch(r"20\d{2}-(0[1-9]|1[0-2])", release):
        raise ValueError("release must be YYYY-MM")
    expected_sha1 = expected_sha1 or {"2026-10": "df17bd24390108ed1d24dcb7718dc60f6b9abd4f"}.get(
        release
    )
    DB_DIR.mkdir(parents=True, exist_ok=True)
    name = f"dbip-city-lite-{release}.mmdb"
    compressed, database = DB_DIR / f"{name}.gz", DB_DIR / name
    url = f"https://download.db-ip.com/free/{name}.gz"
    if not compressed.exists():
        print(f"Downloading {url}", flush=True)
        temporary = compressed.with_suffix(".gz.part")
        with urllib.request.urlopen(url, timeout=60) as response, temporary.open("wb") as output:
            shutil.copyfileobj(response, output)
        temporary.replace(compressed)
    digest = hashlib.sha1(compressed.read_bytes()).hexdigest()
    if not database.exists():
        bandizip = shutil.which("bz")
        if bandizip:
            subprocess.run(
                [bandizip, "x", "-y", f"-o:{DB_DIR}", str(compressed)], check=True, timeout=120
            )
        else:
            with gzip.open(compressed, "rb") as source, database.open("wb") as output:
                shutil.copyfileobj(source, output)
    with maxminddb.open_database(str(database)) as reader:
        build_epoch = reader.metadata().build_epoch
    database_sha1 = hashlib.sha1(database.read_bytes()).hexdigest()
    if expected_sha1 and database_sha1.lower() != expected_sha1.lower():
        raise ValueError("Published uncompressed MMDB SHA1 checksum mismatch")
    (DB_DIR / "manifest.json").write_text(
        json.dumps(
            {
                "provider": "DB-IP City Lite",
                "release": release,
                "download_url": url,
                "download_sha1": digest,
                "database_sha1": database_sha1,
                "database_sha256": hashlib.sha256(database.read_bytes()).hexdigest(),
                "published_checksum_verified": expected_sha1 is not None,
                "build_epoch": build_epoch,
                "downloaded_at": datetime.now(timezone.utc).isoformat(),
                "attribution": ATTRIBUTION,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"Installed {database.name}", flush=True)
    return database


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--release", default="2026-10")
    parser.add_argument("--expected-sha1")
    args = parser.parse_args()
    install(args.release, args.expected_sha1)
