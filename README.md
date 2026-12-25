# scenario-forge

Scenario Forge（场景锻造炉）：无人需求自驱开发循环中的「需求源」子系统。
场景不是静态存储，而是被锻造、回炉、淘汰的活库——向需求与开发智能体持续供给
「可派生、可证伪、可淘汰」的场景条目，驱动「出题 → 开发 → 评估 → 修订」循环。

设计文档：《Scenario Forge 场景库系统设计 v0.6》。

## 快速开始

```bash
# 1. 看库况（项目、覆盖率、待审数、场景集状态）
python3 scripts/forge.py --project default stats

# 2. 起 Web 控制台（只读浏览 + 审核批准/驳回）
python3 scripts/server.py            # http://127.0.0.1:8765/

# 3. 一键冒烟（临时项目上跑通 提案→批准→组卷→派生 全链，跑完即清理）
python3 scripts/smoke.py

# 4. 全量单元测试（forge 67 + server 27 + agents 14 + mcp_http 20 + mcp 14 + contract 12 + policy 10 = 164）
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
| 端到端链路 | scripts/smoke.py | 业务全链 + 防护断言（66 项），验证「能跑通」 |
| CLI 核心 | tests/test_forge.py | 项目生命周期、画像/网格初始化、提案七字段校验、全部 op、组卷规则、需求卡状态机、评估回写、stats/check、结构化错误码、幂等/分页、错误分支 |
| HTTP 转接 | tests/test_server.py | 全部 GET/POST 端点、契约/健康/自省端点、错误码与状态码对齐、审批/提案/组卷/派生/关轮经 API 全链、台账分页 |
| MCP 协议 | tests/test_mcp.py | 握手/ping、40 工具 schema 与注解、structuredContent/isError、只读+写链路、必填/白名单/整型校验、协议错误码 |
| 智能体接入 | tests/test_agents.py | 令牌签发/落盘无明文、HUMAN_ONLY 硬拦（含手改注册表）、scope 矩阵、过期/停用/轮换、--token 会话配对、事件日志与轮转、提示词版本、MCP 映射快照 |
| MCP 远程接入 | tests/test_mcp_http.py | POST /mcp 握手与协议协商、Mcp-Session-Id 会话（缺/未知/结束/无状态）、scope 过滤与人专属剔除、越权与令牌错误、GET/DELETE 边界、审计 via=mcp-http |
| 契约一致性 | tests/test_contract.py | 契约端点 ↔ server 路由、能力矩阵 ↔ MCP 工具（元工具单独对账）、落盘 api-schema.json 与代码同源（防漂移） |
| 审批策略 | tests/test_policy.py | 默认人审、策略校验（不可自动 op / 未知 op / mode 非法）、assisted 自动生效与台账、相似度与配额 defer、kill switch、人批准仍可用 |
| 接入面验收 | scripts/acceptance.py | 以外部智能体身份经 MCP 只读走一遍（契约/读能力/错误码/分页），支持指定真实项目，25 项 |

统一入口 `python3 tests/run_tests.py`（164 用例），结束自动清理测试项目。测试用例同时是行为契约文档：所有防护规则（id 永不复用、删除防护、状态机单向、参数白名单、人专属硬拦）都有对应断言。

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
| `sf_contract(section="all")` | 旧全量（含 58 个端点明细） | 约 41–49 KB | 兼容与导出，不建议智能体默认读 |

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

**人专属硬拦**：approve / reject / delete-project / delete-persona / delete-demand
任何令牌均不可调用（403 HUMAN_ONLY）；admin 能力组永不对智能体开放。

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

17 个智能体接入端点经 `/openapi.json` 暴露；MCP 两种传输的端点与协议版本见 `x-sf-mcp-http`。

40 个工具（`sf_` 前缀，37 业务 + 3 元工具），协议为 stdio JSON-RPC（零依赖手写）
与 Streamable HTTP（同一工具表，`POST /mcp`），
另实现 MCP 标准 `prompts/list` / `prompts/get`（拉取角色提示词）。返回结构：
`result.content[0].text`（JSON 字符串，兼容旧客户端）+ `result.structuredContent`（解析后结构）
+ `result.isError`（失败时为 true，错误码与 HTTP 一致原样透传）。

| 分组 | 工具 |
|---|---|
| 自省（接入第一步） | sf_contract（默认核心语义+目录；`section`/`endpoint` 按需切片）/ sf_enums（枚举+状态机） |
| 只读（read 组，17） | sf_projects / sf_stats / sf_check / sf_list_scenarios / sf_scenario_detail / sf_demand_detail / sf_personas / sf_grid / sf_suite_detail / sf_suites（含 status）/ sf_ledger / sf_pending（含 status）/ sf_demands / sf_reports / sf_rubrics … |
| 初始化写入（scenario_edit 组） | sf_add_persona / sf_update_persona / sf_set_grid / sf_init_rubric / sf_propose |
| 组卷关卷（suite 组） | sf_build_suite / sf_custom_suite / sf_close_suite |
| 需求卡流转（demand 组） | sf_derive / sf_demand_status |
| 评估回写（eval 组） | sf_report |
| 人专属（403 HUMAN_ONLY，仅本机/控制台） | sf_approve / sf_reject / sf_delete_demand / sf_delete_persona / sf_delete_project |
| 智能体元工具（任何有效令牌） | sf_whoami（身份与权限自检）/ sf_get_prompt（拉提示词）/ sf_heartbeat（运行心跳） |

权限执行在服务端（不在工具层）：HTTP 网关模式下按令牌的「项目 × 能力组」scope
放行/拒绝（403 带允许列表）；台账与执行者上下文（actor_id/actor_name/run_id/via）
由服务端注入，智能体不可自报。

## 目录结构

数据根（下面这些文件与项目目录所在处）缺省是仓库内 `projects/`，可用环境变量
`SF_PROJECTS_DIR` 指到别处；`scripts/paths.py` 是解析单点，`forge.py / server.py /
agents.py / prompts.py` 都经它取路径，不在别处硬编码目录。测试与冒烟默认落在
一次性临时根（`.temp/`），跑完即删，不往仓库数据写任何登记。

版本库里只保留代码、文档与**项目内容**（`projects/<项目>/` 的网格、画像、场景、
场景集、需求卡、提案、台账）；数据根下的运行时产物（上面标注「不入库」的五个
文件）随使用生成、含令牌 hash 与调用日志，已在 `.gitignore` 忽略。

```
scenario-forge/
  projects/                # 数据根（多项目容器，每项目数据完全隔离）
    _agents.json           # 智能体注册表（全局；token 只存 sha256）——运行时产物，不入库
    _agent_events.jsonl    # 智能体调用日志（含被拒；2MB 轮转）——运行时产物，不入库
    _agent_prompts.json    # 角色提示词（项目覆盖 + 版本历史）——运行时产物，不入库
    _runs.json             # 运行轨迹（run_id 心跳，保留 200 条）——运行时产物，不入库
    _projects.jsonl        # 项目事件登记（删项目仍留痕）——运行时产物，不入库
    default/               # 默认项目 = scenario-forge 仓库自身（自举）
      grid.json            # 坐标网格：画像轴 × 任务轴，cells 记录每格场景
      suite-rules.json     # 组卷规则（配比/覆盖/失败优先/规模上限），改版须记版本
      approval-policy.json # 审批策略（human/assisted + 自动生效 op 的硬条件与配额）
      personas/            # 画像库 P-xxx.md：带负面属性，只供取锚点
      scenarios/           # 场景卡 SC-xxx.json：七字段，缺字段拒收
      suites/              # 场景集 SUITE-YYYYMMDD-NN：一次迭代的冻结输入
      tasks/               # 需求卡 DM-*.json：需求与开发智能体的产物
      pending/             # 待审提案 PR-xxxx.json：智能体写，人批准/驳回
      ledger.jsonl         # 台账：审计事实源（追加写，不改历史；含 actor 执行者字段）
  scripts/
    forge.py               # 确定性操作脚本——提案提交与活库写入唯一入口
    contract.py            # 接入契约单点：端点/枚举/错误码/状态机/能力矩阵/能力组/角色预设
    policy.py              # 项目审批策略与自动生效判定（硬条件/相似度去重/配额/治理指标）
    paths.py               # 数据根解析单点：SF_PROJECTS_DIR 或缺省仓库内 projects/
    agents.py              # 智能体注册表与令牌管理（签发/轮换/停用/统计）
    prompts.py             # 角色提示词模板（内置默认 + 项目覆盖 + 版本历史）
    server.py              # 本地薄服务：托管控制台 + JSON API + 鉴权中间件/事件日志/运行监控
    mcp-server.py          # MCP stdio 服务（40 工具；HTTP 网关或本机 CLI 双模式）
    mcp_http.py            # MCP Streamable HTTP 传输（POST /mcp，远程接入；工具表复用 mcp-server.py）
    smoke.py               # 一键端到端冒烟
    acceptance.py          # 智能体接入面验收（经 MCP 只读自检）
  tests/                   # 164 用例：forge / server / agents / mcp_http / mcp / contract / policy
    _env.py                # 测试数据根隔离（SF_PROJECTS_DIR → .temp/test-projects/<suite>-<pid>）
  docs/
    api-schema.json        # 导出的机器可读契约（forge.py contract --out 生成）
  web/
    console.html           # Web 控制台外壳（静态结构与挂载点，原生 ES 模块入口）
    styles/                # 样式分层：tokens 设计令牌 / base 布局 / components 组件 / views 视图
    js/
      main.js              # 入口：项目切换、面板路由（含二级子页 hash）、全局动作装配
      core/                # 基础设施：api（含 401 配对）/ dom / modal / toast / router / actions / meta / draft / pagination / labels
      views/               # 8 个面板视图：overview / grid / scenarios / pending / suites / demands / ledger / agents（四子页）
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

## 角色与令牌（智能体能做什么）

权限由**令牌的 `scopes`** 决定（`{项目: [能力组]}`），角色是它的固定组合。智能体每个请求
都按目标项目校验，越权返回 `403 FORBIDDEN_SCOPE`，人专属操作返回 `403 HUMAN_ONLY`。

**能力组**（`TOOL_GROUPS`，权限的最小单位）：

| 组 | 覆盖 | 说明 |
|---|---|---|
| `read` | 场景/需求卡/场景集/台账/待审/报告/枚举/契约 | 全部只读工具 |
| `scenario_edit` | `sf_propose`、画像、网格、判据初始化 | 写提案进待审区，不直接改活库 |
| `suite` | 组卷、自定义组卷、关轮 | 冻结一次迭代的输入 |
| `demand` | 派生需求卡、需求卡状态流转 | 领取/交付 |
| `eval` | 评估报告回写 | 含 F1/F2 失败模式回流 |
| `admin` | 项目管理、智能体管理、删库类 | **永不对智能体开放** |

**预设角色**（`ROLE_PRESETS`）：非 `custom` 角色的能力组固定，创建/更新时逐项目校验，
偏离即 `409 CONFLICT`（`details` 带 `role/expected/given`）。

| 角色 | 能力组 | 能做什么 | 不做什么 |
|---|---|---|---|
| `scene_manage` 场景管理智能体 | `read + scenario_edit + suite` | 提场景提案、初始化画像/任务轴/判据、组卷、关轮 | 不直改活库、不评估、不领需求卡 |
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
| `demands` / `reports` | 需求卡（内嵌报告摘要）/ 评估报告清单（支持分页） | 人 / Web |
| `personas` / `grid` | 画像清单 / 网格原文 | 只读 |
| `scenario-detail --scenario SC-x` | 场景详情（卡+画像+判据+台账+场景集） | 只读 |
| `suite-detail --suite SUITE-x` | 场景集详情 | 只读 |
| `ledger [--op O --q K --event E]` | 台账窗口（默认最近 200 条，带 event_id，支持筛选与事件定位） | 只读 |
| `contract [--out 路径]` / `enums` | 导出契约 / 枚举字典 | 接入前自省 |
| `build-suite [--client-ref K]` | 按规则组卷（失败优先→画像保底→轴配比） | 场景管理智能体 |
| `derive --suite SUITE-x` | 从场景集派生需求卡（已派生则返回既有） | 需求与开发智能体 |
| `demand-status --demand DM-x --actor A` | 需求卡流转（derived→claimed→delivered→evaluated） | 开发/评估智能体 |
| `report --scenario SC-x --evidence '{...}'` | 挂评估证据，F1/F2 自动产回写提案 | 评估智能体 |
| `close-suite --suite SUITE-x [--note ...]` | 关轮：回写成员评估结论 | 场景管理智能体 |
| `check` | 一致性巡检（孤儿引用/网格不一致/悬空场景集） | 只读 |
| `approve --pr PR-xxxx` | 人批准，提案提交入活库并记台账 | **人（经 Web）** |
| `reject --pr PR-xxxx --reason ...` | 人驳回，理由记台账 | **人（经 Web）** |
| `approval-policy` | 读项目审批策略：模式/版本/自动 op/用量 | 人 / 智能体 |
| `set-approval-policy --json '{...}'` | **人专属**：项目级授权 human ⇄ assisted，升版本记台账 | **人（经 Web / 本机）** |
| `stats` | 覆盖率/状态分布/待审数/场景集/自动生效治理指标 | 所有角色 |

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

## 多项目

每个循环作用对象一个项目：`projects/<项目名>/` 一套完整数据。新建项目先
`new-project --name X`（得到空骨架），再补 `grid.json` 画像轴/任务轴取值与
`personas/` 画像库，之后才能接收场景提案（persona_anchor 校验以画像库为准）。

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

- v0.1（8dd4dc1）：MVP——forge.py 全子命令 + 薄服务 + 控制台
- v0.2（f143129）：多项目支持
- v0.3（68025d8）：default 项目建库（15 场景 100% 覆盖），修复组卷画像保底被 cap 截断
- v0.7：智能体接入友好性整改——契约单点（contract.py + OpenAPI + docs/api-schema.json）、
  三端能力对齐（HTTP 补 check/demand-status/close-suite；MCP 补 6 读/管理 + 2 自省）、
  结构化错误码、幂等键、分页、写响应回传台账事件 id、健康/能力自省端点、token/CORS 边界
- v0.9：前端 ES 模块化拆分（core/views/features）；静态资源由服务托管；自选场景清单人工特卷（custom-suite 三端联动）
- v0.10.0：智能体接入与运行监控——控制台新增「智能体」页签（权限与令牌/接入包/提示词/运行监控四子页）；
  统一鉴权中间件（管理员头/会话 Cookie/智能体令牌 sfk_…，项目×能力组 scope，人专属硬拦 403 HUMAN_ONLY）；
  MCP HTTP 网关化（SF_AGENT_TOKEN，38 工具 + prompts/* 标准）；台账/提案/报告/流转注入执行者上下文（SF_ACTOR_JSON）；
  调用日志与运行轨迹（events.jsonl / runs.json）；角色提示词版本化（内置默认 + 项目覆盖 + 历史十版）
- v0.11.0：MCP 远程接入——新增 Streamable HTTP 传输（`POST /mcp`，协议 2025-06-18/2025-03-26/2024-11-05，
  Mcp-Session-Id 会话与 `?stateless=1` 无状态模式，DELETE 结束会话）；工具表与 scope/事件日志复用既有单点
  （tools/call 回环调用 /api/*，`via=mcp-http`）；控制台「接入配置」新增「HTTP 远程」Tab 与接入包 2.2 节；
  未开 `--token` 时 /mcp 仅本机可连；契约升 0.11.0（`x-sf-mcp-http` 随 OpenAPI 下发），测试 132 用例全过
- v0.11.1：待审变更页支持全部历史——`/api/pending?status=`（pending/auto_approved/approved/rejected/all），
  已通过/已驳回记录带全量内容 + 审批人/审批时间/驳回理由，四类计数随响应下发；
  MCP `sf_pending` 同步 `status` 参数；顺手修两处：POST 也认查询串 `project`（否则 `?project=` 静默落默认项目）、
  `_g()` 的 qfields 映射从「写死字段名」改为「取参数值」；测试 136 用例全过
- v0.12.0（本次）：审批策略（项目级授权「受控自动生效」）——新增 `policy.py` 与
  `approval-policy.json`（human/assisted，默认 human）；`new_scenario` 在画像/任务轴/
  判据齐全、不与库内题目重复、未超「每日 N 张 / 未评估 M 张」配额时自动入活库
  （`auto:policy-vN`），delete/merge/deprecate/status_change 永不自动；抽出
  `apply_proposal()` 让人工批准与自动生效共用一条落库与校验路径；新增
  `sf_approval_policy`（读）与 `sf_set_approval_policy`（人专属），控制台总览页
  审批策略卡（含一键关闭）、待审页自动来源徽标与 `deferred_reason`；数据根改为
  `scripts/paths.py` 单点解析并支持 `SF_PROJECTS_DIR`（测试/冒烟默认隔离到
  `.temp/`，不再污染 `projects/_projects.jsonl`）；契约升 0.12.0，测试 164 用例全过

- v0.13.0（本次）：角色收敛——`demand_flow`（需求发生）与 `dev`（开发）合并为
  「需求与开发智能体」（能力组不变：`read + demand`，原两角色权限本就相同，差别只在
  提示词），角色预设从 4 个降为 3 个（另加自由的 `custom`）；新增
  `contract.ROLE_ALIASES` / `resolve_role()`，旧名 `dev` 在创建、更新、提示词、
  接入包、MCP 各处一律归一化为 `demand_flow`，历史注册表零迁移；提示词合并为
  「派生 → 实现 → 交付」一段，控制台角色下拉与能力组文案同步，测试补别名兼容断言；
  契约升 0.13.0，测试 164 用例 + 冒烟 66 全过

- v0.14.0（本次）：契约按粒度切片——原 `sf_contract` 一次吐 40 KB（HTTP 走 `/openapi.json` 更是 76 KB）；
  改为默认只给核心语义（枚举/四套状态机/提案七种 op/错误码/口径）与分区目录（约 10 KB），
  `section=<分区>` 取单片、`section=endpoints` 只给索引（8.5 KB，不含 `params/returns`）、
  `endpoint=<id>` 取单端点全量（`propose` 约 0.6 KB）、`section=all` 保留旧全量；
  新增 `GET /api/contract` 端点（HTTP/MCP/CLI 三端同口径，MCP 不再回退到 `/openapi.json`），
  `forge.py contract --section/--endpoint` 同步，`--out` 仍写全量 `api-schema.json`；
  提示词、接入包与 `initialize.instructions` 改为「先看目录、端点按需单取」；
  契约升 0.14.0（端点 57→58），测试 167 用例 + 冒烟 67 全过

- v0.14.1（文档）：README 新增「契约粒度」与「角色与令牌」两节——前者固定默认/索引/单端点/全量的
  体量对照与三端调用方式，后者给能力组、预设角色、凭据形态与 `role_drift` 处置的对照表，
  避免新接入方从代码和提交信息里反推

> AI生成
