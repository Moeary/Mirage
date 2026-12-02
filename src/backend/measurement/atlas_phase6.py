"""Exploratory reference-table replay from preserved Phase 5 cache; never network I/O.

Phase 5 is now development data. W1 fits history; W2 is a temporal diagnostic,
not a fresh blind validation. Delay prediction has no current-RTT argument.
"""

import argparse
import csv
import hashlib
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from backend.geolocation.geometry import EARTH_RADIUS_KM, distance_km
from backend.geolocation.locators import constraints, contains
from backend.measurement.atlas_phase3 import (
    LABELS,
    REFERENCE_IP,
    TARGET,
    matrix,
    pair,
    values,
    vps_for,
)
from backend.measurement.atlas_phase4 import area

ROOT = Path(__file__).resolve().parents[2]
INPUT = ROOT / "experiments/private/atlas"
TARGETS = {ip: name for ip, name in LABELS.items() if ip != REFERENCE_IP}
POLICY_SHA = "34593dd44ecba76e92667906d0178deeb791d1e29ca2d20b9e28f5650e9c7607"
SPEED, CAP, REGION_KM = 200.0, 25.0, 500.0
STRATEGIES = ("Fixed0", "Fixed25", "HistoryTablePositive", "HistoryPointFloor", "HistoryRegion500Floor")
MODES = {"W1_fit_description": "W1", "W2_history_transfer": "W2", "W2_leave_source_out": "W2"}
NUMERIC_EPS_KM2 = 1e-6  # Floating roundoff guard in addition to existing grid bounds.


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path, obj):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(obj, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


def preserve_check(directory=INPUT):
    """Fail closed on previous evidence or working/snapshot implementation changes."""
    assert digest(directory / "phase4_frozen_policy.json") == POLICY_SHA
    snapshot = read(directory / "phase4_frozen_implementation.json")
    assert digest(directory / "phase4_blind_protocol.json") == snapshot["protocol_sha256"]
    snapshot_directory = Path(snapshot["source_snapshot_directory"])
    if not snapshot_directory.is_dir():
        # Preserve the original metadata while resolving its relocated code snapshot.
        snapshot_directory = directory / "phase4_frozen_code"
    for name, expected in snapshot["source_sha256"].items():
        source = ROOT.parent / name if name == "pixi.lock" else ROOT / name
        assert digest(source) == expected
        assert digest(snapshot_directory / name) == expected
    for manifest in ["phase5_preservation_manifest.json", "phase5_data_hashes.json"]:
        for name, expected in read(directory / manifest).items():
            assert digest(directory / name) == expected, name
    return {p.name: digest(p) for p in directory.iterdir() if p.is_file() and p.name.startswith(("phase3", "phase4", "phase5"))}


def eligible_pairs(records, target):
    grouped = {(r["target"], r["probe"]): r for r in records}
    paired, missing = [], []
    for real in [r for r in records if r["target"] == target]:
        ref = grouped[(REFERENCE_IP, real["probe"])]
        reason = "missing_batch"
        if real.get("row") and ref.get("row"):
            match = pair(real["row"], ref["row"])
            reason = match["status"]
            if reason == "paired" and all(r.get("sent") == r.get("received") == 3 and r.get("valid_received") == 3 for r in (real, ref)):
                if real["actual_observed_source_ip"] == ref["actual_observed_source_ip"]:
                    paired.append((real, ref))
                    continue
                reason = "reported_source_ip_changed"
            elif reason == "paired":
                reason = "not_3of3_sent_received"
        missing.append({"probe": real["probe"], "reason": reason})
    return paired, missing


def fit_history(pairs, features, exclude_ip=None):
    records = []
    for real, reference in pairs:
        ip = real["actual_observed_source_ip"]
        if ip == exclude_ip:
            continue
        raw, ref = values(real["row"]), values(reference["row"])
        feature = features.get(ip, {})
        records.append({"source_ip": ip, "probe": real["probe"], "country": feature.get("country"),
                        "asn": feature.get("asn"), "baseline_min_ms": min(raw), "reference_min_ms": min(ref),
                        "baseline_samples_ms": raw, "reference_samples_ms": ref,
                        "sample_count": len(raw), "reference_sample_count": len(ref),
                        "timestamp": real["timestamp"], "family": "ipv4", "protocol": "ICMP",
                        "direction": "vp_to_endpoint/reference", "small_sample": True})
    return {"training_window": "W1", "excluded_source_ip": exclude_ip, "records": records,
            "unknown_profile_fallback_ms": CAP,
            "unknown_baseline_min_ms": min(r["baseline_min_ms"] for r in records) if records else None,
            "unknown_baseline_basis": "minimum of other training sources; heuristic, not a certified lower bound"}


def history_bucket(model, source_ip, feature):
    records = model["records"]
    exact = [r for r in records if r["source_ip"] == source_ip]
    if exact:
        return exact, "exact_ip"
    country, asn = feature.get("country"), feature.get("asn")
    same_network = [r for r in records if country is not None and asn is not None and r["country"] == country and r["asn"] == asn]
    if same_network:
        return same_network, "country_asn"
    same_country = [r for r in records if country is not None and r["country"] == country]
    return (same_country, "country") if same_country else ([], "unknown")


def floor_ms(lat, lon, radius_km):
    # Every point in a geodesic disk is covered iff each cap covers its farthest point.
    farthest = min(np.pi * EARTH_RADIUS_KM, float(distance_km(lat, lon, TARGET.lat, TARGET.lon)) + radius_km)
    return 2 * farthest / SPEED


def predict_delay(model, strategy, source_ip, feature):
    """History + frozen DB-IP features only. No observed test packet/RTT input."""
    if strategy in {"Fixed0", "Fixed25"}:
        return {"delay_ms": 0.0 if strategy == "Fixed0" else CAP, "bucket": "fixed", "current_rtt_used": False}
    selected, bucket = history_bucket(model, source_ip, feature)
    baseline = min(r["baseline_min_ms"] for r in selected) if selected else model["unknown_baseline_min_ms"]
    decision = {"bucket": bucket, "training_sources": len(selected), "baseline_estimate_ms": baseline,
                "baseline_fallback": None if selected else "other_training_sources_min",
                "policy_geoip_country": feature.get("country"), "origin_asn": feature.get("asn"),
                "current_rtt_used": False, "maximum_delay_ms": CAP}
    if strategy == "HistoryTablePositive":
        if not selected:
            return {**decision, "delay_ms": CAP, "fallback": "unknown_profile_fixed25", "desired_floor_ms": None}
        desired = float(np.median([r["reference_min_ms"] for r in selected]))
    elif strategy in {"HistoryPointFloor", "HistoryRegion500Floor"}:
        geo = feature.get("geo_lookup", {})
        lat, lon = geo.get("lat"), geo.get("lon")
        if lat is None or lon is None or baseline is None:
            return {**decision, "delay_ms": CAP, "fallback": "missing_dbip_coordinates_or_history_fixed25", "desired_floor_ms": None}
        desired = floor_ms(lat, lon, 0 if strategy == "HistoryPointFloor" else REGION_KM)
        decision.update(policy_coordinates={"lat": lat, "lon": lon, "basis": "frozen DB-IP city approximation, not truth"})
    else:
        raise ValueError(f"Unknown strategy {strategy}")
    required = max(0.0, desired - baseline)
    return {**decision, "desired_floor_ms": desired, "delay_ms": min(CAP, required),
            "history_required_added_ms": required, "history_cap_limited": required > CAP, "fallback": None}


def coverage(vps, rtts, radius_km):
    caps = constraints(vps, rtts, SPEED)
    needs = np.array([floor_ms(v.lat, v.lon, radius_km) for v in vps])
    # Evaluation uses attacker Atlas VP coordinates, never as policy DB-IP input.
    margins = np.asarray(rtts) - needs
    required = np.maximum(0, needs - np.asarray(rtts))
    return {"point_covered": contains(caps, TARGET.lat, TARGET.lon),
            "whole_disk_covered": bool(np.all(margins >= -1e-7)),
            "worst_margin_ms": float(margins.min()), "violating_constraints": int((margins < -1e-7).sum()),
            "required_added_ms_diagnostic": {v.id: float(x) for v, x in zip(vps, required, strict=True)},
            "cap25_feasible_diagnostic": bool(np.all(required <= CAP + 1e-7)),
            "diagnostic_only_not_policy_input": True, "disk_radius_km": radius_km}


def evaluate(mode, target, pairs, models, features, area_cache):
    vps = vps_for([real["row"] for real, _ in pairs])
    raw = matrix(vps)
    rtts = np.nanmin(raw, axis=1)
    def cached(delays):
        totals = rtts + np.asarray(delays)
        key = (tuple((v.id, v.lat, v.lon) for v in vps), tuple(map(float, totals)))
        if key not in area_cache:
            area_cache[key] = area(vps, totals)
        return area_cache[key]
    before, fixed25 = cached(np.zeros(len(vps))), cached(np.full(len(vps), CAP))
    result = []
    for strategy in STRATEGIES:
        decisions = [predict_delay(models[real["actual_observed_source_ip"]], strategy, real["actual_observed_source_ip"], features.get(real["actual_observed_source_ip"], {})) for real, _ in pairs]
        delays = np.array([d["delay_ms"] for d in decisions])
        added_samples = raw + delays[:, None]
        cost = float(np.nanmean(added_samples - raw))
        after, matched = cached(delays), cached(np.full(len(vps), cost))
        a, b = after["comparison_interval_km2"], matched["comparison_interval_km2"]
        difference = after["comparison_area_km2"] - matched["comparison_area_km2"]
        matched_difference = [a[0] - b[1], a[1] - b[0]]
        residual = [float(rtts[i] + delays[i] - min(values(ref["row"]))) for i, (_, ref) in enumerate(pairs)]
        result.append({"mode": mode, "window": MODES[mode], "target": target, "target_name": TARGETS[target],
                       "strategy": strategy, "valid_vps": len(vps), "probe_ids": [r["probe"] for r, _ in pairs],
                       "mean_added_ms": cost, "max_added_ms": float(delays.max()),
                       "within_budget": bool(np.all((delays >= 0) & (delays <= CAP)) and cost <= CAP + 1e-7),
                       "decisions": {v.id: d for v, d in zip(vps, decisions, strict=True)},
                       "original_area": before, "observed_area": after, "fixed25_area": fixed25,
                       "fixed_matched_posthoc_area": matched,
                       "matched_difference_km2": difference, "matched_difference_bounds_km2": matched_difference,
                       "gain_beyond_grid_and_roundoff": bool(matched_difference[0] > NUMERIC_EPS_KM2),
                       "difference_from_fixed25_km2": after["comparison_area_km2"] - fixed25["comparison_area_km2"],
                       "reference_profile_abs_residual_mean_ms": float(np.mean(np.abs(residual))),
                       "reference_profile_signed_residuals_ms": residual,
                       "point_coverage": coverage(vps, rtts + delays, 0),
                       "region500_coverage": coverage(vps, rtts + delays, REGION_KM),
                       "original_point_coverage": coverage(vps, rtts, 0),
                       "original_region500_coverage": coverage(vps, rtts, REGION_KM),
                       "offline_only": True, "actual_added_delay_ms": 0,
                       "verified_ground_truth_error_km": None, "fresh_blind_validation": False})
    return result


def render_report(output, result):
    rows = result["runs"]
    lines = ["# Mirage：参考RTT表与单侧延迟的离线探索", "",
             "本实验仅使用已有Phase5缓存。W1拟合历史表；W1重放是训练内描述，W2是已见开发数据上的时间迁移诊断，逐来源留出也是回顾性探索。**没有新增测量、真实延迟注入或新的盲测成功结论。** Phase3/4/5文件和冻结策略未改。", "",
             "## 方法与可部署边界", "",
             "Fixed0、Fixed25；HistoryTablePositive用历史reference_min−baseline_min的正差；HistoryPointFloor/HistoryRegion500Floor用冻结DB-IP来源坐标推算参考点/500km圆域的模型RTT门槛，再减历史baseline。全部裁剪到[0,25]ms，均值≤25ms，当前测试RTT不进入预测。",
             "参考中心为Atlas-reported Singapore Anchor2497，不是独立地理真值。500km圆域是示意目标区域，不是新加坡行政范围。模型speed200km/ms、depth7沿用现有算法，没有拟合新bestline或更改定位器。",
             "历史表按exact IP→country+ASN→country查找。profile完全未知则固定25ms；区域策略基线未知时用其他训练来源最小RTT作启发式估计，缺DB-IP坐标则固定25ms。全球最小基线并非被证明的下界，跨来源表现必须单独检查。",
             "服务器无法从一个入站ICMP包获知完整往返RTT，本实验采用可独立缓存的历史预测；当前RTT只用于重放、候选覆盖评价与事后所需延迟诊断。未计算一个读取当前RTT的可部署策略。", "",
             "## 主要结果", "",
             "面积单位百万km²；等成本差=策略面积−该行事后FixedMatched面积，数值界来自现有网格上下界，不是统计置信区间。圆域覆盖是对所有球冠解析检查，不靠挑选几个采样点。", "",
             "| 模式 / 目标 | 策略 | VP | 平均/最大增加ms | CBG面积 | 等成本差及数值界 | 参考点覆盖 | 整个500km圆域覆盖 | 最差圆域余量ms |",
             "|---|---|---:|---|---:|---|---|---|---:|"]
    for r in rows:
        bounds = r["matched_difference_bounds_km2"]
        lines.append(f"| {r['mode']} / {r['target_name']} | {r['strategy']} | {r['valid_vps']} | {r['mean_added_ms']:.3f}/{r['max_added_ms']:.3f} | {r['observed_area']['comparison_area_km2']/1e6:.3f} | {r['matched_difference_km2']/1e6:+.3f} [{bounds[0]/1e6:+.3f},{bounds[1]/1e6:+.3f}] | {r['point_coverage']['point_covered']} | {r['region500_coverage']['whole_disk_covered']} | {r['region500_coverage']['worst_margin_ms']:.3f} |")
    lines += ["", "## 预算、回退、覆盖与残差", ""]
    for mode in MODES:
        subset = [r for r in rows if r["mode"] == mode and r["strategy"].startswith("History")]
        gains = [f"{r['target_name']}/{r['strategy']}" for r in subset if r["gain_beyond_grid_and_roundoff"]]
        lines.append(f"- {mode}：{len(subset)}个历史策略/目标组合，超出网格与舍入误差的等成本正差：{', '.join(gains) if gains else '无'}。参考点覆盖{sum(r['point_coverage']['point_covered'] for r in subset)}/{len(subset)}，整个500km圆域覆盖{sum(r['region500_coverage']['whole_disk_covered'] for r in subset)}/{len(subset)}。")
    lines += ["", "| 模式/目标 | 原始参考点/500km圆域覆盖 | 25ms内补齐整个圆域理论可行 | 当前RTT诊断所需最大/均值增加ms |", "|---|---|---|---|"]
    for r in [r for r in rows if r["strategy"] == "Fixed0"]:
        c = r["original_region500_coverage"]
        required = list(c["required_added_ms_diagnostic"].values())
        lines.append(f"| {r['mode']}/{r['target_name']} | {r['original_point_coverage']['point_covered']}/{c['whole_disk_covered']} | {c['cap25_feasible_diagnostic']} | {max(required):.3f}/{np.mean(required):.3f} |")
    lines += ["", "正差不等于真实隐私收益，区域原本就被覆盖时也不能记为策略成功。高RTT低于/高于参考profile只决定指纹残差，不直接判定参考点是否在CBG区域内。每来源负残差、所需增量与预算不足约束保留在results.json；缺失和部分应答未删除或补包。", "",
             "## 双轨来源信息与历史表", "",
             "来源Atlas country/坐标仅作为定位器VP元数据，策略country/坐标来自冻结DB-IP；ASN来自冻结prefix证据。实际IP仅Atlas from，未独立捕获入站来源。每条表记录保留三个历史包、参考包、时间、协议、方向、ASN与GeoIP标签；三包无法给出稳定低分位数/城市总体分布。",
             "W1有效配对andnode/aliyun/datawave为5/4/5，W2为5/2/5；AU全缺失，aliyun W2仅US/KR有效。不足3来源不报告点定位准确率。逐来源留出没有同国替代样本，说明本缓存不足以建立全球城市网络表。", "",
             "## 限制、产物与结论边界", "",
             "HistoryTablePositive能否比Fixed25节省成本，应和参考点/区域覆盖一起看；面积优势必须对照每行实际成本的FixedMatched。W2已在Phase5看过，任何改进仅为探索结果；下一轮真正验证需要独立数据，不能把此重放重命名为盲测。",
             "只有一个新加坡参考端点，无法推断全球城市两两RTT。DB-IP城市误差、历史路径变化、来源桶稀疏、低延迟样本和跨协议攻击者均可能削弱效果。实际设施位置和真实定位误差继续null。",
             "结果：results.json / comparison.csv；训练表history_tables.json；输入及全部保留文件哈希preservation.json；图comparison.png；输出哈希hashes.json。",
             "论文依据：[Gill et al. 2010 §4.1–4.2](https://www.usenix.org/legacy/events/sec10/tech/full_papers/Gill.pdf)。本模块复用项目RTT-only模型，并非论文完整复现。",
             f"冻结策略SHA256：`{POLICY_SHA}`。旧Gate B仍GENERALIZATION_NOT_VALIDATED，Gate C仍REFERENCE_CALIBRATED、缺VERIFIED_GROUND_TRUTH；本探索不升级Gates。"]
    (output / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def plot(output, runs):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, axes = plt.subplots(2, 3, figsize=(14, 8), constrained_layout=True)
    strategies = STRATEGIES[2:]
    for col, target in enumerate(TARGETS):
        for mode, offset, color, label in [("W2_history_transfer", -.12, "#2563eb", "W2 history"), ("W2_leave_source_out", .12, "#d97706", "W2 source omitted")]:
            points = [next(r for r in runs if r["mode"] == mode and r["target"] == target and r["strategy"] == s) for s in strategies]
            est = [r["matched_difference_km2"] / 1e6 for r in points]
            errors = [[max(0, r["matched_difference_km2"] - r["matched_difference_bounds_km2"][0])/1e6 for r in points], [max(0, r["matched_difference_bounds_km2"][1] - r["matched_difference_km2"])/1e6 for r in points]]
            axes[0, col].errorbar(np.arange(3) + offset, est, yerr=errors, fmt="o", capsize=3, color=color, label=label)
            axes[1, col].bar(np.arange(3) + offset, [r["mean_added_ms"] for r in points], width=.22, color=color, label=label)
        for ax in axes[:, col]:
            ax.set_xticks([0, 1, 2], ["Table positive", "Point floor", "500km floor"])
            ax.grid(axis="y", alpha=.2)
        axes[0, col].axhline(0, color="#64748b", linewidth=1)
        axes[0, col].set_title(TARGETS[target])
        axes[0, col].set_ylabel("Area minus posthoc FixedMatched (million km²)")
        axes[1, col].set_ylabel("Mean added RTT (ms)")
        axes[1, col].set_ylim(0, 27)
        axes[0, col].legend(fontsize=9)
    fig.suptitle("Exploratory cached replay, not blind validation; grid bounds, not confidence intervals")
    fig.savefig(output / "comparison.png", dpi=150)
    plt.close(fig)


def run(output):
    preserved = preserve_check()
    output.mkdir(parents=True, exist_ok=False)
    specification = {"prepared_at": datetime.now(timezone.utc).isoformat(), "speed_km_per_ms": SPEED,
                     "max_added_ms": CAP, "mean_budget_ms": CAP, "region_radius_km": REGION_KM,
                     "strategies": STRATEGIES, "modes": MODES, "fresh_blind_validation": False,
                     "inputs": {name: digest(INPUT/name) for name in ["phase5_w1_raw.json", "phase5_w2_raw.json", "phase5_quality.json", "phase4_source_features.json"]},
                     "source_sha256": digest(Path(__file__)), "current_rtt_for_policy": False, "network_requests": 0}
    save(output / "specification.json", specification)
    quality = read(INPUT / "phase5_quality.json")["windows"]
    features = read(INPUT / "phase4_source_features.json")["by_ip"]
    all_runs, histories, missing, cache = [], {}, {}, {}
    for target in TARGETS:
        training, _ = eligible_pairs(quality["W1"]["records"], target)
        history = fit_history(training, features)
        histories[target] = {"full_W1": history, "source_omitted": {}}
        for mode, window in MODES.items():
            current, exclusions = eligible_pairs(quality[window]["records"], target)
            missing[f"{mode}:{target}"] = exclusions
            models = {}
            for real, _ in current:
                ip = real["actual_observed_source_ip"]
                model = fit_history(training, features, exclude_ip=ip) if mode == "W2_leave_source_out" else history
                models[ip] = model
                if mode == "W2_leave_source_out":
                    histories[target]["source_omitted"][ip] = model
            if current:
                all_runs.extend(evaluate(mode, target, current, models, features, cache))
    assert all(r["within_budget"] for r in all_runs)
    result = {"status": "EXPLORATORY_REPLAY_COMPLETE", "specification": specification, "runs": all_runs,
              "exclusions": missing, "missing_preserved": True, "source_feature_rows": read(INPUT / "phase5_preflight.json")["source_rows"],
              "history_rows": sum(len(h["full_W1"]["records"]) for h in histories.values()),
              "prediction_bucket_counts": dict(Counter(d["bucket"] for r in all_runs if r["strategy"].startswith("History") for d in r["decisions"].values())),
              "no_ground_truth_or_real_privacy_claim": True}
    save(output / "history_tables.json", histories)
    save(output / "results.json", result)
    fields = ["mode", "target_name", "strategy", "valid_vps", "mean_added_ms", "max_added_ms", "matched_difference_km2", "matched_difference_bounds_km2", "gain_beyond_grid_and_roundoff", "difference_from_fixed25_km2", "point_coverage", "region500_coverage", "reference_profile_abs_residual_mean_ms"]
    with (output / "comparison.csv").open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for r in all_runs:
            writer.writerow({k: json.dumps(r[k], ensure_ascii=False) if isinstance(r[k], (dict, list)) else r[k] for k in fields})
    render_report(output, result)
    plot(output, all_runs)
    assert preserve_check() == preserved
    save(output / "preservation.json", {"all_unchanged": True, "sha256": preserved})
    save(output / "hashes.json", {p.name: digest(p) for p in output.iterdir() if p.is_file()})
    print(json.dumps({"status": result["status"], "output": str(output), "runs": len(all_runs), "historical_table_rows": result["history_rows"], "network_requests": 0, "old_files_unchanged": True}, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    output = args.output or INPUT / ("phase6_reference_floor_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
    run(output.resolve())


if __name__ == "__main__":
    main()
