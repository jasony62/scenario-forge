#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""mcp-server.py — Scenario Forge 的 MCP (Model Context Protocol) stdio 服务。

把 forge.py 的全部能力映射为 MCP 工具，供外部智能体（如 TeleAgent）
以标准 MCP 协议接入场景库。契约单点在 scripts/contract.py
（枚举/状态机/能力矩阵/proposal op 变体），本文件不重复定义业务口径。

零第三方依赖：MCP 用 JSON-RPC 2.0 over stdio 手写实现。

执行模式（设计文档 §5.4）：
  - HTTP 网关模式（推荐，配置 SF_AGENT_TOKEN 后自动启用）：所有工具调用经
    scripts/server.py 统一鉴权（项目×能力组 scope），台账号/事件日志/run 由服务端记录；
    环境变量 SF_SERVER_URL（默认 http://127.0.0.1:8765）、SF_AGENT_TOKEN（sfk_…）、
    SF_PROJECT（参数缺省值）、SF_RUN_ID（透传 X-SF-Run-Id）。
  - 本机 CLI 模式（未设 SF_AGENT_TOKEN，或 SF_LEGACY_CLI=1 强制）：直接起
    forge.py 子进程（管理员/调试通道，不受 scope 约束）。
  - sf_whoami / sf_get_prompt / sf_heartbeat 三个元工具始终走 HTTP（无 CLI 等价物）。

返回结构：
  tools/call 的 result = {content:[{type:"text", text:JSON字符串}],
                          structuredContent: <解析后的结构>,
                          isError: bool}
  客户端可直接读 structuredContent（无需二次 parse）；
  兼容旧客户端读 content[0].text 再 JSON.parse。
  forge 失败时 structuredContent = {"ok":false,"error":{"code","message","details"}},
  错误码枚举与 HTTP 一致（见 contract.ERROR_CODES）。

权限模型：approve/reject/delete-project 三个高影响操作在工具描述标注
「需人在 Web 控制台或明确授权后执行」；其余按 forge.py 自身校验工作。
"""

import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import contract as C  # noqa: E402
import prompts as PR  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
FORGE = ROOT / "scripts" / "forge.py"
PROTOCOL_VERSION = "2024-11-05"

# ------------------------------------------------------------ 运行环境（模式选择）
SERVER_URL = (os.environ.get("SF_SERVER_URL") or "http://127.0.0.1:8765").rstrip("/")
AGENT_TOKEN = os.environ.get("SF_AGENT_TOKEN") or ""
DEFAULT_PROJECT = os.environ.get("SF_PROJECT") or ""
RUN_ID = os.environ.get("SF_RUN_ID") or ""
LEGACY_CLI = os.environ.get("SF_LEGACY_CLI") == "1"
HTTP_TIMEOUT = 60          # 与既有 MCP 超时对齐（HTTP 30s/MCP 60s）

USE_HTTP = bool(AGENT_TOKEN) and not LEGACY_CLI

ERR_PREFIX = "[SFERR]"



# ---------------------------------------------------------------- 工具面定义
# 每项：name / description / input_schema / args(参数→命令行) / annotate
# annotate: "read" 只读；"write" 写入（含提案）；"human" 高影响，须人批准/确认


def _cli_args(fixed, mapping, kwargs):
    """组装 CLI 参数：全局参数（--project 等）必须前置在子命令名之前，
    子命令专属参数追加在后（argparse 全局参数不认子命令之后的位置）。"""
    global_flags = ["--project"]
    pre, post = [], list(fixed)
    for key, flags in mapping.items():
        v = kwargs.get(key)
        if v is None or v == "":
            continue
        pair = flags + [str(v)]
        if isinstance(flags, list) and flags and flags[0] in global_flags:
            pre.extend(pair)
        else:
            post.extend(pair)
    return pre + post


def _p(name, desc):
    """参数简写：字符串型。"""
    return {"type": "string", "description": desc}


def _intp(name, desc):
    return {"type": "integer", "description": desc}


RETOPTS = "（返回：本项目数据 JSON；错误时 structuredContent.error 带 code/message/details）"


def _bench_freeze_cli(kw):
    """bench-freeze 参数 → CLI（成员列表展开为多个 --scenario）。"""
    args = ["--project", kw.get("project") or DEFAULT_PROJECT or "default", "bench-freeze"]
    if kw.get("bench_id"):
        args += ["--bench-id", str(kw["bench_id"])]
    members = []
    for key in ("members", "scenarios", "scenario_ids"):
        val = kw.get(key)
        if isinstance(val, list):
            members.extend(str(x) for x in val)
        elif isinstance(val, str) and val:
            members.append(val)
    for sid in members:
        args += ["--scenario", sid]
    if kw.get("suite"):
        args += ["--suite", str(kw["suite"])]
    if kw.get("rubric_ref"):
        args += ["--rubric-ref", str(kw["rubric_ref"])]
    if kw.get("pass_line") is not None and kw.get("pass_line") != "":
        args += ["--pass-line", str(kw["pass_line"])]
    if kw.get("note") is not None and kw.get("note") != "":
        args += ["--note", str(kw["note"])]
    by = kw.get("frozen_by") or kw.get("by")
    if by:
        args += ["--by", str(by)]
    return args


def _bench_freeze_body(kw):
    body = {"project": _pj(kw)}
    for key in ("bench_id", "members", "scenarios", "scenario_ids", "suite",
                "rubric_ref", "pass_line", "note", "frozen_by", "by"):
        v = kw.get(key)
        if v is not None and v != "":
            body[key] = v
    return None, body


def _bench_run_cli(kw):
    """bench-run 参数 → CLI（bench/bench_id 别名兼容）。"""
    args = ["--project", _pj(kw), "bench-run"]
    bench = kw.get("bench") or kw.get("bench_id")
    if bench:
        args += ["--bench", str(bench)]
    if kw.get("run_id"):
        args += ["--run-id", str(kw["run_id"])]
    if kw.get("repeat") not in (None, ""):
        args += ["--repeat", str(kw["repeat"])]
    return args


def _bench_run_body(kw):
    body = {"project": _pj(kw)}
    bench = kw.get("bench") or kw.get("bench_id")
    if bench:
        body["bench"] = str(bench)
    for key in ("run_id", "repeat"):
        v = kw.get(key)
        if v is not None and v != "":
            body[key] = v
    return None, body


def _bench_score_cli(kw):
    """bench-score 参数 → CLI（bench/bench_id、suite/suite_id 别名兼容）。"""
    args = ["--project", _pj(kw), "bench-score"]
    bench = kw.get("bench") or kw.get("bench_id")
    if bench:
        args += ["--bench", str(bench)]
    suite = kw.get("suite") or kw.get("suite_id")
    if suite:
        args += ["--suite", str(suite)]
    if kw.get("repeat") not in (None, ""):
        args += ["--repeat", str(kw["repeat"])]
    if kw.get("strategy_version") not in (None, ""):
        args += ["--strategy-version", str(kw["strategy_version"])]
    return args


def _bench_catch_body(kw):
    body = {"project": _pj(kw)}
    bench = kw.get("bench") or kw.get("bench_id")
    if bench:
        body["bench"] = str(bench)
    suite = kw.get("suite") or kw.get("suite_id")
    if suite:
        body["suite"] = str(suite)
    if kw.get("probes"):
        body["probes"] = str(kw["probes"])
    return None, body


def _bench_score_body(kw):
    body = {"project": _pj(kw)}
    bench = kw.get("bench") or kw.get("bench_id")
    if bench:
        body["bench"] = str(bench)
    suite = kw.get("suite") or kw.get("suite_id")
    if suite:
        body["suite"] = str(suite)
    for key in ("repeat", "strategy_version"):
        v = kw.get(key)
        if v is not None and v != "":
            body[key] = v
    return None, body


TOOLS = [
    # ---------- 自省（智能体接入第一步）
    {
        "name": "sf_contract",
        "description": "接入契约，按粒度取：无参＝核心语义（枚举/四套状态机/提案七种 op/"
                       "错误码/口径）+ 分区目录（约 10 KB）；section=<分区> 取单个分区；"
                       "section=endpoints 只给端点索引；endpoint=<id> 取单个端点全量；"
                       "section=all 才是全量（约 40 KB，不建议默认读）。" + RETOPTS,
        "inputSchema": {"type": "object", "properties": {
            "section": {"type": "string",
                        "enum": ["endpoints", "enums", "state_machines", "proposal_ops",
                                 "error_codes", "capabilities", "mcp_http", "notes", "all"],
                        "description": "分区名；缺省＝核心语义 + 分区目录"},
            "endpoint": {"type": "string",
                         "description": "端点 id（如 propose / report / pending）；给了就只回该端点全量"},
        }},
        "annotate": "read",
        "args": lambda kw: ["contract"]
        + (["--section", kw["section"]] if kw.get("section") else [])
        + (["--endpoint", kw["endpoint"]] if kw.get("endpoint") else []),
    },
    {
        "name": "sf_enums",
        "description": "枚举字典：场景状态/提案 op/需求卡状态/场景集状态/失败等级 F1-F4/"
                       "判据维度 D1-D5/错误码。含四套状态机的转移规则。" + RETOPTS,
        "inputSchema": {"type": "object", "properties": {}},
        "annotate": "read",
        "args": lambda kw: ["enums"],
    },
    # ---------- 项目
    {
        "name": "sf_projects",
        "description": "列出全部项目（返回 {projects:[...], default:'default'}）。只读。",
        "inputSchema": {"type": "object", "properties": {}},
        "annotate": "read",
        "args": lambda kw: ["projects"],
    },
    {
        "name": "sf_new_project",
        "description": "新建项目骨架（空 grid + 默认组卷规则）。建项目后需先加画像与设任务轴才能提场景。"
                       "返回 {ok,project,created}。",
        "inputSchema": {"type": "object", "properties": {
            "name": _p("name", "项目名"),
        }, "required": ["name"]},
        "annotate": "write",
        "args": lambda kw: ["new-project", "--name", kw["name"]],
    },
    {
        "name": "sf_rename_project",
        "description": "重命名项目目录（default 不可改名）。返回 {ok,from,to}。",
        "inputSchema": {"type": "object", "properties": {
            "old": _p("old", "现名"), "new": _p("new", "新名"),
        }, "required": ["old", "new"]},
        "annotate": "write",
        "args": lambda kw: ["rename-project", "--old", kw["old"], "--new", kw["new"]],
    },
    {
        "name": "sf_delete_project",
        "description": "【高影响·需人确认】删除项目（不可恢复）。需 confirm 与 name 一致二次确认；"
                       "default 与含未关闭场景集的项目拒删。返回 {ok,project,deleted}。",
        "inputSchema": {"type": "object", "properties": {
            "name": _p("name", "项目名"), "confirm": _p("confirm", "必须与 name 完全一致"),
        }, "required": ["name", "confirm"]},
        "annotate": "human",
        "args": lambda kw: ["delete-project", "--name", kw["name"], "--confirm", kw["confirm"]],
    },
    {
        "name": "sf_export_project",
        "description": "【管理】导出项目包 .sfproj.json：默认 scope=content（grid/规则/审批策略/"
                       "画像/场景/判据/场景集），scope=full 另含待审/需求卡/报告/台账。"
                       "返回包对象（format/format_version/counts/files）；文件正文在 files[].content。"
                       "用于备份、迁移、做示例。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "项目名，缺省 default"),
            "scope": _p("scope", "content（默认）或 full"),
        }},
        "annotate": "read",
        "args": lambda kw: (["--project", _pj(kw), "export-project"]
                            + (["--scope", kw["scope"]] if kw.get("scope") else [])),
    },
    {
        "name": "sf_import_project",
        "description": "【管理】导入项目包为新项目：不覆盖已有项目；先写临时目录、校验通过再整体改名。"
                       "bundle 传 sf_export_project 返回的整个对象。返回 {ok,project,scope,imported}。",
        "inputSchema": {"type": "object", "properties": {
            "name": _p("name", "导入后的项目名"),
            "bundle": {"type": "object", "description": "项目包对象",
                       "additionalProperties": True},
        }, "required": ["name", "bundle"]},
        "annotate": "write",
        "args": lambda kw: ["import-project", "--name", kw["name"],
                            "--json", json.dumps(kw["bundle"], ensure_ascii=False)],
    },
    # ---------- 只读查询
    {
        "name": "sf_stats",
        "description": "项目库况：覆盖率/状态分布/待审数/场景集/健康指标（驳回率、判据可判定率等）。只读。"
                       "返回 {project,coverage,status_distribution,pending,suites,health}。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "项目名，缺省 default"),
        }},
        "args": lambda kw: ["--project", kw.get("project") or "default", "stats"],
        "annotate": "read",
    },
    {
        "name": "sf_bench_list",
        "description": "标尺卷清单（只读）：枚举活项目 bench/ 下的 BENCH-xxx 清单，逐卷给出"
                       "卷面元数据（base_project/frozen_at/frozen_by/rubric_ref/pass_line/members_count）、"
                       "scores.rows 成绩行数与 strategy_versions 数、最近一行（mean_total/pass_rate/"
                       "f1_count/candidate/suite_id）、catch 状态（unmeasured/pass/blocking，含 catch_rate）、"
                       "probes 是否存在、以及 gate（训练/守护）决定。"
                       "summary 给出 benches/with_scores/empty/score_rows/catch_measured。"
                       "用途：先看清单再决定跑哪卷、哪卷还空着。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "活项目名，缺省 default"),
        }},
        "args": lambda kw: ["--project", kw.get("project") or "default", "bench-list"],
        "annotate": "read",
    },
    {
        "name": "sf_canary_result",
        "description": "金丝雀巡检结果（只读）：读 bench/CANARY-RESULT.json，不触发新巡检。"
                       "返回 {ok,project,exists,generated_at,version,counts:{total,by_status},canaries}；"
                       "exists=false 表示尚无结果（执行巡检本身是人专属 sf_canary，智能体不可调用）。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "活项目名，缺省 default"),
        }},
        "args": lambda kw: ["--project", kw.get("project") or "default", "canary-result"],
        "annotate": "read",
    },
    {
        "name": "sf_check",
        "description": "数据一致性巡检：孤儿引用/网格不一致/悬空场景集引用。只读。"
                       "返回 {project,ok,problems,checked}；发现问题 ok=false 但仍返回报告。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "项目名"),
        }},
        "args": lambda kw: ["--project", kw.get("project") or "default", "check"],
        "annotate": "read",
    },
    {
        "name": "sf_list_scenarios",
        "description": "按状态/画像/关键字过滤列场景（只读，编号并置画像名/任务轴名，支持 limit/offset 分页，筛选先于分页）。"
                       "status 取值 candidate/active/covered/deprecated，缺省全部。"
                       "返回 {count,total,truncated,scenarios:[{id,status,persona_anchor,"
                       "persona_name,task_axis,task,expected_outcome,failure_modes,acceptance_ref}]}。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "项目名"),
            "status": {"type": "string", "enum": ["candidate", "active", "covered", "deprecated"]},
            "persona": _p("persona", "画像锚点过滤（如 P-001）"),
            "q": _p("q", "关键字检索（id/任务/预期结果/画像/判据/失败模式）"),
            "limit": _intp("limit", "返回条数上限"),
            "offset": _intp("offset", "跳过的条数"),
        }},
        "args": lambda kw: _cli_args(["list"], {"project": ["--project"], "status": ["--status"],
                                                "persona": ["--persona"], "q": ["--q"],
                                                "limit": ["--limit"], "offset": ["--offset"]}, kw),
        "annotate": "read",
    },
    {
        "name": "sf_scenario_detail",
        "description": "场景详情：场景卡七字段 + 画像定义（锚点/负面属性）+ 判据维度全文 + "
                       "该场景台账历史 + 所属场景集。派生决策要它。"
                       "返回 {scenario,persona,rubric,history,suites}。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "项目名"), "scenario_id": _p("scenario_id", "场景编号 SC-NNN"),
        }, "required": ["scenario_id"]},
        "args": lambda kw: _cli_args(["scenario-detail"], {"project": ["--project"],
                       "scenario_id": ["--scenario"]}, kw),
        "annotate": "read",
    },
    {
        "name": "sf_demand_detail",
        "description": "需求卡详情：卡全文（任务/验收约束/预期结果/判据引用/状态流转历史）+ "
                       "归属场景集状态 + 最新按卡归档报告。开发领取、评估前看它。"
                       "返回 {demand,suite_status,report}。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "项目名"), "demand_id": _p("demand_id", "需求卡编号 DM-xxx"),
        }, "required": ["demand_id"]},
        "args": lambda kw: _cli_args(["demand-detail"], {"project": ["--project"],
                       "demand_id": ["--demand"]}, kw),
        "annotate": "read",
    },
    {
        "name": "sf_personas",
        "description": "画像清单：编号/显示名/锚点/负面属性（提场景前先看，persona_anchor 必须存在）。"
                       "返回 {project,personas:[{id,name,anchor,negative}]}。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "项目名"),
        }},
        "args": lambda kw: ["--project", kw.get("project") or "default", "personas"],
        "annotate": "read",
    },
    {
        "name": "sf_grid",
        "description": "网格：画像轴 persona_axis + 任务轴 task_axis + cells（空格子=派生任务清单）。"
                       "返回 {project,persona_axis,task_axis,cells}。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "项目名"),
        }},
        "args": lambda kw: ["--project", kw.get("project") or "default", "grid"],
        "annotate": "read",
    },
    {
        "name": "sf_suite_detail",
        "description": "场景集详情：成员/选择理由/关轮结论。"
                       "返回 {suite_id,status,members,rules_version,iteration_ref}。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "项目名"), "suite_id": _p("suite_id", "场景集编号 SUITE-xxxxxx-nn"),
        }, "required": ["suite_id"]},
        "args": lambda kw: _cli_args(["suite-detail"], {"project": ["--project"],
                       "suite_id": ["--suite"]}, kw),
        "annotate": "read",
    },
    {
        "name": "sf_suites",
        "description": "场景集列表（按 suite_id 倒序，支持 status 过滤与 limit/offset 分页）。只读。"
                       "status 可选 built/consumed/closed（未关闭卷为 built 或 consumed）。"
                       "返回 {project,total,count,offset,limit,truncated,"
                       "suites:[{suite_id,status,members}]}。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "项目名"),
            "status": {"type": "string", "enum": ["built", "consumed", "closed"]},
            "limit": _intp("limit", "返回条数上限（默认 20，上限 500）"),
            "offset": _intp("offset", "跳过的条数（默认 0）"),
        }},
        "args": lambda kw: _cli_args(["suites"], {"project": ["--project"],
                       "status": ["--status"], "limit": ["--limit"],
                       "offset": ["--offset"]}, kw),
        "annotate": "read",
    },
    {
        "name": "sf_ledger",
        "description": "台账（追加写审计链）：默认最近 200 条，limit/offset 从最新往回翻页；"
                       "支持 op/q 筛选（先筛选后分页）与 event 事件号定位所在页。"
                       "每条含 event_id（LE-xxxxx）/ts/op/scenario_id/reason。"
                       "返回 {total,count,offset,limit,truncated,ops,entries}。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "项目名"),
            "op": _p("op", "按操作类型过滤（facet 见返回 ops）"),
            "q": _p("q", "关键字检索（场景/事件号/PR/原因/执行者等）"),
            "event": _p("event", "按事件号定位所在页（忽略 op/q/offset）"),
            "limit": _intp("limit", "返回条数（从最新往回），缺省 20"),
            "offset": _intp("offset", "从最新往回跳过的条数，缺省 0"),
        }},
        "args": lambda kw: _cli_args(["ledger"], {"project": ["--project"],
                       "op": ["--op"], "q": ["--q"], "event": ["--event"],
                       "limit": ["--limit"], "offset": ["--offset"]}, kw),
        "annotate": "read",
    },
    {
        "name": "sf_pending",
        "description": "列出提案清单（含全量内容：场景卡字段/修改对照等，供审核判断，不盲批）。只读。"
                       "status 可选 pending（默认，含自动生效）| auto_approved | approved | rejected | all；"
                       "支持 op/q 筛选与 limit/offset 分页（筛选先于分页），三个结果集分别分页，counts 保持全量口径。"
                       "返回 {project,status,count,pending,pending_total,pending_truncated,"
                       "auto_count,auto,auto_total,auto_truncated,auto_ops,history_count,history,"
                       "history_total,history_truncated,limit,offset,counts}。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "项目名"),
            "status": _p("status", "pending（默认，含自动生效）| auto_approved | approved | rejected | all"),
            "op": _p("op", "按操作类型过滤（facet 见 auto_ops）"),
            "q": _p("q", "关键字检索（提案号/场景/理由/幂等键/执行者等）"),
            "limit": _intp("limit", "每类返回条数上限（默认 20，上限 500）"),
            "offset": _intp("offset", "每类跳过的条数（默认 0）"),
        }},
        "args": lambda kw: _cli_args(["pending"], {"project": ["--project"],
                       "status": ["--status"], "op": ["--op"], "q": ["--q"],
                       "limit": ["--limit"], "offset": ["--offset"]}, kw),
        "annotate": "read",
    },
    {
        "name": "sf_demands",
        "description": "列出需求卡与状态分布（derived/claimed/delivered/evaluated），按 demand_id 倒序并支持 limit/offset 分页；"
                       "by_status 保持全量口径；每条内嵌报告摘要 report（未评估为 null）。只读。"
                       "返回 {project,count,total,offset,limit,truncated,by_status,demands}。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "项目名"),
            "limit": _intp("limit", "返回条数上限（默认 20，上限 500）"),
            "offset": _intp("offset", "跳过的条数（默认 0）"),
        }},
        "args": lambda kw: _cli_args(["demands"], {"project": ["--project"],
                       "limit": ["--limit"], "offset": ["--offset"]}, kw),
        "annotate": "read",
    },
    {
        "name": "sf_reports",
        "description": "评估报告清单/详情（按卡归档的独立报告）。传 demand_id 返回该卡报告全文"
                       "（五维分/失败分级/评估方/判据版本），不传返回摘要（支持 limit/offset 分页）。只读。"
                       "列表返回 {project,count,total,offset,limit,truncated,reports}。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "项目名"),
            "demand_id": _p("demand_id", "需求卡编号：返回该卡报告全文"),
            "limit": _intp("limit", "返回条数上限（默认 20，上限 500）"),
            "offset": _intp("offset", "跳过的条数（默认 0）"),
        }},
        "args": lambda kw: _cli_args(["reports"], {"project": ["--project"],
                       "demand_id": ["--demand"], "limit": ["--limit"],
                       "offset": ["--offset"]}, kw),
        "annotate": "read",
    },
    # ---------- 提案线
    {
        "name": "sf_propose",
        "description": "提交提案到待审区（智能体或人提交均走此入口）。"
                       "op 七种（详见 sf_contract 的 proposal ops，均带示例）："
                       "new_scenario{scenario 七字段} / append_failure_mode{scenario_id,failure_mode}"
                       " / update_scenario{scenario_id,changes} / delete_scenario{scenario_id}"
                       " / status_change{scenario_id,new_status} / merge{scenario_id,target_scenario_id}"
                       " / deprecate{scenario_id}。"
                       "payload 可带 client_ref（幂等键：同键重试返回已有提案，不重复建）。"
                       "返回 {ok,pr_id,op,status,approval_required,duplicate,next}；"
                       "approval_required=auto 的低影响 op 直接生效。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "项目名"),
            "payload": {"type": "object", "description":
                        "提案载荷 JSON：{op, proposed_by, reason, client_ref?, ...op 专属字段}"},
        }, "required": ["payload"]},
        "annotate": "write",
        "args": lambda kw: ["--project", kw.get("project") or "default",
                            "propose", "--json", json.dumps(kw["payload"], ensure_ascii=False)],
    },
    {
        "name": "sf_approve",
        "description": "【高影响·需人明确授权】批准提案：提交入活库并记台账。Web 控制台批准与 CLI/MCP 批准等效。"
                       "返回 {ok,pr_id,op,status,ledger_event}。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "项目名"), "pr_id": _p("pr_id", "提案编号 PR-NNNN"),
        }, "required": ["pr_id"]},
        "annotate": "human",
        "args": lambda kw: _cli_args(["approve"], {"project": ["--project"], "pr_id": ["--pr"]}, kw),
    },
    {
        "name": "sf_reject",
        "description": "【高影响·需人明确授权】驳回提案，理由必填并记台账。"
                       "返回 {ok,pr_id,status,ledger_event}。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "项目名"), "pr_id": _p("pr_id", "提案编号"),
            "reason": _p("reason", "驳回理由（必填）"),
        }, "required": ["pr_id", "reason"]},
        "annotate": "human",
        "args": lambda kw: _cli_args(["reject"], {"project": ["--project"], "pr_id": ["--pr"],
                       "reason": ["--reason"]}, kw),
    },
    # ---------- 循环驱动
    {
        "name": "sf_build_suite",
        "description": "按组卷规则生成场景集（失败优先→画像保底→轴配比）。场景管理智能体调用。"
                       "可带 client_ref 幂等键：同键重试返回既有场景集。"
                       "返回 {ok,suite_id,members,cap,over_cap,persona_unmet,ledger_event}。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "项目名"), "iteration_ref": _p("iteration_ref", "迭代引用说明"),
            "client_ref": _p("client_ref", "幂等键"),
        }},
        "annotate": "write",
        "args": lambda kw: _cli_args(["build-suite"], {"project": ["--project"],
                       "iteration_ref": ["--iteration-ref"], "client_ref": ["--client-ref"]}, kw),
    },
    {
        "name": "sf_derive",
        "description": "从场景集派生需求卡（suite 状态 built→consumed）。已派生的场景集重复调用"
                       "返回既有需求卡（duplicate=true），不重复创建。"
                       "返回 {ok,suite_id,demands,duplicate,ledger_event}。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "项目名"), "suite_id": _p("suite_id", "场景集编号"),
            "client_ref": _p("client_ref", "幂等键"),
        }, "required": ["suite_id"]},
        "annotate": "write",
        "args": lambda kw: _cli_args(["derive"], {"project": ["--project"], "suite_id": ["--suite"],
                       "client_ref": ["--client-ref"]}, kw),
    },
    {
        "name": "sf_demand_status",
        "description": "需求卡状态流转（dev/eval 领取交付）：derived→claimed→delivered→evaluated，"
                       "actor 必填，缺省自动前进一站，传 to 校验目标。"
                       "返回 {ok,demand,from,status,ledger_event}。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "项目名"), "demand_id": _p("demand_id", "需求卡编号 DM-..."),
            "to": _p("to", "目标状态（缺省自动流转下一站）"), "actor": _p("actor", "谁在流转"),
        }, "required": ["demand_id", "actor"]},
        "annotate": "write",
        "args": lambda kw: _cli_args(["demand-status"],
                      {"project": ["--project"], "demand_id": ["--demand"],
                       "to": ["--to"], "actor": ["--actor"]}, kw),
    },
    {
        "name": "sf_report",
        "description": "评估智能体回写评分证据（一卷一卡）：demand_id 对应卷级需求卡，"
                       "evidence={scenario_evals:[{scenario_id,scores:{D1..D5},total,failure_levels:[F1..F4],"
                       "summary,observed?,new_failure_mode?}],summary?}——须覆盖卡内全部场景。"
                       "observed 为可选观测对象（字段见 endpoint=report 的 fields）；未提供记 "
                       "machine_checks.status=no_observation（不算通过），归档报告剥离 observed 仅留台账。"
                       "报告写 machine_checks / machine_coverage / machine_divergence；判据断言非法或恒真"
                       "（is_vacuous）整份报告 VALIDATION 拒收。"
                       "报告顶层写入 bench_ref（可选）与 strategy_version；strategy_version 由令牌映射注入，"
                       "评估者载荷自报无效。"
                       "归档卷级报告（reports/RPT-DM-卷号.json）并自动流转 delivered→evaluated，"
                       "逐场景记台账、F1/F2 场景各自回流失败模式。scenario_id 为遗留路径（仅挂台账）。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "项目名"),
            "demand_id": _p("demand_id", "卷级需求卡编号 DM-卷号（推荐：报告归档+自动结单）"),
            "scenario_id": _p("scenario_id", "场景编号（遗留路径，与 demand_id 二选一）"),
            "actor": _p("actor", "评估方，记入报告与流转历史（令牌调用时以服务端注入为准）"),
            "bench_ref": _p("bench_ref", "标尺卷编号（可选坐标，如 BENCH-001）"),
            "evidence": {"type": "object", "description":
                         "评分证据 JSON（scenario_evals 数组；每项可带 observed 观测对象，"
                         "缺失记 no_observation 不算通过）"},
        }, "required": ["evidence"]},
        "annotate": "write",
        "args": lambda kw: ["--project", kw.get("project") or "default", "report"]
                       + (["--demand", kw["demand_id"]] + (["--actor", kw["actor"]] if kw.get("actor") else [])
                          + (["--bench-ref", kw["bench_ref"]] if kw.get("bench_ref") else [])
                          if kw.get("demand_id") else ["--scenario", kw["scenario_id"]])
                       + ["--evidence", json.dumps(kw["evidence"], ensure_ascii=False)],
    },
    {
        "name": "sf_delete_demand",
        "description": "【人专属】删需求卡（误派生清理）：未流转（derived）可删；已流转/有归档报告是结算链凭证，"
                       "须 force=true 知情越过并连带删报告。智能体令牌会被服务端 403 HUMAN_ONLY 拒绝，人在控制台或本机 CLI 执行。"
                       "返回 {ok,demand,status_at_delete,report_deleted,ledger_event}。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "项目名"),
            "demand_id": _p("demand_id", "需求卡编号 DM-xxx"),
            "force": _p("force", "已流转/有报告时知情越过（默认拒绝）"),
        }, "required": ["demand_id"]},
        "annotate": "human",
        "args": lambda kw: ["--project", kw.get("project") or "default",
                            "delete-demand", "--demand", kw["demand_id"],
                            "--confirm", kw["demand_id"]]
                       + (["--force"] if kw.get("force") else []),
    },
    {
        "name": "sf_custom_suite",
        "description": "人工特卷：不经组卷规则自选场景清单成卷（人裁定的专项卷，如复测指定场景）。"
                       "场景须存在且非淘汰；与规则卷同构，派生/评估/关轮链路一致。"
                       "返回 {ok,suite_id,members,build_mode:custom,non_active,ledger_event}。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "项目名"),
            "scenario_ids": {"type": "array", "items": {"type": "string"},
                             "description": "入选场景编号列表，如 [\"SC-001\",\"SC-002\"]"},
            "iteration_ref": _p("iteration_ref", "迭代标识（可选）"),
            "note": _p("note", "特卷说明（可选）"),
            "client_ref": _p("client_ref", "幂等键（可选）"),
            "confirm": _p("confirm", "二次确认：30 分钟滑窗内同成员特卷确认继续（可选）"),
        }, "required": ["scenario_ids"]},
        "annotate": "write",
        "args": lambda kw: ["--project", kw.get("project") or "default", "custom-suite"]
                       + [x for s in kw["scenario_ids"] for x in ("--scenario", s)]
                       + (["--iteration-ref", kw["iteration_ref"]] if kw.get("iteration_ref") else [])
                       + (["--note", kw["note"]] if kw.get("note") else [])
                       + (["--client-ref", kw["client_ref"]] if kw.get("client_ref") else [])
                       + (["--confirm"] if kw.get("confirm") is True or
                          str(kw.get("confirm", "")).lower() in ("true", "1", "yes", "on") else []),
    },
    {
        "name": "sf_close_suite",
        "description": "关轮：suite 置 closed，回写各成员评估结论。迭代完成后执行。"
                       "返回 {ok,suite_id,status,members,passed,ledger_event}。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "项目名"), "suite_id": _p("suite_id", "场景集编号"),
            "note": _p("note", "关轮说明"),
        }, "required": ["suite_id"]},
        "annotate": "write",
        "args": lambda kw: _cli_args(["close-suite"], {"project": ["--project"],
                       "suite_id": ["--suite"], "note": ["--note"]}, kw),
    },
    # ---------- 项目初始化类
    {
        "name": "sf_add_persona",
        "description": "新建画像并挂网格轴（初始化类，直接写入）。自动编号。"
                       "返回 {ok,persona_id,name,ledger_event}。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "项目名"), "name": _p("name", "画像显示名"),
            "anchor": _p("anchor", "画像锚点描述"),
            "negative": _p("negative", "负面属性，逗号分隔"),
        }, "required": ["name", "anchor"]},
        "annotate": "write",
        "args": lambda kw: _cli_args(["add-persona"], {"project": ["--project"], "name": ["--name"],
                      "anchor": ["--anchor"], "negative": ["--negative"]}, kw),
    },
    {
        "name": "sf_set_grid",
        "description": "设置任务轴（初始化类，直接写入）。tasks 格式 'T1:核心:5,T2:周边:3'。"
                       "返回 {ok,task_axis,ledger_event}。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "项目名"), "tasks": _p("tasks", "任务轴定义串"),
        }, "required": ["tasks"]},
        "annotate": "write",
        "args": lambda kw: _cli_args(["set-grid"], {"project": ["--project"], "tasks": ["--tasks"]}, kw),
    },
    {
        "name": "sf_init_rubric",
        "description": "【人专属·管理员】受审计地初始化或复制判据集：version 必填，"
                       "重名返回 CONFLICT 绝不覆盖；from 缺省 rubric-v1，原样复制来源结构"
                       "（dimensions/pass_rule/failure_levels/demote_rule/description）"
                       "仅把 version 改为目标版本，来源文件只读不改；写入追加台账审计。"
                       "智能体令牌会被服务端 403 HUMAN_ONLY。"
                       "返回 {ok,project,version,created,source,from,ledger_event}。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "项目名"),
            "version": _p("version", "目标判据集版本（必填，如 rubric-v1 / rubric-v2）"),
            "from": _p("from", "来源判据集版本（缺省 rubric-v1）"),
        }, "required": ["version"]},
        "annotate": "human",
        "args": lambda kw: (
            ["--project", kw.get("project") or DEFAULT_PROJECT or "default",
             "init-rubric", "--version", str(kw.get("version") or "")]
            + (["--from", str(kw["from"])] if kw.get("from") else [])),
    },
    {
        "name": "sf_rubrics",
        "description": "读取项目内全部判据集（rubric）全文：五维评分维度（判定问题、打分方法、"
                       "可选 observation_contract 观测契约与 dimensions[].asserts 可执行断言、"
                       "human_only / human_only_reason 人工判读声明）、通过规则（总分阈值与"
                       "禁用失败等级）、F1–F4 失败分级处置动作；返回 machine_check 机检覆盖率。"
                       "断言 regex 为 re.search 部分匹配语义，整串匹配须自带 ^...$ 锚点。"
                       "评估智能体打分前必读；写场景卡 acceptance_ref 时查维度编号也用它。"
                       "返回 {project,count,rubrics:[{version,observation_contract?,dimensions,"
                       "pass_rule,failure_levels}],machine_check}（字段类型与缺失语义见 fields）。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "项目名"),
        }},
        "annotate": "read",
        "args": lambda kw: ["--project", kw.get("project") or "default", "rubrics"],
    },
    {
        "name": "sf_approval_policy",
        "description": "读本项目审批策略：mode（human/assisted）、版本、允许自动生效的 op、"
                       "当前用量（auto_today / auto_unreviewed）、可用硬条件与永远人审的 op。"
                       "接入时先读它：assisted 下 new_scenario 满足硬条件与配额会自动生效，"
                       "否则返回 pending 并带 deferred_reason（按原因改写，不要反复重试同一条）。"
                       "返回 {ok,project,policy,effective,usage,supported_ops,never_auto_ops}。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "项目名"),
        }},
        "annotate": "read",
        "args": lambda kw: ["--project", kw.get("project") or "default", "approval-policy"],
    },
    {
        "name": "sf_set_approval_policy",
        "description": "【人专属·高影响】项目级授权：human ⇄ assisted（是否允许受控自动生效）。"
                       "载荷 {mode?, ops?, note?}，ops 目前仅支持 new_scenario"
                       "{enabled,max_per_day,max_unreviewed,similarity_threshold}；"
                       "delete/merge/deprecate/status_change 永不自动，写策略时即拒收。"
                       "每次变更升版本并全量记台账（policy_changed 带 before/after 快照）。"
                       "智能体令牌会被服务端 403 HUMAN_ONLY，须人在控制台或本机 CLI 执行。"
                       "返回 {ok,changed,policy,effective,usage,ledger_event}。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "项目名"),
            "mode": _p("mode", "human | assisted（缺省沿用现值）"),
            "ops": {"type": "object", "description":
                    "自动生效配置，如 {\"new_scenario\":{\"enabled\":true,\"max_per_day\":3,\"max_unreviewed\":6,\"similarity_threshold\":0.6}}"},
            "note": _p("note", "备注（记入策略文件）"),
        }},
        "annotate": "human",
        "args": lambda kw: ["--project", kw.get("project") or "default", "set-approval-policy",
                            "--json", json.dumps({k: v for k, v in kw.items()
                                                   if k in ("mode", "ops", "note") and v is not None},
                                                  ensure_ascii=False)],
    },
    {
        "name": "sf_canary",
        "description": "【人专属·管理员】金丝雀缺陷巡检：在一次性临时副本项目（SF_PROJECTS_DIR 隔离、"
                       "跑完清理）注入五类缺陷并判定捕获率，不改动活库/默认项目；结果写 "
                       "<项目>/bench/CANARY-RESULT.json。CANARY-01（判据恒真）登记 known_gaps，"
                       "catch_rate 只按可检项计算并同时给 raw_coverage；CANARY-03 结论式失败模式被提案校验拒绝；"
                       "CANARY-04/05 如实标注 report/assisted 生效路径。"
                       "智能体令牌会被服务端 403 HUMAN_ONLY。"
                       "返回 {ok,project,canaries,known_gaps,catch_rate,raw_coverage,summary,gate,result_file}。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "项目名，缺省 default"),
        }},
        "annotate": "human",
        "args": lambda kw: ["--project", kw.get("project") or "default", "canary"],
    },
    {
        "name": "sf_bench_freeze",
        "description": "【人专属·管理员】冻结标尺卷（BENCH-xxx）：把活项目完整复制为只读快照 "
                       "_benches/<bench_id>-<base_project>/，并在 <项目>/bench/ 写冻结清单 "
                       "BENCH-xxx.json 与 BENCH-xxx.scores.jsonl。清单含 bench_id/base_project/"
                       "frozen_at/frozen_by/note/rubric_ref/pass_line/members/members_hash；"
                       "members_hash 覆盖成员卡内容与判据集文件。卷号只增不改：已存在卷号再次冻结 "
                       "返回 CONFLICT，绝不覆盖；冻结后成员不可随活库演进，要改请冻结 BENCH-002。"
                       "智能体令牌会被服务端 403 HUMAN_ONLY。"
                       "返回 {ok,bench_id,base_project,frozen_at,frozen_by,note,rubric_ref,"
                       "pass_line,members,members_hash,manifest,snapshot_dir}。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "活项目名，缺省 default（不传 _benches 快照项目名）"),
            "bench_id": _p("bench_id", "标尺卷编号，如 BENCH-001；缺省自动递增"),
            "members": {"type": "array", "items": {"type": "string"},
                        "description": "成员场景编号列表；缺省为活库全部非淘汰场景"},
            "scenarios": {"type": "array", "items": {"type": "string"},
                          "description": "members 的别名（成员场景编号列表）"},
            "scenario_ids": {"type": "array", "items": {"type": "string"},
                             "description": "members 的别名（成员场景编号列表）"},
            "suite": _p("suite", "按已有场景集编号取成员（如 SUITE-20261226-01）"),
            "rubric_ref": _p("rubric_ref", "判据集引用，缺省按成员 acceptance_ref / rubric-v1"),
            "pass_line": {"type": "number", "description": "通过线，默认 4.0（0-5）"},
            "note": _p("note", "冻结备注"),
            "frozen_by": _p("frozen_by", "冻结人（缺省取执行者上下文或 human）"),
            "by": _p("by", "frozen_by 的别名"),
        }},
        "annotate": "human",
        "args": _bench_freeze_cli,
    },
    {
        "name": "sf_bench_run",
        "description": "【人专属·管理员】按冻结标尺卷生成一次性基准场景集（suite）：校验活项目 "
                       "bench/BENCH-xxx.json 清单与 _benches/<bench_id>-<base_project>/ 只读快照完整；"
                       "成员取自清单 members；绕开 build-suite 未关闭等价卷 CONFLICT 与 custom-suite "
                       "30 分钟确认限制；只写入 build_mode=bench 的 suite 记录，不改活库场景/画像/判据/网格/"
                       "台账，也不改动只读快照。三端一律传活项目 project（不传 _benches 快照项目名）。"
                       "智能体令牌会被服务端 403 HUMAN_ONLY。"
                       "返回 {ok,suite_id,snapshot_project,bench_ref,repeat,run_id,members,members_hash}。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "活项目名，缺省 default（不传 _benches 快照项目名）"),
            "bench": _p("bench", "标尺卷编号（如 BENCH-001；bench_id 为别名）"),
            "bench_id": _p("bench_id", "bench 的别名"),
            "run_id": _p("run_id", "本次基准运行标识（必填）"),
            "repeat": _intp("repeat", "重复序号（默认 1）"),
        }},
        "annotate": "human",
        "args": _bench_run_cli,
    },
    {
        "name": "sf_bench_score",
        "description": "【人专属·管理员】按标尺卷与场景集从对应报告出分，幂等追加 BENCH-xxx.scores.jsonl："
                       "先校验清单 members_hash 与快照成员卡+判据集文件一致（不一致直接拒绝出分，CONFLICT）；"
                       "报告 bench_ref 非空而 strategy_version 为空拒绝（VALIDATION）。"
                       "行字段 run_at/bench_ref/strategy_version/agent_id/suite_id/repeat/mean_total/"
                       "pass_rate/f1_count/by_dimension（另有 via）；唯一键 (bench_ref,strategy_version,"
                       "agent_id,suite_id,repeat) 重复调用不产生重复行；同策略两跑可用不同 suite_id 或 repeat "
                       "形成独立行计算方差门（|mean_total 差| ≤ 0.10）。本机管理员在报告无 agent_id 时可显式 "
                       "传 strategy_version 兜底并在行标 via=cli（有 agent_id 时不可覆写）。"
                       "智能体令牌会被服务端 403 HUMAN_ONLY。"
                       "返回 {ok,bench_ref,suite_id,repeat,row,duplicate,appended,variance_gate,scores_file}。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "活项目名，缺省 default（不传 _benches 快照项目名）"),
            "bench": _p("bench", "标尺卷编号（如 BENCH-001；bench_id 为别名）"),
            "bench_id": _p("bench_id", "bench 的别名"),
            "suite": _p("suite", "场景集编号 SUITE-xxxx（suite_id 为别名）"),
            "suite_id": _p("suite_id", "suite 的别名"),
            "repeat": _intp("repeat", "重复序号（缺省取 bench-run 记录或 1）"),
            "strategy_version": _p("strategy_version",
                                   "仅报告无 agent_id 时本机管理员显式兜底的策略版本（行内 via=cli）"),
        }},
        "annotate": "human",
        "args": _bench_score_cli,
    },
    {
        "name": "sf_bench_catch",
        "description": "考卷抓住率判定（评估侧自检，非人专属）：按 bench/<卷>.probes.json 探针清单，"
                       "看注入的缺陷是否被对应场景卡判失败，追加 BENCH-xxx.catch.jsonl。"
                       "探针 expect=caught 是阳性（必须判失败），expect=clean 是阴性对照（不得误报）。"
                       "判定取并集：failure_levels 命中 F1/F2、observed.result.status 为 fail/blocked、"
                       "或 total < pass_line。无清单时 status=not_applicable、catch_rate=null"
                       "（未注入 ≠ 100% 抓住）。catch_rate 必须 1.0 且无误报才 ok=true；"
                       "bench-trend 会把未通过/未测记为阻断型唤醒事件，不许据此转守护。"
                       "返回 {ok,status,total,caught,catch_rate,control_violations,gate,probes,catch_file}。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "活项目名，缺省 default"),
            "bench": _p("bench", "标尺卷编号（如 BENCH-006；bench_id 为别名）"),
            "bench_id": _p("bench_id", "bench 的别名"),
            "suite": _p("suite", "场景集编号 SUITE-xxxx（suite_id 为别名）"),
            "suite_id": _p("suite_id", "suite 的别名"),
            "probes": _p("probes", "探针清单路径（缺省 bench/<卷>.probes.json）"),
        }, "required": ["bench", "suite"]},
        "annotate": "write",
        "args": lambda kw: ["--project", kw.get("project") or "default", "bench-catch",
                            "--bench", str(kw.get("bench") or kw.get("bench_id") or ""),
                            "--suite", str(kw.get("suite") or kw.get("suite_id") or "")]
                           + (["--probes", kw["probes"]] if kw.get("probes") else []),
    },
    {
        "name": "sf_update_persona",
        "description": "改画像：名称/锚点/负面属性任选其一。改名时自动迁移网格 persona_axis "
                       "与 cells 键（场景卡不受影响，锚定的是 P 编号）。"
                       "返回 {ok,persona_id,changed:[改了哪些字段],ledger_event}。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "项目名"),
            "persona_id": _p("persona_id", "画像编号，如 P-001"),
            "name": _p("name", "新显示名（不改留空）"),
            "anchor": _p("anchor", "新锚点描述（不改留空）"),
            "negative": _p("negative", "新负面属性（逗号分隔；传空串清空）"),
        }, "required": ["persona_id"]},
        "annotate": "write",
        "args": lambda kw: _cli_args(["update-persona"],
                      {"project": ["--project"], "persona_id": ["--persona-id"],
                       "name": ["--name"], "anchor": ["--anchor"],
                       "negative": ["--negative"]}, kw),
    },
    {
        "name": "sf_delete_persona",
        "description": "删画像（文件 + 网格行）。有 active/candidate/covered 场景锚定时返回 "
                       "CONFLICT 并列出场景；确认知情可传 force='force' 越过（场景会悬空，"
                       "须自行处理）。返回 {ok,persona_id,name,forced,holding_scenarios,ledger_event}。",
        "inputSchema": {"type": "object", "properties": {
            "project": _p("project", "项目名"),
            "persona_id": _p("persona_id", "画像编号，如 P-001"),
            "force": _p("force", "确认知情越过锚定检查时传 force"),
        }, "required": ["persona_id"]},
        "annotate": "human",
        "args": lambda kw: _cli_args(["delete-persona"],
                      {"project": ["--project"], "persona_id": ["--persona-id"],
                       "force": ["--force"]}, kw),
        "annotate": "human",
    },
    # ---------- 智能体元工具（不进能力组；任何有效令牌 / 本机均可调用）
    {
        "name": "sf_whoami",
        "description": "确认当前身份与权限：返回 {kind:agent|admin|anonymous, "
                       "agent{agent_id,name,role,effective_role,role_drift,scopes}, projects, allowed_tools}。"
                       "接入第一步先调它（配合 sf_contract），不要凭记忆猜权限。只读。",
        "inputSchema": {"type": "object", "properties": {}},
        "annotate": "read",
        "args": None,  # 元工具：仅 HTTP
        "http": ("GET", "/api/whoami", lambda kw: (None, None)),
    },
    {
        "name": "sf_get_prompt",
        "description": "拉取提示词模板（项目覆盖优先于内置默认）：返回 {role, source, version, md, "
                       "variables, history}。角色缺省取令牌对应智能体的角色；模板变量（{{project}} 等）"
                       "由接入包渲染，这里返回可编辑原文。只读。",
        "inputSchema": {"type": "object", "properties": {
            "role": _p("role", "角色 key：scene_manage/demand_flow/eval/custom（旧名 dev 自动并入 demand_flow；缺省取智能体自身角色）"),
            "project": _p("project", "项目名，缺省 SF_PROJECT 或 default"),
        }},
        "annotate": "read",
        "args": None,  # 元工具：仅 HTTP
        "http": ("GET", "/api/prompts",
                 lambda kw: ({"role": kw.get("role") or "", "project": kw.get("project") or DEFAULT_PROJECT}, None)),
    },
    {
        "name": "sf_heartbeat",
        "description": "运行心跳：登记/刷新一次 run（运行轨迹可在控制台「智能体→运行监控」查看）。"
                       "run_id 缺省用启动时注入的 SF_RUN_ID；可报 status=running/completed/failed 与 note。"
                       "返回 {ok, run_id}。",
        "inputSchema": {"type": "object", "properties": {
            "run_id": _p("run_id", "运行 id（缺省用 SF_RUN_ID 环境注入值）"),
            "note": _p("note", "备注（可选），如“已完成首批 5 个场景提案”"),
            "status": {"type": "string", "enum": ["running", "completed", "failed"],
                       "description": "运行状态（可选）"},
            "project": _p("project", "项目名（可选）"),
        }},
        "annotate": "write",
        "args": None,  # 元工具：仅 HTTP
        "http": ("POST", "/api/run-heartbeat",
                 lambda kw: (None, {"run_id": kw.get("run_id") or RUN_ID,
                                    "note": kw.get("note"), "status": kw.get("status"),
                                    "project": kw.get("project") or DEFAULT_PROJECT})),
    },
]


# ---------------------------------------------------------------- 工具 ↔ HTTP 映射表
# 设计文档 §5.4：tool → (method, path, 参数构造)；构造器返回 (query, body)。
# 注意 MCP 参数名与 HTTP 参数名的差异（如 scenario_id → query 参数 scenario）。

def _pj(kw):
    return str(kw.get("project") or DEFAULT_PROJECT or "default")


def _pick(kw, **fields):
    """拾取非空字段：如 _pick(kw, status='status', limit='limit')。"""
    out = {}
    for dst, src in fields.items():
        v = kw.get(src)
        if v is not None and v != "":
            out[dst] = v
    return out


def _g(path, qfields=None, qbuilder=None):
    """GET 端点简写：query 里永远带 project。"""
    def build(kw):
        q = {"project": _pj(kw)}
        if qbuilder:
            q.update(qbuilder(kw))
        q.update({k: kw[v] for k, v in (qfields or {}).items()
                  if kw.get(v) not in (None, "")})
        return q, None
    return build


def _p_post(path, bfields):
    """POST 端点简写：body 里带 project + 映射字段（值映射恒等）。"""
    def build(kw):
        body = {"project": _pj(kw)}
        for src, dst in bfields.items():
            v = kw.get(src)
            if v is not None and v != "":
                body[dst] = v
        return None, body
    return build


TOOL_HTTP = {
    "sf_contract": ("GET", "/api/contract",
                    _g("/api/contract", qbuilder=lambda kw: _pick(kw, section="section",
                                                                  endpoint="endpoint"))),
    "sf_enums": ("GET", "/api/enums", lambda kw: (None, None)),
    "sf_projects": ("GET", "/api/projects", lambda kw: (None, None)),
    "sf_new_project": ("POST", "/api/new-project", _p_post("/api/new-project", {"name": "name"})),
    "sf_rename_project": ("POST", "/api/rename-project", _p_post("/api/rename-project", {"old": "old", "new": "new"})),
    "sf_delete_project": ("POST", "/api/delete-project", _p_post("/api/delete-project", {"name": "name", "confirm": "confirm"})),
    "sf_export_project": ("GET", "/api/projects/export",
                          _g("/api/projects/export", qbuilder=lambda kw: _pick(kw, scope="scope"))),
    "sf_import_project": ("POST", "/api/projects/import",
                          lambda kw: (None, {"project": _pj(kw), "name": kw["name"],
                                             "bundle": kw["bundle"]})),
    "sf_stats": ("GET", "/api/stats", _g("/api/stats")),
    "sf_check": ("GET", "/api/check", _g("/api/check")),
    "sf_list_scenarios": ("GET", "/api/scenarios", _g("/api/scenarios",
        qbuilder=lambda kw: _pick(kw, status="status", persona="persona", q="q",
                                  limit="limit", offset="offset"))),
    "sf_scenario_detail": ("GET", "/api/scenario-detail", _g("/api/scenario-detail",
        qbuilder=lambda kw: {"scenario": kw.get("scenario_id")})),
    "sf_demand_detail": ("GET", "/api/demand-detail", _g("/api/demand-detail",
        qbuilder=lambda kw: {"demand": kw.get("demand_id")})),
    "sf_personas": ("GET", "/api/personas", _g("/api/personas")),
    "sf_grid": ("GET", "/api/grid", _g("/api/grid")),
    "sf_suite_detail": ("GET", "/api/suite-detail", _g("/api/suite-detail",
        qbuilder=lambda kw: {"suite": kw.get("suite_id")})),
    "sf_suites": ("GET", "/api/suites", _g("/api/suites",
        qbuilder=lambda kw: _pick(kw, status="status", limit="limit", offset="offset"))),
    "sf_ledger": ("GET", "/api/ledger", _g("/api/ledger",
        qbuilder=lambda kw: _pick(kw, op="op", q="q", event="event",
                                  limit="limit", offset="offset"))),
    "sf_pending": ("GET", "/api/pending", _g("/api/pending",
        qbuilder=lambda kw: _pick(kw, status="status", op="op", q="q",
                                  limit="limit", offset="offset"))),
    "sf_demands": ("GET", "/api/demands", _g("/api/demands",
        qbuilder=lambda kw: _pick(kw, limit="limit", offset="offset"))),
    "sf_reports": ("GET", "/api/reports", _g("/api/reports",
        qbuilder=lambda kw: ({**({"demand": kw.get("demand_id")} if kw.get("demand_id") else {}),
                              **_pick(kw, limit="limit", offset="offset")}))),
    "sf_rubrics": ("GET", "/api/rubrics", _g("/api/rubrics")),
    "sf_approval_policy": ("GET", "/api/approval-policy", _g("/api/approval-policy")),
    "sf_set_approval_policy": ("POST", "/api/set-approval-policy",
        _p_post("/api/set-approval-policy",
                {"mode": "mode", "ops": "ops", "note": "note"})),
    "sf_propose": ("POST", "/api/propose", lambda kw: (
        None, {**kw.get("payload", {}), "project": _pj(kw),
               **({"client_ref": kw["client_ref"]} if kw.get("client_ref") and not kw.get("payload", {}).get("client_ref") else {})})),
    "sf_approve": ("POST", "/api/approve", _p_post("/api/approve", {"pr_id": "pr_id"})),
    "sf_reject": ("POST", "/api/reject", _p_post("/api/reject", {"pr_id": "pr_id", "reason": "reason"})),
    "sf_build_suite": ("POST", "/api/build-suite", _p_post("/api/build-suite",
        {"iteration_ref": "iteration_ref", "client_ref": "client_ref"})),
    "sf_custom_suite": ("POST", "/api/custom-suite", _p_post("/api/custom-suite",
        {"scenario_ids": "scenario_ids", "iteration_ref": "iteration_ref",
         "note": "note", "client_ref": "client_ref", "confirm": "confirm"})),
    "sf_derive": ("POST", "/api/derive", _p_post("/api/derive", {"suite_id": "suite_id", "client_ref": "client_ref"})),
    "sf_demand_status": ("POST", "/api/demand-status", _p_post("/api/demand-status",
        {"demand_id": "demand_id", "to": "to", "actor": "actor"})),
    "sf_report": ("POST", "/api/report", _p_post("/api/report",
        {"demand_id": "demand_id", "scenario_id": "scenario_id", "actor": "actor",
         "bench_ref": "bench_ref", "evidence": "evidence"})),
    "sf_delete_demand": ("POST", "/api/delete-demand", _p_post("/api/delete-demand",
        {"demand_id": "demand_id", "force": "force"})),
    "sf_close_suite": ("POST", "/api/close-suite", _p_post("/api/close-suite",
        {"suite_id": "suite_id", "note": "note"})),
    "sf_add_persona": ("POST", "/api/add-persona", _p_post("/api/add-persona",
        {"name": "name", "anchor": "anchor", "negative": "negative"})),
    "sf_update_persona": ("POST", "/api/update-persona", _p_post("/api/update-persona",
        {"persona_id": "persona_id", "name": "name", "anchor": "anchor", "negative": "negative"})),
    "sf_delete_persona": ("POST", "/api/delete-persona", _p_post("/api/delete-persona",
        {"persona_id": "persona_id", "force": "force"})),
    "sf_set_grid": ("POST", "/api/set-grid", _p_post("/api/set-grid", {"tasks": "tasks"})),
    "sf_init_rubric": ("POST", "/api/init-rubric",
                       _p_post("/api/init-rubric", {"version": "version", "from": "from"})),
    "sf_canary": ("POST", "/api/canary", _p_post("/api/canary", {})),
    "sf_bench_freeze": ("POST", "/api/bench-freeze", _bench_freeze_body),
    "sf_bench_run": ("POST", "/api/bench-run", _bench_run_body),
    "sf_bench_score": ("POST", "/api/bench-score", _bench_score_body),
    "sf_bench_catch": ("POST", "/api/bench-catch", _bench_catch_body),
    "sf_bench_list": ("GET", "/api/benches", _g("/api/benches")),
    "sf_canary_result": ("GET", "/api/canary-result", _g("/api/canary-result")),
}


# ---------------------------------------------------------------- MCP 执行层

def parse_sferr(stderr):
    """forge stderr 里的 [SFERR] 机器行 → error dict；没有则 None。"""
    for line in reversed(stderr.splitlines()):
        if line.startswith(ERR_PREFIX):
            try:
                e = json.loads(line[len(ERR_PREFIX):])
                return {"code": e.get("code", "UNKNOWN"), "message": e.get("message", ""),
                        "details": e.get("details", {})}
            except json.JSONDecodeError:
                continue
    return None


def run_forge(args_list):
    """调 forge.py（本机 CLI 模式），返回结构化输出。"""
    try:
        proc = subprocess.run([sys.executable, str(FORGE)] + args_list,
                              capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": {"code": "TIMEOUT",
                                       "message": "forge.py 超时（60s），批量操作建议拆小",
                                       "details": {}}}
    out = proc.stdout.strip()
    if proc.returncode == 0:
        try:
            return {"ok": True, "result": json.loads(out)}
        except json.JSONDecodeError:
            return {"ok": True, "result": out}
    parsed = parse_sferr(proc.stderr)
    if parsed:
        return {"ok": False, "error": parsed}
    try:  # 无 SFERR 但 stdout 是 JSON（如 check 发现问题仍出完整报告）：透传
        return {"ok": True, "result": json.loads(out)}
    except (json.JSONDecodeError, ValueError):
        msg = (proc.stderr.strip().replace(ERR_PREFIX, "") or out or "forge.py 执行失败")[:800]
        return {"ok": False, "error": {"code": "UNKNOWN", "message": msg, "details": {}}}


def http_call(method, path, query=None, body=None):
    """HTTP 网关调用（设计 §5.4）：urllib.request，60s 超时；错误码原样透传。

    统一带 X-SF-Via: mcp（服务端事件日志 via 字段）；令牌不打印。"""
    url = SERVER_URL + path
    if query:
        qs = {k: v for k, v in query.items() if v is not None and v != ""}
        if qs:
            url += "?" + urllib.parse.urlencode(qs)
    headers = {"X-SF-Via": "mcp", "X-SF-Client": f"mcp-server/{C.VERSION}"}
    if AGENT_TOKEN:
        headers["Authorization"] = "Bearer " + AGENT_TOKEN
    if RUN_ID:
        headers["X-SF-Run-Id"] = RUN_ID
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            ebody = json.loads(e.read().decode("utf-8"))
        except Exception:
            ebody = {}
        err = ebody.get("error") or {}
        details = dict(err.get("details") or {})
        details.setdefault("http_status", e.code)
        return {"ok": False, "error": {"code": err.get("code") or "UNKNOWN",
                                       "message": err.get("message") or f"HTTP {e.code}",
                                       "details": details}}
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        code = "TIMEOUT" if "timed out" in str(e).lower() else "UNAVAILABLE"
        return {"ok": False, "error": {
            "code": code,
            "message": f"服务不可达 {SERVER_URL}（{e}）",
            "details": {"hint": "确认 scripts/server.py 已启动、SF_SERVER_URL 正确；"
                                 "或设 SF_LEGACY_CLI=1 回退本机 CLI 模式"}}}
    if isinstance(payload, dict) and payload.get("error"):
        return {"ok": False, "error": payload["error"]}
    return {"ok": True, "result": payload}


def http_for(name):
    """工具 → (method, path, builder)；元工具直接建在 TOOLS 条目里。"""
    tool = tool_for(name)
    if tool and tool.get("http"):
        return tool["http"]
    return TOOL_HTTP.get(name)


def run_tool_http(name, kwargs):
    """HTTP 网关执行一个工具。"""
    method, path, build = http_for(name)
    query, body = build(kwargs)
    if body:
        body = {k: v for k, v in body.items() if v is not None}
    if name == "sf_heartbeat" and not (body or {}).get("run_id"):
        return {"ok": False, "error": {"code": "VALIDATION",
                                       "message": "心跳缺 run_id：传参数或设 SF_RUN_ID 环境变量",
                                       "details": {}}}
    return http_call(method, path, query, body)


def tool_result(payload):
    """MCP 工具结果：content（文本 JSON，向后兼容）+ structuredContent（结构化）+ isError。"""
    is_error = isinstance(payload, dict) and payload.get("ok") is False
    return {
        "content": [{"type": "text",
                     "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
        "structuredContent": payload,
        "isError": is_error,
    }


def tool_for(name):
    for t in TOOLS:
        if t["name"] == name:
            return t
    return None


def _validate_int(kwargs, key, errors):
    v = kwargs.get(key)
    if v is None or v == "":
        return
    try:
        int(v)
    except (TypeError, ValueError):
        errors.append(f"{key} 须为整数，收到 {v!r}")


def handle_tools_call(params):
    name = params.get("name", "")
    tool = tool_for(name)
    if not tool:
        return {"jsonrpc": "2.0", "id": params.get("_id"),
                "error": {"code": -32602, "message": f"未知工具 {name}"}}
    kwargs = params.get("arguments", {}) or {}
    # 必填参数校验（提前挡住，给出清楚错误）
    for req in tool["inputSchema"].get("required", []):
        if not kwargs.get(req):
            return {"jsonrpc": "2.0", "id": params.get("_id"),
                    "error": {"code": -32602, "message": f"缺少必填参数 {req}"}}
    # 参数白名单：只传 schema 里声明过的，防注入
    allowed = set(tool["inputSchema"].get("properties", {}).keys())
    unknown = [k for k in kwargs if k not in allowed]
    if unknown:
        return {"jsonrpc": "2.0", "id": params.get("_id"),
                "error": {"code": -32602, "message": f"未知参数 {unknown}（允许：{sorted(allowed)}）"}}
    # 整型参数的类型校验（CLI 只收整数字符串）
    type_errors = []
    for key, spec in (tool["inputSchema"].get("properties") or {}).items():
        if spec.get("type") == "integer":
            _validate_int(kwargs, key, type_errors)
    if type_errors:
        return {"jsonrpc": "2.0", "id": params.get("_id"),
                "error": {"code": -32602, "message": "；".join(type_errors)}}
    try:
        if tool.get("http") or (USE_HTTP and TOOL_HTTP.get(name)):
            # HTTP 网关路径（元工具始终走 HTTP；配令牌时全部工具走 HTTP）
            result = run_tool_http(name, kwargs)
        else:
            # 本机 CLI 路径（legacy）
            result = run_forge(tool["args"](kwargs))
    except KeyError as e:
        return {"jsonrpc": "2.0", "id": params.get("_id"),
                "error": {"code": -32602, "message": f"参数构造失败：{e}"}}
    return {"jsonrpc": "2.0", "id": params.get("_id"), "result": tool_result(result)}


def handle_request(req):
    method = req.get("method", "")
    rid = req.get("id")
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {}, "prompts": {}},
            "serverInfo": {"name": "scenario-forge", "version": C.VERSION},
        }}
    if method == "notifications/initialized":
        return None  # 通知不回包
    if method == "ping":
        return {"jsonrpc": "2.0", "id": rid, "result": {}}
    if method == "tools/list":
        tools = [{"name": t["name"], "description": t["description"],
                  "inputSchema": t["inputSchema"],
                  # MCP annotations：只读标注，帮助客户端做权限提示
                  "annotations": {"readOnlyHint": t["annotate"] == "read"}}
                  for t in TOOLS]
        return {"jsonrpc": "2.0", "id": rid, "result": {
            "tools": tools,
            "nextCursor": None,
            "x-sf-tool-count": len(tools)}}
    if method == "tools/call":
        params = dict(req.get("params", {}))
        params["_id"] = rid
        return handle_tools_call(params)
    if method == "prompts/list":
        names = {"scene_manage": "场景管理智能体", "demand_flow": "需求与开发智能体",
                 "eval": "评估智能体", "custom": "自定义智能体"}
        return {"jsonrpc": "2.0", "id": rid, "result": {"prompts": [
            {"name": f"role:{r}", "description": f"{names.get(r, r)}提示词模板（项目覆盖优先；变量未渲染）"}
            for r in PR.ROLE_ORDER]}}
    if method == "prompts/get":
        name = (req.get("params") or {}).get("name", "")
        role = name[len("role:"):] if name.startswith("role:") else name
        if role not in PR.ROLE_ORDER:
            return {"jsonrpc": "2.0", "id": rid,
                    "error": {"code": -32602,
                               "message": f"未知提示词 {name}（可用：role:{',role:'.join(PR.ROLE_ORDER)}）"}}
        args = (req.get("params") or {}).get("arguments") or {}
        if USE_HTTP:
            res = http_call("GET", "/api/prompts",
                            {"role": role, "project": args.get("project") or DEFAULT_PROJECT})
            md = res.get("result", {}).get("md", "") if res.get("ok") \
                else (res.get("error") or {}).get("message", "")
        else:
            # 本机直连（legacy/无令牌）：直接读提示词库，不依赖服务端
            md = PR.get_prompt(role, args.get("project") or DEFAULT_PROJECT)["md"]
        return {"jsonrpc": "2.0", "id": rid, "result": {
            "description": f"role:{role} 提示词模板",
            "messages": [{"role": "user", "content": {"type": "text", "text": md}}]}}
    if rid is not None:
        return {"jsonrpc": "2.0", "id": rid,
                "error": {"code": -32601, "message": f"未知方法 {method}"}}
    return None


def main():
    # 启动横幅：模式说明（不打印令牌）
    _legacy_warn = ("SF_LEGACY_CLI=1 已启用：走本机 CLI 直连（管理员通道，不经服务端鉴权/日志），仅限调试。"
                    if LEGACY_CLI else
                    "未设 SF_AGENT_TOKEN：走本机 CLI 直连（管理员通道）。"
                    "智能体接入请在环境配置 SF_AGENT_TOKEN 走 HTTP 网关。")
    if USE_HTTP:
        sys.stderr.write(f"[mcp-server] HTTP 网关模式 → {SERVER_URL}（SF_AGENT_TOKEN 已配置）"
                         + (f"，项目缺省 {DEFAULT_PROJECT}" if DEFAULT_PROJECT else "")
                         + (f"，run {RUN_ID}" if RUN_ID else "") + "\n")
    else:
        sys.stderr.write(f"[mcp-server] {_legacy_warn}\n")
    sys.stderr.flush()
    # stdio JSON-RPC：逐行读请求，逐行回响应
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            resp = {"jsonrpc": "2.0", "id": None,
                    "error": {"code": -32700, "message": "Parse error"}}
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
            continue
        resp = handle_request(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
