# Creo-MCP v2 快速上手指南（Creo Parametric 12.4 · 工业版 v2.2）

> AI-Native、百倍提速、事务安全、零额外 API 费用音视频逆向 + 注塑 DFM 闭环引擎（**11 生产工具 + 2 MCP Resources**，常驻 Schema `< 2,600 Tokens`，零写盘体检，长任务 `ctx.report_progress()` 实时保活）。

---

## 1. 环境与 MCP 启动

- **主入口（默认推荐）**：`F:\cadworkspace\MCP_CREO_MechDog\.venv\Scripts\python.exe -m creo_v2`（或 CLI `creo-mcp` / `creo-mcp-v2`）
- **工作区配置**：默认定位仓库根目录，可通过环境变量 `CREO_V2_WORKSPACE` 指定项目工作区（仅在工作区下维护极轻 `.creo_v2/`，只读体检严格 `0 KB` 写盘）。
- **长任务与开发者环境变量**：
  - `CREO_V2_NATIVE_TIMEOUT_S=300`：后台异步长任务的原生看门狗超时（与 `25s` 同步转 `job_id` 预算彻底解耦）。
  - `CREO_MCP_DEV=1`：可选开发模式，按需额外注册调试直通工具 `creo_toolkit_raw`（生产默认不注册）。
- **已接入 Antigravity / Claude / Cursor `mcp_config.json`**：
  ```json
  "MCP_CREO_MechDog": {
    "command": "F:\\cadworkspace\\MCP_CREO_MechDog\\.venv\\Scripts\\python.exe",
    "args": ["-m", "creo_v2"]
  }
  ```
- **原生构建与可选依赖**：
  - 编译/刷新 `build/creo_worker.exe`：`powershell -NoProfile -ExecutionPolicy Bypass -File tools\build_worker.ps1`（或调用 `creo_recover(action="rebuild_worker", apply=True)`）。
  - 逆向图像描边 / 网格切片 / 零 CUDA 伪彩热力图：`pip install -e ".[re]"`
  - 显式 opt-in 多模态 API 备用（非必需）：`pip install -e ".[media-api]"`

---

## 2. 11 生产工具 + 2 MCP Resources 速查

### MCP Resources（按需拉取，0 常驻 Token 税）
- `creo://guide/{topic}`：老工程师实战知识库与可执行入参范例，覆盖 `dsl_ops` / `selector_v2` / `plastic_process` / `tolerance_table` / `toy_macros` / `error_recovery` / `sop` / `astra_prompt`（`creo_guide(topic=..., op_name=...)` 亦支持直接查询 `creo_assemble`、`kinematic_sweep`、`creo_dfm`、`creo_export`、`creo_reverse` 完整 JSON 范例）。
- `creo://session/snapshot`：Creo 12.4 会话与常驻双协议 Daemon 实时健康摘要。

### 11 个正交生产工具
| 工具名 | 核心能力 |
| :--- | :--- |
| `creo_session` | 会话与常驻双协议 Daemon 管理（`status/list/open/close/erase/purge/restart_daemon`），0 写盘 |
| `creo_inspect` | 三级按需体检（`summary/tree/topology/mass/interference`），返回 `revision`、`state_hash`、`Selector v2` 锚点 |
| `creo_render` | 六视图正交拼图、无污染真 3D 三轴剖面（支持 `exclude_parts` 真实排除）、实物参考对比图，同帧返 `<150KB ImageContent` |
| `creo_model` | 唯一单件原子写事务入口：32 项对齐 C++ 原生 op（含 `split_body`/`remove_body`/`modify_dim`/`import_geometry`）、跨事务历史感知塑料工艺预检、6 大真几何注塑宏、双档 `mirror_part`、`split_bodies`、`replace_surface`、`set_accuracy(0.001)`、自动回滚与 `report_progress` 保活 |
| `creo_assemble` | 多级嵌套装配（真名共享零垃圾改名）、多实例无覆盖 `verify_mating_pairs` 同轴验检、全量三级干涉矩阵（超预算明细自动落盘 `.creo_v2/reports/`）、Pin/Slider 步进运动包络扫掠与双形态 Snapshot |
| `creo_dfm` | 单次 `ProPartTessellate` 本地 BVH + Shrinking Sphere 极速 DFM（`<150ms`）、`interference_allowlist` 透传分级、分层抽稀零 CUDA 2×2 伪彩热力图（`<150KB ImageContent`） |
| `creo_reverse` | 零 Creo 依赖逆向闭环：`video_ingest(auto: codex_cli→paste + 5 阶段进度上报)`、`image_trace(RETR_CCOMP 保留内孔 + caliper_bbox_mm 去视差，输出直通 creo_model)`、`caliper_blueprint`、`mesh_align/mesh_slice`、`fit_feedback(原地 modify_dim 调参)` |
| `creo_export` | 单项导出（STEP/X_T/STL/3MF/PDF/DXF）与**五合一工厂开模交付包**（`factory_package` 全量零件逐向 `part_pull_dirs` 审计 + **4 重绝对硬阻断门禁**：L1_HARD / 0.001mm 与 ASCII 命名 / STEP-X_T 重导零破面 / DFM 无 FAIL 且零致命干涉） |
| `creo_guide` | 兼容不支持 MCP Resources 客户端的按需手册与可执行工具范例查询 |
| `creo_job` | 追踪超过 25s 同步预算自动转异步的长任务（`status/wait/cancel`），多阶段实时进度 |
| `creo_recover` | `UNKNOWN_OUTCOME` 写锁人工对账（`inspect_lock/reconcile_accept/reconcile_rollback`）、`rebuild_worker(apply=True)` 实编工具与 `setup_callback` 向导 |

---

## 3. CAD 零基础 5 步玩具逆向开模 SOP

1. **采集与核销**：录 2 分钟拆机量测视频 + 10 秒长焦（`≥40cm, 2x/3x`）垫板环拍 → `creo_reverse(mode="video_ingest")` 建初始骨架并抽正交帧 → 1 分钟核销复核清单，用 `caliper_blueprint` 升格 `L1_HARD (verified=true)` 并把外包络锁给 `image_trace(caliper_bbox_mm)`。
2. **冻结 1:1 成品主骨架**：确认 `.creo_v2/skeleton.yaml` 的 1:1 成品名义尺寸、`mating_pairs` 与每件 `main_pull_dir`（严禁提前放缩水，缩水率统一记入工程 BOM）。
3. **双壳造型与六视图比对**：按路线 A（`split_body` 分型拆体 → 外拔模 + 外大圆角 `R_out≥T+0.3mm` → 开口抽壳）建左壳，用 `mirror_part(shell_pair_mirror)` 生成独立右壳，`creo_render(six_views|compare)` 比对实物。
4. **注塑内构 + 真 3D 剖面 + 运动包络**：用 6 大真几何塑料宏加整周美工线止口/火山口减胶带拔模 BOSS/真拔模加强筋/轴向压筋插销/导入斜面穿孔拔模卡扣/真球铰或角度限位关节 → `creo_assemble` 验三级干涉与 Pin/Slider 步进扫掠 → `creo_render(section)` 查真 3D 剖面。
5. **SLA 手板闭环 → 一键开模包**：导高精度 SLA STL 打印试装 → 口头偏差走 `fit_feedback` 生成 `modify_dim` 原地调参 → 全量零件 `creo_dfm(render_heatmap=True)` 全绿后调用 `creo_export(mode="factory_package", bom_source_assembly=...)` 通过 4 重硬门禁输出五合一开模交付包！

---

## 4. 离线 CI 与实机回归质量门禁命令

```powershell
# 1. 离线快速门禁（零 Creo 依赖，< 5s）
.venv\Scripts\ruff.exe check src\creo_v2 tests\v2
.venv\Scripts\mypy.exe --strict src\creo_v2
.venv\Scripts\pytest.exe tests\v2 --cov=creo_v2 --cov-fail-under=90

# 2. 原生 C++ Worker 编译与摘要同步
powershell -NoProfile -ExecutionPolicy Bypass -File tools\build_worker.ps1

# 3. Creo 12.4 实机 Phase 1~4 硬指标回归（需先启动本机 Creo 12.4 GUI）
.venv\Scripts\pytest.exe tests\v2_live -v
```
