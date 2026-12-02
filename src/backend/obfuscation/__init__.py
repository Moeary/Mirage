"""Independent strategy plugins and explicit registration."""

import numpy as np

from backend.models import StrategyConfig
from backend.obfuscation.fixed import fixed, original
from backend.obfuscation.full_override import full_override
from backend.obfuscation.randomized import randomized
from backend.obfuscation.target_profile import target_profile
from backend.types import FloatArray

STRATEGIES = {
    "original": original,
    "fixed": fixed,
    "randomized": randomized,
    "full_override": full_override,
    "target_profile": target_profile,
}


def apply_strategy(
    original_rtt: FloatArray,
    target_rtt: FloatArray,
    config: StrategyConfig,
    rng: np.random.Generator,
    vp_ids: list[str],
) -> FloatArray:
    if config.name == "composite":
        observed = original_rtt.copy()
        for step in config.steps:
            observed = apply_strategy(observed, target_rtt, step, rng, vp_ids)
        return observed
    return STRATEGIES[config.name](original_rtt, target_rtt, config, rng, vp_ids)
