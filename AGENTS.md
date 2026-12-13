# Repository Guidelines

## 项目结构与模块职责

- **主线架构（Creo-MCP v2，推荐默认入口 `python -m creo_v2`）**：全部新业务放在 `src/creo_v2/`，聚焦塑料/变形玩具实物逆向建模与对标 Q 战车成品图标准的工厂开模交付，严格遵守单向 5 层 Clean Architecture DIP（`domain ← compiler ← ports ← application ← adapters & mcp`，仅 `mcp/bootstrap.py` 注入 adapters）；暴露极简 11 个正交生产工具 + 2 个 MCP Resources（常驻 Schema ≤ 12,800 chars，单工具 ≤ 1,800 chars，常规信封 ≤ 1,536 bytes；`CREO_MCP_DEV=1` 按需注册 `creo_toolkit_raw`）。详见 [docs/CREO_V2_QUICKSTART.md](docs/CREO_V2_QUICKSTART.md)。
- **历史兼容层（v1）**：`src/creo_mechdog/` 仅做历史兼容维护，不新增业务耦合。根级 Python 入口只转发或启动 CLI。服务 stdout 仅承载 MCP 协议。原生执行器采用 C++17 双协议常驻 Daemon（`native/worker_daemon.cpp` + `native/v2_*.cpp`）；模块分工与进程链见[架构](docs/development/ARCHITECTURE.md)。

`.venv/`、`build/`、`jobs/`、`models/`、根 `seed_registry.json`、`toolkit.lock` 及下文列出的本机配置与生成物不得进入源码包或发布附件。

## 运行时边界与开发准入

- **Toolkit 单通道**：通道忙碌时立即拒绝新提交（`isError=true`、`status="busy"`，携带 `blocking_job_id`/`blocking_model_id`/`blocking_operation` 与重试指引），不排队、不自动重试；已接受任务只轮询 `creo_get_job`。未新增队列前（参见 BUG-009）不要假设 FIFO 或容量保证。
- **台账与指南**：以 `docs/DEVELOPMENT.md` 为开发入口、`docs/BACKLOG.md` 为唯一工作台账；功能/缺陷/整理在实现前登记固定 ID 与验收方式（复杂条目使用 `docs/templates/WORK_ITEM.md`）。先复现缺陷再修复，优先处理 P1 稳定性问题。Toolkit API 查证见 [中文开发指南](docs/development/CREO_TOOLKIT_GUIDE.md) 与 `.agents/skills/creo-mechdog-dev/SKILL.md`。
- **文档规范**：历史演进与背景说明见 [GOVERNANCE_HISTORY.md](docs/development/GOVERNANCE_HISTORY.md)；文档归档与防膨胀规则见 [docs/README.md](docs/README.md)。

## 构建、测试与开发命令

- **Creo-MCP v2 离线门禁（< 5s，零 Creo 依赖）**：
  - `.\.venv\Scripts\ruff.exe check src\creo_v2 tests\v2`
  - `.\.venv\Scripts\mypy.exe --strict src\creo_v2`
  - `.\.venv\Scripts\pytest.exe tests\v2 --cov=creo_v2 --cov-fail-under=90`
- **原生 C++ Worker 编译**：`powershell -NoProfile -ExecutionPolicy Bypass -File tools\build_worker.ps1`（自动同步 `build/source.sha256` 并链接 `build/creo_worker.exe`）。
- **Creo 12.4 实机回归**：`.\.venv\Scripts\pytest.exe tests\v2_live -v`。
- 历史 v1 开发命令按改动类型选择[开发命令与检查](docs/DEVELOPMENT.md#命令与检查)。

服务标识统一为 `MCP_CREO_MechDog`；当前本机 Git 主检出目录为 `D:\my\MCP_CREO_MechDog`（原 `E:\Projects\MCP_CREO_MechDog` 路径已不存在）。本机开发联调若使用独立调试项 `MCP_CREO_MechDog_dev`（或直接配置 `MCP_CREO_MechDog`），应指向 `D:\my\MCP_CREO_MechDog` 并禁用旧 C 盘副本和 test 项；不得擅自改动其他 agent 正在使用的客户端配置或会话。核查当前服务实际加载目录与入口的只读方法：1) 查看客户端 MCP 配置的 `command`/`args`/`cwd`（如 `C:\Users\Administrator\.workbuddy\mcp.json`、`C:\Users\Administrator\.codex\config.toml`）；2) 用 `Get-CimInstance Win32_Process` 查看运行中 Python MCP 进程命令行；3) 调用 MCP 工具 `creo_capabilities(detail="full", section="runtime")` 或 `creo_server_info` 核对 `code_root`、`server_entry`、`python_executable` 与 `source_changed_since_startup`。

## 代码风格、单位与测试约定

- **代码风格**：Python 4 空格缩进（`snake_case` / `PascalCase`，Ruff 配置见 `pyproject.toml`）；C++17 与 Toolkit 命名（`.clang-format`）；详见 `docs/development/CODING_STANDARD.md`。`docs/development/style-baseline.json` 仅记录历史存量，禁止新增诊断或自动重建；`docs/validation/` 历史反馈原件保持逐字节一致（已在 Ruff 排除）。
- **单位与标签**：长度 mm，角度度；特征标签以小写字母开头，仅含小写字母、数字和下划线，最多 28 字符。
- **单元测试**：`tests/unit/test_*.py`，修改校验或保护逻辑时补充回归用例。修改原生代码后需运行对应 `tools/test_*.py`，确认几何断言与 `saved_file_reloaded_and_verified=true`。证据须记录提交号、dirty 状态、源码指纹、命令、环境与未测范围，不得用历史证据替代当前验证。
- **WorkBuddy 黑盒约定**：用户提到“WorkBuddy 测试”或索要测试提示词时，指通过 WorkBuddy 直接调用已连接 MCP 工具做黑盒验收——不查看/修改源码，不执行本地 `tools/test_*.py`、`dev_check.py`、单测或源码探针，不读本机配置补齐细节；无法由 MCP 观察的内部机制记为“未验证”。开发者测试与 WorkBuddy 验收分别记录，互不替代。

## 沟通与汇报风格（白话总结优先）

每次完成功能开发、缺陷修复、排查或整理后，回复用户必须遵循“先白话、后追溯、明边界”的三段式结构（细则见 [白话改动说明](docs/development/CREO_CHANGE_EXPLANATION.md)）：

1. **一、白话改动摘要**：默认读者熟悉软件工程但不熟悉机械/Creo 术语；按条用「**之前** → **现在** → **实测效果**」讲清改了什么、解决了什么痛点、为什么有效，首次提到必要 Creo/几何术语时顺手解释。
2. **二、主要改动文件与台账追溯**：列出关键代码/配置/测试文件及对应工作卡 ID（`BUG-xxx` / `FEAT-xxx` / `DEV-xxx`）。
3. **三、验证证据与未测范围**：明确写出源码基线（commit / dirty / 源码指纹）、实机与离线门禁结果，并诚实单列未测范围与当前是否已提交/发版。

## 提交、合入 main 与 Release（项目全局）

- 开发使用 `codex/<条目>-<主题>` 短分支，提交标题指明条目 ID 与变更。能力变化同步更新文档。
- 合入或直接提交 `main` 的代码、工程配置与门禁消费的元数据（版本标识、`docs/releases/*.json`、种子记录、主台账状态/目标版本单元格、工作卡首页状态行、README 当前版本段）必须同流程发布新版本 GitHub Release，并核对远端提交、标签、附件及 SHA256；纯叙述文档满足[文档直通](docs/development/RELEASING.md)条件（仅 `.md`、`docs:` 前缀、不动版本标识、提交后 `check_release_records --post-release` 与 `check_backlog_counts` 通过）的可直接提交 `main`，不发版。版本以 `version.py` 为准；准备、验收及收尾见[发布流程](docs/development/RELEASING.md)。

## 配置、许可与本机实机常设授权

- `config.json`、`client-config.json`、`native/constants.inc`（由 `tools/generate_constants.py` 生成）不得提交或进入发布包；保留第三方许可，不提交 PTC SDK/许可数据（DEV-092 `references/creo13.4.0.0-sdk/` 仅作本地查证例外，见 [GOVERNANCE_HISTORY.md](docs/development/GOVERNANCE_HISTORY.md)）。
- **本机实机常设授权（2026-11-19）**：无需逐次确认，即可新建 Toolkit 连接、启动/重启 Creo 与 nmsd、结束卡死或异常 Creo/worker 进程（先确认无残留 worker 并记录原因）、清理残留 `toolkit.lock` 与 `unknown` 保护状态、编译执行器、建模、GUI 操作及几何/保存重载验收；不得删除或改写用户模型与已发布远端产物（Git Tag / GitHub Release）。工作区主干仅保留当前次版本线的发布与验证记录，历史版本原件通过 Git 标签 `archive/pre-docs-cleanup-v0.60.1` 与对应 Release 追溯。
