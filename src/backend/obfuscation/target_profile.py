import numpy as np

from backend.models import StrategyConfig
from backend.types import FloatArray


def target_profile(
    rtts: FloatArray,
    targets: FloatArray,
    config: StrategyConfig,
    rng: np.random.Generator,
    vp_ids: list[str],
) -> FloatArray:
    delay = np.maximum(0, targets[:, None] - rtts)
    if config.delay_budget_ms is not None:
        delay = np.minimum(delay, config.delay_budget_ms)
    return rtts + delay
