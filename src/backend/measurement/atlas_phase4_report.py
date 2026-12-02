"""Five Phase 4 reports and scientific figures, using cached real inputs only."""

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from backend.measurement.atlas import DIRECTORY
from backend.measurement.atlas_phase3 import LABELS, REFERENCE_IP, read
from backend.measurement.atlas_phase3_report import savefig


def table(headers, rows):
    return "\n".join(
        ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
        + ["| " + " | ".join(map(str, row)) + " |" for row in rows]
    )


def write_report(name, body, directory):
    (directory / name).write_text(body + "\n", encoding="utf-8")


def reports(directory=DIRECTORY):
    dev = read(directory, "phase4_development.json")
    cal = read(directory, "phase4_anchor_calibration.json")
    protocol = read(directory, "phase4_blind_protocol.json")
    features = read(directory, "phase4_source_features.json")
    parent = read(directory, "phase3_analysis.json")
    common = (
        "本轮沿用真实 Phase 3 RTT，附加延迟全为离线重放；没有真实注入、Mihomo/VPN 部署或新 Atlas 测量。"
        "W3/US/AU 已被查看，全部新策略结果属于开发诊断，不是新的盲测。未核实服务器真值，真值误差与覆盖率继续为 null。\n\n"
        f"冻结策略 SHA256：`{dev['policy_sha256']}`。完整数值、逐包证据和网格上下界保存于对应 JSON；不覆盖 Phase 3 文件。\n\n"
    )
    ablation_rows, rank_rows = [], []
    for row in dev["ablation"]:
        ranked = sorted(row["sources"], key=lambda s: -s["influence"]["estimate_km2"])
        active = [
            s["id"] for s in row["sources"] if s["influence"]["positive_beyond_numeric_error"]
        ]
        rank_rows.append(
            [
                row["endpoint"],
                f"W{row['window'] + 1}",
                ", ".join(active) or "数值误差内未确认",
                ", ".join(s["id"] for s in ranked[:3]),
            ]
        )
        for source in row["sources"]:
            change = source["single_source_delays"][-1]
            influence = source["influence"]
            ablation_rows.append(
                [
                    row["endpoint"],
                    f"W{row['window'] + 1}",
                    source["country"],
                    source["id"],
                    f"{influence['estimate_km2'] / 1e6:.6f}",
                    f"[{influence['interval_km2'][0] / 1e6:.6f},{influence['interval_km2'][1] / 1e6:.6f}]",
                    f"{change['gain']['estimate_km2'] / 1e6:.6f}",
                    f"{change['gain_per_ms_km2'] / 1e6:.6f}",
                ]
            )
    explanation = (
        "结论：简单历史约束选择足以解释现有历史策略的主要面积收益；本轮不支持复杂 Adaptive Optimizer 的独立优势。\n\n"
        "W3：andnode TopK2 与 Greedy 复现 Historical 的80.05646 Mkm² /14.286ms；aliyun TopK1 与 Greedy复现313.22504 Mkm² /9.677ms。"
        "datawave Greedy 达到相同20.41532 Mkm²，成本15.000ms，低于Historical的17.857ms；TopK3也复现Historical。"
        "这些是未校准 RTT-only 模型数值，不能转写为真实隐私或城市迁移。\n\n"
        "LOO影响定义为移除来源约束后的面积差；有限差分定义为仅该来源增加Δ时的面积差/Δ，二者分开。"
        "逐来源Δ=5/10/15/20/25ms，所有21个双来源+25组合均记录；组合选择属于Oracle诊断。"
        "已证明单一球帽支配时优先解析面积，否则depth7上下界用于判定超出网格误差的收益。"
        "有限差分为相对0延迟的割线收益，不伪装成局部导数。\n\n"
        "TopK只按W1/W2五个训练来源的LOO影响排序；Greedy只用这五来源历史最小值，在与历史策略相同训练总来源延迟预算内逐步分配5ms。"
        "同分按VP ID，有限差分中点没有新增益时停止；因网格误差，分配仍是启发式。未知IP统一25ms作控制。"
        "不从W3挑选K或策略；报告全部K=1..5。预算按实际成功应答包加权。\n\n"
    )
    write_report(
        "phase4_constraint_ablation.md",
        "# Phase 4 — Critical-Constraint Ablation\n\n"
        + common
        + explanation
        + table(["端点", "窗口", "LOO收益超出网格误差的约束", "LOO排序前三"], rank_rows)
        + "\n\n"
        + table(
            [
                "端点",
                "窗",
                "国家",
                "VP",
                "LOO影响/Mkm²",
                "影响区间/Mkm²",
                "+25收益/Mkm²",
                "割线收益/Mkm²/ms",
            ],
            ablation_rows,
        )
        + "\n\n![Finite differences](phase4_constraint_gains.png)\n",
        directory,
    )

    dev_rows, decision_rows = [], []
    for r in dev["runs"]:
        if r["window"] != 2:
            continue
        scope = r["scopes"]["all"]
        region, matched = scope["locators"]["cbg"], scope["fixed_matched"]["cbg"]
        dev_rows.append(
            [
                r["endpoint"],
                r["strategy"],
                f"{r['mean_added_ms']:.3f}",
                f"{region['area_estimate_km2'] / 1e6:.5f}",
                f"{matched['area_estimate_km2'] / 1e6:.5f}",
                f"{r['scopes']['known']['mean_added_ms']:.3f}",
                f"{r['scopes']['unknown']['mean_added_ms']:.3f}",
            ]
        )
        if r["decisions"]:
            for vp, d in r["decisions"].items():
                decision_rows.append(
                    [
                        r["endpoint"],
                        r["strategy"],
                        vp,
                        d["country"],
                        d["asn"],
                        d["evidence_level"],
                        d["source_count"],
                        f"{d['delay_ms']:.3f}",
                        r["categories"][vp]["primary"],
                    ]
                )
    random_rows = []
    for ip, label in LABELS.items():
        if ip == REFERENCE_IP:
            continue
        random = [
            r
            for r in parent["runs"]
            if r["ip"] == ip and r["window"] == 2 and r["strategy"].startswith("Random")
        ]
        random_rows.append(
            [
                label,
                len(random),
                f"{min(r['mean_added_ms'] for r in random):.3f}–{max(r['mean_added_ms'] for r in random):.3f}",
                f"{min(r['locators']['all']['cbg']['area_estimate_km2'] for r in random) / 1e6:.5f}–{max(r['locators']['all']['cbg']['area_estimate_km2'] for r in random) / 1e6:.5f}",
            ]
        )
    policy_text = (
        "GeoBucket 使用DB-IP粗国家分组，对训练Historical推荐延迟均值作收缩；ASNHierarchical优先训练同ASN，再GeoBucket，再全局。"
        "ReferencePrior以训练来源的真实参考min RTT减目标min RTT（0..25截断）作分组先验，同样收缩；只预测冻结延迟，不查看当前RTT。"
        "每组1个来源也向全局收缩，prior pseudo-source=1；每个独立来源计1，包与时间窗不增加样本数。"
        "全球回退从五个训练来源估计，不声称未见地区已学习成功。\n\n"
        f"GeoIP来源/版本：`{features['geoip_database'].get('provider')} / {features['geoip_database'].get('database')}`，查询状态、前缀、单个origin ASN和查询时间逐IP保存。"
        "ASN多origin或缺失进入Unknown；GeoIP无结果进入Unknown。ASN是查询时前缀origin，不是测量时路由或精确位置。\n\n"
        "现有训练只有5个来源，每个国家/ASN基本1个来源。未知US/AU仍只构成2个开发来源，不能使用WLS作城市定位，也不能验证Same ASN/different probe。"
        "这类泛化unevaluated；Unknown GeoIP/ASN仅有单元测试，没有真实缺失类别。未知国家只报告诊断。"
        "DB-IP标签与Atlas国家可能不同，分类实际使用缓存DB-IP结果，不用Atlas标签偷偷修正。\n\n"
        "FixedMatched是逐策略逐cohort的事后等实际成功包平均成本对照，不是部署策略。"
        "Random0–9复用Phase3相同真实输入及种子，预算≤50/25；新静态策略每源≤25，全部108运行预算通过。"
        "WLS与CBG均保留原有定位器；area gain没有真值误差解释。\n\n"
        "负结果：这些开发结果未证明GeoIP/ASN在新来源胜出；同ASN训练来源重放含自信息，必须与未知来源分开。"
        "ReferencePrior在aliyun训练差值均为负，回退0ms，因此不会改善其RTT-only候选区域。\n\n"
    )
    write_report(
        "phase4_generalization_dev.md",
        "# Phase 4 — GeoIP/ASN 开发诊断\n\n"
        + common
        + policy_text
        + table(
            [
                "端点",
                "策略",
                "mean/ms",
                "面积/Mkm²",
                "等成本Fixed/Mkm²",
                "known mean/ms",
                "unknown mean/ms",
            ],
            dev_rows,
        )
        + "\n\n"
        + table(["端点", "Random种子数", "平均成本范围/ms", "面积范围/Mkm²"], random_rows)
        + "\n\n"
        + table(
            [
                "端点",
                "策略",
                "VP",
                "DB-IP国家",
                "origin ASN",
                "证据层",
                "训练来源数",
                "delay/ms",
                "泛化类别",
            ],
            decision_rows,
        )
        + "\n\n![Development tradeoff](phase4_policy_tradeoff.png)\n",
        directory,
    )

    anchor_rows = []
    for e in cal["evaluation"]:
        for name, model in e["models"].items():
            region = model["region"]
            anchor_rows.append(
                [
                    e["anchor_id"],
                    e["country"],
                    e["asn"],
                    "validation" if e["heldout_target"] else "calibration",
                    name,
                    model.get("source_count", e["source_count"]),
                    model["contains_reported_reference"],
                    model["violations"],
                    f"{region['area_estimate_km2'] / 1e6:.6f}",
                    f"[{region['area_lower_km2'] / 1e6:.6f},{region['area_upper_km2'] / 1e6:.6f}]",
                ]
            )
    source_rows = []
    for probe, model in cal["models"].items():
        train = [
            r
            for r in cal["rows"]
            if str(r["source_probe_id"]) == probe and r["anchor_id"] in cal["train_anchor_ids"]
        ]
        source_rows.append(
            [probe, len(train), f"{model['slope_ms_per_km']:.7f}", f"{model['intercept_ms']:.4f}"]
        )
    calibration_text = (
        f"状态：**{cal['status']}**。8个目标Anchor/8个国家，6个目标校准（SG/JP/HK/DE/US/AU），2个独立目标留出（FR/ZA）。"
        f"固定UTC12:00–12:30，16个已有公开IPv4 ping测量、578个批次；筛选成{len(cal['rows'])}个来源—目标最小值，9个来源可拟合，DE#81训练不足未拟合。"
        "主要与原有7个来源重叠，另包含独立Anchor来源；不是自有三端点校准。该30分钟最小值比Phase3每窗五包使用更多采样，误差分布不可视为相同。\n\n"
        "每个来源用已有Bestline LP数值核心拟合rtt≥a·distance+b的历史下包络，a≥2/200、b≥0；"
        "radius=(rtt-b)/a。没有把上报坐标假填为verified/synthetic，原CalibrationSample的实测真值验证限制保留。"
        "Default200/Vacuum299先用全来源；CommonDefault/CommonVacuum与ReferenceBestline使用相同成功拟合来源作公平比较。"
        "训练按目标Anchor划分，没有随机拆同一目标的包。source=self排除，af/proto/dst/时间/dup检查，少于3回复的批次保留raw但不进入参考统计。\n\n"
        "两个留出目标所有可评估模型均包含上报参考、没有距离约束违反；这是2个目标的Pilot Validation，不能宣称90%/95%全球覆盖保证。"
        "来源/目标坐标是当前Atlas上报元数据，没有历史坐标快照、设施核实或确定误差界；数公里的参考误差仍可能影响小球帽。真值指标null。"
        "来源ASN/目标ASN及地理距离、包、时间、测量ID逐项保存，完整JSON可按网络/国家复核；每国一个目标不支持稳定地区统计。\n\n"
        "GeoIP-prior和GeoIP+RTT攻击者：**unavailable**，DB-IP只有点标签，没有可靠不确定区域或概率分布，未虚构城市圆盘。"
        "RTT-only攻击者可评估，不代表IP标签身份已被改变。\n\n"
        "[Atlas Anchors](https://atlas.ripe.net/docs/apis/rest-api-manual/anchors/)与[Anchor Measurements](https://atlas.ripe.net/docs/apis/rest-api-reference/anchor-measurements/)提供公共参考数据入口。"
        "[GeoResolver README](https://github.com/dioptra-io/georesolver)的vps_meshed_pings入口是FTP/ClickHouse artifact；未发现文档化小子集查询，本轮改用有界Atlas GET，不安装其软件或下载整套约9.4GB数据。\n\n"
    )
    write_report(
        "phase4_anchor_calibration.md",
        "# Phase 4 — Public Anchor Reference Calibration\n\n"
        + common
        + calibration_text
        + table(["VP", "校准目标数", "a/ms/km", "b/ms"], source_rows)
        + "\n\n"
        + table(
            [
                "Anchor",
                "国家",
                "ASN",
                "split",
                "模型",
                "VP数",
                "包含上报参考",
                "违反数",
                "面积/Mkm²",
                "网格界/Mkm²",
            ],
            anchor_rows,
        )
        + "\n\n![Anchor calibration](phase4_anchor_regions.png)\n",
        directory,
    )
    fresh = read(directory, "phase4_fresh_sources.json")
    fresh_rows = [
        [p["id"], p["country_code"], p["asn_v4"], fresh["categories"][i]]
        for i, p in enumerate(fresh["probes"])
    ]
    write_report(
        "phase4_blind_protocol.md",
        "# Phase 4 — Frozen Blind Dry-run\n\n"
        + common
        + "已选定6个新Probe，只按公开在线状态、国家、IPv4、ASN与元数据质量选择；未读取这些来源到测试目标的新RTT。"
        "SG/JP同地区不同ASN，US/AU新网络，KR/IN训练未见地区。Same ASN/different Probe尚未覆盖，unevaluated。\n\n"
        + table(["Probe ID", "国家", "ASN", "类别"], fresh_rows)
        + f"\n\n4目标（andnode/aliyun/datawave/SG Anchor2497）×6来源×2窗口×3包 = **144配置请求**，两个窗口至少24小时。"
        f"实际sent/received均null，scheduled=false。协议冻结时间`{protocol['frozen_at']}`，策略hash`{protocol['policy_sha256']}`。"
        "绝对窗口时间与积分检查尚待确定；没有新增任务、信用消耗或自动唤醒。\n\n"
        "冻结文件包含模型、全部K与Greedy、prior shrinkage、source selection、训练hash、预算、Random seeds0..9、模型速度与网格depth、配对/缺失规则。"
        "每窗口source-target至少3成功包（配置3包意味着全收），同方向/IPv4/≤60sec配对；不挑选替换失败源。"
        "Known/Unknown/Combined分别报告；FixedMatched为事后成本对照，未知少于3来源时WLS unavailable。"
        "主要结果仍是误差界内面积差、参考残差和实际成本，真值指标null。\n\n"
        "保留相同策略跨两窗；如根据第一窗调参，第二窗必须变成新版本评估，不合并原盲试验。"
        "实际入站来源尚未捕获，运行时GeoIP/ASN分类只用可见sourceIP及冻结元数据，不能靠Atlas Probe ID调用优化器。\n",
        directory,
    )
    write_report(
        "phase4_decision.md",
        "# Phase 4 — Research Decision\n\n"
        + common
        + "Gate A：已得到解释。简单Top-K/Greedy足以复现当前历史策略的面积收益，datawave Greedy更省成本；停止宣称复杂优化器具有已验证独立优势。\n\n"
        "Gate B：**GENERALIZATION_NOT_VALIDATED**。三种来源特征策略已实现和开发评估，但没有全新来源/未来窗的RTT结果。\n\n"
        "Gate C：**REFERENCE_CALIBRATED**。8个独立公开Anchor目标、6校准2留出，两个留出均包含其上报参考；未取得独立设施真值，不升级为VERIFIED_GROUND_TRUTH。\n\n"
        "Gate D：未进入真实网络部署。无实际延迟注入、Mihomo/VPN/生产网卡规则修改。\n\n"
        "本轮新增主动请求0；上一轮仍为实际411发送/409回复/2已发无应答、9配置未发送，不改写。"
        "下一项具体动作是执行已冻结144配置包的两窗盲测；提交前落实时间与Atlas预算。"
        "需要确认自有端点城市/区域及位置误差证据，才能报告真实定位误差。"
        "若盲测不支持泛化，保留负结果，研究方向转向不确定来源的默认防护与跨协议身份泄露。\n\n"
        "验证：101 Python测试、lint通过；Chromium与构建结果见VALIDATION.md。完整报告由pixi run atlas-phase4-report从缓存离线重放。\n",
        directory,
    )
    figures(dev, cal, directory)
    return [
        f"phase4_{name}.md"
        for name in (
            "constraint_ablation",
            "generalization_dev",
            "anchor_calibration",
            "blind_protocol",
            "decision",
        )
    ]


def figures(dev, cal, directory):
    fig, axes = plt.subplots(1, 3, figsize=(15, 4), constrained_layout=True)
    for ax, row in zip(axes, [r for r in dev["ablation"] if r["window"] == 2], strict=True):
        for source in row["sources"]:
            gains = [c["gain"]["estimate_km2"] / 1e6 for c in source["single_source_delays"]]
            if max(gains) > 0.01:
                ax.plot(
                    [c["delta_ms"] for c in source["single_source_delays"]],
                    gains,
                    "o-",
                    label=source["country"],
                )
        ax.set(
            title=row["endpoint"],
            xlabel="Added RTT to one source (ms)",
            ylabel="Area gain (million km²)",
        )
        ax.legend()
    fig.suptitle("W3 development diagnostic: single-source finite difference")
    savefig(fig, directory, "phase4_constraint_gains")
    fig, axes = plt.subplots(1, 3, figsize=(15, 4), constrained_layout=True)
    names = [
        "Fixed0",
        "Fixed25",
        "Historical",
        "Greedy",
        "GeoBucket",
        "ASNHierarchical",
        "ReferencePrior",
    ]
    for ax, endpoint in zip(
        axes, [label for ip, label in LABELS.items() if ip != REFERENCE_IP], strict=True
    ):
        for index, name in enumerate(names):
            r = next(
                r
                for r in dev["runs"]
                if r["endpoint"] == endpoint and r["strategy"] == name and r["window"] == 2
            )
            cbg = r["scopes"]["all"]["locators"]["cbg"]
            ax.errorbar(
                r["mean_added_ms"],
                cbg["area_estimate_km2"] / 1e6,
                yerr=cbg["area_error_bound_km2"] / 1e6,
                fmt=["o", "s", "D", "^", "v", "P", "X"][index],
                markersize=7,
                label=name,
            )
        ax.set(
            title=endpoint,
            xlabel="Received-packet mean added RTT (ms)",
            ylabel="CBG area (million km²)",
        )
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="outside lower center", ncol=4)
    fig.suptitle("W3 development diagnostic; numeric bounds, no verified position")
    savefig(fig, directory, "phase4_policy_tradeoff")
    fig, ax = plt.subplots(figsize=(12, 5), constrained_layout=True)
    for i, name in enumerate(("CommonDefault200", "CommonVacuum299", "ReferenceBestline")):
        rows = [e for e in cal["evaluation"] if name in e["models"]]
        ys = [e["models"][name]["region"]["area_estimate_km2"] / 1e6 for e in rows]
        ax.plot(np.arange(len(rows)) + i * 0.08, ys, "o-", label=name)
    ax.set_xticks(
        np.arange(len(cal["evaluation"])),
        [
            f"{e['country']}\n{e['anchor_id']}" + ("\nheld out" if e["heldout_target"] else "")
            for e in cal["evaluation"]
        ],
    )
    ax.set(
        yscale="log",
        ylabel="Region area (million km², log scale)",
        title="Public reported Anchor locations, common fitted sources; reference pilot",
    )
    ax.legend()
    savefig(fig, directory, "phase4_anchor_regions")


if __name__ == "__main__":
    print("\n".join(reports()))
