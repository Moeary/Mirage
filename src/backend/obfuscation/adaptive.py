"""Bounded optimization of a smooth candidate-region surrogate, without hidden truth."""

from collections import defaultdict

import numpy as np
from scipy.optimize import minimize
from scipy.special import expit, log_expit, logsumexp

from backend.geolocation.geometry import distance_km
from backend.models import StrategyConfig, VantagePoint

VERSION = "adaptive-grid-slsqp-v1"


def optimize(
    raw,
    vps: list[VantagePoint],
    targets,
    config: StrategyConfig,
    speed: float,
    statistic="min",
    protected=None,
):
    aggregate = {"min": np.nanmin, "median": np.nanmedian, "mean": np.nanmean}[statistic](
        raw, axis=1
    )
    budget = config.delay_budget_ms if config.delay_budget_ms is not None else 50.0
    protected = np.ones(len(vps), bool) if protected is None else np.asarray(protected, bool)
    weights = np.sum(np.isfinite(raw), axis=1).astype(float)
    weights /= weights.sum()
    trained = (
        set(config.training_vp_ids) if config.training_vp_ids is not None else {v.id for v in vps}
    )
    known = np.array([v.policy_known and v.id in trained for v in vps]) & protected
    upper = np.where(protected, budget, 0.0)
    if config.limit_to_reference:
        upper = np.minimum(upper, np.maximum(0, targets - np.nanmax(raw, axis=1)))
    fixed = np.where(protected & ~known, min(config.unknown_delay_ms, budget), 0.0)
    fixed = np.minimum(fixed, upper)
    if np.dot(weights, fixed) > config.average_budget_ms:
        fixed *= config.average_budget_ms / np.dot(weights, fixed)
    upper[~known] = fixed[~known]
    lower = np.zeros(len(vps))
    lower[~known] = fixed[~known]
    # Equal-area latitude/longitude grid. This is a differentiable proxy, not CBG's bounds.
    lat, lon = np.meshgrid(
        np.rad2deg(np.arcsin(np.linspace(-0.98, 0.98, 24))),
        np.linspace(-180, 180, 48, endpoint=False),
        indexing="ij",
    )
    groups = defaultdict(list)
    for i, vp in enumerate(vps):
        if known[i]:
            groups[(vp.route, vp.family, vp.measurement_protocol)].append(i)
    cohorts = []
    for indices in groups.values():
        positions = [vps[i].policy_location or vps[i] for i in indices]
        theoretical = (
            2
            * distance_km(
                np.array([p.lat for p in positions])[:, None],
                np.array([p.lon for p in positions])[:, None],
                lat.ravel()[None, :],
                lon.ravel()[None, :],
            )
            / speed
        )
        for row, i in enumerate(indices):
            if vps[i].calibration:
                distances = theoretical[row] * speed / 2
                theoretical[row] = (
                    distances * vps[i].calibration.slope_ms_per_km + vps[i].calibration.intercept_ms
                )
        cohorts.append((np.array(indices), theoretical))

    def leakage(delay):
        if config.objective == "target_profile":
            desired = np.maximum(aggregate, targets)
            return (
                float(
                    np.mean(
                        ((aggregate[known] + delay[known] - desired[known]) / max(budget, 1)) ** 2
                    )
                )
                if known.any()
                else 0.0
            )
        terms = []
        for indices, theoretical in cohorts:
            soft_caps = log_expit(
                (aggregate[indices, None] + delay[indices, None] - theoretical) / 5.0
            )
            terms.append(-(logsumexp(soft_caps.sum(axis=0)) - np.log(theoretical.shape[1])))
        return float(np.mean(terms)) if terms else 0.0

    def objective(delay):
        return leakage(delay) + config.latency_weight * float(np.dot(weights, delay)) / max(
            budget, 1
        )

    def gradient(delay):
        value = np.zeros(len(vps))
        if config.objective == "target_profile":
            desired = np.maximum(aggregate, targets)
            if known.any():
                value[known] = (
                    2
                    * (aggregate[known] + delay[known] - desired[known])
                    / max(budget, 1) ** 2
                    / known.sum()
                )
        elif cohorts:
            for indices, theoretical in cohorts:
                z = (aggregate[indices, None] + delay[indices, None] - theoretical) / 5
                logs = log_expit(z).sum(axis=0)
                posterior = np.exp(logs - logsumexp(logs))
                value[indices] -= (expit(-z) @ posterior) / 5 / len(cohorts)
        return value + config.latency_weight * weights / max(budget, 1)

    start = lower.copy()
    if budget == 0 or config.average_budget_ms == 0 or not known.any():
        delay = start if config.average_budget_ms else np.zeros(len(vps))
        success, message, iterations, evaluations = (
            True,
            "No optimizable budget or known protected VP",
            0,
            0,
        )
    else:
        fit = minimize(
            lambda x: objective(x * budget),
            start / budget,
            method="SLSQP",
            jac=lambda x: gradient(x * budget) * budget,
            bounds=list(zip(lower / budget, upper / budget)),
            constraints=[
                {
                    "type": "ineq",
                    "fun": lambda x: config.average_budget_ms / budget - np.dot(weights, x),
                    "jac": lambda x: -weights,
                }
            ],
            options={"maxiter": config.max_iterations, "ftol": 1e-7},
        )
        delay = np.clip(fit.x * budget, lower, upper)
        # Numerical repair preserves fixed defaults and exactly enforces the weighted mean.
        remaining = max(0.0, config.average_budget_ms - float(np.dot(weights, lower)))
        extra = delay - lower
        if np.dot(weights, extra) > remaining:
            extra *= remaining / np.dot(weights, extra)
        delay = lower + extra
        # A failed solver never replaces the feasible starting point with a worse objective.
        if not np.all(np.isfinite(delay)) or objective(delay) > objective(start) + 1e-7:
            delay = start
        success, message, iterations, evaluations = (
            bool(fit.success),
            str(fit.message),
            int(fit.nit),
            int(fit.nfev),
        )
    report = {
        "algorithm_version": VERSION,
        "objective": config.objective,
        "converged": success,
        "message": message,
        "iterations": iterations,
        "function_evaluations": evaluations,
        "surrogate_before": leakage(np.zeros(len(vps))),
        "surrogate_after": leakage(delay),
        "objective_before": objective(start),
        "objective_after": objective(delay),
        "mean_added_ms": float(np.dot(weights, delay)),
        "total_per_vp_delay_ms": float(delay.sum()),
        "max_budget_ms": budget,
        "average_budget_ms": config.average_budget_ms,
        "trained_ids": [v.id for i, v in enumerate(vps) if known[i]],
        "unknown_ids": [v.id for i, v in enumerate(vps) if not known[i] and protected[i]],
        "per_vp_delay_ms": {v.id: float(delay[i]) for i, v in enumerate(vps)},
        "truth_used_by_optimizer": False,
        "reference_profile_infeasible_ids": [
            v.id
            for i, v in enumerate(vps)
            if targets[i] < np.nanmax(raw[i]) or targets[i] > aggregate[i] + budget
        ],
        "note": "Smooth grid surrogate; actual CBG/WLS/statistical outcomes are evaluated separately. No global optimum or universal privacy guarantee.",
    }
    return raw + delay[:, None], report
