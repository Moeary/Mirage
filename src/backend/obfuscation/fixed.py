import numpy as np

from backend.models import StrategyConfig
from backend.types import FloatArray


def original(
    rtts: FloatArray,
    targets: FloatArray,
    config: StrategyConfig,
    rng: np.random.Generator,
    vp_ids: list[str],
) -> FloatArray:
    return rtts.copy()


def fixed(
    rtts: FloatArray,
    targets: FloatArray,
    config: StrategyConfig,
    rng: np.random.Generator,
    vp_ids: list[str],
) -> FloatArray:
    delay = (
        min(config.delay_ms, config.delay_budget_ms)
        if config.delay_budget_ms is not None
        else config.delay_ms
    )
    return rtts + delay
