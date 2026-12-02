import numpy as np

from backend.models import StrategyConfig
from backend.types import FloatArray


def full_override(
    rtts: FloatArray,
    targets: FloatArray,
    config: StrategyConfig,
    rng: np.random.Generator,
    vp_ids: list[str],
) -> FloatArray:
    """Synthetic intervention; callers must validate simulation-only mode."""
    return np.array(
        [
            np.full(rtts.shape[1], config.overrides.get(vp, config.default_rtt_ms), dtype=float)
            for vp in vp_ids
        ]
    )
