# Creo-MCP v2 快速上手指南（Creo Parametric 12.4）

> AI-Native、百倍提速、事务安全、零额外 API 费用音视频逆向 + 注塑 DFM 闭环引擎（11 生产工具 + 2 MCP Resources，常驻 Schema `~2,466 Tokens`）。

---

## 1. 环境与 MCP 启动

- **主入口（推荐）**：`F:\cadworkspace\MCP_CREO_MechDog\.venv\Scripts\python.exe -m creo_v2`
- **工作区配置**：默认定位仓库根目录，可通过环境变量 `CREO_V2_WORKSPACE` 指定项目工作区（仅在工作区下维护极轻 `.creo_v2/`，只读体检严格 `0 KB` 写盘）。
- **已接入 Antigravity `mcp_config.json`**：
  ```json
  "MCP_CREO_MechDog": {
    "command": "F:\\cadworkspace\\MCP_CREO_MechDog\\.venv\\Scripts\\python.exe",
    "args": ["-m", "creo_v2"]
  }
  ```
- **可选依赖安装**：
  - 逆向图像描边 / 网格切片 / 零 CUDA 伪彩热力图：`pip install -e ".[re]"`
  - 显式 opt-in 多模态 API 备用（非必需）：`pip install -e ".[media-api]"`

---

## 2. 11 生产工具 + 2 MCP Resources 速查

### MCP Resources（按需拉取，零工具调用税）
- `creo://guide/{topic}`：支持 `dsl_ops` / `selector_v2` / `plastic_process` / `tolerance_table` / `toy_macros` / `error_recovery` / `sop` / `astra_prompt`。
- `creo://session/snapshot`：Creo 12.4 会话与常驻 Daemon 实时健康摘要。

### 11 个正交生产工具
| 工具名 | 核心能力 |
| :--- | :--- |
| `creo_session` | 会话与常驻双协议 Daemon 管理（`status/list/open/close/erase/purge/restart_daemon`），0 写盘 |
| `creo_inspect` | 三级按需体检（`summary/tree/topology/mass/interference`），返回 `revision`、`state_hash`、`Selector v2` 锚点 |
| `creo_render` | 六视图正交拼图、无污染真 3D 三轴剖面、实物参考对比图，同帧返回 `<150KB` `ImageContent` |
| `creo_model` | 唯一单件原子写事务入口：双路线塑料工艺预检、6 大注塑宏（`boss/lip_groove/rib_network/pin_hole_pair/mating_half/snap_fit/hinge_joint`）、`mirror_part`、`split_bodies`、`replace_surface`、`set_accuracy(0.001)`、自动回滚 |
| `creo_assemble` | 多级嵌套装配（真名共享零垃圾改名）、`verify_mating_pairs` 同轴验检、三级干涉矩阵、Pin/Slider 步进运动包络扫掠与双形态 Snapshot |
| `creo_dfm` | 单次 `ProPartTessellate` 本地 BVH + Shrinking Sphere 极速 DFM（`<150ms`）+ 零 CUDA 2×2 伪彩热力图（`<150KB ImageContent`） |
| `creo_reverse` | 零 Creo 依赖逆向闭环：`video_ingest(auto: codex_cli→paste)`、`image_trace(caliper_bbox_mm 去视差)`、`caliper_blueprint`、`mesh_align/mesh_slice`、`fit_feedback` |
| `creo_export` | 单项导出（STEP/X_T/STL/3MF/PDF/DXF）与**五合一工厂开模交付包**（`factory_package` 绝对硬阻断未核销 `L1_HARD` 关键尺寸） |
| `creo_guide` | 兼容不支持 MCP Resources 客户端的按需手册查询兜底工具 |
| `creo_job` | 追踪超过 25s 同步预算自动转异步的任务（`status/wait/cancel`） |
| `creo_recover` | `UNKNOWN_OUTCOME` 写锁人工对账（`inspect_lock/reconcile_accept/reconcile_rollback`）与 `setup_callback` 向导 |

---

## 3. CAD 零基础 5 步玩具逆向开模 SOP

1. **采集与核销**：录 2 分钟拆机量测视频 + 10 秒长焦（`≥40cm, 2x/3x`）垫板环拍 → `creo_reverse(mode="video_ingest")` 建初始骨架并抽正交帧 → 1 分钟核销复核清单，用 `caliper_blueprint` 升格 `L1_HARD (verified=true)` 并把外包络锁给 `image_trace(caliper_bbox_mm)`。
2. **冻结 1:1 成品主骨架**：确认 `.creo_v2/skeleton.yaml` 的 1:1 成品名义尺寸与 `mating_pairs`（严禁提前放缩水，缩水率统一记入工程 BOM）。
3. **双壳造型与六视图比对**：按路线 A（分型拆体 → 外拔模 + 外大圆角 `R_out≥T+0.3mm` → 开口抽壳）建左壳，用 `mirror_part(shell_pair_mirror)` 生成独立右壳，`creo_render(six_views|compare)` 比对实物。
4. **注塑内构 + 真 3D 剖面 + 运动包络**：用 6 大塑料宏加止口/BOSS/加强筋/压筋插销/穿孔卡扣/关节 → `creo_assemble` 验三级干涉与 Pin/Slider 步进扫掠 → `creo_render(section)` 查真 3D 剖面。
5. **SLA 手板闭环 → 一键开模包**：导高精度 SLA STL 打印试装 → 口头偏差走 `fit_feedback` 反调 → `creo_dfm(render_heatmap=True)` 全绿后调用 `creo_export(mode="factory_package", bom_source_assembly=...)` 输出五合一开模交付包！

---

## 4. 离线 CI 质量门禁命令

```powershell
.venv\Scripts\ruff.exe check src\creo_v2 tests\v2
.venv\Scripts\mypy.exe --strict src\creo_v2
.venv\Scripts\pytest.exe tests\v2 --cov=creo_v2
```
