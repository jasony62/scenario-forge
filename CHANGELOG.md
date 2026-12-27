# 变更记录

代码版本以 `scripts/contract.py` 的 `VERSION` 为准（`/health`、响应头 `X-SF-Version` 同源）。
标「文档」的条目只改说明，代码版本不变。

## v0.36.0

- **标尺卷分「主卷 / 存档卷」，把假告警清零（口径修复，不造假数据）**：判据每升一版都会留下
  一卷同族旧判据卷（`rubric-v1`…`rubric-v4` 各一卷），旧口径把它们当「空卷」永久告警——
  升一版多一条，`check` 里 5 条 warnings 全部由此而来，覆盖指标随之失真。本版按判据版本
  定角色：`rubric_ref` 等于本项目最新判据版本的是**主卷**（要求有成绩），其余为**存档卷**
  （留档，0 行不算告警）。
  - `check` 新增 `bench_roles` / `bench_archive` / `latest_rubric_vnum`，`warnings` 只对主卷
    报「主卷未被任何版本跑过」；活库实测 warnings 5 → **0**，BENCH-001…005 为 archive、
    BENCH-006 为 primary。
  - `bench-list` 每卷带 `role`，`summary` 增 `primary / archive / primary_empty /
    latest_rubric_vnum`；控制台标尺卷表显示「主卷 / 存档」徽标，汇总行改「主卷 N（空 X）·
    存档 Y」，总览诊断卡的空卷计数只统计主卷。
- **跑一轮复测（真实执行，不代填）**：用卷内 20 张卡重走一轮（`RUN-B006-R2` →
  `SUITE-20261227-01`，repeat 2，考生策略仍为 v5），报告 `RPT-DM-SUITE-20261227-01`：
  均分 3.44 → **3.92**，通过率 0.5 → **0.7**，F1 6 → **3**（SC-019/SC-020/SC-025 仍失败）。
  上升来自开发/提交类卡片本轮真实交付（新增两条只读端点 + 考卷界面 + 测试修复），
  而 SC-019/020 仍卡在待批提案、SC-025 仍缺注入样本。
- **同时暴露一个新问题（不是好消息，但正是要看的）**：同一策略版本 v5 两次复测跨度 0.48，
  超过 `eps=0.1`，`bench-trend` 新增唤醒事件 `unstable_rerun`。说明当前 D1/D4 分数主要靠
  执行者判断，判分稳定性不足——这是下一阶段要用机检断言（`observed` + `asserts`）压下去的
  目标，而不是靠调阈值掩盖。
- 测试 **292**（forge 124 + 其余同 v0.35.0），`docs/api-schema.json` 按 0.36.0 重导。

## v0.35.0

- **控制台补齐标尺卷与诊断入口（人专属操作终于有界面）**：此前 `bench-freeze / bench-run /
  bench-score / bench-catch / bench-trend`、`check`、`friction`、`canary` 只有 CLI/MCP，
  Web 一个入口都没有。本版：
  - 「场景集」页改名「考卷」，分**场景集**（组卷产物）与**标尺卷**两段；标尺卷逐卷显示
    成绩行数/策略版本数、最近一次均分与通过率与 F1 数、抓住率状态（未注入显示「未注入」
    而不是 0）、闸门模式与对齐情况，行内可冻结 / 运行 / 出分 / 抓判 / 看趋势详情。
  - 总览新增「考卷与运行诊断」卡：`check` 的 problems/warnings、每卷成绩覆盖、提示词覆盖
    与正文指纹缺失数、五项摩擦指标与调用计数，入口指向巡检详情、标尺卷、金丝雀结果。
  - 需求卡详情加状态流转按钮（已派生 → 已领取 → 已交付 → 已评估，actor 缺省
    `human(console)`），补上原先只能敲 `demand-status` 的流程断点。
- **新增两条只读端点 / MCP 工具**（`bench-list`、`canary-result`）：`GET /api/benches` 汇总
  每卷元数据与成绩/抓住率/闸门（`summary` 给 with_scores/empty/score_rows/catch_measured），
  `GET /api/canary-result` 只读巡检结果（`exists=false` 表示尚未巡检，执行本身仍为人专属）。
  端点 67 → **69**，MCP 工具 47 → **49**（`sf_bench_list` 入 eval 组、`sf_canary_result` 入
  read 组），端点/能力/工具三处同源登记。
- **红线未动**：不内置智能体；冻结/运行/出分/巡检仍为 HUMAN_ONLY（智能体令牌 403）；
  活库写入仍只有「人 approve」与「项目授权 auto:policy」两个入口；控制台同源无令牌直呼
  人专属端点属既有约定，未新增第三条写库通道。
- **修一个让测试静默不跑的真缺陷**：`tests/test_forge.py` 的 `if __name__ == "__main__":
  unittest.main()` 位于文件中部，其后定义的测试类在解释器到达该行时还不存在，因此
  v0.34.0 新增的 8 个用例（抓住率/唤醒/覆盖/指纹别名）此前**从未真正执行**。本版把入口移到
  文件末尾，forge 套件从「111 通过」变为「122 通过」（含这 8 个 + 本版 3 个）。
- 测试 **290**（forge 122 + server 31 + agents 27 + http 21 + assertion 31 + mcp 15 +
  contract 21 + policy 10 + bundle 6 + clock 6）。

## v0.32.0

- **提示词正文指纹 `prompt_sig`**：`prompt_stamp` 与调用事件同时盖 `prompt_sig`
  （提示词正文 sha256 前 12 位）。用途：内置默认提示词没有版本号可升，改正文不会改
  `prompt_version=0`，靠指纹才能识别“同版本号、不同正文”。`friction.by_prompt_version`
  每行加 `prompt_sigs`（该版本出现过的指纹集合），多于一个即版本号未变而正文被改过。
- **修默认提示词的两处陈旧内容**（A/B 实测暴露的真实缺陷）：
  ① 评估角色的角色专属要求把判据集写死成 `rubric-v1`，而活库早已是 `rubric-v5`——
  改为“先取当前生效版本、按场景卡 `acceptance_ref` 核对”，不再硬编码；
  ② 禁止清单只列 6 个人专属工具，实际 `HUMAN_ONLY_TOOLS` 有 11 个（漏
  `sf_init_rubric` / `sf_bench_freeze` / `sf_bench_run` / `sf_bench_score` / `sf_canary`），
  评估智能体照旧清单操作会去触发巡检/组卷/出分/判据集升版并吃 403——改为列全，并点明
  “巡检/冻结/出分/升版属人专属，只读结果不触发动作”。
- **参数命名写进提示词**：`project / scenario / demand / suite / bench / endpoint / section /
  limit / offset` 固定在骨架第 3 节，并保留“先取目录再单取”的取用顺序。
- 无新增端点与 MCP 工具（66 / 46 不变）；契约 `friction` 的 `note` 同步 `prompt_sigs`，
  `docs/api-schema.json` 重导。测试保持 **276**（`test_05` 加指纹分组断言、`test_06` 加指纹形状断言）。

## v0.31.0

- **支撑内容可归因**：`append_ledger` 给智能体条目盖章 `prompt_role` / `prompt_version` /
  `prompt_source`，取该项目当前生效的提示词版本（项目覆盖优先；未知角色或读取失败不盖章、
  不阻断写库）。`actor_context` 白名单加 `actor_role`，服务端按令牌映射的角色注入。
- **`friction` 新增 `by_prompt_version`**：按 `(prompt_role, prompt_version)` 分组给出
  `calls/ok/failed/denied/error_rate/runs`，外加两个支撑内容信号——**入口误用率**
  （每个 run 首条调用失败 ÷ run 数）与**一次成功率**（首条即成功且该 run 内无失败）。
  无戳事件归 `null` 组照样计数；`counts.events_with_prompt_version` 给出样本量。
- 只改聚合、**不新增端点、不新增 MCP 工具**（端点 66 / 工具 46 不变），不在 `AGENT_ADMIN_ENDPOINTS`
  之外开口子；契约 `friction` 的 `returns` 与 `note` 同步，`docs/api-schema.json` 重导。
- 测试 274 → **276**（`test_05_prompt_version_attribution` 分组/入口误用/一次成功率；
  `test_06_ledger_carries_prompt_stamp` 默认版→覆盖版→未知角色三态）。

## v0.30.0

- **判分输入随卷冻结（修 BENCH-004 暴露的漂移）**：`derive` 把成员的 `acceptance_ref`
  与 `thresholds` 一并写进需求卡场景快照；`report` 机检改为读这份冻结值，不再回读活库。
  此前 `report` 读活库场景卡，卷冻结后改阈值/判据引用会静默改变已冻卷的判分口径，而
  `members_hash` 只覆盖快照、照样校验通过——冻结等于没冻住题面。
- 标尺卷生成的场景集（`build_mode=bench`）在 `derive` 时直接读 `_benches/` 只读快照的成员卡，
  避免用活库卡覆盖卷内题面。
- 兼容：老需求卡没有 `thresholds` 字段时回落活库卡，不因缺字段拒收。
- 测试 272 → **274**（`TestFrozenJudgeInputs`：冻结后改严活库阈值，同一份 steps=6 观测仍按
  冻结值通过；去掉冻结字段则回落活库、判不通过）。
- 数据：`BENCH-004` 是修复前的混合口径卷（SC-014/SC-020 在冻结后被改严），
  **弃用不改**，重新冻结 `BENCH-005`。

## v0.29.0

- **数值比较断言**：新增 `field_lte` / `field_gte`。阈值二选一——写死 `value`，或用
  `limit_path` 从同一份观测的另一个路径取。`validate` 拒收：`value` 与 `limit_path`
  同时给、两者都缺、`value` 非数值（bool/字符串/null）、`limit_path` 与 `path` 相同
  （自己比自己恒真）。`is_vacuous` 增加数值型错误观测（按方向造越界值），避免
  “阈值大到永远成立”混过恒真检测。
- **场景卡 `thresholds`**：题面参数（`max_steps` / `max_elapsed_s`，非负数值、键白名单），
  `propose` 与 `update_scenario` 校验；`report` 机检前深拷贝投影到 `observed.expect.*`，
  原始观测不改写。场景卡只带参数、不带判据——判分标准仍单点在判据集，守住
  「考卷与判分同源趋同」这条失效条件。
- **D2 完成效率由人判改为机检**：`rubric-v4` 的 D2 用两条 `field_lte` 读场景阈值，
  观测契约把 `steps` / `elapsed_s` 从“可选诊断”升为引用 D2 时必填（写明计量口径）。
  待机检维度 3 → **4**（D5 仍人判，权重 0.1）。
- 活库：三张 D2 卡（SC-005 5 步/300 秒、SC-014 8 步/300 秒、SC-020 10 步/600 秒）经
  `update_scenario` 提案补阈值并批准（初值，待场景维护人复核）；20 张卡迁到 `rubric-v4`；
  冻结 `BENCH-004`（20 成员、pass_line 4.0、`members_hash sha256:44fe1eeb…`）。
- 测试 263 → **272**（assertion +6 数值比较；forge +3 `TestScenarioThresholds`：阈值内通过、
  超预算记 `scope=dimension` 分歧、坏 thresholds 提案被 `VALIDATION` 拒收）。

## v0.28.0

- **判据集升版缺迁移能力**：新增人专属 `rubric-retarget --from rubric-vM --to rubric-vN
  [--confirm]`，把场景卡 `acceptance_ref` 的版本前缀批量换到新版、维度号不变、其余字段不动；
  缺 `--confirm` 只打印清单。不新开写库通道——逐卡生成 `update_scenario` 提案并立即以人的
  名义批准，与 `approve` 共用 `apply_proposal` 与台账（`reason` 记 `update_scenario:
  ['acceptance_ref']`）。目标判据集缺某个被引用维度时整体拒绝（`VALIDATION`），不做部分迁移。
- 活库落到 **rubric-v3**：D4 从「status ok + 文本 ≥10 字」（与 D1 完全相同，属同源趋同）
  改为**可核对锚点 + 禁止模糊措辞**两条断言；status 与长度由顶层 `invariants` 基线兜住，
  D4 与 D1 判定面不再重叠。`observation_contract` 同步声明：引用 D4 的场景，`result.text`
  须含至少 1 个可核对锚点。
- 20 张场景卡由 `rubric-v2` 迁到 `rubric-v3`（D1 5 / D2 3 / D3 2 / D4 10），台账逐条留痕；
  冻结 `BENCH-003`（rubric-v3、pass_line 4.0、20 成员、`members_hash sha256:ae511507…`）。
  `BENCH-002` 快照仍绑定 rubric-v2，历史可复现。
- 测试 261 → **263**（`test_forge` 新增 `TestRubricRetarget` 两例：dry-run 不写库且
  `--confirm` 后引用与台账都变；目标缺维度整体拒收、卡不动）。

## v0.27.0

- **基线不变量 `invariants`**：判据集顶层可声明一组断言，`report` 对每个给了 `observed`
  的场景都跑，与场景 `acceptance_ref` 指向哪一维无关。补的是“每张卡只验一维”的盲区——
  引用 D3 的卡原先只验 `recovered`，`status=blocked`、文本只有“占位”也能机检通过。
- 报告新增 `machine_invariants`（逐场景 `{rubric_ref, status, ok, failed[]}`）与
  `machine_invariant_summary`（`applicable / checked / failed / pct / unobserved`）；
  基线失败且人总分过线同样进 `machine_divergence`，条目带 `scope`（`dimension` /
  `invariant`）以区分来源。
- `invariants` 写法非法或恒真（如 `.*`）→ `report` 直接 `VALIDATION` 失败，与维度断言同口径；
  `rubrics.machine_check` 增加 `invariants` 段（`count / usable / validate_errors / vacuous`）。
- 契约：`report` 的 `returns` 补齐 `machine_*` 四字段，`REPORT_FIELD_DECLS` 补
  `machine_invariants` / `machine_invariant_summary` 声明，`machine_divergence` 元素补
  `scope`。端点/工具不变（66 / 46）。
- 禁止型断言（正则含 `(?!` / `(?<!`，语义"不得出现"）不再进逐条恒真回放：它对任意
  普通文本天然通过，判它空转会让"禁止占位"类基线无法落地；单独成组时整组回放仍判空转，
  `is_vacuous` 的 detail 以 `skipped_prohibitive` 披露被跳过的条目。
- 测试 256 → **261**（`test_forge` 新增 `TestMachineInvariants` 三例：无维度断言时基线仍跑、
  基线失败记 `scope=invariant` 分歧、恒真基线被拒）。

## v0.26.0

- **`report` 运行期恒真断言拦截**：`_machine_checks` 在 `assertion.validate` 之后调用加强版
  `assertion.is_vacuous`（整组回放 + 逐条回放，同组正常断言不再能掩盖恒真条目；`exit_code`
  成败来自外部命令，不纳入观测回放误判）；判恒真时以结构化 `VALIDATION` 拒收
  （`details.reason=vacuous_asserts`、`vacuous=true`、带 `detail.vacuous_asserts`），
  不再静默放行；`rubrics` 覆盖率同步复用加强版检测。`rubric-v2` 现有 D1/D3/D4 断言与正常
  断言组不误伤。
- **正则语义文档修正**：`assertion.py` 实际为 `re.search` 部分匹配（非 `re.fullmatch`），
  整串匹配需自带 `^...$` 锚点；同步 README、契约字段说明与 MCP 工具描述。
- **契约补字段声明**：`report` / `reports` / `rubrics` 端点新增结构化 `fields` 声明，
  补全 `scenario_evals[].observed`、`asserts`、`human_only`、`human_only_reason`、
  `observation_contract`、`machine_checks` / `machine_coverage` / `machine_divergence`
  与 `machine_check` 的类型、说明与缺失语义；OpenAPI 以 `x-sf-fields` 暴露；不扩写
  `contract.notes`（默认 `sf_contract` 保持预算），重导 `docs/api-schema.json`。
- 契约版本 0.25.0 → **0.26.0**，端点 66 / 工具 46 不变；测试 245 → **256** 全过
  （新增 `report` 恒真正则/同组恒真条目/无观测仍拒收/正常断言不误伤、`is_vacuous` 逐条与
  `exit_code` 阴性对照、README 正则语义一致、契约字段声明与落盘 api-schema 一致性断言）。

## v0.25.0

- **受审计的判据集初始化 `init-rubric`**：既有命令扩展为 `init-rubric --version rubric-vN
  [--from rubric-vM]`，并同步 CLI / HTTP `POST /api/init-rubric` / MCP `sf_init_rubric`
  （`TOOLS` 与 `TOOL_HTTP` 两处均登记）。`--version` 必填且不得与已有判据集重名，
  重名返回 `409 CONFLICT` 绝不覆盖；`--from` 可选、缺省 `rubric-v1`（初始化 `rubric-v1`
  且来源缺省时用内置默认模板）。复制来源全部结构（dimensions 权重/question/method、
  pass_rule、failure_levels、demote_rule、description）原样保留，仅把 `version` 改为
  目标版本；来源文件一字节不动。写入经项目路径单点（`SF_PROJECTS_DIR`）并追加台账
  审计（含 `rubric_version` / `source_rubric` / `evidence_ref`）；对 `_benches/` 只读快照
  的写入仍统一拒绝（结构化 `CONFLICT`）。
- **权限收紧为人专属**：`sf_init_rubric` 移入 `TOOL_GROUPS.admin`（从 `scenario_edit` 移除），
  加入 `HUMAN_ONLY_TOOLS`，MCP `annotate=human`；智能体令牌一律 `403 HUMAN_ONLY`（即使
  手改注入 admin 组）。不新增能力组、不改角色预设、不改既有 `HUMAN_ONLY_TOOLS` 项与
  审批/状态机语义。
- **契约与三端同步**：`CAPABILITIES` / `ENDPOINTS`（移入 `AGENT_ADMIN_ENDPOINTS` 并在
  OpenAPI `admin_only` 暴露）同步 `version`/`from` 入参与错误码；重导
  `docs/api-schema.json`；不扩写 `contract.notes`（默认 `sf_contract` 保持预算）。
  端点总数 66、工具总数 46 不变（`init-rubric`/`sf_init_rubric` 原已存在）；前端
  `grid.js` 初始化调用补传 `version`，`/46` 文案不变。
- 测试 240 → **245** 全过：新增复制后源判据集字节不变、目标结构仅 version 变化、
  重名 `CONFLICT`、`--version` 必填/非法版本校验、来源缺失 `NOT_FOUND`、台账审计字段、
  `_benches/` 快照写入拒绝、403 `HUMAN_ONLY`（含 `--token` 模式与 MCP HTTP）、
  三端工具数 46 与契约一致性断言；现有测试调用同步补 `--version rubric-v1`。

## v0.24.1

- **机检覆盖率区分「漏做」与「有意不机检」**：判据维度可声明 `"human_only": true`
  （可选 `human_only_reason`），`rubrics.machine_check` 增加 `judged_dimensions` /
  `human_only_dimensions`，分母改为待机检维度数；人工判读维度单列，不进分母。
  目的：让「心智负担」这类只能人判的维度不被记成缺口，而真正漏写断言的维度仍然显形。
- 端点/工具不变（66 / 46）；测试 239 → **240** 全过。

## v0.24.0

- **收敛与唤醒（只读）**：新增 `bench-trend --bench BENCH-x [--window 3] [--eps 0.10]`
  与 `GET /api/bench-trend`。按 `strategy_version` 聚合 `BENCH-x.scores.jsonl`，输出
  `series`（每版 mean_total / pass_rate / f1_count / 失败场景集）、`convergence`
  （最近 window 版 mean_total 极差 ≤ eps 且窗口内无 F1 才算收敛）、`wake_events`
  与 `recommendation`（training / guarded）。
- 四类唤醒事件：`defect_recur`（同一冻结标尺卷上同一场景 F1/F2 跨版本再现）、
  `score_regression`（较上一版下降 ≥ eps）、`unstable_rerun`（同版本重跑 span > eps）、
  `missing_observation`（报告缺失，判定不完整——不知道不等于没失败）。
- **不改状态**：`recommendation` 只是建议，不写任何状态文件、不动审批策略；
  转守护由人确认后改审批策略与巡检节奏。端点属管理员专属（智能体令牌 403
  FORBIDDEN_SCOPE），不新增 MCP 工具，工具总数仍 46。
- 端点 65 → 66。`test_forge` 新增 `TestBenchTrend`（3 例：平稳三版收敛并建议守护、
  缺陷复发+分数回退两个唤醒事件、未冻结卷 NOT_FOUND）。测试 236 → **239** 全过。

## v0.23.0

- **判据可执行**：新增 `scripts/assertion.py`（零依赖断言 DSL：`field_equals` /
  `contains` / `regex` / `exit_code`；`path` 支持 `a.b[0].c`；组内 AND；字段缺失即
  不通过；空组不通过）。写入期 `validate` 拒收恒真写法（空串 `contains`）、非法正则、
  未知 kind；运行期 `is_vacuous` 用三组「字段在、值错」的观测回放判定空转，并带阴性
  对照（弱判据不误判）。
- **`report` 执行判据**：`evidence.scenario_evals[].observed` 提供观测时，按场景
  `acceptance_ref` 指向维度的 `asserts` 机检，报告新增 `machine_checks` /
  `machine_coverage` / `machine_divergence`。未给观测记 `no_observation` 而非通过；
  机器判不过而人总分过线单列分歧。判据带非法断言时 `report` 硬失败 `VALIDATION`。
- **金丝雀 CANARY-01（判据恒真）由 known_gap 转为可检**：两类注入（非法写法 /
  合法但恒真的正则）+ 阴性对照；`known_gaps` 清空，`catch_rate` 分母由 4 项变 5 项，
  `raw_coverage` 与之相同。`rubrics` 命令新增 `machine_check` 机检覆盖率。
- 新增 `tests/test_assertion.py`（18 例）并注册；`test_forge` 新增
  `TestMachineCheck`（4 例：机检通过、机检失败记分歧、无观测不算通过、字段缺失即不通过）。
  测试 214 → **236** 全过。
- 未改协议：无新增端点与工具，端点 65、工具 46 不变。

## v0.22.0

- **时间单点（可复现前置）**：新增 `scripts/clock.py`，全仓 `datetime.now()` 一律改经
  `clock.now()`（policy / forge / server / agents / prompts / bundle 共 21 处）。设
  `SF_NOW`（ISO8601，支持 `Z` 后缀）即可冻结时间，日配额、未审配额、摩擦指标窗口、
  事件归档日期、报告与台账时间戳、令牌过期与心跳一并跟随。非法值回落真实时间并在
  stderr 提示一次，不静默失败。
- 目的：让「同一实验可原样重放」成为可断言的能力——它是不等式 `max|Δmean_total| ≤ 0.10`
  方差门的前置条件；跨天重跑旧口径下配额与窗口都会漂移。
- 新增 `tests/test_clock.py`（6 例：iso/Z 冻结、非法值回落、未设回落、全仓无裸
  `datetime.now()` 守卫、CLI `friction` 窗口跟随冻结）。测试 208 → 214 全过。
- 未改协议：无新增端点与工具，工具总数 46、端点 65 不变。

## v0.21.0

- **标尺卷运行与出分（改造一 4b）**：新增人专属 CLI `bench-run` / `bench-score`、HTTP
  `POST /api/bench-run` / `POST /api/bench-score` 与 MCP 工具 `sf_bench_run` /
  `sf_bench_score`（admin 能力组，annotate=human，列入 `HUMAN_ONLY_TOOLS`；智能体令牌
  一律 403 `HUMAN_ONLY`）。同步 `CAPABILITIES` / `ENDPOINTS` / `AGENT_ADMIN_ENDPOINTS`，
  MCP 工具总数 44→46（43 业务 + 3 元工具），端点 63→65；重导 `docs/api-schema.json`；
  不扩写 `contract.notes`（默认 `sf_contract` 保持 10KB 预算）；前端 `/44` 文案改 `/46`。
- **`bench-run`**：三端一律传 `--project <活项目>`（快照路径由 `bench/BENCH-xxx.json`
  清单派生 `_benches/BENCH-xxx-<base_project>/`，不传 `_bench-*` 项目名）；校验清单存在、
  快照完整且 `members_hash` 与内容一致；成员取自清单 `members`，生成 `build_mode=bench`
  的一次性 suite（记录 `bench_ref` / `bench_repeat` / `snapshot_project`），绕开
  `build-suite` 未关闭等价卷 `CONFLICT` 与 `custom-suite` 30 分钟确认限制；返回
  `suite_id` / `snapshot_project` / `bench_ref` / `repeat`；只新增活项目 `suites/` 记录，
  不写台账、不改活库场景/画像/判据/网格与只读快照。
- **`bench-score`**：先重算快照 `members_hash`（成员卡内容 + 判据集文件）与清单比对，
  不一致直接结构化 `CONFLICT` 拒收（`details.reason=members_hash_mismatch`）；从对应报告
  `RPT-DM-<suite_id>.json` 读取 `bench_ref` / `strategy_version` 坐标与 `scenario_evals`，
  `bench_ref` 非空而 `strategy_version` 为空拒绝（`VALIDATION`），评分场景须覆盖清单
  `members`。行字段 `run_at/bench_ref/strategy_version/agent_id/suite_id/repeat/mean_total/
  pass_rate/f1_count/by_dimension`（另 `via`；字段名不用 `policy_version`）；`pass_rate`
  口径写死为「`total ≥ 清单 pass_line` 且 `failure_levels` 不含 rubric
  `pass_rule.forbidden_levels`（默认 F1/F2）的场景占比」，`mean_total`（均值，保留 2 位）、
  `f1_count`、`by_dimension`（列均值，保留 2 位）与报告 `scenario_evals` 同源。
  `BENCH-xxx.scores.jsonl` 幂等追加，唯一键
  `(bench_ref, strategy_version, agent_id, suite_id, repeat)` 重复调用不产生重复行；
  同策略两跑可用不同 `suite_id` 或 `repeat` 形成独立行，并输出方差门
  （同 `bench_ref+strategy_version` 至少两跑，`max |mean_total 差| ≤ 0.10` 为稳定）。
  报告已有 `agent_id` 时 `strategy_version` 仅取令牌映射坐标，显式 `--strategy-version`
  被拒；仅本机管理员在报告无 `agent_id` 时可用其兜底，行内 `via=cli` 留痕。
- 测试 208 用例（新增 `bench-run` 防重绕过与只读/活库保护、`members_hash` 篡改拒收、
  报告坐标非空约束、`scores.jsonl` 幂等与方差门、CLI 兜底 `via=cli`、403 HUMAN_ONLY、
  三端工具数 46 与契约一致性断言）全过。

## v0.20.0

- **标尺卷存储与冻结（改造一 4a）**：新增人专属 CLI `bench-freeze`、HTTP
  `POST /api/bench-freeze` 与 MCP 工具 `sf_bench_freeze`（admin 能力组，annotate=human，
  列入 `HUMAN_ONLY_TOOLS`；智能体令牌一律 403 `HUMAN_ONLY`）。同步 `CAPABILITIES` /
  `ENDPOINTS` / `AGENT_ADMIN_ENDPOINTS`，MCP 工具总数 43→44（41 业务 + 3 元工具），
  重导 `docs/api-schema.json`；不扩写 `contract.notes`（默认 `sf_contract` 保持 10KB 预算）。
- **路径单点与统一口径**：`paths.py` 新增 `benches_dir()` / `project_bench_dir()` /
  `bench_manifest_file()` / `bench_scores_file()` / `bench_snapshot_dir()`。冻结清单
  `BENCH-xxx.json` 与评分台账 `BENCH-xxx.scores.jsonl` 落 `<数据根>/<活项目>/bench/`；
  完整可运行只读快照副本落 `<数据根>/_benches/<bench_id>-<base_project>/`（含 grid.json、
  personas/、rubrics/、suite-rules.json、scenarios/ 等）。CLI/HTTP/MCP 一律传
  `--project <活项目>`，由清单派生快照路径，不传 `_benches/` 项目名。
- **冻结清单与只读保护**：清单字段 `bench_id / base_project / frozen_at / frozen_by /
  note / rubric_ref / pass_line / members / members_hash`；`members_hash` 确定性覆盖
  成员卡内容、判据集文件与卷面判据参数。卷号只增不改，已存在卷号再次冻结返回
  `409 CONFLICT`，绝不覆盖；冻结不改活库业务文件。`_benches/` 快照在 Project 层统一入口
  拒绝任何写操作（`propose` / `approve` / `update-*` / `delete-*` / `set-grid` /
  `bench-freeze` 等返回结构化 `CONFLICT`），只读命令可用；继续被 `list_projects()`、
  `/health` 与绕行巡检排除。本阶段只做 4a 存储与冻结，不做 bench-run / bench-score（4b）。
- 契约升 0.20.0（端点 63、MCP 工具 44），README 增「标尺卷存储与冻结（4a）」、同步
  `/44` 前端文案与本阶段测试计数；测试 201 用例（新增冻结副本完整性/`members_hash`
  对成员卡与判据集敏感/重复冻结 CONFLICT/副本写操作被拒/活库不受影响/三端工具数与
  403 HUMAN_ONLY 断言）全过。

## v0.19.0

- **金丝雀缺陷巡检（改造三 3c）**：新增人专属 CLI `canary`、HTTP
  `POST /api/canary`（兼容 `GET`）与 MCP 工具 `sf_canary`（admin 组，annotate=human，
  加入 `HUMAN_ONLY_TOOLS`；智能体令牌一律 403 `HUMAN_ONLY`）；同步 `CAPABILITIES` /
  `ENDPOINTS` / `AGENT_ADMIN_ENDPOINTS`，MCP 工具总数 42→43（40 业务 + 3 元工具），
  重导 `docs/api-schema.json`；不扩写 `contract.notes`（默认 `sf_contract` 保持 10KB 预算）。
- **一次性临时副本隔离**：巡检把目标项目复制到临时根（经 `SF_PROJECTS_DIR` 单点解析，
  子进程跑完即清理），缺陷注入只在副本内，不改动活库/默认项目/台账/提案；结果写
  `<项目>/bench/CANARY-RESULT.json`（`bench/` 从绕行业务文件扫描排除），不污染业务数据。
- **五项金丝雀诚实口径**：
  - CANARY-01（判据恒真）属方案排除的独立工作项，登记 `known_gaps`，不伪造检测；
    `catch_rate` 只按可检项（CANARY-02..05）计算，同时输出 `raw_coverage`（4/5=0.8），
    不声称整体 100%；门禁 `gate.passed` 只看可检项。
  - CANARY-03（失败模式写成结果描述）新增可解释提案校验规则：拒绝结论式/结果式表述
    （如「预期结果未达成/任务失败/体验不好」），要求描述可观察失败现象；覆盖
    `new_scenario` / `update_scenario` / `append_failure_mode`，不误伤现有正常提案。
  - CANARY-04（判据引用不存在维度）与 CANARY-05（相似度 ≥ 0.6）按仓库真实校验路径
    注入并判定，如实标注生效路径：CANARY-04 由 `report` + `assisted_policy` 捕获
    （human `propose` 未拦截），CANARY-05 仅在 `assisted_policy` 生效（human `propose`
    不去重）；不虚报覆盖。
- 测试 194 用例（新增 CANARY-03 校验/不误伤、临时副本不污染活库、catch_rate 与
  known_gaps 口径、HUMAN_ONLY 403、三端工具数与契约一致性断言）全过。

## v0.18.0

- **四项摩擦指标聚合（改造三 3b）**：新增 CLI 子命令 `friction` 与管理员端点
  `GET /api/friction`（加入 `AGENT_ADMIN_ENDPOINTS`，仅控制台/本机 CLI；智能体令牌
  403 `FORBIDDEN_SCOPE`）。全部从归档事件与台账既有字段计算，默认 30 天窗口
  （`--days` / `days=`）：
  - 错误率 = `(fail + denied) / calls`；
  - 调用密度 = 同一 `run_id` 内 `calls ÷ 该 run_id 的台账业务事件数`（仅统计带
    `run_id` 的 run；分母为同窗口该 run 的全部台账条目，分母为 0 的 run 不参与聚合）；
  - 自省返工率 = 「取全量契约（无 endpoint，且 section 为空或 all）后又按
    `endpoint=` 单取」的次数 ÷ 取契约次数；
  - 绕行率 = 归档 `op=suspect_offbook` 事件数 ÷ 成功写调用数；仅由管理员显式
    `friction --check-offbook` / `GET /api/friction?offbook=1` 触发巡检并写归档，
    绝不在免鉴权 `/api/health` 中执行。
- **绕行巡检去噪**：基线水位存数据根 `_offbook_state.json`（经 `paths.py`），
  默认 5 分钟 grace 窗口（`--grace-seconds` 可调）；只 `stat` 项目业务文件 mtime，
  不读文件内容；排除 `_events`/`_benches` 等运行时目录、隐藏/原子写 tmp 文件、
  目录项；成功写事件（智能体写工具 + 人审/管理写端点）与台账条目可解释变更，
  覆盖 CLI 写路径；命中不一致追加一条 `op=suspect_offbook` 归档事件。
- 自省可观测：`/api/contract` 调用经服务端中间件记录事件（任意有效智能体令牌可拉取
  契约，不绑定项目 scope），事件保留可选 `section`/`endpoint` 字段。不新增 MCP 工具，
  不改 `CAPABILITIES` / `TOOL_GROUPS` / `HUMAN_ONLY_TOOLS` / 角色预设，不扩写
  `contract.notes`（默认 `sf_contract` 保持 10KB 预算）；`ENDPOINTS` 登记
  `/api/friction` 并重导 `docs/api-schema.json`；契约升 0.18.0。
- 测试 188 用例（新增四项公式与 30 天窗口、绕行基线去噪/不读正文/grace 与写调用
  抑制、管理员端点权限、契约一致性断言）全过。

## v0.17.0

- **报告带坐标（改造二 2a+2b）**：`RPT-DM-<suite_id>.json` 顶层新增可选坐标
  `bench_ref` 与 `strategy_version`（缺省 null，时间复用 `evaluated_at`，不引入
  `run_at`，`scenario_evals` 原样不动）；旧报告缺字段读取兼容，`reports` /
  `demands` 摘要与单卡全文透出坐标。`bench_ref` 非空而 `strategy_version` 为空时
  返回 `VALIDATION`。
- **策略版本由令牌映射**：`_agents.json` 条目新增可选 `strategy_version`（字符串或
  null，由人维护；与审批策略整数 `policy_version` 严格区分），create/update 校验
  并脱敏透出；服务端鉴权经 `SF_ACTOR_JSON` 注入，`forge.py actor_context()` 白名单
  同步加入；`cmd_report` 只取服务端注入值，不信任载荷里的 `actor` /
  `strategy_version`，防止评估者伪造。
- 契约升 0.17.0：同步 `agents-create` / `agents-update` 字段与
  `report` / `reports` / `demands` 返回声明，重导 `docs/api-schema.json`；
  默认 `sf_contract` 仍不返回端点明细（保持 10KB 预算）。不新增端点/工具/能力组，
  不改事件端点字段、角色预设、HUMAN_ONLY 与审批/状态机语义。
- **事件日志按日归档 + 内部目录误计修复（改造三 3a，内部）**：新事件写入
  `SF_PROJECTS_DIR/_events/YYYY-MM-DD.jsonl`，单日分片超 64MB 追加切到 `-02`、`-03`…
  保留 180 天并在读/写时惰性清理；追加与切分带线程锁 + 文件锁；旧版
  `_agent_events.jsonl` 与 `.1` 继续读取汇总且不参与清理；事件结构原样，仅为后续
  自省返工率透传可选 `section`/`endpoint`。`forge.list_projects()` 与 `/health`
  `project_count` 只计含 `grid.json` 的项目目录，排除 `_events`、`_benches` 等内部目录。
  不改契约端点/能力矩阵/MCP 工具与版本号。
- 测试 181 用例（新增旧报告兼容、坐标写入与透出、bench 缺版本 VALIDATION、
  令牌映射防载荷伪造、红线快照；事件归档迁移/并发/清理/兼容与目录口径断言）全过。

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
