from dataclasses import dataclass
from typing import Any, Literal, Protocol


@dataclass(frozen=True)
class GeoIPRecord:
    ip: str
    provider: str
    lat: float | None
    lon: float | None
    country: str | None = None
    asn: int | None = None
    # Provider estimates are not ground truth.
    uncertainty_km: float | None = None


class GeoIPProvider(Protocol):
    def lookup(self, ip: str) -> dict[str, Any]: ...


@dataclass(frozen=True)
class RouteRule:
    kind: str
    value: str
    action: Literal["DIRECT", "PROXY", "REJECT"]
    family: Literal["ipv4", "ipv6", "both"] = "both"


class RuleAdapter(Protocol):
    def parse(self, content: str) -> list[RouteRule]: ...


class GeolocationProvider(Protocol):
    """Future calibrated or ML locators receive observations, never hidden truth."""

    def locate(self, coordinates: list[tuple[float, float]], rtts: list[float]) -> dict: ...


class NetworkAdapter(Protocol):
    enabled: bool

    def apply(self, policy: dict) -> None: ...
    def rollback(self) -> None: ...


class DisabledNetworkAdapter:
    enabled = False

    def apply(self, policy: dict) -> None:
        raise RuntimeError("Real network enforcement is unimplemented and disabled")

    def rollback(self) -> None:
        # No operation has ever been applied.
        return None


class GeoSiteProvider(Protocol):
    def matches(self, hostname: str, category: str) -> bool: ...


class ProxyRuleParser(Protocol):
    def parse(self, content: str) -> list[dict[str, Any]]: ...


class TrafficPolicyEvaluator(Protocol):
    def evaluate(self, flow: dict[str, Any], rules: list[dict[str, Any]]) -> dict[str, Any]: ...


class PrivacyPolicyGenerator(Protocol):
    def generate(self, observations: dict[str, Any], budget: float) -> dict[str, Any]: ...
