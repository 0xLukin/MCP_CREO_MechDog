# Creo-MCP v2 快速上手指南（Creo Parametric 12.4 · 塑料/变形玩具逆向与工厂交付版）

> AI-Native、高阶曲面与注塑原生内核、外科自愈闭环、百件 Top-Down 骨架与多关节变形扫掠、零额外 API 费用实物逆向 + 模具厂八合一开模交付引擎（**11 生产工具 + 2 MCP Resources**，对标 Q 战车成品图工厂标准）。

---

## 1. 环境与 MCP 启动

- **主入口（默认推荐）**：`F:\cadworkspace\MCP_CREO_MechDog\.venv\Scripts\python.exe -m creo_v2`（或 CLI `creo-mcp` / `creo-mcp-v2`）
- **工作区配置**：默认定位仓库根目录，可通过 `CREO_V2_WORKSPACE` 指定项目工作区（仅维护轻量 `.creo_v2/`，只读体检严格 `0 KB` 写盘）。
- **长任务与开发者环境变量**：
  - `CREO_V2_NATIVE_TIMEOUT_S=300`：后台异步长任务的原生看门狗超时（与 `25s` 同步转 `job_id` 预算彻底解耦）。
  - `CREO_MCP_DEV=1`：可选开发模式，按需额外注册调试直通工具 `creo_toolkit_raw`（生产默认不注册）。
- **原生构建与可选依赖**：
  - 编译/刷新 `build/creo_worker.exe`：`powershell -NoProfile -ExecutionPolicy Bypass -File tools\build_worker.ps1`（或调用 `creo_recover(action="rebuild_worker", apply=True)`）。
  - 逆向图像描边 / 网格切片 / CPU 定量视觉比对 / 零 CUDA 伪彩热力图：`pip install -e ".[re]"`

---

## 2. 11 正交生产工具 + 2 MCP Resources 速查

### MCP Resources（按需拉取，0 常驻 Token 税）
- `creo://guide/{topic}`：25 年塑料/变形玩具逆向画图师实战知识库，覆盖 `dsl_ops` / `selector_v2` / `plastic_process` / `tolerance_table` / `toy_macros` / `error_recovery` / `sop` / `astra_prompt`。
- `creo://session/snapshot`：Creo 12.4 会话与常驻双协议 Daemon 实时健康摘要。

### 11 个正交生产工具
| 工具名 | 核心能力 |
| :--- | :--- |
| `creo_session` | 会话与常驻双协议 Daemon 管理（`status/list/open/close/erase/purge/restart_daemon`），0 写盘 |
| `creo_inspect` | 三级按需体检（`summary/tree/topology/mass/interference`），返回 `revision`、`state_hash`、`Selector v2` 锚点 |
| `creo_render` | 六视图、无污染真 3D 剖面（支持 `exclude_parts`）、彩色爆炸图（`mode="exploded"`）、**实物照定量轮廓比对**（`mode="compare"`：纯 CPU OpenCV 计算 IoU / Chamfer 误差 / 四象限热区 / 红绿叠加图与修模建议），同帧返 `<150KB ImageContent` |
| `creo_model` | 唯一单件原子写事务入口：40+ 原生高阶曲面/注塑 op（真曲面偏移 `surface_offset`、G2 `boundary_blend`、螺旋/变截面扫描、分型双向拔模、变半径倒圆、局部变壁厚抽壳、轨迹筋 `traj_rib`、草图浮雕文字）+ **13 大真几何塑胶/变形机构宏** + 黄金预检（微米焊点/自交预杀/G1G2 放样检查）+ **`auto_heal=True` 外科手术自愈闭环**（5 大策略最多 3 轮自动修模重试） |
| `creo_assemble` | 多级嵌套装配（`Pin/Slider/Cylinder/Ball/Planar` 连接副）、**Top-Down 单向骨架**（`create_skeleton`/`publish_geom`/`copy_geom` + 0 循环参照）、**多关节协同变形剧本** `transform_sequence`（碰撞检测 + 扫掠包络 STL + 自动生成 `macro:clearance_pocket` 避位建议）、百件轻量化（`simprep`/`famtable`/`exploded_view`） |
| `creo_dfm` | `<150ms` C++ BVH DFM 体检、**`optimize_pull_dir=True` 自动寻最优开模方向**、模具滑块/斜顶成本估算、3D 公差链（WC/RSS/10,000 次蒙特卡洛）、卡扣/转轴强度与 EN71 安全校验 + 零 CUDA `<150KB` 伪彩热力图 |
| `creo_reverse` | 零 Creo 依赖逆向闭环：`video_ingest`、`image_trace`（保留内孔 + 卡尺去视差）、`caliper_blueprint`（L1_HARD 核销）、`mesh_align`/`mesh_slice`、`fit_feedback`（原地 `modify_dim` 反调） |
| `creo_export` | 单项导出或**对标 Q 战车工厂标准的八合一开模交付包**（`01_Creo_Native` / `02_Mold_CAD_Universal` / `03_SLA_Prototype_STL` + 三工艺补偿 / `04_DFM_And_Interference` + 模具评审简报 / `05_Mold_BOM` 含穴数与成本 / `06_2D_Critical_Drawings` `.drw+.pdf+.dxf` / `07_Exploded_Assembly_Views` 彩色爆炸图+装配要点 / `08_QA_Signoff_Certificate` 5 重零红线硬签发证书） |
| `creo_guide` | 按需查询 25 年实战手册与全部 40+ op / 13 大宏 / 工具可执行范例 |
| `creo_job` | 追踪超过 25s 同步预算自动转异步的长任务（`status/wait/cancel`） |
| `creo_recover` | `UNKNOWN_OUTCOME` 写锁对账、`rebuild_worker(apply=True)` 实编工具与 `setup_callback` 向导 |

---

## 3. 实物逆向 → Q 战车级工厂开模交付 5 步 SOP

1. **拆机量测与 L1_HARD 核销**：2min 拆机视频 + 10s 长焦环拍 → `creo_reverse(video_ingest)` 建骨架并抽正交帧 → `caliper_blueprint` 核销 L1_HARD（1:1 成品名义尺寸，缩水率仅写 BOM）。
2. **Top-Down 单向主控骨架**：`creo_assemble` 创建 `L0 → L1 → L2` 骨架与 `Publish/Copy Geometry`（0 循环参照），百件装配按模组启用 `simprep` 轻量化。
3. **战车级双壳造型 + 实物照定量比对**：路线 A 开口抽壳或曲壳 `surface_offset + surface_thicken` 成壳（开启 `auto_heal=True` 外科自愈）→ `creo_render(mode="compare")` 用 IoU/Chamfer 定量闭环对齐实物照片。
4. **13 大塑胶变形宏 + 多关节变形包络扫掠**：加止口/BOSS/穿孔卡扣/轨迹筋/齿轮/棘轮/燕尾滑轨/磁铁槽 → `creo_assemble(transform_sequence=...)` 扫掠抓撞并导出包络 STL，按建议直接下放 `macro:clearance_pocket`。
5. **最优开模寻优 → 手板试装反调 → 八合一开模交付**：`creo_dfm(optimize_pull_dir=True)` + 3D 公差链/强度体检 → SLA 手板试装走 `fit_feedback` 微调 → `creo_export(mode="factory_package", bom_source_assembly=...)` 通过 5 重零红线门禁签发八合一开模包！

---

## 4. 离线 CI 与实机回归质量门禁命令

```powershell
# 1. 离线快速门禁（零 Creo 依赖，< 5s）
.venv\Scripts\ruff.exe check src\creo_v2 tests\v2
.venv\Scripts\mypy.exe --strict src\creo_v2
.venv\Scripts\pytest.exe tests\v2 --cov=creo_v2 --cov-fail-under=90

# 2. 原生 C++ Worker 编译与摘要同步
powershell -NoProfile -ExecutionPolicy Bypass -File tools\build_worker.ps1

# 3. Creo 12.4 实机回归与工厂级压测（需先启动本机 Creo 12.4 GUI）
.venv\Scripts\pytest.exe tests\v2_live -v
```
