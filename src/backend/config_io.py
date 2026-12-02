"""Lossless config CSV uses top-level field + JSON value, not a lossy VP table."""

import csv
import io
import json

import yaml

from backend.models import ExperimentConfig, StrategyConfig


def load_config(content: str, format: str) -> ExperimentConfig:
    if format == "json":
        data = json.loads(content)
    elif format == "yaml":
        data = yaml.safe_load(content)
    elif format == "csv":
        reader = csv.DictReader(io.StringIO(content.lstrip("\ufeff")))
        if reader.fieldnames != ["field", "json_value"]:
            raise ValueError(
                "Config CSV header must be field,json_value; use profile import for id,rtt_ms"
            )
        data = {}
        for row in reader:
            if row["field"] in data:
                raise ValueError("Duplicate config CSV field")
            data[row["field"]] = json.loads(row["json_value"])
    else:
        raise ValueError("Unsupported config format")
    return ExperimentConfig.model_validate(data)


def dump_config(config: ExperimentConfig, format: str) -> str:
    data = config.model_dump()
    if format == "json":
        return json.dumps(data, ensure_ascii=False, indent=2)
    if format == "yaml":
        return yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
    if format == "csv":
        out = io.StringIO(newline="")
        writer = csv.writer(out)
        writer.writerow(["field", "json_value"])
        writer.writerows(
            (key, json.dumps(value, ensure_ascii=False)) for key, value in data.items()
        )
        return out.getvalue()
    raise ValueError("Unsupported config format")


def load_profile(content: str, format: str, default_rtt_ms=100) -> StrategyConfig:
    if format == "csv":
        reader = csv.DictReader(io.StringIO(content.lstrip("\ufeff")))
        if reader.fieldnames != ["id", "rtt_ms"]:
            raise ValueError("RTT profile CSV header must be id,rtt_ms")
        overrides = {}
        for row in reader:
            if row["id"] in overrides:
                raise ValueError("Duplicate RTT profile VP id")
            overrides[row["id"]] = float(row["rtt_ms"])
        data = {
            "name": "full_override",
            "simulation_only": True,
            "default_rtt_ms": default_rtt_ms,
            "overrides": overrides,
        }
    else:
        data = json.loads(content) if format == "json" else yaml.safe_load(content)
        if isinstance(data, dict) and "strategy" in data:
            # Accept the compact form from the original research brief.
            data["name"] = data.pop("strategy")
    return StrategyConfig.model_validate(data)
