# 验证记录

目录说明：工程资料现位于 `src/`，研究写作位于 `research/`。历史记录中的数据路径以当前 `src/` 为基准；`paper/` 对应 `research/our_paper/`。历史命令和计数保留当时记录。

## 2026-12-23 无源（Source-Free）模型与离线补充实验验证

- 新增无源时延混淆模块 `src/backend/obfuscation/source_free.py` 与离线实验入口 `src/backend/measurement/atlas_phase8_source_free.py`，未修改任何 Phase 3–5 缓存数据文件（公开仓库发布前已将 `atlas_phase3.py`/`atlas_phase6.py` 中的私有服务器 IP 与 Atlas 测量编号移至忽略 Git 的 `experiments/private/atlas/private_targets.json`，其余冻结 Python 模块、快照与全部 Phase 3–5 数据哈希核对一致）。
- 公开锚点下包络仅使用 Phase 4 6 个训练锚点（$n=49$），拟合得到 `slope=0.011804 ms/km`（$\alpha=1.1804$）、`intercept=0.0 ms`，在 2 个留出验证锚点（$n=16$）上 0/16 违例。
- 真实 RIPE Atlas 缓存重放（0 次网络请求、0 积分、0 真实注入）：
  - Phase 5 W2 来源留出（`andnode` / `datawave`）：`SourceFreeGeoBound` 2/2 覆盖、均值 16.893 ms（−32.4% vs Fixed25）；`SourceFreeAnchorBestline` 2/2 覆盖、均值 12.102 ms（−51.6% vs Fixed25），0/10 下界违例；`HybridSourceFreeAware` 全部 4 案例 4/4 覆盖、均值 8.437 ms（−66.3%）。
  - Phase 5 W1/W2 无源面积扩张（15 ms 均值预算）：`andnode`/`datawave` 四组全部录得 +12.95M 至 +13.91M km² 严格超出 depth=7 网格误差的等成本正增益；`aliyun W1` +1.43M km²；诚实保留 `aliyun W2`（2 VP，KR→上海约 20× 跨境绕路）的 −13.49M km² 负结果，以及 Phase 3 W2 `datawave` 同城探针 `P7292` 的物理超限拒绝（`INFEASIBLE_UNDER_BOUND`）。
- 合成多 VP 与对抗压力测试（seeds 42/43/44）：100% 无源扩展至 50 VP 达 62.46M km²（2.70× vs Fixed25）；`D_unknown`（n=20, known=0.5）留出面积由 12.55M 提升至 78.93M km²；显式验证异质路径伸展（`U[1.05, 2.5]`）、服务器自定位偏移（100–800 km）、GeoIP 错位（城市/区域/错国家）与缺失（50%/100%）的失效边界。
- 公开脱敏产出保存于 `src/experiments/results/source_free/`（不含私有服务器 IP），私有完整审计存证于 `src/experiments/private/atlas/phase8_source_free_*/`（忽略 Git）。
- 新增 10 项单元测试与模型性质测试（`src/tests/test_source_free.py`），覆盖零当前 RTT 泄露、三角不等式理论保证、锚点训练/验证隔离、缺失 GeoIP 安全退化、同城物理超限检测、对抗 GeoIP 错位失效边界与公开产物脱敏检查。
- `pixi run --locked test`：123 passed；`pixi run --locked lint`：All checks passed。

## 2026-10-28 目录整理验证

- `backend/`、`frontend/`、`tests/`、`data/`、`experiments/` 迁入 `src/`；缓存目录随工程迁移。
- `our_paper/`、`ref_paper/` 迁入 `research/`；期中材料目录改为 `research/mid_term/`。
- 根目录保留 README、LICENSE、pixi 环境清单与锁文件、Python 工具配置；原详细工程说明和本文件迁入 `src/`。
- 已调整 pixi 任务目录和 Windows/Linux 的 Python 导入路径、pytest/ruff 路径、Playwright 启动目录、Git 忽略规则，以及实验 CLI 默认文件位置。
- 论文中的当前图片链接、演示材料重建脚本与输入路径已更新。旧材料校验清单另存 `research/our_paper/archive/material_manifest_before_directory_reorganization.json`，历史草稿与实验记录保留原始内容。
- `pixi run --locked test`：113 passed；仍有既有 Starlette/httpx 弃用提示。
- `pixi run --locked lint`：通过。
- `pixi run --locked build`：TypeScript/Vite 构建通过。
- `pixi run --locked smoke`：8 passed，覆盖真实本地 API、页面操作及后端托管生产前端。
- 只读核查确认本地 GeoIP 数据库可用、运行路径指向 `src/`；冻结证据完整性检查通过，145 份记录保持一致。
- 对移动前后的 data、experiments、参考论文、期中材料和 Python 测试逐文件计算 SHA-256：原有内容及各目录内部相对名称均一致；整理期间新增的一篇参考 PDF 单独保留。
- 当前 Markdown 导航和论文图片链接存在性检查、演示脚本语法检查通过；幻灯片、图表和实验结果未重新生成。
- 未新增主动网络测量、提交、推送或部署。本轮只在 Windows 执行验证，Linux 环境未实机运行。

## 原有验证记录

2026-10-10，在原生 Windows / PowerShell 7 中使用 pixi 环境实际执行。

| 检查 | 实际结果 |
| --- | --- |
| `pixi install --locked` | 成功；锁文件包含 win-64 / linux-64 |
| `pixi run test` | 101 passed（95 项 Phase 3 及既有测试、6 项 Phase 4 参考校准/隔离/策略/元数据测试） |
| `pixi run lint` | All checks passed |
| `pixi run build` | React / TypeScript / Vite 生产构建成功；分包后无体积警告 |
| `pixi run smoke` | 8 passed，实际 Chromium 浏览器 |
| `pixi run experiments` | 16 场景 × 5 策略 × 3 重复，输出已保存 |
| `pixi run python -m backend.experiments --config experiments/configs/default.yaml --repetitions 2 --output experiments/results/replay` | 成功生成重放 ZIP，使用保存的 seed 42 |

浏览器验收覆盖：实际地图加载、点击选择用户位置、至少五个 VP、节点增删、逐点 RTT 覆盖、物理模式保留目标并限于非负延迟、不可行标记、配对重复实验、两种指标切换、ZIP 下载、策略保存、JSON 配置/CSV profile 加载、分流端点分组、四个页面和移动端无页面横向溢出。另直接访问后端提供的生产构建，验证七个节点和结果可见，并确认加载期间没有外部网络请求。

Python 测试覆盖球面几何、日期变更线与极区、单球冠解析面积界、细化收敛、延迟-only 区域包含性、空/全局/分辨率不足候选区、理想数据的 WLS、退化节点、三种随机分布、策略组合的中间阶段不可行性、无损配置转换、导出 ZIP 与禁用网络适配器。

新增浏览器验收：VPN 页面显式采集按钮、丢包/超时显示、真实样本配置、延迟预算、源 IPv6 规则预览、数据库标签不变、分析下载与载入 RTT 实验室、实测模式禁用合成节点添加、移动端无溢出。功能验收使用明确的 HTTP 测试 fixture，真实 `/api/simulate` 计算，不发送测试网络探测。生产构建另经实际只读 API 验证，确认 VPN 页面加载不自动 ping 或请求外部资源。

## 真实 ICMP 与 GeoIP

已安装 DB-IP City Lite 2026-10。未压缩 MMDB SHA1 `df17bd24390108ed1d24dcb7718dc60f6b9abd4f` 与官方发布值一致，来源和 SHA256 见 `data/geoip/manifest.json`。数据库支持 IPv4/IPv6；本机公网 IPv6 可查询到近似城市。未验证城市准确率。

经用户授权，使用本机和 SSH 配置内三台公网服务器，采集到三端点的每来源四包矩阵。没有扫描网段、修改 SSH 配置或安装远端软件。本机三个端点均 4/4 应答，最小原始 RTT 为 45 / 39 / 101ms。上海 SSH 节点对三个端点分别收到 4/4、4/4、3/4，最小原始 RTT 为 32.4 / 4.37 / 238ms。其余两个 SSH 来源采集超时，保留为失败，不补样本。原始 IP、别名与测量数据只保存到忽略 Git 的 `experiments/private/`。

`pixi run measure-report` 读取此矩阵生成原始、固定 +30ms、期望新加坡三种分析，未发送额外 ping。上海端点在上海观测节点的原始 RTT 计时上界为 4.38ms，目标新加坡模型 RTT 为 40.06ms；加时延仿真后，候选面积约从 0.61M 扩为 48.80M km²，新加坡从区域外进入区域内。另一端点的原始计时上界 239ms 已高于目标，不能靠正延迟匹配，正确保留原值并标记不可行。这些是单有效坐标节点的圆约束，不是成功城市迁移结论；WLS 返回 `insufficient_vps`。

两个服务器的 GeoIP 坐标均为香港，不能视为两个独立地理地点。本机出口未知，未擅自为其赋予真值，成功 RTT 保留在原始记录；网页可输入经核实的本机和机房参考坐标再分析。

保留的验证边界：Linux 后端已生成依赖锁但未在 Linux 实机运行；SSH 远端 Linux ping 已实际执行。未运行真实流量整形、VPN 隧道或入站 ICMP 接收；可选 bestline LP 经合成锚点测试，尚无实测校准数据，没有真实应用性能与隐私保证。Python 测试有一条上游 Starlette 对 httpx TestClient 的弃用提示，不影响本次通过。完整文献综述与 IMC 2023 全文实验核查仍待开展，见 `paper/related_work.md`。

## Phase 2 增量验证

- 228 次合成实验、0 错误，57 次 Adaptive 状态成功（包括零预算直接返回）；配对样本检查、完整 seed/config/version/solver 状态、CSV/JSON/PNG/SVG 已保存。
- `pixi run phase2-measured` 重放旧 ICMP 矩阵，12 份分析、0 错误；本轮无额外探测、无实际注入，单可定位 VP 导致 WLS 信息不足，误差为 null。
- 新测试覆盖最大/平均预算、未知 VP 回退、不读取隐藏真值、求解器失败回退、最长双栈 CIDR、来源核实、三定位器边界、实测参考方向、bestline LP、跨协议/路由与实测端点防重标、Agent 白名单、namespace 计划与部分失败清理。
- 新浏览器测试使用实际本地 API 验证 Adaptive 控件、Split/IPv6/Custom 路由、跨协议结果、目录导入/查询与批量结果页面，包含移动端。目录使用明确 HTTP fixture，不污染用户目录；不会发送真实探测。
- `pixi run agent` 为 configuration-only，默认端点 disabled；`pixi run namespace-plan` 为 plan-only。真实 Linux namespace 执行尚未验证，既未在 Windows 尝试，也未部署到用户服务器。
- 六面板科研图经实际 PNG 检查；结果与限制见 `paper/results_preliminary.md`。
- 重启生产后端后实际 HTTP 核验：Adaptive 平均预算 7ms、未读取隐藏真值、选中 Adaptive 的导出对比包含该策略、ICMP/TCP/UDP 附加时延分离、bestline 返回斜率 0.01/截距 2、76 行批量汇总、228 次结果的五文件 ZIP、PNG、plan-only、GeoIP 与生产 HTML；记录位于忽略 Git 的 `experiments/private/production_validation.json`。

项目已初始化 Git，未提交、推送或部署。

## RIPE Atlas 实测验证

- 经用户授权，在其登录的 Chrome / Atlas 账户领取网站提供的 50,000 免费积分，提交三台现有 SSH 服务器的一次性 IPv4 ping，未生成 API key。网页显示预计总费用 126 积分；没有付费购买或周期测量。
- 三个一次性测量编号（私有记录保存在 `experiments/private/atlas/`，公开仓库脱敏隐藏），同一组七个探针（SG/JP/HK/US/DE/AU/ZA），每探针每端点三包。实际返回 21 条来源记录、63 包、60 个应答；上海端点的日本来源 0/3，其余来源均 3/3。
- 新接入保留原始 Atlas JSON、样本 RTT、超时、缺失坐标与协议/地址族/目标匹配检查。未断言 Atlas RTT 计时上界；坐标来源标为 estimated，所有真值误差为 null。四策略各三个端点，12 组分析、0 错误；未修改服务器或实际注入延迟。
- 六项 Python 测试验证丢包、精度来源、方向/目标/协议/地址族、不伪造坐标或真值、RTT 接入旧引擎、无 key 不提交、实际包数限制、重复提交保护与整条失败保留。一次新测试遇到系统 pytest 临时目录权限错误，已改为纯模拟文件记录，最终 82 项全通过。
- 新 Chromium 测试验证页面加载不导入、显式读取编号、接收率和丢包、移动布局及实测配置载入；HTTP fixture 不发送额外网络探测，定位调用真实本地引擎。最终 8 项全通过。一次断言错误把单元格文本要求为完全匹配，已修正；功能实际已显示。
- `pixi run atlas-report` 从缓存生成四面板 PNG/SVG、summary JSON 和中文报告，图已实际检查。生产页面已构建，Atlas 实测页面截图保存到私有目录。具体结果与局限见 `paper/atlas_results.md`。
- 重启生产后端后，实际 GET 验证缓存为 ready、三个创建编号、12 组分析、0 错误、21 条来源记录、60/63 应答；记录在私有 `production_validation.json`。刷新现有网页，确认编号预填和十二行对比，再将 datawave Adaptive 载入 RTT 实验室，页面实际显示平均附加 RTT 22.5ms / P95 50ms。此验证只读缓存与运行本地仿真，没有重新测量。

## Atlas Phase 3 验证

- P0 原始三测量、坐标与12组重放、单位/球面/面积上下界检查通过；首轮 raw/session/analysis/plan SHA256 在本轮结束后保持一致。发现混合 fw=4790/5130，分别按4750/5000系列格式解释；datawave小区域新增depth7与支配球帽解析核对，未把粗网格误差隐藏为精确面积。
- 在已登录Atlas会话创建四个有界周期ping（编号见私有目录），同七来源，三自有目标与真实SG Anchor `203.119.15.254`。三窗12:09/12:24/12:39UTC，每窗配置五包、15分钟间隔、禁用auto_topup；公开API确认四个任务均在12:40:01UTC处于Stopped。
- 回收84个完整来源/目标/时间批次：配置420包，原始sent合计411、received409、已发送无应答2；部分aliyun批次sent只有3或4，配置差额9没有补成丢包。每个来源每窗均满足至少3个有效应答，形成63个同probe/方向/地址族/窗口且开始时间差≤60s的SG配对。没有更换失败探针或裁掉异常值。
- 五条一次性ICMP traceroute均有目标应答（三次测量编号见私有目录，其中第三次覆盖三个来源），单hop一包、max_hops32。特殊hop255保留原样，不解释为255跳路径；41个已出现公网hop IP的RIPEstat/RIS前缀origin ASN查询仅为GET，没有发送新诊断包。
- W1/W2与SG/JP/HK/DE/ZA训练；正式策略在12:26:56UTC冻结，W3与US/AU留出。首次因上传未齐的快照标记无效并保留，不用于评估；入口已增加五个训练来源完整性检查。策略文件哈希在W3前后不变，历史输入与留出隔离测试通过；运行时只查冻结source-IP表，未知固定25ms，不读取当前RTT。
- 153组离线重放（三端点×三窗×17策略），全部非负且最大≤50ms、received-packet加权均值≤25ms。Fixed按Oracle/历史策略实际均值匹配，10个预定随机seed、depth7区域上下界、四速度假设、CBG与WLS及source/time双向cluster重采样均已生成。US/AU未知来源与Fixed25相同；两来源WLS不足时保留unavailable。独立地理真值与bestline仍null/unavailable，不能宣称成功迁移城市或实网隐私改善。
- `pixi run test`：95 passed；`pixi run lint`通过；`pixi run smoke`最终8 passed；`pixi run build`成功。smoke首次遇到已有后端占用端口，停止本任务的服务后重试；另发现后端为路由规则补齐null字段会使评估表清空，修复React评估的等价配置判定后通过。测试后恢复本地8000服务，health返回200，实际流量整形保持禁用。
- 报告与六组PNG/SVG已从实际缓存生成并检查，位于忽略Git的`experiments/private/atlas/phase3_calibration_report.md`。图表无数据时明确显示unavailable，不用合成样本填空。更新报告已回传用户指定GPT对话，继续记录研究建议；没有API key创建、生产网络修改、提交、推送或部署。


## Phase 4 离线执行与有界公开读取

完整 GPT 审阅保存在 `experiments/private/atlas/gpt_phase4_review.md`。实际执行9个目标/窗口的约束消融、63来源的LOO与5档正延迟有限差分、189个双来源组合，以及108个静态策略开发运行；全部预算通过。TopK/Greedy仅用W1/W2训练来源，GeoIP/ASN策略使用本地DB-IP版本与缓存RIPEstat prefix origin，无当前隐藏RTT输入。新策略W3/US/AU不再作为盲测试。

公开读取8个在线Anchor目标的16个已有测量，2026-10-10 UTC12:00–12:30，578批次、65来源—目标最小值；9个来源成功拟合参考Bestline，DE#81训练不足保留失败。6目标校准、FR/ZA两个目标留出；包含上报参考2/2，未声称独立地理真值或全球覆盖保证。首次误把ping定义的protocol=null排除而取得空导入，空快照已保留为`phase4_anchor_raw.empty-definition-filter.json`；改为接受ping定义null、在结果中严格检查proto=ICMP，正式数据完整导入，无伪造。

Phase 4新增6项测试；最终101 Python、8 Chromium、lint及React生产构建均通过。Chromium测试先因8000已有开发服务拒绝启动，核实并暂停本项目uvicorn后重跑8/8通过，随后恢复8000服务。上游Starlette/httpx TestClient弃用警告仍存在，未改第三方库。

生成5份Markdown报告、3组PNG/SVG科学图，已逐图检查。六个新Probe为1033/6425/28/203/6641/385，只按在线状态、国家、ASN、IPv4和坐标元数据选择，未读它们到测试目标的RTT。冻结策略与144配置请求、两窗至少24小时的dry-run协议已保存；scheduled=false，没有新增主动探测或真实注入。GENERALIZATION_NOT_VALIDATED / REFERENCE_CALIBRATED，服务器地理真值指标null。
