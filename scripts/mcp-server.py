#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""mcp-server.py — Scenario Forge 的 MCP (Model Context Protocol) stdio 服务。

把 forge.py 的全部能力映射为 MCP 工具，供外部智能体（如 TeleAgent）
以标准 MCP 协议接入场景库，替代「记命令行然后 shell 调用」的旧方式。

零第三方依赖：MCP 用 JSON-RPC 2.0 over stdio 手写实现（MCP 是薄协议，
initialize / tools/list / tools/call 三个方法足够稳定支撑工具面）。

接入示例（TeleAgent / Claude Desktop 等标准 MCP 客户端）：
  command: python3
  args: ["/path/to/scenario-forge/scripts/mcp-server.py"]

权限模型：与 CLI 一致——approve/reject/delete-project 三个高影响操作
在工具描述里标注「需人在 Web 控制台或明确授权后执行」；其余命令按
forge.py 自身的校验与防护工作。
"""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FORGE = ROOT / "scripts" / "forge.py"
PROTOCOL_VERSION = "2024-11-05"

# ---------------------------------------------------------------- 工具面定义
# 每项：name / description / input_schema / cli_args(参数→命令行) / annotate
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


def _cli(mapping):
    """生成 [固定参数...] + [动态参数] 的构造器。mapping: {参数名: [flag,...] 或 None(位置)}"""
    def build(fixed, kwargs):
        args = list(fixed)
        for key, flags in mapping.items():
            if kwargs.get(key) is not None and kwargs.get(key) != "":
                if flags is None:
                    args.append(str(kwargs[key]))
                else:
                    if isinstance(kwargs[key], bool):
                        if kwargs[key]:
                            args.extend(flags)
                    else:
                        args.extend(list(flags) + [str(kwargs[key])])
        return args
    return build


TOOLS = [
    {
        "name": "sf_projects",
        "description": "列出全部项目。只读。",
        "inputSchema": {"type": "object", "properties": {}},
        "annotate": "read",
        "args": lambda kw: ["projects"],
    },
    {
        "name": "sf_new_project",
        "description": "新建项目骨架（空 grid + 默认组卷规则）。建项目后需先加画像与设任务轴才能提场景。",
        "inputSchema": {"type": "object", "properties": {
            "name": {"type": "string", "description": "项目名"},
        }, "required": ["name"]},
        "annotate": "write",
        "args": lambda kw: ["new-project", "--name", kw["name"]],
    },
    {
        "name": "sf_stats",
        "description": "项目库况：覆盖率/状态分布/待审数/场景集/健康指标（驳回率、判据可判定率等）。只读。",
        "inputSchema": {"type": "object", "properties": {
            "project": {"type": "string", "description": "项目名，缺省 default"},
        }},
        "args": lambda kw: ["--project", kw.get("project", "default"), "stats"],
        "annotate": "read",
    },
    {
        "name": "sf_check",
        "description": "数据一致性巡检：孤儿引用/网格不一致/悬空场景集引用。只读（发现问题退出码非 0，问题在输出 JSON 里）。",
        "inputSchema": {"type": "object", "properties": {
            "project": {"type": "string"},
        }},
        "args": lambda kw: ["--project", kw.get("project", "default"), "check"],
        "annotate": "read",
    },
    {
        "name": "sf_list_scenarios",
        "description": "按状态过滤列场景（只读）。status 取值 candidate/active/covered/deprecated，缺省全部。",
        "inputSchema": {"type": "object", "properties": {
            "project": {"type": "string"},
            "status": {"type": "string", "enum": ["candidate", "active", "covered", "deprecated"]},
        }},
        "args": lambda kw: _cli_args(["list"], {"project": ["--project"], "status": ["--status"]}, kw),
        "annotate": "read",
    },
    {
        "name": "sf_propose",
        "description": "提交提案到待审区（智能体或人提交均走此入口，人批准后才生效）。"
                       "op 取值：new_scenario（scenario 七字段）、append_failure_mode、update_scenario（changes 只含可改字段）、"
                       "delete_scenario、status_change（new_status）、merge（target_scenario_id）、deprecate。",
        "inputSchema": {"type": "object", "properties": {
            "project": {"type": "string"},
            "payload": {"type": "object", "description": "提案载荷 JSON：{op, proposed_by, reason, ...}；"
                           "new_scenario 时含 scenario:{id,persona_anchor,task,expected_outcome,failure_modes,acceptance_ref,status,task_axis}"},
        }, "required": ["payload"]},
        "annotate": "write",
        "args": lambda kw: ["--project", kw.get("project", "default"),
                            "propose", "--json", json.dumps(kw["payload"], ensure_ascii=False)],
    },
    {
        "name": "sf_pending",
        "description": "列出待审提案（含全量内容：场景卡字段/修改对照等，供审核判断）。只读。",
        "inputSchema": {"type": "object", "properties": {
            "project": {"type": "string"},
        }},
        "args": lambda kw: ["--project", kw.get("project", "default"), "pending"],
        "annotate": "read",
    },
    {
        "name": "sf_approve",
        "description": "【高影响·需人明确授权】批准提案：提交入活库并记台账。Web 控制台批准与 CLI/MCP 批准等效。",
        "inputSchema": {"type": "object", "properties": {
            "project": {"type": "string"}, "pr_id": {"type": "string"},
        }, "required": ["pr_id"]},
        "annotate": "human",
        "args": lambda kw: _cli_args(["approve"], {"project": ["--project"], "pr_id": ["--pr"]}, kw),
    },
    {
        "name": "sf_reject",
        "description": "【高影响·需人明确授权】驳回提案，理由必填并记台账。",
        "inputSchema": {"type": "object", "properties": {
            "project": {"type": "string"}, "pr_id": {"type": "string"}, "reason": {"type": "string"},
        }, "required": ["pr_id", "reason"]},
        "annotate": "human",
        "args": lambda kw: _cli_args(["reject"], {"project": ["--project"], "pr_id": ["--pr"], "reason": ["--reason"]}, kw),
    },
    {
        "name": "sf_build_suite",
        "description": "按组卷规则生成场景集（失败优先→画像保底→轴配比）。场景管理智能体调用。",
        "inputSchema": {"type": "object", "properties": {
            "project": {"type": "string"}, "iteration_ref": {"type": "string"},
        }},
        "annotate": "write",
        "args": lambda kw: _cli_args(["build-suite"], {"project": ["--project"], "iteration_ref": ["--iteration-ref"]}, kw),
    },
    {
        "name": "sf_derive",
        "description": "从场景集派生需求卡（需求发生智能体领取场景集）。suite 状态 built→consumed。",
        "inputSchema": {"type": "object", "properties": {
            "project": {"type": "string"}, "suite_id": {"type": "string"},
        }, "required": ["suite_id"]},
        "annotate": "write",
        "args": lambda kw: _cli_args(["derive"], {"project": ["--project"], "suite_id": ["--suite"]}, kw),
    },
    {
        "name": "sf_demands",
        "description": "列出需求卡与状态分布（derived/claimed/delivered/evaluated）。只读。",
        "inputSchema": {"type": "object", "properties": {
            "project": {"type": "string"},
        }},
        "args": lambda kw: ["--project", kw.get("project", "default"), "demands"],
        "annotate": "read",
    },
    {
        "name": "sf_demand_status",
        "description": "需求卡状态流转（dev/eval 领取交付）：derived→claimed→delivered→evaluated，actor 必填。",
        "inputSchema": {"type": "object", "properties": {
            "project": {"type": "string"}, "demand_id": {"type": "string"},
            "to": {"type": "string"}, "actor": {"type": "string"},
        }, "required": ["demand_id", "actor"]},
        "annotate": "write",
        "args": lambda kw: _cli_args(["demand-status"],
                      {"project": ["--project"], "demand_id": ["--demand"],
                       "to": ["--to"], "actor": ["--actor"]}, kw),
    },
    {
        "name": "sf_report",
        "description": "评估智能体回写评分证据：{scores:{D1..D5}, total, failure_levels:[F1..F4], summary, new_failure_mode}。"
                       "F1/F2 带 new_failure_mode 时自动产失败模式回流提案。",
        "inputSchema": {"type": "object", "properties": {
            "project": {"type": "string"}, "scenario_id": {"type": "string"},
            "evidence": {"type": "object", "description": "评分证据 JSON"},
        }, "required": ["scenario_id", "evidence"]},
        "annotate": "write",
        "args": lambda kw: ["--project", kw.get("project", "default"),
                            "report", "--scenario", kw["scenario_id"],
                            "--evidence", json.dumps(kw["evidence"], ensure_ascii=False)],
    },
    {
        "name": "sf_close_suite",
        "description": "关轮：suite 置 closed，回写各成员评估结论。迭代完成后执行。",
        "inputSchema": {"type": "object", "properties": {
            "project": {"type": "string"}, "suite_id": {"type": "string"}, "note": {"type": "string"},
        }, "required": ["suite_id"]},
        "annotate": "write",
        "args": lambda kw: _cli_args(["close-suite"], {"project": ["--project"], "suite_id": ["--suite"], "note": ["--note"]}, kw),
    },
    {
        "name": "sf_add_persona",
        "description": "新建画像并挂网格轴（初始化类，直接写入）。自动编号。",
        "inputSchema": {"type": "object", "properties": {
            "project": {"type": "string"}, "name": {"type": "string"},
            "anchor": {"type": "string"}, "negative": {"type": "string", "description": "负面属性，逗号分隔"},
        }, "required": ["name", "anchor"]},
        "annotate": "write",
        "args": lambda kw: _cli_args(["add-persona"], {"project": ["--project"], "name": ["--name"],
                      "anchor": ["--anchor"], "negative": ["--negative"]}, kw),
    },
    {
        "name": "sf_set_grid",
        "description": "设置任务轴（初始化类，直接写入）。tasks 格式 'T1:核心:5,T2:周边:3'。",
        "inputSchema": {"type": "object", "properties": {
            "project": {"type": "string"}, "tasks": {"type": "string"},
        }, "required": ["tasks"]},
        "annotate": "write",
        "args": lambda kw: _cli_args(["set-grid"], {"project": ["--project"], "tasks": ["--tasks"]}, kw),
    },
    {
        "name": "sf_init_rubric",
        "description": "初始化 rubric-v1 判据集入项目（幂等，不覆盖已有版本）。",
        "inputSchema": {"type": "object", "properties": {
            "project": {"type": "string"},
        }},
        "annotate": "write",
        "args": lambda kw: ["--project", kw.get("project", "default"), "init-rubric"],
    },
    {
        "name": "sf_delete_project",
        "description": "【高影响·需人确认】删除项目（不可恢复）。需 confirm 与 name 一致二次确认；default 与含未关闭场景集的项目拒删。",
        "inputSchema": {"type": "object", "properties": {
            "name": {"type": "string"}, "confirm": {"type": "string"},
        }, "required": ["name", "confirm"]},
        "annotate": "human",
        "args": lambda kw: ["delete-project", "--name", kw["name"], "--confirm", kw["confirm"]],
    },
]


# ---------------------------------------------------------------- MCP 执行层


def run_forge(args_list):
    """调 forge.py，返回结构化输出。"""
    proc = subprocess.run([sys.executable, str(FORGE)] + args_list,
                          capture_output=True, text=True, timeout=60)
    out = proc.stdout.strip()
    if proc.returncode == 0:
        try:
            return {"ok": True, "result": json.loads(out)}
        except json.JSONDecodeError:
            return {"ok": True, "result": out}
    return {"ok": False, "error": (proc.stderr.strip() or out or "forge.py 执行失败")[:800]}


def tool_result(payload):
    return {"content": [{"type": "text",
                         "text": json.dumps(payload, ensure_ascii=False, indent=2)}]}


def tool_for(name):
    for t in TOOLS:
        if t["name"] == name:
            return t
    return None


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
    try:
        args = tool["args"](kwargs)
    except KeyError as e:
        return {"jsonrpc": "2.0", "id": params.get("_id"),
                "error": {"code": -32602, "message": f"参数构造失败：{e}"}}
    result = run_forge(args)
    return {"jsonrpc": "2.0", "id": params.get("_id"), "result": tool_result(result)}


def handle_request(req):
    method = req.get("method", "")
    rid = req.get("id")
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "scenario-forge", "version": "0.1.0"},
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
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": tools}}
    if method == "tools/call":
        params = dict(req.get("params", {}))
        params["_id"] = rid
        return handle_tools_call(params)
    if rid is not None:
        return {"jsonrpc": "2.0", "id": rid,
                "error": {"code": -32601, "message": f"未知方法 {method}"}}
    return None


def main():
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