#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""contract.py — Scenario Forge 接入契约单点定义（纯数据，零依赖）。

三端（forge.py CLI / server.py HTTP / mcp-server.py MCP）共用同一份定义：
  错误码 ENCOD → HTTP 状态映射；枚举 ENUMS；状态机 STATE_MACHINES；
  提案 op 分变体 PROPOSAL_OPS；业务能力 CAPABILITIES（三端矩阵）；端点 ENDPOINTS。

契约即代码：改能力先改这里，三端与测试都从本文件取，避免多处漂移。
导出：python3 scripts/forge.py contract [--out docs/api-schema.json]
"""

VERSION = "0.36.0"
CONTRACT_VERSION = "1.0"
PROTOCOL = ("HTTP/JSON + CLI(JSON) + MCP stdio JSON-RPC 2.0 "
            "+ MCP Streamable HTTP（POST /mcp，远程接入）")

# ---------------------------------------------------------------- 错误码

ERROR_CODES = {
    "MISSING_FIELD": {"http": 400, "desc": "缺少必填参数/字段，details.missing 给出缺失项"},
    "VALIDATION": {"http": 400, "desc": "参数格式或业务规则校验未通过，details 给出修正提示"},
    "NOT_FOUND": {"http": 404, "desc": "项目/场景/提案/需求卡/场景集/路径不存在"},
    "CONFLICT": {"http": 409, "desc": "状态冲突：重复提交、重复批准、已终态、被引用不可删、存在未关闭等价场景集（details 带 existing_suite_id/existing_status/fingerprint）"},
    "UNAUTHORIZED": {"http": 401, "desc": "未提供凭据或凭据无效：令牌缺失/停用/过期/轮换后失效；开启 --token 时无凭据访问"},
    "FORBIDDEN_SCOPE": {"http": 403, "desc": "智能体越权：目标项目不在其 scope，或工具所属能力组未被授予（details 给出 project/allowed）"},
    "HUMAN_ONLY": {"http": 403, "desc": "人专属操作（审批、删除项目/画像/需求卡），任何令牌均不可调用，须人在控制台执行"},
    "TIMEOUT": {"http": 504, "desc": "forge 子进程超时（批量操作建议拆小）"},
    "UNKNOWN": {"http": 500, "desc": "未分类内部错误"},
}

ERROR_ENVELOPE = (
    '{"error": {"code": "<ERROR_CODE>", "message": "<人类可读>", '
    '"details": {...}}}'
)

# ---------------------------------------------------------------- 枚举

ENUMS = {
    "scenario_status": {
        "candidate": "候选：已提出待验证",
        "active": "活跃：已批准在库，可被组卷",
        "covered": "已覆盖：当前轮已通过评估",
        "deprecated": "已淘汰：软删除，仍可查不可组卷",
    },
    "proposal_op": {
        "new_scenario": "新建场景卡（默认人批准；项目授权 assisted 且硬条件满足时自动生效）",
        "append_failure_mode": "追加失败模式（低影响，规则内置自动生效）",
        "update_scenario": "修改场景卡可改字段（需人批准）",
        "delete_scenario": "物理删除场景（需人批准，id 永不复用，永不自动）",
        "status_change": "改场景状态（需人批准，永不自动）",
        "merge": "合并到目标场景（需人批准，永不自动）",
        "deprecate": "软淘汰（需人批准，永不自动）",
    },
    "approval_mode": {
        "human": "人审（默认）：提案一律待审，approve/reject 仅人能调用",
        "assisted": "受控自动：项目授权后，仅 policy 允许的 op 在硬条件与配额内自动生效",
    },
    "demand_status": {
        "derived": "已派生：场景集取出等待领取",
        "claimed": "已领取：开发智能体认领",
        "delivered": "已交付：等待评估",
        "evaluated": "已评估：终态",
    },
    "suite_status": {
        "built": "已组卷：成员冻结，等待派生",
        "consumed": "已派生：需求卡已生成",
        "closed": "已关轮：评估结论已回写",
    },
    "proposal_status": {
        "pending": "待审：等人批准",
        "auto_approved": "自动生效：命中规则白名单（auto:rule）或项目审批策略（auto:policy-vN）",
        "approved": "已批准",
        "rejected": "已驳回",
    },
    "failure_level": {
        "F1": "阻断：立即打回开发",
        "F2": "显著受损：打回开发",
        "F3": "体验瑕疵：累积 2 次以上才打回",
        "F4": "潜在风险：只回写 failure_modes",
    },
    "rubric_dimension": {
        "D1": "可完成性（权重 0.3）",
        "D2": "完成效率（0.2）",
        "D3": "容错与恢复（0.2）",
        "D4": "结果可信（0.2）",
        "D5": "心智负担（0.1）",
    },
    "error_code": {k: v["desc"] for k, v in ERROR_CODES.items()},
}

# ---------------------------------------------------------------- 状态机

STATE_MACHINES = {
    "scenario": {
        "description": "场景卡生命周期。批准动作即升格闸门：candidate → active。",
        "initial": "candidate",
        "terminal": ["deprecated"],
        "transitions": [
            {"from": "candidate", "to": "active", "trigger": "approve(new_scenario)",
             "note": "人批准即升格，无需额外 status_change"},
            {"from": "active", "to": "covered", "trigger": "status_change 提案",
             "note": "当前轮评估通过后标记"},
            {"from": "covered", "to": "active", "trigger": "status_change 提案"},
            {"from": "active", "to": "deprecated", "trigger": "deprecate / merge 提案"},
            {"from": "covered", "to": "deprecated", "trigger": "deprecate / merge 提案"},
        ],
    },
    "demand": {
        "description": "需求卡流转：一次只能前进一站，不可回退；actor 必填。",
        "initial": "derived",
        "terminal": ["evaluated"],
        "transitions": [
            {"from": "derived", "to": "claimed", "trigger": "demand-status --actor"},
            {"from": "claimed", "to": "delivered", "trigger": "demand-status --actor"},
            {"from": "delivered", "to": "evaluated", "trigger": "demand-status --actor"},
        ],
    },
    "suite": {
        "description": "场景集：组卷后成员冻结；built 与 consumed 均可关轮。",
        "initial": "built",
        "terminal": ["closed"],
        "transitions": [
            {"from": "built", "to": "consumed", "trigger": "derive"},
            {"from": "built", "to": "closed", "trigger": "close-suite"},
            {"from": "consumed", "to": "closed", "trigger": "close-suite"},
        ],
    },
    "proposal": {
        "description": "提案：append_failure_mode 命中规则白名单即转 auto_approved；"
                       "new_scenario 在项目授权 assisted 且审批策略硬条件/配额满足时同样转 auto_approved"
                       "（approval=auto:policy-vN）；其余一律 pending 等人批准。",
        "initial": "pending",
        "terminal": ["approved", "rejected", "auto_approved"],
        "transitions": [
            {"from": "pending", "to": "approved", "trigger": "approve（人）"},
            {"from": "pending", "to": "rejected", "trigger": "reject（人，理由必填）"},
            {"from": "pending", "to": "auto_approved",
             "trigger": "propose 命中 suite-rules.auto_approve_low_impact（auto:rule）"},
            {"from": "pending", "to": "auto_approved",
             "trigger": "propose 命中项目 approval-policy 硬条件与配额（auto:policy-vN）"},
        ],
    },
}

# ---------------------------------------------------------------- 提案 op 分变体

def _s(desc, typ="string", required=True, example=None):
    d = {"type": typ, "required": required, "desc": desc}
    if example is not None:
        d["example"] = example
    return d


PROPOSAL_OPS = {
    "new_scenario": {
        "summary": "新建场景卡（七字段齐备才收）",
        "approval": "human | auto_policy（项目授权 assisted 且硬条件+配额满足时自动生效）",
        "required": ["scenario"],
        "optional": ["proposed_by", "reason", "client_ref"],
        "example": {
            "op": "new_scenario", "proposed_by": "scenario-agent",
            "reason": "覆盖画像 P-001 的核心任务",
            "scenario": {
                "id": "SC-018", "persona_anchor": "P-001",
                "task": "首次配置数据源", "expected_outcome": "10 分钟内完成且无需查文档",
                "failure_modes": ["术语不解释导致卡住"],
                "acceptance_ref": "rubric-v1#D1", "status": "candidate",
                "task_axis": "T1",
            },
        },
        "fields": {
            "scenario.id": _s("场景编号，SC-NNN，永不复用", example="SC-018"),
            "scenario.persona_anchor": _s("画像编号，须在画像库中", example="P-001"),
            "scenario.task": _s("任务描述"),
            "scenario.expected_outcome": _s("预期结果（可判定的验收口径）"),
            "scenario.failure_modes": _s("失败模式清单（每条须描述可观察失败现象，"
                                         "拒绝结论式/结果式表述如“预期结果未达成”）", typ="array"),
            "scenario.acceptance_ref": _s("判据引用 rubric-vX#Dn", example="rubric-v1#D1"),
            "scenario.status": _s("candidate/active 等，枚举见 enums.scenario_status"),
            "scenario.task_axis": _s("任务轴 id，如 T1", required=False),
            "scenario.thresholds": _s("题面参数（不是判据）：max_steps / max_elapsed_s，"
                                      "非负数值；report 机检时投影到 observed.expect.* 供 "
                                      "field_lte 的 limit_path 取用", typ="object",
                                      required=False, example={"max_steps": 12}),
        },
    },
    "append_failure_mode": {
        "summary": "追加失败模式（低影响，规则内置自动生效）",
        "approval": "auto（命中 auto_approve_low_impact 即生效）",
        "required": ["scenario_id", "failure_mode"],
        "optional": ["evidence_ref", "proposed_by", "reason", "client_ref"],
        "example": {"op": "append_failure_mode", "scenario_id": "SC-001",
                    "failure_mode": "保存后刷新丢失草稿", "evidence_ref": "EV-007"},
        "fields": {
            "scenario_id": _s("场景编号", example="SC-001"),
            "failure_mode": _s("新增失败模式文本"),
            "evidence_ref": _s("证据引用（台账/评估证据编号）", required=False),
        },
    },
    "update_scenario": {
        "summary": "修改场景卡（仅可改字段，id/status 不可改）",
        "approval": "human",
        "required": ["scenario_id", "changes"],
        "optional": ["proposed_by", "reason", "client_ref"],
        "example": {"op": "update_scenario", "scenario_id": "SC-001",
                    "changes": {"expected_outcome": "8 分钟内完成"},
                    "reason": "验收口径收紧"},
        "fields": {
            "scenario_id": _s("场景编号", example="SC-001"),
            "changes.task": _s("任务描述", required=False),
            "changes.expected_outcome": _s("预期结果", required=False),
            "changes.failure_modes": _s("失败模式清单", typ="array", required=False),
            "changes.acceptance_ref": _s("判据引用", required=False),
            "changes.persona_anchor": _s("画像编号（改后可重挂网格）", required=False),
            "changes.task_axis": _s("任务轴 id", required=False),
            "changes.thresholds": _s("题面阈值（max_steps / max_elapsed_s，非负数值）",
                                     typ="object", required=False),
        },
    },
    "delete_scenario": {
        "summary": "物理删除场景（被未关闭场景集引用时拒删；id 永不复用）",
        "approval": "human",
        "required": ["scenario_id"],
        "optional": ["proposed_by", "reason", "client_ref"],
        "example": {"op": "delete_scenario", "scenario_id": "SC-009",
                    "reason": "与 SC-011 重复"},
        "fields": {"scenario_id": _s("场景编号", example="SC-009")},
    },
    "status_change": {
        "summary": "改场景状态（取值见 enums.scenario_status）",
        "approval": "human",
        "required": ["scenario_id", "new_status"],
        "optional": ["proposed_by", "reason", "evidence_ref", "client_ref"],
        "example": {"op": "status_change", "scenario_id": "SC-001",
                    "new_status": "covered", "evidence_ref": "SUITE-20261221-01"},
        "fields": {
            "scenario_id": _s("场景编号", example="SC-001"),
            "new_status": _s("目标状态", example="covered"),
            "evidence_ref": _s("证据引用", required=False),
        },
    },
    "merge": {
        "summary": "合并到目标场景（源场景转 deprecated 并记 merged_into）",
        "approval": "human",
        "required": ["scenario_id", "target_scenario_id"],
        "optional": ["proposed_by", "reason", "evidence_ref", "client_ref"],
        "example": {"op": "merge", "scenario_id": "SC-009",
                    "target_scenario_id": "SC-011", "reason": "同义场景合并"},
        "fields": {
            "scenario_id": _s("源场景编号", example="SC-009"),
            "target_scenario_id": _s("目标场景编号（不能与源相同）", example="SC-011"),
        },
    },
    "converge": {
        "summary": "收敛建议落成决策：把 bench-trend 的判定转成待人批准的守护状态（只写 gate，不碰活库）",
        "approval": "human（不进规则白名单；项目策略需显式开启该 op）",
        "required": ["bench", "mode", "basis"],
        "optional": ["strategy_version", "proposed_by", "reason", "client_ref"],
        "example": {"op": "converge", "bench": "BENCH-006", "mode": "guarded",
                    "strategy_version": "v3",
                    "basis": "最近 3 版极差 0.05 ≤ eps 0.10，窗口内无 F1",
                    "reason": "收敛后转守护，按变更事件唤醒"},
        "fields": {
            "bench": _s("标尺卷编号，须在活项目 bench/ 中存在", example="BENCH-006"),
            "mode": {"type": "string", "required": True,
                     "desc": "guarded=转守护 / training=继续训练",
                     "enum": ["guarded", "training"]},
            "basis": _s("依据，须引用 trend 的收敛窗口/极差/唤醒事件"),
            "strategy_version": _s("本次判定针对的策略版本（可选）"),
        },
        "note": "批准后只写 projects/<项目>/bench/<卷>.gate.json 与台账 converge_decided，"
                "不改场景/画像/判据——门控扩到「这版资产够不够好」，但活库写入入口不增加",
    },
    "deprecate": {
        "summary": "软淘汰（状态置 deprecated，保留可查）",
        "approval": "human",
        "required": ["scenario_id"],
        "optional": ["proposed_by", "reason", "evidence_ref", "client_ref"],
        "example": {"op": "deprecate", "scenario_id": "SC-003", "reason": "画像下线"},
        "fields": {"scenario_id": _s("场景编号", example="SC-003")},
    },
}

PROPOSAL_ENVELOPE = {
    "op": _s("提案类型，枚举见 enums.proposal_op"),
    "proposed_by": _s("提交者标识（智能体名/人）", required=False, example="scenario-agent"),
    "reason": _s("提案理由（审核可见）", required=False),
    "client_ref": _s("客户端幂等键：同键重复提交返回已有提案", required=False,
                     example="run-20261222-01"),
}

# ---------------------------------------------------------------- 判据机检字段声明
# 结构化字段说明（类型 + 缺失语义）承载在端点 fields 中，不写进 contract.notes，
# 以保持默认 sf_contract 的上下文预算。

REPORT_FIELD_DECLS = {
    "scenario_evals[].observed": {
        "type": "object", "required": False,
        "desc": "evidence.scenario_evals[].observed 观测对象（可选）；断言 path（a.b[0].c）"
                "从中取值，字段缺失即不通过。归档报告会剥离 observed，仅保留在台账 "
                "evidence_ref。",
        "missing": "未提供或非对象 → 该场景 machine_checks.status=no_observation、"
                   "ok=null，计入 machine_coverage.unobserved，不算通过；归档报告 "
                   "scenario_evals 不含 observed 为正常保留策略。",
    },
    "machine_checks": {
        "type": "object", "required": False,
        "desc": "逐场景机检结果映射 {scenario_id: {rubric_ref, status: "
                "checked|no_observation, ok: bool|null, failed: [{assert, reason}]}}；"
                "仅 acceptance_ref 指向带 asserts 维度的场景有键。场景卡声明 thresholds "
                "时，机检前会把阈值投影到 observed.expect.*（深拷贝，不改原始观测）。"
                "判分输入（acceptance_ref/thresholds）随需求卡派生冻结，report 不回读活库。",
        "missing": "旧报告可能缺失或为 null；场景键缺失表示该场景未声明可机检断言"
                   "（不是通过）；status=no_observation 时 ok=null。",
    },
    "machine_coverage": {
        "type": "object", "required": False,
        "desc": "机检覆盖 {dims_with_asserts: integer, dims_checked: integer, "
                "pct: number|null, unobserved: [scenario_id]}，按场景评估行统计；"
                "pct = dims_checked / dims_with_asserts × 100（保留 1 位）。",
        "missing": "旧报告可能缺失或为 null；dims_with_asserts=0 时 pct=null；"
                   "无 observed 的场景计入 unobserved，不算 checked。",
    },
    "machine_invariants": {
        "type": "object", "required": False,
        "desc": "基线不变量机检结果 {scenario_id: {rubric_ref: '<ver>#invariants', "
                "status: checked|no_observation, ok: bool|null, failed: [...]}}；判据集顶层 "
                "invariants 对每个给了 observed 的场景都跑，与 acceptance_ref 指向哪一维无关。",
        "missing": "判据集未声明 invariants 或旧报告 → 缺失/null；键缺失表示该场景未参与基线机检"
                   "（不是通过）。",
    },
    "machine_invariant_summary": {
        "type": "object", "required": False,
        "desc": "基线不变量汇总 {applicable, checked, failed, pct, unobserved}；"
                "pct = checked / applicable × 100（applicable=0 时 null）。",
        "missing": "判据集未声明 invariants 或旧报告 → 缺失/null。",
    },
    "machine_divergence": {
        "type": "array", "required": False,
        "desc": "机器判不通过但人给总分已过 pass_rule.min_total 的分歧数组，元素为 "
                "{scenario_id, rubric_ref, scope: dimension|invariant, human_total, "
                "pass_line, machine_failed}。",
        "missing": "旧报告可能缺失或为 null；空数组表示无分歧。",
    },
}

RUBRIC_FIELD_DECLS = {
    "observation_contract": {
        "type": "object", "required": False,
        "desc": "判据集可选的观测契约（字段/类型/必填条件/缺失语义），约定评估方如何产出 "
                "evidence.scenario_evals[].observed；当前 report 只透传存储，不强制校验其结构。",
        "missing": "缺失表示该判据集未声明正式观测契约，不影响 report 机检；"
                   "字段语义以该判据集自带说明为准。",
    },
    "dimensions[].asserts": {
        "type": "array", "required": False,
        "desc": "维度级可执行断言数组（组内 AND；原子 kind：field_equals / contains / "
                "regex / exit_code / field_lte / field_gte）；写入/运行期 validate 拒收"
                "空串 contains、非法正则、未知 kind、阈值写法冲突（value 与 limit_path "
                "只能二选一、path 与 limit_path 相同即恒真）、非数值阈值；regex 为 "
                "re.search 部分匹配语义，整串匹配须自带 ^...$ 锚点。field_lte/field_gte "
                "的阈值可写死 value，或用 limit_path 从同一份观测取（如场景卡 thresholds "
                "投影到 expect.max_steps）；值或阈值非数值即不通过。",
        "missing": "缺失或空数组=该维度声明为不机检（计入覆盖率缺口）；"
                   "运行期 report 判非法或恒真（is_vacuous）时以 VALIDATION 拒收。",
    },
    "dimensions[].human_only": {
        "type": "boolean", "required": False,
        "desc": "维度是否声明为人工判读（true 时单列 human_only_dimensions，不进机检分母）。",
        "missing": "缺失/false 视为待机检维度，计入 machine_check 分母。",
    },
    "dimensions[].human_only_reason": {
        "type": "string", "required": False,
        "desc": "声明 human_only=true 时的可读理由，用于说明为何有意不机检。",
        "missing": "缺失时 machine_check 维度 reason 回落为「声明为人工判读」。",
    },
    "machine_check": {
        "type": "object", "required": False,
        "desc": "rubrics 返回的机检覆盖映射 {rubric_version: {dimensions: {Dn: "
                "{assertable: bool, asserts: integer, human_only: bool, reason?, "
                "validate_errors?, vacuous?}}, judged_dimensions: integer, "
                "human_only_dimensions: integer, machine_checkable_pct: number|null}}。",
        "missing": "空判据集或无维度时该版本值为 null；非 human_only 且无 asserts "
                   "的维度在 dimensions 中标 reason=无可执行断言。",
    },
}

# ---------------------------------------------------------------- 端点/能力

def _q(*names):
    return {n: {"type": "string", "required": False} for n in names}


Q_PROJECT = {"project": {"type": "string", "required": False,
                         "desc": "项目名，缺省 default"}}


def _page_query(default_limit=20):
    """统一分页查询参数声明：limit/offset 均为可选整数。"""
    return {
        "limit": {"type": "integer", "required": False,
                  "desc": f"返回条数（默认 {default_limit}，上限 500，超限夹紧并回传实际 limit）"},
        "offset": {"type": "integer", "required": False,
                   "desc": "跳过的条数，缺省 0"},
    }


# 三端能力矩阵：capability → (cli 子命令, http method+path, mcp 工具)
CAPABILITIES = [
    ("projects", "projects", "GET /api/projects", "sf_projects"),
    ("stats", "stats", "GET /api/stats", "sf_stats"),
    ("check", "check", "GET /api/check", "sf_check"),
    ("canary", "canary", "POST /api/canary", "sf_canary"),
    ("bench-freeze", "bench-freeze", "POST /api/bench-freeze", "sf_bench_freeze"),
    ("bench-run", "bench-run", "POST /api/bench-run", "sf_bench_run"),
    ("bench-score", "bench-score", "POST /api/bench-score", "sf_bench_score"),
    ("bench-catch", "bench-catch", "POST /api/bench-catch", "sf_bench_catch"),
    ("bench-list", "bench-list", "GET /api/benches", "sf_bench_list"),
    ("canary-result", "canary-result", "GET /api/canary-result", "sf_canary_result"),
    ("list", "list", "GET /api/scenarios", "sf_list_scenarios"),
    ("scenario-detail", "scenario-detail", "GET /api/scenario-detail", "sf_scenario_detail"),
    ("personas", "personas", "GET /api/personas", "sf_personas"),
    ("grid", "grid", "GET /api/grid", "sf_grid"),
    ("suite-detail", "suite-detail", "GET /api/suite-detail", "sf_suite_detail"),
    ("suites", "suites", "GET /api/suites", "sf_suites"),
    ("ledger", "ledger", "GET /api/ledger", "sf_ledger"),
    ("pending", "pending", "GET /api/pending", "sf_pending"),
    ("demands", "demands", "GET /api/demands", "sf_demands"),
    ("reports", "reports", "GET /api/reports", "sf_reports"),
    ("demand-detail", "demand-detail", "GET /api/demand-detail", "sf_demand_detail"),
    ("delete-demand", "delete-demand", "POST /api/delete-demand", "sf_delete_demand"),
    ("propose", "propose", "POST /api/propose", "sf_propose"),
    ("approve", "approve", "POST /api/approve", "sf_approve"),
    ("reject", "reject", "POST /api/reject", "sf_reject"),
    ("build-suite", "build-suite", "POST /api/build-suite", "sf_build_suite"),
    ("custom-suite", "custom-suite", "POST /api/custom-suite", "sf_custom_suite"),
    ("derive", "derive", "POST /api/derive", "sf_derive"),
    ("demand-status", "demand-status", "POST /api/demand-status", "sf_demand_status"),
    ("report", "report", "POST /api/report", "sf_report"),
    ("close-suite", "close-suite", "POST /api/close-suite", "sf_close_suite"),
    ("add-persona", "add-persona", "POST /api/add-persona", "sf_add_persona"),
    ("update-persona", "update-persona", "POST /api/update-persona", "sf_update_persona"),
    ("delete-persona", "delete-persona", "POST /api/delete-persona", "sf_delete_persona"),
    ("set-grid", "set-grid", "POST /api/set-grid", "sf_set_grid"),
    ("init-rubric", "init-rubric", "POST /api/init-rubric", "sf_init_rubric"),
    ("rubrics", "rubrics", "GET /api/rubrics", "sf_rubrics"),
    ("new-project", "new-project", "POST /api/new-project", "sf_new_project"),
    ("export-project", "export-project", "GET /api/projects/export", "sf_export_project"),
    ("import-project", "import-project", "POST /api/projects/import", "sf_import_project"),
    ("rename-project", "rename-project", "POST /api/rename-project", "sf_rename_project"),
    ("delete-project", "delete-project", "POST /api/delete-project", "sf_delete_project"),
    ("contract", "contract", "GET /api/contract", "sf_contract"),
    ("enums", "enums", "GET /api/enums", "sf_enums"),
    ("approval-policy", "approval-policy", "GET /api/approval-policy", "sf_approval_policy"),
    ("set-approval-policy", "set-approval-policy", "POST /api/set-approval-policy",
     "sf_set_approval_policy"),
]

# ---------------------------------------------------------------- 智能体能力组
# 能力组 → 工具集合：智能体令牌按「项目 × 能力组」授权（scopes）
TOOL_GROUPS = {
    "read": [
        "sf_contract", "sf_enums", "sf_projects", "sf_stats", "sf_check",
        "sf_list_scenarios", "sf_scenario_detail", "sf_demand_detail",
        "sf_personas", "sf_grid", "sf_suite_detail", "sf_suites", "sf_ledger",
        "sf_pending", "sf_demands", "sf_reports", "sf_rubrics",
        "sf_approval_policy", "sf_canary_result",
    ],
    "scenario_edit": [
        "sf_propose", "sf_add_persona", "sf_set_grid", "sf_update_persona",
    ],
    "suite": ["sf_build_suite", "sf_custom_suite", "sf_close_suite"],
    "demand": ["sf_derive", "sf_demand_status"],
    "eval": ["sf_report", "sf_bench_catch", "sf_bench_list"],
    # admin 组永不对智能体开放（人专属；含 sf_delete_demand/sf_delete_persona 删库类）
    "admin": [
        "sf_new_project", "sf_rename_project", "sf_delete_project",
        "sf_export_project", "sf_import_project",
        "sf_approve", "sf_reject", "sf_delete_demand", "sf_delete_persona",
        "sf_set_approval_policy", "sf_init_rubric", "sf_canary", "sf_bench_freeze",
        "sf_bench_run", "sf_bench_score",
    ],
}
GROUP_ORDER = ["read", "scenario_edit", "suite", "demand", "eval", "admin"]

# 人专属工具硬拦（即使有人手改注册表写入 admin scope，服务端也拒绝智能体调用）
HUMAN_ONLY_TOOLS = {
    "sf_approve", "sf_reject", "sf_delete_project",
    "sf_delete_persona", "sf_delete_demand", "sf_set_approval_policy",
    "sf_init_rubric", "sf_canary", "sf_bench_freeze", "sf_bench_run",
    "sf_bench_score",
}

# 工具 → 能力组（反向索引）
TOOL_TO_GROUP = {t: g for g, ts in TOOL_GROUPS.items() for t in ts}

# 角色预设：角色即权限契约——非 custom 角色的 scopes（逐项目）必须等于预设能力组，
# 由 agents.py 在创建/更新时强制校验（偏离 409 CONFLICT）；custom 才允许自由组合。
ROLE_PRESETS = {
    "scene_manage": {"name": "场景管理智能体",
                     "groups": ["read", "scenario_edit", "suite"],
                     "desc": "写提案、初始化坐标网格、组卷与关轮"},
    "demand_flow": {"name": "需求与开发智能体",
                    "groups": ["read", "demand"],
                    "desc": "从场景集派生需求卡，按卡实现并流转交付"},
    "eval": {"name": "评估智能体",
             "groups": ["read", "eval"],
             "desc": "提交卷级评估报告"},
    "custom": {"name": "自定义",
               "groups": [],
               "desc": "不绑定模板提示词，手工勾选能力组"},
}

# 已并入其它角色的旧角色名（兼容历史注册表与旧配置，创建时不再接受）
ROLE_ALIASES = {"dev": "demand_flow"}


def resolve_role(role):
    """旧角色名 → 现用角色名（如 dev → demand_flow）。"""
    return ROLE_ALIASES.get(role, role)


def role_groups(role):
    """角色 → 该角色唯一允许的能力组（custom / 未知角色返回 None＝自由组合）。"""
    preset = ROLE_PRESETS.get(resolve_role(role))
    if not preset or resolve_role(role) == "custom":
        return None
    return list(preset["groups"])


# 智能体自身元工具（不进能力组，任何有效令牌/本机均可调用）
AGENT_META_TOOLS = {"sf_whoami", "sf_get_prompt", "sf_heartbeat"}

# MCP Streamable HTTP 传输（远程接入）：不是 /api 端点，故不进 ENDPOINTS，
# 但作为契约元数据随 openapi 的 x-sf-mcp-http 下发，三端与界面共用同一份口径。
MCP_HTTP = {
    "path": "/mcp",
    "transport": "streamable-http",
    "methods": ["POST", "DELETE"],
    "protocol_versions": ["2025-06-18", "2025-03-26", "2024-11-05"],
    "default_protocol_version": "2025-06-18",
    "session_header": "Mcp-Session-Id",
    "session_ttl_hours": 24,
    "protocol_header": "MCP-Protocol-Version",
    "prompt_roles": list(ROLE_PRESETS),
    "auth": "Authorization: Bearer sfk_…（或 X-SF-Agent-Token）；管理员用 X-SF-Token 头或 sf_session 会话",
    "notes": ("客户端直接连 POST http(s)://<host>:<port>/mcp，无需本机 Python 与仓库路径；"
              "initialize 返回 Mcp-Session-Id，后续请求带该头（无状态客户端可加 ?stateless=1）；"
              "响应为 application/json（不提供服务端主动推送流，GET 返回 405）；"
              "tools/call 在服务端侧回环调用 /api/*，scope 与事件日志口径与 stdio 完全一致；"
              "未开启 --token 时 /mcp 仅允许本机访问，远端接入须以 --token 启动"),
    "error_mapping": {
        "401": "UNAUTHORIZED（令牌缺失/无效/停用/过期，或远端未开 --token）",
        "403": "FORBIDDEN_SCOPE（Cookie 会话非同源）/ HUMAN_ONLY（工具结果内 isError=true）",
        "404": "会话不存在或已过期（Mcp-Session-Id 未知）",
        "405": "GET /mcp（无推送流）或非 POST/DELETE 方法",
        "400": "JSON-RPC 解析失败 / 缺 Mcp-Session-Id / 协议版本不支持",
    },
}

# 一致性断言：能力矩阵的全部 MCP 工具必须恰被 TOOL_GROUPS 覆盖一次
def _assert_groups_cover():
    mcp_tools = [row[3] for row in CAPABILITIES if row[3]]
    grouped = [t for ts in TOOL_GROUPS.values() for t in ts]
    if sorted(mcp_tools) != sorted(grouped):
        missing = set(mcp_tools) - set(grouped)
        extra = set(grouped) - set(mcp_tools)
        raise AssertionError(f"TOOL_GROUPS 与能力矩阵不一致: 缺 {missing} 多 {extra}")

_assert_groups_cover()  # import 即校验，防漂移

AGENT_ENDPOINTS = [
    {"id": "whoami", "method": "GET", "path": "/api/whoami", "capability": "whoami",
     "summary": "当前调用者身份（管理员/智能体/匿名）与可用工具",
     "params": {"query": {}}, "returns": ["kind", "agent", "allowed_tools"],
     "errors": ["UNAUTHORIZED"]},
    {"id": "agent-kit", "method": "GET", "path": "/api/agent-kit", "capability": "agent-kit",
     "summary": "生成接入包：MCP 配置 JSON、渲染后提示词、权限摘要、工具清单（可按角色预设或按具体智能体）",
     "params": {"query": {"role": {"type": "string", "required": False, "desc": "角色 key，缺省 scene_manage；与 agent_id 同时传时以 agent_id 为准"},
                          "agent_id": {"type": "string", "required": False,
                                       "desc": "按该智能体的真实 scopes 生成（custom / 偏离预设时必须用它）"},
                          "project": {"type": "string", "required": False}}},
     "returns": ["role", "agent", "mcp_config", "mcp_json", "prompt_md", "rendered_prompt",
                 "scope_summary", "tool_list", "warnings"],
     "errors": ["VALIDATION", "NOT_FOUND", "FORBIDDEN_SCOPE"]},
    {"id": "agent-activity", "method": "GET", "path": "/api/agent-activity",
     "capability": "agent-activity",
     "summary": "智能体调用日志（含越权被拒），支持项目/智能体/状态/时间过滤，筛选在分页前生效；"
                "stats_24h 为近 24h 全量聚合（不受筛选与分页影响）",
     "params": {"query": {"project": {"type": "string", "required": False},
                          "agent_id": {"type": "string", "required": False},
                          "status": {"type": "string", "required": False},
                          "since": {"type": "string", "required": False},
                          **_page_query(20)}},
     "returns": ["total", "count", "offset", "limit", "truncated", "items", "stats_24h"],
     "errors": ["VALIDATION"]},
    {"id": "session-pair", "method": "POST", "path": "/api/session/pair",
     "capability": "session-pair",
     "summary": "管理员配对：校验 --token 令牌并下发 HttpOnly 会话 Cookie",
     "params": {"body": {"token": {"type": "string", "required": True}}},
     "returns": ["ok", "expires_at"], "errors": ["UNAUTHORIZED"]},
    {"id": "session-logout", "method": "POST", "path": "/api/session/logout",
     "capability": "session-logout",
     "summary": "退出管理员会话（清 Cookie）",
     "params": {"body": {}}, "returns": ["ok"], "errors": []},
    {"id": "prompts", "method": "GET", "path": "/api/prompts", "capability": "prompts",
     "summary": "取角色提示词模板（项目覆盖优先于内置默认；管理员与智能体均可拉取）",
     "params": {"query": {"role": {"type": "string", "required": True},
                          "project": {"type": "string", "required": False}}},
     "returns": ["role", "source", "version", "md", "variables", "history"],
     "errors": ["VALIDATION"]},
    {"id": "run-heartbeat", "method": "POST", "path": "/api/run-heartbeat",
     "capability": "run-heartbeat",
     "summary": "运行心跳：登记/刷新一次 run（run_id 由智能体生成并自报）",
     "params": {"body": {"run_id": {"type": "string", "required": True},
                         "note": {"type": "string", "required": False},
                         "status": {"type": "string", "required": False,
                                    "desc": "running/completed/failed"},
                         "project": {"type": "string", "required": False}}},
     "returns": ["ok", "run_id"], "errors": ["UNAUTHORIZED", "MISSING_FIELD", "VALIDATION"]},
]

# 管理端点（仅管理员会话/头可调；创建/更新/删除/轮换令牌不进能力矩阵）
AGENT_ADMIN_ENDPOINTS = [
    {"id": "agents", "method": "GET", "path": "/api/agents", "capability": "agents",
     "summary": "智能体列表（脱敏，仅 token_prefix；支持分页）",
     "params": {"query": {**_page_query(20)}},
     "returns": ["agents", "total", "count", "offset", "limit", "truncated"],
     "errors": ["VALIDATION"]},
    {"id": "agents-create", "method": "POST", "path": "/api/agents/create",
     "capability": "agents-create",
     "summary": "新建智能体并签发令牌（明文仅此次返回）",
     "params": {"body": {"name": {"type": "string", "required": True},
                         "role": {"type": "string", "required": True},
                         "scopes": {"type": "object", "required": True},
                         "expires_days": {"type": "integer", "required": False},
                         "strategy_version": {"type": "string", "required": False,
                                              "desc": "策略版本坐标（字符串或 null，由人维护；"
                                                      "报告按令牌映射注入，与审批策略整数 version 不同）"},
                         "notes": {"type": "string", "required": False}}},
     "returns": ["agent", "token"], "errors": ["VALIDATION", "CONFLICT", "UNAUTHORIZED", "FORBIDDEN_SCOPE"],
     "note": "角色即权限契约：role!=custom 时 scopes 必须逐项目等于该角色预设能力组，"
             "偏离返回 409 CONFLICT（details: role/expected/given）；自由组合请用 custom。"
             "agent 视图含 effective_role 与 role_drift（以及 strategy_version）。"},
    {"id": "agents-update", "method": "POST", "path": "/api/agents/update",
     "capability": "agents-update",
     "summary": "更新智能体（改名/改 scope/启停/过期/策略版本）",
     "params": {"body": {"agent_id": {"type": "string", "required": True},
                         "patch": {"type": "object", "required": True,
                                   "desc": "可更新 name/display_name/role/scopes/status/"
                                           "expires_at/notes/strategy_version（后者须为字符串或 null）"}}},
     "returns": ["agent"], "errors": ["VALIDATION", "CONFLICT", "NOT_FOUND"],
     "note": "改 role 或 scopes 时按合并后的结果校验：非 custom 角色的能力组必须等于预设组，"
             "否则 409 CONFLICT（改角色须同时给该角色的组，或改用 custom）。"
             "strategy_version 为可选字符串或 null，由人维护，报告按令牌映射注入。"},
    {"id": "agents-rotate", "method": "POST", "path": "/api/agents/rotate-token",
     "capability": "agents-rotate",
     "summary": "轮换令牌（旧令牌立即失效）",
     "params": {"body": {"agent_id": {"type": "string", "required": True}}},
     "returns": ["token"], "errors": ["NOT_FOUND"]},
    {"id": "agents-delete", "method": "POST", "path": "/api/agents/delete",
     "capability": "agents-delete",
     "summary": "删除智能体（历史事件保留）",
     "params": {"body": {"agent_id": {"type": "string", "required": True}}},
     "returns": ["ok"], "errors": ["NOT_FOUND"]},
    {"id": "prompts-save", "method": "POST", "path": "/api/prompts/save",
     "capability": "prompts-save",
     "summary": "保存提示词新版本（该项目覆盖）",
     "params": {"body": {"role": {"type": "string", "required": True},
                         "project": {"type": "string", "required": True},
                         "md": {"type": "string", "required": True}}},
     "returns": ["version"], "errors": ["VALIDATION"]},
    {"id": "prompts-reset", "method": "POST", "path": "/api/prompts/reset",
     "capability": "prompts-reset",
     "summary": "恢复该项目为内置默认模板",
     "params": {"body": {"role": {"type": "string", "required": True},
                         "project": {"type": "string", "required": True}}},
     "returns": ["version"], "errors": ["VALIDATION"]},
    {"id": "agent-kit-test", "method": "POST", "path": "/api/agent-kit/test",
     "capability": "agent-kit-test",
     "summary": "测试连接：用指定智能体令牌在服务端内部调用 whoami+contract",
     "params": {"body": {"agent_id": {"type": "string", "required": True}}},
     "returns": ["ok", "agent", "server_version", "latency_ms", "allowed_tools",
                 "prompt_ok", "errors"],
     "errors": ["NOT_FOUND", "VALIDATION"]},
    {"id": "runs", "method": "GET", "path": "/api/runs", "capability": "runs",
     "summary": "运行列表（P2：run_id 关联的任务轨迹；支持分页）",
     "params": {"query": {"project": {"type": "string", "required": False},
                          "agent_id": {"type": "string", "required": False},
                          "status": {"type": "string", "required": False},
                          **_page_query(20)}},
     "returns": ["items", "total", "count", "offset", "limit", "truncated"],
     "errors": ["VALIDATION"]},
    {"id": "run-detail", "method": "GET", "path": "/api/run-detail",
     "capability": "run-detail",
     "summary": "单次运行轨迹（run + 关联事件，事件按 run_id 过滤后分页）",
     "params": {"query": {"run_id": {"type": "string", "required": True},
                          **_page_query(20)}},
     "returns": ["run", "events", "total", "count", "offset", "limit", "truncated"],
     "errors": ["MISSING_FIELD", "NOT_FOUND", "VALIDATION"]},
    {"id": "friction", "method": "GET", "path": "/api/friction", "capability": "friction",
     "summary": "四项摩擦指标聚合（错误率/调用密度/自省返工率/绕行率）+ 支撑内容归因"
                "（按 (prompt_role, prompt_version) 分组给出入口误用率与一次成功率）；"
                "绕行巡检须显式 offbook=1（默认不扫描项目文件）",
     "params": {"query": {**Q_PROJECT,
                          "days": {"type": "integer", "required": False,
                                   "desc": "统计窗口天数，默认 30"},
                          "offbook": {"type": "string", "required": False,
                                      "desc": "=1/true 时显式执行绕行巡检（mtime 基线比对，"
                                              "追加 op=suspect_offbook 归档事件）"},
                          "grace_seconds": {"type": "integer", "required": False,
                                            "desc": "绕行巡检 grace 窗口秒数，默认 300"}}},
     "returns": ["ok", "project", "window_days", "error_rate", "call_density",
                 "rework_rate", "self_rework_rate", "offbook_rate", "metrics",
                 "counts", "by_run", "by_prompt_version", "offbook_check"],
     "errors": ["NOT_FOUND", "VALIDATION"],
     "note": "管理员专属（控制台/本机 CLI）；智能体令牌 403 FORBIDDEN_SCOPE；"
             "不新增 MCP 工具，也不进入免鉴权 /health。by_prompt_version 依据台账里的"
             "prompt_role/prompt_version（智能体写库时由 append_ledger 盖章，取该项目生效版："
             "项目覆盖优先），无戳事件归 prompt_version=null 组；入口误用=每个 run 首条调用"
             "失败，一次成功率=首条即成功且该 run 内无失败；prompt_sigs 是该版本出现过的"
            "提示词正文指纹（sha256 前 12 位），同版本多指纹即正文在版本号不变时被改过"},
    {"id": "bench-list", "method": "GET", "path": "/api/benches",
     "capability": "bench-list",
     "summary": "标尺卷清单（只读）：卷面元数据 + 成绩行数 + 最近一行 + 抓住率状态 + 探针 + 闸门",
     "params": {"query": Q_PROJECT},
     "returns": ["ok", "project", "benches", "summary"],
     "errors": ["NOT_FOUND"],
     "note": "以 bench/<BENCH>.json 清单枚举；scores.rows=0 表示该卷没被任何版本跑过；"
             "catch.status=unmeasured 表示未注入缺陷版本、抓住率不可判（不等于 100%）"},
    {"id": "canary-result", "method": "GET", "path": "/api/canary-result",
     "capability": "canary-result",
     "summary": "金丝雀巡检结果（只读）：读 bench/CANARY-RESULT.json，不触发新巡检",
     "params": {"query": Q_PROJECT},
     "returns": ["ok", "project", "exists", "generated_at", "version", "counts", "canaries"],
     "errors": ["NOT_FOUND", "VALIDATION"],
     "note": "exists=false 表示尚无巡检结果（需人执行 canary）；执行本身仍为人专属 sf_canary"},
    {"id": "bench-trend", "method": "GET", "path": "/api/bench-trend",
     "capability": "bench-trend",
     "summary": "标尺卷跨版本趋势（只读）：按 strategy_version 聚合 scores.jsonl，"
                "给出收敛判定、四类唤醒事件与「训练/守护」建议",
     "params": {"query": {**Q_PROJECT,
                          "bench": {"type": "string", "required": True,
                                    "desc": "标尺卷编号，如 BENCH-001（bench_id 为别名）"},
                          "bench_id": {"type": "string", "required": False,
                                       "desc": "bench 的别名"},
                          "window": {"type": "integer", "required": False,
                                     "desc": "收敛窗口版本数，默认 3，最小 2"},
                          "eps": {"type": "number", "required": False,
                                  "desc": "收敛容差，默认 0.10（与方差门同阈值）"}}},
     "returns": ["ok", "project", "bench_id", "bench_ref", "manifest_file", "pass_line",
                 "scores_file", "versions", "window", "eps", "series", "by_candidate",
                 "candidate_comparisons", "convergence", "wake_events", "gate",
                 "gate_alignment", "recommendation"],
     "errors": ["NOT_FOUND", "VALIDATION"],
     "note": "只读：scores.jsonl 与报告是唯一事实源，不写分数/标尺卷/状态文件。"
             "管理员专属（控制台/本机 CLI）；智能体令牌 403 FORBIDDEN_SCOPE；"
             "不新增 MCP 工具，也不进入免鉴权 /health。"
             "收敛＝最近 window 个策略版本 mean_total 极差 ≤ eps 且窗口内无 F1；"
             "唤醒事件：defect_recur（同一冻结卷上同一场景 F1/F2 跨版本再现）/ "
             "score_regression（较上一版下降 ≥ eps）/ unstable_rerun（同版本重跑 span > eps）/ "
             "missing_observation（报告缺失，判定不完整）。recommendation 只是建议，"
             "不改审批策略。"},
    {"id": "init-rubric", "method": "POST", "path": "/api/init-rubric",
     "capability": "init-rubric",
     "summary": "【人专属】受审计地初始化或复制判据集：--version 必填且不得与已有判据集重名；"
                "--from 缺省 rubric-v1，原样复制结构仅改 version，来源只读不改",
     "params": {"body": {**Q_PROJECT,
                         "version": {"type": "string", "required": True,
                                     "desc": "目标判据集版本，如 rubric-v1 / rubric-v2；"
                                             "已存在返回 409 CONFLICT 绝不覆盖"},
                         "from": {"type": "string", "required": False,
                                  "desc": "来源判据集版本，缺省 rubric-v1；"
                                          "rubric-v1 自举时用内置默认模板"}}},
     "returns": ["ok", "project", "version", "created", "source", "from", "ledger_event"],
     "errors": ["MISSING_FIELD", "VALIDATION", "NOT_FOUND", "CONFLICT"],
     "note": "人专属（admin 组 + HUMAN_ONLY_TOOLS）；智能体令牌一律 403 HUMAN_ONLY。"
             "复制来源全部结构（dimensions/pass_rule/failure_levels/demote_rule/description）"
             "仅把 version 改为目标版本，来源文件一字节不改；写入经项目路径并追加台账审计。"
             "对 _benches/ 只读快照的写入统一拒绝（CONFLICT）。"},
    {"id": "canary", "method": "POST", "path": "/api/canary", "capability": "canary",
     "summary": "【人专属】金丝雀缺陷巡检：在一次性临时副本项目注入五类缺陷并判定捕获率；"
                "不改活库/默认项目，结果写 <项目>/bench/CANARY-RESULT.json",
     "params": {"body": Q_PROJECT},
     "returns": ["ok", "project", "generated_at", "version", "canaries", "known_gaps",
                 "known_gap_details", "catch_rate", "raw_coverage", "catch_rate_scope",
                 "summary", "gate", "isolated", "result_file"],
     "errors": ["NOT_FOUND"],
     "note": "人专属（控制台/本机 CLI）；智能体令牌一律 403 HUMAN_ONLY（即使手改注入 admin 组）。"
             "CANARY-01 判据恒真登记 known_gaps；catch_rate 只按可检项计算并同时给 raw_coverage。"},
    {"id": "bench-freeze", "method": "POST", "path": "/api/bench-freeze",
     "capability": "bench-freeze",
     "summary": "【人专属】冻结标尺卷：生成只读快照副本与冻结清单（BENCH-xxx；卷号只增不改）",
     "params": {"body": {**Q_PROJECT,
                         "bench_id": {"type": "string", "required": False,
                                      "desc": "标尺卷编号，如 BENCH-001；缺省自动递增"},
                         "members": {"type": "array", "required": False,
                                     "desc": "成员场景编号列表（缺省为活库全部非淘汰场景）"},
                         "suite": {"type": "string", "required": False,
                                   "desc": "按已有场景集成员冻结"},
                         "rubric_ref": {"type": "string", "required": False,
                                        "desc": "判据集引用，缺省 rubric-v1"},
                         "pass_line": {"type": "number", "required": False,
                                       "desc": "通过线，默认 4.0（0-5）"},
                         "note": {"type": "string", "required": False},
                         "frozen_by": {"type": "string", "required": False,
                                       "desc": "冻结人（缺省取执行者上下文或 human）"}}},
     "returns": ["ok", "bench_id", "base_project", "frozen_at", "frozen_by", "note",
                 "rubric_ref", "pass_line", "members", "members_hash", "member_count",
                 "manifest", "manifest_file", "scores_file", "snapshot_dir",
                 "snapshot_path", "read_only"],
     "errors": ["MISSING_FIELD", "NOT_FOUND", "VALIDATION", "CONFLICT"],
     "note": "人专属（admin 组 + HUMAN_ONLY_TOOLS）；智能体令牌一律 403 HUMAN_ONLY。"
             "清单/评分台账落 <活项目>/bench/，只读快照落 _benches/<bench_id>-<base_project>/；"
             "成员哈希覆盖成员卡内容与判据集文件；已存在卷号再次冻结返回 409 CONFLICT，绝不覆盖。"},
    {"id": "bench-run", "method": "POST", "path": "/api/bench-run",
     "capability": "bench-run",
     "summary": "【人专属】按标尺卷生成一次性基准场景集：校验清单与只读快照完整，"
                "成员取自冻结清单 members；绕开组卷防重与特卷确认，不改活库业务与只读快照",
     "params": {"body": {**Q_PROJECT,
                         "bench": {"type": "string", "required": True,
                                   "desc": "标尺卷编号，如 BENCH-001（也接受 bench_id 别名）"},
                         "bench_id": {"type": "string", "required": False,
                                      "desc": "bench 的别名"},
                         "run_id": {"type": "string", "required": True,
                                    "desc": "本次基准运行标识"},
                         "candidate": {"type": "string", "required": False,
                                       "desc": "考生标识（谁在应考，≤40 字符；缺省取智能体身份）。"
                                               "隔离由外置执行者保证：不同考生用不同令牌与不同 run_id 前缀，"
                                               "系统只记录并按 (版本, 考生) 分组比较"},
                         "repeat": {"type": "integer", "required": False,
                                    "desc": "重复序号（默认 1；同策略两跑可用不同 suite_id 或 repeat 区分）"}}},
     "returns": ["ok", "project", "suite_id", "snapshot_project", "snapshot_dir",
                 "snapshot_path", "bench_ref", "bench_id", "run_id", "candidate", "repeat",
                 "members", "member_count", "build_mode", "suite_file", "manifest_file",
                 "members_hash", "ledgered"],
     "errors": ["MISSING_FIELD", "NOT_FOUND", "VALIDATION", "CONFLICT"],
     "note": "人专属（admin 组 + HUMAN_ONLY_TOOLS）；智能体令牌一律 403 HUMAN_ONLY。"
             "三端一律传活项目（--project/ project），快照路径由清单派生，不传 _benches 项目名；"
             "仅新增 build_mode=bench 的 suite 记录（不写台账/场景/画像/判据/网格/快照）。"},
    {"id": "bench-score", "method": "POST", "path": "/api/bench-score",
     "capability": "bench-score",
     "summary": "【人专属】按标尺卷与场景集从对应报告出分，幂等追加 BENCH-xxx.scores.jsonl："
                "先校验 members_hash 与快照成员卡+判据集一致；报告 bench_ref 非空而 "
                "strategy_version 为空时拒绝出分",
     "params": {"body": {**Q_PROJECT,
                         "bench": {"type": "string", "required": True,
                                   "desc": "标尺卷编号，如 BENCH-001（也接受 bench_id 别名）"},
                         "bench_id": {"type": "string", "required": False,
                                      "desc": "bench 的别名"},
                         "suite": {"type": "string", "required": True,
                                   "desc": "场景集编号 SUITE-xxxx（也接受 suite_id 别名）"},
                         "suite_id": {"type": "string", "required": False,
                                      "desc": "suite 的别名"},
                         "repeat": {"type": "integer", "required": False,
                                    "desc": "重复序号（缺省取 bench-run 记录，默认 1）"},
                         "strategy_version": {"type": "string", "required": False,
                                              "desc": "仅本机管理员在报告无 agent_id 时显式兜底的"
                                                      "策略版本（行内 via=cli；有 agent_id 时不可覆写）"}}},
     "returns": ["ok", "project", "bench_id", "bench_ref", "suite_id", "repeat",
                 "snapshot_project", "snapshot_dir", "members_hash", "manifest_file",
                 "scores_file", "duplicate", "appended", "rows_count", "variance_gate",
                 "row", "run_at", "strategy_version", "agent_id", "mean_total",
                 "pass_rate", "f1_count", "by_dimension", "via", "fallback_via_cli"],
     "errors": ["MISSING_FIELD", "NOT_FOUND", "VALIDATION", "CONFLICT"],
     "note": "人专属（admin 组 + HUMAN_ONLY_TOOLS）；智能体令牌一律 403 HUMAN_ONLY。"
             "行字段：run_at/bench_ref/strategy_version/agent_id/suite_id/repeat/mean_total/"
             "pass_rate/f1_count/by_dimension（另有 via）；唯一键 (bench_ref, strategy_version, "
             "agent_id, suite_id, repeat) 重复调用不重复追加。pass_rate：total ≥ 清单 pass_line "
             "且 failure_levels 不含 rubric.pass_rule.forbidden_levels（默认 F1/F2）的场景占比；"
             "mean_total、f1_count、by_dimension 均从报告 scenario_evals 同源聚合；"
             "方差门：同 bench_ref+strategy_version 至少两跑，max |mean_total 差| ≤ 0.10 为稳定。"}
]

# 端点明细：params 的 query/body 均给出必填与类型，returns 列关键字段
ENDPOINTS = [
    # ---- 自省与健康
    {"id": "health", "method": "GET", "path": "/health", "capability": "contract",
     "summary": "服务健康与版本自检（不查项目数据）",
     "params": {}, "returns": ["status", "name", "version", "contract_version",
                              "default_project", "projects", "forge"],
     "errors": []},
    {"id": "openapi", "method": "GET", "path": "/openapi.json", "capability": "contract",
     "summary": "OpenAPI 3.1 机器可读契约（含全部端点、枚举、错误码）",
     "params": {}, "returns": ["openapi", "info", "paths", "components", "x-sf-enums",
                              "x-sf-error-codes", "x-sf-state-machines", "x-sf-capabilities"],
     "errors": []},
    {"id": "contract", "method": "GET", "path": "/api/contract", "capability": "contract",
     "summary": "接入契约（默认＝核心语义 + 分区目录；section 取单个分区、"
                "endpoint 取单个端点、section=all 取全量）",
     "params": {"query": {"section": {"type": "string", "required": False,
                                      "enum": ["endpoints", "enums", "state_machines",
                                               "proposal_ops", "error_codes", "capabilities",
                                               "mcp_http", "notes", "all"],
                                      "desc": "分区名；缺省返回核心语义与分区目录"},
                          "endpoint": {"type": "string", "required": False,
                                       "desc": "端点 id（如 propose）；给了就只返回该端点全量，section 被忽略"}}},
     "returns": ["version", "contract_version", "protocol", "error_codes", "enums",
                 "state_machines", "proposal_ops", "notes", "sections", "hint"],
     "errors": ["VALIDATION"]},
    {"id": "capabilities", "method": "GET", "path": "/api/capabilities",
     "capability": "contract",
     "summary": "三端能力矩阵与差集（差集为空表示三端对齐）",
     "params": {}, "returns": ["version", "matrix", "diff"], "errors": []},
    {"id": "enums", "method": "GET", "path": "/api/enums", "capability": "enums",
     "summary": "全部枚举字典（状态/op/判据维度/失败等级/错误码）",
     "params": {}, "returns": ["version", "enums"], "errors": []},
    {"id": "state-machines", "method": "GET", "path": "/api/state-machines",
     "capability": "contract",
     "summary": "场景/需求卡/场景集/提案四套状态机定义（可导出供三端引用）",
     "params": {}, "returns": ["version", "state_machines"], "errors": []},
    # ---- 项目
    {"id": "projects", "method": "GET", "path": "/api/projects", "capability": "projects",
     "summary": "列出全部项目", "params": {}, "returns": ["projects", "default"],
     "errors": []},
    {"id": "stats", "method": "GET", "path": "/api/stats", "capability": "stats",
     "summary": "库况统计与健康指标", "params": {"query": Q_PROJECT},
     "returns": ["project", "coverage", "coverage_pct", "status_distribution", "pending",
                 "suites", "health", "ledger_events", "last_report_fail_rate",
                 "last_report", "approval_policy"],
     "errors": ["NOT_FOUND"]},
    {"id": "check", "method": "GET", "path": "/api/check", "capability": "check",
     "summary": "数据一致性巡检（孤儿引用/网格不一致/悬空场景集引用）",
     "params": {"query": Q_PROJECT},
     "returns": ["project", "ok", "problems", "checked"],
     "errors": ["NOT_FOUND"], "note": "发现问题时 ok=false 且 HTTP 200（问题在主体），不是 4xx"},
    # ---- 读
    {"id": "scenarios", "method": "GET", "path": "/api/scenarios", "capability": "list",
     "summary": "按状态/画像/关键字列场景（含画像名并置；筛选先于分页）",
     "params": {"query": {**Q_PROJECT,
                          "status": {"type": "string", "required": False,
                                     "enum": ["candidate", "active", "covered", "deprecated"]},
                          "persona": {"type": "string", "required": False,
                                      "desc": "按画像锚点过滤（如 P-001）"},
                          "q": {"type": "string", "required": False,
                                "desc": "关键字检索（id/任务/预期结果/画像/判据/失败模式）"},
                          **_page_query(20)}},
     "returns": ["project", "count", "total", "offset", "limit", "truncated", "scenarios"],
     "errors": ["NOT_FOUND", "VALIDATION"]},
    {"id": "scenario-detail", "method": "GET", "path": "/api/scenario-detail",
     "capability": "scenario-detail",
     "summary": "场景详情：卡片+画像定义+判据维度+台账历史+所属场景集",
     "params": {"query": {**Q_PROJECT,
                          "scenario": {"type": "string", "required": True}}},
     "returns": ["scenario", "persona", "rubric", "history", "suites"],
     "errors": ["MISSING_FIELD", "NOT_FOUND"]},
    {"id": "personas", "method": "GET", "path": "/api/personas", "capability": "personas",
     "summary": "画像清单（编号/名称/锚点/负面属性）", "params": {"query": Q_PROJECT},
     "returns": ["project", "personas"], "errors": ["NOT_FOUND"]},
    {"id": "grid", "method": "GET", "path": "/api/grid", "capability": "grid",
     "summary": "网格：画像轴 + 任务轴 + 格子（空格子是派生任务清单）",
     "params": {"query": Q_PROJECT},
     "returns": ["project", "persona_axis", "task_axis", "cells"], "errors": ["NOT_FOUND"]},
    {"id": "suite-detail", "method": "GET", "path": "/api/suite-detail",
     "capability": "suite-detail",
     "summary": "场景集详情（成员/选择理由/关轮结论）",
     "params": {"query": {**Q_PROJECT,
                          "suite": {"type": "string", "required": True}}},
     "returns": ["suite_id", "status", "members", "rules_version", "iteration_ref"],
     "errors": ["MISSING_FIELD", "NOT_FOUND"]},
    {"id": "suites", "method": "GET", "path": "/api/suites", "capability": "suites",
     "summary": "场景集列表（按 suite_id 倒序分页，支持 status 过滤）",
     "params": {"query": {**Q_PROJECT,
                          "status": {"type": "string", "required": False,
                                     "enum": ["built", "consumed", "closed"],
                                     "desc": "可选 built/consumed/closed（未关闭卷为 built 或 consumed）"},
                          **_page_query(20)}},
     "returns": ["project", "total", "count", "offset", "limit", "truncated", "suites"],
     "errors": ["NOT_FOUND", "VALIDATION"]},
    {"id": "ledger", "method": "GET", "path": "/api/ledger", "capability": "ledger",
     "summary": "台账（追加写审计链，按时间倒序返回窗口；支持 op/q 筛选与 event 事件所在页定位）",
     "params": {"query": {**Q_PROJECT,
                          "op": {"type": "string", "required": False,
                                 "desc": "按操作类型过滤（可选值见返回 ops facet）"},
                          "q": {"type": "string", "required": False,
                                "desc": "关键字检索（场景/事件号/PR/原因/执行者等）"},
                          "event": {"type": "string", "required": False,
                                    "desc": "按事件号定位所在页（忽略 op/q/offset，自动换算 offset）"},
                          **_page_query(20)}},
     "returns": ["project", "total", "count", "offset", "limit", "truncated", "ops", "entries"],
     "errors": ["NOT_FOUND", "VALIDATION"]},
    {"id": "pending", "method": "GET", "path": "/api/pending", "capability": "pending",
     "summary": "提案清单（历史可查）：待审/已通过/已驳回/自动生效，按状态/op/q 过滤；"
                "带全量内容、审批信息与 target_exists/prior，三个结果集分别分页",
     "params": {"query": {**Q_PROJECT,
                          "status": {"type": "string", "required": False,
                                     "desc": "pending（默认，含自动生效）｜auto_approved｜approved｜rejected｜all",
                                     "enum": ["pending", "auto_approved", "approved",
                                              "rejected", "all"]},
                          "op": {"type": "string", "required": False,
                                 "desc": "按操作类型过滤（auto_ops 为自动生效提案全量 facet）"},
                          "q": {"type": "string", "required": False,
                                "desc": "关键字检索（提案号/场景/理由/幂等键/执行者等）"},
                          **_page_query(20)}},
     "returns": ["project", "status", "count", "pending", "pending_total",
                 "pending_truncated", "auto_count", "auto", "auto_total",
                 "auto_truncated", "auto_ops", "history_count", "history",
                 "history_total", "history_truncated", "limit", "offset", "counts"],
     "errors": ["NOT_FOUND", "VALIDATION"]},
    {"id": "demands", "method": "GET", "path": "/api/demands", "capability": "demands",
     "summary": "需求卡与状态分布（按 demand_id 倒序分页，by_status 全量口径）；"
                "每条内嵌对应报告摘要 report（未评估为 null）",
     "params": {"query": {**Q_PROJECT, **_page_query(20)}},
     "returns": ["project", "count", "total", "offset", "limit", "truncated",
                 "by_status", "demands", "bench_ref", "strategy_version"],
     "errors": ["NOT_FOUND", "VALIDATION"]},
    {"id": "reports", "method": "GET", "path": "/api/reports", "capability": "reports",
     "summary": "评估报告清单（按卡归档，支持分页）；demand 查看单卡报告全文",
     "params": {"query": {**Q_PROJECT,
                          "demand": {"type": "string", "required": False,
                                     "desc": "需求卡编号，返回该卡报告全文"},
                          **_page_query(20)}},
     "returns": ["project", "count", "total", "offset", "limit", "truncated",
                 "reports", "report", "bench_ref", "strategy_version"],
     "fields": REPORT_FIELD_DECLS,
     "errors": ["NOT_FOUND", "VALIDATION"]},
    {"id": "demand-detail", "method": "GET", "path": "/api/demand-detail", "capability": "demand-detail",
     "summary": "需求卡详情：卡全文（任务/约束/预期结果/状态历史）+ 归属场景集状态 + 最新报告",
     "params": {"query": {**Q_PROJECT,
                          "demand": {"type": "string", "required": True, "desc": "需求卡编号 DM-xxx"}}},
     "returns": ["project", "demand", "suite_status", "report"], "errors": ["MISSING_FIELD", "NOT_FOUND"]},
    {"id": "delete-demand", "method": "POST", "path": "/api/delete-demand", "capability": "delete-demand",
     "summary": "删需求卡：derived 可删；已流转/有报告须 force（连带删报告），删后记台账",
     "params": {"body": {**Q_PROJECT,
                          "demand_id": {"type": "string", "required": True},
                          "force": {"type": "boolean", "required": False,
                                    "desc": "已流转/有归档报告时知情越过"}}},
     "returns": ["ok", "demand", "status_at_delete", "report_deleted", "ledger_event"],
     "errors": ["MISSING_FIELD", "NOT_FOUND", "VALIDATION", "CONFLICT"]},
    # ---- 写
    {"id": "new-project", "method": "POST", "path": "/api/new-project",
     "capability": "new-project", "summary": "新建项目骨架",
     "params": {"body": {"name": {"type": "string", "required": True}}},
     "returns": ["ok", "project", "created"], "errors": ["MISSING_FIELD", "CONFLICT"]},
    {"id": "export-project", "method": "GET", "path": "/api/projects/export",
     "capability": "export-project",
     "summary": "导出项目包 .sfproj.json（默认 content；full 含待审/需求卡/报告/台账）",
     "params": {"query": {"scope": {"type": "string", "required": False,
                                     "desc": "content（默认，可复用内容）或 full（完整快照）"}}},
     "returns": ["format", "format_version", "exported_at", "server_version",
                 "source_project", "scope", "counts", "files"],
     "errors": ["VALIDATION", "NOT_FOUND"]},
    {"id": "import-project", "method": "POST", "path": "/api/projects/import",
     "capability": "import-project",
     "summary": "导入项目包为新项目（不覆盖已有项目；先写临时目录再整体改名）",
     "params": {"body": {"name": {"type": "string", "required": True},
                         "bundle": {"type": "object", "required": True,
                                    "desc": "导出的项目包对象"}}},
     "returns": ["ok", "project", "source_project", "scope", "imported"],
     "errors": ["MISSING_FIELD", "VALIDATION", "CONFLICT"]},
    {"id": "rename-project", "method": "POST", "path": "/api/rename-project",
     "capability": "rename-project", "summary": "重命名项目（default 不可改名）",
     "params": {"body": {"old": {"type": "string", "required": True},
                         "new": {"type": "string", "required": True}}},
     "returns": ["ok", "from", "to"],
     "errors": ["MISSING_FIELD", "NOT_FOUND", "CONFLICT", "VALIDATION"]},
    {"id": "delete-project", "method": "POST", "path": "/api/delete-project",
     "capability": "delete-project", "summary": "删除项目（需 confirm 与 name 一致）",
     "params": {"body": {"name": {"type": "string", "required": True},
                         "confirm": {"type": "string", "required": True}}},
     "returns": ["ok", "project", "deleted"],
     "errors": ["MISSING_FIELD", "NOT_FOUND", "CONFLICT", "VALIDATION"]},
    {"id": "add-persona", "method": "POST", "path": "/api/add-persona",
     "capability": "add-persona", "summary": "新建画像并挂网格轴（初始化类，直接写入）",
     "params": {"body": {**Q_PROJECT,
                         "name": {"type": "string", "required": True},
                         "anchor": {"type": "string", "required": True},
                         "negative": {"type": "string", "required": False}}},
     "returns": ["ok", "persona_id", "name", "ledger_event"],
     "errors": ["MISSING_FIELD", "NOT_FOUND"]},
    {"id": "update-persona", "method": "POST", "path": "/api/update-persona",
     "capability": "update-persona",
     "summary": "改画像：名称/锚点/负面属性任选；改名自动迁移网格轴与 cells 键",
     "params": {"body": {**Q_PROJECT,
                         "persona_id": {"type": "string", "required": True},
                         "name": {"type": "string", "required": False},
                         "anchor": {"type": "string", "required": False},
                         "negative": {"type": "string", "required": False,
                                      "desc": "传空串表示清空负面属性"}}},
     "returns": ["ok", "persona_id", "changed", "ledger_event"],
     "errors": ["MISSING_FIELD", "NOT_FOUND"]},
    {"id": "delete-persona", "method": "POST", "path": "/api/delete-persona",
     "capability": "delete-persona",
     "summary": "删画像（文件 + 网格行）；有未淘汰场景锚定时 CONFLICT，force=force 越过",
     "params": {"body": {**Q_PROJECT,
                         "persona_id": {"type": "string", "required": True},
                         "force": {"type": "string", "required": False,
                                   "desc": "确认知情越过锚定检查时传 force"}}},
     "returns": ["ok", "persona_id", "name", "grid_row_removed", "forced",
                 "holding_scenarios", "ledger_event"],
     "errors": ["MISSING_FIELD", "NOT_FOUND", "CONFLICT"]},
    {"id": "set-grid", "method": "POST", "path": "/api/set-grid", "capability": "set-grid",
     "summary": "设置任务轴（初始化类，直接写入）",
     "params": {"body": {**Q_PROJECT,
                         "tasks": {"type": "string", "required": True,
                                   "desc": '格式 "T1:核心:5,T2:周边:3"'}}},
     "returns": ["ok", "task_axis", "ledger_event"],
     "errors": ["MISSING_FIELD", "VALIDATION", "NOT_FOUND"]},
    {"id": "rubrics", "method": "GET", "path": "/api/rubrics", "capability": "rubrics",
     "summary": "全部判据集全文（评分维度/通过规则/失败分级/观测契约/断言）与机检覆盖率 "
                "machine_check——评估前先看它",
     "params": {"query": Q_PROJECT},
     "returns": ["project", "count", "rubrics", "machine_check"],
     "fields": RUBRIC_FIELD_DECLS,
     "errors": ["NOT_FOUND"]},
    {"id": "propose", "method": "POST", "path": "/api/propose", "capability": "propose",
     "summary": "提交提案（op 分七种，见 x-sf-proposal-ops；支持 client_ref 幂等）",
     "params": {"body": {**Q_PROJECT,
                         "payload": {"type": "object", "required": True},
                         "client_ref": {"type": "string", "required": False,
                                        "desc": "也可写在 payload.client_ref"}}},
     "returns": ["ok", "pr_id", "op", "status", "duplicate", "auto_approved",
                 "approval_required", "approval", "deferred_reason", "policy_version"],
     "errors": ["MISSING_FIELD", "VALIDATION", "NOT_FOUND", "CONFLICT"]},
    {"id": "approve", "method": "POST", "path": "/api/approve", "capability": "approve",
     "summary": "【高影响】批准提案入活库", "params": {"body": {**Q_PROJECT,
                                                              "pr_id": {"type": "string", "required": True}}},
     "returns": ["ok", "pr_id", "op", "status", "ledger_event"],
     "errors": ["MISSING_FIELD", "NOT_FOUND", "CONFLICT"]},
    {"id": "reject", "method": "POST", "path": "/api/reject", "capability": "reject",
     "summary": "【高影响】驳回提案（理由必填）",
     "params": {"body": {**Q_PROJECT, "pr_id": {"type": "string", "required": True},
                         "reason": {"type": "string", "required": True}}},
     "returns": ["ok", "pr_id", "status", "ledger_event"],
     "errors": ["MISSING_FIELD", "NOT_FOUND", "CONFLICT"]},
    {"id": "approval-policy", "method": "GET", "path": "/api/approval-policy",
     "capability": "approval-policy",
     "summary": "读项目审批策略：模式/版本/自动 op/当前用量/支持与禁止清单",
     "params": {"query": Q_PROJECT},
     "returns": ["ok", "project", "policy", "effective", "usage", "supported_ops",
                 "never_auto_ops"],
     "errors": ["NOT_FOUND"],
     "note": "智能体可读：接入时先确认本项目是否允许自动生效，避免反复提交被 defer"},
    {"id": "set-approval-policy", "method": "POST", "path": "/api/set-approval-policy",
     "capability": "set-approval-policy",
     "summary": "【人专属】项目级授权：human ⇄ assisted（策略升版本并全量记台账）",
     "params": {"body": {**Q_PROJECT,
                         "mode": {"type": "string", "required": False,
                                  "desc": "human（默认）| assisted"},
                         "ops": {"type": "object", "required": False,
                                 "desc": "{new_scenario: {enabled, max_per_day, "
                                         "max_unreviewed, similarity_threshold}}"},
                         "note": {"type": "string", "required": False}}},
     "returns": ["ok", "changed", "policy", "effective", "usage", "ledger_event"],
     "errors": ["MISSING_FIELD", "VALIDATION", "NOT_FOUND"],
     "note": "智能体令牌一律 403 HUMAN_ONLY；控制台与本机 CLI 为人授权通道"},
    {"id": "build-suite", "method": "POST", "path": "/api/build-suite",
     "capability": "build-suite",
     "summary": "按规则组卷（支持 client_ref 幂等；存在未关闭等价卷返回 CONFLICT/409，"
                "details 含 existing_suite_id/existing_status/fingerprint；已关闭等价卷允许跨轮复测）",
     "params": {"body": {**Q_PROJECT,
                         "iteration_ref": {"type": "string", "required": False},
                         "client_ref": {"type": "string", "required": False}}},
     "returns": ["ok", "suite_id", "members", "cap", "over_cap", "persona_unmet",
                 "empty_cells", "duplicate", "ledger_event", "build_mode", "fingerprint"],
     "errors": ["NOT_FOUND", "VALIDATION", "CONFLICT"]},
    {"id": "derive", "method": "POST", "path": "/api/derive", "capability": "derive",
     "summary": "派生需求卡（重复派生返回已有需求卡，不重复建）",
     "params": {"body": {**Q_PROJECT, "suite_id": {"type": "string", "required": True},
                         "client_ref": {"type": "string", "required": False}}},
     "returns": ["ok", "suite_id", "demands", "duplicate", "ledger_event"],
     "errors": ["MISSING_FIELD", "NOT_FOUND", "CONFLICT"]},
    {"id": "demand-status", "method": "POST", "path": "/api/demand-status",
     "capability": "demand-status", "summary": "需求卡状态流转（actor 必填）",
     "params": {"body": {**Q_PROJECT, "demand_id": {"type": "string", "required": True},
                         "to": {"type": "string", "required": False},
                         "actor": {"type": "string", "required": True}}},
     "returns": ["ok", "demand", "from", "status", "ledger_event"],
     "errors": ["MISSING_FIELD", "NOT_FOUND", "CONFLICT", "VALIDATION"]},
    {"id": "custom-suite", "method": "POST", "path": "/api/custom-suite", "capability": "custom-suite",
     "summary": "人工特卷：自选场景清单成卷（不经规则）；场景须存在且非淘汰，与规则卷同构。"
                "30 分钟滑窗内相同成员指纹再次提交返回 CONFLICT/409（details.confirm_required=true，"
                "含既有卷编号），带 confirm=true 或新 client_ref 二次确认后放行",
     "params": {"body": {**Q_PROJECT,
                          "scenario_ids": {"type": "array", "items": {"type": "string"},
                                           "required": True, "desc": "入选场景编号列表"},
                          "iteration_ref": {"type": "string", "required": False},
                          "note": {"type": "string", "required": False, "desc": "特卷说明"},
                          "client_ref": {"type": "string", "required": False, "desc": "幂等键"},
                          "confirm": {"type": "boolean", "required": False,
                                      "desc": "二次确认：30 分钟滑窗内已组过同成员特卷时确认继续"}}},
     "returns": ["ok", "suite_id", "members", "build_mode", "non_active", "ledger_event",
                 "fingerprint"],
     "errors": ["MISSING_FIELD", "NOT_FOUND", "VALIDATION", "CONFLICT"]},
    {"id": "bench-catch", "method": "POST", "path": "/api/bench-catch",
     "capability": "bench-catch",
     "summary": "考卷抓住率判定：按探针清单看注入的缺陷是否被对应场景卡判失败，"
                "追加 BENCH-xxx.catch.jsonl；无探针清单时 status=not_applicable"
                "（未注入 ≠ 100% 抓住），并被 bench-trend 记为阻断型事件",
     "params": {"body": {**Q_PROJECT,
                         "bench": {"type": "string", "required": True,
                                   "desc": "标尺卷编号，如 BENCH-006（也接受 bench_id）"},
                         "bench_id": {"type": "string", "required": False,
                                      "desc": "bench 的别名"},
                         "suite": {"type": "string", "required": True,
                                   "desc": "场景集编号 SUITE-xxxx（也接受 suite_id）"},
                         "suite_id": {"type": "string", "required": False,
                                      "desc": "suite 的别名"},
                         "probes": {"type": "string", "required": False,
                                    "desc": "探针清单路径（缺省 bench/<卷>.probes.json）"}}},
     "returns": ["ok", "project", "bench_id", "bench_ref", "suite_id",
                 "snapshot_project", "members_hash", "report", "probes_file",
                 "status", "total", "caught", "catch_rate", "control_violations",
                 "gate", "probes", "catch_file", "reason", "note"],
     "errors": ["MISSING_FIELD", "NOT_FOUND", "VALIDATION"],
     "note": "系统不内置执行者：注入缺陷版本由外置执行者在独立工作区造好，探针清单声明"
             "'哪个缺陷应由哪张卡抓住'。判定口径取并集（F1/F2、observed.result.status=fail|blocked、"
             "total < pass_line）。阴性探针 expect=clean 用于发现'整卷乱判失败'。"
             "catch_rate 必须 1.0 且阴性探针无误报才算通过；未通过或未测一律阻断转守护。"},
    {"id": "report", "method": "POST", "path": "/api/report", "capability": "report",
     "summary": "评估回写（一卷一卡）：demand_id 对应卷级卡，evidence.scenario_evals 逐场景评分（须覆盖卡内全部场景），"
                "带 observed 时按判据断言机检并写 machine_checks/machine_coverage/machine_divergence，"
                "另跑判据集顶层 invariants 写 machine_invariants/machine_invariant_summary；"
                "归档卷级报告并自动流转 delivered→evaluated；逐场景记台账、逐场景 F1/F2 回流；scenario_id 为遗留路径仅挂台账",
     "params": {"body": {**Q_PROJECT,
                         "demand_id": {"type": "string", "required": False,
                                       "desc": "需求卡编号（推荐：报告归档+自动结单，与 scenario_id 二选一）"},
                         "scenario_id": {"type": "string", "required": False,
                                         "desc": "场景编号（遗留路径，仅挂台账）"},
                         "actor": {"type": "string", "required": False,
                                   "desc": "评估方，记入报告与流转历史（智能体令牌调用时以服务端注入为准）"},
                         "bench_ref": {"type": "string", "required": False,
                                       "desc": "标尺卷编号（可选报告坐标，如 BENCH-001）；"
                                               "非空时须有令牌映射的 strategy_version，否则 VALIDATION"},
                         "evidence": {"type": "object", "required": True,
                                      "desc": "{scenario_evals:[{scenario_id,scores:{D1..D5},total,"
                                              "failure_levels,summary,observed?,new_failure_mode?}],summary,bench_ref?}；"
                                              "observed 为观测对象（字段见 fields），未提供记 no_observation；"
                                              "载荷里的 actor/strategy_version 不生效"}}},
     "returns": ["ok", "demand", "report_id", "demand_status", "evaluated", "avg_total",
                 "failed_scenarios", "prd_for", "bench_ref", "strategy_version",
                 "ledgered", "legacy_mode", "machine_checks", "machine_coverage",
                 "machine_invariants", "machine_invariant_summary", "machine_divergence"],
     "fields": REPORT_FIELD_DECLS,
     "errors": ["MISSING_FIELD", "NOT_FOUND", "VALIDATION", "CONFLICT"],
     "note": "卷级报告顶层带可选 bench_ref / strategy_version 坐标（缺省 null，旧报告读取兼容）；"
             "时间复用 evaluated_at。strategy_version 由服务端按令牌映射注入，不信任载荷自报。"
             "判据断言非法或恒真（is_vacuous）时整份报告 VALIDATION 拒收，不静默放行。"},
    {"id": "close-suite", "method": "POST", "path": "/api/close-suite",
     "capability": "close-suite",      "summary": "关轮：suite 置 closed 并回写成员结论（优先取本卷卷级报告的逐场景评分，遗留数据回落台账最近一条）",
     "params": {"body": {**Q_PROJECT, "suite_id": {"type": "string", "required": True},
                         "note": {"type": "string", "required": False}}},
     "returns": ["ok", "suite_id", "status", "members", "passed", "ledger_event"],
     "errors": ["MISSING_FIELD", "NOT_FOUND", "CONFLICT"]},
]

# 智能体接入端点并入总表（鉴权分层见 x-sf-agent-endpoints：
# AGENT_ENDPOINTS 任何有效凭据可调；AGENT_ADMIN_ENDPOINTS 仅管理员）
ENDPOINTS = ENDPOINTS + AGENT_ENDPOINTS + AGENT_ADMIN_ENDPOINTS

# ---------------------------------------------------------------- 汇总输出

def _cap_index():
    return {c[0]: {"cli": c[1], "http": c[2], "mcp": c[3]} for c in CAPABILITIES}


def capabilities():
    """三端能力矩阵 + 差集（差集恒为空时表示三端完全对齐）。"""
    rows = []
    diff = {"cli_missing": [], "http_missing": [], "mcp_missing": []}
    for name, cli, http, mcp in CAPABILITIES:
        rows.append({"capability": name, "cli": cli, "http": http, "mcp": mcp})
        if not cli:
            diff["cli_missing"].append(name)
        if not http:
            diff["http_missing"].append(name)
        if not mcp:
            diff["mcp_missing"].append(name)
    return {"version": VERSION, "contract_version": CONTRACT_VERSION,
            "matrix": rows, "count": len(rows), "diff": diff,
            "aligned": not any(diff.values())}


def enums():
    return {"version": VERSION, "enums": ENUMS,
            "state_machines": STATE_MACHINES,
            "proposal_ops": {k: v["summary"] for k, v in PROPOSAL_OPS.items()}}


def _schema_of(fields):
    """把简化字段说明转成 JSON Schema（object）。"""
    if not fields:
        return {"type": "object", "properties": {}}
    props, required = {}, []
    for name, f in fields.items():
        prop = {"type": f.get("type", "string"), "description": f.get("desc", "")}
        if "enum" in f:
            prop["enum"] = f["enum"]
        if "example" in f:
            prop["examples"] = [f["example"]]
        props[name] = prop
        if f.get("required", True):
            required.append(name)
    out = {"type": "object", "properties": props,
           "additionalProperties": False}
    if required:
        out["required"] = required
    return out


def body_schema(endpoint):
    body = endpoint.get("params", {}).get("body") or {}
    return _schema_of({k: {"type": v.get("type", "string"),
                           "required": v.get("required", False),
                           "desc": v.get("desc", "")} for k, v in body.items()})


def proposal_schema():
    """propose 载荷的 oneOf 变体（每种 op 一分支）。"""
    branches = []
    for op, spec in PROPOSAL_OPS.items():
        fields = dict(PROPOSAL_ENVELOPE)
        fields["op"] = {"type": "string", "required": True, "desc": f"固定为 {op}",
                        "example": op}
        for key in spec["required"] + [k for k in spec["optional"] if k not in fields]:
            if key in fields:
                fields[key] = dict(fields[key], required=True if key in spec["required"] else False)
            elif key in spec["fields"]:
                fields[key] = dict(spec["fields"][key],
                                   required=key in spec["required"])
            else:
                fields[key] = {"type": "object", "required": key in spec["required"],
                               "desc": spec["summary"]}
        schema = _schema_of(fields)
        # op 用 const 锁定变体
        schema["properties"]["op"] = {"const": op, "type": "string"}
        schema["title"] = op
        schema["description"] = f"{spec['summary']}；审批要求：{spec['approval']}"
        branches.append(schema)
    return {"oneOf": branches}


def openapi(server_base="http://127.0.0.1:8765"):
    paths = {}
    for ep in ENDPOINTS:
        item = {"operationId": ep["id"].replace("-", "_"),
                "summary": ep["summary"],
                "tags": [ep["capability"]],
                "responses": {
                    "200": {"description": "成功",
                            "content": {"application/json": {
                                "schema": {"type": "object",
                                           "x-returns": ep.get("returns", [])}}}},
                    **{str(ERROR_CODES[c]["http"]): {
                        "description": f"{c}: {'/'.join(x for x in ep['errors'] if ERROR_CODES[x]['http'] == ERROR_CODES[c]['http']) or '错误'}"
                        } for c in sorted({c for c in ep.get("errors", [])},
                                         key=lambda x: (ERROR_CODES[x]["http"], x))},
                    "default": {"description": "结构化错误：见 components.schemas.Error"},
                }}
        params = []
        for name, spec in (ep.get("params", {}).get("query") or {}).items():
            p = {"name": name, "in": "query", "required": spec.get("required", False),
                 "schema": {"type": spec.get("type", "string")}}
            if spec.get("desc"):
                p["description"] = spec["desc"]
            if spec.get("enum"):
                p["schema"]["enum"] = spec["enum"]
            params.append(p)
        if params:
            item["parameters"] = params
        body = ep.get("params", {}).get("body")
        if body is not None:
            item["requestBody"] = {"required": True, "content": {
                "application/json": {"schema": body_schema(ep)}}}
        if ep.get("note"):
            item["description"] = ep["note"]
        if ep.get("fields"):
            item["x-sf-fields"] = ep["fields"]
        paths[ep["path"]] = {ep["method"].lower(): item}
    return {
        "openapi": "3.1.0",
        "info": {"title": "Scenario Forge API",
                 "version": VERSION,
                 "description": "场景库系统接入契约。业务逻辑单点实现于 forge.py，"
                                "HTTP 与 MCP 均转接同一实现。错误统一 "
                                + ERROR_ENVELOPE
                                + "。项目名优先级：POST 体 project > 查询串 project > default（HTTP）；"
                                  "--project（CLI/MCP）。"},
        "servers": [{"url": server_base, "description": "本地回环（默认无鉴权）"}],
        "paths": paths,
        "components": {"schemas": {
            "Error": {
                "type": "object",
                "required": ["error"],
                "properties": {"error": {
                    "type": "object",
                    "required": ["code", "message"],
                    "properties": {
                        "code": {"type": "string", "enum": sorted(ERROR_CODES)},
                        "message": {"type": "string"},
                        "details": {"type": "object"},
                    }}},
            },
            "Scenario": _schema_of({
                "id": _s("场景编号 SC-NNN"), "persona_anchor": _s("画像编号 P-NNN"),
                "task": _s("任务"), "expected_outcome": _s("预期结果"),
                "failure_modes": _s("失败模式", typ="array"),
                "acceptance_ref": _s("判据引用"), "status": _s("状态"),
                "task_axis": _s("任务轴 id", required=False),
                "persona_name": _s("画像显示名（并置）", required=False),
            }),
        }},
        "x-sf-version": VERSION,
        "x-sf-contract-version": CONTRACT_VERSION,
        "x-sf-error-codes": ERROR_CODES,
        "x-sf-enums": ENUMS,
        "x-sf-state-machines": STATE_MACHINES,
        "x-sf-proposal-ops": PROPOSAL_OPS,
        "x-sf-proposal-schema": proposal_schema(),
        "x-sf-capabilities": capabilities(),
        "x-sf-agent-endpoints": {
            "any_valid_credential": [e["path"] for e in AGENT_ENDPOINTS],
            "admin_only": [e["path"] for e in AGENT_ADMIN_ENDPOINTS],
        },
        "x-sf-mcp-http": MCP_HTTP,
        "x-sf-tool-groups": TOOL_GROUPS,
        "x-sf-human-only-tools": sorted(HUMAN_ONLY_TOOLS),
        "x-sf-role-presets": ROLE_PRESETS,
    }


def _endpoint_index():
    """端点索引：只给 id/method/path/summary/capability，用于「找端点」。"""
    return [{k: ep[k] for k in ("id", "method", "path", "capability", "summary")
             if k in ep} for ep in ENDPOINTS]


def _endpoint_detail(eid):
    for ep in ENDPOINTS:
        if ep["id"] == eid:
            out = {k: ep[k] for k in ("id", "method", "path", "capability", "summary")
                    if k in ep} | {
                "params": ep.get("params", {}),
                "returns": ep.get("returns", []),
                "errors": ep.get("errors", [])}
            if ep.get("fields"):
                out["fields"] = ep["fields"]
            if ep.get("note"):
                out["note"] = ep["note"]
            return out
    raise KeyError(eid)


CONTRACT_SECTIONS = ["endpoints", "enums", "state_machines", "proposal_ops",
                     "error_codes", "capabilities", "mcp_http", "notes"]
CONTRACT_CORE = ["enums", "state_machines", "proposal_ops", "error_codes", "notes"]


def describe(section=None, endpoint=None):
    """接入契约，按粒度切片。

    - 无参：核心语义（枚举/状态机/提案 op/错误码/口径）+ 分区目录，约 8 KB；
    - section=<分区>：只给该分区；section="endpoints" 给索引（不含 params/returns）；
    - endpoint=<id>：单个端点全量，section 被忽略；
    - section="all"：全量（含全部端点明细，约 40 KB），兼容旧调用。
    """
    if endpoint:
        try:
            detail = _endpoint_detail(endpoint)
        except KeyError:
            raise ValueError(f"未知端点 {endpoint}；可用 id 见 section='endpoints'")
        return {"version": VERSION, "contract_version": CONTRACT_VERSION,
                "endpoint": detail}
    if section and section not in CONTRACT_SECTIONS + ["all"]:
        raise ValueError(f"未知分区 {section}；可用：{CONTRACT_SECTIONS + ['all']}")

    full = {
        "version": VERSION,
        "contract_version": CONTRACT_VERSION,
        "protocol": PROTOCOL,
        "error_envelope": ERROR_ENVELOPE,
        "error_codes": ERROR_CODES,
        "enums": ENUMS,
        "state_machines": STATE_MACHINES,
        "proposal_ops": PROPOSAL_OPS,
        "capabilities": capabilities(),
        "mcp_http": MCP_HTTP,
        "endpoints": [{k: ep[k] for k in ("id", "method", "path", "capability", "summary",
                                          "fields")
                       if k in ep} | {"params": ep.get("params", {}),
                                      "returns": ep.get("returns", []),
                                      "errors": ep.get("errors", [])}
                      for ep in ENDPOINTS],
        "notes": {
            "idempotency": "写操作接受 client_ref；同键重复提交返回已有记录（duplicate=true）",
            "pagination": "全部增长型列表（scenarios/pending/demands/reports/suites/"
                          "ledger/agent-activity/agents/runs/run-detail events）支持 "
                          "limit/offset：默认 20，上限 500 "
                          "超限夹紧并回传实际 limit；响应带 total/count/offset/limit/truncated"
                          "（pending 三个结果集另带 pending_total/auto_total/history_total "
                          "及各自 truncated，旧 count/auto_count/history_count 仍为全量总数；"
                          "ledger 带全库 ops facet；agent-activity 带 stats_24h 全量 24h 聚合）；"
                          "筛选在分页前生效，counts/by_status/聚合指标保持过滤后全量口径；"
                          "limit=0/非整数/负数/负 offset 统一返回 VALIDATION",
            "auth": "默认本地回环无鉴权；--token 后管理员用 X-SF-Token 头或 sf_session 会话 Cookie，"
                     "智能体用 Bearer/X-SF-Agent-Token sfk_…（按项目×能力组授权），人专属操作 403 HUMAN_ONLY",
            "async": "不提供异步任务接口：本地回环 + 单项目数据量小；单次超时 "
                     "HTTP 30s / MCP 60s，超时返回 TIMEOUT，建议拆分批量操作",
            "project_default": "请求体或查询串不带 project 时回落 default；智能体令牌若未授权 default，"
                               "会得到 403 FORBIDDEN_SCOPE（details.allowed 列出已授权项目、details.hint 说明如何补 project）",
            "param_aliases": "兼容简写：suite→suite_id、demand→demand_id、scenario→scenario_id、"
                             "bench→bench_ref、status→to；显式规范字段优先。契约与报错一律用规范名",
            "mcp_transports": "两种：stdio（scripts/mcp-server.py，本机子进程）与 "
                             "Streamable HTTP（POST /mcp，远程/容器/多机）；两者工具表与 scope 口径相同",
        },
    }

    if section in (None, ""):
        out = {k: full[k] for k in ("version", "contract_version", "protocol")}
        out.update({k: full[k] for k in CONTRACT_CORE})
        out["sections"] = {
            "endpoints": {"count": len(full["endpoints"]),
                          "get": "section=endpoints 取索引（id/method/path/summary），"
                                 "endpoint=<id> 取单端点全量"},
            "capabilities": {"count": len(full["capabilities"]["matrix"]),
                             "get": "section=capabilities"},
            "mcp_http": {"count": len(full["mcp_http"]), "get": "section=mcp_http"},
            "notes": {"count": len(full["notes"]), "get": "section=notes"},
        }
        out["hint"] = ("默认只给语义与目录；端点用 endpoint=<id>，端点清单用 section=endpoints，"
                       "全量用 section=all（约 40 KB，不建议智能体默认读）")
        return out
    if section == "all":
        return full
    if section == "endpoints":
        return {"version": VERSION, "contract_version": CONTRACT_VERSION,
                "count": len(ENDPOINTS), "endpoints": _endpoint_index(),
                "hint": "这是索引；单个端点全量用 endpoint=<id>"}
    return {"version": VERSION, "contract_version": CONTRACT_VERSION, section: full[section]}
