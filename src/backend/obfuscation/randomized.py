import numpy as np
from scipy.stats import truncnorm

from backend.models import StrategyConfig
from backend.types import FloatArray


def randomized(
    rtts: FloatArray,
    targets: FloatArray,
    config: StrategyConfig,
    rng: np.random.Generator,
    vp_ids: list[str],
) -> FloatArray:
    if config.distribution == "uniform":
        delay = rng.uniform(config.low_ms, config.high_ms, rtts.shape)
    elif config.distribution == "normal":
        # True truncated normal, rather than clipping a normal and adding an atom at zero.
        if config.std_ms == 0:
            delay = np.full(rtts.shape, config.mean_ms)
        else:
            delay = truncnorm.rvs(
                -config.mean_ms / config.std_ms,
                np.inf,
                loc=config.mean_ms,
                scale=config.std_ms,
                size=rtts.shape,
                random_state=rng,
            )
    else:
        delay = rng.lognormal(config.log_mu, config.log_sigma, rtts.shape)
    if config.delay_budget_ms is not None:
        delay = np.minimum(delay, config.delay_budget_ms)
    return rtts + delay
