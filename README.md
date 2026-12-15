# TestPilot AI

本地优先的接口测试、UI 自动化与质量工程桌面工作台。当前交付形态为
**React + Electron 桌面端 + 本地 Python 执行服务**：双路线接口导入、资料完整度、
测试计划、结构化用例、人工确认、确定性执行、证据记录和独立报告。

## Electron 桌面端与 Web 工作台

桌面端与浏览器工作台共用 `client/dist` 和本机 Python 服务。项目、环境、接口、用例和报告默认使用
`%LOCALAPPDATA%\TestPilotAI\testpilot.db`。首次验收可以用 `--db` 指向独立数据库。

```powershell
python -m pip install -e ".[dev]"
npm --prefix client ci
npm --prefix client run build
python -m testpilot.web --port 8765
```

在浏览器打开 `http://127.0.0.1:8765`。如果要启动 Electron 桌面端，运行
`npm --prefix client run desktop`。Electron 会自己启动和关闭本地 Python 服务，可用
`TESTPILOT_PYTHON` 指定 Python 路径，或用 `TESTPILOT_DB` 指定独立数据库。

在项目根目录运行 `npm --prefix client run dev` 会启动网页调试服务，终端会显示访问地址。首次访问时在浏览器打开该地址。保存 React 界面或样式源码后，当前标签页会热更新。修改 Python 源码时，本地引擎会自动重启。开发模式默认使用 `.testpilot-dev/testpilot.db`。

Windows x64 包用 `scripts/build_client_windows.ps1` 构建。构建环境需已安装 npm 依赖及 Python
的 PyInstaller。产物默认位于 `release-react/TestPilotAI-win32-x64`，其中
`TestPilotAI.exe` 和同目录资源应一起保留。旧的 PySide6/Qt 桌面端已移除，构建与验收均以
Electron/React 桌面端为准。

### 本地测试与 CI

```powershell
npm --prefix client run build
python -m playwright install chromium
python -m pip install -e ".[dev,ui]"
pytest -q
```

GitHub Actions 会安装 Node/Python、构建 `client/dist`、安装 Chromium 并运行 pytest。
端到端用例位于 `tests/test_platform_ui_e2e.py`，质量门禁、无障碍与移动端检查使用同一套
React 构建产物和真实本地引擎。

## 自动化交付闭环

桌面端负责导入、环境与用例管理；新增无界面执行器用于定时回归、Docker 和 CI/CD。它支持失败重试、企业微信/钉钉 Webhook 或 SMTP 失败通知、历史通过率趋势 JSON，以及 HTML/JSON 报告。

CI 可以在一次回归中生成 JUnit 和 HTML。先为 Runner 准备包含测试项目、已确认用例和测试环境的 SQLite 数据库，再执行：

```powershell
testpilot-run --db testpilot.db run --project 1 --environment staging --junit junit.xml --html report.html --enforce-quality-gate
```

门禁按项目当前规则检查用例通过率和有响应的 HTTP 请求 P95。退出码 `0` 表示通过，`2` 表示拦截，`3` 表示证据不足或门禁无法完成。三种流水线示例在 [examples/ci](examples/ci)。

在「用例与套件 → 测试套件」中可勾选当前项目的已确认接口用例和场景用例，保存后运行并查看一份合并报告。CI 可设置 `TESTPILOT_SUITE_ID` 运行已保存的套件。涉及页面操作的套件需要 Playwright 浏览器，涉及 SQL 的套件还需要当前项目已登记的只读测试库 ID。

```powershell
testpilot-run --db testpilot.db suite-run --project 1 --suite 1 --environment staging --junit junit.xml --html report.html
```

导入 OpenAPI 后，可用 `testpilot-run --db testpilot.db mock --project 1 --port 5111` 在本机启动模拟接口。优先返回文档里的 JSON 示例，其次按基本 Schema 生成示例。

混编用例支持 Chromium、Firefox、WebKit 和多个桌面视口。安装 `.[ui]` 后用 `python -m playwright install chromium firefox webkit` 安装测试浏览器。UI 步骤可用 `{"kind":"ui","name":"比较订单页","action":"visual","key":"orders","max_changed_ratio":0.01}` 做视觉回归，首次运行勾选“采集视觉基线”。用 `action: "accessibility"` 可以检查页面语言、标题、图片说明、重复 ID 和表单标签。

ERP 金额对账可在只读 SQL 步骤中配置 `"decimal":{"expected":"10.00","tolerance":"0.02"}`。工业联锁用例用 `kind: "simulation"` 描述前置信号和时间帧，可验证掉电和恢复后的启用状态。覆盖追溯页面按环境登记的被测版本归集执行证据，支持关联需求与缺陷、导入行覆盖报告和查询失败聚类。

```powershell
testpilot-run --db .\data\testpilot.db run --project 1 --environment "测试环境" --retries 2
testpilot-run --db .\data\testpilot.db schedule
```

部署、通知配置、Docker 和演示流程见 [部署说明](docs/deployment.md)。

### SteelMill 外部 Runner 归档

TestPilot 可作为 SteelMill Runner 的控制与归档端：登记项目、环境、Runner 和 Manifest，校验
版本与 mutation 策略，随后归档 Runner 输出的 `result.json`。下列 CLI **不会执行 Shell 或启动
SteelMill**；实际 Runner 仍在 SteelMill 仓库、Docker 或 CI Worker 中受控执行。

```powershell
# 先创建项目和环境；capabilities 约束该环境是否允许 mutation。
testpilot-run --db .\data\testpilot.db environment-set --project 1 --name staging `
  --base-url https://staging.example.test `
  --capabilities-json '{"allow_mutation": false}' `
  --secret-refs-json '["steelmill-staging-account"]'

# 注册固定版本的 Runner，再登记 Manifest；命令返回 runner_run_id。
testpilot-run --db .\data\testpilot.db runner-register --project 1 `
  --project-key steelmill --name steelmill-runner --version 0.1.0
testpilot-run --db .\data\testpilot.db runner-run-queue --manifest .\run-manifest.json

# Runner 完成后归档其标准结果，并查询运行记录。
testpilot-run --db .\data\testpilot.db runner-run-complete --run-id 1 --result .\result.json
testpilot-run --db .\data\testpilot.db runner-run-list --project 1
```

## 当前范围

> 说明：当前路线 A 是“源码证据 + 基础业务流程执行”原型，不等于完整的隐藏工艺覆盖；多数据库、消息/第三方副作用观测、运行时链路和 AI 受控对话按 [V4.0 落地规划](docs/project-plan-v4.0.md) 分阶段实现。

- 创建、选择和删除测试项目
- 保存多套测试环境
- 导入 OpenAPI 3.x、Swagger 2.0 JSON/YAML、Postman Collection v2.1、cURL 和 HAR
- 自动识别 ASP.NET Core 与 Spring Boot 后端源码，从 Controller 提取路由、参数、
  DTO、鉴权信息和源码位置
- 展示接口、参数、请求体、响应和来源
- 统计资料完整度并给出补充建议
- 配置 Base URL、Header，手工发送单个 HTTP 请求
- 预览测试计划，按接口约束生成结构化用例
- 人工确认高风险用例后批量执行
- 状态码、响应耗时和 JSONPath 断言
- 请求结果展示与敏感字段脱敏
- SQLite 保存用例、运行结果和报告记录
- 导出独立 HTML/JSON 测试报告
- 源码方法/事务/SQL 写入证据、运行时 Trace、A/B 差异报告和脱敏可重放测试包
- SQLite schema 观测及可选 PostgreSQL/MySQL DB-API 适配器（需项目自行安装驱动）

详细能力边界与验收状态见 [第一阶段验收清单](docs/reports/phase1-acceptance.md)，操作流程见
[使用说明](docs/user-guide.md)，当前项目规划基线见
[V4.0 落地规划](docs/project-plan-v4.0.md)。完整文档索引见 [docs/README.md](docs/README.md)。
