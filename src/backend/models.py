"""Versioned experiment schema shared by the API, CLI, imports and strategy plugins."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Nonnegative = Annotated[float, Field(ge=0, le=1_000_000, allow_inf_nan=False)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Location(StrictModel):
    name: str = Field(min_length=1, max_length=100)
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    source: Literal["synthetic", "estimated", "manual", "verified"] = "manual"
    verified: bool = False
    verification_note: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def validate_evidence(self):
        if self.verification_note is not None:
            self.verification_note = self.verification_note.strip() or None
        if self.verified and (self.source != "verified" or not self.verification_note):
            raise ValueError("Verified coordinates require source=verified and verification_note")
        if self.source == "verified" and not self.verified:
            raise ValueError("source=verified requires verified=true and evidence")
        return self


class ReferenceRTT(StrictModel):
    source: Literal["synthetic", "measured", "historical"]
    rtt_ms: Nonnegative
    low_ms: Nonnegative | None = None
    high_ms: Nonnegative | None = None
    timestamp: str | None = Field(default=None, max_length=100)
    endpoint_ip: str | None = Field(default=None, max_length=100)
    target: Location
    direction: Literal["vp_to_endpoint"] = "vp_to_endpoint"
    provenance: str = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def validate_range(self):
        if self.low_ms is not None and self.low_ms > self.rtt_ms:
            raise ValueError("reference low_ms must be <= rtt_ms")
        if self.high_ms is not None and self.high_ms < self.rtt_ms:
            raise ValueError("reference high_ms must be >= rtt_ms")
        if self.source != "synthetic" and not self.timestamp:
            raise ValueError("Measured/historical reference requires timestamp")
        return self


class CalibrationSample(StrictModel):
    distance_km: Nonnegative
    rtt_ms: Nonnegative
    data_source: Literal["synthetic", "measured"]
    ground_truth_verified: bool = False
    evidence: str = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def validate_truth(self):
        if not self.evidence.strip():
            raise ValueError("Calibration evidence must contain text")
        if self.data_source == "measured" and not self.ground_truth_verified:
            raise ValueError("Measured calibration distances require verified landmark coordinates")
        return self


class Bestline(StrictModel):
    slope_ms_per_km: float = Field(gt=0)
    intercept_ms: Nonnegative
    samples: list[CalibrationSample] = Field(min_length=3, max_length=200)
    algorithm_version: Literal["cbg-bestline-lp-v1"] = "cbg-bestline-lp-v1"
    note: str = (
        "Empirical landmark lower envelope; transfer to new paths is not a universal physical bound"
    )

    @model_validator(mode="after")
    def validate_envelope(self):
        if any(
            self.slope_ms_per_km * s.distance_km + self.intercept_ms > s.rtt_ms + 1e-6
            for s in self.samples
        ):
            raise ValueError("Bestline must lie below every calibration RTT")
        return self


class VantagePoint(Location):
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    base_rtt_ms: Nonnegative | None = None
    reference_rtt_ms: Nonnegative | None = None
    route: Literal["direct", "vpn", "relay"] = "direct"
    family: Literal["ipv4", "ipv6"] = "ipv4"
    path_stretch: float = Field(default=1.2, ge=1, le=20)
    asymmetry_ms: Nonnegative = 0
    processing_ms: Nonnegative = 2
    jitter_ms: Nonnegative = 0
    noise_ms: Nonnegative = 0
    measured_samples_ms: list[Nonnegative] | None = Field(
        default=None, min_length=1, max_length=100
    )
    observer_ip: str | None = Field(default=None, max_length=100)
    country: str | None = Field(default=None, max_length=100)
    city: str | None = Field(default=None, max_length=100)
    asn: int | None = Field(default=None, ge=0, le=2**32 - 1)
    data_version: str | None = Field(default=None, max_length=100)
    probe_type: Literal["simulation", "local_agent", "ssh_agent", "atlas_probe"] = "simulation"
    policy_known: bool = True
    policy_location: Location | None = None
    reference: ReferenceRTT | None = None
    calibration: Bestline | None = None
    measurement_protocol: Literal["icmp", "tcp", "udp"] = "icmp"
    port: int = Field(default=443, ge=1, le=65535)


class RouteRule(StrictModel):
    name: str = Field(default="rule", max_length=100)
    cidr: str | None = Field(default=None, max_length=100)
    country: str | None = Field(default=None, max_length=100)
    asn: int | None = Field(default=None, ge=0, le=2**32 - 1)
    protocol: Literal["icmp", "tcp", "udp"] | None = None
    family: Literal["ipv4", "ipv6"] | None = None
    port: int | None = Field(default=None, ge=1, le=65535)
    action: Literal["direct", "vpn", "reject"]

    @model_validator(mode="after")
    def validate_cidr(self):
        if self.cidr:
            import ipaddress

            ipaddress.ip_network(self.cidr, strict=False)
        return self


class RoutingConfig(StrictModel):
    mode: Literal["direct", "full_tunnel", "split_tunnel", "ipv6_leakage", "custom"] = "direct"
    ipv6_enabled: bool = True
    default_action: Literal["direct", "vpn", "reject"] = "vpn"
    direct_countries: list[str] = Field(default_factory=lambda: ["CN"], max_length=100)
    rules: list[RouteRule] = Field(default_factory=list, max_length=100)
    protected_protocols: list[Literal["icmp", "tcp", "udp"]] = Field(
        default_factory=lambda: ["icmp"], max_length=3
    )
    dns_route: Literal["direct", "vpn", "unknown"] = "unknown"
    webrtc_exposure: Literal["unknown", "simulated_direct", "simulated_relay"] = "unknown"


class StrategyConfig(StrictModel):
    name: Literal[
        "original",
        "fixed",
        "randomized",
        "full_override",
        "target_profile",
        "composite",
        "adaptive",
    ] = "original"
    simulation_only: bool = False
    delay_ms: Nonnegative = 30
    delay_budget_ms: Nonnegative | None = None
    average_budget_ms: Nonnegative = 25
    latency_weight: float = Field(default=0.2, ge=0, le=100)
    unknown_delay_ms: Nonnegative = 0
    objective: Literal["region_surrogate", "target_profile"] = "region_surrogate"
    max_iterations: int = Field(default=60, ge=1, le=200)
    training_vp_ids: list[str] | None = Field(default=None, max_length=100)
    limit_to_reference: bool = False
    distribution: Literal["uniform", "normal", "lognormal"] = "uniform"
    low_ms: Nonnegative = 0
    high_ms: Nonnegative = 50
    mean_ms: Nonnegative = 25
    std_ms: Nonnegative = 10
    log_mu: float = Field(default=2.5, ge=-10, le=10)
    log_sigma: float = Field(default=0.4, ge=0, le=2)
    default_rtt_ms: Nonnegative = 100
    overrides: dict[str, Nonnegative] = Field(default_factory=dict, max_length=100)
    target: Location | None = None
    use_vpn_reference: bool = True
    profile_override: bool = False
    steps: list["StrategyConfig"] = Field(default_factory=list, max_length=5)

    @model_validator(mode="after")
    def validate_policy(self):
        if self.high_ms < self.low_ms:
            raise ValueError("high_ms must be >= low_ms")
        if self.name == "full_override" and not self.simulation_only:
            raise ValueError("full_override requires simulation_only=true")
        if self.name == "composite":
            if not self.steps or any(
                s.name not in {"fixed", "randomized", "target_profile"} for s in self.steps
            ):
                raise ValueError("composite requires 1–5 fixed/randomized/target_profile steps")
            if sum(s.name == "target_profile" for s in self.steps) > 1:
                raise ValueError("composite supports at most one target profile")
        elif self.steps:
            raise ValueError("steps are only allowed for composite")
        return self


class ExperimentConfig(StrictModel):
    schema_version: Literal[1] = 1
    title: str = Field(default="Synthetic Shenzhen / Singapore", max_length=200)
    data_source: Literal["synthetic", "measured"] = "synthetic"
    position_basis: Literal["scenario_truth", "geoip_reference", "user_supplied"] = "scenario_truth"
    measurement_provenance: dict[str, str] = Field(default_factory=dict, max_length=20)
    routing: RoutingConfig | None = None
    seed: int = Field(default=42, ge=0, le=2**32 - 1)
    client: Location
    vpn: Location
    relay: Location | None = None
    vps: list[VantagePoint] = Field(min_length=1, max_length=100)
    strategy: StrategyConfig = Field(default_factory=StrategyConfig)
    physical_mode: bool = True
    propagation_km_per_ms: float = Field(default=200, gt=0, le=299.792458)
    network_km_per_ms: float = Field(default=200, gt=0, le=299.792458)
    samples: int = Field(default=8, ge=1, le=100)
    measurement_statistic: Literal["min", "median", "mean"] = "min"
    region_depth: int = Field(default=5, ge=1, le=7)

    @model_validator(mode="after")
    def validate_topology(self):
        ids = [vp.id for vp in self.vps]
        if len(ids) != len(set(ids)):
            raise ValueError("VP ids must be unique")
        if any(vp.route == "relay" for vp in self.vps) and self.relay is None:
            raise ValueError("relay location is required for relay routes")
        if self.data_source == "measured" and any(
            vp.measured_samples_ms is None for vp in self.vps
        ):
            raise ValueError("Measured scenarios require actual RTT samples for every VP")
        if self.data_source == "synthetic" and any(
            vp.measured_samples_ms is not None for vp in self.vps
        ):
            raise ValueError("Actual measured samples must be labeled data_source=measured")
        if self.physical_mode and self.strategy.name == "full_override":
            raise ValueError(
                "full_override is simulation-only; use target_profile in physical mode"
            )
        unknown = set(self.strategy.overrides) - set(ids)
        if unknown:
            raise ValueError(f"Unknown VP override ids: {sorted(unknown)}")
        return self


class ComparisonRequest(StrictModel):
    config: ExperimentConfig
    strategies: list[StrategyConfig] = Field(min_length=1, max_length=10)
    repetitions: int = Field(default=10, ge=1, le=30)


class ImportRequest(StrictModel):
    format: Literal["json", "yaml", "csv"]
    content: str = Field(max_length=1_000_000)


class ProfileImportRequest(ImportRequest):
    default_rtt_ms: Nonnegative = 100
