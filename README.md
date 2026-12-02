# Mirage

Adaptive Latency Obfuscation against Multi-Vantage-Point IP Geolocation。

项目分为程序与研究资料两部分；环境由根目录的 `pixi.toml` / `pixi.lock` 管理。

```text
Mirage/
├── src/
│   ├── backend/          Python / FastAPI 后端
│   ├── frontend/         React / Vite 前端及浏览器测试
│   ├── tests/            Python 测试
│   ├── data/             本地 GeoIP 数据
│   ├── experiments/      实验配置、结果与私有实测缓存
│   ├── README.md         功能、API 和实验说明
│   └── VALIDATION.md     验证记录
├── research/
│   ├── our_paper/        自写论文、图表和演示材料
│   └── final_design/     最终答辩 PPT 与生成脚本
├── pixi.toml
├── pixi.lock
└── pyproject.toml
```

在另一台机器上，先克隆仓库并安装 Pixi，再从项目根目录运行。

```powershell
pixi install --locked
pixi run --locked build
pixi run --locked backend
```

打开 <http://127.0.0.1:8000>。选择延迟策略、填写每节点采样次数，然后点击 **运行模拟**。合成实验使用仓库内的场景和离线地图。开发时分别执行 `pixi run backend` 和 `pixi run frontend`，前端地址为 <http://127.0.0.1:5173>。

```powershell
pixi run --locked test
pixi run --locked lint
pixi run --locked smoke
```

首次运行浏览器测试前执行 `pixi run --locked browser-install`。测试会启动自己的服务，请先停止端口 8000 上的预览服务。

- [程序与实验说明](src/README.md)
- [验证记录](src/VALIDATION.md)
- [研究资料导航](research/README.md)
- [中文论文](research/our_paper/course_paper_zh.md)
- [最终答辩 PPT](research/final_design/Mirage_Final_System_Design.pptx)

私有实测缓存放在 `src/experiments/private/`，GeoIP 数据库放在 `src/data/geoip/`。两者在每台机器上各自管理。需要 GeoIP 时可运行 `pixi run --locked geoip-download`。
