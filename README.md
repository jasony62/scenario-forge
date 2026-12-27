# scenario-forge

Scenario Forge（场景锻造炉）：无人需求自驱开发循环中的「需求源」子系统。
场景不是静态存储，而是被锻造、回炉、淘汰的活库——向需求与开发智能体持续供给
「可派生、可证伪、可淘汰」的场景条目，驱动「出题 → 开发 → 评估 → 修订」循环。

设计文档：《Scenario Forge 场景库系统设计 v0.6》。

## 快速开始

```bash
# 0. 首次使用：从示例包导入一个项目（projects/ 是运行时目录，随用随生，不入库）
python3 scripts/forge.py import-project --name default --file examples/default.sfproj.json

# 1. 看库况（项目、覆盖率、待审数、场景集状态）
python3 scripts/forge.py --project default stats

# 2. 起 Web 控制台（只读浏览 + 审核批准/驳回）
python3 scripts/server.py            # http://127.0.0.1:8765/

# 3. 一键冒烟（临时项目上跑通 提案→批准→组卷→派生 全链，跑完即清理）
python3 scripts/smoke.py

# 4. 全量单元测试（forge 96 + server 31 + agents 27 + mcp_http 21 + assertion 23 + mcp 15 + contract 21 + policy 10 + bundle 6 + clock 6 = 256）
python3 tests/run_tests.py          # 加 -v 看每个用例

# 5. 导出接入契约（OpenAPI 3.1 + 枚举 + 状态机 + 三端能力矩阵）
python3 scripts/forge.py contract --out docs/api-schema.json

# 6. 接入面验收（以外部智能体身份经 MCP 自检，只读不写）
python3 scripts/acceptance.py --project default
```

零第三方依赖：forge.py / contract.py / server.py / mcp-server.py / smoke.py / tests 全部只用 Python 3 标准库。

## 测试体系

| 层 | 文件 | 覆盖 |
|---|---|---|
| 端到端链路 | scripts/smoke.py | 业务全链 + 防护断言（67 项），验证「能跑通」 |
| CLI 核心 | tests/test_forge.py | 项目生命周期、画像/网格初始化、提案七字段校验、全部 op、组卷规则、需求卡状态机、评估回写、stats/check、四项摩擦指标与绕行巡检、标尺卷冻结/运行/出分/抓住率与只读保护、结构化错误码、幂等/分页、错误分支 |
| HTTP 转接 | tests/test_server.py | 全部 GET/POST 端点、契约/健康/自省端点、错误码与状态码对齐、审批/提案/组卷/派生/关轮经 API 全链、标尺卷冻结经 HTTP 转接、台账分页 |
| MCP 协议 | tests/test_mcp.py | 握手/ping、49 工具 schema 与注解、structuredContent/isError、只读+写链路、必填/白名单/整型校验、协议错误码 |
| 智能体接入 | tests/test_agents.py | 令牌签发/落盘无明文、HUMAN_ONLY 硬拦（含手改注册表）、scope 矩阵、过期/停用/轮换、--token 会话配对、/api/friction 管理员权限、/api/canary / /api/bench-freeze / /api/bench-run / /api/bench-score 人专属 403、事件日志与轮转、提示词版本、MCP 映射快照 |
| MCP 远程接入 | tests/test_mcp_http.py | POST /mcp 握手与协议协商、Mcp-Session-Id 会话（缺/未知/结束/无状态）、scope 过滤与人专属剔除、越权与令牌错误、GET/DELETE 边界、审计 via=mcp-http |
| 契约一致性 | tests/test_contract.py | 契约端点 ↔ server 路由、能力矩阵 ↔ MCP 工具（元工具单独对账）、落盘 api-schema.json 与代码同源（防漂移） |
| 审批策略 | tests/test_policy.py | 默认人审、策略校验（不可自动 op / 未知 op / mode 非法）、assisted 自动生效与台账、相似度与配额 defer、kill switch、人批准仍可用 |
| 项目包 | tests/test_bundle.py | 导出范围/计数、导入往返、路径越界与必需文件校验、重名冲突、不覆盖已有项目 |
| 接入面验收 | scripts/acceptance.py | 以外部智能体身份经 MCP 只读走一遍（契约/读能力/错误码/分页），支持指定真实项目，26 项 |

统一入口 `python3 tests/run_tests.py`（256 用例），结束自动清理测试项目。测试用例同时是行为契约文档：所有防护规则（id 永不复用、删除防护、状态机单向、参数白名单、人专属硬拦）都有对应断言。

## 接入契约（给智能体看的面）

业务逻辑、枚举、错误码、状态机都单点定义在 `scripts/contract.py`，三端与测试共用，避免多处漂移。

**获取契约**：

```bash
python3 scripts/forge.py contract            # 契约默认：核心语义 + 分区目录（--section/--endpoint 按需切片）
python3 scripts/forge.py enums               # 仅枚举与状态机
curl localhost:8765/openapi.json             # OpenAPI 3.1
curl localhost:8765/api/capabilities         # 三端能力矩阵（aligned=true 表示无差集）
```

**契约粒度（按需取，别一次读全量）**

`sf_contract` 无参只给核心语义与分区目录，端点明细要显式取：

| 调用 | 返回 | 实测体量 | 用途 |
|---|---|---|---|
| `sf_contract()` | 枚举、四套状态机、提案七种 op、错误码、幂等/分页/鉴权口径 + `sections` 目录 | 约 10 KB（HTTP 13.6 KB） | 接入第一步，智能体默认读这个 |
| `sf_contract(section="endpoints")` | 端点索引：`id/method/path/summary/capability`，**不含** `params/returns` | 约 8.5 KB | 「找端点」 |
| `sf_contract(endpoint="propose")` | 单个端点全量：入参、返回字段、错误码 | 0.2–1.1 KB（`propose` 0.7 KB） | 「用一个端点」 |
| `sf_contract(section="enums")` 等 | 单分区：`enums` / `state_machines` / `proposal_ops` / `error_codes` / `capabilities` / `mcp_http` / `notes` | 0.7–4.6 KB | 只补某一类语义 |
| `sf_contract(section="all")` | 旧全量（含 69 个端点明细） | 约 41–49 KB | 兼容与导出，不建议智能体默认读 |

三端同一口径：MCP 工具参数 `section` / `endpoint`；HTTP `GET /api/contract?section=&endpoint=`；
CLI `forge.py contract --section/--endpoint`。`--out` 仍写全量 `docs/api-schema.json`。
`GET /openapi.json`（约 76 KB）保留给工具链与活文档，不在智能体路径上。

**统一错误模型**（HTTP / MCP / CLI 同一套码）：

```json
{"error": {"code": "NOT_FOUND", "message": "项目 x 不存在（可用项目：...）", "details": {}}}
```

| code | HTTP | 语义 |
|---|---|---|
| MISSING_FIELD | 400 | 缺必填，`details.missing` 列缺失项 |
| VALIDATION | 400 | 格式或业务规则不通过 |
| UNAUTHORIZED | 401 | 未提供凭据或凭据无效：令牌缺失/停用/过期/轮换后失效 |
| FORBIDDEN_SCOPE | 403 | 智能体越权：目标项目不在 scope，或能力组未授予（details 带允许列表） |
| HUMAN_ONLY | 403 | 人专属操作（审批、删库类），任何令牌均不可调用 |
| NOT_FOUND | 404 | 项目/场景/提案/需求卡/场景集不存在 |
| CONFLICT | 409 | 重复提交/重复批准/已终态/被引用不可删 |
| TIMEOUT | 504 | forge 超时 |
| UNKNOWN | 500 | 未分类 |

**人专属硬拦**：approve / reject / delete-project / delete-persona / delete-demand /
set-approval-policy / init-rubric / canary / bench-freeze / bench-run / bench-score 任何令牌均不可调用（403 HUMAN_ONLY）；
admin 能力组永不对智能体开放。

**幂等**：`propose` 带 `client_ref`、`build-suite` 带 `client_ref`，同键重试返回已有记录（`duplicate:true`）；`derive` 对已消费场景集重复调用返回既有需求卡。

**分页**：全部增长型列表（scenarios/pending/demands/reports/suites/ledger/agent-activity/agents/runs/run-detail events）支持 `limit` / `offset`（默认 20，上限 500），响应带 `total` / `count` / `offset` / `limit` / `truncated`，筛选先于分页；台账每条带 `event_id`（LE-xxxxx）并回传全库 `ops` facet，`agent-activity` 回传近 24h 全量聚合 `stats_24h`。

**写响应可回溯**：所有写命令回传 `ledger_event`（台账事件 id），`propose` 回传 `pr_id` 与 `approval_required`（auto/human）及 `next` 提示。

**部署边界与鉴权**：默认本地回环无鉴权。开启 `--token T` 后：管理员凭据
`X-SF-Token` 头，或控制台经 `POST /api/session/pair` 配对获得 12h 会话 Cookie
（HttpOnly/SameSite=Strict，POST 须同源）；智能体凭据 `Bearer sfk_…` 或
`X-SF-Agent-Token`，按「项目 × 能力组」scope 授权。智能体与运行监控在控制台
「智能体」页签管理（权限与令牌 / 接入包 / 提示词 / 运行监控）。注意：本方案是
**协作约束，不是多租户强隔离**——给不可信方部署须收权（--token、MCP 只走
HTTP 网关、数据目录权限）。响应带 `X-Request-Id` 与 `X-SF-Version`。

**角色即权限契约**：非 `custom` 角色的能力组由 `ROLE_PRESETS` 固定，创建/更新时
逐项目校验，偏离返回 409 `CONFLICT`（details 带 `role/expected/given`）；只有
`custom` 允许自由组合。智能体视图附带 `effective_role` 与 `role_drift`（历史数据
若能力组偏离预设，生效角色按 `custom` 处理并打标），控制台列表会显示「权限已偏离
预设」。事件日志记 `role`，审计不必再回注册表反查。

**长操作**：不提供异步任务接口——本地回环 + 单项目数据量小，同步超时 HTTP 30s / MCP 60s，超时返回 `TIMEOUT`，批量操作请拆分。

## MCP 接入

外部智能体经标准 MCP（Model Context Protocol）协议接入（取代「记命令行再 shell 调用」）。三种接入形态：stdio 子进程（下面两种执行模式）、HTTP 远程（`POST /mcp`，本节末）。

- **HTTP 网关模式（推荐）**：配置 `SF_AGENT_TOKEN`（`sfk_…` 智能体令牌）后自动启用，所有调用经 server.py 统一鉴权（项目×能力组 scope）并记调用日志与运行轨迹。环境变量：`SF_SERVER_URL`（默认 http://127.0.0.1:8765）、`SF_PROJECT`、`SF_RUN_ID`（选填）。
- **本机 CLI 模式**：未设令牌时向后兼容，直连 forge.py（管理员/调试通道）；`SF_LEGACY_CLI=1` 强制。

**远程接入（MCP Streamable HTTP）**：客户端不必启动子进程，直接连 `POST /mcp`：

```json
{
  "mcpServers": {
    "scenario-forge": {
      "type": "http",
      "url": "http://192.168.1.10:8765/mcp",
      "headers": {
        "Authorization": "Bearer sfk_...（控制台「智能体→权限与令牌」创建后填入）",
        "X-SF-Project": "default"
      }
    }
  }
}
```

- 握手：`initialize` → 回 `Mcp-Session-Id`（后续请求带回，24h 有效）；`?stateless=1` 可免会话；
- 协议：支持 `2025-06-18` / `2025-03-26` / `2024-11-05`，`MCP-Protocol-Version` 头校验；
- 响应：`application/json`（不提供服务端主动推送流，`GET /mcp` 返 405）；`DELETE /mcp` 结束会话；
- 鉴权与审计：与 stdio 完全同一套——`tools/call` 在服务端内侧回环调用 `/api/*`，由中间件判 scope、记事件（`via=mcp-http`）；
- 边界：未开 `--token` 时 `/mcp` 仅允许本机访问；对局域网/公网暴露须 `--token`（并建议反向代理加 TLS）。

```json
{
  "mcpServers": {
    "scenario-forge": {
      "command": "python3",
      "args": ["/path/to/scenario-forge/scripts/mcp-server.py"],
      "env": {
        "SF_SERVER_URL": "http://127.0.0.1:8765",
        "SF_AGENT_TOKEN": "sfk_...（控制台「智能体→权限与令牌」创建后填入）",
        "SF_PROJECT": "default"
      }
    }
  }
}
```

20 个智能体接入端点经 `/openapi.json` 暴露；MCP 两种传输的端点与协议版本见 `x-sf-mcp-http`。

49 个工具（`sf_` 前缀，46 业务 + 3 元工具），协议为 stdio JSON-RPC（零依赖手写）
与 Streamable HTTP（同一工具表，`POST /mcp`），
另实现 MCP 标准 `prompts/list` / `prompts/get`（拉取角色提示词）。返回结构：
`result.content[0].text`（JSON 字符串，兼容旧客户端）+ `result.structuredContent`（解析后结构）
+ `result.isError`（失败时为 true，错误码与 HTTP 一致原样透传）。

| 分组 | 工具 |
|---|---|
| 自省（接入第一步） | sf_contract（默认核心语义+目录；`section`/`endpoint` 按需切片）/ sf_enums（枚举+状态机） |
| 只读（read 组，17） | sf_projects / sf_stats / sf_check / sf_list_scenarios / sf_scenario_detail / sf_demand_detail / sf_personas / sf_grid / sf_suite_detail / sf_suites（含 status）/ sf_ledger / sf_pending（含 status）/ sf_demands / sf_reports / sf_rubrics … |
| 初始化写入（scenario_edit 组） | sf_add_persona / sf_update_persona / sf_set_grid / sf_propose |
| 组卷关卷（suite 组） | sf_build_suite / sf_custom_suite / sf_close_suite |
| 需求卡流转（demand 组） | sf_derive / sf_demand_status |
| 评估回写（eval 组） | sf_report |
| 人专属（403 HUMAN_ONLY，仅本机/控制台） | sf_approve / sf_reject / sf_delete_demand / sf_delete_persona / sf_delete_project / sf_set_approval_policy / sf_init_rubric / sf_canary / sf_bench_freeze / sf_bench_run / sf_bench_score |
| 智能体元工具（任何有效令牌） | sf_whoami（身份与权限自检）/ sf_get_prompt（拉提示词）/ sf_heartbeat（运行心跳） |

权限执行在服务端（不在工具层）：HTTP 网关模式下按令牌的「项目 × 能力组」scope
放行/拒绝（403 带允许列表）；台账与执行者上下文（actor_id/actor_name/run_id/via）
由服务端注入，智能体不可自报。

## 目录结构

数据根（下面这些文件与项目目录所在处）缺省是仓库内 `projects/`，可用环境变量
`SF_PROJECTS_DIR` 指到别处；`scripts/paths.py` 是解析单点，`forge.py / server.py /
agents.py / prompts.py` 都经它取路径，不在别处硬编码目录。测试与冒烟默认落在
一次性临时根（`.temp/`），跑完即删，不往仓库数据写任何登记。

时间同理，`scripts/clock.py` 是当前时间的解析单点，可用 `SF_NOW`（ISO8601，支持
`Z` 后缀）把时间钉住，例如 `SF_NOW=2026-12-26T10:00:00+08:00`。冻结后日配额、未审
配额、摩擦指标窗口、事件归档日期、报告与台账时间戳、令牌过期都跟随该时刻——用于
重放同一实验、复现跨天结果。不设则取真实时间；值非法时回落真实时间并在 stderr 提示
一次，不静默失败。

`projects/` 整体是**运行时数据根**，已在 `.gitignore` 忽略：项目和它的全部内容
（网格、画像、场景、场景集、需求卡、提案、台账）以及注册表、令牌 hash、调用
日志都随使用生成，不进版本库。要分发或留档的项目，导出成项目包
`examples/*.sfproj.json`；仓库自带 `examples/default.sfproj.json` 作为示例，
首次使用用 `import-project` 导入即可（见「项目包」一节）。

```
scenario-forge/
  projects/                # 运行时数据根（多项目容器，每项目数据完全隔离）——不入库

    _agents.json           # 智能体注册表（全局；token 只存 sha256）——运行时产物，不入库
    _events/               # 智能体调用日志按日归档 YYYY-MM-DD[-NN].jsonl（单日 64MB 分片，保留 180 天；含被拒）——运行时产物，不入库
    _agent_events.jsonl    # 旧版调用日志（与 .1 一起只读兼容，新事件不再写入）——运行时产物，不入库
    _agent_prompts.json    # 角色提示词（项目覆盖 + 版本历史）——运行时产物，不入库
    _runs.json             # 运行轨迹（run_id 心跳，保留 200 条）——运行时产物，不入库
    _projects.jsonl        # 项目事件登记（删项目仍留痕）——运行时产物，不入库
    _benches/              # 标尺卷只读快照副本 BENCH-xxx-<base_project>/（完整可运行项目）——运行时产物，不入库
    default/               # 默认项目 = scenario-forge 仓库自身（自举）
      grid.json            # 坐标网格：画像轴 × 任务轴，cells 记录每格场景
      suite-rules.json     # 组卷规则（配比/覆盖/失败优先/规模上限），改版须记版本
      approval-policy.json # 审批策略（human/assisted + 自动生效 op 的硬条件与配额）
      personas/            # 画像库 P-xxx.md：带负面属性，只供取锚点
      scenarios/           # 场景卡 SC-xxx.json：七字段，缺字段拒收
      suites/              # 场景集 SUITE-YYYYMMDD-NN：一次迭代的冻结输入
      tasks/               # 需求卡 DM-*.json：需求与开发智能体的产物
      pending/             # 待审提案 PR-xxxx.json：智能体写，人批准/驳回
      bench/               # 标尺卷冻结清单 BENCH-xxx.json 与评分台账 BENCH-xxx.scores.jsonl（绕行扫描排除）
      ledger.jsonl         # 台账：审计事实源（追加写，不改历史；含 actor 执行者字段）
  scripts/
    forge.py               # 确定性操作脚本——提案提交与活库写入唯一入口
    contract.py            # 接入契约单点：端点/枚举/错误码/状态机/能力矩阵/能力组/角色预设
    policy.py              # 项目审批策略与自动生效判定（硬条件/相似度去重/配额/治理指标）
    paths.py               # 数据根解析单点：SF_PROJECTS_DIR 或缺省仓库内 projects/
    agents.py              # 智能体注册表与令牌管理（签发/轮换/停用/统计）
    prompts.py             # 角色提示词模板（内置默认 + 项目覆盖 + 版本历史）
    server.py              # 本地薄服务：托管控制台 + JSON API + 鉴权中间件/事件日志/运行监控
    bundle.py              # 项目包导出/导入与校验（.sfproj.json）
    mcp-server.py          # MCP stdio 服务（49 工具；HTTP 网关或本机 CLI 双模式）
    mcp_http.py            # MCP Streamable HTTP 传输（POST /mcp，远程接入；工具表复用 mcp-server.py）
    smoke.py               # 一键端到端冒烟
    acceptance.py          # 智能体接入面验收（经 MCP 只读自检）
  examples/
    default.sfproj.json    # 示例项目包（default 的内容范围：画像/场景/评分表/场景集）
  tests/                   # 256 用例：forge / server / agents / mcp_http / assertion / mcp / contract / policy / bundle / clock
    _env.py                # 测试数据根隔离（SF_PROJECTS_DIR → .temp/test-projects/<suite>-<pid>）
  docs/
    api-schema.json        # 导出的机器可读契约（forge.py contract --out 生成）
    approval-policy.md     # 审批策略操作手册（何时开/看哪些指标/defer 原因/怎么回滚）
  CHANGELOG.md             # 版本历史（README「版本」只留当前版本与最近三条）
  web/
    console.html           # Web 控制台外壳（静态结构与挂载点，原生 ES 模块入口）
    styles/                # 样式分层：tokens 设计令牌 / base 布局 / components 组件 / views 视图
    js/
      main.js              # 入口：项目切换、面板路由（含二级子页 hash）、全局动作装配
      core/                # 基础设施：api（含 401 配对）/ dom / modal / toast / router / actions / meta / draft / pagination / labels
      views/               # 8 个面板视图：overview / grid / scenarios / pending / suites（考卷：场景集 + 标尺卷两段）/ demands / ledger / agents（四子页）
      features/            # 跨视图弹窗与动作：场景/场景集/需求卡详情、场景提案表单、评估报告表单
```

业务逻辑只在 `forge.py` 一处实现；`server.py` 是转接壳，所有 API 经
subprocess 调 forge.py，不重复实现。想找任何行为定义，直接看 forge.py
对应子命令函数（`cmd_propose` / `cmd_approve` / `cmd_build_suite` …）。

## 核心数据流

```
场景管理智能体 propose ──▶ pending/ 待审区
                              │ 人经 Web 控制台 approve / reject
                              │ （项目授权 assisted 时，new_scenario 满足策略硬条件与配额
                              │   自动生效，approval=auto:policy-vN，走同一条落库路径）
                              ▼
                     scenarios/ 活库（网格自动挂格，台账 created）
                              │ build-suite 按 suite-rules.json 组卷
                              ▼
                     suites/ 场景集（built，成员冻结）
                              │ derive 派生需求卡（需求与开发智能体）
                              ▼
                     tasks/ 需求卡 ──▶ 按卡实现并 claim/finish ──▶ 评估智能体打分
                              │ report 回写评分证据
                              ▼
                     ledger.jsonl + 失败证据回流（自动产 append_failure_mode 提案）
```

角色纪律（谁不碰什么）：

| 角色 | 职责 | 禁止 |
|---|---|---|
| 场景管理智能体 | 场景增删改提案、组卷、台账记账 | 绕过待审区直写活库 |
| 需求与开发智能体 | 从场景集派生需求卡，再按卡实现并流转领取/交付 | 绕过场景集直接取活库场景、读写场景库 |
| 评估智能体 | 按 rubric 打分、产出失败证据 | 与需求实现同进程自评自过 |
| 人 | 仅经 Web 控制台浏览 + 批准/驳回；可在项目上授权「受控自动」 | 直接编辑数据文件 |

预设只有三个智能体角色（外加自由的 `custom`）。需求发生与开发曾是两个角色，
但两者能力组完全相同（`read + demand`）、区别只在提示词，合并为一个角色后
「派生 → 实现 → 交付」由同一智能体一气做完，少一次令牌交接。
旧角色名 `dev` 仍可传入（`ROLE_ALIASES` 归一化为 `demand_flow`），历史注册表不需迁移。

上表角色在系统里是**权限契约**（角色 → 固定能力组，见 `ROLE_PRESETS`），
不是提示词标签：给智能体选了「评估智能体」就拿不到 `scenario_edit`，想让它顺手
改场景必须先改成 `custom` 并显式勾选——这一步会让它在列表里显示为自定义，
不再顶着「评估」的名。

提案自动化边界（三段式；规则与策略都落文件，不靠临场判断）：

1. **永不自动**：`delete_scenario` / `merge` / `deprecate` / `status_change`
   （不可逆或会丢信息），写策略时就拒收；
2. **规则白名单**：`append_failure_mode` 按 `suite-rules.json`
   `auto_approve_low_impact` 自动生效（approval=`auto:rule`）；
3. **项目授权**（可选）：项目切到 `assisted` 后，`new_scenario` 在审批策略硬条件
   与配额内自动生效（approval=`auto:policy-vN`）；任一条件不满足则照常 pending，
   并在 propose 回包给 `deferred_reason`（如 `similar_to:SC-003(0.81)`、
   `quota_daily:3/3`）。

自动生效≠免校验：与人工批准共用 `apply_proposal()`，七字段/锚点/判据校验、
网格挂格、台账记账完全同一条路径，只是换了个拍板人。

## 审批策略（项目级授权）

文件：`projects/<项目>/approval-policy.json`，默认 `mode=human`（所有提案等人批）。
人对项目授权一次即可切到 `assisted`，可随时一键关回：

```bash
# 读（智能体也可读：sf_approval_policy / GET /api/approval-policy）
python3 scripts/forge.py --project default approval-policy

# 人授权：只有 new_scenario 受控自动；额度与阈值都在策略里写死
python3 scripts/forge.py --project default set-approval-policy --by 我 --json '{
  "mode": "assisted",
  "ops": {"new_scenario": {"enabled": true, "max_per_day": 3,
                           "max_unreviewed": 6, "similarity_threshold": 0.6}},
  "note": "观察期：只放开新建场景"}'

# 一键关闭（kill switch，立即生效，不用重启服务）
python3 scripts/forge.py --project default set-approval-policy --json '{"mode":"human"}'
```

`new_scenario` 自动生效必须同时满足：画像在库、任务轴在网格、`acceptance_ref`
可解析、id 未占用且未在台账退役、与库内非淘汰卡的任务相似度 <
`similarity_threshold`、今日自动数 < `max_per_day`、未评估自动卡 <
`max_unreviewed`。

治理与留痕：`set-approval-policy` 是人专属（智能体令牌一律 403 HUMAN_ONLY）；
每次变更升版本并写台账 `policy_changed`（附 before/after 全量快照）；
`stats.approval_policy` 给自动生效占比、未评估自动卡、首轮 F1/F2 数。

操作层面（何时该开、看哪三个指标、`deferred_reason` 怎么读、如何回滚）见
[docs/approval-policy.md](docs/approval-policy.md)。

## 摩擦指标与绕行巡检（3b）

四项摩擦指标全部从**归档事件**与**台账**的既有字段聚合，不做业务文件内容扫描；
默认窗口 **30 天**（`--days N` / `GET /api/friction?days=N`，正整数，否则 400
`VALIDATION`）。查询通道为 CLI `forge.py friction` 与管理员端点
`GET /api/friction`（在 `AGENT_ADMIN_ENDPOINTS`，仅控制台/本机 CLI；智能体令牌
一律 403 `FORBIDDEN_SCOPE`）；不新增 MCP 工具，也不改能力矩阵/角色预设。

| 指标 | 口径（文档即契约） |
|---|---|
| 错误率 `error_rate` | `(fail + denied) / calls`；`calls` 为窗口内该项目全部调用事件数（排除巡检自身写入的 `suspect_offbook` 归档事件），无调用记 0.0 |
| 调用密度 `call_density` | 同一 `run_id` 内 `calls ÷ 该 run_id 的台账业务事件数`；仅统计带 `run_id` 的 run，分母＝同窗口该 `run_id` 的全部台账条目（任意 `op`，不含 `suspect_offbook`），分母为 0 的 run 不参与聚合；`by_run` 给出逐 run 明细 |
| 自省返工率 `rework_rate` / `self_rework_rate` | 「取全量契约后又按 `endpoint=` 单取」的次数 ÷ 取契约次数；全量契约＝`tool=sf_contract` 且无 `endpoint`、`section` 为空或 `all`；同一 `run_id`（缺省按 `agent_id`）内按时间顺序配对。`/api/contract` 调用现经中间件记事件，事件保留可选 `section`/`endpoint` 字段 |
| 绕行率 `offbook_rate` | 归档 `op=suspect_offbook` 事件数 ÷ 成功写调用数（`status=ok` 且 `tool` 属于写工具集：智能体写工具 + 人审/管理写端点）；无写调用记 0.0 |

**按支撑内容版本归因（`by_prompt_version`）**：智能体写库时 `append_ledger` 会给条目
盖章 `prompt_role` / `prompt_version` / `prompt_source`，取的是**该项目当前生效的提示词版本**
（项目覆盖优先于角色默认，未知角色/读取失败时不盖章、不阻断写库）。`friction` 据此按
`(prompt_role, prompt_version)` 分组输出：

| 字段 | 口径 |
|---|---|
| `calls` / `ok` / `failed` / `denied` / `error_rate` | 与全局同口径，只是限定在该版本组内 |
| `runs` | 组内出现过的 `run_id` 数 |
| `entry_misuse` / `entry_misuse_rate` | **入口误用**：每个 run 的第一条调用失败即记 1（参数/用法没读懂，最典型的支撑内容缺口），除以该组 run 数 |
| `first_pass_rate` | **一次成功率**：首条调用即成功，且该 run 内无任何失败 |

无戳事件（人工 CLI 调用、历史事件）归 `prompt_version=null` 组，照样计数、不当作通过。
`counts.events_with_prompt_version` 给出带戳事件数，用来判断样本是否够看。改一版提示词前后
比这两行，就能看出「看不看得懂」有没有变好——**前提是考卷不动**，否则分数上涨分不清是
支撑内容改善还是题目变简单。

**绕行巡检只由管理员显式触发**：`python3 scripts/forge.py --project P friction --check-offbook`
或 `GET /api/friction?project=P&offbook=1`，默认**不扫描**任何项目文件；绝不在免鉴权的
`/api/health` 中执行。去噪与判定：

- 基线水位状态落数据根 `_offbook_state.json`（经 `paths.friction_state_file()`，目录由
  `SF_PROJECTS_DIR` 单点解析）；首次巡检只建基线，不报；
- 只 `stat` 项目业务数据文件 mtime，**不读取文件内容**；默认 grace 窗口 5 分钟
  （`--grace-seconds` / `grace_seconds=` 可调），新鲜变更先挂起；
- 排除 `_events` / `_benches` 等 `_`/`.` 前缀运行时目录、隐藏文件、原子写 tmp 文件
  与目录项（只读 `mkdir` 不误报）；
- 命中变更时，若窗口内存在对应合法写活动（成功写调用事件，或覆盖 CLI 写路径的
  台账条目）则不误报；人审/导入导出等非智能体写路径同样被排除；
- 确认无对应写调用时向按日事件归档追加一条 `op=suspect_offbook` 事件（含项目、
  文件相对路径、mtime），不记文件正文；
- 同一变更记账后更新快照，重复巡检不重复报。

```bash
# 四项指标（默认 30 天窗口）
python3 scripts/forge.py --project default friction
# 调整窗口 + 显式绕行巡检（建基线/检测变化，写 suspect_offbook 事件）
python3 scripts/forge.py --project default friction --days 14 --check-offbook
# HTTP 管理员通道
curl 'http://127.0.0.1:8765/api/friction?project=default&days=30&offbook=1'
```

## 金丝雀缺陷巡检（3c）

**人专属**巡检通道：CLI `python3 scripts/forge.py --project P canary`、HTTP
`POST /api/canary`（或 `GET /api/canary?project=P`）、MCP 工具 `sf_canary`（admin 组，
annotate=human）。智能体令牌一律 `403 HUMAN_ONLY`（即使手改注册表注入 admin 组）；
端点登记在 `AGENT_ADMIN_ENDPOINTS`，不进入免鉴权 `/health`。

隔离与落盘：巡检把目标项目复制到**一次性临时副本项目**（临时根经 `SF_PROJECTS_DIR`
单点解析，子进程跑完立即清理），所有缺陷注入只发生在副本内；绝不改动活库、默认项目、
台账、提案或未来标尺卷。结果写 `<项目>/bench/CANARY-RESULT.json`（`bench/` 已被
业务文件扫描排除），不污染业务数据。

| 金丝雀 | 缺陷 | 注入/判定口径 | 生效路径 |
|---|---|---|---|
| CANARY-01 | 判据恒真 | 注入两类判据写法：① 非法（`contains` 空串）→ `assertion.validate` 写入期拒收；② 合法但恒真（正则 `.*`）→ `assertion.is_vacuous` 对三组「字段在、值错」观测回放判定空转（整组 + 逐条检测，同组正常断言不会掩盖恒真条目）；另有阴性对照（正常判据不得被判空转） | `assertion.validate`+`assertion.is_vacuous`（`report` 运行期同样硬拒） |
| CANARY-02 | 画像锚点悬空 | `new_scenario` 引用不存在的画像 → `propose` 拒绝 `VALIDATION` | `propose` |
| CANARY-03 | 失败模式写成结果描述 | 提案校验新增规则：拒绝结论式/结果式表述（如「预期结果未达成/任务失败/体验不好」），要求描述可观察失败现象；`new_scenario` / `update_scenario` / `append_failure_mode` 共用 | `propose` |
| CANARY-04 | 判据引用不存在维度 | `rubric-v1#D9`：`propose` 在 human 模式不校验 rubric 维度（如实记未拦截）；由遗留 `report` 的 `_check_rubric_ref` 拒绝，且 assisted 策略以 `rubric_unresolved` defer | `report`+`assisted_policy`（不虚报 `propose`） |
| CANARY-05 | 相似度 ≥ 0.6 重复出题 | human 模式 `propose` 不去重（如实记未捕获）；assisted 策略阈值 0.6 返回 `deferred_reason=similar_to:…` | `assisted_policy` |

**捕获率与门禁口径**：`catch_rate = 捕获的可检项 ÷ 可检项（5 项）`，`raw_coverage`
与之相同（不再有登记在案的未检缺陷）；`known_gaps` 现为空。`gate.passed` 要求 5 项
全部捕获。判据的机检覆盖率见 `rubrics` 命令的 `machine_check` 字段
（`machine_checkable_pct` = 带合法且非恒真 `asserts` 的待机检维度 ÷ 待机检维度，
另列 `judged_dimensions` / `human_only_dimensions` 与各维度 `assertable` /
`validate_errors` / `vacuous`）。

```bash
python3 scripts/forge.py --project default canary
curl -X POST http://127.0.0.1:8765/api/canary -H 'Content-Type: application/json' \
  -d '{"project":"default"}'
```

## 标尺卷：冻结、运行与出分（4a / 4b）

标尺卷（`BENCH-xxx`）是**不可变评测基线**：4a 负责存储与冻结（`bench-freeze`），
4b 负责运行卷（`bench-run`）与出分（`bench-score`）。成员冻结后不随活库演进；
要改成员、判据或通过线，必须冻结新卷（如 `BENCH-002`），旧卷只读。

**存放位置**（全部经 `scripts/paths.py` 单点解析，随 `SF_PROJECTS_DIR` 隔离）：

| 内容 | 路径 | 说明 |
|---|---|---|
| 冻结清单 | `<数据根>/<活项目>/bench/BENCH-xxx.json` | 卷面元数据 + 成员清单 + `members_hash` |
| 评分台账 | `<数据根>/<活项目>/bench/BENCH-xxx.scores.jsonl` | `bench-score` 幂等追加写；冻结时建空文件 |
| 只读快照副本 | `<数据根>/_benches/BENCH-xxx-<base_project>/` | 冻结时活项目的完整可运行项目副本（含 `grid.json` / `personas/` / `rubrics/` / `suite-rules.json` / `scenarios/` 等） |

冻结清单字段：`bench_id`、`base_project`、`frozen_at`、`frozen_by`、`note`、
`rubric_ref`、`pass_line`、`members`（升序场景编号）、`members_hash`。
`members_hash = sha256:…`，确定性覆盖**成员卡内容**（快照 `scenarios/<成员>` 原文）、
**判据集文件**（快照 `rubrics/` 下全部文件）以及 `members`/`rubric_ref`/`pass_line`。

**权限与三端**：`bench-freeze` / `bench-run` / `bench-score` 的 CLI、HTTP
（`POST /api/bench-freeze`、`POST /api/bench-run`、`POST /api/bench-score`）与 MCP
（`sf_bench_freeze`、`sf_bench_run`、`sf_bench_score`）均属 admin 能力组，
annotate=human 并列入 `HUMAN_ONLY_TOOLS`；智能体令牌一律 `403 HUMAN_ONLY`。
三端一律传 **`--project <活项目>`**（`project`），由清单派生 `_benches/` 快照路径，
不需要也不应传 `_bench-*` 快照项目名。

**卷号只增不改**：缺省自动取下一号（`BENCH-001` → `BENCH-002`）；显式传已存在的
`--bench-id` 再次冻结返回 `409 CONFLICT`，清单与快照都绝不覆盖。

**只读保护**：`_benches/` 快照项目已被 `list_projects()`、`/health` 项目计数与绕行巡检
排除，不作为普通项目；即使直接以 `--project _benches/BENCH-xxx-<base>` 访问，统一入口
也拒绝 `propose` / `approve` / `update-*` / `delete-*` / `set-grid` / `build-suite` /
`bench-freeze` / `bench-run` / `bench-score` 等任何写操作（结构化 `CONFLICT`），只允许只读命令；
活库业务文件不受冻结影响（仅新增 `bench/` 下的清单与评分台账）。

### bench-run：生成一次性基准场景集

`python3 scripts/forge.py --project <活项目> bench-run --bench BENCH-001 --run-id RUN-1 [--repeat N]`
（HTTP body `{project, bench, run_id, repeat?}`；MCP `sf_bench_run`）。

- 校验清单存在且快照完整（含 `members_hash` 与快照成员卡/判据集一致），不一致返回结构化错误；
- `members` 取自冻结清单（按升序），生成 `build_mode=bench` 的一次性 suite
  （`SUITE-YYYYMMDD-NN`），**绕开** `build-suite` 未关闭等价卷 `CONFLICT` 与
  `custom-suite` 30 分钟确认限制（同卷可重复 bench-run）；
- 返回 `suite_id`、`snapshot_project`（`_benches/<bench_id>-<base_project>`）、
  `bench_ref`、`repeat`、`members` 等；
- 只新增活项目 `suites/` 下的 suite 记录（含 `bench_ref` / `bench_repeat` / `snapshot_project` 坐标），
  **不写台账、不改活库场景/画像/判据/网格，也不改动 `_benches/` 只读快照**。

### bench-score：从报告出分并追加评分台账

`python3 scripts/forge.py --project <活项目> bench-score --bench BENCH-001 --suite SUITE-xxx [--repeat N]`
（HTTP body `{project, bench, suite, repeat?, strategy_version?}`；MCP `sf_bench_score`）。

- 先重算快照 `members_hash`（成员卡 + 判据集文件）并与清单比对，不一致直接拒收
  （`CONFLICT`，`details.reason=members_hash_mismatch`，带 `expected/actual`），绝不带病出分；
- 读取该场景集对应报告（`RPT-DM-<suite_id>.json`）的 `bench_ref` / `strategy_version`
  坐标与 `scenario_evals`；`bench_ref` 必须与请求卷一致，且 `bench_ref` 非空而
  `strategy_version` 为空时拒绝（`VALIDATION`）；报告评分场景须覆盖清单 `members` 全集；
- 每出分一行追加到 `BENCH-xxx.scores.jsonl`，字段固定为：
  `run_at`（取报告 `evaluated_at`）、`bench_ref`、`strategy_version`（注意不是审批策略整数
  `policy_version`）、`agent_id`、`suite_id`、`repeat`、`mean_total`、`pass_rate`、
  `f1_count`、`by_dimension`，另带 `via` 审计来源；
- **口径写死（与报告/rubric 同源）**：
  - `mean_total = round(mean(scenario_evals[].total), 2)`（与报告 `avg_total` 同口径）；
  - `pass_rate = 通过场景数 ÷ scenario_evals 总数`（保留 4 位小数）；单场景通过 =
    `total ≥ 清单 pass_line` **且** `failure_levels` 不含判据集 `pass_rule.forbidden_levels`
    （默认 F1/F2；失败等级 F3/F4 不单独否决）；
  - `f1_count = failure_levels 含 F1 的场景数`；
  - `by_dimension = 各维度 scores 的均值`（保留 2 位小数），全部直接聚合自同一份 `scenario_evals`；
- **幂等**：唯一键 `(bench_ref, strategy_version, agent_id, suite_id, repeat)` 重复调用不追加新行
  （返回 `duplicate:true` / `appended:false`）；同策略两跑可用不同 `suite_id` 或不同 `repeat`
  形成两条独立行；
- **方差门**：同 `bench_ref + strategy_version` 至少两行时，计算任意两跑 `|mean_total 差|` 的最大值，
  `≤ 0.10` 记 `variance_gate.passed=true`（稳定可比较），超过则 `false`；不足两跑时
  `evaluated=false / passed=null`。`scores.jsonl` 永远是追加写，不改历史行；
- **本机 CLI 兜底**：报告已有 `agent_id` 时 `strategy_version` 只能取自令牌映射坐标，显式传
  `--strategy-version` 会被拒绝；仅当报告无 `agent_id`（本机管理员路径）且缺坐标时，允许管理员显式
  传 `--strategy-version` 兜底，该行 `via="cli"` 留痕。

```bash
# CLI（活项目 + 成员/场景集 + 判据与通过线）
python3 scripts/forge.py --project default bench-freeze \
  --bench-id BENCH-001 --members SC-001,SC-002 \
  --rubric-ref rubric-v1 --pass-line 4.0 --note "首版标尺" --by 我
# 也可用 --suite SUITE-x 取场景集成员；省略 --members 时冻结活库全部非淘汰场景
python3 scripts/forge.py --project default bench-run --bench BENCH-001 --run-id R1 --repeat 1
python3 scripts/forge.py --project default bench-score --bench BENCH-001 \
  --suite SUITE-20261226-01 --repeat 1
curl -X POST http://127.0.0.1:8765/api/bench-freeze -H 'Content-Type: application/json' \
  -d '{"project":"default","bench_id":"BENCH-001","members":["SC-001"],"pass_line":4.0}'
curl -X POST http://127.0.0.1:8765/api/bench-run -H 'Content-Type: application/json' \
  -d '{"project":"default","bench":"BENCH-001","run_id":"R1","repeat":1}'
curl -X POST http://127.0.0.1:8765/api/bench-score -H 'Content-Type: application/json' \
  -d '{"project":"default","bench":"BENCH-001","suite":"SUITE-20261226-01","repeat":1}'
```

## 角色与令牌（智能体能做什么）

权限由**令牌的 `scopes`** 决定（`{项目: [能力组]}`），角色是它的固定组合。智能体每个请求
都按目标项目校验，越权返回 `403 FORBIDDEN_SCOPE`，人专属操作返回 `403 HUMAN_ONLY`。

**能力组**（`TOOL_GROUPS`，权限的最小单位）：

| 组 | 覆盖 | 说明 |
|---|---|---|
| `read` | 场景/需求卡/场景集/台账/待审/报告/枚举/契约 | 全部只读工具 |
| `scenario_edit` | `sf_propose`、画像、网格 | 写提案进待审区，不直接改活库 |
| `suite` | 组卷、自定义组卷、关轮 | 冻结一次迭代的输入 |
| `demand` | 派生需求卡、需求卡状态流转 | 领取/交付 |
| `eval` | 评估报告回写 | 含 F1/F2 失败模式回流 |
| `admin` | 项目管理、智能体管理、删库类、判据集初始化、金丝雀巡检、标尺卷冻结/运行/出分 | **永不对智能体开放** |

**预设角色**（`ROLE_PRESETS`）：非 `custom` 角色的能力组固定，创建/更新时逐项目校验，
偏离即 `409 CONFLICT`（`details` 带 `role/expected/given`）。

| 角色 | 能力组 | 能做什么 | 不做什么 |
|---|---|---|---|
| `scene_manage` 场景管理智能体 | `read + scenario_edit + suite` | 提场景提案、初始化画像/任务轴、组卷、关轮 | 不直改活库、不评估、不领需求卡 |
| `demand_flow` 需求与开发智能体 | `read + demand` | 从场景集派生需求卡，按卡实现并领取/交付 | 不写场景库、不评估 |
| `eval` 评估智能体 | `read + eval` | 按 rubric 打分回写，产出失败证据 | 不改场景库、不改需求卡 |
| `custom` 自定义 | 手工勾选 | 需要跨角色组合时的唯一合法出口 | 失去角色约束与漂移告警 |

**凭据形态**：

| 形态 | 身份 | 权限 |
|---|---|---|
| 无令牌、本机回环 | 管理员通道 | 全量工具；仅调试，勿用于正式接入 |
| `X-SF-Token` 或 12h 会话 Cookie | 控制台管理员 | 全量，含人专属操作 |
| `Bearer sfk_…` / `X-SF-Agent-Token` | 智能体 | 按 `scopes` 收敛，人专属一律 403 |
| `?stateless=1` 无令牌 | 本机匿名会话 | 仅本机可连；免握手，权限同管理员通道 |

**几个容易踩的点**：

- 令牌明文**只在创建时返回一次**；丢了只能轮换（`agents-rotate`），旧令牌立即失效；
- 角色改了但能力组没跟着改 → 409；历史上已经偏离的数据不会报错，而是 `effective_role=custom` +
  `role_drift=true`，控制台列表标「权限已偏离预设」，修法是调回预设组或正式转 `custom`；
- 旧角色名 `dev` 仍可传入，经 `ROLE_ALIASES` 归一化为 `demand_flow`，存量注册表无需迁移；
- 事件日志记 `role` 与 `via`（`mcp` / `mcp-http` / `http` / `cli`），审计不必回注册表反查；
- 推荐配置是**一个角色一个令牌**：场景管理、需求与开发、评估各一；想一个令牌全链就用 `custom`
  勾 `read + scenario_edit + suite + demand + eval`，代价是失去角色契约与偏离告警。
- **接入包按角色预设还是按令牌生成**：`GET /api/agent-kit?role=…` 是首次开通的默认口径；
  `custom` 或已偏离预设的令牌必须用 `?agent_id=…`，否则拿到的是「0 工具 / 未授权」的错包。
  控制台接入配置页的下拉「按具体智能体生成」就是这个参数。

## forge.py 子命令

| 命令 | 作用 | 触发方 |
|---|---|---|
| `projects` | 列出所有项目 | 所有角色 |
| `new-project --name X` | 新建项目骨架（空 grid + 默认组卷规则） | 入库前准备 |
| `rename-project --old A --new B` | 重命名项目（default 不可改名） | 维护者 |
| `delete-project --name X --confirm X` | 删除项目（不可恢复，default 不可删，未关闭场景集拒删） | 维护者 |
| `propose --json '{...}'` | 新建提案（七字段校验，缺字段拒收） | 场景管理智能体 |
| `pending [--status S --op O --q K]` | 列出提案（待审/已通过/已驳回/自动生效，支持筛选与分页） | 人 / Web |
| `list [--status S --persona P --q K]` | 按状态/画像/关键字过滤活库（并置画像名/任务轴名，支持分页） | 只读 |
| `suites [--status built/consumed/closed]` | 场景集列表（按 suite_id 倒序分页） | 只读 |
| `demands` / `reports` | 需求卡（内嵌报告摘要）/ 评估报告清单（支持分页，带 `bench_ref` / `strategy_version` 坐标） | 人 / Web |
| `personas` / `grid` | 画像清单 / 网格原文 | 只读 |
| `scenario-detail --scenario SC-x` | 场景详情（卡+画像+判据+台账+场景集） | 只读 |
| `suite-detail --suite SUITE-x` | 场景集详情 | 只读 |
| `ledger [--op O --q K --event E]` | 台账窗口（默认最近 200 条，带 event_id，支持筛选与事件定位） | 只读 |
| `contract [--out 路径]` / `enums` | 导出契约 / 枚举字典 | 接入前自省 |
| `build-suite [--client-ref K]` | 按规则组卷（失败优先→画像保底→轴配比） | 场景管理智能体 |
| `derive --suite SUITE-x` | 从场景集派生需求卡（已派生则返回既有） | 需求与开发智能体 |
| `demand-status --demand DM-x --actor A` | 需求卡流转（derived→claimed→delivered→evaluated） | 开发/评估智能体 |
| `report --demand DM-x --evidence '{...}'` | 卷级评估回写（卡内场景须全量对齐；带 `observed` 时按判据断言机检，人总分过线而机器判不过记 `machine_divergence`） | 评估智能体 |
| `report --scenario SC-x --evidence '{...}'` | 挂评估证据（遗留路径，仅挂台账），F1/F2 自动产回写提案 | 评估智能体 |
| `close-suite --suite SUITE-x [--note ...]` | 关轮：回写成员评估结论 | 场景管理智能体 |
| `check [--strict]` | 一致性巡检（孤儿引用/网格不一致/悬空场景集）+ 标尺卷成绩覆盖、提示词覆盖指纹审计；`--strict` 把 warnings 升格为 problems 并以非零退出 | 只读 |
| `approve --pr PR-xxxx` | 人批准，提案提交入活库并记台账 | **人（经 Web）** |
| `reject --pr PR-xxxx --reason ...` | 人驳回，理由记台账 | **人（经 Web）** |
| `approval-policy` | 读项目审批策略：模式/版本/自动 op/用量 | 人 / 智能体 |
| `set-approval-policy --json '{...}'` | **人专属**：项目级授权 human ⇄ assisted，升版本记台账 | **人（经 Web / 本机）** |
| `stats` | 覆盖率/状态分布/待审数/场景集/自动生效治理指标 | 所有角色 |
| `friction [--days 30] [--check-offbook] [--grace-seconds 300]` | 四项摩擦指标聚合；绕行巡检仅显式 `--check-offbook` 时执行 | 管理员 / 本机 CLI |
| `init-rubric --version rubric-vN [--from rubric-vM]` | **人专属**：受审计初始化/复制判据集（`--version` 必填且重名 CONFLICT；`--from` 缺省 rubric-v1，原样复制结构仅改 version，来源文件只读不改；追加台账审计） | **人（经 Web / 本机）** |
| `rubric-retarget --from rubric-vM --to rubric-vN [--confirm]` | **人专属**：判据集升版后批量把场景卡 `acceptance_ref` 的版本前缀换到新版（维度号不变，其余字段一字不动）；缺 `--confirm` 只打印将改动的清单；每张卡生成 update_scenario 提案并立即以人的名义批准，与 `approve` 共用 `apply_proposal` 与台账，不新开写库通道 | **人（经本机 CLI）** |
| `canary` | **人专属**：金丝雀缺陷巡检（临时副本项目注入五类缺陷，结果写 `<项目>/bench/CANARY-RESULT.json`，不改活库） | **人（经 Web / 本机）** |
| `bench-freeze` | **人专属**：冻结标尺卷（只读快照 `_benches/BENCH-xxx-<base>/` + `<项目>/bench/BENCH-xxx.json/.scores.jsonl`；卷号只增不改，重复冻结 CONFLICT） | **人（经 Web / 本机）** |
| `bench-run --bench BENCH-x --run-id R [--repeat N]` | **人专属**：按标尺卷生成一次性基准 suite（成员取自清单；不改活库业务与只读快照） | **人（经 Web / 本机）** |
| `bench-trend --bench BENCH-x [--window 3] [--eps 0.10]` | **管理员/本机 CLI（只读）**：跨策略版本趋势——收敛判定（最近 window 版 mean_total 极差 ≤ eps 且窗口内无 F1）、四类唤醒事件（缺陷跨版本复发 / 分数回退 / 重跑不稳 / 报告缺失）+ 两类抓住率事件（catch_miss / catch_unmeasured，阻断型）、训练·守护建议 | 管理员 / 本机 CLI |
| `bench-list` | 标尺卷清单（只读）：逐卷给出卷面元数据、成绩行数与策略版本数、最近一行（均分/通过率/F1 数）、抓住率状态（unmeasured/pass/blocking）、探针是否存在、闸门决定；`role` 区分主卷（最新判据版本，要求有成绩）与存档卷（旧判据留档，0 行不算告警）；`summary` 给 with_scores/primary/archive/primary_empty/score_rows/catch_measured | 只读（控制台 / 智能体） |
| `canary-result` | 金丝雀巡检**结果**（只读）：读 `bench/CANARY-RESULT.json`，`exists=false` 表示尚未巡检；执行本身仍为人专属 `canary` | 只读 |
| `bench-catch --bench BENCH-x --suite SUITE-x [--probes P]` | 考卷抓住率判定：按 `bench/BENCH-x.probes.json` 探针清单看注入缺陷是否被对应卡判失败，追加 `BENCH-x.catch.jsonl`；无清单 `status=not_applicable`（未注入 ≠ 100%），未达标/未测在 `bench-trend` 里记为阻断型事件。手册见 `docs/bench-probes.md` | 管理员 / 评估类智能体 |
| `bench-score --bench BENCH-x --suite SUITE-x [--repeat N] [--strategy-version S]` | **人专属**：校验 `members_hash` 后从对应报告出分并幂等追加 `scores.jsonl`；同策略两跑计算方差门（差 ≤ 0.10） | **人（经 Web / 本机）** |

### 场景卡阈值（题面参数，不是判据）

场景卡可选 `thresholds: {"max_steps": 12, "max_elapsed_s": 600}`（键白名单、非负数值，
`propose` 校验）。它只表达“这道题允许多久/多少步”，**不表达判分标准**——判分标准仍只在
判据集里，D2 的断言用 `limit_path: expect.max_steps` 取它。`report` 机检前把阈值深拷贝
投影到 `observed.expect.*`，原始 `observed` 一字不改。

这样做是为了守住边界：场景卡（出题）与判据集（判分）不能同源，否则就是白皮书 7.1 的
「考卷与判分同源趋同」。所以场景卡只带参数，判据与判分人都不在卡里。

**判分输入随卷冻结**：`derive` 把成员的 `acceptance_ref` 与 `thresholds` 写进需求卡的
场景快照，`report` 机检只读这份冻结值，不再回读活库——卷派生之后改活库卡的阈值或判据引用，
不会改变这一卷的判分口径。标尺卷生成的场景集（`build_mode=bench`）成员卡直接取
`_benches/` 只读快照。老需求卡没有冻结阈值时回落到活库卡（兼容）。

### 判据可执行与观测约定

判据集（`rubrics/rubric-vX.json`）初始化/改版走人专属 `init-rubric --version rubric-vN [--from rubric-v1]`
（`--version` 必填且不得与已有判据集重名，重名返回 CONFLICT；`--from` 缺省 `rubric-v1`，
原样复制来源的 dimensions/pass_rule/failure_levels/demote_rule/description 仅改 `version`，
来源文件一字节不改，写入追加台账审计；对 `_benches/` 只读快照写入统一拒绝）。
升版后**必须迁引用**：场景卡仍指旧版，新断言不会生效。`rubric-retarget --from rubric-vM
--to rubric-vN --confirm` 只换 `旧#Dn → 新#Dn`（先跑无 `--confirm` 看清单），
迁完再 `bench-freeze` 冻新卷——旧卷快照仍留旧判据集，历史可复现。
判据集的维度可声明 `asserts`——一组零依赖原子断言，
组内 AND，字段缺失即不通过：

| kind | 参数 | 语义 |
|---|---|---|
| `field_equals` | `path` / `value` | 取值严格相等 |
| `contains` | `path` / `value` | 子串包含（`value` 空串一律拒收，那是恒真） |
| `regex` | `path` / `pattern` | 正则部分匹配（`re.search`）；整串匹配须自带 `^...$` 锚点 |
| `exit_code` | `command` / `expect`（默认 0） | 跑命令取退出码 |
| `field_lte` | `path` / `value` 或 `limit_path` | 数值 ≤ 阈值（如 `steps ≤ expect.max_steps`） |
| `field_gte` | `path` / `value` 或 `limit_path` | 数值 ≥ 阈值（如 `elapsed_s ≥ 0`） |

数值断言的阈值二选一：写死 `value`，或 `limit_path` 从同一份观测取
（`value` 与 `limit_path` 同时给、`path` 与 `limit_path` 相同，一律拒收）；
值或阈值不是数字（bool/字符串/null/缺失）即不通过。

`path` 支持 `a.b[0].c`。评估时在 `evidence.scenario_evals[].observed` 里给同样是
JSON 的观测（约定字段见判据集的 `observation_contract`，如 `result.text` 产出文本、
`result.status` 终态、`steps` 步数、`elapsed_s` 耗时），`report` 便按场景 `acceptance_ref` 指向的维度
跑断言，写进报告的三个字段（契约中 `report` / `reports` / `rubrics` 端点的 `fields`
给出类型与缺失语义）：

| 字段 | 类型 | 说明与缺失语义 |
|---|---|---|
| `scenario_evals[].observed` | object（可选） | 断言据此取值，字段缺失即不通过；未提供/非对象记 `no_observation`、`ok=null`，列入 `unobserved` 不算通过；归档报告剥离 `observed`，仅保留在台账 `evidence_ref` |
| `asserts` | array（可选） | 维度的可执行断言（组内 AND）；缺失或空=该维度不机检；非法或恒真（`is_vacuous` 整组+逐条）在 `report` 运行期结构化 `VALIDATION` 拒收 |
| `human_only` | boolean（可选） | `true`=有意人工判读，单列 `human_only_dimensions`、不进机检分母；缺失/false 视为待机检维度 |
| `human_only_reason` | string（可选） | 人工判读理由；缺失时覆盖率回落为「声明为人工判读」 |
| `observation_contract` | object（可选） | 判据集自带观测契约（字段/类型/必填条件/缺失语义），约定评估方如何产出 `observed`；缺失表示未声明正式契约，`report` 不强制校验其结构 |
| `machine_checks` | object | 逐场景 `{rubric_ref, status: checked\|no_observation, ok, failed[]}`；仅带 `asserts` 引用的场景有键，缺键不是通过，`no_observation` 时 `ok=null` |
| `machine_coverage` | object | `dims_with_asserts / dims_checked / pct / unobserved[]`；无待检断言时 `pct=null` |
| `machine_invariants` | object | 基线不变量的逐场景结果 `{rubric_ref: '<ver>#invariants', status, ok, failed[]}`；判据集顶层 `invariants` 对每个给了 `observed` 的场景都跑，与引用哪一维无关；未声明则不出现 |
| `machine_invariant_summary` | object | 基线不变量汇总 `applicable / checked / failed / pct / unobserved[]`；未声明时不出现 |
| `machine_divergence` | array | 机器判不通过、但人给总分已过 `pass_rule.min_total` 的条目（空数组=无分歧），元素带 `scope: dimension\|invariant`；旧报告缺失该字段属兼容情形 |

**没给观测就记 `no_observation`，绝不当通过**——这是覆盖率缺口的诚实记账。
`machine_divergence` 是「考卷比人严」或「人放水」的客观线索，单列而不并进均分。

**基线不变量（`invariants`）**：判据集顶层可声明一组断言，每份报告对每个给了 `observed`
的场景都跑，**与场景引用哪个维度无关**。理由是维度断言只查被引用的那一维：引用 D3 的卡
原先只验“能否自救”，`status=blocked`、文本只有占位也能机检通过。基线不通过而人总分过线，
同样进 `machine_divergence`（`scope=invariant`）。写法非法或恒真同样让 `report` 失败。

判据集带了非法或恒真断言时 `report` 直接 `VALIDATION` 失败（判据坏了/空转不许出分，
不静默放行）；`rubrics` 命令的 `machine_check` 字段给出各判据集的机检覆盖率与尚未机检的
维度清单，即场景维护人的补写工单。分母只算“待机检维度”：维度写 `"human_only": true`
（可附 `human_only_reason`）即声明有意人工判读，单列在 `human_only_dimensions` 里、
不进分母——避免“故意不机检”被读成“漏做机检”。

所有命令带 `--project <名>`（缺省 default）。活库写入只有两个入口：人批准
（approve / reject 人专属），或项目授权后的策略自动生效（auto:policy-vN）——
两者共用 `apply_proposal()`，校验与记账不分叉。

### 场景与项目的增删改

- **场景增**：propose（new_scenario）→ 人批准；
- **场景改**：propose（update_scenario，允许改 task / expected_outcome /
  failure_modes / acceptance_ref / persona_anchor / task_axis，id 不可改）
  → 人批准，画像/轴变更时自动重挂网格；
- **场景删**：propose（delete_scenario）→ 人批准后物理删文件 + 网格除名，
  完整卡快照存台账，**id 永不复用**；被未关闭场景集引用的场景拒删
  （软淘汰用 deprecate，不合并不物理删）；
- **项目增删改**：new-project / rename-project / delete-project
  （--confirm 二次确认；default 不可删改名；存在未关闭场景集拒删）；
  项目级事件登记在 `projects/_projects.jsonl`，项目删了也留痕。

## 场景卡七字段

`id`（SC-NNN 永不复用）/ `persona_anchor`（P-xxx 画像锚点）/ `task`
（只写目标与约束，**不出现功能名**）/ `expected_outcome`（用户视角可判定的
"成功了"）/ `failure_modes`（预判卡点，可随证据追加）/ `acceptance_ref`
（rubric-vX#维度，判据集独立版本化）/ `status`（candidate / active /
covered / deprecated）。缺任一字段，propose 直接拒收。

评估口径见设计文档第 6 节：五维评分（D1 可完成性 30% / D2 效率 20% /
D3 容错 20% / D4 结果可信 20% / D5 心智负担 10%），总分 ≥ 4.0 且无
F1/F2 计通过；失败分级 F1 阻断 / F2 显著受损 / F3 体验瑕疵 / F4 潜在风险。

## 多项目与项目包

每个循环作用对象一个项目：`projects/<项目名>/` 一套完整数据。新建项目先
`new-project --name X`（得到空骨架），再补 `grid.json` 画像轴/任务轴取值与
`personas/` 画像库，之后才能接收场景提案（persona_anchor 校验以画像库为准）。

项目可以打包成单文件 `.sfproj.json` 迁移、备份或作为示例分发。包内只含文本
数据（`.json/.jsonl/.md`），带逐文件 sha256；导入先写暂存目录再整体改名，
同名项目直接 409 `CONFLICT`，不覆盖已有数据。

```bash
# 导出（content：网格/规则/审批策略/画像/场景/评分表/场景集；full 另含需求卡/报告/台账）
python3 scripts/forge.py --project default export-project --out examples/default.sfproj.json
python3 scripts/forge.py --project default export-project --scope full --out /tmp/default-full.sfproj.json

# 导入（--file 或 stdin；名字必填，不能与现有项目重名）
python3 scripts/forge.py import-project --name demo --file examples/default.sfproj.json
```

三端同源：`GET /api/projects/export?project=X&scope=content`、
`POST /api/projects/import`（body `{name, bundle}`）；MCP 工具
`sf_export_project` / `sf_import_project`（admin 组，智能体不可用）。控制台在
「项目设置」弹窗底部提供「导出当前项目」与「导入项目…」。

## 恢复与排障

- **代码坏态恢复**：`git checkout -- scripts/ web/` 即可；数据在 `projects/`
  下不受影响。
- **数据单条修复**：正常路径是「提案→人批准」；台账是追加式 JSONL，任何
  半截行会被读取时跳过并在 stderr 警告，不影响其余行。
- **服务起不来**：默认端口 8765，被占用时 `--port` 换端口；服务只是转接壳，
  停掉不影响 forge.py 直接使用。
- **冒烟全链验证**：`python3 scripts/smoke.py`，在一次性临时数据根
  `.temp/smoke-<pid>/` 的 `smoke-tmp` 项目上跑通全链，跑完整目录删除，仓库
  `projects/` 不落任何东西（想指到别处：`SF_PROJECTS_DIR=... python3 scripts/smoke.py`）。

## 版本

当前代码版本 **0.26.0**（契约 0.26.0 / CONTRACT_VERSION 1.0），完整历史见 [CHANGELOG.md](CHANGELOG.md)。

- v0.26.0：`report` 运行期拦截恒真断言（`is_vacuous` 整组+逐条，非法/恒真结构化 `VALIDATION` 拒收）；README/契约/MCP 统一 `regex` 为 `re.search`（整串匹配须自带 `^...$` 锚点）；`report`/`reports`/`rubrics` 端点 `fields` 补全 `observed`/`asserts`/`human_only`/`human_only_reason`/`observation_contract`/`machine_checks`/`machine_coverage`/`machine_divergence` 的类型与缺失语义（不扩写 `contract.notes`）
- v0.25.0：受审计判据集初始化 `init-rubric --version rubric-vN [--from rubric-vM]`（CLI / `POST /api/init-rubric` / MCP `sf_init_rubric`，admin 组 + HUMAN_ONLY，403 人专属）；`--version` 必填且重名 CONFLICT，复制来源全结构仅改 version、来源字节不变，写入追加台账审计；`_benches/` 只读快照拒绝写入
- v0.24.1：机检覆盖率区分「漏做」与「有意不机检」（`human_only` 声明与 `human_only_dimensions`，分母只算待机检维度）

> AI生成
