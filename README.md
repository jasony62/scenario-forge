# scenario-forge

Scenario Forge（场景锻造炉）：无人需求自驱开发循环中的「需求源」子系统。
场景不是静态存储，而是被锻造、回炉、淘汰的活库——向需求发生智能体持续供给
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

# 4. 全量单元测试（forge 47 + server 20 + mcp 13 + contract 9 = 89）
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
| 端到端链路 | scripts/smoke.py | 业务全链 + 防护断言（59 项），验证「能跑通」 |
| CLI 核心 | tests/test_forge.py | 项目生命周期、画像/网格初始化、提案七字段校验、全部 op、组卷规则、需求卡状态机、评估回写、stats/check、结构化错误码、幂等/分页、错误分支 |
| HTTP 转接 | tests/test_server.py | 全部 GET/POST 端点、契约/健康/自省端点、错误码与状态码对齐、审批/提案/组卷/派生/关轮经 API 全链、台账分页 |
| MCP 协议 | tests/test_mcp.py | 握手/ping、27 工具 schema 与注解、structuredContent/isError、只读+写链路、必填/白名单/整型校验、协议错误码 |
| 契约一致性 | tests/test_contract.py | 契约端点 ↔ server 路由、能力矩阵 ↔ MCP 工具、落盘 api-schema.json 与代码同源（防漂移） |
| 接入面验收 | scripts/acceptance.py | 以外部智能体身份经 MCP 只读走一遍（契约/读能力/错误码/分页），支持指定真实项目，18 项 |

统一入口 `python3 tests/run_tests.py`（89 用例），结束自动清理测试项目。测试用例同时是行为契约文档：所有防护规则（id 永不复用、删除防护、状态机单向、参数白名单）都有对应断言。

## 接入契约（给智能体看的面）

业务逻辑、枚举、错误码、状态机都单点定义在 `scripts/contract.py`，三端与测试共用，避免多处漂移。

**获取契约**：

```bash
python3 scripts/forge.py contract            # 完整契约 JSON（端点/参数/返回/错误码/op 变体）
python3 scripts/forge.py enums               # 仅枚举与状态机
curl localhost:8765/openapi.json             # OpenAPI 3.1
curl localhost:8765/api/capabilities         # 三端能力矩阵（aligned=true 表示无差集）
```

**统一错误模型**（HTTP / MCP / CLI 同一套码）：

```json
{"error": {"code": "NOT_FOUND", "message": "项目 x 不存在（可用项目：...）", "details": {}}}
```

| code | HTTP | 语义 |
|---|---|---|
| MISSING_FIELD | 400 | 缺必填，`details.missing` 列缺失项 |
| VALIDATION | 400 | 格式或业务规则不通过 |
| NOT_FOUND | 404 | 项目/场景/提案/需求卡/场景集不存在 |
| CONFLICT | 409 | 重复提交/重复批准/已终态/被引用不可删 |
| TIMEOUT | 504 | forge 超时 |
| UNKNOWN | 500 | 未分类 |

**幂等**：`propose` 带 `client_ref`、`build-suite` 带 `client_ref`，同键重试返回已有记录（`duplicate:true`）；`derive` 对已消费场景集重复调用返回既有需求卡。

**分页**：`list` / `ledger` 支持 `limit` / `offset`，响应带 `total` / `count` / `truncated`；台账每条带 `event_id`（LE-xxxxx）。

**写响应可回溯**：所有写命令回传 `ledger_event`（台账事件 id），`propose` 回传 `pr_id` 与 `approval_required`（auto/human）及 `next` 提示。

**部署边界**：默认仅本地回环、无鉴权。跨进程/容器接入：`--token T`（须带 `X-SF-Token`，此模式控制台不可直连）、`--cors`（开放跨源）。响应带 `X-Request-Id` 与 `X-SF-Version`。

**长操作**：不提供异步任务接口——本地回环 + 单项目数据量小，同步超时 HTTP 30s / MCP 60s，超时返回 `TIMEOUT`，批量操作请拆分。

## MCP 接入

外部智能体经标准 MCP（Model Context Protocol）协议接入，取代「记命令行再 shell 调用」：

```json
{
  "mcpServers": {
    "scenario-forge": {
      "command": "python3",
      "args": ["/path/to/scenario-forge/scripts/mcp-server.py"]
    }
  }
}
```

27 个工具（`sf_` 前缀），协议为 stdio JSON-RPC（零依赖手写）。返回结构：
`result.content[0].text`（JSON 字符串，兼容旧客户端）+ `result.structuredContent`（解析后结构）
+ `result.isError`（forge 失败时为 true）。

| 分组 | 工具 |
|---|---|
| 自省（接入第一步） | sf_contract（完整契约）/ sf_enums（枚举+状态机） |
| 只读（11） | sf_projects / sf_stats / sf_check / sf_list_scenarios / sf_scenario_detail / sf_personas / sf_grid / sf_suite_detail / sf_ledger / sf_pending / sf_demands |
| 初始化写入 | sf_new_project / sf_rename_project / sf_add_persona / sf_set_grid / sf_init_rubric |
| 提案线 | sf_propose（七种 op）/ sf_approve / sf_reject |
| 循环驱动 | sf_build_suite / sf_derive / sf_demand_status / sf_report / sf_close_suite |
| 高影响（标注需人授权） | sf_approve / sf_reject / sf_delete_project |

权限模型与 CLI 一致：approve / reject / delete-project 三个高影响操作在工具描述里
明确标注；`sf_propose` 是智能体与人的统一提案入口；参数白名单校验防注入
（schema 外字段直接拒绝）。工具调用全部转接 forge.py，不重复实现业务逻辑。

## 目录结构

```
scenario-forge/
  projects/                # 多项目容器，每项目数据完全隔离
    default/               # 默认项目 = scenario-forge 仓库自身（自举）
      grid.json            # 坐标网格：画像轴 × 任务轴，cells 记录每格场景
      suite-rules.json     # 组卷规则（配比/覆盖/失败优先/规模上限），改版须记版本
      personas/            # 画像库 P-xxx.md：带负面属性，只供取锚点
      scenarios/           # 场景卡 SC-xxx.json：七字段，缺字段拒收
      suites/              # 场景集 SUITE-YYYYMMDD-NN：一次迭代的冻结输入
      tasks/               # 需求卡 DM-*.json：需求发生智能体的产物
      pending/             # 待审提案 PR-xxxx.json：智能体写，人批准/驳回
      ledger.jsonl         # 台账：审计事实源（追加写，不改历史）
  scripts/
    forge.py               # 确定性操作脚本——提案提交与活库写入唯一入口
    contract.py            # 接入契约单点：端点/枚举/错误码/状态机/能力矩阵
    server.py              # 本地薄服务：托管控制台 + JSON API（subprocess 调 forge）
    mcp-server.py          # MCP stdio 服务（27 工具，subprocess 调 forge）
    smoke.py               # 一键端到端冒烟
    acceptance.py          # 智能体接入面验收（经 MCP 只读自检）
  tests/                   # 89 用例：forge / server / mcp / contract
  docs/
    api-schema.json        # 导出的机器可读契约（forge.py contract --out 生成）
  web/
    console.html           # Web 控制台（单文件，原生 JS）
```

业务逻辑只在 `forge.py` 一处实现；`server.py` 是转接壳，所有 API 经
subprocess 调 forge.py，不重复实现。想找任何行为定义，直接看 forge.py
对应子命令函数（`cmd_propose` / `cmd_approve` / `cmd_build_suite` …）。

## 核心数据流

```
场景管理智能体 propose ──▶ pending/ 待审区
                              │ 人经 Web 控制台 approve / reject
                              ▼
                     scenarios/ 活库（网格自动挂格，台账 created）
                              │ build-suite 按 suite-rules.json 组卷
                              ▼
                     suites/ 场景集（built，成员冻结）
                              │ derive  需求发生智能体领取
                              ▼
                     tasks/ 需求卡 ──▶ 开发智能体实现 ──▶ 评估智能体打分
                              │ report 回写评分证据
                              ▼
                     ledger.jsonl + 失败证据回流（自动产 append_failure_mode 提案）
```

角色纪律（谁不碰什么）：

| 角色 | 职责 | 禁止 |
|---|---|---|
| 场景管理智能体 | 场景增删改提案、组卷、台账记账 | 绕过待审区直写活库 |
| 需求发生智能体 | 从场景集派生需求卡 | 绕过场景集直接取活库场景 |
| 评估智能体 | 按 rubric 打分、产出失败证据 | 与开发智能体同进程 |
| 开发智能体 | 按需求卡实现 | 读写场景库 |
| 人 | 仅经 Web 控制台浏览 + 批准/驳回 | 直接编辑数据文件 |

提案自动化边界：低影响提案（append_failure_mode）按 suite-rules.json
声明自动生效（仍记台账）；高影响提案（new_scenario / status_change /
merge / deprecate）必须经人批准。哪些自动，规则文件说了算，不靠临场判断。

## forge.py 子命令

| 命令 | 作用 | 触发方 |
|---|---|---|
| `projects` | 列出所有项目 | 所有角色 |
| `new-project --name X` | 新建项目骨架（空 grid + 默认组卷规则） | 入库前准备 |
| `rename-project --old A --new B` | 重命名项目（default 不可改名） | 维护者 |
| `delete-project --name X --confirm X` | 删除项目（不可恢复，default 不可删，未关闭场景集拒删） | 维护者 |
| `propose --json '{...}'` | 新建提案（七字段校验，缺字段拒收） | 场景管理智能体 |
| `pending` | 列出待审提案 | 人 / Web |
| `list --status active [--limit N --offset M]` | 按状态过滤活库（并置画像名/任务轴名，支持分页） | 只读 |
| `personas` / `grid` | 画像清单 / 网格原文 | 只读 |
| `scenario-detail --scenario SC-x` | 场景详情（卡+画像+判据+台账+场景集） | 只读 |
| `suite-detail --suite SUITE-x` | 场景集详情 | 只读 |
| `ledger [--limit N --offset M]` | 台账窗口（默认最近 200 条，带 event_id） | 只读 |
| `contract [--out 路径]` / `enums` | 导出契约 / 枚举字典 | 接入前自省 |
| `build-suite [--client-ref K]` | 按规则组卷（失败优先→画像保底→轴配比） | 场景管理智能体 |
| `derive --suite SUITE-x` | 从场景集派生需求卡（已派生则返回既有） | 需求发生智能体 |
| `demand-status --demand DM-x --actor A` | 需求卡流转（derived→claimed→delivered→evaluated） | 开发/评估智能体 |
| `report --scenario SC-x --evidence '{...}'` | 挂评估证据，F1/F2 自动产回写提案 | 评估智能体 |
| `close-suite --suite SUITE-x [--note ...]` | 关轮：回写成员评估结论 | 场景管理智能体 |
| `check` | 一致性巡检（孤儿引用/网格不一致/悬空场景集） | 只读 |
| `approve --pr PR-xxxx` | 人批准，提案提交入活库并记台账 | **人（经 Web）** |
| `reject --pr PR-xxxx --reason ...` | 人驳回，理由记台账 | **人（经 Web）** |
| `stats` | 覆盖率/状态分布/待审数/场景集 | 所有角色 |

所有命令带 `--project <名>`（缺省 default）。活库写操作只有 approve/reject
两个入口，且只能由人经 Web 控制台触发。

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
- **冒烟全链验证**：`python3 scripts/smoke.py`，在 `projects/smoke-tmp/`
  临时项目上跑完自动删除。

## 版本

- v0.1（8dd4dc1）：MVP——forge.py 全子命令 + 薄服务 + 控制台
- v0.2（f143129）：多项目支持
- v0.3（68025d8）：default 项目建库（15 场景 100% 覆盖），修复组卷画像保底被 cap 截断
- v0.7：智能体接入友好性整改——契约单点（contract.py + OpenAPI + docs/api-schema.json）、
  三端能力对齐（HTTP 补 check/demand-status/close-suite；MCP 补 6 读/管理 + 2 自省）、
  结构化错误码、幂等键、分页、写响应回传台账事件 id、健康/能力自省端点、token/CORS 边界

> AI生成
