# scenario-forge 项目约定

本文件为本项目的自身约定，优先于全局 `~/.config/opencode/AGENTS.md`。本项目未配置 codebase-memory-mcp，代码检索直接使用本地文件读取与文本搜索，不要调用知识图谱工具。

## 技术栈与边界
- 仅用 Python 3 标准库，零第三方依赖；`web/` 为原生 ES 模块静态前端，由 `scripts/server.py` 托管。
- 数据根（`projects/` 及其下项目、`_agents.json`、`_events/`（按日事件归档）、`_benches/`（标尺卷只读快照）、旧版 `_agent_events.jsonl`、`_runs.json`、`_agent_prompts.json`）只经 `scripts/paths.py` 解析：缺省仓库内 `projects/`，环境变量 `SF_PROJECTS_DIR` 可覆盖。禁止在别处硬编码 `ROOT / "projects"`。
- `projects/` 是纯运行时数据根，整体在 `.gitignore` 忽略：项目内容与注册表、令牌 hash、调用日志都不入库，不要 `git add -f` 提交。需要版本化/分发的项目导出为 `.sfproj.json` 项目包（示例放 `examples/`），用 `import-project` 安装。
- `scripts/contract.py` 是端点、枚举、错误码、状态机、能力矩阵、能力组、角色预设的单点定义。
- `scripts/forge.py` 是业务逻辑与提案提交、活库写入的唯一入口；`server.py` 只做 subprocess 转接，不重复实现业务；`mcp-server.py` 与 `mcp_http.py` 复用同一工具表与 scope 规则。
- 任何行为定义先查 `forge.py` 对应子命令函数（`cmd_propose` / `cmd_approve` / `cmd_build_suite` …），不要在多处复制逻辑。

## 数据与权限红线
- 不直接编辑 `projects/` 下的数据文件（活库、台账、待审、提案、注册表）。正常路径是「提案 → 人经 Web 控制台 approve/reject」；项目在 `approval-policy.json` 中授权 `assisted` 后，仅 `new_scenario` 可在硬条件与配额内自动生效（`auto:policy-vN`），且与人工批准共用 `apply_proposal()` 同一落库/校验路径；`ledger.jsonl` 追加写，不改历史。
- `approve` / `reject` / `delete-project` / `delete-persona` / `delete-demand` / `set-approval-policy` / `init-rubric` / `canary` / `bench-freeze` / `bench-run` / `bench-score` 为人专属操作，任何令牌均返回 403 `HUMAN_ONLY`；`admin` 能力组永不对智能体开放。
- `policy.py` 的 `NEVER_AUTO_OPS`（delete / merge / deprecate / status_change）永不自动，写策略时即拒收；自动生效判定失败必须回 `deferred_reason`，不得静默挂起。
- `_agents.json` 中令牌只存 sha256，禁止明文落盘。
- 角色即权限契约：非 `custom` 角色的 `scopes` 必须逐项目等于 `contract.ROLE_PRESETS[role]["groups"]`，由 `agents._check_role_scopes` 在创建/更新时强制校验（偏离 409 `CONFLICT`）。不要为图省事放宽这条，也不要在界面层绕过——`custom` 是唯一合法出口。
- 预设角色只有 `scene_manage` / `demand_flow`（需求与开发合并）/ `eval`，加自由的 `custom`。旧名 `dev` 一律经 `contract.resolve_role()` 归一化为 `demand_flow`，不要重新引入独立 `dev` 预设；新增或删除角色时同步检查 `prompts.ROLE_ORDER`、`mcp-server` 角色表与 `web/js/features/agent-common.js` 的 `ROLE_CN`。
- 保持幂等语义（`propose` 与 `build-suite` 的 `client_ref`、`derive` 重复消费）与统一错误模型（HTTP / MCP / CLI 同一套码）。
- 受审计的判据集初始化/复制走 `forge.py init-rubric --version rubric-vN [--from rubric-vM]` / `POST /api/init-rubric` / MCP `sf_init_rubric`（admin 组 + `HUMAN_ONLY_TOOLS`，annotate=human，智能体一律 403 `HUMAN_ONLY`）：`--version` 必填且不得与已有判据集重名（重名 `CONFLICT` 绝不覆盖），`--from` 缺省 `rubric-v1`（目标 `rubric-v1` 且来源缺省时用内置默认模板）；原样复制来源全部结构（dimensions 权重/question/method、pass_rule、failure_levels、demote_rule、description）仅改 `version`，来源文件一字节不动，写入经项目路径并追加台账审计；对 `_benches/` 只读快照的写入统一拒绝。不因此创建 rubric-v2、不迁移场景卡、不冻结标尺卷、不改断言 DSL/权重/通过线。
- 判据机检：`assertion.py` 的 `regex` 为 `re.search` 语义（整串匹配须自带 `^...$` 锚点）；`is_vacuous` 同时做整组与逐条恒真检测（`exit_code` 不纳入观测回放），`report` 运行期对实际使用的断言先 `validate` 再 `is_vacuous`，非法或恒真一律结构化 `VALIDATION` 拒收（`details.reason=vacuous_asserts`）；`observed`/`asserts`/`human_only`/`human_only_reason`/`observation_contract`/`machine_checks`/`machine_coverage`/`machine_divergence` 以 ENDPOINTS `fields` 结构化声明承载，不写入 `contract.notes`。
- 金丝雀巡检走 `forge.py canary` / `POST /api/canary` / MCP `sf_canary`（admin 组 + `HUMAN_ONLY_TOOLS`，智能体一律 403 `HUMAN_ONLY`）：必须复制到经 `SF_PROJECTS_DIR` 解析的一次性临时副本项目并跑完清理，绝不改活库/默认项目/标尺卷；CANARY-01 判据恒真登记 `known_gaps`（不伪造检测），`catch_rate` 只按可检项计算并同时输出 `raw_coverage`，CANARY-04/05 如实标注 report/assisted 生效路径；结果可写 `<项目>/bench/CANARY-RESULT.json`。
- 标尺卷（4a）走 `forge.py bench-freeze` / `POST /api/bench-freeze` / MCP `sf_bench_freeze`（admin 组 + `HUMAN_ONLY_TOOLS`，annotate=human，智能体一律 403 `HUMAN_ONLY`）：三端一律传 `--project <活项目>`（由清单派生快照路径，不传 `_benches/` 项目名）；冻结清单与评分台账落 `<活项目>/bench/BENCH-xxx.json|.scores.jsonl`，完整可运行只读快照落经 `paths.benches_dir()` 解析的 `_benches/<bench_id>-<base_project>/`。清单字段沿用 `bench_id/base_project/frozen_at/frozen_by/note/rubric_ref/pass_line/members/members_hash`，`members_hash` 至少覆盖成员卡内容与判据集文件；卷号只增不改，已存在卷号再冻结返回 `CONFLICT` 绝不覆盖（要改就冻结 BENCH-002）。`_benches/` 快照不得被当成普通项目，需在统一入口拒绝任何写操作（结构化 `CONFLICT`）并保持 `list_projects()` / `/health` / 绕行巡检排除。
- 标尺卷运行与出分（4b）走 `forge.py bench-run|bench-score` / `POST /api/bench-run|/api/bench-score` / MCP `sf_bench_run|sf_bench_score`（admin 组 + `HUMAN_ONLY_TOOLS`，annotate=human，智能体一律 403 `HUMAN_ONLY`；工具总数 44→46，同步三端与前端 `/46` 文案）：三端均传 `--project <活项目>`，快照路径由 `BENCH-xxx.json` 清单派生（`_benches/BENCH-xxx-<base>`），不传 `_bench-*` 项目名。`bench-run --bench --run-id [--repeat]` 校验清单与快照完整（`members_hash`），成员取自清单 `members`，生成 `build_mode=bench` 的一次性 suite，绕开 `build-suite` 未关闭等价卷 `CONFLICT` 与 `custom-suite` 30 分钟确认，仅新增 suite 记录（不写台账、不改活库业务与只读快照）。`bench-score --bench --suite [--repeat]` 先重算快照 `members_hash`（成员卡+判据集）不一致直接 `CONFLICT` 拒收；读取对应报告 `bench_ref`/`strategy_version` 坐标与 `scenario_evals`，`bench_ref` 非空而 `strategy_version` 为空拒绝（`VALIDATION`），报告场景须覆盖清单 `members`；行字段 `run_at/bench_ref/strategy_version/agent_id/suite_id/repeat/mean_total/pass_rate/f1_count/by_dimension`（另 `via`；字段名不是 `policy_version`），唯一键 `(bench_ref,strategy_version,agent_id,suite_id,repeat)` 幂等追加 `BENCH-xxx.scores.jsonl`；`pass_rate` 口径写死为「`total ≥ 清单 pass_line` 且 `failure_levels` 不含 rubric `pass_rule.forbidden_levels`（默认 F1/F2）的场景占比」，`mean_total`/`f1_count`/`by_dimension` 与报告 `scenario_evals` 同源；同 `bench_ref+strategy_version` 至少两跑计算方差门（`max |mean_total 差| ≤ 0.10`）；本机管理员仅在报告无 `agent_id` 时可用 `--strategy-version` 兜底并标 `via=cli`（有 `agent_id` 时不可覆写）。
- 摩擦指标走 `forge.py friction` 与管理员端点 `GET /api/friction`（在 `AGENT_ADMIN_ENDPOINTS`，智能体 403；不新增 MCP 工具/能力矩阵/角色）：四指标口径（错误率、调用密度、自省返工率、绕行率）以 README「摩擦指标与绕行巡检」为准，默认 30 天窗口（`--days` / `days=`）。调用密度的分母写死为「同窗口同 `run_id` 的全部台账条目数，分母为 0 的 run 不参与聚合」。绕行巡检仅在显式 `friction --check-offbook` / `/api/friction?offbook=1` 时执行：只 `stat` 项目业务文件 mtime（不读内容），基线状态经 `paths.friction_state_file()` 落数据根，默认 300 秒 grace，命中无对应写调用的变更追加 `op=suspect_offbook` 归档事件；绝不放进免鉴权 `/api/health`。

## 变更同步与验证
- 改动契约、端点、能力矩阵或 MCP 工具时，同步更新 `docs/api-schema.json` 与对应测试断言：`python3 scripts/forge.py contract --out docs/api-schema.json`。
- 修改后依次验证：
  - `python3 tests/run_tests.py`（256 用例；各套件经 `tests/_env.py` 把 `SF_PROJECTS_DIR` 指到 `.temp/test-projects/<suite>-<pid>/`，跑完即删，仓库 `projects/` 不被写入）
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
