# Mirage

Adaptive & Source-Free Latency Obfuscation against Multi-Vantage-Point IP Geolocation.

环境由根目录的 `pixi.toml` / `pixi.lock` 管理。

```text
Mirage/
├── src/
│   ├── backend/          Python / FastAPI 后端（定位器、有源/无源混淆模型、离线实测重放与实验脚本）
│   ├── frontend/         React / Vite 前端及 Playwright 浏览器测试
│   ├── tests/            Python 单元测试与模型性质测试（123 项）
│   ├── data/             本地 GeoIP 清单（MMDB 数据库按需下载，忽略 Git）
│   ├── experiments/      实验配置与公开脱敏结果（baseline / phase2 / source_free）
│   ├── README.md         功能、API 和实验说明
│   └── VALIDATION.md     验证记录
├── pixi.toml
├── pixi.lock
└── pyproject.toml
```

## 快速启动

安装 Pixi 后，在项目根目录运行：

```powershell
pixi run start
```

Pixi 会准备 Python、Node.js 和 pnpm，按锁文件安装前端依赖、构建并启动服务。打开 <http://127.0.0.1:8000>，选择延迟策略、填写每节点采样次数，点击 **运行模拟**。合成实验使用仓库内的场景和离线地图。开发时分别执行 `pixi run backend` 和 `pixi run frontend`（前端地址 <http://127.0.0.1:5173>）。

## 测试与实验复现

```powershell
pixi run --locked test
pixi run --locked lint
pixi run --locked smoke
```

首次运行浏览器测试前执行 `pixi run --locked browser-install`。测试会启动自己的服务，请先停止端口 8000 上的预览服务。

- **多 VP 合成实验**：`pixi run --locked phase2-experiments`（公开结果位于 `src/experiments/results/phase2/`）
- **无源（Source-Free）模型实现**：`src/backend/obfuscation/source_free.py` 与 `src/backend/measurement/atlas_phase8_source_free.py`（公开脱敏结果位于 `src/experiments/results/source_free/`，模型测试见 `src/tests/test_source_free.py`）
- **详细文档**：[程序与实验说明](src/README.md) · [验证记录](src/VALIDATION.md)

私有实测缓存放在忽略 Git 的 `src/experiments/private/`，GeoIP 数据库放在 `src/data/geoip/`（运行 `pixi run --locked geoip-download` 按需安装）。
