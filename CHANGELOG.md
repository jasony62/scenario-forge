# 变更记录

代码版本以 `scripts/contract.py` 的 `VERSION` 为准（`/health`、响应头 `X-SF-Version` 同源）。
标「文档」的条目只改说明，代码版本不变。

## v0.16.0

- **数据边界重构**：`projects/` 改为纯运行时数据根并整体加入 `.gitignore`，
  项目内容、注册表、令牌 hash 与调用日志都不再进版本库。仓库自带的 default
  项目导出为 `examples/default.sfproj.json` 作为示例，首次使用 `import-project`
  导入安装。
- **项目包导入/导出**：新增 `scripts/bundle.py`，单文件 `.sfproj.json`
  （`format_version=1`），含逐文件 sha256 与 `content` / `full` 两种范围；
  导入做路径白名单、必需文件、JSON 可解析与体积上限校验，暂存目录整体改名，
  同名项目 409 `CONFLICT` 不覆盖。
- CLI 增 `export-project` / `import-project`；HTTP 增
  `GET /api/projects/export`、`POST /api/projects/import`；MCP 增
  `sf_export_project` / `sf_import_project`（admin 组，智能体不可用）；
  控制台「项目设置」提供导出与导入入口。
- 契约升 0.16.0（端点 60、MCP 工具 42），测试 177 用例 + 冒烟 67 全过。

## v0.15.0

- **接入包按智能体生成**：`GET /api/agent-kit` 新增 `agent_id`，按该令牌真实 `scopes`
  计算工具清单、权限摘要与提示词角色（`effective_role`）。此前只能按角色预设生成，
  `custom` 预设能力组为空，会给 doubao-01 这类令牌产出「0 工具、未授权」的错包。
- 智能体令牌只能为自己生成接入包（越权 403 `FORBIDDEN_SCOPE`）；指定智能体时
  `project` 缺省取它的首个授权项目；该项目无能力组时 `warnings` 明确提示。
- 控制台「智能体 → 接入配置」新增「按具体智能体生成」下拉：选令牌即用真实权限，
  切换角色卡则回到预设口径；`custom` 未选具体智能体时给出显式提醒。
- 契约：`agent-kit` 端点补 `agent_id` 参数与 `NOT_FOUND` / `FORBIDDEN_SCOPE`，
  返回加 `agent` 元信息；契约升 0.15.0；测试 169 用例 + 冒烟 67 全过。

## v0.14.1（文档）

- README 新增「契约粒度」与「角色与令牌」两节：前者固定默认/索引/单端点/全量四档的返回内容、
  实测体量与三端调用方式；后者给能力组、预设角色、凭据形态与 `role_drift` 处置的对照表。
- 新增 `docs/approval-policy.md`（审批策略操作手册）与 `CHANGELOG.md`；README 版本节改为摘要 + 指针。
- 代码版本仍为 0.14.0。

## v0.14.0

- **契约按粒度切片**：`sf_contract` 不再一次吐全量。默认只给核心语义（枚举/四套状态机/
  提案七种 op/错误码/口径）与分区目录，约 10 KB；`section=<分区>` 取单片；
  `section=endpoints` 只给索引（约 8.5 KB，不含 `params/returns`）；`endpoint=<id>`
  取单端点全量（`propose` 约 0.7 KB）；`section=all` 保留旧全量（约 41–49 KB）。
- 新增 `GET /api/contract` 端点（57→58），MCP `sf_contract` 不再回退 `/openapi.json`（76 KB）；
  `forge.py contract --section/--endpoint` 同步，`--out` 仍写全量 `docs/api-schema.json`。
- 提示词、接入包与 `initialize.instructions` 改为「先看目录、端点按需单取」。
- 契约升 0.14.0；测试 167 用例 + 冒烟 67 全过。

## v0.13.0

- **角色收敛**：`demand_flow`（需求发生）与 `dev`（开发）合并为「需求与开发智能体」，
  能力组不变（`read + demand`，原两角色权限本就相同，差别只在提示词）；角色预设从 4 个降为
  3 个（另加自由的 `custom`）。
- 新增 `contract.ROLE_ALIASES` / `resolve_role()`：旧名 `dev` 在创建、更新、提示词、接入包、
  MCP 各处一律归一化为 `demand_flow`，存量注册表零迁移。
- 提示词合并为「派生 → 实现 → 交付」一段；控制台角色下拉与能力组文案同步；
  测试补别名兼容断言。
- 契约升 0.13.0；测试 164 用例 + 冒烟 66 全过。

## v0.12.0

- **审批策略**（项目级授权「受控自动生效」）：新增 `policy.py` 与 `approval-policy.json`
  （human/assisted，默认 human）；`new_scenario` 在画像/任务轴/判据齐全、不与库内题目重复、
  未超「每日 N 张 / 未评估 M 张」配额时自动入活库（`auto:policy-vN`）；
  delete/merge/deprecate/status_change 永不自动。
- 抽出 `apply_proposal()`，人工批准与自动生效共用同一条落库与校验路径。
- 新增 `sf_approval_policy`（读）与 `sf_set_approval_policy`（人专属）；控制台总览页审批策略卡
  （含一键关闭）、待审页自动来源徽标与 `deferred_reason`。
- **数据根单点化**：`scripts/paths.py` 支持 `SF_PROJECTS_DIR`，测试/冒烟默认隔离到 `.temp/`，
  不再污染 `projects/_projects.jsonl`。
- 契约升 0.12.0；测试 164 用例全过。

## v0.11.1

- 待审变更页支持全部历史：`/api/pending?status=`（pending/auto_approved/approved/rejected/all），
  已通过/已驳回记录带全量内容 + 审批人/审批时间/驳回理由，四类计数随响应下发；
  MCP `sf_pending` 同步 `status` 参数。
- 修复：POST 也认查询串 `project`（否则 `?project=` 静默落默认项目）；`_g()` 的 qfields 映射
  从「写死字段名」改为「取参数值」。
- 测试 136 用例全过。

## v0.11.0

- **MCP 远程接入**：新增 Streamable HTTP 传输（`POST /mcp`，协议 2025-06-18 / 2025-03-26 /
  2024-11-05），`Mcp-Session-Id` 会话与 `?stateless=1` 无状态模式，`DELETE` 结束会话。
- 工具表与 scope/事件日志复用既有单点（`tools/call` 回环调用 `/api/*`，`via=mcp-http`）。
- 控制台「接入配置」新增「HTTP 远程」Tab 与接入包 2.2 节；未开 `--token` 时 `/mcp` 仅本机可连。
- 契约升 0.11.0（`x-sf-mcp-http` 随 OpenAPI 下发）；测试 132 用例全过。

## v0.10.0

- **智能体接入与运行监控**：控制台新增「智能体」页签（权限与令牌 / 接入包 / 提示词 / 运行监控）。
- 统一鉴权中间件：管理员头、会话 Cookie、智能体令牌 `sfk_…`，按「项目 × 能力组」授权，
  人专属操作硬拦 `403 HUMAN_ONLY`。
- MCP HTTP 网关化（`SF_AGENT_TOKEN`，38 工具 + `prompts/*`）；台账/提案/报告/流转注入执行者
  上下文（`SF_ACTOR_JSON`）。
- 调用日志与运行轨迹（`_agent_events.jsonl` / `_runs.json`）；角色提示词版本化
  （内置默认 + 项目覆盖 + 历史十版）。

## v0.9

- 前端 ES 模块化拆分（`core/views/features`）；静态资源由服务托管。
- 自选场景清单人工特卷（`custom-suite` 三端联动）。

## v0.7

- 智能体接入友好性整改：契约单点（`contract.py` + OpenAPI + `docs/api-schema.json`）、
  三端能力对齐（HTTP 补 check/demand-status/close-suite；MCP 补 6 读/管理 + 2 自省）。
- 结构化错误码、幂等键、分页、写响应回传台账事件 id、健康/能力自省端点、token/CORS 边界。

## v0.3

- `default` 项目建库（15 场景 100% 覆盖）；修复组卷画像保底被 cap 截断。

## v0.2

- 多项目支持。

## v0.1

- MVP：`forge.py` 全子命令 + 薄服务 + 控制台。
