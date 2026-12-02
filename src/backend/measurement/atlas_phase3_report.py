"""Generate six scientific figures and a Phase 3 report from cached real samples."""

import argparse
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from backend.measurement.atlas import DIRECTORY
from backend.measurement.atlas_phase3 import HOLDOUT_IDS, LABELS, REFERENCE_IP, read

COLORS = {
    "Original": "#69788a",
    "Fixed25": "#6ea6d4",
    "OracleProfile": "#dfaf54",
    "OracleAdaptive": "#dc6675",
    "DeployableHistorical": "#55b7aa",
    "FixedMatchedOracle": "#8c78ac",
    "FixedMatchedDeployable": "#859361",
}


def savefig(fig, directory, name):
    fig.savefig(directory / f"{name}.png", dpi=160, bbox_inches="tight")
    fig.savefig(directory / f"{name}.svg", bbox_inches="tight")
    plt.close(fig)


def figures(data, directory):
    quality, pairs, runs = data["quality"], data["pairs"], data["runs"]
    countries = {r["probe_id"]: r["country"] for r in quality}
    probes = sorted(countries, key=lambda p: (p in HOLDOUT_IDS, countries[p]))
    names = [countries[p] for p in probes]
    fig, axes = plt.subplots(2, 2, figsize=(12, 8), constrained_layout=True)
    for ax, (ip, label) in zip(axes.flat, LABELS.items(), strict=True):
        for w in range(3):
            rows = {r["probe_id"]: r for r in quality if r["ip"] == ip and r["window"] == w}
            for index, probe in enumerate(probes):
                row = rows.get(probe)
                if row and row["samples_ms"]:
                    ax.scatter(
                        [index + (w - 1) * 0.17] * len(row["samples_ms"]),
                        row["samples_ms"],
                        s=10,
                        alpha=0.7,
                        color=plt.cm.tab10(w),
                    )
                else:
                    ax.text(
                        index,
                        0.02,
                        f"W{w + 1} N/A",
                        rotation=90,
                        fontsize=7,
                        transform=ax.get_xaxis_transform(),
                        va="bottom",
                    )
        ax.set_title(label)
        ax.set_xticks(range(len(probes)), names)
        ax.set_ylabel("RTT (ms), logarithmic scale")
        ax.set_yscale("log")
        ax.grid(alpha=0.2)
    fig.suptitle("Actual packet RTTs: W1 blue / W2 orange / W3 green; losses retained in report")
    savefig(fig, directory, "phase3_rtt_distribution")

    traces = data.get("traceroutes", [])
    fig, axes = plt.subplots(1, 2, figsize=(12, 4.8), constrained_layout=True)
    for trace in traces:
        label = (
            f"{countries.get(trace['probe_id'], trace['probe_id'])} -> {LABELS[trace['target_ip']]}"
        )
        normal = [
            (h["hop"], p["rtt"])
            for h in trace["hops"]
            if h["hop"] <= 32
            for p in h["replies"]
            if "rtt" in p
        ]
        terminal = [
            p["rtt"]
            for h in trace["hops"]
            for p in h["replies"]
            if p.get("from") == trace["target_ip"] and "rtt" in p
        ]
        if normal:
            axes[0].plot(*zip(*normal), marker=".", label=label)
        if terminal:
            axes[1].barh(label, terminal[-1])
    if not traces:
        axes[0].text(0.5, 0.5, "Traceroutes unavailable", ha="center")
    axes[0].set(
        xlabel="Reported TTL hop <=32",
        ylabel="Hop reply RTT (ms)",
        title="Single-packet diagnostic paths",
    )
    axes[0].legend(fontsize=7)
    axes[1].set(
        xlabel="Destination reply RTT (ms)", title="Destination replies (includes special hop=255)"
    )
    fig.suptitle("Intermediate RTT is not segment delay; missing TTL replies do not prove blocking")
    savefig(fig, directory, "phase3_route_diagnostics")

    fig, axes = plt.subplots(1, 3, figsize=(14, 4.7), constrained_layout=True)
    endpoints = [label for ip, label in LABELS.items() if ip != REFERENCE_IP]
    for ax, endpoint in zip(axes, endpoints, strict=True):
        selected = [r for r in pairs if r["endpoint"] == endpoint and r["status"] == "paired"]
        for w in range(3):
            rows = [r for r in selected if r["window"] == w]
            ax.scatter(
                [r["real_min_ms"] for r in rows],
                [r["reference_min_ms"] for r in rows],
                label=f"W{w + 1}",
                marker=("o", "s", "^")[w],
            )
            for r in rows:
                if w == 2:
                    ax.annotate(
                        countries[r["probe_id"]],
                        (r["real_min_ms"], r["reference_min_ms"]),
                        fontsize=7,
                    )
        ax.plot([0, 480], [0, 480], "--", color="#888888")
        ax.set(
            xlabel="Actual server minimum RTT (ms)",
            ylabel="Measured SG anchor minimum RTT (ms)",
            title=endpoint,
        )
        ax.text(
            0.02,
            0.96,
            "Below diagonal: requires RTT reduction",
            transform=ax.transAxes,
            va="top",
            fontsize=8,
        )
        ax.legend(fontsize=7)
    savefig(fig, directory, "phase3_paired_singapore")

    fig, axes = plt.subplots(1, 3, figsize=(13, 5), constrained_layout=True)
    for ax, endpoint in zip(axes, endpoints, strict=True):
        image = np.full((len(probes), 3), np.nan)
        for row in pairs:
            if row["endpoint"] != endpoint or row["status"] != "paired":
                continue
            image[probes.index(row["probe_id"]), row["window"]] = (
                2
                if row["observed_range_target_below_original"]
                else 1
                if row["point_target_below_original"]
                else 3
                if row["individual_budget_exceeded"]
                else 0
            )
        ax.imshow(
            np.ma.masked_invalid(image),
            vmin=0,
            vmax=3,
            cmap=matplotlib.colors.ListedColormap(["#72b8a6", "#e3bf69", "#d66e7a", "#9876ad"]),
            aspect="auto",
        )
        ax.set_xticks(range(3), ["W1", "W2", "W3 holdout"])
        ax.set_yticks(range(len(probes)), names)
        ax.set_title(endpoint)
        for p in range(len(probes)):
            for w in range(3):
                if np.isnan(image[p, w]):
                    ax.text(w, p, "N/A", ha="center", va="center", fontsize=8)
    fig.suptitle(
        "Green: point feasible <=50ms; yellow: minimum below raw; red: raw min > ref max; purple: >50ms needed\nObserved five-packet ranges are not confidence intervals"
    )
    savefig(fig, directory, "phase3_feasibility")

    fig, axes = plt.subplots(1, 3, figsize=(14, 5), constrained_layout=True)
    for ax, endpoint in zip(axes, endpoints, strict=True):
        selected = [r for r in runs if r["endpoint"] == endpoint and r["window"] == 2]
        if not selected:
            ax.text(0.5, 0.5, "W3 unavailable", transform=ax.transAxes, ha="center")
        for r in selected:
            region = r["locators"]["all"]["cbg"]
            x = r["mean_added_ms"]
            y = region["area_estimate_km2"] / 1e6
            if r["strategy"].startswith("Random"):
                ax.scatter(
                    x,
                    y,
                    s=15,
                    color="#aaa",
                    alpha=0.7,
                    label="Random (10 seeds)" if r["strategy"] == "Random0" else None,
                )
                continue
            color = COLORS[r["strategy"]]
            ax.errorbar(
                x,
                y,
                yerr=region["area_error_bound_km2"] / 1e6,
                color=color,
                marker="o",
                markersize=5,
                capsize=3,
                label=r["strategy"],
            )
        ax.set(
            xlabel="Mean added delay over received packets (ms)",
            ylabel="Candidate area (million km²)",
            title=f"{endpoint} — W3",
        )
        ax.grid(alpha=0.2)
    fig.suptitle(
        "Area is a secondary model metric, not verified location privacy; grey = 10 seeded random replays"
    )
    handles, labels = axes[0].get_legend_handles_labels()
    if handles:
        fig.legend(handles, labels, loc="outside lower center", ncol=4, frameon=False, fontsize=8)
    savefig(fig, directory, "phase3_privacy_latency")

    fig, axes = plt.subplots(1, 3, figsize=(14, 5), constrained_layout=True)
    for ax, endpoint in zip(axes, endpoints, strict=True):
        for r in runs:
            if r["endpoint"] != endpoint or r["window"] != 2 or "speed_sensitivity" not in r:
                continue
            sensitivities = r["speed_sensitivity"]
            ax.plot(
                [v["speed_km_per_ms"] for v in sensitivities],
                [v["cbg"]["earth_fraction"] for v in sensitivities],
                marker=".",
                color=COLORS[r["strategy"]],
                label=r["strategy"],
            )
        ax.set(
            xlabel="Assumed RTT propagation speed (km/ms)",
            ylabel="Candidate area / Earth area",
            title=endpoint,
            ylim=(-0.02, 1.02),
        )
        if ax.get_legend_handles_labels()[0]:
            ax.legend(fontsize=7)
        ax.grid(alpha=0.2)
    fig.suptitle("Sensitivity only: independent empirical bestline calibration UNAVAILABLE")
    savefig(fig, directory, "phase3_calibration_sensitivity")


def number(value, places=3):
    return "unavailable" if value is None else f"{value:.{places}f}"


def report(data, directory):
    q, pairs, runs, policy = data["quality"], data["pairs"], data["runs"], data["policy"]
    lines = [
        "# Mirage Phase 3 — 配对参考、数据校准审计与历史策略留出评估",
        "",
        f"生成时间：{data['generated_at']}。所有 RTT 为真实 Atlas 应答；所有附加延迟为离线重放，`actual_delay_injected=false`。",
        "",
        "## 结论与门槛",
        "",
        f"本轮计划420包，Atlas记录实际发送 {data['recorded_sent']} 个 ping 请求、{data['recorded_received']} 个成功应答、{data['recorded_sent'] - data['recorded_received']} 个已发送无应答；配置包数与实际sent相差 {data['configured_minus_reported_sent']}，这部分不伪造为丢包。参考来自新加坡公开 Anchor 2497 的真实同向测量。服务器与探针均没有独立核实坐标，真值误差/覆盖率保留 null。",
        "",
        "| 门槛 | 结果 |",
        "|---|---|",
    ]
    for key, value in data["gates"].items():
        lines.append(f"| {key} | {value} |")
    lines += [
        "",
        "候选区域扩大不能证明成功迁移到新加坡，也不能单独证明实际隐私提升。OracleAdaptive 用当前所有有效来源 RTT 优化；DeployableHistorical 只用 W1/W2 的五个训练来源，策略在 W3 前冻结。未知 US/AU 使用预先固定 +25ms，因此这两个未知来源的行为与 Fixed25 完全相同，不能声称 Adaptive 对未知来源胜出。",
        "",
        "## Initial Data Audit / P0",
        "",
    ]
    audit_path = directory / "phase3_audit.json"
    if audit_path.exists():
        audit = read(directory, audit_path.name)
        lines += [
            f"首轮离线审计通过：`{audit.get('p0_passed')}`；原始输入哈希与重放、坐标/单位、负时延与预算检查详见 phase3_audit.json。",
            "",
        ]
    lines += [
        "首轮 datawave Original 的粗网格中点 20,754.63km²，上下界 [1,729.55,39,779.71]km²；depth=7 收紧为 [8,755.86,17,727.92]km²。该组约束满足单一支配球帽条件，解析面积 12,910.27km²。后续使用 depth=7，同时给出网格上下界与可适用的解析值。",
        "",
        "实际混合 fw=4790（DE，4750系列，无mver）与 fw=5130/mver=2.6.4（5000系列），依照对应格式解释共享字段，保留未知原始字段与lts。统计 min/median/P95/range 均来自收到的包；小样本 P95 只是描述值。",
        "",
        f"新数据无损重放：`{data['lossless_normalized_replay']}`。raw SHA256 `{data['raw_sha256']}`；session SHA256 `{data['session_sha256']}`；frozen policy SHA256 `{data['frozen_policy_sha256']}`。",
        "",
        "## Probe Quality / P1",
        "",
        "相同七个公开 IPv4 ICMP 来源，三个自有服务器 + 一个 SG Anchor；每个来源每目标每窗配置五包。W1/W2/W3 计划 UTC 12:09/12:24/12:39（新加坡 20:09/20:24/20:39），15 分钟间隔，12:40UTC 自动停止。计划315个自有目标包 +105个Anchor包；部分aliyun批次实际sent只有3或4，以下发送数采用原始记录，不补齐。原始结果通过 results 时间范围完整获取，未使用只保留最后一窗的 latest。",
        "",
        "| 目标 | 窗口 | 来源 | 应答/发送 | min | median | P95 | range (ms) |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for row in sorted(q, key=lambda x: (x["endpoint"], x["window"] or 0, x["country"])):
        lines.append(
            f"| {row['endpoint']} | W{row['window'] + 1 if row['window'] is not None else '?'} | {row['country']} / {row['probe_id']} | {row['received']}/{row['sent']} | {number(row['min_ms'])} | {number(row['median_ms'])} | {number(row['p95_ms'])} | {number(row['range_ms'])} |"
        )
    lines += [
        "",
        "每批至少三个有效应答才能进入配对与定位分析；不满足的批次保留质量记录，未补值，也未挑选其他探针替换。异常来源、失败、duplicate、固件、源 IP、时间戳和包级 JSON 均在 phase3_analysis.json / phase3_raw.json。Atlas timestamp 表示批次开始时间，规范化旧字段 finished_at 在此不解释成最后回复时间。",
        "",
        "![RTT distributions](phase3_rtt_distribution.png)",
        "",
        "## Traceroute Findings",
        "",
        "五条一次性 ICMP 路由诊断：HK→andnode / HK→datawave / HK、SG、JP→aliyun。每 hop 一包，max_hops=32，Paris 默认16；实际结果还可能包含 hop=255 的目标探测。它不代表存在 255 个路由跳点。中间节点 RTT 不单调，不能相减作为链路时延，也不能仅靠 IP 标签确认路由城市或反向路径。",
        "",
        "| 测量 | 来源 | 目标 | 目标应答 | 目标 RTT(ms) |",
        "|---|---|---|---|---|",
    ]
    countries = {r["probe_id"]: r["country"] for r in q}
    for trace in data.get("traceroutes", []):
        dest = [
            p.get("rtt")
            for h in trace["hops"]
            for p in h["replies"]
            if p.get("from") == trace["target_ip"]
        ]
        lines.append(
            f"| {trace['measurement_id']} | {countries.get(trace['probe_id'])} / {trace['probe_id']} | {LABELS[trace['target_ip']]} | {trace['destination_seen']} | {number(dest[-1] if dest else None)} |"
        )
    lines += [
        "",
        "本轮 JP→aliyun 有 Echo 与诊断目标应答；首轮全超时不是持续不可达的证据。SG→aliyun 诊断约439.8ms，与配对 ping 的高 RTT 相符；HK→andnode 与 HK→datawave 的诊断也呈明显不同的时延。可确认来源/路径依赖，尚不能把原因唯一归为跨境绕行、机房位置或限速。未进行第二次 traceroute，单次结果不能证明路由随时间改变。",
        "",
        "另对已出现的41个公开hop IP查询RIPEstat/RIS前缀origin ASN，没有主动发送新ICMP。ASN对应查询时的前缀origin，不等于路由器所有者、完整BGP AS_PATH、测量时快照或物理城市；私网/未知项不补值。",
        "",
        "| 来源→目标 | 观察到的公开IP前缀origin ASN序列（连续相同项合并，省略缺项） |",
        "|---|---|",
    ]
    for trace in data.get("traceroutes", []):
        sequence = trace.get("observed_ip_prefix_origin_asn_sequence", [])
        lines.append(
            f"| {countries.get(trace['probe_id'])}→{LABELS[trace['target_ip']]} | {' → '.join('/'.join(str(a) for a in asns) for asns in sequence)} |"
        )
    lines += [
        "",
        "![Route diagnostics](phase3_route_diagnostics.png)",
        "",
        "## Paired Singapore Reference / P2",
        "",
        "参考 `203.119.15.254`，公开 Anchor 2497，官方上报坐标 (1.2951663,103.7898406)。关联 Probe 6996 的上报坐标略有差别，均未独立勘测。fqdn 的 AS12008 标签不作为当前 ASN 真值。只配对相同 probe / 地址族 / VP→endpoint 方向 / 同窗且开始时间相差≤60s 的数据。",
        "",
        "![Paired actual RTT](phase3_paired_singapore.png)",
        "",
        "## Physical Feasibility",
        "",
        "`reference_min < real_min` 表示按样本最小值匹配需要减小 RTT，纯附加延迟不能实现。`real_min > reference_max` 是五包观测区间完全分离的更强描述证据；观测区间不是统计置信区间，也不是可证明的网络时延上下界。即使参考较慢，required_delay>50ms 也超出本轮单包预算。",
        "",
        "| 端点 | 有效配对 | min需减RTT | 观测区间分离 | 单源+50ms内可行 | 双向cluster重采样可行率范围 |",
        "|---|---|---|---|---|---|",
    ]
    for endpoint in ("andnode", "aliyun", "datawave"):
        rows = [r for r in pairs if r["endpoint"] == endpoint and r["status"] == "paired"]
        band = data["bootstrap"][endpoint]["point_feasible_within_50ms"]
        limits = band["descriptive_95_percentile_band"] if band else None
        lines.append(
            f"| {endpoint} | {len(rows)} | {sum(r['point_target_below_original'] for r in rows)} | {sum(r['observed_range_target_below_original'] for r in rows)} | {sum(r['point_feasible_within_50ms'] for r in rows)} | {limits} |"
        )
    lines += [
        "",
        "上述 95% percentile 范围按 source/time 双向 cluster 重采样2000次，固定seed42，仅有7个来源和3个时间簇，且缺失配对不补值；它仅为探索性分布，不能据此给出稳健的总体推断。每个配对的精确 gap、两端时间戳与 observed ranges 见 JSON。",
        "",
        "![Target feasibility](phase3_feasibility.png)",
        "",
        "## Oracle vs Deployable Policies / P3",
        "",
        f"策略冻结时间 `{policy['frozen_at']}`，历史输入 SHA256 `{policy['historical_input_sha256']}`。训练 W1/W2 与 SG/JP/HK/DE/ZA；测试 W3 和 US/AU。参数协议在观察 W1 后、W2 前登记，属于探索性实验，不冒充完全盲预注册。",
        "",
        "正式冻结包含两窗的全部五个训练来源。早先因第二窗结果分批上传而生成的不足来源快照已标记无效并保留为 phase3_frozen_policy.invalid-incomplete.json，没有进入最终评估；创建入口现在要求训练来源齐全后才写入正式策略。",
        "",
        "所有策略重放相同 received packet 集合，测量统计量 min，最大附加50ms、received packet加权均值≤25ms，随机seed0–9；随机 draws 超均值预算时按同一比例缩放。FixedMatchedOracle 与 FixedMatchedDeployable 分别匹配两种策略的实际 received packet平均成本。",
        "",
        "OracleProfile 使用同窗实测 SG min，缺参考来源加0ms，不引入合成参考；先非负、单包50ms截断，再投影到平均25ms，因此未满足profile的残差明确保留。OracleAdaptive 使用当前完整 RTT 优化区域代理。DeployableHistorical 只用历史训练包求同一优化，再静态截断每来源≤25ms，未知来源固定25ms。这个保守cap保证任意丢包组合下预算成立，但可能牺牲区域优化收益。已保存 exact source-IP 查表，仍是离线执行策略，不是内核整形/VPN。",
        "",
        "## Held-out Evaluation",
        "",
        "W3，全体有效来源，两种攻击者：球面 CBG-inspired caps 和未校准 WLS。CBG 不是完整原论文复现；WLS 把时延上界当成距离，没有真实位置精度保证。US/AU 单独作为未知来源集合时只有两个点，WLS 必须 unavailable；CBG 与配对 RTT 残差仍可报告。",
        "",
        "| 端点 | 策略 | 平均+ms | 最大+ms | 面积中点Mkm² | 面积上下界Mkm² | SG标签在CBG内 | WLS→SG标签km | 配对min平均绝对残差ms |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in runs:
        if r["window"] != 2 or r["strategy"].startswith("Random"):
            continue
        loc = r["locators"]["all"]
        region = loc["cbg"]
        lines.append(
            f"| {r['endpoint']} | {r['strategy']} | {number(r['mean_added_ms'])} | {number(r['max_added_ms'])} | {number(region['area_estimate_km2'] / 1e6, 5)} | [{number(region['area_lower_km2'] / 1e6, 5)}, {number(region['area_upper_km2'] / 1e6, 5)}] | {loc['cbg_contains_sg_reported_reference']} | {number(loc['wls_to_sg_reported_reference_km'])} | {number(r['paired_mean_absolute_residual_ms'])} |"
        )
    lines += [
        "",
        "公平成本比较（W3；只有候选面积下界高于对照上界，才把面积优势视作超过本网格误差；这仍非隐私效果）：",
        "",
        "| 端点 | 比较 | 同成本平均ms | 面积超过数值误差 |",
        "|---|---|---|---|",
    ]
    for endpoint in ("andnode", "aliyun", "datawave"):
        selected = {
            r["strategy"]: r for r in runs if r["endpoint"] == endpoint and r["window"] == 2
        }
        for a, b in (
            ("OracleAdaptive", "FixedMatchedOracle"),
            ("DeployableHistorical", "FixedMatchedDeployable"),
        ):
            if a not in selected or b not in selected:
                continue
            left, right = selected[a], selected[b]
            advantage = (
                left["locators"]["all"]["cbg"]["area_lower_km2"]
                > right["locators"]["all"]["cbg"]["area_upper_km2"]
            )
            lines.append(
                f"| {endpoint} | {a} vs {b} | {number(left['mean_added_ms'])} | {advantage} |"
            )
    lines += [
        "",
        "Deployable 与 Fixed25 在 US/AU 两个未知来源上使用同样的+25ms。即便全体来源的等成本区域比较获胜，未知来源的差异也不能归于学习策略。没有独立核实地理真值，不能报告 true-error/coverage 提升。aliyun 高 RTT 可使 CBG 接近全球饱和，需要一起报告 Earth fraction；不得将已接近100%的微小扩大作为强效果。",
        "",
        "缺失来源的影响：首轮 JP→aliyun 0/3 时 Original 候选区域约占全球99.26%；本轮前两窗 JP 最小RTT约89.7ms并成功参与约束时，降至约41.9%。不同批次/来源集合不能作策略因果比较；这也说明可达性差异会支配面积指标。",
        "",
        "![Privacy latency comparison](phase3_privacy_latency.png)",
        "",
        "## CBG Calibration Sensitivity",
        "",
        "独立已核实 calibration endpoints / empirical bestline：**unavailable**。三个自有端点与一个 Anchor 不满足独立真值校准要求。图中比较100/150/200/299.792458 km/ms 速度假设；它是 sensitivity sweep，不称为校准前后提升。精确数值与区域上下界见每次run的 speed_sensitivity。",
        "",
        "![Uncalibrated speed sensitivity](phase3_calibration_sensitivity.png)",
        "",
        "## Limitations and Recommendation for Phase 4",
        "",
        "P0–P3 到此停止。当前仍缺服务器可信城市/机房区域与误差范围、独立bestline校准、更大的来源/time holdout，以及无需当前原始RTT的GeoIP/ASN泛化策略。真实注入尚未通过研究门槛，未修改生产接口、qdisc、防火墙、Mihomo 或 VPN。下一步应先核实目标位置、增加独立来源与参考端点；若仅区域单调扩大而目标profile不可行，研究重点应转向未知GeoIP/ASN与协议泄露下的预算决策。namespace真实注入需要下一阶段单独确认与设计。",
        "",
        "## Reproduction",
        "",
        "```text",
        "pixi run atlas-audit",
        "pixi run atlas-phase3 fetch",
        "pixi run atlas-phase3 traces",
        "# freeze 在 W3 开始前且 W1/W2 数据完整后执行一次；禁止覆盖已冻结策略",
        "pixi run atlas-phase3 freeze",
        "pixi run atlas-phase3 evaluate",
        "pixi run atlas-phase3-report",
        "```",
        "",
        "所有fetch为有界公开GET；没有创建测量/注入命令。再次fetch只更新Phase3缓存，不改首轮raw/session/analysis。协议与冻结策略、原始数据、质量表、分析 JSON、6组PNG/SVG均保存在本目录，忽略Git。首次测量创建与诊断截图亦保存于此。",
        "",
        "Primary sources: [Atlas result format](https://atlas.ripe.net/docs/apis/measurement-result-format/) · [Version 5000](https://atlas.ripe.net/docs/apis/measurement-result-format/version-5000/) · [User-defined measurements](https://atlas.ripe.net/docs/getting-started/user-defined-measurements) · [Public anchor listing](https://atlas.ripe.net/docs/apis/rest-api-manual/anchors/listing-anchors/).",
        "",
    ]
    (directory / "phase3_calibration_report.md").write_text("\n".join(lines), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=DIRECTORY)
    args = parser.parse_args()
    data = read(args.directory, "phase3_analysis.json")
    figures(data, args.directory)
    report(data, args.directory)
    print(args.directory / "phase3_calibration_report.md")


if __name__ == "__main__":
    main()
