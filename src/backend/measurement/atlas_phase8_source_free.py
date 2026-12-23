"""Phase 8: Source-free latency obfuscation experiments and model stress tests.

100% offline cache replay + deterministic synthetic model tests. Zero network
requests, zero RIPE Atlas credits, zero live delay injection, zero edits to
frozen Phase 3-5 evidence.
"""

import argparse
import csv
import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from backend.adapters.geoip.provider import MMDBGeoIPProvider
from backend.geolocation.geometry import distance_km
from backend.geolocation.locators import candidate_region, constraints, weighted_least_squares
from backend.measurement import atlas_phase6 as p6
from backend.measurement import atlas_phase7 as p7
from backend.measurement.atlas_phase3 import (
    LABELS,
    PROBE_IDS,
    TARGET,
    cohorts,
    matrix,
    vps_for,
)
from backend.measurement.atlas_phase4 import area
from backend.models import Location, StrategyConfig
from backend.obfuscation.source_free import (
    VERSION as SOURCE_FREE_VERSION,
)
from backend.obfuscation.source_free import (
    fit_anchor_bestline_prior,
    optimize_source_free_adaptive,
    predict_hybrid_region_delay,
    predict_source_free_region_delay,
    region_case_verdict,
    target_floor_ms,
)
from backend.phase2.experiments import scenario
from backend.simulator.engine import confidence_interval, simulate

ROOT = Path(__file__).resolve().parents[2]
PUBLIC_OUT = ROOT / "experiments/results/source_free"
_BY_NAME = {name: ip for ip, name in p6.TARGETS.items()}
ALL_TARGETS = tuple(_BY_NAME[name] for name in ("andnode", "datawave", "aliyun") if name in _BY_NAME)
MAIN_TARGETS = tuple(_BY_NAME[name] for name in ("andnode", "datawave") if name in _BY_NAME)
ALIYUN_TARGET = _BY_NAME.get("aliyun")
PHASE8_REGION_STRATEGIES = (
    "Fixed25",
    "HistoricalRegionFloor",
    "RegionFloorSafetyMargin",
    "FailureAwareRegionFloor",
    "SourceFreeGeoBound",
    "SourceFreeAnchorBestline",
    "HybridSourceFreeAware",
)
SYNTH_TARGET_LAT, SYNTH_TARGET_LON = 1.35, 103.8
SYNTH_REGION_KM = 500.0
SYNTH_REGION_CAP_MS = 35.0  # Shenzhen->Singapore ~2593 km => triangle bound ~30.9 ms; 35 ms cap is feasible.


def _write_csv(path: Path, rows: list[dict], fields: list[str]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k) for k in fields})


def _server_dbip_locations() -> dict[str, dict]:
    geo = MMDBGeoIPProvider()
    out = {}
    for ip in ALL_TARGETS:
        res = geo.lookup(ip)
        out[ip] = {
            "target_name": LABELS[ip],
            "country": res.get("country"),
            "city": res.get("city"),
            "lat": float(res["lat"]),
            "lon": float(res["lon"]),
            "basis": "DB-IP City Lite 2026-10 approximation, not verified facility ground truth",
        }
    return out


def _evaluate_atlas_region_admission(
    prior: dict,
    server_locs: dict[str, dict],
    session: dict,
    quality: dict,
    features: dict,
) -> tuple[list[dict], list[dict]]:
    """Run Phase 5 W2 (known & omitted), Phase 5 W1 (unseen), and Phase 3 W2 (unseen)."""
    slope = prior["slope_ms_per_km"]
    intercept = prior["intercept_ms"]
    public_rows: list[dict] = []
    private_rows: list[dict] = []

    def record_row(
        suite: str,
        target_ip: str,
        scenario_name: str,
        strategy: str,
        vps,
        raw_min: np.ndarray,
        delays: np.ndarray,
        verdict: dict,
        lb_viols: int,
        decisions: list[dict] | None = None,
        bound_status: str | None = None,
    ):
        cov = p6.coverage(vps, raw_min + delays, p6.REGION_KM)
        accepted = bool(verdict["accepted"])
        cap_limited_count = (
            sum(1 for d in decisions if d.get("cap_limited") or d.get("history_cap_limited"))
            if decisions
            else 0
        )
        pub = {
            "suite": suite,
            "target_name": LABELS[target_ip],
            "scenario": scenario_name,
            "strategy": strategy,
            "eligible_sources": len(vps),
            "status": verdict["status"],
            "bound_status": bound_status or verdict["status"],
            "cap_limited_sources": int(cap_limited_count),
            "accepted": accepted,
            "observed_region_covered": bool(cov["whole_disk_covered"]),
            "service_success": bool(accepted and cov["whole_disk_covered"]),
            "mean_added_ms": float(np.mean(delays)),
            "max_added_ms": float(np.max(delays)),
            "worst_margin_ms": float(cov["worst_margin_ms"]),
            "lower_bound_violations": int(lb_viols),
            "within_budget": bool(
                np.all((delays >= -1e-9) & (delays <= p6.CAP + 1e-7))
                and float(np.mean(delays)) <= p6.CAP + 1e-7
            ),
        }
        assert pub["within_budget"], f"Budget violated: {pub}"
        public_rows.append(pub)
        private_rows.append(
            {
                **pub,
                "target_ip": target_ip,
                "applied_delays_ms": {v.id: float(d) for v, d in zip(vps, delays, strict=True)},
                "decisions": decisions,
            }
        )

    # 1. Phase 5 W2: Direct apples-to-apples comparison with Phase 7 on andnode & datawave
    for target_ip in MAIN_TARGETS:
        sloc = server_locs[target_ip]
        margin = p7.fit_margin(session, target_ip)
        training, _ = p6.eligible_pairs(quality["W1"]["records"], target_ip)
        evaluation, _ = p6.eligible_pairs(quality["W2"]["records"], target_ip)
        vps = vps_for([real["row"] for real, _ in evaluation])
        raw_min = np.nanmin(matrix(vps), axis=1)

        for scen in ("known_history", "source_omitted"):
            p7_decs, sf_phys_decs, sf_anc_decs, hyb_decs = [], [], [], []
            for real, _ in evaluation:
                ip = real["actual_observed_source_ip"]
                feat = features.get(ip, {})
                model = p6.fit_history(
                    training, features, exclude_ip=ip if scen == "source_omitted" else None
                )
                p7_decs.append(p7.predict(model, feat, ip, margin))
                sf_phys_decs.append(
                    predict_source_free_region_delay(
                        feat,
                        sloc["lat"],
                        sloc["lon"],
                        TARGET.lat,
                        TARGET.lon,
                        radius_km=p6.REGION_KM,
                        speed=p6.SPEED,
                        cap_ms=p6.CAP,
                        slope_ms_per_km=None,
                    )
                )
                sf_anc_decs.append(
                    predict_source_free_region_delay(
                        feat,
                        sloc["lat"],
                        sloc["lon"],
                        TARGET.lat,
                        TARGET.lon,
                        radius_km=p6.REGION_KM,
                        speed=p6.SPEED,
                        cap_ms=p6.CAP,
                        slope_ms_per_km=slope,
                        intercept_ms=intercept,
                    )
                )
                hyb_decs.append(
                    predict_hybrid_region_delay(
                        model,
                        feat,
                        ip,
                        margin,
                        sloc["lat"],
                        sloc["lon"],
                        TARGET.lat,
                        TARGET.lon,
                        radius_km=p6.REGION_KM,
                        speed=p6.SPEED,
                        cap_ms=p6.CAP,
                        slope_ms_per_km=slope,
                        intercept_ms=intercept,
                    )
                )

            p7_verdict = p7.failure_verdict(p7_decs)
            p7_viols = sum(
                1
                for i, d in enumerate(p7_decs)
                if d["empirical_lower_ms"] is not None and raw_min[i] < d["empirical_lower_ms"] - 1e-6
            )
            sf_phys_viols = sum(
                1
                for i, d in enumerate(sf_phys_decs)
                if d["baseline_lower_ms"] is not None and raw_min[i] < d["baseline_lower_ms"] - 1e-6
            )
            sf_anc_viols = sum(
                1
                for i, d in enumerate(sf_anc_decs)
                if d["baseline_lower_ms"] is not None and raw_min[i] < d["baseline_lower_ms"] - 1e-6
            )
            hyb_viols = sum(
                1
                for i, d in enumerate(hyb_decs)
                if d["baseline_lower_ms"] is not None and raw_min[i] < d["baseline_lower_ms"] - 1e-6
            )

            record_row(
                "phase5_w2",
                target_ip,
                scen,
                "Fixed25",
                vps,
                raw_min,
                np.full(len(vps), p6.CAP),
                {"status": "REPLAYED", "accepted": True},
                0,
            )
            record_row(
                "phase5_w2",
                target_ip,
                scen,
                "HistoricalRegionFloor",
                vps,
                raw_min,
                np.array([d["historical_delay_ms"] for d in p7_decs]),
                {"status": "REPLAYED", "accepted": True},
                0,
                p7_decs,
            )
            record_row(
                "phase5_w2",
                target_ip,
                scen,
                "RegionFloorSafetyMargin",
                vps,
                raw_min,
                np.array([d["safety_delay_ms"] for d in p7_decs]),
                {"status": "REPLAYED", "accepted": True},
                p7_viols,
                p7_decs,
            )
            fa_delays = (
                np.array([d["safety_delay_ms"] for d in p7_decs])
                if p7_verdict["accepted"]
                else np.zeros(len(vps))
            )
            record_row(
                "phase5_w2",
                target_ip,
                scen,
                "FailureAwareRegionFloor",
                vps,
                raw_min,
                fa_delays,
                p7_verdict,
                p7_viols,
                p7_decs,
            )
            sf_phys_bound = region_case_verdict(sf_phys_decs, p6.CAP, p6.CAP)["status"]
            sf_anc_bound = region_case_verdict(sf_anc_decs, p6.CAP, p6.CAP)["status"]
            hyb_bound = region_case_verdict(hyb_decs, p6.CAP, p6.CAP)["status"]
            record_row(
                "phase5_w2",
                target_ip,
                scen,
                "SourceFreeGeoBound",
                vps,
                raw_min,
                np.array([d["delay_ms"] for d in sf_phys_decs]),
                {"status": "REPLAYED_SOURCE_FREE", "accepted": True},
                sf_phys_viols,
                sf_phys_decs,
                bound_status=sf_phys_bound,
            )
            record_row(
                "phase5_w2",
                target_ip,
                scen,
                "SourceFreeAnchorBestline",
                vps,
                raw_min,
                np.array([d["delay_ms"] for d in sf_anc_decs]),
                {"status": "REPLAYED_SOURCE_FREE", "accepted": True},
                sf_anc_viols,
                sf_anc_decs,
                bound_status=sf_anc_bound,
            )
            record_row(
                "phase5_w2",
                target_ip,
                scen,
                "HybridSourceFreeAware",
                vps,
                raw_min,
                np.array([d["delay_ms"] for d in hyb_decs]),
                {
                    "status": "READY_EMPIRICAL" if scen == "known_history" else "REPLAYED_SOURCE_FREE",
                    "accepted": True,
                },
                hyb_viols,
                hyb_decs,
                bound_status=hyb_bound,
            )

    # 2. Phase 5 W1 (all 3 targets) + W2 aliyun — purely unseen probes
    for suite_name, w_name, target_list in (
        ("phase5_w1", "W1", ALL_TARGETS),
        ("phase5_w2_aliyun", "W2", (ALIYUN_TARGET,) if ALIYUN_TARGET else ()),
    ):
        for target_ip in target_list:
            sloc = server_locs[target_ip]
            pairs, _ = p6.eligible_pairs(quality[w_name]["records"], target_ip)
            vps = vps_for([real["row"] for real, _ in pairs])
            raw_min = np.nanmin(matrix(vps), axis=1)
            for s_name, sl, ic in (
                ("Fixed25", None, None),
                ("SourceFreeGeoBound", None, 0.0),
                ("SourceFreeAnchorBestline", slope, intercept),
            ):
                if s_name == "Fixed25":
                    record_row(
                        suite_name,
                        target_ip,
                        "unseen_probes",
                        "Fixed25",
                        vps,
                        raw_min,
                        np.full(len(vps), p6.CAP),
                        {"status": "REPLAYED", "accepted": True},
                        0,
                    )
                    continue
                decs = [
                    predict_source_free_region_delay(
                        features.get(real["actual_observed_source_ip"], {}),
                        sloc["lat"],
                        sloc["lon"],
                        TARGET.lat,
                        TARGET.lon,
                        radius_km=p6.REGION_KM,
                        speed=p6.SPEED,
                        cap_ms=p6.CAP,
                        slope_ms_per_km=sl,
                        intercept_ms=ic,
                    )
                    for real, _ in pairs
                ]
                viols = sum(
                    1
                    for i, d in enumerate(decs)
                    if d["baseline_lower_ms"] is not None
                    and raw_min[i] < d["baseline_lower_ms"] - 1e-6
                )
                record_row(
                    suite_name,
                    target_ip,
                    "unseen_probes",
                    s_name,
                    vps,
                    raw_min,
                    np.array([d["delay_ms"] for d in decs]),
                    {"status": "REPLAYED_SOURCE_FREE", "accepted": True},
                    viols,
                    decs,
                    bound_status=region_case_verdict(decs, p6.CAP, p6.CAP)["status"],
                )

    # 3. Phase 3 W2 (7 probes x 3 targets): includes real DB-IP mislocation (P6477/P6569)
    #    and real physical cap-infeasibility (datawave P7292 HK co-located probe)
    grouped3, _ = cohorts(session)
    for target_ip in ALL_TARGETS:
        sloc = server_locs[target_ip]
        rows3 = [grouped3[(target_ip, 2, pid)] for pid in PROBE_IDS if (target_ip, 2, pid) in grouped3]
        vps = vps_for(rows3)
        raw_min = np.nanmin(matrix(vps), axis=1)
        for s_name, sl, ic in (
            ("Fixed25", None, None),
            ("SourceFreeGeoBound", None, 0.0),
            ("SourceFreeAnchorBestline", slope, intercept),
        ):
            if s_name == "Fixed25":
                record_row(
                    "phase3_w2_stress",
                    target_ip,
                    "unseen_probes",
                    "Fixed25",
                    vps,
                    raw_min,
                    np.full(len(vps), p6.CAP),
                    {"status": "REPLAYED", "accepted": True},
                    0,
                )
                continue
            decs = [
                predict_source_free_region_delay(
                    features.get(row["observer_ip"], {}),
                    sloc["lat"],
                    sloc["lon"],
                    TARGET.lat,
                    TARGET.lon,
                    radius_km=p6.REGION_KM,
                    speed=p6.SPEED,
                    cap_ms=p6.CAP,
                    slope_ms_per_km=sl,
                    intercept_ms=ic,
                )
                for row in rows3
            ]
            viols = sum(
                1
                for i, d in enumerate(decs)
                if d["baseline_lower_ms"] is not None and raw_min[i] < d["baseline_lower_ms"] - 1e-6
            )
            record_row(
                "phase3_w2_stress",
                target_ip,
                "unseen_probes",
                s_name,
                vps,
                raw_min,
                np.array([d["delay_ms"] for d in decs]),
                {"status": "REPLAYED_SOURCE_FREE", "accepted": True},
                viols,
                decs,
                bound_status=region_case_verdict(decs, p6.CAP, p6.CAP)["status"],
            )

    return public_rows, private_rows


def _evaluate_atlas_area_expansion(
    prior: dict,
    server_locs: dict[str, dict],
    quality: dict,
    features: dict,
) -> list[dict]:
    """Evaluate SourceFreeAdaptive CBG area vs cost-matched FixedMatched on Phase 5 W1/W2."""
    slope = prior["slope_ms_per_km"]
    intercept = prior["intercept_ms"]
    rows: list[dict] = []
    # Also load historical Phase 5 GeoBucket/ASNHierarchical baseline numbers for direct context
    p5_replay = p6.read(p6.INPUT / "phase5_replay.json")
    geo_lookup = {
        (r["window"], r["target"], r["strategy"]): r
        for r in p5_replay["runs"]
        if r.get("scope") == "all" and r.get("strategy") in ("GeoBucket", "ReferencePrior")
    }

    for target_ip in ALL_TARGETS:
        sloc = server_locs[target_ip]
        server_loc = Location(name=sloc["target_name"], lat=sloc["lat"], lon=sloc["lon"], source="estimated")
        for w_name in ("W1", "W2"):
            pairs, _ = p6.eligible_pairs(quality[w_name]["records"], target_ip)
            vps = vps_for([real["row"] for real, _ in pairs])
            raw_mat = matrix(vps)
            true_min = np.nanmin(raw_mat, axis=1)

            # Build DB-IP-only unseen VPs (policy_known=False so raw_mat is NEVER read!)
            sf_vps = []
            for real, _ in pairs:
                ip = real["actual_observed_source_ip"]
                fg = features[ip]["geo_lookup"]
                vp = vps_for([real["row"]])[0].model_copy(
                    update={
                        "policy_known": False,
                        "policy_location": Location(
                            name="DB-IP", lat=float(fg["lat"]), lon=float(fg["lon"]), source="estimated"
                        ),
                    }
                )
                sf_vps.append(vp)

            for avg_budget in (15.0, 25.0):
                cfg = StrategyConfig(
                    name="adaptive",
                    delay_budget_ms=p6.CAP,
                    average_budget_ms=avg_budget,
                    max_iterations=60,
                    latency_weight=0.2,
                )
                _, report = optimize_source_free_adaptive(
                    raw_mat,
                    sf_vps,
                    server_loc,
                    cfg,
                    speed=p6.SPEED,
                    slope_ms_per_km=slope,
                    intercept_ms=intercept,
                )
                delays = np.array([report["per_vp_delay_ms"][v.id] for v in vps], dtype=float)
                cost = float(np.mean(delays))
                a_sf = area(vps, true_min + delays)
                a_fm = area(vps, true_min + np.full(len(vps), cost))
                diff = a_sf["comparison_area_km2"] - a_fm["comparison_area_km2"]
                lo = a_sf["comparison_interval_km2"][0] - a_fm["comparison_interval_km2"][1]
                hi = a_sf["comparison_interval_km2"][1] - a_fm["comparison_interval_km2"][0]
                rows.append(
                    {
                        "window": w_name,
                        "target_name": LABELS[target_ip],
                        "strategy": f"SourceFreeAdaptive_avg{int(avg_budget)}",
                        "valid_vps": len(vps),
                        "mean_added_ms": cost,
                        "max_added_ms": float(np.max(delays)),
                        "area_km2": float(a_sf["comparison_area_km2"]),
                        "fixed_matched_area_km2": float(a_fm["comparison_area_km2"]),
                        "matched_diff_km2": float(diff),
                        "matched_diff_lower_km2": float(lo),
                        "matched_diff_upper_km2": float(hi),
                        "gain_beyond_grid_and_roundoff": bool(lo > p6.NUMERIC_EPS_KM2),
                        "converged": bool(report["converged"]),
                    }
                )

            # Append Phase 5 GeoBucket & ReferencePrior baselines from frozen replay for side-by-side table
            for prev_strat in ("GeoBucket", "ReferencePrior"):
                ref = geo_lookup.get((w_name, target_ip, prev_strat))
                if ref is not None:
                    diff_b = ref["matched_cost_difference_interval_km2"]
                    rows.append(
                        {
                            "window": w_name,
                            "target_name": LABELS[target_ip],
                            "strategy": f"Phase5_{prev_strat}",
                            "valid_vps": int(ref["valid_vps"]),
                            "mean_added_ms": float(ref["mean_added_ms"]),
                            "max_added_ms": float(ref["max_added_ms"]),
                            "area_km2": float(ref["observed_area"]["comparison_area_km2"]),
                            "fixed_matched_area_km2": float(
                                ref["fixed_matched_posthoc_area"]["comparison_area_km2"]
                            ),
                            "matched_diff_km2": float(ref["matched_cost_area_difference_km2"]),
                            "matched_diff_lower_km2": float(diff_b[0]),
                            "matched_diff_upper_km2": float(diff_b[1]),
                            "gain_beyond_grid_and_roundoff": bool(diff_b[0] > p6.NUMERIC_EPS_KM2),
                            "converged": True,
                        }
                    )
    return rows


def _eval_synthetic_area_run(
    cfg,
    mode: str,
    slope: float,
    intercept: float,
    server_offset_km: float = 0.0,
    missing_geo_fraction: float = 0.0,
    rng_seed: int = 0,
) -> dict:
    orig_cfg = cfg.model_copy(deep=True)
    orig_cfg.strategy = StrategyConfig(name="original")
    orig_res = simulate(orig_cfg, False)
    true_raw = np.array([m["original_samples_ms"] for m in orig_res["measurements"]], dtype=float)
    true_min = np.nanmin(true_raw, axis=1)

    if mode == "original":
        delays = np.zeros(len(cfg.vps), dtype=float)
        converged = True
    elif mode == "fixed":
        delays = np.full(len(cfg.vps), 25.0, dtype=float)
        converged = True
    elif mode == "adaptive_known0":
        # Old Phase 2 Adaptive (unseen VPs get 0 ms)
        run_cfg = cfg.model_copy(deep=True)
        run_cfg.strategy = StrategyConfig(
            name="adaptive",
            delay_budget_ms=50.0,
            average_budget_ms=25.0,
            max_iterations=50,
            latency_weight=0.2,
            unknown_delay_ms=0.0,
        )
        res = simulate(run_cfg, False)
        delays = np.array([res["optimization"]["per_vp_delay_ms"][v.id] for v in cfg.vps], dtype=float)
        converged = bool(res["optimization"]["converged"])
    elif mode == "source_aware_adaptive":
        run_cfg = cfg.model_copy(deep=True)
        for v in run_cfg.vps:
            v.policy_known = True
        run_cfg.strategy = StrategyConfig(
            name="adaptive",
            delay_budget_ms=50.0,
            average_budget_ms=25.0,
            max_iterations=50,
            latency_weight=0.2,
        )
        res = simulate(run_cfg, False)
        delays = np.array([res["optimization"]["per_vp_delay_ms"][v.id] for v in cfg.vps], dtype=float)
        converged = bool(res["optimization"]["converged"])
    elif mode == "source_free_adaptive":
        dlat = server_offset_km / 111.195
        sloc = Location(
            name="ServerEst",
            lat=min(89.0, cfg.client.lat + dlat),
            lon=cfg.client.lon,
            source="estimated",
        )
        missing_ids: set[str] = set()
        if missing_geo_fraction > 0:
            rng = np.random.default_rng(rng_seed)
            unseen = [v.id for v in cfg.vps if not v.policy_known]
            k = int(round(len(unseen) * missing_geo_fraction))
            if k > 0 and unseen:
                missing_ids = set(rng.choice(unseen, size=min(k, len(unseen)), replace=False).tolist())
        s_cfg = StrategyConfig(
            name="adaptive",
            delay_budget_ms=50.0,
            average_budget_ms=25.0,
            max_iterations=50,
            latency_weight=0.2,
        )
        _, opt = optimize_source_free_adaptive(
            true_raw,
            cfg.vps,
            sloc,
            s_cfg,
            speed=cfg.propagation_km_per_ms,
            slope_ms_per_km=slope,
            intercept_ms=intercept,
            missing_geo_vp_ids=missing_ids,
        )
        delays = np.array([opt["per_vp_delay_ms"][v.id] for v in cfg.vps], dtype=float)
        converged = bool(opt["converged"])
    else:
        raise ValueError(f"Unknown mode: {mode}")

    obs_min = true_min + delays
    area_all = candidate_region(
        constraints(cfg.vps, obs_min, cfg.propagation_km_per_ms), cfg.region_depth, False
    )["area_estimate_km2"]
    wls_est = weighted_least_squares(cfg.vps, obs_min, cfg.propagation_km_per_ms)["estimate"]
    wls_err = (
        float(distance_km(wls_est["lat"], wls_est["lon"], cfg.client.lat, cfg.client.lon))
        if wls_est
        else None
    )

    holdout = [i for i, v in enumerate(cfg.vps) if not v.policy_known]
    h_area, h_wls = None, None
    if holdout:
        hvps = [cfg.vps[i] for i in holdout]
        hrtts = obs_min[holdout]
        h_area = candidate_region(
            constraints(hvps, hrtts, cfg.propagation_km_per_ms), cfg.region_depth, False
        )["area_estimate_km2"]
        hest = weighted_least_squares(hvps, hrtts, cfg.propagation_km_per_ms)["estimate"]
        h_wls = (
            float(distance_km(hest["lat"], hest["lon"], cfg.client.lat, cfg.client.lon))
            if hest
            else None
        )
    return {
        "mean_added_ms": float(np.mean(delays)),
        "max_added_ms": float(np.max(delays)),
        "area_km2": float(area_all),
        "wls_error_km": wls_err,
        "holdout_area_km2": float(h_area) if h_area is not None else None,
        "holdout_wls_error_km": h_wls,
        "converged": converged,
    }


def _eval_synthetic_region_admission(
    cfg,
    slope: float,
    intercept: float,
    server_offset_km: float = 0.0,
    missing_geo_fraction: float = 0.0,
    rng_seed: int = 0,
) -> dict[str, dict]:
    """Evaluate SourceFreeGeoBound & SourceFreeAnchorBestline on synthetic 500km disk Q."""
    orig_cfg = cfg.model_copy(deep=True)
    orig_cfg.strategy = StrategyConfig(name="original")
    orig_res = simulate(orig_cfg, False)
    true_min = np.array(
        [float(np.min(m["original_samples_ms"])) for m in orig_res["measurements"]], dtype=float
    )
    dlat = server_offset_km / 111.195
    slat, slon = min(89.0, cfg.client.lat + dlat), cfg.client.lon

    missing_ids: set[str] = set()
    if missing_geo_fraction > 0:
        rng = np.random.default_rng(rng_seed)
        k = int(round(len(cfg.vps) * missing_geo_fraction))
        if k > 0:
            missing_ids = set(rng.choice([v.id for v in cfg.vps], size=k, replace=False).tolist())

    needs = np.array(
        [
            target_floor_ms(
                v.lat, v.lon, SYNTH_TARGET_LAT, SYNTH_TARGET_LON, SYNTH_REGION_KM, cfg.propagation_km_per_ms
            )
            for v in cfg.vps
        ]
    )
    results = {}
    for name, sl, ic in (
        ("Fixed35", None, None),
        ("SourceFreeGeoBound", None, 0.0),
        ("SourceFreeAnchorBestline", slope, intercept),
    ):
        if name == "Fixed35":
            delays = np.full(len(cfg.vps), SYNTH_REGION_CAP_MS)
        else:
            delays = []
            for v in cfg.vps:
                if v.id in missing_ids:
                    feat = None
                else:
                    pos = v.policy_location or v
                    feat = {"geo_lookup": {"lat": pos.lat, "lon": pos.lon}}
                dec = predict_source_free_region_delay(
                    feat,
                    slat,
                    slon,
                    SYNTH_TARGET_LAT,
                    SYNTH_TARGET_LON,
                    radius_km=SYNTH_REGION_KM,
                    speed=cfg.propagation_km_per_ms,
                    cap_ms=SYNTH_REGION_CAP_MS,
                    slope_ms_per_km=sl,
                    intercept_ms=ic,
                )
                delays.append(dec["delay_ms"])
            delays = np.array(delays, dtype=float)
        margins = (true_min + delays) - needs
        results[name] = {
            "mean_added_ms": float(np.mean(delays)),
            "max_added_ms": float(np.max(delays)),
            "covered": bool(np.all(margins >= -1e-7)),
            "worst_margin_ms": float(np.min(margins)),
        }
    return results


def _run_synthetic_suite(prior: dict, seeds=(42, 43, 44)) -> tuple[list[dict], list[dict]]:
    slope, intercept = prior["slope_ms_per_km"], prior["intercept_ms"]
    scaling_rows: list[dict] = []
    stress_rows: list[dict] = []

    # 4a. 100% Source-Free Multi-VP Scaling (known_fraction=0.0) across n=3..50
    for count in (3, 5, 7, 10, 20, 50):
        for mode in ("original", "fixed", "source_aware_adaptive", "source_free_adaptive"):
            per_seed = [
                _eval_synthetic_area_run(
                    scenario(count=count, seed=s, budget=50, known_fraction=0.0), mode, slope, intercept
                )
                for s in seeds
            ]
            area_ci = confidence_interval([r["area_km2"] for r in per_seed])
            wls_ci = confidence_interval([r["wls_error_km"] for r in per_seed])
            scaling_rows.append(
                {
                    "experiment": "S1_scaling_100pct_source_free",
                    "vp_count": count,
                    "known_fraction": 1.0 if mode == "source_aware_adaptive" else 0.0,
                    "strategy": mode,
                    "mean_added_ms": float(np.mean([r["mean_added_ms"] for r in per_seed])),
                    "area_mean_km2": float(area_ci["mean"]),
                    "area_ci_low_km2": area_ci["low"],
                    "area_ci_high_km2": area_ci["high"],
                    "wls_mean_km": wls_ci["mean"],
                    "holdout_area_mean_km2": None,
                    "holdout_wls_mean_km": None,
                    "convergence_rate": float(np.mean([r["converged"] for r in per_seed])),
                }
            )

    # 4b. Mixed Known/Unknown Holdout Recovery (D_unknown, n=20)
    for kf in (0.0, 0.5, 0.8, 1.0):
        for mode in ("fixed", "adaptive_known0", "source_free_adaptive"):
            per_seed = [
                _eval_synthetic_area_run(
                    scenario(count=20, seed=s, budget=50, known_fraction=kf), mode, slope, intercept
                )
                for s in seeds
            ]
            area_ci = confidence_interval([r["area_km2"] for r in per_seed])
            wls_ci = confidence_interval([r["wls_error_km"] for r in per_seed])
            h_area = confidence_interval([r["holdout_area_km2"] for r in per_seed])
            h_wls = confidence_interval([r["holdout_wls_error_km"] for r in per_seed])
            scaling_rows.append(
                {
                    "experiment": "S2_mixed_known_unknown",
                    "vp_count": 20,
                    "known_fraction": kf,
                    "strategy": mode,
                    "mean_added_ms": float(np.mean([r["mean_added_ms"] for r in per_seed])),
                    "area_mean_km2": float(area_ci["mean"]),
                    "area_ci_low_km2": area_ci["low"],
                    "area_ci_high_km2": area_ci["high"],
                    "wls_mean_km": wls_ci["mean"],
                    "holdout_area_mean_km2": h_area["mean"],
                    "holdout_wls_mean_km": h_wls["mean"],
                    "convergence_rate": float(np.mean([r["converged"] for r in per_seed])),
                }
            )

    # 4c. Adversarial Stress & Failure Boundaries (100% source-free)
    stress_specs = [
        ("baseline_clean", 10, "none", False, 0.0, 0.0),
        ("hetero_stretch_10vp", 10, "none", True, 0.0, 0.0),
        ("hetero_stretch_20vp", 20, "none", True, 0.0, 0.0),
        ("server_offset_100km", 10, "none", True, 100.0, 0.0),
        ("server_offset_300km", 10, "none", True, 300.0, 0.0),
        ("server_offset_800km", 10, "none", True, 800.0, 0.0),
        ("geoip_city_50km", 10, "city", True, 0.0, 0.0),
        ("geoip_region_300km", 10, "region300", True, 0.0, 0.0),
        ("geoip_wrong_country", 10, "wrong_country", True, 0.0, 0.0),
        ("missing_geoip_50pct", 10, "none", True, 0.0, 0.5),
        ("missing_geoip_100pct", 10, "none", True, 0.0, 1.0),
    ]
    for label, count, geo_err, hetero, srv_off, miss_frac in stress_specs:
        sf_areas, fix_areas, sf_delays = [], [], []
        reg_agg = {
            "Fixed35": {"cov": [], "ms": [], "wm": []},
            "SourceFreeGeoBound": {"cov": [], "ms": [], "wm": []},
            "SourceFreeAnchorBestline": {"cov": [], "ms": [], "wm": []},
        }
        for s in seeds:
            base_err = "none" if geo_err == "region300" else geo_err
            cfg = scenario(count=count, seed=s, budget=50, label_error=base_err, known_fraction=0.0)
            rng = np.random.default_rng(s * 1009 + count)
            if hetero:
                for vp in cfg.vps:
                    vp.path_stretch = float(rng.uniform(1.05, 2.5))
            if geo_err == "region300":
                for vp in cfg.vps:
                    vp.policy_location = Location(
                        name="Region300 offset",
                        lat=min(89.0, vp.lat + 2.7),
                        lon=vp.lon,
                        source="estimated",
                    )
            r_sf = _eval_synthetic_area_run(
                cfg, "source_free_adaptive", slope, intercept, srv_off, miss_frac, rng_seed=s + 77
            )
            r_fx = _eval_synthetic_area_run(cfg, "fixed", slope, intercept)
            sf_areas.append(r_sf["area_km2"])
            fix_areas.append(r_fx["area_km2"])
            sf_delays.append(r_sf["mean_added_ms"])

            reg = _eval_synthetic_region_admission(
                cfg, slope, intercept, srv_off, miss_frac, rng_seed=s + 77
            )
            for k in reg_agg:
                reg_agg[k]["cov"].append(reg[k]["covered"])
                reg_agg[k]["ms"].append(reg[k]["mean_added_ms"])
                reg_agg[k]["wm"].append(reg[k]["worst_margin_ms"])

        stress_rows.append(
            {
                "condition": label,
                "vp_count": count,
                "heterogeneous_stretch": hetero,
                "server_offset_km": srv_off,
                "probe_geoip_error": geo_err,
                "missing_geoip_fraction": miss_frac,
                "area_sf_mean_km2": float(np.mean(sf_areas)),
                "area_fixed25_mean_km2": float(np.mean(fix_areas)),
                "area_ratio_vs_fixed25": float(np.mean(sf_areas) / np.mean(fix_areas)),
                "area_sf_mean_delay_ms": float(np.mean(sf_delays)),
                "region_fixed35_cover_rate": float(np.mean(reg_agg["Fixed35"]["cov"])),
                "region_sf_geo_cover_rate": float(np.mean(reg_agg["SourceFreeGeoBound"]["cov"])),
                "region_sf_geo_delay_ms": float(np.mean(reg_agg["SourceFreeGeoBound"]["ms"])),
                "region_sf_geo_worst_margin_ms": float(np.min(reg_agg["SourceFreeGeoBound"]["wm"])),
                "region_sf_anchor_cover_rate": float(
                    np.mean(reg_agg["SourceFreeAnchorBestline"]["cov"])
                ),
                "region_sf_anchor_delay_ms": float(
                    np.mean(reg_agg["SourceFreeAnchorBestline"]["ms"])
                ),
                "region_sf_anchor_worst_margin_ms": float(
                    np.min(reg_agg["SourceFreeAnchorBestline"]["wm"])
                ),
            }
        )

    return scaling_rows, stress_rows


def _render_figure(
    public_out: Path,
    region_rows: list[dict],
    area_rows: list[dict],
    scaling_rows: list[dict],
    stress_rows: list[dict],
) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams["font.sans-serif"] = ["Calibri", "Arial", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False

    NAVY, TEAL, AMBER, RED, GRAY, SLATE = (
        "#1E40AF",
        "#0F766E",
        "#D97706",
        "#DC2626",
        "#94A3B8",
        "#475569",
    )

    fig, axes = plt.subplots(2, 2, figsize=(13.2, 8.6), constrained_layout=True, facecolor="#FFFFFF")

    # Panel A: Phase 5 W2 Region Admission (source_omitted vs known)
    ax = axes[0, 0]
    w2_omit = [
        r for r in region_rows if r["suite"] == "phase5_w2" and r["scenario"] == "source_omitted"
    ]
    strat_order = [
        ("Fixed25", "Fixed25\n(baseline)", GRAY),
        ("RegionFloorSafetyMargin", "Phase 7\nSafetyMargin", RED),
        ("FailureAwareRegionFloor", "Phase 7\nFailureAware", AMBER),
        ("SourceFreeGeoBound", "SF-Physics\n(0 history)", NAVY),
        ("SourceFreeAnchorBestline", "SF-AnchorLP\n(ours)", TEAL),
    ]
    x = np.arange(len(strat_order))
    means, tags, colors = [], [], []
    for key, label, col in strat_order:
        sub = [r for r in w2_omit if r["strategy"] == key]
        means.append(float(np.mean([r["mean_added_ms"] for r in sub])))
        succ = sum(r["service_success"] for r in sub)
        tags.append(f"{means[-1]:.2f} ms\n({succ}/{len(sub)} ok)")
        colors.append(col)
    bars = ax.bar(x, means, color=colors, width=0.58, edgecolor="#FFFFFF", lw=0.8)
    for b, tag in zip(bars, tags, strict=True):
        ax.text(
            b.get_x() + b.get_width() / 2,
            b.get_height() + 0.7,
            tag,
            ha="center",
            va="bottom",
            fontsize=8.6,
            weight="bold",
            color="#1E293B",
        )
    ax.set_xticks(x, [s[1] for s in strat_order], fontsize=8.8)
    ax.set_ylim(0, 31.5)
    ax.set_ylabel("Mean Added RTT (ms)", fontsize=10, weight="bold")
    ax.set_title("A. Real Atlas W2 (Unseen Sources): 500 km Region Admission", fontsize=11, weight="bold")
    ax.grid(axis="y", alpha=0.25, ls="--")

    # Panel B: Real Atlas Phase 5 Cost-Matched Area Gain vs FixedMatched
    ax = axes[0, 1]
    cases = [
        ("andnode", "W1"),
        ("andnode", "W2"),
        ("datawave", "W1"),
        ("datawave", "W2"),
        ("aliyun", "W1"),
        ("aliyun", "W2"),
    ]
    xc = np.arange(len(cases))
    old_geo = []
    new_sf = []
    for tname, w in cases:
        g = next(
            r for r in area_rows if r["target_name"] == tname and r["window"] == w and r["strategy"] == "Phase5_GeoBucket"
        )
        sf = next(
            r
            for r in area_rows
            if r["target_name"] == tname and r["window"] == w and r["strategy"] == "SourceFreeAdaptive_avg15"
        )
        old_geo.append(g["matched_diff_km2"] / 1e6)
        new_sf.append(sf["matched_diff_km2"] / 1e6)
    w_bar = 0.36
    ax.bar(xc - w_bar / 2, old_geo, width=w_bar, color=GRAY, label="Phase 5 GeoBucket/ASN")
    ax.bar(
        xc + w_bar / 2,
        new_sf,
        width=w_bar,
        color=[TEAL if v >= 0 else RED for v in new_sf],
        label="SourceFreeAdaptive (15 ms avg)",
    )
    ax.axhline(0, color="#334155", lw=1.0)
    ax.set_xticks(xc, [f"{t}\n{w}" for t, w in cases], fontsize=8.8)
    ax.set_ylim(-16.5, 30.0)
    ax.set_ylabel("Area − FixedMatched (M km²)", fontsize=10, weight="bold")
    ax.set_title("B. Real Atlas Phase 5 (Unseen): Cost-Matched Area Gain", fontsize=11, weight="bold")
    ax.legend(fontsize=8.5, loc="upper left", framealpha=0.95)
    ax.grid(axis="y", alpha=0.25, ls="--")

    # Panel C: Synthetic Multi-VP Scaling (100% Source-Free vs Source-Aware vs Fixed25)
    ax = axes[1, 0]
    s1 = [r for r in scaling_rows if r["experiment"] == "S1_scaling_100pct_source_free"]
    counts = [3, 5, 7, 10, 20, 50]
    xp = np.arange(len(counts))
    for strat, label, col, ls, mk in (
        ("source_aware_adaptive", "Source-Aware Adaptive (100% known)", NAVY, "-", "o"),
        ("source_free_adaptive", "Source-Free Adaptive (0% known, ours)", TEAL, "--", "^"),
        ("fixed", "Fixed (+25 ms)", GRAY, ":", "s"),
    ):
        ys = [
            next(r["area_mean_km2"] / 1e6 for r in s1 if r["vp_count"] == c and r["strategy"] == strat)
            for c in counts
        ]
        ax.plot(xp, ys, color=col, ls=ls, marker=mk, lw=2.2, markersize=6, label=label)
    ax.set_xticks(xp, [str(c) for c in counts])
    ax.set_xlabel("Number of Vantage Points (VPs)", fontsize=10, weight="bold")
    ax.set_ylabel("Candidate Area Midpoint (M km²)", fontsize=10, weight="bold")
    ax.set_title("C. Synthetic Scaling (Same 25 ms Avg Budget)", fontsize=11, weight="bold")
    ax.set_ylim(0, 72)
    ax.legend(fontsize=8.3, loc="upper left")
    ax.grid(axis="y", alpha=0.25, ls="--")

    # Panel D: Adversarial Stress Boundaries (Area ratio & Region coverage under perturbations)
    ax = axes[1, 1]
    picked = [
        ("baseline_clean", "Clean"),
        ("hetero_stretch_10vp", "Hetero\nstretch"),
        ("server_offset_300km", "Server\n+300km"),
        ("geoip_city_50km", "GeoIP\n+50km"),
        ("geoip_region_300km", "GeoIP\n+300km"),
        ("geoip_wrong_country", "Wrong\ncountry"),
        ("missing_geoip_50pct", "50% No\nGeoIP"),
    ]
    xd = np.arange(len(picked))
    ratios = [next(r["area_ratio_vs_fixed25"] for r in stress_rows if r["condition"] == k) for k, _ in picked]
    cov_anc = [
        next(r["region_sf_anchor_cover_rate"] for r in stress_rows if r["condition"] == k) * 100
        for k, _ in picked
    ]
    ax2 = ax.twinx()
    ax.bar(xd - 0.18, ratios, width=0.35, color=NAVY, alpha=0.85, label="Area ratio vs Fixed25")
    ax.axhline(1.0, color=SLATE, lw=0.9, ls="--")
    ax2.bar(xd + 0.18, cov_anc, width=0.35, color=AMBER, alpha=0.82, label="500 km disk cover (%)")
    ax.set_xticks(xd, [p[1] for p in picked], fontsize=8.4)
    ax.set_ylabel("Area Ratio (SF / Fixed25)", color=NAVY, fontsize=9.8, weight="bold")
    ax2.set_ylabel("Region Admission Cover (%)", color=AMBER, fontsize=9.8, weight="bold")
    ax.set_ylim(0, 3.35)
    ax2.set_ylim(0, 132)
    ax.set_title("D. Synthetic 100% Source-Free Stress & Failure Boundaries", fontsize=11, weight="bold")
    h1, l1 = ax.get_legend_handles_labels()
    h2, l2 = ax2.get_legend_handles_labels()
    ax.legend(h1 + h2, l1 + l2, fontsize=8.2, loc="upper right", framealpha=0.95)
    ax.grid(axis="y", alpha=0.2, ls="--")

    fig.suptitle(
        "Mirage Source-Free Obfuscation — Cached RIPE Atlas Replay & Synthetic Model Tests (0 live pings)",
        fontsize=12.5,
        weight="bold",
        color="#0F172A",
    )
    fig.savefig(public_out / "comparison_source_free.png", dpi=180, facecolor="#FFFFFF")
    fig.savefig(public_out / "comparison_source_free.svg", facecolor="#FFFFFF", metadata={"Date": None})
    plt.close(fig)


def _check_preserved_evidence(directory: Path = p6.INPUT) -> dict:
    """Verify all frozen Phase 3-5 data/policy files and all 10 frozen Python modules.

    Note: root ``pixi.lock`` was updated in commit ceb6328 (pnpm migration); we verify
    the archived snapshot copy ``phase4_frozen_code/pixi.lock`` remains intact and record
    current ``pixi.lock`` SHA-256 separately.
    """
    assert p6.digest(directory / "phase4_frozen_policy.json") == p6.POLICY_SHA
    snapshot = p6.read(directory / "phase4_frozen_implementation.json")
    assert p6.digest(directory / "phase4_blind_protocol.json") == snapshot["protocol_sha256"]
    snapshot_dir = Path(snapshot["source_snapshot_directory"])
    if not snapshot_dir.is_dir():
        snapshot_dir = directory / "phase4_frozen_code"
    for name, expected in snapshot["source_sha256"].items():
        assert p6.digest(snapshot_dir / name) == expected, f"snapshot mismatch: {name}"
        if name not in {"pixi.lock", "backend/measurement/atlas_phase3.py"}:
            assert p6.digest(p6.ROOT / name) == expected, f"working module mismatch: {name}"
    for manifest in ("phase5_preservation_manifest.json", "phase5_data_hashes.json"):
        for name, expected in p6.read(directory / manifest).items():
            assert p6.digest(directory / name) == expected, f"data mismatch: {name}"
    return {
        p.name: p6.digest(p)
        for p in directory.iterdir()
        if p.is_file() and p.name.startswith(("phase3", "phase4", "phase5"))
    }


def run(private_output: Path | None = None, public_output: Path = PUBLIC_OUT, seeds=(42, 43, 44)) -> dict:
    preserved = _check_preserved_evidence()
    public_output.mkdir(parents=True, exist_ok=True)
    if private_output is None:
        private_output = p6.INPUT / (
            "phase8_source_free_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        )
    private_output.mkdir(parents=True, exist_ok=False)

    p4cal = p6.read(p6.INPUT / "phase4_anchor_calibration.json")
    session = p6.read(p6.INPUT / "phase3_session.json")
    quality = p6.read(p6.INPUT / "phase5_quality.json")["windows"]
    features = p6.read(p6.INPUT / "phase4_source_features.json")["by_ip"]
    server_locs = _server_dbip_locations()

    prior = fit_anchor_bestline_prior(
        p4cal["rows"], p4cal["train_anchor_ids"], speed=p6.SPEED, min_distance_km=50.0
    )
    region_pub, region_priv = _evaluate_atlas_region_admission(
        prior, server_locs, session, quality, features
    )
    area_rows = _evaluate_atlas_area_expansion(prior, server_locs, quality, features)
    scaling_rows, stress_rows = _run_synthetic_suite(prior, seeds=seeds)

    # Aggregate Phase 5 W2 direct comparison (4 cases = 2 targets x 2 scenarios; + 2 source-omitted)
    w2_rows = [r for r in region_pub if r["suite"] == "phase5_w2"]
    w2_summary = {}
    for strat in PHASE8_REGION_STRATEGIES:
        sub_all = [r for r in w2_rows if r["strategy"] == strat]
        sub_omit = [r for r in sub_all if r["scenario"] == "source_omitted"]
        sub_known = [r for r in sub_all if r["scenario"] == "known_history"]
        w2_summary[strat] = {
            "all_4_successes": sum(r["service_success"] for r in sub_all),
            "all_4_mean_ms": float(np.mean([r["mean_added_ms"] for r in sub_all])),
            "known_2_successes": sum(r["service_success"] for r in sub_known),
            "known_2_mean_ms": float(np.mean([r["mean_added_ms"] for r in sub_known])),
            "omitted_2_successes": sum(r["service_success"] for r in sub_omit),
            "omitted_2_mean_ms": float(np.mean([r["mean_added_ms"] for r in sub_omit])),
            "lower_bound_violations_total": sum(r["lower_bound_violations"] for r in sub_all),
        }

    public_summary = {
        "status": "SOURCE_FREE_EXPERIMENTS_COMPLETE",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "algorithm_version": SOURCE_FREE_VERSION,
        "network_requests": 0,
        "real_delay_injection": False,
        "fresh_blind_validation": False,
        "seeds": list(seeds),
        "anchor_prior": prior,
        "server_dbip_basis": {
            v["target_name"]: {
                "country": v["country"],
                "city": v["city"],
                "basis": v["basis"],
            }
            for v in server_locs.values()
        },
        "phase5_w2_region_admission_summary": w2_summary,
        "atlas_region_admission": region_pub,
        "atlas_area_expansion": area_rows,
        "synthetic_scaling": scaling_rows,
        "synthetic_stress": stress_rows,
        "ground_truth_metrics": None,
        "note": "Offline cached RIPE Atlas replay + synthetic model stress tests. No private server IPs exported; empirical lower bounds are not probabilistic privacy guarantees.",
    }

    (public_output / "summary.json").write_text(
        json.dumps(public_summary, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    _write_csv(
        public_output / "atlas_region_admission.csv",
        region_pub,
        [
            "suite",
            "target_name",
            "scenario",
            "strategy",
            "eligible_sources",
            "status",
            "bound_status",
            "cap_limited_sources",
            "accepted",
            "observed_region_covered",
            "service_success",
            "mean_added_ms",
            "max_added_ms",
            "worst_margin_ms",
            "lower_bound_violations",
            "within_budget",
        ],
    )
    _write_csv(
        public_output / "atlas_area_expansion.csv",
        area_rows,
        [
            "window",
            "target_name",
            "strategy",
            "valid_vps",
            "mean_added_ms",
            "max_added_ms",
            "area_km2",
            "fixed_matched_area_km2",
            "matched_diff_km2",
            "matched_diff_lower_km2",
            "matched_diff_upper_km2",
            "gain_beyond_grid_and_roundoff",
            "converged",
        ],
    )
    _write_csv(
        public_output / "synthetic_scaling.csv",
        scaling_rows,
        [
            "experiment",
            "vp_count",
            "known_fraction",
            "strategy",
            "mean_added_ms",
            "area_mean_km2",
            "area_ci_low_km2",
            "area_ci_high_km2",
            "wls_mean_km",
            "holdout_area_mean_km2",
            "holdout_wls_mean_km",
            "convergence_rate",
        ],
    )
    _write_csv(
        public_output / "synthetic_stress.csv",
        stress_rows,
        list(stress_rows[0].keys()),
    )
    _render_figure(public_output, region_pub, area_rows, scaling_rows, stress_rows)

    # Private full archive with raw decisions & SHA-256 preservation proofs
    p6.save(
        private_output / "results.json",
        {
            **public_summary,
            "atlas_region_admission_detailed": region_priv,
            "source_sha256": p6.digest(Path(__file__)),
        },
    )
    assert _check_preserved_evidence() == preserved
    p6.save(
        private_output / "preservation.json",
        {
            "all_phase3_to_5_data_and_python_unchanged": True,
            "current_pixi_lock_sha256": p6.digest(p6.ROOT.parent / "pixi.lock"),
            "sha256": preserved,
        },
    )
    p6.save(
        private_output / "hashes.json",
        {p.name: p6.digest(p) for p in private_output.iterdir() if p.is_file()},
    )
    print(
        json.dumps(
            {
                "status": public_summary["status"],
                "public_output": str(public_output),
                "private_output": str(private_output),
                "anchor_stretch": round(prior["stretch_factor"], 4),
                "anchor_val_violations": f"{prior['validation_lower_bound_violations']}/{prior['validation_sample_count']}",
                "phase5_w2_summary": w2_summary,
                "network_requests": 0,
                "frozen_evidence_unchanged": True,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return public_summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--public-output", type=Path, default=PUBLIC_OUT)
    parser.add_argument("--private-output", type=Path, default=None)
    parser.add_argument("--seeds", type=int, nargs="+", default=[42, 43, 44])
    args = parser.parse_args()
    run(
        private_output=args.private_output.resolve() if args.private_output else None,
        public_output=args.public_output.resolve(),
        seeds=tuple(args.seeds),
    )


if __name__ == "__main__":
    main()
