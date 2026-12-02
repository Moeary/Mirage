"""Small course-paper experiment: historical margins and region admission warnings.

Cache only. No Atlas/network calls, current-RTT policy inputs, or privacy guarantee.
"""

import argparse
import csv
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from backend.measurement import atlas_phase6 as p6
from backend.measurement.atlas_phase3 import TRAIN_IDS, cohorts, matrix, values, vps_for

TARGETS = {ip: name for ip, name in p6.TARGETS.items() if name in {"andnode", "datawave"}}
STRATEGIES = ("Fixed25", "HistoricalRegionFloor", "RegionFloorSafetyMargin", "FailureAwareRegionFloor")


def fit_margin(session, target):
    """Only old Phase3 W1->W2 and five old training sources; never Phase5 W2."""
    grouped, _ = cohorts(session)
    transitions = []
    for probe in TRAIN_IDS:
        previous, later = grouped.get((target, 0, probe)), grouped.get((target, 1, probe))
        if previous is None or later is None or min(len(values(previous)), len(values(later))) < 3:
            continue
        a, b = min(values(previous)), min(values(later))
        transitions.append({"probe": probe, "previous_min_ms": a, "later_min_ms": b,
                            "downward_drop_ms": max(0.0, a - b),
                            "previous_timestamp": previous["finished_at"], "later_timestamp": later["finished_at"]})
    return {"margin_ms": max((r["downward_drop_ms"] for r in transitions), default=0.0),
            "transition_count": len(transitions), "transitions": transitions,
            "rule": "maximum positive downward min-RTT change in old Phase3 windows0/1 training sources",
            "empirical_only": True, "confidence_guarantee": False, "calibration_gap_seconds": 900}


def predict(model, feature, source_ip, margin):
    history = p6.predict_delay(model, "HistoryRegion500Floor", source_ip, feature)
    baseline = history.get("baseline_estimate_ms")
    desired = history.get("desired_floor_ms")
    if baseline is None or desired is None:
        required, lower = None, None
        proposal = history["delay_ms"]
    else:
        lower = max(0.0, baseline - margin["margin_ms"])
        required = max(0.0, desired - lower)
        proposal = min(p6.CAP, required)
    reliable_for_empirical_advice = history["bucket"] == "exact_ip" and desired is not None and margin["transition_count"] >= 2
    return {"historical_delay_ms": history["delay_ms"], "safety_delay_ms": proposal,
            "required_under_empirical_bound_ms": required, "empirical_lower_ms": lower,
            "margin_ms": margin["margin_ms"], "bucket": history["bucket"],
            "advice_evidence_available": reliable_for_empirical_advice,
            "history_cap_limited": required is not None and required > p6.CAP,
            "current_rtt_used": False, "confidence_guarantee": False, "history": history}


def failure_verdict(decisions, mean_budget=p6.CAP, source_cap=p6.CAP):
    """Reject unknown evidence first; infeasibility is conditional on empirical bounds."""
    if any(not d["advice_evidence_available"] for d in decisions):
        return {"status": "UNCERTAIN", "reason": "unknown source or missing history/coordinates/calibration",
                "accepted": False, "confidence_guarantee": False}
    required = [d["required_under_empirical_bound_ms"] for d in decisions]
    if any(x is None for x in required):
        return {"status": "UNCERTAIN", "reason": "no empirical lower estimate", "accepted": False, "confidence_guarantee": False}
    if max(required) > source_cap + 1e-7 or float(np.mean(required)) > mean_budget + 1e-7:
        return {"status": "INFEASIBLE_UNDER_EMPIRICAL_BOUND", "reason": "per-source cap or mean budget exceeded by conditional requirement",
                "accepted": False, "confidence_guarantee": False}
    return {"status": "READY_EMPIRICAL", "reason": "known history and budget fit; no probabilistic guarantee",
            "accepted": True, "confidence_guarantee": False}


def summarize_detection(source_records, case_records):
    def count(records):
        bins = Counter()
        for r in records:
            warned, failed = not r["accepted"], not r["counterfactual_safety_covered"]
            bins["TP" if warned and failed else "FP" if warned else "FN" if failed else "TN"] += 1
        return {k: bins[k] for k in ["TP", "FP", "FN", "TN"]}
    return {"source_constraint": count(source_records), "whole_region_case": count(case_records),
            "definition": "warning vs failure of the un-rejected safety proposal on the same observed RTT",
            "warnings_are_uncertainty_not_asserted_failures": True}


def run(output):
    preserved = p6.preserve_check()
    output.mkdir(parents=True, exist_ok=False)
    specification = {"prepared_at": datetime.now(timezone.utc).isoformat(), "source_sha256": p6.digest(Path(__file__)),
                     "target_names": list(TARGETS.values()), "strategies": STRATEGIES,
                     "region_radius_km": p6.REGION_KM, "speed_km_per_ms": p6.SPEED,
                     "source_cap_ms": p6.CAP, "mean_budget_ms": p6.CAP,
                     "margin_fit": "old Phase3 windows0/1, TRAIN_IDS only, maximum downward min-RTT change",
                     "baseline_fit": "Phase5 W1", "evaluation": "Phase5 W2 known / source-omitted",
                     "fresh_blind_validation": False, "network_requests": 0, "real_delay_injection": False,
                     "inputs": {n: p6.digest(p6.INPUT/n) for n in ["phase3_session.json", "phase5_quality.json", "phase5_w1_raw.json", "phase5_w2_raw.json", "phase4_source_features.json"]}}
    p6.save(output / "specification.json", specification)
    session = p6.read(p6.INPUT / "phase3_session.json")
    quality = p6.read(p6.INPUT / "phase5_quality.json")["windows"]
    features = p6.read(p6.INPUT / "phase4_source_features.json")["by_ip"]
    rows, source_records, cases, exclusions, calibration = [], [], [], {}, {}
    for target in TARGETS:
        margin = fit_margin(session, target)
        calibration[target] = margin
        training, _ = p6.eligible_pairs(quality["W1"]["records"], target)
        evaluation, missing = p6.eligible_pairs(quality["W2"]["records"], target)
        exclusions[target] = missing
        vps = vps_for([real["row"] for real, _ in evaluation])
        raw = np.nanmin(matrix(vps), axis=1)
        assert len(vps) == len(evaluation)
        for scenario in ["known_history", "source_omitted"]:
            decisions = []
            for real, _ in evaluation:
                ip = real["actual_observed_source_ip"]
                model = p6.fit_history(training, features, exclude_ip=ip if scenario == "source_omitted" else None)
                decisions.append(predict(model, features.get(ip, {}), ip, margin))
            verdict = failure_verdict(decisions)
            safety = np.array([d["safety_delay_ms"] for d in decisions])
            safety_coverage = p6.coverage(vps, raw + safety, p6.REGION_KM)
            cases.append({"target": target, "scenario": scenario, **verdict,
                          "counterfactual_safety_covered": safety_coverage["whole_disk_covered"]})
            for i, (real, _) in enumerate(evaluation):
                individual_verdict = failure_verdict([decisions[i]])
                own = p6.coverage([vps[i]], [raw[i] + safety[i]], p6.REGION_KM)
                source_records.append({"target": target, "scenario": scenario, "probe": real["probe"],
                                       **individual_verdict, "counterfactual_safety_covered": own["whole_disk_covered"],
                                       "counterfactual_margin_ms": own["worst_margin_ms"], "decision": decisions[i]})
            for strategy in STRATEGIES:
                accepted = verdict["accepted"] if strategy == "FailureAwareRegionFloor" else True
                delay = (np.full(len(vps), p6.CAP) if strategy == "Fixed25" else
                         np.array([d["historical_delay_ms"] for d in decisions]) if strategy == "HistoricalRegionFloor" else
                         safety if accepted else np.zeros(len(vps)))
                covered = p6.coverage(vps, raw + delay, p6.REGION_KM)
                rows.append({"target": target, "target_name": TARGETS[target], "scenario": scenario, "strategy": strategy,
                             "eligible_sources": len(vps), "accepted": accepted,
                             "status": verdict["status"] if strategy == "FailureAwareRegionFloor" else "REPLAYED",
                             "observed_region_covered": covered["whole_disk_covered"],
                             "service_success": accepted and covered["whole_disk_covered"],
                             "mean_added_ms": float(np.mean(delay)), "max_added_ms": float(delay.max()),
                             "worst_margin_ms": covered["worst_margin_ms"],
                             "within_budget": bool(np.all((delay >= 0) & (delay <= p6.CAP)) and np.mean(delay) <= p6.CAP + 1e-7),
                             "decisions": {v.id: d for v, d in zip(vps, decisions, strict=True)},
                             "applied_delays_ms": {v.id: float(d) for v, d in zip(vps, delay, strict=True)},
                             "counterfactual_safety_covered": safety_coverage["whole_disk_covered"],
                             "current_rtt_for_policy": False, "confidence_guarantee": False})
    aggregate = {}
    for strategy in STRATEGIES:
        selected = [r for r in rows if r["strategy"] == strategy]
        aggregate[strategy] = {"successes": sum(r["service_success"] for r in selected), "eligible_cases": len(selected),
                               "success_rate": float(np.mean([r["service_success"] for r in selected])),
                               "rejections": sum(not r["accepted"] for r in selected),
                               "mean_added_ms_all_cases": float(np.mean([r["mean_added_ms"] for r in selected])),
                               "maximum_added_ms": max(r["max_added_ms"] for r in selected)}
    result = {"status": "COURSE_EXPLORATORY_COMPLETE", "specification": specification, "calibration": calibration,
              "runs": rows, "source_warnings": source_records, "case_warnings": cases,
              "aggregate": aggregate, "detection": summarize_detection(source_records, cases), "exclusions": exclusions,
              "denominator_note": "4 endpoint/scenario cases reuse 10 source-target RTT pairs; not independent statistical trials; rejected cases remain denominator",
              "ground_truth_metrics": None}
    assert all(r["within_budget"] for r in rows)
    p6.save(output / "results.json", result)
    fields = ["target_name", "scenario", "strategy", "eligible_sources", "status", "accepted", "service_success", "observed_region_covered", "mean_added_ms", "max_added_ms", "worst_margin_ms"]
    with (output / "comparison.csv").open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows({k: r[k] for k in fields} for r in rows)
    report(output, result)
    plot(output, result)
    assert p6.preserve_check() == preserved
    p6.save(output / "preservation.json", {"all_unchanged": True, "sha256": preserved})
    p6.save(output / "hashes.json", {p.name: p6.digest(p) for p in output.iterdir() if p.is_file()})
    print(json.dumps({"output": str(output), "aggregate": aggregate, "detection": result["detection"], "margin_ms": {TARGETS[k]: v["margin_ms"] for k, v in calibration.items()}, "network_requests": 0}, ensure_ascii=False))


def report(output, result):
    lines = ["# Mirage：安全余量与失败提示（课程实验）", "",
             "研究问题：仅凭历史RTT，在只能增加延迟的情况下，能否以较低成本让指定圆域进入候选集合，并提示未知来源的风险？只做缓存离线重放，不实现VPN、不修改冻结策略。", "",
             "## 实验规则", "",
             "两个端点andnode/datawave，新加坡Atlas参考中心周围500km圆域，IPv4 ICMP，最多25ms/来源、平均≤25ms。历史基线来自Phase5 W1，安全余量来自更早Phase3两个窗口的五个训练来源；未按Phase5 W2的−0.398ms反向选择0.5ms余量。",
             "经验下界ℓ=max(0,历史最小RTT−margin)，margin=旧W1→W2最小RTT下降量的最大值；所需量=max(0,区域RTT门槛−ℓ)。余量来源仅相隔15分钟，不能声称覆盖24小时路由变化或95%置信度。DB-IP来源坐标用于策略，Atlas VP坐标用于评价，两者不替换。", "",
             "FailureAware对exact-IP历史和经验余量可用且预算满足时给READY_EMPIRICAL；未知来源给UNCERTAIN并拒绝承诺/不施加新延迟；已知条件预算不满足才给INFEASIBLE_UNDER_EMPIRICAL_BOUND。这不等于真实物理不可行或概率保证。拒绝也计入成功率分母；表内拒绝成本0不是以零成本实现保护。", "",
             "| 端点 | 经验余量ms | 校准来源数 |", "|---|---:|---:|"]
    for target, m in result["calibration"].items():
        lines.append(f"| {TARGETS[target]} | {m['margin_ms']:.3f} | {m['transition_count']} |")
    lines += ["", "## 覆盖与成本", "", "| 端点/场景 | 策略 | 判定 | 整圆域服务成功 | 平均/最大附加ms | 最差余量ms |", "|---|---|---|---|---|---:|"]
    for r in result["runs"]:
        lines.append(f"| {r['target_name']}/{r['scenario']} | {r['strategy']} | {r['status']} | {r['service_success']} | {r['mean_added_ms']:.3f}/{r['max_added_ms']:.3f} | {r['worst_margin_ms']:.3f} |")
    lines += ["", "| 策略 | 成功/全体可评估案例 | 拒绝案例 | 全体平均附加ms | 最大附加ms |", "|---|---|---:|---:|---:|"]
    for s, a in result["aggregate"].items():
        lines.append(f"| {s} | {a['successes']}/{a['eligible_cases']} | {a['rejections']} | {a['mean_added_ms_all_cases']:.3f} | {a['maximum_added_ms']:.3f} |")
    lines += ["", "## 失败提示", "",
             "警告的实际标签采用未拒绝SafetyMargin候选方案在相同观测下是否会失败，避免把拒绝后不注入导致的失败当作真阳性。区域案例和逐来源约束分别计数，不能混用分母。UNCERTAIN是证据不足警告，不是断言一定失败。", "",
             "| 范围 | TP：警告且候选失败 | FP：警告但候选通过 | FN：未警告但候选失败 | TN：未警告且候选通过 |", "|---|---:|---:|---:|---:|"]
    for scope in ["whole_region_case", "source_constraint"]:
        d = result["detection"][scope]
        lines.append(f"| {scope} | {d['TP']} | {d['FP']} | {d['FN']} | {d['TN']} |")
    lines += ["", "## 边界与产物", "",
             "4个端点/场景案例复用10个来源—目标配对，是描述性分数，不是独立试验成功概率。两个AU来源—目标配对因原始Missing不可评估，单独保留在exclusions；没有把它们当0ms或悄悄补包。按所有可评估案例计算时，拒绝保持在分母。",
             "所有Phase5 W2结果早已见过，本轮是课程开发实验，不是新盲测；所有下界均经验性，没有认证可靠界，没有真实位置隐私指标。旧Gate B/C不升级。主预算上限均25ms，此处均值约束不会比逐来源约束更严；更低均值预算逻辑由单元测试检查，本缓存不支持预算拒绝率的广泛结论。",
             "results.json含训练下降量、逐来源决策、反事实失败标签、缺失与全部案例；comparison.csv含主表；comparison.png含覆盖/成本；specification.json与hashes.json保留输入、规则和实现哈希。"]
    (output / "report.md").write_text("\n".join(lines)+"\n", encoding="utf-8")


def plot(output, result):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, axes = plt.subplots(1, 2, figsize=(11, 4), constrained_layout=True)
    labels = ["Fixed25", "Historical", "+ margin", "Failure-aware"]
    aggregates = [result["aggregate"][s] for s in STRATEGIES]
    axes[0].bar(labels, [a["success_rate"]*100 for a in aggregates], color=["#64748b", "#2563eb", "#0d9488", "#d97706"])
    axes[0].set_ylim(0, 110)
    axes[0].set_ylabel("Region service success (% of 4 cases)")
    for i, a in enumerate(aggregates):
        axes[0].text(i, a["success_rate"]*100+2, f"{a['successes']}/4; reject {a['rejections']}", ha="center", fontsize=9)
    axes[1].bar(labels, [a["mean_added_ms_all_cases"] for a in aggregates], color=["#64748b", "#2563eb", "#0d9488", "#d97706"])
    axes[1].set_ylabel("Mean added RTT over all cases (ms)")
    axes[1].set_ylim(0, 28)
    fig.suptitle("Exploratory cached replay; rejected cases stay in denominator; no reliability guarantee")
    fig.savefig(output / "comparison.png", dpi=150)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    output = args.output or p6.INPUT / ("phase7_uncertainty_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
    run(output.resolve())


if __name__ == "__main__":
    main()
