# MCP_CREO_MechDog · Creo-MCP v2 (塑料/变形玩具实物逆向 & 工厂交付工业版)

![version](https://img.shields.io/badge/Creo--MCP-v2.3-brightgreen) ![legacy](https://img.shields.io/badge/legacy--v1-0.68.0-blue) ![license](https://img.shields.io/badge/license-MIT-green) ![platform](https://img.shields.io/badge/platform-Windows%20x64-lightgrey) ![python](https://img.shields.io/badge/python-3.12%2B-blue) ![Creo](https://img.shields.io/badge/Creo-9%20%2F%2010%20%2F%2012.4-orange) ![MCP](https://img.shields.io/badge/MCP-stdio-purple)

**推荐默认主入口已正式升级为 `Creo-MCP v2`（`python -m creo_v2` · 极简 11 个正交生产工具 + 2 个 MCP Resources，聚焦塑料玩具/塑料变形玩具实物逆向建模与对标 Q 战车成品图标准的工厂开模交付，常驻 Schema 体积 `< 2,700 Tokens`）**。详见 [Creo-MCP v2 快速上手指南](docs/CREO_V2_QUICKSTART.md)。

- **Creo-MCP v2 工厂级核心亮点**：
  - **高阶曲面 + 注塑原生内核 + 外科手术自愈**：`0x02` 32MB 双协议常驻 C++ Daemon；40+ 原生 op（含真曲面偏移 `surface_offset`、G2 `boundary_blend`、螺旋/变截面扫描、分型双向拔模、变半径倒圆、局部变壁厚抽壳、轨迹筋 `traj_rib`、草图文字浮雕）+ 13 大塑胶与变形机构真几何宏 + 第一代外科自愈闭环 `auto_heal=True`（圆角/抽壳/草图/选择器/拔模自动修复重试 + `ctx.report_progress()` 保活）。
  - **百件 Top-Down 单向骨架 + 多关节变形包络扫掠**：`v2_skeleton_create`/`v2_publish_geom`/`v2_copy_geom` 严格 `L0→L1→L2` 零循环参照，根治蜘蛛网互参；支持 `Pin/Slider/Cylinder/Ball/Planar` 连接副、`v2_transform_sequence` 多关节协同变形碰撞扫掠与扫掠包络 STL 导出、百件 `v2_simprep` 轻量化、`v2_famtable` 标准件族群表与零污染彩色爆炸图 `v2_exploded_view`。
  - **实物照定量视觉闭环 + 最优开模寻优 + 八合一工厂开模包**：`creo_render(compare)` 纯 CPU OpenCV 算实物照 vs 渲染图定量 IoU/Chamfer 误差与中文修模建议；`creo_dfm(optimize_pull_dir=True)` `<150ms` 自动选最优开模方向并附 3D 公差链（WC/RSS/10,000 次蒙特卡洛）、卡扣/转轴强度与开模成本估算；`creo_export(factory_package)` 输出含真机 2D `.drw`/PDF/DXF 工程图、爆炸图装配要点与 5 重零红线硬签发证书的工厂级开模交付包。
- **历史兼容入口（v1 · 0.68.0）**：原版 `python -m creo_mechdog`（126 工具，内置种子 12 枚）仍保留在 `src/creo_mechdog/` 供既有脚本平滑过渡。[BUG-276](docs/work-items/BUG-276.md)、[FEAT-154](docs/work-items/FEAT-154.md) · [版本说明](docs/release-notes/RELEASE_NOTES_0.68.0.md) · [GitHub Release](https://github.com/wudahua/MCP_CREO_MechDog/releases/tag/v0.68.0)

> 让 AI 客户端通过 MCP，直接在 Creo Parametric 里创建**原生可编辑的参数化特征**——不是导出死网格，也不是脚本录屏模拟。

**MCP_CREO_MechDog** 是由 **[机械狗社区](https://mechdog.cn/about.html)** 发起并开源的本地 MCP 服务（stdio）。它把 PTC Creo 官方 C/C++ Pro/TOOLKIT 封装成标准工具（当前 126 个公开工具，完整清单以运行时 `creo_capabilities` 为准），让 **WorkBuddy、Claude Desktop、Cursor** 等 AI 客户端可以直接听懂你的自然语言，在本机 Creo 中生成带草图、尺寸、约束与特征树的 `.prt` / `.asm` 并保存校验。

- **适合**：参数化零件快速建模、批量改尺寸/出变体、AI 驱动的「草图 → 实体/钣金 → 孔/圆角 → 装配 → 工程图」工作流、接管已有模型继续修改。
- **不适合**：高度依赖手工交互的复杂自由曲面造型、没有真实 Creo 与许可的「纯云端建模」。

---

## 核心亮点

- **原生可编辑特征树**：直接调用 Creo 官方 C/C++ Toolkit 创建草图、拉伸、旋转、孔、圆角、抽壳、钣金、装配与工程图，模型在 Creo 里可随时二次编辑。
- **保存即自动校验**：每次建模修改后自动保存 `.prt.N` / `.asm.N`，从磁盘重新加载并核对特征、尺寸、体积与参数（`saved_file_reloaded_and_verified`）。
- **安全可回滚**：内置 `revision` 版本保护、执行入口状态守卫与失败自动回滚，旧请求不会改坏当前模型。
- **纯本地可控**：所有几何计算均在你本机的 Creo 进程内完成；不上传模型文件、不改动 Creo 安装目录、不执行任意系统命令。

---

## 能力一览

| 场景类别 | 支持能力与代表工具 |
| --- | --- |
| **零件与批量计划** | 新建零件、多步特征计划与批量 JSON IR：`creo_new_part`、`creo_execute_plan`、`creo_execute_ir` |
| **草图与实体建模** | 坐标/标注草图（含样条、多边形、椭圆）、拉伸、旋转、标准孔/螺纹孔：`creo_create_sketch`、`creo_extrude`、`creo_revolve`、`creo_hole` |
| **修饰、阵列与基准** | 圆角（含全圆圆角）、倒角、抽壳、拔模、镜像、线性/轴阵列、基准面/轴：`creo_round`、`creo_chamfer`、`creo_shell`、`creo_mirror`、`creo_linear_pattern`、`creo_axis_pattern` |
| **钣金设计** | 新建钣金、平面首壁、折边/法兰、展平与折回：`creo_new_sheetmetal`、`creo_sheetmetal_planar_wall`、`creo_sheetmetal_flange`、`creo_sheetmetal_flat_pattern` |
| **装配与干涉检查** | 新建装配、组件装配与约束、位姿调整、装配分色与干涉/包围盒查询：`creo_new_assembly`、`creo_assemble_component`、`creo_list_components`、`creo_recolor_assembly`、`creo_check_interference` |
| **放样、翼型与曲面** | 种子放样、翼型叶片、边界混合曲面、填充、修剪、合并、加厚与实体化：`creo_new_loft_part`、`creo_new_airfoil_blade`、`creo_surface_loft`、`creo_quilt_merge`、`creo_solidify` |
| **参数化修改与查询** | 改草图/特征尺寸、参数与关系式、质量属性、特征树巡检与导出：`creo_set_sketch_dimensions`、`creo_set_dimensions`、`creo_get_mass_properties`、`creo_inspect_model`、`creo_export_model` |

> 完整工具清单与支持边界以运行时的 `creo_capabilities`、[兼容矩阵](docs/COMPATIBILITY.md) 及 [语法参考](docs/REFERENCE_SYNTAX.md) 为准。

---

## 3 步快速上手

### 1. 环境准备

| 项目 | 要求 |
| --- | --- |
| 操作系统 | Windows x64 |
| Python | 3.12+ x64 |
| CAD 与 SDK | Creo Parametric 9 / 10 / 12 及**对应版本的 Toolkit C/C++ SDK**（Creo 11 / 13 也可按同样方式适配，详见 [Issue #26](https://github.com/wudahua/MCP_CREO_MechDog/issues/26)） |
| C++ 编译器 | Visual Studio C++ Build Tools（含 MSVC x64 与 Windows SDK） |
| 许可与模板 | 本机可用的 PTC 许可，以及 Creo 公制模板（`mmns_part_solid_abs.prt` / `mmns_asm_design_abs.asm`） |

> Creo 软件、SDK、模板与许可需自行取得；MIT 许可证仅覆盖本项目原创代码、文档与内置种子库。

### 2. 一键安装与编译

1. 从 [GitHub Releases](https://github.com/wudahua/MCP_CREO_MechDog/releases) 下载最新源码包，解压到较短的可写目录（例如 `C:\MCP_CREO_MechDog`）。
2. 在解压目录打开 PowerShell，将路径替换为你的 Creo 安装根目录并执行：

   ```powershell
   .\setup.ps1 -CreoRoot 'C:\Program Files\PTC\Creo 10.0.0.0'
   ```

   安装脚本会自动创建 `.venv/` 虚拟环境、按你本机 SDK 编译原生执行器，并生成 `config.json` 与 `client-config.json`。完整排错与升级指引见 [docs/INSTALL.md](docs/INSTALL.md)。

### 3. 接入 AI 客户端并开始画图（默认推荐 Creo-MCP v2）

将以下配置填入你的 AI 客户端（Antigravity / WorkBuddy / Claude Desktop / Cursor 等）：

```json
{
  "mcpServers": {
    "MCP_CREO_MechDog": {
      "command": "C:\\MCP_CREO_MechDog\\.venv\\Scripts\\python.exe",
      "args": ["-m", "creo_v2"]
    }
  }
}
```

> 如需切回历史 126 工具旧入口，将 `args` 改为 `["-m", "creo_mechdog"]` 即可；新旧双入口共用同一个双协议 `creo_worker.exe` 常驻守护进程。完整 v2 工具与 5 步塑料玩具逆向开模 SOP 见 [docs/CREO_V2_QUICKSTART.md](docs/CREO_V2_QUICKSTART.md)。

连接成功后，直接用自然语言对 AI 说：

> **示例提示词**：「检查 Creo 会话就绪后，帮我新建一个零件：在 XY 平面画一个直径 20 mm 的圆并拉伸 30 mm，保存验证后再把直径改成 24 mm。」

<details>
<summary>查看 AI 实际调用的等价 JSON 计划示例（点击展开）</summary>

1. 调用 `creo_startup_status` 等待 `state == "ready"`、`creo_session_status` 确认连接。
2. 调用 `creo_execute_plan` 创建 Ø20×30 圆柱（长度单位固定 `mm`，角度固定 `deg`）：

```json
{
  "operations": [
    {"op":"sketch","label":"profile","plane":"XY",
     "entities":[{"type":"circle","name":"circle","center":[0,0],"radius":10}],
     "dimensions":[{"name":"diameter","type":"diameter","refs":[{"entity":"circle"}],"value":20,"position":[15,0]}]},
    {"op":"extrude","label":"solid","sketch":"profile","depth":30}
  ],
  "assertions":{"require_solid":true,"volume_mm3":9424.77796076938}
}
```

3. 轮询 `creo_get_job(job_id, detail="compact")` 至 `status == "succeeded"`，确认 `result.saved_file_reloaded_and_verified == true`。
4. 调用 `creo_set_sketch_dimensions(model_id=..., expected_revision=..., sketch="profile", values={"diameter":24})` 修改直径，实体自动更新。

> 两个核心约定：修改已有模型须传最新 `expected_revision`；Toolkit 为串行单通道，忙碌时会立即返回 `status="busy"`（不排队、不自动重试），已提交任务只轮询、勿重复提交。更多范例见 [`examples/`](examples/)。

</details>

---

## 关于我们 · 机械狗社区

本项目由 **[机械狗社区](https://mechdog.cn/about.html)** 发起人 **David（[@wudahua](https://github.com/wudahua)）** 发起维护。

**机械狗社区** 是一个专注于机械领域的互联网社群，通过分享「AI + 机械」工具与实践、设计图纸、技术文档、机械视频、招聘信息与采购/设计需求，已汇聚 **40 万+** 机械行业从业者。

### 社区平台矩阵（扫码入口见 [mechdog.cn/about.html](https://mechdog.cn/about.html)）

| 平台 | 名称 | 主要内容 |
| --- | --- | --- |
| **官网** | [机械狗社区（mechdog.cn）](https://mechdog.cn/) | 社区导航、AI+机械专题与官方扫码入口 |
| **微信公众号** | `机械图纸狗` / `机械视频狗` | 每日免费分享机械设计图纸、精选机械视频 |
| **微信小程序** | `极客共享` | 机械图纸搜索下载、视频学习、机械知识库 |
| **视频号 / 抖音 / B 站** | `机械狗社区` | 机械设计图纸与 AI+CAD 实战演示视频 |
| **微信交流群** | 社区微信群 | 每日图纸/视频分享与 AI 建模交流答疑 |
| **知识星球** | `机械狗 VIP 社区` | 机械加工、设备采购、委托设计等需求对接与深度资源 |

### 机械狗社区「AI + 机械」开源矩阵

| 方向 | 项目仓库 | 简介 |
| --- | --- | --- |
| **Creo 建模** | [MCP_CREO_MechDog](https://github.com/wudahua/MCP_CREO_MechDog)（本项目） | 一句话生成可编辑原生特征树（草图/实体/钣金/装配/工程图/曲面），官方 Toolkit 驱动 |
| **SOLIDWORKS 建模** | [MCP_Solidworks_Mechdog](https://github.com/wudahua/MCP_Solidworks_Mechdog) | 逆向重建与三维建模：特征级 IR、确定性编译、装配与回环验证 |
| **SOLIDWORKS 仿真** | [Solidworks_ClashMate_MechDog](https://github.com/wudahua/Solidworks_ClashMate_MechDog) | 本机自动运行 Motion Analysis 运动仿真与姿态核验 |
| **SOLIDWORKS 工程图** | [Solidworks_AssetMate_MechDog](https://github.com/wudahua/Solidworks_AssetMate_MechDog) | 一条命令出工程图，覆盖出图、标注、自检与原生 BOM 明细表 |
| **CATIA V5 建模** | [MCP_CATIA_MechDog](https://github.com/wudahua/MCP_CATIA_MechDog) | 一句话生成可编辑原生特征树，COM Automation 驱动 |

---

## 文档导航

| 我想… | 查看文档 |
| --- | --- |
| **Creo-MCP v2 快速上手、11 工具与 5 步开模 SOP** | [docs/CREO_V2_QUICKSTART.md](docs/CREO_V2_QUICKSTART.md) |
| 安装、编译排错与版本升级 | [docs/INSTALL.md](docs/INSTALL.md) |
| 查阅工具参数、引用格式与放样预检 | [docs/REFERENCE_SYNTAX.md](docs/REFERENCE_SYNTAX.md) |
| 找可直接参考的建模方案样例 | [examples/](examples/) |
| 确认各 Creo 版本的已测/未测范围 | [docs/COMPATIBILITY.md](docs/COMPATIBILITY.md) |
| 种子库说明 / 换电脑或迁移 Agent | [docs/SEED_LIBRARY.md](docs/SEED_LIBRARY.md)、[docs/MIGRATION.md](docs/MIGRATION.md) |
| 直接混合（`creo_loft`）一次性回调配置 | [docs/CALLBACK_LIFECYCLE.md](docs/CALLBACK_LIFECYCLE.md) |
| 查看各版本更新记录 | [GitHub Releases](https://github.com/wudahua/MCP_CREO_MechDog/releases) |
| 参与开发、查看工作台账与验收规范 | [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md)、[docs/BACKLOG.md](docs/BACKLOG.md) |

---

## 已知边界

- 并非所有参数组合与复杂几何都已实机覆盖；无效轮廓、基准或特征顺序由 Creo 内核返回诊断，由 AI 规划修正。
- 本机主要实机验收环境为 Creo 10 / Creo 12.4；Creo 9 已支持编译探测但本机未实机验收，Creo 11 / 13 依赖用户本机匹配 SDK 编译适配。
- 直接混合（`creo_loft`）需要一次性回调注册，使用内置种子放样（`creo_new_loft_part`）不需要；钣金四壁、部分成形类特征与复杂装配阵列仍有明确边界（见 [docs/BACKLOG.md](docs/BACKLOG.md)）。
- Toolkit 为串行单通道，无内置排队；Creo 正处于手工草绘或弹出模态对话框时，执行入口守卫会主动拦截并保护现有模型。

---

## 参与开发与许可证

- **开发者入口**：Creo-MCP v2 离线门禁统一使用 `.venv\Scripts\ruff.exe check src\creo_v2 tests\v2`、`.venv\Scripts\mypy.exe --strict src\creo_v2` 与 `.venv\Scripts\pytest.exe tests\v2 --cov=creo_v2 --cov-fail-under=90`；编译原生 Worker 使用 `powershell -NoProfile -ExecutionPolicy Bypass -File tools\build_worker.ps1`。历史 v1 入口与台账见 [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) 与 [docs/BACKLOG.md](docs/BACKLOG.md)。
- **问题反馈**：欢迎在 [GitHub Issues](https://github.com/wudahua/MCP_CREO_MechDog/issues) 提交使用反馈、环境适配日志或功能建议。
- **许可证**：[MIT](LICENSE)。第三方依赖声明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)；PTC Creo 软件、SDK、模板与许可不包含在本项目中。
