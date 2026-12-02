"""Render cached Atlas results without scheduling or fetching measurements."""

import json

import matplotlib
import numpy as np

from backend.measurement.atlas import DIRECTORY

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.colors import LogNorm  # noqa: E402


def report():
    session = json.loads((DIRECTORY / "session.json").read_text(encoding="utf-8"))
    analysis = json.loads((DIRECTORY / "analysis.json").read_text(encoding="utf-8"))
    plan = json.loads((DIRECTORY / "plan.json").read_text(encoding="utf-8"))
    names = {t["ip"]: t["name"] for t in plan["targets"]}
    endpoints = session["targets"]
    probes = sorted({r["atlas_probe_id"] for r in session["observations"]})
    rows = {(r["target_ip"], r["atlas_probe_id"]): r for r in session["observations"]}
    matrix = np.full((len(probes), len(endpoints)), np.nan)
    labels = []
    for i, probe in enumerate(probes):
        metadata = (
            next(
                r["atlas_probe_metadata"]
                for r in session["observations"]
                if r["atlas_probe_id"] == probe
            )
            or {}
        )
        labels.append(f"{metadata.get('country_code', '?')} #{probe}")
        for j, endpoint in enumerate(endpoints):
            samples = [
                s["rtt_ms"]
                for s in rows.get((endpoint["ip"], probe), {}).get("samples", [])
                if s["rtt_ms"] is not None
            ]
            if samples:
                matrix[i, j] = min(samples)
    policies = ("original", "fixed", "target_profile", "adaptive")
    runs = {(r["measurement_id"], r["comparison_policy"]): r for r in analysis["runs"]}
    fig, axes = plt.subplots(2, 2, figsize=(14, 10), layout="constrained")
    ax = axes[0, 0]
    color = plt.colormaps["viridis"].copy()
    color.set_bad("#e2e8f0")
    im = ax.imshow(matrix, norm=LogNorm(vmin=0.5, vmax=500), cmap=color, aspect="auto")
    for i in range(len(probes)):
        for j in range(len(endpoints)):
            value = matrix[i, j]
            ax.text(
                j,
                i,
                f"{value:.2f}" if np.isfinite(value) else "NO REPLY",
                ha="center",
                va="center",
                fontsize=9,
                color="white" if np.isfinite(value) else "black",
            )
    ax.set(
        xticks=range(len(endpoints)),
        xticklabels=[names.get(e["ip"], str(e["measurement_id"])) for e in endpoints],
        yticks=range(len(probes)),
        yticklabels=labels,
        title="Measured minimum packet RTT (ms)",
    )
    fig.colorbar(im, ax=ax, label="RTT (ms, logarithmic color)")
    ax = axes[0, 1]
    received = [
        sum(r["received"] for r in session["observations"] if r["target_ip"] == e["ip"])
        for e in endpoints
    ]
    sent = [
        sum(r["requested_count"] for r in session["observations"] if r["target_ip"] == e["ip"])
        for e in endpoints
    ]
    ax.bar(range(len(endpoints)), received, label="Echo replies", color="#16a6a1")
    ax.bar(
        range(len(endpoints)),
        np.subtract(sent, received),
        bottom=received,
        label="No reply",
        color="#f59e0b",
    )
    ax.set(
        xticks=range(len(endpoints)),
        xticklabels=[names.get(e["ip"], str(e["measurement_id"])) for e in endpoints],
        ylim=(0, max(sent) + 3),
        ylabel="Packets",
        title=f"Actual ICMP reception: {sum(received)}/{sum(sent)}",
    )
    ax.legend()
    for j, (got, total) in enumerate(zip(received, sent)):
        ax.text(j, total + 0.5, f"{got}/{total}", ha="center")
    summary = []
    colors = ["#64748b", "#3b82f6", "#f59e0b", "#16a6a1"]
    for k, policy in enumerate(policies):
        area, delay = [], []
        for endpoint in endpoints:
            run = runs[(endpoint["measurement_id"], policy)]
            metrics = run["result"]["metrics"]
            region = run["result"]["obfuscated"][0]["cbg"]
            value = region["area_estimate_km2"] / 1e6
            area.append(value)
            delay.append(metrics["mean_added_latency_ms"])
            summary.append(
                {
                    "endpoint": names.get(endpoint["ip"], str(endpoint["measurement_id"])),
                    "measurement_id": endpoint["measurement_id"],
                    "policy": policy,
                    "usable_vps": len(run["config"]["vps"]),
                    "area_million_km2": value,
                    "mean_added_rtt_ms": metrics["mean_added_latency_ms"],
                    "infeasible_vps": metrics["infeasible_vps"],
                }
            )
        x = np.arange(len(endpoints)) + (k - 1.5) * 0.2
        axes[1, 0].bar(x, area, width=0.2, label=policy, color=colors[k])
        axes[1, 1].bar(x, delay, width=0.2, label=policy, color=colors[k])
    for ax in axes[1]:
        ax.set_xticks(
            range(len(endpoints)), [names.get(e["ip"], str(e["measurement_id"])) for e in endpoints]
        )
        ax.legend(fontsize=8)
    axes[1, 0].set(
        yscale="log",
        ylabel="Million km² (log scale)",
        title="Simulated CBG candidate area (uncalibrated model)",
    )
    axes[1, 1].set(
        ylabel="Added RTT (ms)", title="Simulated mean added RTT; max 50 / mean budget 25 ms"
    )
    axes[1, 1].axhline(25, color="#dc2626", linestyle="--", linewidth=1)
    fig.suptitle(
        "Mirage / RIPE Atlas: measured ICMP input, simulated obfuscation\nProbe coordinates and GeoIP are references; no verified location or actual delay injection",
        fontsize=13,
    )
    fig.savefig(DIRECTORY / "comparison.png", dpi=160)
    fig.savefig(DIRECTORY / "comparison.svg")
    plt.close(fig)
    (DIRECTORY / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    lines = [
        "# Atlas 首轮实测与仿真对比",
        "",
        f"采集时间：{session['collected_at']}。三个一次性测量，共 {sum(sent)} 包，收到 {sum(received)} 个应答。",
        "",
        "| 端点 | 测量编号 | 策略 | 有效 VP | 候选面积 / M km² | 平均附加 RTT / ms | 目标不可行 VP |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in sorted(summary, key=lambda r: (r["measurement_id"], policies.index(r["policy"]))):
        lines.append(
            f"| {row['endpoint']} | {row['measurement_id']} | {row['policy']} | {row['usable_vps']} | {row['area_million_km2']:.5f} | {row['mean_added_rtt_ms']:.3f} | {row['infeasible_vps']} |"
        )
    lines += [
        "",
        "![四面板图](comparison.png)",
        "",
        "原始 RTT 来自 Atlas 包级报告；失败与丢包保留。计时分辨率未核实，不虚构计时上界。四策略复用同一批已收到的样本。CBG 使用未实测校准的速度模型，面积为数值估计。探针坐标是 Atlas 上报值，端点城市是 GeoIP 参考，无核实真值。目标新加坡 profile 来自合成模型，多个节点因原始 RTT 高于目标而不可行；本轮没有城市迁移或真实流量防护结论。上海端点高 RTT 令原始区域已覆盖几乎整个地球，需增加近端观测与校准后再谈可用定位。",
        "",
        "未重发 ping、未设置周期任务、未修改远端服务器或部署 VPN。",
    ]
    (DIRECTORY / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {
        "runs": len(summary),
        "sent": sum(sent),
        "received": sum(received),
        "report": str(DIRECTORY / "report.md"),
    }


if __name__ == "__main__":
    print(json.dumps(report(), ensure_ascii=False))
