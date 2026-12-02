# Mirage

**Adaptive Latency Obfuscation against Multi-Vantage-Point IP Geolocation**

可运行的研究型 RTT 定位实验室与 VPN 策略网页 Demo。Python / FastAPI，React + Vite + TypeScript，Leaflet 离线地图；**环境由 pixi 管理**。支持明确标记的合成场景，以及用户点击后从本机／SSH 采集真实 ICMP Echo RTT。时延注入为仿真，未建立 VPN 隧道或修改系统网络配置。

本文中未特别说明的文件路径相对于 `src/`；所有命令在项目根目录执行。研究资料集中于 `research/`。

## 启动（Windows / Linux）

安装 pixi 后，在仓库根目录执行：

```text
pixi install --locked
pixi run build
pixi run backend
```

打开 <http://127.0.0.1:8000>。`build` 会使用 pixi 中的 Node.js 执行 `npm ci` 并构建 React。Python 与 Node 版本及依赖由 `pixi.toml` / `pixi.lock` 管理；前端包由 `frontend/package-lock.json` 固定。不需要 uv、系统 pip、管理员权限或在线地图瓦片。

开发时分别在两个终端运行：

```text
pixi run backend
pixi run frontend
```

开发前端为 <http://127.0.0.1:5173>，通过 Vite 代理访问 `/api`。生产构建需在启动后端前生成；更改构建后刷新浏览器即可。完整 API 文档位于 <http://127.0.0.1:8000/docs>。

## 可操作的演示

**实测 RTT**：打开 <http://127.0.0.1:8000/#vpn>，选择测量来源与公网端点，发送每来源四个 ping，再选择期望位置和延迟预算。页面加载不发送探测。来源 IP 规则预览接受任意数值 IPv4 / IPv6；私有地址或缺少 GeoIP 记录时不会捏造位置。

首次安装本地 GeoIP 数据：

```text
pixi run geoip-download
```

默认使用 DB-IP City Lite 2026-10 MMDB，支持 IPv4 / IPv6，校验官方发布的未压缩 MMDB SHA1。数据库文件忽略 Git；版本、校验值与许可证保存在 `data/geoip/manifest.json`。按 DB-IP 的 CC BY 4.0 要求，网页提供 [IP Geolocation by DB-IP](https://db-ip.com) 归属链接。GeoIP 标签是近似城市，不是已验证物理位置；本机坐标需手工核实，TUN/NAT 的出口可能不同。

GeoIP、实测 RTT 和期望标签分别保存。加时延不能降低原始 RTT，不能修改 GeoIP 数据库，也不能保证攻击者定位到期望城市。真实样本与失败记录存放在忽略 Git 的 `experiments/private/latest.json`；完整分析与配置可从页面下载。测量配置的 `data_source=measured`、`measured_samples_ms` 和测量来源元数据可以无损重放，丢包不会补成 RTT 为零或合成样本。定位分析使用计时精度上界；原始记录保存计时值。

命令行采集与离线分析示例（将公网地址／SSH 别名替换为自己的端点）：

```text
pixi run measure --observers local --targets 8.8.8.8 --count 4
pixi run measure --observers local ssh:your-alias --targets YOUR_PUBLIC_IP --count 4
pixi run measure-report
```

`measure-report` 只分析已保存样本，生成 `experiments/private/analysis.json` 与 `summary.json`，不发送新的探测。优先用自有或明确允许 ICMP 的单播端点；解析域名后固定一个公网 IP，记录每节点失败、回复地址、丢包与精度。SSH 仅使用配置中指向公网数值 IP 的普通别名，非交互认证与现有主机信任记录；不修改 SSH 配置。

1. 默认展示深圳用户、新加坡 VPN 和七个 VP；全部为明确标记的合成 RTT。
2. 在首页选择延迟策略并填写每节点采样次数，然后点击 **运行模拟**。固定延迟可直接填写毫秒值。实测配置显示已有样本总数，可点击 **重放样本**。
3. 点击 **编辑地图** 后可拖动标记，或选择地图点击动作。可在 **高级设置 → 探测节点** 编辑路由、地址族、路径和噪声。
4. 选择 **Full RTT Override** 自动切到自由仿真；逐行填观测 RTT，空值使用策略默认 RTT。支持 JSON / YAML / `id,rtt_ms` CSV 导入和 JSON 策略保存。
5. 首页先显示默认场景结果。修改参数后，点击 **运行模拟** 更新地图和指标。可在 **高级设置** 启用参数变化后自动计算，或展开 **定位详情** 查看面积区间和误差。
6. 切回**物理约束**时，完整覆盖自动改为 **Target Profile**，保留刚输入的逐点 RTT 与默认 RTT 为目标；需要降低原始 RTT 的目标保留原值，并标记不可行与残差。也可在目标来源下拉框改用 VPN 参考 RTT、VPN 坐标或自定义位置。
7. 在**策略对比**页比较五种基础策略及 Adaptive，设置重复次数并查看 95% Student-t 均值区间。完整覆盖以方形与“仅仿真”标签区分。
8. **导出实验**生成 ZIP：`results.json`、`results.csv`、完整配置 JSON/YAML/CSV、基础策略 `comparison.json` 和 `comparison.svg`；选择 Adaptive 时额外纳入该策略。导出对比使用当前配置参数和 UI 重复次数。

基础 RTT 留空时，坐标决定合成时延。手填基础 RTT 是独立观测，拖动坐标不会重算该手填值；违反传播下界会产生提示。模型假设与位置坐标可在“高级设置 → 实验配置与模型参数”中修改。

## 策略与定位器

| 模式 | 逐采样行为 | 范围 |
| --- | --- | --- |
| Original | 保持原始 RTT | 对照 |
| Fixed | `r + delta`，delta ≥ 0 | delay-only |
| Randomized | `r + nonnegative_random_delay` | Uniform / 真正非负截断 Normal / Log-normal |
| Full Override | 每 VP 覆盖全部样本，缺省节点使用默认值 | 仅仿真；可降低 RTT，但逐项标记不可行 |
| Target Profile | `max(r, target)`，记录残差 | delay-only；目标可用 VPN 参考 RTT 或参考位置坐标 |
| Composite | 顺序组合 fixed/randomized/target；最多一个 target | delay-only；UI 提供 target → fixed → random，导入配置支持其他顺序 |
| Adaptive | SLSQP 优化区域代理或目标残差 | delay-only；最大及样本加权平均预算、未知 VP 回退、显式收敛状态 |

`RTT × speed / 2` 产生球面距离上界，不是精确距离。**CBG-inspired** 返回全球球面候选区域的保守近似及面积上下界，支持可选的逐 landmark bestline LP 校准（未配置时保留原速度模型）。这不是经典 CBG 完整复现，经验校准也不能保证覆盖新路径。`candidate_region`、`resolution_limited`、`inconsistent`、`unconstrained` 具有不同含义；CBG 不强行返回一个坐标。

另有多起点加权最小二乘（WLS）与最快三个 VP 的 RTT 加权球面质心。二者至少需要三个不同坐标的 VP；没有足够信息时不返回位置。WLS 误差不是 CBG 的定位误差；未经核实的实测坐标只报告参考距离，真值误差与包含率为 null。

不同端点按路径、地址族及协议独立定位（旧配置保留 `route:family` 键）。VPN 标签表示测量**VPN 出口端点**，不是穿越隧道到客户端的完整路径。真实端点误差与用户误差分别记录，不把定位到代理出口误报成定位到用户。详见 [问题定义与模型边界](../research/our_paper/related_work.md)。

## 配置与 API

- `GET /api/default`：完整默认实验。
- `POST /api/simulate`：完整 `ExperimentConfig` → 样本、两套定位结果、时延成本与警告。
- `POST /api/compare`：`{config, strategies, repetitions}` → 配对重复对比。
- `POST /api/config/import`：`{format, content}`；`POST /api/config/export?format=yaml`：完整配置转换。
- `POST /api/profile/import`：`{format, content, default_rtt_ms}` → 策略配置。
- `POST /api/export`：`{config, include_comparison, repetitions}` → ZIP。
- `GET /api/health`：状态与固定的 `real_network_enabled: false`。
- `GET /api/lab/inventory`、`geoip/status`、`latest`：节点、本地数据库与最近一次样本；不会发 ping。
- `POST /api/lab/geoip/lookup`：`{ips}`；`POST /api/lab/resolve`：`{host}`。
- `POST /api/lab/probe`：`{observers, targets, count, timeout_ms}`；一次最多 5 来源 × 3 公网端点 × 6 包，具有超时边界。
- `POST /api/lab/analyze`：`{target_ip, target, strategy, delay_ms, budget_ms, local_location?}`，读取最近真实样本，返回配置、策略仿真与排除原因。
- `POST /api/lab/source-plan`：`{source_ip, baseline_ms, target, budget_ms}`，手工输入事件的规则预览。

完整配置见 `experiments/configs/default.yaml`；覆盖策略见同目录 `override.yaml` / `override.csv`。完整配置 CSV 为 `field,json_value`（字段中保存 JSON，保证嵌套字段无损），RTT profile CSV 为 `id,rtt_ms`。两者用途不同，避免把仅包含 RTT 的表误当成完整拓扑。

配置 schema 版本为 1，未知字段、重复 VP id、负延迟、非有限数值、无中继位置的 Relay 路径均拒绝。手填基础 RTT 的物理不一致保留为仿真输入并报告。Full Override 必须同时声明 `simulation_only=true` 和 `physical_mode=false`。

Target Profile 的 `profile_override=true` 使用 `overrides` 与 `default_rtt_ms` 作为逐点目标；否则使用参考 RTT 或位置坐标。Composite 的目标阶段根据当时已有时延判断可行性，不仅检查最初 RTT。

`strategy.delay_budget_ms` 可选，限制每个样本的总附加 RTT；Composite 还会限制整条策略链的总值。实测配置忽略合成噪声与 `samples` 参数，保留每个 VP 实际收到的样本数。实测重复比较只改变策略随机性，不会重新采集网络噪声。GeoIP 参考误差、包含率与理想场景真值误差不能混用。

## 检查与可复现实验

```text
pixi run test
pixi run lint
pixi run build
pixi run browser-install
pixi run smoke
pixi run experiments
```

浏览器验收由 Playwright 自动启动后端／Vite；只需第一次下载 Chromium。Linux 可能需要系统浏览器运行库，可使用已有浏览器依赖或在 CI 的 Playwright 镜像中运行。若本地端口已被占用，先停止已有服务。

默认批量套件运行 **16 个 covering scenarios × 5 种基础策略 × 3 次重复**：3/5/10/20 VP、局部/全球地理分布、IPv4/IPv6 标签、0/1/3 异常路径、固定/抖动 RTT、0/20/50ms 预算和 150/200/250km/ms 速度假设。每个 VP 数量都覆盖这些维度，但不是全因子笛卡尔积。导出 `results.csv`、`results.json`、完整重放 `configs.json`、`comparison.svg` 和 `vp-stability.svg`。

```text
pixi run python -m backend.experiments --seed 42 --repetitions 5 --output src/experiments/results/custom
pixi run python -m backend.experiments --config src/experiments/configs/default.yaml --repetitions 5 --output src/experiments/results/replay
```

合成基线结果保存在 `experiments/results/baseline/`，不代表真实网络测量或已验证的隐私收益。面积上下界是数值近似边界；Student-t 区间是重复实验均值的不确定性，两者不能混淆。随机整形与网络噪声使用独立种子流，策略比较不改变原始样本。

`--config` 重放保存的单个配置，输出与 UI 一致的 ZIP 并保留配置中的 seed；`--seed` 用于生成覆盖套件。

## 论文与扩展状态

`../research/our_paper/introduction.md`、`introduction_zh.md` 保留首阶段初稿，四个 RQ 和 **Proposed Contributions**。Phase 2 新增 `threat_model.md`、`methodology.md`、`experiment_design.md` 与 `results_preliminary.md`，对应实际运行的合成结果及旧实测数据重放。`references.bib` 与 `related_work.md` 登记核查范围及尚待完成的综述；没有实网防护效果结论。

`backend/adapters/geoip/` 已实现本地 GeoIP；`backend/measurement/` 已实现 Windows .NET Ping、Linux ping 与 SSH 采集、原始记录和实测分析。`namespace_lab.py` 提供单独显式执行的 Linux 隔离整形实验入口，当前环境只生成计划。Mihomo/sing-box 解析、VPN 隧道、入站 ICMP 捕获、真实 TCP/UDP 测量与全系统网络防护仍未实现。网页 `DisabledNetworkAdapter` 拒绝 apply 请求；`real_network_enabled=false` 表示网页流量整形禁用，`real_probes_supported=true` 表示显式测量可用。

代码按 `models / simulator / geolocation / obfuscation / api / adapters` 分层。Natural Earth 离线底图为公有领域数据，来源记录于 `frontend/src/data/README.md`。项目本身采用 MIT License。

本次实际执行的检查、浏览器验收范围与未验证部分记录于 [VALIDATION.md](VALIDATION.md)。

## Phase 2 增量

新增 **VP 数据库**、**路由与协议**、**批量实验**页面。`/#experiments` 可直接查看已运行结果并下载五文件 ZIP；`/#leakage` 对比 Direct / Full Tunnel / Split Tunnel / IPv6 Leakage / Custom。默认只保护 ICMP，可显式选择 TCP/UDP 模拟。已有 ICMP 实测不能换地址族、协议或路由端点冒充新测量。

Adaptive 的 `delay_budget_ms` 限制最大附加 RTT（未设时取 50ms），`average_budget_ms` 限制实际收到样本的加权均值，`latency_weight` 控制成本惩罚，`unknown_delay_ms` 控制未知 VP 常数回退，`training_vp_ids` 选择策略可见节点，`objective` 选择区域代理或目标残差。优化报告包含每 VP 的延迟、收敛状态和版本；没有全局最优或城市迁移保证。

自定义 VP 文件格式见 `experiments/configs/vp_catalog.example.json`。JSON 支持版本和记录列表，CSV 使用同名列。CIDR 最长前缀匹配支持双栈；国家/城市/ASN 可筛选。导入保存至忽略 Git 的 `experiments/private/vp_catalog.json`。示例中的文档地址只供导入演示，不是探测目标。

- `GET /api/phase2/catalog?country=SG&city=Singapore&asn=64512`：本地自定义记录。
- `POST /api/phase2/catalog/import`：`{format:"json"|"csv",content}`。
- `POST /api/phase2/catalog/lookup`：`{ips}`，自定义 CIDR 优先，再查 MMDB。
- `POST /api/phase2/calibration`：`{samples:[{distance_km,rtt_ms,data_source,ground_truth_verified,evidence}],baseline_speed_km_per_ms:200}`；返回逐 VP bestline，可填入配置的 `vps[].calibration` 后导入。
- `POST /api/phase2/leakage`：完整配置，返回三协议估计与 DNS/WebRTC 情景标签。
- `POST /api/lab/paired-reference`：`{real_ip,reference_ip,target,local_location?,observer_locations?}`，使用现有矩阵生成同方向的实测参考配置。
- `GET /api/phase2/experiments`、`experiments/figure`、`experiments/download`：只读汇总、PNG、ZIP。
- `POST /api/phase2/experiments/run`：`{seeds:[42,43,44]}`，运行本地合成计算。
- `GET /api/phase2/namespace-plan?delay_ms=30`：只生成隔离实验计划，无执行 API。

```text
pixi run phase2-experiments
pixi run phase2-measured
pixi run agent --endpoint local_machine
pixi run namespace-plan --delay-ms 30
```

前两条分别生成公开合成结果与私有实测重放；后两条默认 disabled / plan-only，不发送探测、不整形。Agent 配置位于 `experiments/configs/endpoints.yaml`；启用自有端点前填写数值公网白名单、坐标来源和 `enabled: true`。`--inventory` 可读本机接口；`--discover-public` 显式查询 HTTPS 出口，不能证明 ICMP 出口一致。

Linux 隔离机器上可显式使用 `pixi run namespace-plan --delay-ms 30 --execute`（需 root、iproute2、ping）。只在新 namespace/veth 上延迟 IPv4 Echo Reply，并在 finally 清理本次创建资源；没有修改宿主默认路由或现有 qdisc。本轮未在 Linux 执行，不应将计划或模拟清理测试当成实网成功日志。

合成套件 228 次结果与六幅 PNG/SVG 图在 `experiments/results/phase2/`。7 VP / 最大 50ms 条件下，Fixed 与 Adaptive 同为平均 25ms，Adaptive 候选面积中点更大；未知 VP 回退 0ms 时没有显示留出节点保护。具体数值、适用范围与下一步见 [初步结果](../research/our_paper/results_preliminary.md)。

## RIPE Atlas 增量

VPN 页面新增 Atlas 多地点实测面板：填写最多三个已有 ping 测量编号，保留包级 RTT、失败和丢包，比较 Original / Fixed +25ms / Singapore Target Profile / Adaptive（最大 50ms、平均预算 25ms），可下载分析或载入 RTT 实验室。页面加载和缓存刷新只读本地数据；显式导入调用 Atlas GET，不创建测量。目标 profile 目前仍由合成模型生成，附加延迟仍为仿真。

```text
pixi run atlas --prepare
pixi run atlas --measurement-ids <MID_1> <MID_2> <MID_3>
pixi run atlas-report
```

`--prepare` 只查询连接的公开 IPv4 探针并生成私有计划，默认 SG/JP/HK/US/DE/AU/ZA 各一个，同一组来源测三个已有 SSH 服务器，每来源三包；63 包、预计 126 积分。可在登录的 Atlas 网站按计划创建一次性测量，也可将带创建权限的 key 保存到忽略 Git 的 `experiments/private/ripe_atlas_api_key.txt` 或环境变量 `RIPE_ATLAS_API_KEY`，再**显式**运行 `pixi run atlas --create`。key 只作为请求头发送，不进入网页和实验导出；没有自动提交、周期任务或超时重试。重复或结果未知的同一计划会拒绝再次提交，先检查账户记录。

首轮实际测量已完成：63 包收到 60 个应答，12 组分析无错误，详见 [Atlas 实测记录](../research/our_paper/atlas_results.md)。原始数据、完整配置与图表保存在 `experiments/private/atlas/`，`atlas-report` 只重放缓存。Atlas 坐标是探针公开上报位置，未独立核实；包级浮点 RTT 不附加虚构计时上界。GeoIP 标签、WLS 参考距离与核实真值误差仍严格区分。

## Atlas Phase 3 配对实验

新增离线审计、完整时间窗导入、同来源/方向/地址族/时间配对、历史策略冻结和留出评估，不重复实现已有网页。四个已创建的有界测量（编号保存在忽略 Git 的 `experiments/private/atlas/`） 使用相同七个来源，三个自有端点与新加坡公开 Anchor 2497，三窗、每窗配置五包、15分钟间隔，在 2026-10-10 12:40UTC 自动停止。配置总计420包；真实统计必须使用 Atlas `sent`，部分批次少于五包，不能把配置差额当成丢包。

```text
pixi run atlas-audit
pixi run atlas-phase3 fetch
pixi run atlas-phase3 traces
pixi run python -m backend.measurement.atlas_route_metadata
pixi run atlas-phase3 freeze
pixi run atlas-phase3 evaluate
pixi run atlas-phase3-report
```

这些命令没有提交新 Atlas 测量或网络注入的能力。`fetch` 读取全部三窗的 `results`，不覆盖首轮缓存。`freeze` 只允许两窗训练数据齐全后创建一次，不覆盖已有策略；正式快照已在第三窗前生成，复现实验应保留它。训练来源为 SG/JP/HK/DE/ZA、训练窗为 W1/W2，US/AU 与 W3 留出。运行时只查冻结 source-IP 表，未知来源固定 +25ms；它尚未实现 GeoIP/ASN 泛化或内核包处理。

完整报告 `experiments/private/atlas/phase3_calibration_report.md` 与 raw/session/policy/analysis JSON、六组 PNG/SVG 均忽略 Git。比较原始、Fixed25、10个随机seed、当前RTT的OracleProfile/OracleAdaptive、历史策略及各自等平均成本的Fixed；区域面积附上下界，WLS缺少三来源时保持 unavailable。独立实测bestline与服务器真值未核实时保持 unavailable/null，不以速度敏感性或GeoIP标签代替。完成 P0–P3 后停止，不自动进入真实注入。


## Atlas Phase 4 开发诊断与参考校准

按指定 ChatGPT 对话的完整审阅继续执行，未重建网页。新增单/双来源约束消融、仅用历史训练输入的 TopK/Greedy、GeoBucket、ASNHierarchical、ReferencePrior，以及公开 Anchor 的目标分离先导校准。W3/US/AU 已被查看，新策略必须将它们视为开发诊断。

```text
pixi run atlas-phase4-public sources
pixi run atlas-phase4-public anchors
pixi run atlas-phase4-public calibrate
pixi run atlas-phase4
pixi run atlas-phase4-public protocol
pixi run atlas-phase4-report
```

`public` 命令只有有界 GET；原始缓存与冻结策略不覆盖，`atlas-phase4` 可重放相同策略并拒绝不同版本覆盖。报告、图表和 JSON 在 `experiments/private/atlas/`；五份报告分别解释消融、来源特征开发评估、独立 Anchor 参考校准、144 配置包盲测 dry-run 与研究门槛。公开数据 8 个目标 Anchor、16 个已有 IPv4 ping 测量、固定30分钟区间，6目标校准、FR/ZA两个目标留出；仍不是设施核实真值。严格保留原有 CalibrationSample 的实测真值验证要求，数值 LP 核心供参考级分析复用。

消融结果显示简单 TopK/Greedy 足以复现 Historical 的主要收益，datawave Greedy 成本更低；复杂优化器的独立优势与未知 GeoIP/ASN 泛化尚未验证。六个新来源已按元数据选定并冻结，但没有创建新测量、真实 ICMP 延迟注入或修改 Mihomo/生产网络。
