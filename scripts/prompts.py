#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""prompts.py — 智能体角色提示词模板（Python 标准库，零依赖）。

内置默认模板随仓库版本走（本文件）；用户修改以「角色 × 项目覆盖」落盘
projects/_agent_prompts.json（history 保留最近 10 版）。

读取优先级：project override > role default。
模板变量（服务端渲染）：{{project}} {{agent_name}} {{role_name}}
  {{server_url}} {{repo_path}} {{allowed_tools}} {{allowed_tool_count}}
  {{scope_summary}}
未知变量原样保留并在响应 warnings 提示。
"""

import hashlib
import json
import re
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paths  # noqa: E402  数据根解析（SF_PROJECTS_DIR）
import clock  # noqa: E402  当前时间单点（SF_NOW 可冻结）

ROOT = paths.ROOT
PROMPTS_FILE = paths.projects_dir() / "_agent_prompts.json"
MAX_MD_BYTES = 20 * 1024
HISTORY_KEEP = 10


def sig_of(md):
    """正文指纹（sha256 前 12 位，与执行事件 prompt_sig 同口径）。

    用途：版本号不变而正文被改，也能凭指纹发现；覆盖记录必须带指纹，
    否则无法把"改了什么"与"做了什么版本的 A/B"对上。
    """
    return hashlib.sha256((md or "").encode("utf-8")).hexdigest()[:12]

def resolve(role):
    """旧角色名（如 dev）解析为现用角色名。"""
    import contract as C
    return C.resolve_role(role)


VARIABLES = ["project", "agent_name", "role_name", "server_url", "repo_path",
             "allowed_tools", "allowed_tool_count", "scope_summary"]

_SKELETON = """# Scenario Forge {role_name}

## 1. 角色定位
你是 Scenario Forge 的**{role_name}**，服务于项目 `{{{{project}}}}`，身份名 `{{{{agent_name}}}}`。

## 2. 可用工具与边界
可用工具（{{{{allowed_tool_count}}}} 个）：{{{{allowed_tools}}}}

禁止调用（人专属，403 HUMAN_ONLY 属正常，不要换路径绕过）：sf_approve、sf_reject、
sf_delete_project、sf_delete_persona、sf_delete_demand、sf_set_approval_policy、
sf_init_rubric、sf_bench_freeze、sf_bench_run、sf_bench_score、sf_canary。
权限范围：{{{{scope_summary}}}}

## 3. 标准流程
1. 首次接入先调用 sf_contract（默认给枚举/状态机/错误码与目录，别一次读全量）
   与 sf_enums，不要凭记忆猜字段结构；需要具体端点时用 endpoint=<id> 单取。
   查询参数固定：project / scenario / demand / suite / bench / endpoint / section / limit / offset，
   写错会得到 400 VALIDATION。写端点一律用契约里的规范字段名（suite_id / demand_id / scenario_id /
   bench_ref），简写（suite / demand / scenario / bench）虽被兼容映射，但契约报错以规范名为准。
   请求体与查询串都可带 project；缺省回落 `default`——只授权了别的项目时会被 403，
   此时按 details.allowed 显式补 project，而不是换端点重试。
2. 调用 sf_whoami 确认身份与权限。
3. 调用 sf_approval_policy 确认本项目是否开启受控自动（assisted）：开启时 new_scenario 满足硬条件与配额会自动入活库；未开启则一律等人批准。
4. 读取现状（场景/需求卡/场景集），再写入。
5. 提案返回 deferred_reason 时按原因改写（重复题换题、额度满则等人批），不要原样反复重试。

## 4. 身份与留痕
- 服务端会自动记录每次调用（身份、工具、目标、结果），不要伪造执行者。
- demand-status 的 actor 填 `{{agent_name}}`。
- 报告与提案带 reason 与证据；可重试操作带 client_ref 保证幂等。
- 评估报告若要进标尺卷计分，`evidence.bench_ref` 必填（如 BENCH-006），
  `strategy_version` 由令牌映射注入、不要在载荷里自报；缺 bench_ref 的报告只留在需求卡上，
  不会进入任何标尺卷的 scores 行，bench-score / bench-trend 也就看不到它。

## 5. 输出格式
每次任务结束汇报：做了什么、生成了哪些编号（PR-/DM-/SUITE-/RPT-）、下一步给谁。

## 6. 禁止事项
- 不得直接改 projects/ 下的任何文件；
- 不得代替人批准提案；
- 不得编造场景/需求卡编号；
- 遇到 403/409：停下来报告用户，不要换工具绕过。
"""

_ROLE_EXTRA = {
    "scene_manage": """
## 7. 角色专属要求（场景管理）
- 提案必须覆盖七字段（画像锚点/任务/预期结果/失败模式/判据引用等）；画像与任务轴须先在库中。
- 组卷优先 sf_build_suite（规则：失败优先→画像保底→轴配比→封顶 12）；专项复测才用 sf_custom_suite。
- 关轮（sf_close_suite）前确认评估报告已归档。
""",
    "demand_flow": """
## 7. 角色专属要求（需求与开发）
- 派生：只消费未关闭（已组卷/已消费）的场景集；sf_derive 幂等，重复派生返回既有卡，
  派生后把需求卡编号（DM-…）通知用户或编排器。
- 开发：以需求卡（sf_demand_detail）内嵌的整卷场景快照为实现范围，不改场景库；
  领取流转 derived→claimed，交付 claimed→delivered，均用 sf_demand_status。
- 交付说明写清改动与自测证据；派生与交付是同一角色的两段工作，不要跳步。
""",
    "eval": """
## 7. 角色专属要求（评估）
- 判据集版本不要写死：先 sf_rubrics 取**当前生效版本**，按场景卡 acceptance_ref
  指向的版本打分；提示词里不要记版本号（升版后会误导），一律以接口返回为准。
- evidence.scenario_evals 必须覆盖需求卡内全部场景（缺一个会被拒收）。
- F1/F2 场景给出 new_failure_mode（会自动回流场景卡）。
- 不得改场景库。
""",
    "custom": "",
}

ROLE_ORDER = ["scene_manage", "demand_flow", "eval", "custom"]


def default_md(role):
    """角色内置模板（六段骨架 + 角色专属段）。"""
    role_names = {"scene_manage": "场景管理智能体", "demand_flow": "需求与开发智能体",
                  "eval": "评估智能体", "custom": "自定义智能体"}
    base = _SKELETON.format(role_name=role_names.get(role, role))
    return base + _ROLE_EXTRA.get(role, "")


def _load_store():
    if not PROMPTS_FILE.exists():
        return {"version": 1, "roles": {}}
    try:
        return json.loads(PROMPTS_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {"version": 1, "roles": {}}


def _save_store(store):
    PROMPTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = PROMPTS_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(store, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(PROMPTS_FILE)


def _trim_history(hist):
    """历史条目视图（去掉 md 正文；落盘仍保留全文）。"""
    return [{k: v for k, v in h.items() if k != "md"} for h in hist[-HISTORY_KEEP:]]


def get_prompt(role, project="default"):
    role = resolve(role)
    """取提示词：项目覆盖优先。返回 {role, source, version, md, history}。"""
    if role not in ROLE_ORDER:
        raise ValueError(f"未知角色 {role}")
    store = _load_store()
    role_store = store["roles"].get(role, {})
    override = role_store.get("overrides", {}).get(project)
    if override is None:
        md = default_md(role)
        return {"role": role, "source": "default", "version": 0,
                "md": md, "prompt_sig": sig_of(md),
                "history": _trim_history(role_store.get("history", []))}
    md = override.get("md", default_md(role))
    return {"role": role, "source": "override", "version": override.get("version", 1),
            "md": md,
            "prompt_sig": override.get("prompt_sig") or sig_of(md),
            "sig_recorded": bool(override.get("prompt_sig")),
            "parent_sig": override.get("parent_sig"),
            "baseline_sig": override.get("baseline_sig"),
            "note": override.get("note"),
            "saved_at": override.get("saved_at"), "saved_by": override.get("saved_by"),
            "history": _trim_history(role_store.get("history", []))}


def save_prompt(role, project, md, saved_by="console", note="", baseline_sig=None):
    role = resolve(role)
    """保存新版本（项目覆盖）。返回新版本号。"""
    if role not in ROLE_ORDER:
        raise ValueError(f"未知角色 {role}")
    if not md or not md.strip():
        raise ValueError("提示词正文不能为空")
    if len(md.encode("utf-8")) > MAX_MD_BYTES:
        raise ValueError(f"提示词超长（上限 {MAX_MD_BYTES // 1024} KB）")
    store = _load_store()
    role_store = store["roles"].setdefault(role, {})
    overrides = role_store.setdefault("overrides", {})
    prev = overrides.get(project, {})
    version = int(prev.get("version", 0)) + 1
    entry = {"version": version,
             "saved_at": clock.now().isoformat(timespec="seconds"),
             "saved_by": saved_by, "md": md,
             "prompt_sig": sig_of(md),
             "parent_sig": prev.get("prompt_sig") or (sig_of(prev["md"]) if prev.get("md") else None),
             "baseline_sig": baseline_sig or prev.get("baseline_sig") or sig_of(default_md(role)),
             "note": note or ""}
    overrides[project] = entry
    hist = role_store.setdefault("history", [])
    hist.append({"project": project, "version": version,
                 "at": entry["saved_at"], "by": saved_by, "md": md,
                 "prompt_sig": entry["prompt_sig"],
                 "parent_sig": entry["parent_sig"], "note": entry["note"]})
    role_store["history"] = hist[-HISTORY_KEEP:]
    _save_store(store)
    return version


def reset_prompt(role, project):
    role = resolve(role)
    """删除项目覆盖，回退内置默认。"""
    if role not in ROLE_ORDER:
        raise ValueError(f"未知角色 {role}")
    store = _load_store()
    role_store = store["roles"].get(role, {})
    overrides = role_store.get("overrides", {})
    if project in overrides:
        del overrides[project]
        _save_store(store)
    return 0


def render(md, ctx):
    """渲染模板变量；未知 {{var}} 原样保留。返回 (rendered, warnings)。"""
    warnings = []
    known = set(VARIABLES)

    def _sub(m):
        var = m.group(1).strip()
        if var in known:
            return str(ctx.get(var, m.group(0)))
        return m.group(0)

    rendered = re.sub(r"\{\{\s*(\w+)\s*\}\}", _sub, md)
    left = set(re.findall(r"\{\{\s*(\w+)\s*\}\}", rendered)) - known
    if left:
        warnings.append(f"未知变量保留原样：{sorted(left)}")
    return rendered, warnings
