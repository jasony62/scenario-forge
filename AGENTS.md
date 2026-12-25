# scenario-forge 项目约定

本文件为本项目的自身约定，优先于全局 `~/.config/opencode/AGENTS.md`。本项目未配置 codebase-memory-mcp，代码检索直接使用本地文件读取与文本搜索，不要调用知识图谱工具。

## 技术栈与边界
- 仅用 Python 3 标准库，零第三方依赖；`web/` 为原生 ES 模块静态前端，由 `scripts/server.py` 托管。
- 数据根（`projects/` 及其下项目、`_agents.json`、`_agent_events.jsonl`、`_runs.json`、`_agent_prompts.json`）只经 `scripts/paths.py` 解析：缺省仓库内 `projects/`，环境变量 `SF_PROJECTS_DIR` 可覆盖。禁止在别处硬编码 `ROOT / "projects"`。
- `projects/` 是纯运行时数据根，整体在 `.gitignore` 忽略：项目内容与注册表、令牌 hash、调用日志都不入库，不要 `git add -f` 提交。需要版本化/分发的项目导出为 `.sfproj.json` 项目包（示例放 `examples/`），用 `import-project` 安装。
- `scripts/contract.py` 是端点、枚举、错误码、状态机、能力矩阵、能力组、角色预设的单点定义。
- `scripts/forge.py` 是业务逻辑与提案提交、活库写入的唯一入口；`server.py` 只做 subprocess 转接，不重复实现业务；`mcp-server.py` 与 `mcp_http.py` 复用同一工具表与 scope 规则。
- 任何行为定义先查 `forge.py` 对应子命令函数（`cmd_propose` / `cmd_approve` / `cmd_build_suite` …），不要在多处复制逻辑。

## 数据与权限红线
- 不直接编辑 `projects/` 下的数据文件（活库、台账、待审、提案、注册表）。正常路径是「提案 → 人经 Web 控制台 approve/reject」；项目在 `approval-policy.json` 中授权 `assisted` 后，仅 `new_scenario` 可在硬条件与配额内自动生效（`auto:policy-vN`），且与人工批准共用 `apply_proposal()` 同一落库/校验路径；`ledger.jsonl` 追加写，不改历史。
- `approve` / `reject` / `delete-project` / `delete-persona` / `delete-demand` / `set-approval-policy` 为人专属操作，任何令牌均返回 403 `HUMAN_ONLY`；`admin` 能力组永不对智能体开放。
- `policy.py` 的 `NEVER_AUTO_OPS`（delete / merge / deprecate / status_change）永不自动，写策略时即拒收；自动生效判定失败必须回 `deferred_reason`，不得静默挂起。
- `_agents.json` 中令牌只存 sha256，禁止明文落盘。
- 角色即权限契约：非 `custom` 角色的 `scopes` 必须逐项目等于 `contract.ROLE_PRESETS[role]["groups"]`，由 `agents._check_role_scopes` 在创建/更新时强制校验（偏离 409 `CONFLICT`）。不要为图省事放宽这条，也不要在界面层绕过——`custom` 是唯一合法出口。
- 预设角色只有 `scene_manage` / `demand_flow`（需求与开发合并）/ `eval`，加自由的 `custom`。旧名 `dev` 一律经 `contract.resolve_role()` 归一化为 `demand_flow`，不要重新引入独立 `dev` 预设；新增或删除角色时同步检查 `prompts.ROLE_ORDER`、`mcp-server` 角色表与 `web/js/features/agent-common.js` 的 `ROLE_CN`。
- 保持幂等语义（`propose` 与 `build-suite` 的 `client_ref`、`derive` 重复消费）与统一错误模型（HTTP / MCP / CLI 同一套码）。

## 变更同步与验证
- 改动契约、端点、能力矩阵或 MCP 工具时，同步更新 `docs/api-schema.json` 与对应测试断言：`python3 scripts/forge.py contract --out docs/api-schema.json`。
- 修改后依次验证：
  - `python3 tests/run_tests.py`（177 用例；各套件经 `tests/_env.py` 把 `SF_PROJECTS_DIR` 指到 `.temp/test-projects/<suite>-<pid>/`，跑完即删，仓库 `projects/` 不被写入）
  - `python3 scripts/smoke.py`（端到端全链 67 项；同样跑在一次性临时数据根，跑完即删）
  - 涉及智能体接入面时加跑 `python3 scripts/acceptance.py --project default`
- `sf_contract` 分级取用：默认（`describe()`）只给核心语义 + 分区目录，`section=<分区>` 取单片，
  `section=endpoints` 是索引（无 `params/returns`），`endpoint=<id>` 才是单端点全量，`section=all` 才是旧全量。
  新增端点/字段时不要让它回到默认返回里——智能体默认上下文预算按 10 KB 控制，`section=all` 约 40 KB。
- 角色/能力组/凭据形态的对照以 README「角色与令牌」为准；契约粒度以 README「契约粒度」为准，改这两块时同步改文档。
- 接入包生成（`/api/agent-kit`）不得退回「只看角色预设」：`custom` 与偏离预设的令牌必须按 `agent_id` 取真实 scopes，否则工具清单为 0、权限摘要错误。
- 版本历史只写 `CHANGELOG.md`，README「版本」节只留当前版本 + 最近三条，不要把长条目再堆回 README。
- 审批策略的行为变了（硬条件、额度、defer 原因、指标口径），同步改 `docs/approval-policy.md` 第 5/7 节；只改接口参数时改 README 即可。
- 项目包（`scripts/bundle.py`）的路径白名单、必需文件与上限（3000 文件 / 32 MB）是安全边界，改格式时同步升 `format_version` 并补 `tests/test_bundle.py`；导入绝不覆盖同名项目。
- 详细契约、目录结构、数据流与角色纪律以根目录 `README.md` 为准。
