# UI 自动化框架实施计划

> 版本：2026-09-26 · 可实施设计稿  
> 配套原型：[UI 自动化工作台](../prototypes/UI自动化工作台原型.html)（模拟数据，不执行真实测试）

## 1. 定位、继承关系与首个闭环

本计划面向**被测项目的 Web 页面**。TestPilot 当前是 Electron/React 桌面程序（旧 PySide6 桌面端已移除），它的桌面控件回归另行处理。现有《测试计划》要求以 Playwright 覆盖登录、创建项目、上传文件、查询结果；《phase0-多项目接口自动化框架基线》确定了“通用内核 + 项目适配 + 测试资产”和 RunManifest/RunResult v1。UI 自动化直接接入这条 Runner 链路，不复制一套项目、环境和报告系统。

第一条验收链路：**选项目与环境 → 选模块/套件/数据集 → 生成受控 Manifest → UI Runner 执行 → 生成 Result、JUnit、HTML、截图与 Trace → TestPilot 按 `run_id` 归档 → 查看失败与回归差异**。先在一个 Web 项目完成 P0 只读流程和一条可清理的写入流程，再扩到多模块、多项目。

现有后续实施文档仍把部分真实 Gitea 审批 Job 和长期稳定性标为待验收。这些事项独立跟踪；UI 方案不把它们描述为已验收能力。

## 2. 技术选型：明确采用什么、为什么

| 领域 | 第一版决定 | 原因与边界 |
| --- | --- | --- |
| 编程与执行 | Python 3.12+、`pytest`、同步版 `pytest-playwright` | 与现有 Python/pytest 资产一致；插件提供隔离的 `page/context` 夹具、浏览器参数、截图和 Trace 选项。一个测试默认一个 BrowserContext。暂不混用异步 API。 |
| 页面组织 | Page Object + Component Object + 业务 Flow | 页面对象封装页面定位与动作；跨页面流程在 Flow；断言留在用例/领域断言层。很多页面时按业务模块拆包，不建“万能页面基类”。 |
| 定位与等待 | `get_by_role`、`get_by_label`、`get_by_test_id`、`expect` | 优先可访问语义和约定的 `data-testid`；依赖 Playwright 自动等待和可重试断言。仅在明确异步业务条件下等待具体响应/状态，禁止固定 `sleep`。 |
| 参数化 | `pytest.mark.parametrize` + 标准库 `csv`/`json` | CSV 管扁平等价类/边界组合，JSON 管嵌套流程与多步期望；导入时校验格式和唯一 `data_id`，每一行形成可追踪变体。 |
| 套件选择 | 现有 `config/test_suites.yaml` + pytest marker + 稳定 `case_id` | 平台只选择已登记路径、marker 和用例 ID，禁止用户输入任意命令或未登记测试文件。 |
| 机器结果 | `result.json`（RunResult v1）+ `junit.xml` | `result.json` 是 TestPilot 入库和回归对比的唯一事实源；JUnit 给 CI 使用。 |
| 人读报告 | 第一版 `pytest-html --self-contained-html` 输出 `report.html` | 与现有 Runner 必需的单个 HTML 文件一致；TestPilot 自己承载模块、趋势和证据索引。截图/Trace 作为独立产物由平台打开，不依赖 HTML 内嵌附件。 |
| Allure | **先不作为必需依赖**；后续按需生成附加报告 | Allure 擅长步骤、层级和附件，但还需要 Allure 命令行/Java、结果目录和历史搬运。若试点证明 `pytest-html` + 平台证据页不足，再在不替换 Result/HTML 基线的前提下增加。 |

这条路线是“**pytest 负责测试生命周期，Playwright 负责浏览器，POM/Flow 负责可维护性，JSON/JUnit/HTML 各负其责**”。不要把 `pytest-html`、Allure 和 TestPilot 数据库各自做成一套相互冲突的用例/结果来源。依赖与浏览器二进制按项目锁定版本；CI 镜像、开发机和报告记录实际版本。

## 3. 项目、模块、用例、数据、套件的归属

| 对象 | 权威来源 | TestPilot 中的用途 |
| --- | --- | --- |
| 项目 | 已登记 `project_id`、测试资产 Git 仓库/分支、项目适配配置 | 选择项目、查看仓库 SHA、Runner 版本和负责人；一个项目可有多个环境 |
| 环境 | TestPilot 环境记录 + 运行时 Secret 引用 | Base URL、浏览器能力、写入权限、账号池；不把密码写进 Git 或数据文件 |
| 模块 | 项目资产中的 `config/ui_modules.yaml` | 稳定 `module_id`、名称、父模块、负责人、页面范围、关联 API/需求；允许两级树，不以 URL 自动推导模块 |
| 用例定义 | `tests/ui` 中的 pytest 函数与 `case_id` marker | 平台从受控 `collect-only` 生成只读用例索引；代码仍是执行逻辑来源 |
| 数据变体 | 带 `data_id` 的 CSV/JSON 文件 | 展示同一用例的正向、边界、异常数据；文件随 Git 版本走 |
| 套件 | 现有 `config/test_suites.yaml` | 固定 `suite_id`、模块、风险、入口 Manifest、超时和审批要求 |
| 回归计划 | TestPilot 的计划配置或版本化计划文件 | 在套件基础上定义触发时机、环境、数据 Profile、门禁和负责人 |
| 运行结果 | 不可变的 `run_id` + RunResult v1 + 产物目录 | 任务详情、趋势、失败分类、跨版本对比和下载 |

`case_id` 一经发布保持稳定，例如 `UI-PROJECT-001`；数据行用 `data_id`，最终变体键为 `case_id:data_id:browser`。改测试名称或文件路径不改变历史 ID；业务含义改变时新建 ID、旧用例标记废弃。项目和模块删除走归档状态，历史报告始终能引用旧 ID。平台可通过受约束的步骤编辑器创建 `CaseSpec` 草稿，并生成 Python/CSV/JSON 暂存文件与差异；正式发布必须经过校验、试运行、评审和 Git 版本管理。桌面 UI 不提供任意 Python 执行入口，也不静默覆盖已有测试资产。

多项目采用“**同一 Runner 包 + 各项目自己的页面/流程/数据资产**”。试点可在应用仓库的测试分支保存资产；若独立仓库更适合团队协作，平台仍需记录应用 SHA 与测试资产 SHA。不得复制通用内核作为每个新项目的起点。

建议目录（示例，不要求立即迁移现有 API 代码）：

```text
ui-runner/                         # 固定入口、Manifest 校验、结果转换；不含业务页面
projects/<project_id>/               # Runner 以此为受控工作目录
  pytest.ini                        # 注册 case_id 等 marker
  config/ui_modules.yaml           # 模块树、负责人、页面范围
  config/test_suites.yaml          # 已登记套件与风险
  config/environments/*.yaml       # 非敏感模板与 Secret 引用
  pages/                            # Page Object；从项目根目录导入
    common/                         # Header、导航、上传框等共享组件
    project/                        # ListPage、FormPage、DetailPage
    generated/                      # 界面生成的暂存页面对象，评审后提取共用部分
  flows/                            # 登录查询、创建上传等跨页流程
  data/ui/*.csv                     # 扁平数据表与界面生成的 CSV
  data/ui/*.json                    # 多步/嵌套场景与界面生成的 JSON
  tests/ui/
    test_project_search.py
    test_project_create.py
    conftest.py                     # 只放项目范围的 pytest 夹具
artifacts/<run_id>/                # 运行产物，不进 Git
```

## 4. 页面很多时怎么组织和维护

按**业务模块 → 页面/可复用组件 → Flow → 测试**四层组织，不按所有 URL 建一个巨大目录，也不让测试脚本直接到处写选择器。

1. **模块**：如“身份权限 / 项目管理 / 文件处理 / 结果查询”。每个模块有 `module_id`、负责人和 P0/P1 页面清单；跨模块流程以主业务归属模块，附关联模块标签。
2. **Page Object**：负责页面入口、主要元素定位、动作和就绪检查，如 `ProjectListPage.search(name)`；一个复杂页面可拆成表格、过滤栏、弹窗等 Component Object。仅在对象被多个真实页面复用时抽组件。
3. **Flow**：编排多页面业务动作，接收数据和测试上下文，返回业务 ID/可观察结果；不隐藏断言，也不无条件重试失败动作。
4. **Test**：表明场景、数据、期望、优先级和风险；通过 `expect` 做用户可见状态断言，必要时调用现有 API/数据库只读观察器做交叉核对。

定位优先级：角色/名称 → Label → 约定 `data-testid` → 稳定 CSS。动态表格先按行的业务主键缩小范围再找按钮；弹窗与 iframe 使用其作用域定位；新窗口由 `expect_popup` 等明确捕获。UI 团队与开发约定关键控件的稳定测试 ID，禁止把自动生成的深层 CSS、`nth-child` 和绝对 XPath 当长期资产。页面对象中保存定位，数据文件中**不保存选择器或任意脚本**。

示意代码（API 形状，具体字段按试点项目调整）：

```python
class ProjectListPage:
    def __init__(self, page):
        self.page = page

    def search(self, name: str):
        self.page.get_by_role("searchbox", name="项目名称").fill(name)
        self.page.get_by_role("button", name="查询").click()
        return self.page.get_by_role("row", name=name)


@pytest.mark.ui
@pytest.mark.smoke
@pytest.mark.case_id("UI-PROJECT-001")
@pytest.mark.parametrize("row", load_csv("data/project/search.csv"), ids=lambda row: row["data_id"])
def test_project_search(page, row):
    result_row = ProjectListPage(page).search(row["keyword"])
    expect(result_row).to_be_visible() if row["expected"] == "found" else expect(result_row).to_have_count(0)
```

实际项目先建立数据加载器的格式校验和稳定 ID，再写参数化测试；示例中的 `load_csv` 不是当前仓库已经实现的函数。

## 5. 用例从哪里来、包含哪些情况

**输入**：需求/验收标准、页面清单、角色权限、接口契约、历史缺陷、手工回归步骤。**产出**：场景矩阵 → 人工评审 → 稳定 ID 的 pytest 测试与数据行 → `collect-only` 校验 → 导入 TestPilot。Playwright Codegen/AI 可以提供定位或步骤草稿，但不能把录制脚本未经整理直接作为回归用例，也不能自动批准写入场景。

每条用例至少登记：`case_id`、项目/模块、标题、需求或缺陷引用、优先级 P0/P1/P2、风险 `readonly/mutation`、前置条件、角色、数据集、步骤意图、关键断言、清理方式、负责人、标签和启用状态。数据变体还必须有 `data_id`、输入和期望。首批场景矩阵：

| 类型 | 首批必测示例 | 放在哪层 |
| --- | --- | --- |
| 主流程 | 登录 → 查询 → 详情；创建 → 上传 → 结果 → 清理 | Flow + 少量 P0 E2E |
| 输入等价类/边界 | 空值、长度上下限、特殊字符、重复名称、文件类型/大小界限 | 同一测试的 CSV/JSON 数据变体 |
| 失败与异常 | 必填缺失、非法文件、接口失败、处理超时、重复提交 | 独立用例或数据变体；核对明确错误态 |
| 权限与会话 | 未登录、只读账号、越权按钮/路由、会话过期 | 独立角色夹具与权限用例 |
| 状态与副作用 | 刷新后状态保留、页面与 API/数据库一致、写入失败后无残留 | UI 断言 + 可授权的只读观察器 |
| 兼容与可用性 | 窄屏关键操作、不同浏览器、可访问语义 | 第二轮扩展，不与首批 P0 全量笛卡尔积相乘 |

规则：一条用例验证一个清晰的业务目的；相同操作不同输入才参数化，业务流程明显不同则拆用例。P0 集合保持短而稳定。出现页面功能缺口时先补断言，不用截图差异代替业务断言。

## 6. CSV/JSON 数据驱动与生命周期

CSV 用 UTF-8（可带 BOM，但读取时统一处理），表头固定；每行都要有唯一 `data_id`、启用状态、场景类别和显式期望。例如：

```csv
data_id,scenario,keyword,expected,enabled
P001,正常项目,示例项目,found,true
B001,不存在项目,不存在-样例,not_found,true
B002,空查询,,validation_error,true
```

JSON 用于上传、角色与多步状态等嵌套数据；文件含 `schema_version`，同样保证唯一 ID：

```json
{
  "schema_version": 1,
  "cases": [
    {
      "data_id": "UPLOAD-001",
      "role_ref": "project_editor",
      "fixture": "fixtures/sample-small.pdf",
      "expected": {"upload_status": "completed", "result_visible": true},
      "cleanup": "delete_created_project"
    }
  ]
}
```

加载器在**收集阶段**校验文件存在、编码、字段集合、类型、重复 `data_id`、`enabled`、相对路径不越出项目资产根目录及 fixture 文件哈希；错数据直接阻断收集，不在执行中跳过。数据文件只放可提交的脱敏样例和 Secret **引用名**；账号、Token、Cookie、真实客户数据由运行环境注入。运行时生成 `run_id` 前缀的唯一资源名，记录创建 ID 到资源台账，测试结束逆序清理；清理失败单列为失败/阻断证据。并发前先区分只读数据、账号池和独占写入数据，写入默认串行。

版本规则：数据集路径、文件 SHA、Git SHA 和 `data_id` 一起进入 Result metadata；修改数据不覆盖旧 Run。环境专用值放环境/适配层，CSV/JSON 不直接写 Base URL 或绝对本机路径。平台可预览和选择数据 Profile，编辑文件仍通过 Git 评审。

## 7. Runner 接入、执行策略与验收状态

TestPilot 从受控套件目录生成 Manifest v1：`selection.paths/markers/case_ids` 只能落在 Runner 工作目录的登记范围；`policy.allow_mutation` 与环境能力同时校验。`metadata.ui` 放 `browser=chromium`、视口、`suite_id`、`plan_id`、数据 Profile 等非敏感执行配置；Secret 在运行时解析。现有平台对 mutation 还有本机环回地址限制，第一版不绕过。RunResult v1 保持不变；每个参数化变体写独立 `cases[]` 项及证据路径。

Runner 固定流程：Manifest/schema 校验 → 环境健康检查 → 收集并核对用例索引 → 创建 `run_id` 目录 → pytest 执行 → 归一化结果 → 生成/校验必需产物 → TestPilot 幂等导入。固定 CLI 入口拼装 pytest 参数，不接收平台传入的任意 shell 片段。首批仅 Chromium/桌面、单 worker；跨浏览器和并行在数据隔离得到证据后加入。失败允许保留截图与 Trace；只读且明确幂等的用例可以限次重试，首次失败仍保留。写入用例不自动重试。

本机试点的固定命令形状如下；实际路径、marker 和浏览器由 Runner 根据已校验的 Manifest 生成，不由工作台输入自由文本：

```powershell
python -m pytest tests/ui -m "ui and smoke" --browser chromium --tracing retain-on-failure --screenshot only-on-failure --output artifacts/RUN_ID/playwright --junitxml artifacts/RUN_ID/junit.xml --html artifacts/RUN_ID/report.html --self-contained-html
```

Runner 再依据 pytest 收集与运行结果生成 `result.json`；HTML 和 JUnit 都不反向作为平台状态的权威来源。

## 8. 报告、证据与回归对比怎么管理

```text
artifacts/<run_id>/
  manifest.json          result.json           junit.xml
  report.html            runner.log            resource_ledger.json
  cases/<case_id>/<data_id>/failure.png
  cases/<case_id>/<data_id>/trace.zip
```

`result.json` 是状态、计数、用例、浏览器/版本、数据 SHA、失败分类及产物索引的权威记录；`junit.xml` 给 CI；`report.html` 给离线阅读；截图与 Trace 单独受控存放。TestPilot 数据库只保存运行元数据、摘要和受控相对路径，文件留在本地/CI 制品存储。入库时校验 `run_id`、路径范围和必需文件，重复导入同一 Manifest/Result 幂等。截图/Trace 可能含页面文本、Cookie 或请求信息，默认仅在本机受控位置保留失败证据，导出/共享前按项目策略遮罩和检查；报告不输出凭据。

报告页按**项目 → 模块 → 套件/计划 → Run → 用例变体**下钻。列表展示环境、应用 SHA、测试资产 SHA、浏览器、起止时间、通过/失败/错误/跳过、清理残留和产物完整度；详情展示失败步骤、预期/实际、截图、Trace、日志和资源台账。状态映射：断言失败 `failed`，Runner/环境初始化 `error`，风险/依赖未满足 `blocked`，人工停机 `cancelled`；不要把“重跑成功”覆盖首次失败。

回归差异用稳定的 `case_id + data_id + browser` 对齐**同环境、同数据 Profile**的上次基线：新增失败、持续失败、已修复、新增/删除用例、耗时变化。环境或数据 Profile 不同先提示“不可直接对比”。报告保留期建议先由项目策略配置：失败证据长于通过证据；过期清理需保护仍被缺陷或发布记录引用的 Run。

## 9. 回归计划与质量门禁

| 计划 | 选择与触发 | 默认环境/风险 | 门禁 |
| --- | --- | --- | --- |
| 提交门禁 | 框架/页面对象单测、数据 schema、`collect-only` | 离线，不开浏览器访问业务系统 | 必须通过，保证资产可收集 |
| 部署后 Smoke | P0 只读登录、查询、详情 | 获批准测试环境，人工或部署后触发 | P0 全通过；环境/Runner 错误阻断 |
| 变更影响回归 | 变更模块 → 关联页面/Flow/历史缺陷用例 | 测试环境；写入需审批 | 相关 P0/P1 全通过；映射缺失提示人工补选 |
| Nightly | P0/P1 + 风险较高长流程 | 独占可清理环境 | 不留脏数据；记录 flaky 与首次失败 |
| 发布候选 | 全部 P0/P1、关键 P2、跨模块 Flow | 固定版本与环境，写入审批 | 无未解释失败/错误/残留，产物齐全 |

变更影响映射维护 `module_id → 页面对象 → Flow → case_id`；先由模块负责人维护显式关系，不根据文件名臆断覆盖率。计划保存选择条件与冻结后的具体用例清单，两者都进入 Manifest/报告，避免回归过程中代码变动导致“同名不同集”。P0 失败不得靠多次重跑放行。偶发失败进入隔离队列，记录负责人、复现证据、修复期限；隔离用例不计作通过，重要门禁必须有替代验证。

## 10. 工作台导航：严格按四层进入

工作台采用**项目 → 模块 → 用例 → 报告**的主路径，不把这些对象做成互不相干的平级标签。面包屑始终显示当前路径，上一层可点击返回；搜索命中某个用例或报告时先定位其项目与模块，再打开目标，避免失去归属。大项目列表分页/按名称筛选，模块树按当前项目加载，不一次展开所有项目的全部用例。

| 层级 | 列表展示与管理动作 | 进入下一层后展示什么 |
| --- | --- | --- |
| 1 项目管理 | 项目 ID、名称、资产仓库/分支与 SHA、Runner、环境、模块数、最近运行；新建/归档/搜索项目 | 选定项目后进入该项目的模块管理；项目设置和项目级回归计划留在当前项目上下文 |
| 2 模块管理 | 模块树、稳定 `module_id`、负责人、页面范围、用例数、P0 覆盖、最近失败；新建/归档/筛选模块 | 选定模块后进入其用例管理；模块级 Smoke/回归套件在这里配置 |
| 3 用例管理 | `case_id`、标题、优先级、风险、数据变体数、来源文件、最近结果；筛选、草稿、收集同步 | 选定用例后进入它的报告管理；CSV/JSON 数据、步骤、断言和清理策略在用例详情中查看 |
| 4 报告管理 | 当前用例的历次结果，按 `run_id`、环境、浏览器、数据变体、时间、状态筛选；基线对比 | 选择某次结果看失败步骤、截图、Trace、JUnit、HTML、日志与清理证据 |

**关系与存储**：`Project 1:N Module 1:N CaseDefinition 1:N CaseVariant`。一次 Run 属于一个 Project，可执行多个模块/用例；`CaseResult` 同时引用 `run_id`、`case_id` 和 `data_id`。第四层“报告”是按当前用例过滤的 Run/CaseResult 视图，**不复制** `result.json` 或截图。项目层可展示汇总趋势，但任何失败下钻最终回到“项目/模块/用例/报告”的完整路径。

数据文件是用例的版本化附件，回归计划是项目或模块的选集配置，它们不额外占据导航层级。创建任务从项目/模块/用例的当前上下文进入，先展示冻结用例清单、数据 Profile、环境、浏览器和风险；完成后导航到关联用例的报告。多模块计划在项目层管理，模块内计划在模块层管理，均复用同一个 Runner 任务与 `run_id`。

### 10.1 左侧子导航与实际操作路径

“UI 自动化”下展开 **项目管理、模块管理、用例管理、脚本工坊、执行任务、报告管理**。它们是当前上下文的操作入口，不是六套平级数据：未选项目不能进入模块；未选模块不能进入用例；未选用例不能进入脚本、执行和报告。面包屑始终保持项目/模块/用例归属，换项目要清空下级选择。移动端仍能访问相同入口。

| 入口 | 页面实际可操作内容 | 保存/执行边界 |
| --- | --- | --- |
| 项目管理 | 搜索分页、新建草稿、配置资产仓库/分支、应用版本、Runner、环境/Secret 引用、回归计划 | 环境能力与项目资产登记后才允许执行 |
| 模块管理 | 模块树、负责人、页面范围、模块 Smoke、覆盖和最近失败 | 模块 ID 只在当前项目内管理 |
| 用例管理 | 场景矩阵、优先级/风险、步骤与断言、CSV/JSON 数据、变体、收集状态 | 草稿可以设计脚本，未登记或数据不合格不可执行 |
| 脚本工坊 | 表单建步骤、导入 Codegen 草稿、定位器检查、编辑数据、校验、预览/导出 Page Object、pytest 用例和数据 | 生成先入暂存区；差异、`collect-only`、试运行和评审通过后写 Git |
| 执行任务 | 选单用例、模块 Smoke、项目 Smoke；展示冻结清单、环境、浏览器、数据 Profile、写入风险、产物策略 | 只向登记 Runner 发送 Manifest；写入需授权环境和清理方案 |
| 报告管理 | 当前用例的运行历史、按状态/环境筛选、失败证据、Run 产物和回归基线 | 多用例 Run 共享 `run_id`，按 `case_id/data_id` 下钻 |

### 10.2 从界面设计到脚本的可执行闭环

`项目/模块 → 新建用例 → 选择页面与动作 → 添加明确断言 → 编写 CSV/JSON 数据 → 校验 → 生成暂存产物 → diff/评审 → pytest --collect-only → 试运行 → 登记用例 → 选择回归计划执行 → 报告下钻`。动作第一版限定为打开页面、点击、输入、断言可见和断言文本；复杂流程进入受评审的 Flow/POM 代码。每个步骤是带版本的结构化数据（动作、定位策略/目标、值来源、断言、风险），而非把 Python 字符串直接交给执行器。

录制按钮在当前 Electron/React 桌面端启动 Playwright Python Codegen 的受控进程，目标 URL 必须来自当前项目的已登记环境。Codegen 可录制点击、输入和基础断言；导入时只解析支持的语句为**步骤草稿**，未知语句逐行提示，不执行粘贴代码。测试人员核对定位器、增加业务断言、把固定输入改为数据字段。浏览器认证状态是敏感资料，不进入脚本或 Git。Codegen 本身生成的是初稿，项目 Page Object/Flow 由模板和人工评审维护。[Playwright Python Codegen](https://playwright.dev/python/docs/codegen)

生成器固定输出 `pages/generated/<case_id>_page.py`、`tests/ui/test_<case_id>.py`、`data/ui/<case_id>.csv|json` 和生成清单（实际文件名把 ID 规范成小写下划线）。Runner 以当前项目资产根目录为工作目录，锁定 `pytest-playwright` 与 `pytest-base-url`，从已登记环境注入 `base_url`；`pytest.ini` 注册稳定 `case_id` marker。测试使用插件的 `page` fixture、按 `data_id` 参数化，页面对象封装定位器。每次生成记录模板版本、CaseSpec SHA、数据 SHA、目标路径与 diff；相同输入得到相同产物。**已有同名文件不直接覆盖**，用户先检查差异，再合并到模块共享 POM。发布门禁：字段/schema、唯一 ID、至少一个业务断言、相对路径/定位规则、数据字段引用、Secret 扫描、Python 语法、`pytest --collect-only`、目标环境试运行与清理结果。失败时保留草稿及错误，不登记为可回归用例。

配套 [交互原型](../prototypes/UI自动化工作台原型.html)可体验左侧子导航、四层下钻、结构化步骤编辑、受限录制片段导入、CSV/JSON 校验、Python/数据文件预览与下载、选集预检、模拟执行和报告。它是静态原型；真正启动 Codegen、保存到测试资产仓库、运行 pytest 与回写 Result 属于 U2 实现。

## 11. 分期交付与通过条件

| 阶段 | 交付 | 可核实的通过条件 |
| --- | --- | --- |
| U0 试点设计 | 目标 Web 项目、模块树、P0 场景矩阵、测试环境与数据清理约定 | 两条流程的页面、角色、断言、数据、风险和清理可逐项复核 |
| U1 独立 Runner | pytest-playwright/POM/Flow、CSV+JSON 校验、只读和写入样例、四件套+截图/Trace | 成功、断言失败、数据错误、环境错误、清理失败均输出正确状态与证据 |
| U2 平台工作台 | 子导航、项目/模块/用例索引、CaseSpec 草稿、Codegen 导入、脚本/数据生成与 diff、回归计划、任务和报告接入 | 生成物可通过语法/收集/试运行门禁；同输入产物稳定；`run_id` 一致；只执行登记套件；风险拦截和失败下钻通过 |
| U3 回归运行 | 变更映射、Smoke/Nightly/发布候选门禁、趋势与隔离队列 | 连续一个迭代周期结果稳定；失败和残留可追溯；报告能比较同环境基线 |

**第一批实际开发顺序**：确定试点项目 → 固定模块/ID/数据 schema → 建独立 Runner 和一条 P0 只读用例 → 接 `result.json`/HTML/JUnit → 加失败证据 → 加可清理写入流程 → 接 TestPilot 工作台与 CaseSpec/脚本暂存生成 → 做回归差异。没有具体被测 Web 页面、角色和清理接口前，不虚构“真实用例已跑通”。

## 12. 依据

- [Playwright Python：Codegen 录制与定位器生成](https://playwright.dev/python/docs/codegen)
- [Playwright Python：pytest 插件、夹具与 Trace/截图选项](https://playwright.dev/python/docs/test-runners)
- [Playwright Python：Page Object Model](https://playwright.dev/python/docs/pom)、[定位器](https://playwright.dev/python/docs/locators)、[认证状态](https://playwright.dev/python/docs/auth)
- [pytest：参数化](https://docs.pytest.org/en/stable/how-to/parametrize.html)、[marker](https://docs.pytest.org/en/stable/how-to/mark.html)
- [pytest-html：报告与附件约束](https://pytest-html.readthedocs.io/en/stable/user_guide.html)
- [Allure pytest：安装、产物与附件](https://allurereport.org/docs/pytest/)、[历史与重试](https://allurereport.org/docs/history-and-retries/)
