#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""forge.py — Scenario Forge 确定性操作脚本（提案提交与活库写入唯一入口）。

多项目支持：每个项目是 projects/<项目名>/ 下的独立数据容器
（grid.json / suite-rules.json / personas/ / scenarios/ / pending/ /
suites/ / tasks/ / ledger.jsonl），项目间完全隔离。
--project 指定项目名，缺省为 default；项目不存在时报错并提示可用项目。

子命令（幂等；活库写操作只有 approve/reject 两个，均由人经 Web 控制台触发）：
  projects    列出所有项目
  propose     新建提案写入 pending/，校验七字段，拒收缺字段
  list        按状态过滤活库（只读）
  build-suite 按 suite-rules.json 组卷生成场景集，成员冻结并记台账
  derive      从场景集取成员派生需求卡（tasks/ 目录）
  report      把评估证据挂到对应提案（不直写活库）
  pending     列出待审提案及摘要
  approve     人批准后把提案提交入活库并记台账
  reject      驳回提案，理由记台账
  stats       输出活跃数、空格子清单、待审数、场景集状态

仅用 Python 3 标准库。
"""

import argparse
import os
import json
import re
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import contract as C  # noqa: E402  单点契约（枚举/错误码/状态机/能力矩阵）
import paths  # noqa: E402  数据根解析（SF_PROJECTS_DIR，测试隔离用）
import policy as P  # noqa: E402  项目级审批策略（assisted 模式的自动生效判定）
import bundle as B  # noqa: E402  项目包导入导出（.sfproj.json）

ROOT = paths.ROOT
PROJECTS_DIR = paths.projects_dir()
DEFAULT_PROJECT = "default"

REQUIRED_FIELDS = ["id", "persona_anchor", "task", "expected_outcome",
                   "failure_modes", "acceptance_ref", "status"]
SCENARIO_STATUSES = ["candidate", "active", "covered", "deprecated"]
PR_OPS = ["new_scenario", "append_failure_mode", "update_scenario",
          "delete_scenario", "status_change", "merge", "deprecate"]
# update_scenario 允许修改的字段（id/status 不可改：id 永不复用，状态走 status_change）
UPDATABLE_FIELDS = ["task", "expected_outcome", "failure_modes",
                    "acceptance_ref", "persona_anchor", "task_axis"]
PR_ID_RE = re.compile(r"^PR-(\d{4})\.json$")


# ---------------------------------------------------------------- 项目路径

class Project:
    """一个项目的数据容器路径集合。"""

    def __init__(self, name):
        self.name = name
        self.root = PROJECTS_DIR / name
        self.grid = self.root / "grid.json"
        self.rules = self.root / "suite-rules.json"
        self.scenarios = self.root / "scenarios"
        self.personas = self.root / "personas"
        self.suites = self.root / "suites"
        self.pending = self.root / "pending"
        self.tasks = self.root / "tasks"
        self.reports = self.root / "reports"
        self.ledger = self.root / "ledger.jsonl"
        self.rubrics = self.root / "rubrics"

    @property
    def exists(self):
        return self.root.is_dir() and self.grid.exists()


def list_projects():
    if not PROJECTS_DIR.is_dir():
        return []
    return sorted(p.name for p in PROJECTS_DIR.iterdir() if p.is_dir())


def get_project(name):
    if not name:
        name = DEFAULT_PROJECT
    proj = Project(name)
    if not proj.exists:
        avail = list_projects()
        die(f"项目 {name} 不存在（可用项目：{avail or '无'}；"
            f"新建项目：mkdir -p projects/{name} 并放入 grid.json/suite-rules.json）", "NOT_FOUND")
    return proj


def append_project_event(kind, name, note=""):
    """项目级事件全局登记（projects/_projects.jsonl）：项目被删后仍留痕。"""
    PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
    with open(PROJECTS_DIR / "_projects.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": now_iso(), "event": kind, "project": name,
                            "note": note}, ensure_ascii=False) + "\n")


def ensure_project(name):
    """新建项目骨架（grid.json + suite-rules.json + 空目录）。"""
    proj = Project(name)
    if proj.exists:
        print(json.dumps({"ok": True, "project": name, "created": False},
                         ensure_ascii=False))
        return proj
    proj.root.mkdir(parents=True, exist_ok=True)
    for d in ("scenarios", "personas", "pending", "suites", "tasks", "reports"):
        (proj.root / d).mkdir(exist_ok=True)
    grid = {
        "version": "1.0",
        "description": f"Scenario Forge 坐标网格：项目 {name}。空格子是派生任务清单。",
        "persona_axis": [],
        "task_axis": [],
        "cells": {},
    }
    rules = {
        "version": "1.0",
        "description": f"组卷规则：项目 {name}。规则变更须记版本。",
        "task_axis_ratio": {},
        "persona_min_per_persona": 2,
        "failure_priority_rounds": 2,
        "difficulty_ramp": True,
        "max_suite_size": 12,
        "auto_approve_low_impact": ["append_failure_mode"],
        "human_approval_required": ["new_scenario", "status_change", "merge", "deprecate"],
    }
    dump_json(proj.grid, grid)
    dump_json(proj.rules, rules)
    # 审批策略随骨架落盘（默认 human：不授权任何自动生效）
    P.save(proj, P.default_policy())
    append_project_event("project_created", name)
    print(json.dumps({"ok": True, "project": name, "created": True}, ensure_ascii=False))
    return proj


# ---------------------------------------------------------------- 基础工具

def now_iso():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def die(msg, code="VALIDATION", details=None):
    """统一错误出口：stderr 首行人类可读，次行机器可读（[SFERR] 前缀）。
    三端各自解析 [SFERR] 行得到 {code,message,details}，HTTP 状态按 code 映射。"""
    print(f"[错误] {msg}", file=sys.stderr)
    print("[SFERR]" + json.dumps({"code": code, "message": msg,
                                  "details": details or {}}, ensure_ascii=False),
          file=sys.stderr)
    sys.exit(1)


def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def dump_json(path, obj):
    """原子写：临时文件 + rename，避免半截 JSON。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-", suffix=".json")
    try:
        with open(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
            f.write("\n")
        Path(tmp).replace(path)
    finally:
        if Path(tmp).exists():
            Path(tmp).unlink()


def actor_context():
    """执行者上下文（服务端注入）：读环境变量 SF_ACTOR_JSON（有就写台账，
    不传递则不写，不由智能体自报）。返回 dict 或 None。字段见设计文档 §4.6：
    {actor_type, actor_id, actor_name, run_id, via}（均可选，旧条目缺字段照常读）。"""
    raw = os.environ.get("SF_ACTOR_JSON", "")
    if not raw:
        return None
    try:
        ctx = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(ctx, dict):
        return None
    allowed = ("actor_type", "actor_id", "actor_name", "run_id", "via")
    return {k: v for k, v in ctx.items() if k in allowed and v not in (None, "")}


def apply_actor(rec):
    """把执行者上下文并入提案/报告等记录（展示优先 actor_name，保留原有兼容字段）。"""
    ctx = actor_context()
    if ctx:
        rec.update(ctx)
    return rec


def append_ledger(proj, entry):
    """追加台账（append-only）并为条目分配 event_id（LE-序号），返回该条目。

    若环境注入了执行者上下文（SF_ACTOR_JSON，由 server 鉴权层产生），
    自动并入 actor_* / run_id / via 字段；CLI 直跑无上下文时不写。"""
    ctx = actor_context()
    if ctx:
        proc = {k: v for k, v in ctx.items() if k not in entry or not entry.get(k)}
        if proc:
            entry.update(proc)
    proj.ledger.parent.mkdir(parents=True, exist_ok=True)
    seq = 0
    if proj.ledger.exists():
        with open(proj.ledger, encoding="utf-8") as f:
            seq = sum(1 for line in f if line.strip())
    entry.setdefault("event_id", f"LE-{seq + 1:05d}")
    with open(proj.ledger, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def load_ledger(proj):
    """读取台账；历史条目（早期无 event_id）按行号回填 LE-xxxxx（只影响返回，不改盘）。"""
    if not proj.ledger.exists():
        return []
    entries = []
    seq = 0
    for line in proj.ledger.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        seq += 1
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            print(f"[警告] 台账存在无法解析的行，已跳过：{line[:60]}", file=sys.stderr)
            continue
        e.setdefault("event_id", f"LE-{seq:05d}")
        entries.append(e)
    return entries


def read_scenario(proj, sid):
    """读场景卡（.json 或 .md 中的 JSON 块），返回 dict 或 None。"""
    for ext in (".json", ".md"):
        p = proj.scenarios / f"{sid}{ext}"
        if p.exists():
            text = p.read_text(encoding="utf-8")
            if ext == ".json":
                return json.loads(text)
            m = re.search(r"```json\s*(\{.*?\})\s*```", text, re.S)
            if not m:
                die(f"{p.name} 缺少 ```json 代码块，无法解析场景卡", "VALIDATION")
            return json.loads(m.group(1))
    return None


def list_scenario_ids(proj):
    ids = set()
    for p in sorted(proj.scenarios.glob("SC-*")):
        ids.add(p.stem)
    return sorted(ids)


def next_pr_id(proj):
    max_n = 0
    for p in proj.pending.glob("PR-*.json"):
        m = PR_ID_RE.match(p.name)
        if m:
            max_n = max(max_n, int(m.group(1)))
    return f"PR-{max_n + 1:04d}"


def load_persona_ids(proj):
    ids = set()
    for p in sorted(proj.personas.glob("P-*.md")):
        m = re.match(r"(P-\d+)", p.stem)
        if m:
            ids.add(m.group(1))
    return sorted(ids)


def anchor_to_name_map(proj):
    """画像锚点 P-001 -> 画像轴显示名（从画像文件首行解析）。"""
    m = {}
    for p in sorted(proj.personas.glob("P-*.md")):
        first = p.read_text(encoding="utf-8").splitlines()[0] if p.exists() else ""
        match = re.match(r"#\s*(P-\d+)\s+(.+)", first.strip())
        if match:
            m[match.group(1)] = match.group(2).strip()
    return m


def load_personas(proj):
    """画像清单（编号/名称/锚点/负面属性）——CLI/HTTP/MCP 共用同一实现。"""
    items = []
    if not proj.personas.is_dir():
        return items
    for p in sorted(proj.personas.glob("P-*.md")):
        lines = p.read_text(encoding="utf-8").splitlines()
        head = re.match(r"#\s*(P-\d+)\s+(.+)", lines[0].strip() if lines else "")
        anchor = negative = ""
        for ln in lines:
            if ln.startswith("- 画像锚点："):
                anchor = ln.split("：", 1)[-1].strip()
            elif ln.startswith("- 负面属性："):
                negative = ln.split("：", 1)[-1].strip()
        items.append({"id": head.group(1) if head else p.stem,
                      "name": head.group(2).strip() if head else "",
                      "anchor": anchor, "negative": negative})
    return items


PAGE_LIMIT_DEFAULT = 20
PAGE_LIMIT_MAX = 500


def _page_number(value, field, allow_zero):
    """解析单个分页整数参数；非法值统一走 VALIDATION。"""
    if isinstance(value, bool):
        die(f"{field} 须为整数", "VALIDATION", {"field": field})
    if isinstance(value, int):
        n = value
    else:
        s = str(value).strip()
        if not re.fullmatch(r"-?\d+", s):
            die(f"{field} 须为整数", "VALIDATION", {"field": field})
        n = int(s)
    if n < 0 or (n == 0 and not allow_zero):
        if field == "limit":
            die("limit 须为正整数（1-500）", "VALIDATION", {"field": "limit"})
        die("offset 须为非负整数", "VALIDATION", {"field": "offset"})
    return n


def parse_pagination(limit=None, offset=None, default_limit=PAGE_LIMIT_DEFAULT):
    """统一解析 CLI/内部 pagination 参数：默认值、上限夹紧、非法值 VALIDATION。"""
    if limit in (None, ""):
        lim = default_limit
    else:
        lim = _page_number(limit, "limit", allow_zero=False)
        if lim > PAGE_LIMIT_MAX:
            lim = PAGE_LIMIT_MAX
    if offset in (None, ""):
        off = 0
    else:
        off = _page_number(offset, "offset", allow_zero=True)
    return lim, off


def window(items, limit=None, offset=0):
    """分页窗口（items 已按展示顺序排列）。
    返回 (选中条目, total, count, offset, limit, truncated)。
    limit/offset 在此统一校验：limit 为正整数（>500 夹紧到 500），offset 非负整数。"""
    total = len(items)
    if limit in (None, ""):
        lim = None
    else:
        lim = _page_number(limit, "limit", allow_zero=False)
        if lim > PAGE_LIMIT_MAX:
            lim = PAGE_LIMIT_MAX
    off = 0 if offset in (None, "") else _page_number(offset, "offset", allow_zero=True)
    end = total if lim is None else off + lim
    sel = items[off:end]
    return sel, total, len(sel), off, lim, off + len(sel) < total


def _task_axis_of(sc):
    """从场景卡取任务轴 id：优先 task_axis，其次 cell_key 末段。"""
    for key in ("task_axis", "cell_key"):
        v = sc.get(key, "")
        if key == "task_axis" and v:
            return v
        if "|" in v:
            return v.split("|")[-1]
    return ""


# ---------------------------------------------------------------- 审批策略

def _policy_context(proj, pr):
    """自动生效判定的上下文：画像/任务轴/判据/活库卡/台账用量。"""
    grid = load_json(proj.grid)
    rubric_dims = {}
    for p in sorted(proj.rubrics.glob("*.json")):
        r = load_json(p)
        rubric_dims[r.get("version") or p.stem] = set((r.get("dimensions") or {}).keys())
    scenarios = []
    for sid in list_scenario_ids(proj):
        sc = read_scenario(proj, sid)
        if sc:
            scenarios.append(sc)
    entries = load_ledger(proj)
    today = datetime.now().astimezone().strftime("%Y-%m-%d")
    retired = {e.get("scenario_id") for e in entries if e.get("op") == "deleted"}
    return {
        "persona_ids": set(load_persona_ids(proj)),
        "task_axis_ids": {t.get("id") for t in grid.get("task_axis", []) if t.get("id")},
        "rubric_dims": rubric_dims,
        "scenarios": scenarios,
        "existing_ids": set(list_scenario_ids(proj)),
        "retired_ids": retired,
        **P.usage(entries, today),
    }


def _auto_decision(proj, pr, rules):
    """决定提案走自动生效还是人审。

    返回 {applied, approval, approved_by, policy_version, deferred_reason}。
    规则优先（suite-rules.auto_approve_low_impact），其次项目审批策略（assisted）。
    策略允许但条件不满足时，给 deferred_reason（智能体据此改写，不反复重试）。
    """
    op = pr.get("op")
    if op in (rules.get("auto_approve_low_impact") or []):
        return {"applied": True, "approval": "auto:rule", "approved_by": "auto:rule",
                "policy_version": None, "deferred_reason": ""}
    pol = P.load(proj)
    cfg = (pol.get("ops") or {}).get(op)
    if pol.get("mode") != "assisted" or not cfg or not cfg.get("enabled"):
        return {"applied": False, "approval": "human", "approved_by": "human",
                "policy_version": pol.get("version"), "deferred_reason": ""}
    ok, reason, meta = P.evaluate(pr, pol, _policy_context(proj, pr))
    ver = pol.get("version")
    if not ok:
        return {"applied": False, "approval": "human", "approved_by": "human",
                "policy_version": ver, "deferred_reason": reason, "meta": meta}
    return {"applied": True, "approval": f"auto:policy-v{ver}",
            "approved_by": f"auto:policy-v{ver}", "policy_version": ver,
            "deferred_reason": "", "meta": meta}


def cmd_approval_policy(proj, _args):
    """读项目审批策略：模式/版本/自动 op/用量/支持与禁止清单。"""
    out = P.view(proj, load_ledger(proj))
    out["ok"] = True
    print(json.dumps(out, ensure_ascii=False, indent=2))


def cmd_set_approval_policy(proj, args):
    """人专属：项目级授权（human ⇄ assisted）。每次变更升版本并全量记台账。"""
    if args.json:
        payload = json.loads(args.json)
    else:
        payload = json.load(sys.stdin)
    cur = P.load(proj)
    try:
        new = P.validate(payload, cur)
    except P.PolicyError as e:
        die(e.message, e.code, e.details)
    before = {k: v for k, v in cur.items() if k != "broken"}
    new.update({
        "version": int(cur.get("version") or 0) + 1,
        "updated_at": now_iso(),
        "updated_by": args.by or "human",
    })
    P.save(proj, new)
    ev = append_ledger(proj, {
        "ts": now_iso(), "op": "policy_changed", "scenario_id": "",
        "reason": f"mode={new['mode']} ops={sorted((new.get('ops') or {}))}",
        "evidence_ref": {"before": before, "after": new}})
    out = P.view(proj, load_ledger(proj))
    out.update({"ok": True, "changed": True, "ledger_event": ev["event_id"]})
    print(json.dumps(out, ensure_ascii=False, indent=2))


# ---------------------------------------------------------------- propose

def cmd_propose(proj, args):
    """从 --json 或 stdin 读提案载荷，校验七字段后写入 pending/。"""
    rules = load_json(proj.rules)
    if args.json:
        payload = json.loads(args.json)
    else:
        payload = json.load(sys.stdin)

    op = payload.get("op", "new_scenario")
    if op not in PR_OPS:
        die(f"op 必须是 {PR_OPS} 之一，收到：{op}", "VALIDATION")

    # 幂等：同一 client_ref 的未决提案直接返回，不重复建（重试/重放安全）
    client_ref = str(payload.get("client_ref") or "")
    if client_ref:
        for p in sorted(proj.pending.glob("PR-*.json")):
            old = load_json(p)
            if old.get("client_ref") == client_ref and \
                    old.get("status") in ("pending", "auto_approved"):
                print(json.dumps({"ok": True, "duplicate": True, "pr_id": old["pr_id"],
                                  "op": old.get("op"), "status": old.get("status"),
                                  "client_ref": client_ref}, ensure_ascii=False))
                return

    persona_ids = load_persona_ids(proj)
    pr = None

    if op == "new_scenario":
        sc = payload.get("scenario", payload)
        missing = [f for f in REQUIRED_FIELDS if not sc.get(f)]
        if missing:
            die(f"场景卡缺字段，拒收：{missing}", "MISSING_FIELD",
                {"missing": missing})
        if sc["status"] not in SCENARIO_STATUSES:
            die(f"status 必须是 {SCENARIO_STATUSES} 之一，收到：{sc['status']}", "VALIDATION")
        if sc["persona_anchor"] not in persona_ids:
            die(f"persona_anchor {sc['persona_anchor']} 不在画像库中（现有：{persona_ids}）", "VALIDATION")
        sid = sc["id"]
        if not re.fullmatch(r"SC-\d{3}", sid):
            die(f"场景 id 须为 SC-NNN 格式，收到：{sid}", "VALIDATION")
        if read_scenario(proj, sid) is not None:
            die(f"场景 {sid} 已存在，拒绝重复提案", "CONFLICT")
        # id 永不复用：已删除的 id 也占用（从台账 deleted 事件查）
        for e in load_ledger(proj):
            if e.get("op") == "deleted" and e.get("scenario_id") == sid:
                die(f"场景 id {sid} 曾被删除，永不复用（台账可查）", "CONFLICT")
        pr = {
            "pr_id": next_pr_id(proj),
            "op": op,
            "proposed_at": now_iso(),
            "proposed_by": payload.get("proposed_by", "agent"),
            "scenario": sc,
            "status": "pending",
            "reason": payload.get("reason", ""),
        }
    elif op == "append_failure_mode":
        sid = payload.get("scenario_id")
        fm = payload.get("failure_mode")
        evidence = payload.get("evidence_ref", "")
        if not sid or not fm:
            die("append_failure_mode 需要 scenario_id 与 failure_mode", "MISSING_FIELD",
                {"missing": [k for k in ("scenario_id", "failure_mode") if not payload.get(k)]})
        sc = read_scenario(proj, sid)
        if sc is None:
            die(f"场景 {sid} 不存在", "NOT_FOUND")
        if sc.get("status") not in ("active", "candidate"):
            die(f"仅 active/candidate 场景可追加失败模式，当前 {sid} 状态为 {sc.get('status')}", "CONFLICT")
        pr = {
            "pr_id": next_pr_id(proj),
            "op": op,
            "proposed_at": now_iso(),
            "proposed_by": payload.get("proposed_by", "agent"),
            "scenario_id": sid,
            "failure_mode": fm,
            "evidence_ref": evidence,
            "status": "pending",
            "reason": payload.get("reason", ""),
        }
    elif op in ("status_change", "deprecate", "merge"):
        sid = payload.get("scenario_id")
        if not sid:
            die(f"{op} 需要 scenario_id", "MISSING_FIELD", {"missing": ["scenario_id"]})
        sc = read_scenario(proj, sid)
        if sc is None:
            die(f"场景 {sid} 不存在", "NOT_FOUND")
        pr = {
            "pr_id": next_pr_id(proj),
            "op": op,
            "proposed_at": now_iso(),
            "proposed_by": payload.get("proposed_by", "agent"),
            "scenario_id": sid,
            "status": "pending",
            "reason": payload.get("reason", ""),
            "evidence_ref": payload.get("evidence_ref", ""),
        }
        if op == "status_change":
            new_status = payload.get("new_status")
            if new_status not in SCENARIO_STATUSES:
                die(f"status_change 的 new_status 必须是 {SCENARIO_STATUSES} 之一", "VALIDATION")
            pr["new_status"] = new_status
        elif op == "merge":
            target = payload.get("target_scenario_id")
            if not target or target == sid or read_scenario(proj, target) is None:
                die("merge 需要有效的 target_scenario_id（且不能与源相同）", "VALIDATION")
            pr["target_scenario_id"] = target
    elif op == "update_scenario":
        sid = payload.get("scenario_id")
        changes = payload.get("changes", {}) or {}
        if not sid:
            die("update_scenario 需要 scenario_id", "MISSING_FIELD", {"missing": ["scenario_id"]})
        if not isinstance(changes, dict) or not changes:
            die("update_scenario 需要非空 changes 对象", "MISSING_FIELD",
                {"missing": ["changes"]})
        bad = [k for k in changes if k not in UPDATABLE_FIELDS]
        if bad:
            die(f"不可修改字段（仅允许 {UPDATABLE_FIELDS}）：{bad}", "VALIDATION",
                {"field": bad})
        sc = read_scenario(proj, sid)
        if sc is None:
            die(f"场景 {sid} 不存在", "NOT_FOUND")
        if "persona_anchor" in changes and changes["persona_anchor"] not in load_persona_ids(proj):
            die(f"persona_anchor {changes['persona_anchor']} 不在画像库中", "VALIDATION")
        pr = {
            "pr_id": next_pr_id(proj),
            "op": op,
            "proposed_at": now_iso(),
            "proposed_by": payload.get("proposed_by", "agent"),
            "scenario_id": sid,
            "changes": changes,
            "status": "pending",
            "reason": payload.get("reason", ""),
        }
    elif op == "delete_scenario":
        sid = payload.get("scenario_id")
        if not sid:
            die("delete_scenario 需要 scenario_id", "MISSING_FIELD", {"missing": ["scenario_id"]})
        if read_scenario(proj, sid) is None:
            die(f"场景 {sid} 不存在", "NOT_FOUND")
        pr = {
            "pr_id": next_pr_id(proj),
            "op": op,
            "proposed_at": now_iso(),
            "proposed_by": payload.get("proposed_by", "agent"),
            "scenario_id": sid,
            "status": "pending",
            "reason": payload.get("reason", ""),
        }
    else:
        die(f"不支持的 op：{op}", "VALIDATION")

    if client_ref:
        pr["client_ref"] = client_ref
    apply_actor(pr)  # 服务端注入的执行者上下文（actor_id/actor_name/run_id/via，兼容保留 proposed_by）

    # 自动生效判定：规则白名单（低影响）→ 项目审批策略（assisted，带硬条件+配额）
    decision = _auto_decision(proj, pr, rules)
    if decision["applied"]:
        pr["status"] = "auto_approved"
        pr["approved_at"] = now_iso()
        pr["approved_by"] = decision["approved_by"]
        ev = apply_proposal(proj, pr, approval=decision["approval"])
        pr["ledger_event"] = ev["event_id"] if ev else ""
        dump_json(proj.pending / f"{pr['pr_id']}.json", pr)
        out = {"ok": True, "pr_id": pr["pr_id"], "op": op, "status": "auto_approved",
               "duplicate": False, "auto_approved": True,
               "approval_required": "auto", "approval": decision["approval"],
               "ledger_event": pr["ledger_event"],
               "next": f"已自动生效（{decision['approval']}）"}
        if decision.get("policy_version") is not None:
            out["policy_version"] = decision["policy_version"]
        if op == "new_scenario":
            out["scenario_id"] = pr["scenario"]["id"]
        elif pr.get("scenario_id"):
            out["scenario_id"] = pr["scenario_id"]
        print(json.dumps(out, ensure_ascii=False))
        return

    deferred = decision.get("deferred_reason") or ""
    if deferred:
        pr["deferred_reason"] = deferred
    dump_json(proj.pending / f"{pr['pr_id']}.json", pr)
    out = {"ok": True, "pr_id": pr["pr_id"], "op": op,
           "status": "pending", "duplicate": False,
           "approval_required": "human",
           "next": "等待人批准：approve --pr %s" % pr["pr_id"]}
    if deferred:
        out["deferred_reason"] = deferred
        out["next"] = f"未自动生效（{deferred}）；等待人批准：approve --pr {pr['pr_id']}"
    if decision.get("policy_version") is not None:
        out["policy_version"] = decision["policy_version"]
    print(json.dumps(out, ensure_ascii=False))


# ---------------------------------------------------------------- pending / list

def _pr_item(pr, name_map, decision=None, existing_ids=None, prior=None):
    """提案文件 → 控制台可渲染条目（与状态无关）。

    审核者要看的实质内容全量带上；decision 为已决提案补审批信息
    （decided_at / decided_by / reject_reason），待审条目不带。
    existing_ids / prior 让前端无需全量拉场景即可显示目标是否存在与修改前旧值。
    """
    target = pr.get("scenario_id") or (pr.get("scenario") or {}).get("id", "")
    item = {"pr_id": pr["pr_id"], "op": pr["op"],
            "status": pr.get("status", "pending"),
            "proposed_at": pr.get("proposed_at", ""),
            "proposed_by": pr.get("proposed_by", ""),
            "actor_id": pr.get("actor_id", ""), "actor_name": pr.get("actor_name", ""),
            "via": pr.get("via", ""),
            "reason": pr.get("reason", ""),
            "deferred_reason": pr.get("deferred_reason", ""),
            "scenario_id": target}
    if existing_ids is not None:
        item["target_exists"] = target in existing_ids
    # 审核者要看的实质内容全量带上
    if pr["op"] == "new_scenario":
        sc = pr["scenario"]
        item["scenario"] = {
            "id": sc["id"],
            "persona": f"{sc['persona_anchor']}（{name_map.get(sc['persona_anchor'], '')}）",
            "task": sc["task"],
            "expected_outcome": sc["expected_outcome"],
            "failure_modes": sc["failure_modes"],
            "acceptance_ref": sc["acceptance_ref"],
            "status": sc["status"],
            "task_axis": sc.get("task_axis", ""),
        }
    elif pr["op"] == "update_scenario":
        item["changes"] = pr.get("changes", {})
        if prior is not None:
            item["prior"] = {k: prior.get(k) for k in item["changes"]}
    elif pr["op"] == "append_failure_mode":
        item["failure_mode"] = pr.get("failure_mode", "")
        item["evidence_ref"] = pr.get("evidence_ref", "")
    elif pr["op"] == "status_change":
        item["new_status"] = pr.get("new_status", "")
    elif pr["op"] == "merge":
        item["target_scenario_id"] = pr.get("target_scenario_id", "")
    # delete_scenario / deprecate：scenario_id + reason 已够
    if decision:
        item.update(decision)
    return item


PENDING_STATUSES = ("pending", "approved", "rejected", "auto_approved")


def cmd_pending(proj, args):
    """提案清单（历史可查），默认仍是「待审 + 自动生效」。

    --status：pending（默认）｜auto_approved｜approved｜rejected｜all。
    批准/驳回只改 status、不删文件，所以「待审变更」页能按状态回看全部历史
    （含全量内容与审批人/审批时间/驳回理由）；四类计数随每次返回，供子标签用。
    """
    status = (getattr(args, "status", "") or "").strip()
    if status and status != "all" and status not in PENDING_STATUSES:
        die(f"未知 status：{status}", "VALIDATION",
            {"allowed": ["all", *PENDING_STATUSES]})
    want = ({"pending", "auto_approved"} if not status
            else (set(PENDING_STATUSES) if status == "all" else {status}))
    prs, autos, hist = [], [], []
    counts = {k: 0 for k in PENDING_STATUSES}
    name_map = anchor_to_name_map(proj)
    existing_ids = set(list_scenario_ids(proj))
    ledger_by_pr = {}
    for e in load_ledger(proj):
        if e.get("pr_id"):
            ledger_by_pr[e["pr_id"]] = e
    for p in sorted(proj.pending.glob("PR-*.json")):
        pr = load_json(p)
        st = pr.get("status") or "pending"
        counts[st] = counts.get(st, 0) + 1
        if st == "auto_approved":
            if "auto_approved" not in want:
                continue
            ev = ledger_by_pr.get(pr["pr_id"], {})
            target = pr.get("scenario_id") or (pr.get("scenario") or {}).get("id") or ""
            autos.append({
                "pr_id": pr["pr_id"],
                "op": pr["op"],
                "created_at": pr.get("proposed_at") or pr.get("approved_at") or "",
                "proposed_at": pr.get("proposed_at", ""),
                "approved_at": pr.get("approved_at", ""),
                "proposed_by": pr.get("proposed_by", ""),
                "actor_id": pr.get("actor_id") or ev.get("actor_id", ""),
                "actor_name": pr.get("actor_name") or ev.get("actor_name", ""),
                "via": pr.get("via") or ev.get("via", ""),
                "reason": pr.get("reason", ""),
                "scenario_id": target,
                "client_ref": pr.get("client_ref", ""),
                "ledger_event": pr.get("ledger_event") or ev.get("event_id", ""),
                "approval_required": "auto",
                "auto_approved": True,
                "approved_by": pr.get("approved_by", ""),
                "approval": ev.get("approval", ""),
                "failure_mode": pr.get("failure_mode", ""),
                "evidence_ref": pr.get("evidence_ref", ""),
                "payload": pr,
            })
            continue
        prior = (read_scenario(proj, pr.get("scenario_id"))
                 if pr["op"] == "update_scenario" else None)
        if st == "pending":
            if "pending" in want:
                prs.append(_pr_item(pr, name_map, existing_ids=existing_ids,
                                    prior=prior))
            continue
        # approved / rejected → 历史记录（审批人、审批时间、驳回理由）
        if st in want:
            hist.append(_pr_item(pr, name_map, {
                "decided_at": pr.get("approved_at") or pr.get("rejected_at") or "",
                "decided_by": pr.get("approved_by") or pr.get("rejected_by") or "",
                "reject_reason": pr.get("reject_reason", ""),
            }, existing_ids=existing_ids, prior=prior))
    autos.sort(key=lambda x: (x.get("created_at") or "", x.get("pr_id") or ""),
               reverse=True)
    hist.sort(key=lambda x: (x.get("decided_at") or "", x.get("pr_id") or ""),
              reverse=True)
    # 聚合 facet：全部自动生效提案出现过的操作类型（不受 op/q 筛选影响）
    auto_ops = sorted({x.get("op") for x in autos if x.get("op")})
    op = (getattr(args, "op", "") or "").strip()
    kw_low = (getattr(args, "q", "") or "").strip().lower()

    def _hit(x):
        if op and x.get("op") != op:
            return False
        if not kw_low:
            return True
        fields = ("pr_id", "scenario_id", "op", "reason", "client_ref",
                  "ledger_event", "actor_id", "actor_name", "target_scenario_id",
                  "failure_mode", "new_status")
        return any(kw_low in str(x.get(k, "") or "").lower() for k in fields)

    if op or kw_low:
        prs = [x for x in prs if _hit(x)]
        autos = [x for x in autos if _hit(x)]
        hist = [x for x in hist if _hit(x)]
    lim, off = parse_pagination(getattr(args, "limit", None), getattr(args, "offset", 0))
    prs_sel, pending_total, _, _, _, pending_truncated = window(prs, lim, off)
    auto_sel, auto_total, _, _, _, auto_truncated = window(autos, lim, off)
    hist_sel, history_total, _, _, _, history_truncated = window(hist, lim, off)
    counts["total"] = sum(counts.values())
    print(json.dumps({"project": proj.name, "status": status or "pending",
                      "count": pending_total, "pending": prs_sel,
                      "pending_total": pending_total,
                      "pending_truncated": pending_truncated,
                      "auto_count": auto_total, "auto": auto_sel,
                      "auto_total": auto_total,
                      "auto_truncated": auto_truncated,
                      "auto_ops": auto_ops,
                      "history_count": history_total, "history": hist_sel,
                      "history_total": history_total,
                      "history_truncated": history_truncated,
                      "limit": lim, "offset": off,
                      "counts": counts},
                     ensure_ascii=False, indent=2))


def cmd_list(proj, args):
    """按状态列场景（编号并置画像名与任务轴名），支持 status/persona/q 过滤与 limit/offset 分页。"""
    name_map = anchor_to_name_map(proj)
    axis_name = {t["id"]: t.get("name", "") for t in load_json(proj.grid).get("task_axis", [])}
    status = (getattr(args, "status", "") or "").strip()
    persona = (getattr(args, "persona", "") or "").strip()
    kw_low = (getattr(args, "q", "") or "").strip().lower()
    items = []
    for sid in list_scenario_ids(proj):
        sc = read_scenario(proj, sid)
        if status and sc.get("status") != status:
            continue
        if persona and sc.get("persona_anchor") != persona:
            continue
        tid = _task_axis_of(sc)
        item = {"id": sid, "status": sc.get("status"),
                "persona_anchor": sc.get("persona_anchor"),
                "persona_name": name_map.get(sc.get("persona_anchor", ""), ""),
                "task_axis": tid,
                "task_axis_name": axis_name.get(tid, ""),
                "task": (sc.get("task") or "")[:80],
                "expected_outcome": (sc.get("expected_outcome") or "")[:120],
                "failure_modes": sc.get("failure_modes", []),
                "acceptance_ref": sc.get("acceptance_ref")}
        if kw_low:
            hay = [item["id"], item["status"], item["persona_anchor"],
                   item["persona_name"], item["task_axis"], item["task_axis_name"],
                   item["task"], item["expected_outcome"], item["acceptance_ref"],
                   *item["failure_modes"]]
            if not any(kw_low in str(v or "").lower() for v in hay):
                continue
        items.append(item)
    lim, off = parse_pagination(getattr(args, "limit", None), getattr(args, "offset", 0))
    sel, total, count, off, lim, truncated = window(items, lim, off)
    print(json.dumps({"project": proj.name, "count": count, "total": total,
                      "offset": off, "limit": lim, "truncated": truncated,
                      "scenarios": sel}, ensure_ascii=False, indent=2))


# ---------------------------------------------------------------- 读能力（三端共用）

def cmd_personas(proj, _args):
    """画像清单：编号/名称/锚点/负面属性（场景派生要画像定义，不必手翻文件）。"""
    items = load_personas(proj)
    print(json.dumps({"project": proj.name, "count": len(items), "personas": items},
                     ensure_ascii=False, indent=2))


def cmd_grid(proj, _args):
    """网格原文：画像轴/任务轴/格子（空格子是派生任务清单）。"""
    grid = load_json(proj.grid)
    print(json.dumps({"project": proj.name, **grid}, ensure_ascii=False, indent=2))


def _ledger_hit(e, op, kw_low):
    if op and e.get("op") != op:
        return False
    if not kw_low:
        return True
    fields = ("scenario_id", "reason", "op", "event_id", "pr_id", "actor_name",
              "actor_id", "run_id", "demand_id", "suite_id", "target_scenario_id")
    return any(kw_low in str(e.get(k, "") or "").lower() for k in fields)


def cmd_ledger(proj, args):
    """台账窗口：默认最近 200 条（时间升序），limit/offset 按“从最新往回”翻页。
    支持 op/q 筛选下推（筛选先于分页），ops 为全库操作类型 facet；
    event 事件号定位：忽略 op/q/offset，自动换算包含目标事件的那一页。"""
    entries = load_ledger(proj)
    tail = entries[::-1]                      # 最新在前
    lim, off = parse_pagination(getattr(args, "limit", None),
                                getattr(args, "offset", 0), default_limit=PAGE_LIMIT_DEFAULT)
    op = (getattr(args, "op", "") or "").strip()
    kw_low = (getattr(args, "q", "") or "").strip().lower()
    event = (getattr(args, "event", "") or "").strip()
    ops = sorted({e.get("op") for e in entries if e.get("op")})
    if event:
        pos = next((i for i, e in enumerate(tail) if e.get("event_id") == event), None)
        if pos is None:
            die(f"台账事件 {event} 不存在", "NOT_FOUND", {"event": event})
        off = (pos // lim) * lim
        filtered = tail
    else:
        filtered = [e for e in tail if _ledger_hit(e, op, kw_low)]
    sel, total, count, off, lim_used, truncated = window(filtered, lim, off)
    sel = sel[::-1]                           # 还原时间升序
    print(json.dumps({"project": proj.name, "total": total, "count": count,
                      "offset": off, "limit": lim_used, "truncated": truncated,
                      "ops": ops, "entries": sel}, ensure_ascii=False, indent=2))


def cmd_suites(proj, args):
    """场景集列表：按 suite_id 倒序分页，支持 status 过滤（built/consumed/closed）。"""
    status = (getattr(args, "status", "") or "").strip()
    allowed = list(C.ENUMS["suite_status"])
    if status and status not in allowed:
        die(f"未知 status：{status}", "VALIDATION", {"allowed": allowed})
    lim, off = parse_pagination(getattr(args, "limit", None), getattr(args, "offset", 0))
    suites = []
    for p in sorted(proj.suites.glob("SUITE-*.json")):
        s = load_json(p)
        if status and s.get("status") != status:
            continue
        suites.append({"suite_id": s["suite_id"], "status": s.get("status"),
                       "members": len(s.get("members", []))})
    suites.sort(key=lambda x: x.get("suite_id") or "", reverse=True)
    sel, total, count, off, lim, truncated = window(suites, lim, off)
    print(json.dumps({"project": proj.name, "total": total, "count": count,
                      "offset": off, "limit": lim, "truncated": truncated,
                      "suites": sel}, ensure_ascii=False, indent=2))


def cmd_suite_detail(proj, args):
    if not args.suite:
        die("suite-detail 需要 --suite", "MISSING_FIELD", {"missing": ["suite"]})
    p = proj.suites / f"{args.suite}.json"
    if not p.exists():
        die(f"场景集 {args.suite} 不存在", "NOT_FOUND")
    print(json.dumps(load_json(p), ensure_ascii=False, indent=2))


def cmd_scenario_detail(proj, args):
    """场景详情：卡片 + 画像定义 + 判据维度全文 + 台账历史 + 所属场景集。"""
    sid = args.scenario
    if not sid:
        die("scenario-detail 需要 --scenario", "MISSING_FIELD", {"missing": ["scenario"]})
    sc = read_scenario(proj, sid)
    if sc is None:
        die(f"场景 {sid} 不存在", "NOT_FOUND")
    name_map = anchor_to_name_map(proj)
    persona = None
    pm = proj.personas / f"{sc.get('persona_anchor', '')}.md"
    if pm.exists():
        persona = {"file": pm.read_text(encoding="utf-8"),
                   "id": sc.get("persona_anchor"),
                   "name": name_map.get(sc.get("persona_anchor", ""), "")}
    rubric = None
    ref = sc.get("acceptance_ref", "")
    if "#" in ref:
        ver, dim = ref.split("#", 1)
        r = load_rubric(proj, ver)
        if r:
            rubric = {"version": ver, "dimension": r.get("dimensions", {}).get(dim, {}),
                      "dimension_id": dim}
    history = [e for e in load_ledger(proj) if e.get("scenario_id") == sid]
    in_suites = []
    for p in sorted(proj.suites.glob("SUITE-*.json")):
        s = load_json(p)
        members = [m.get("scenario_id") for m in s.get("members", [])]
        if sid in members:
            in_suites.append({"suite_id": s["suite_id"], "status": s.get("status"),
                              "reason": next((m.get("selection_reason") for m in s["members"]
                                              if m.get("scenario_id") == sid), "")})
    print(json.dumps({"scenario": sc, "persona": persona, "rubric": rubric,
                      "history": history[::-1], "suites": in_suites},
                     ensure_ascii=False, indent=2))


# ---------------------------------------------------------------- build-suite

CUSTOM_SUITE_CONFIRM_WINDOW = 30 * 60   # 人工特卷同成员确认滑窗（秒）


def suite_fingerprint(rules_version, member_ids, build_mode):
    """等价卷指纹：rules_version + 升序成员集合 + 组卷模式（rule|custom）。"""
    ids = sorted({str(x) for x in member_ids if x})
    rv = "" if rules_version is None else str(rules_version)
    mode = build_mode or "rule"
    return f"{mode}-{rv}:[{','.join(ids)}]:{mode}"


def suite_build_mode(suite):
    """旧规则卷没有 build_mode 字段，缺省按 rule 处理。"""
    return suite.get("build_mode") or "rule"


def suite_record_fingerprint(suite):
    return suite_fingerprint(
        suite.get("rules_version"),
        [m.get("scenario_id") for m in suite.get("members", [])],
        suite_build_mode(suite))


def _suite_built_ts(path, suite):
    raw = suite.get("built_at")
    if raw:
        try:
            dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.astimezone()
            return dt.timestamp()
        except (ValueError, TypeError, OSError):
            pass
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def recent_failures(proj, rounds=2, levels=None):
    """近 rounds 轮评估中产生指定等级失败的 scenario_id 集合（从台账读）。
    levels 默认 (F1, F2)，可由 suite-rules 的 failure_priority_levels 配置（如含 F3）。"""
    if levels is None:
        levels = ("F1", "F2")
    fails = set()
    reports = [e for e in load_ledger(proj) if e.get("op") == "report"]
    recent = reports[-rounds:] if rounds > 0 else []
    for e in recent:
        if e.get("failure_level") in levels:
            sid = e.get("scenario_id")
            if sid:
                fails.add(sid)
    return fails


def cmd_build_suite(proj, args):
    rules = load_json(proj.rules)
    # 幂等：同一 client_ref 重试直接回既有场景集
    cref = getattr(args, "client_ref", "") or ""
    if cref:
        for p in sorted(proj.suites.glob("SUITE-*.json")):
            s = load_json(p)
            if s.get("client_ref") == cref:
                print(json.dumps({"ok": True, "duplicate": True, "suite_id": s["suite_id"],
                                  "status": s.get("status"),
                                  "members": len(s.get("members", [])),
                                  "client_ref": cref}, ensure_ascii=False))
                return
    grid = load_json(proj.grid)
    personas = grid["persona_axis"]
    tasks = grid["task_axis"]
    ratio = rules.get("task_axis_ratio", {})
    cap = rules.get("max_suite_size", 12)
    persona_min = rules.get("persona_min_per_persona", 2)

    pool = []
    for sid in list_scenario_ids(proj):
        sc = read_scenario(proj, sid)
        if sc.get("status") == "active":
            pool.append(sc)

    pri_levels = tuple(rules.get("failure_priority_levels", ("F1", "F2")))
    fails = recent_failures(proj, rules.get("failure_priority_rounds", 2), pri_levels)
    selected, reasons = [], {}
    name_map = anchor_to_name_map(proj)

    def add(sc, reason, force=False):
        """选入场景；force=True 时可突破 cap（画像覆盖保底优先于规模上限）。"""
        sid = sc["id"]
        if sid in reasons:
            return
        if not force and len(selected) >= cap:
            return
        selected.append(sc)
        reasons[sid] = reason

    # 1) 失败优先：近 K 轮 F1/F2 的 active 场景必入
    for sc in pool:
        if sc["id"] in fails:
            add(sc, f"failure_priority:{pri_levels}", force=True)

    # 2) 画像覆盖：每画像至少 persona_min 条（保底优先，先于cap截断）
    for persona in personas:
        have = [sc for sc in selected
                if name_map.get(sc["persona_anchor"], sc["persona_anchor"]) == persona]
        need = persona_min - len(have)
        if need <= 0:
            continue
        weights = {t["id"]: ratio.get(t["id"], 1) for t in tasks}
        total_w = sum(weights.values()) or 1
        # 名额按任务轴权重分配（round，总名额固定为 need；不做每轴最少 1 的放大）
        quota = {tid: round(need * w / total_w) for tid, w in weights.items()}
        # round 误差回填：确保各轴名额之和等于 need
        diff = need - sum(quota.values())
        if diff != 0:
            for tid in sorted(quota, key=lambda x: -weights[x]):
                if diff == 0:
                    break
                quota[tid] += 1 if diff > 0 else -1
                diff += -1 if diff > 0 else 1
        for t in tasks:
            tid = t["id"]
            if quota[tid] <= 0:
                continue
            cands = [sc for sc in pool
                     if name_map.get(sc["persona_anchor"], sc["persona_anchor"]) == persona
                     and sc["id"] not in reasons
                     and _task_axis_of(sc) == tid]
            for sc in cands[:quota[tid]]:
                add(sc, f"persona_coverage:{persona}", force=True)
    # 2b) 画像覆盖仍不满足（候选池不足或 cap 已满）时，宁可缩小规模也要保底
    unmet = []
    for persona in personas:
        have = sum(1 for sc in selected
                   if name_map.get(sc["persona_anchor"], sc["persona_anchor"]) == persona)
        if have < persona_min:
            unmet.append(persona)

    # 3) 空格提示
    empty_cells = [k for k, v in grid.get("cells", {}).items() if not v]

    # 4) 任务轴配比补位至 cap
    total_ratio = sum(ratio.values()) or 1
    target = {tid: round(cap * ratio.get(tid, 1) / total_ratio) for tid in ratio}
    counts = {tid: 0 for tid in ratio}
    for sc in selected:
        tid = _task_axis_of(sc)
        if tid in counts:
            counts[tid] += 1
    for tid, want in target.items():
        while counts[tid] < want and len(selected) < cap:
            cands = [sc for sc in pool if _task_axis_of(sc) == tid and sc["id"] not in reasons]
            if not cands:
                break
            sc = cands[0]
            add(sc, f"axis_quota:{tid}")
            counts[tid] += 1

    members = [{"scenario_id": sc["id"],
                "rubric_ref": sc.get("acceptance_ref"),
                "selection_reason": reasons[sc["id"]]} for sc in selected]

    if not members:
        die("活库没有 active 场景，无可组之卷（先提场景并批准入库）", "CONFLICT")

    # 等价卷防重（策略 A）：存在未关闭的等价卷拒绝新建；已关闭等价卷允许跨轮复测
    fp = suite_fingerprint(rules.get("version"),
                           [m["scenario_id"] for m in members], "rule")
    open_match = None
    for p in sorted(proj.suites.glob("SUITE-*.json")):
        s = load_json(p)
        if suite_record_fingerprint(s) == fp and s.get("status") != "closed":
            open_match = s
    if open_match:
        die("存在未关闭的等价场景集", "CONFLICT", {
            "existing_suite_id": open_match["suite_id"],
            "existing_status": open_match.get("status"),
            "fingerprint": fp,
        })

    date = datetime.now().strftime("%Y%m%d")
    existing = [p.name for p in proj.suites.glob(f"SUITE-{date}-*.json")]
    suite_id = f"SUITE-{date}-{len(existing) + 1:02d}"

    suite = {
        "suite_id": suite_id,
        "built_at": now_iso(),
        "rules_version": rules.get("version"),
        "members": members,
        "status": "built",
        "iteration_ref": args.iteration_ref or "",
        "empty_cells_hint": empty_cells[:10],
        "build_mode": "rule",
        "fingerprint": fp,
    }
    if cref:
        suite["client_ref"] = cref
    dump_json(proj.suites / f"{suite_id}.json", suite)
    last_ev = None
    for sc in selected:
        last_ev = append_ledger(proj, {"ts": now_iso(), "op": "suite_built",
                                       "scenario_id": sc["id"],
                                       "reason": reasons[sc["id"]],
                                       "evidence_ref": suite_id, "suite_id": suite_id})
    print(json.dumps({"ok": True, "project": proj.name, "suite_id": suite_id,
                      "members": len(members), "cap": cap,
                      "over_cap": len(selected) > cap,
                      "persona_unmet": unmet,
                      "duplicate": False,
                      "ledger_event": last_ev["event_id"] if last_ev else "",
                      "empty_cells": len(empty_cells),
                      "build_mode": "rule", "fingerprint": fp},
                     ensure_ascii=False))


# ---------------------------------------------------------------- derive

def cmd_derive(proj, args):
    """派生需求卡（一卷一卡）：卡 = 迭代任务包，内嵌全部成员场景的任务快照。"""
    suite_path = proj.suites / f"{args.suite}.json"
    if not suite_path.exists():
        die(f"场景集 {args.suite} 不存在", "NOT_FOUND")
    suite = load_json(suite_path)
    if suite.get("status") not in ("built", "consumed"):
        die(f"场景集 {args.suite} 状态为 {suite.get('status')}，不可派生", "CONFLICT")
    demand_id = f"DM-{suite['suite_id']}"
    card_path = proj.tasks / f"{demand_id}.json"
    # 幂等：已派生的场景集不重复建卡，返回既有卡
    if suite.get("status") == "consumed" and card_path.exists():
        card = load_json(card_path)
        print(json.dumps({"ok": True, "duplicate": True, "suite_id": suite["suite_id"],
                          "demands": [demand_id],
                          "scenarios": len(card.get("scenarios", [])),
                          "note": "该场景集已派生（一卷一卡），返回既有需求卡"},
                         ensure_ascii=False, indent=2))
        return
    proj.tasks.mkdir(parents=True, exist_ok=True)
    scenarios = []
    for m in suite.get("members", []):
        sid = m["scenario_id"]
        sc = read_scenario(proj, sid)
        if sc is None:
            print(f"[警告] 成员 {sid} 已不在活库，跳过", file=sys.stderr)
            continue
        scenarios.append({
            "scenario_id": sid,
            "persona_anchor": sc.get("persona_anchor"),
            "task": sc.get("task"),
            "constraints": sc.get("failure_modes", []),
            "expected_outcome": sc.get("expected_outcome"),
            "acceptance_ref": sc.get("acceptance_ref"),
        })
    if not scenarios:
        die("场景集无可用成员（全部场景已不在活库），不派生", "CONFLICT")
    card = {
        "demand_id": demand_id,
        "suite_id": suite["suite_id"],
        "scenarios": scenarios,
        "derived_at": now_iso(),
        "status": "derived",
    }
    dump_json(card_path, card)
    suite["status"] = "consumed"
    dump_json(suite_path, suite)
    ev = append_ledger(proj, {"ts": now_iso(), "op": "derived_demand", "scenario_id": "",
                              "reason": f"derive {suite['suite_id']} (1 card, {len(scenarios)} scenarios)",
                              "evidence_ref": demand_id})
    print(json.dumps({"ok": True, "project": proj.name, "suite_id": suite["suite_id"],
                      "demands": [demand_id], "scenarios": len(scenarios), "duplicate": False,
                      "ledger_event": ev["event_id"]}, ensure_ascii=False, indent=2))


# ---------------------------------------------------------------- custom-suite

def cmd_custom_suite(proj, args):
    """人工特卷：不经组卷规则，由人自选场景清单成卷。与规则组卷并存——
    派生/评估/关轮全链路复用；场景须存在且非淘汰，非活跃入选会标注。"""
    sids = args.scenario or []
    if not sids:
        die("custom-suite 需要 --scenario SC-xxx（可多次）", "MISSING_FIELD",
            {"missing": ["scenario"]})
    # 幂等
    cref = getattr(args, "client_ref", "") or ""
    if cref:
        for p in sorted(proj.suites.glob("SUITE-*.json")):
            s = load_json(p)
            if s.get("client_ref") == cref:
                print(json.dumps({"ok": True, "duplicate": True, "suite_id": s["suite_id"],
                                  "members": len(s.get("members", []))}, ensure_ascii=False))
                return
    seen = set()
    members, non_active = [], []
    for sid in sids:
        if sid in seen:
            continue
        seen.add(sid)
        sc = read_scenario(proj, sid)
        if sc is None:
            die(f"场景 {sid} 不存在", "NOT_FOUND", {"scenario": sid})
        if sc.get("status") == "deprecated":
            die(f"场景 {sid} 已淘汰，不可入选（如需保留考查请先恢复 active）", "CONFLICT",
                {"scenario": sid})
        if sc.get("status") != "active":
            non_active.append(f"{sid}({sc.get('status')})")
        reason = "manual:人工自选" if sc.get("status") == "active" \
            else f"manual:人工自选（状态 {sc.get('status')}）"
        members.append({"scenario_id": sid,
                        "rubric_ref": sc.get("acceptance_ref"),
                        "selection_reason": reason})
    if not members:
        die("自选清单为空", "VALIDATION")
    rules = load_json(proj.rules)
    fp = suite_fingerprint(rules.get("version"),
                           [m["scenario_id"] for m in members], "custom")
    # 策略 C：30 分钟滑窗内同成员特卷给出确认提示；confirm=true 或带 client_ref 视为二次确认
    confirm = bool(getattr(args, "confirm", False))
    if not confirm and not cref:
        now_ts = datetime.now(timezone.utc).timestamp()
        recent = []
        for p in sorted(proj.suites.glob("SUITE-*.json")):
            s = load_json(p)
            if suite_record_fingerprint(s) != fp:
                continue
            ts = _suite_built_ts(p, s)
            if ts is not None and 0 <= now_ts - ts <= CUSTOM_SUITE_CONFIRM_WINDOW:
                recent.append((ts, s))
        if recent:
            existing = max(recent, key=lambda x: (x[0], x[1].get("suite_id", "")))[1]
            die(f"30 分钟内已组过相同成员的特卷 {existing['suite_id']}，确认继续？",
                "CONFLICT", {
                    "existing_suite_id": existing["suite_id"],
                    "existing_status": existing.get("status"),
                    "fingerprint": fp,
                    "confirm_required": True,
                    "window_minutes": 30,
                })
    date = datetime.now().strftime("%Y%m%d")
    existing = [p.name for p in proj.suites.glob(f"SUITE-{date}-*.json")]
    suite_id = f"SUITE-{date}-{len(existing) + 1:02d}"
    suite = {
        "suite_id": suite_id,
        "built_at": now_iso(),
        "rules_version": rules.get("version"),
        "members": members,
        "status": "built",
        "iteration_ref": args.iteration_ref or "",
        "build_mode": "custom",
        "custom_note": args.note or "",
        "fingerprint": fp,
    }
    if cref:
        suite["client_ref"] = cref
    dump_json(proj.suites / f"{suite_id}.json", suite)
    last_ev = None
    for m in members:
        last_ev = append_ledger(proj, {"ts": now_iso(), "op": "suite_built",
                                       "scenario_id": m["scenario_id"],
                                       "reason": "manual_suite:人工自选特卷",
                                       "evidence_ref": suite_id, "suite_id": suite_id})
    print(json.dumps({"ok": True, "project": proj.name, "suite_id": suite_id,
                      "members": len(members), "build_mode": "custom",
                      "non_active": non_active,
                      "ledger_event": last_ev["event_id"] if last_ev else "",
                      "fingerprint": fp},
                     ensure_ascii=False))


# ---------------------------------------------------------------- close-suite

def cmd_close_suite(proj, args):
    """关轮：suite 状态置 closed，回写各成员评估结论摘要到 suite 文件，记台账。"""
    suite_path = proj.suites / f"{args.suite}.json"
    if not suite_path.exists():
        die(f"场景集 {args.suite} 不存在", "NOT_FOUND")
    suite = load_json(suite_path)
    if suite.get("status") not in ("built", "consumed"):
        die(f"场景集 {args.suite} 状态为 {suite.get('status')}，仅 built/consumed 状态可关轮", "CONFLICT")
    suite["status"] = "closed"
    suite["closed_at"] = now_iso()
    if args.note:
        suite["close_note"] = args.note
    # 回写各成员本轮评估结论：优先本卷卷级报告（scenario_evals 逐场景，归属精确），
    # 无报告时回落台账最近一条（遗留数据兼容）
    suite_rpt = None
    rpt_path = proj.reports / f"RPT-DM-{suite['suite_id']}.json"
    if rpt_path.exists():
        suite_rpt = {e.get("scenario_id"): e
                     for e in (load_json(rpt_path).get("scenario_evals") or [])}
    reports = {e.get("scenario_id"): e for e in load_ledger(proj)
               if e.get("op") == "report"}
    for m in suite.get("members", []):
        sid = m["scenario_id"]
        se = (suite_rpt or {}).get(sid)
        if se:
            m["last_eval"] = {
                "total": se.get("total"),
                "failure_levels": se.get("failure_levels", []),
                "report_ref": f"RPT-DM-{suite['suite_id']}",
            }
        else:
            e = reports.get(sid)
            if e:
                ev = e.get("evidence_ref", {})
                m["last_eval"] = {
                    "total": ev.get("total"),
                    "failure_levels": ev.get("failure_levels", []),
                }
    dump_json(suite_path, suite)
    ev = append_ledger(proj, {"ts": now_iso(), "op": "updated", "scenario_id": "",
                              "reason": f"close suite {args.suite}",
                              "evidence_ref": args.suite})
    passed = sum(1 for m in suite.get("members", [])
                 if (m.get("last_eval", {}).get("total") or 0) >= 4.0)
    print(json.dumps({"ok": True, "project": proj.name, "suite_id": args.suite,
                      "status": "closed", "members": len(suite.get("members", [])),
                      "passed": passed, "ledger_event": ev["event_id"]}, ensure_ascii=False))


# ---------------------------------------------------------------- report

def _parse_evidence(raw):
    """解析并校验评估证据 JSON。"""
    try:
        evidence = json.loads(raw)
    except json.JSONDecodeError as e:
        die(f"--evidence 必须是合法 JSON：{e}", "VALIDATION")
    levels = evidence.get("failure_levels", [])
    if not isinstance(levels, list) or not all(isinstance(x, str) for x in levels):
        die("evidence.failure_levels 必须是字符串数组，如 [\"F1\"]", "VALIDATION")
    return evidence


def _check_rubric_ref(proj, sid):
    """判据可判定校验（缺口 3 配套）：acceptance_ref 指向的 rubric 必须在仓库里。"""
    ref = (read_scenario(proj, sid) or {}).get("acceptance_ref", "")
    if "#" in ref:
        ver, dim = ref.split("#", 1)
        if not rubric_exists(proj, ver):
            die(f"判据集 {ver} 不在仓库（先 init-rubric），评估无据可依", "NOT_FOUND")
        else:
            r = load_rubric(proj, ver)
            if dim not in (r or {}).get("dimensions", {}):
                die(f"判据引用 {ref} 的维度 {dim} 不存在（rubric 里没有 {dim}）", "VALIDATION")


def _autopr_failure_mode(proj, sid, evidence):
    """F1/F2 且带 new_failure_mode：自动产 append_failure_mode 提案（低影响）。"""
    levels = evidence.get("failure_levels", [])
    if not (levels and levels[0] in ("F1", "F2")):
        return False
    fm = evidence.get("new_failure_mode")
    rules = load_json(proj.rules)
    if not (fm and "append_failure_mode" in rules.get("auto_approve_low_impact", [])):
        return False
    payload = json.dumps({"op": "append_failure_mode", "scenario_id": sid,
                          "failure_mode": fm,
                          "evidence_ref": evidence.get("evidence_ref", "report"),
                          "proposed_by": "evaluator"}, ensure_ascii=False)
    import io
    import contextlib
    with contextlib.redirect_stdout(io.StringIO()):
        cmd_propose(proj, argparse.Namespace(json=payload))
    return True


def cmd_report(proj, args):
    """评估回写（一卷一卡模型）：--demand 按需求卡归档卷级报告（reports/RPT-DM-卷号.json），
    evidence.scenario_evals 逐场景评分（与卡内场景清单全量对齐），逐场景记台账（失败优先组卷依赖）、
    逐场景失败回流，并自动流转 delivered→evaluated；--scenario 为遗留路径（仅挂台账）。"""
    if args.demand:
        path = proj.tasks / f"{args.demand}.json"
        if not path.exists():
            die(f"需求卡 {args.demand} 不存在", "NOT_FOUND")
        card = load_json(path)
        cur = card.get("status", "derived")
        if cur in ("derived", "claimed"):
            die(f"需求卡 {args.demand} 状态为 {cur}（未交付），评估须在交付后进行", "CONFLICT",
                {"demand": args.demand, "status": cur})
        evidence = _parse_evidence(args.evidence)
        evals = evidence.get("scenario_evals")
        if not isinstance(evals, list) or not evals:
            die("evidence.scenario_evals 必须是非空数组，每场景一项："
                "{scenario_id, scores, total, failure_levels, summary, new_failure_mode?}", "VALIDATION")
        card_sids = [s["scenario_id"] for s in card.get("scenarios", [])]
        eval_sids = [e.get("scenario_id", "") for e in evals]
        if len(set(eval_sids)) != len(eval_sids):
            die("scenario_evals 存在重复场景", "VALIDATION")
        if set(eval_sids) != set(card_sids):
            die(f"评分场景集与卡内清单不一致（卡内 {len(card_sids)} 个，收到 {len(set(eval_sids))} 个）——"
                "需对卡内全部场景逐一评分", "VALIDATION",
                {"missing": sorted(set(card_sids) - set(eval_sids)),
                 "unexpected": sorted(set(eval_sids) - set(card_sids))})
        # 逐场景校验：判据可判定 + 失败分级结构
        for e in evals:
            sid = e.get("scenario_id", "")
            if read_scenario(proj, sid) is None:
                die(f"场景 {sid} 不存在", "NOT_FOUND")
            _check_rubric_ref(proj, sid)
            lv = e.get("failure_levels", [])
            if not isinstance(lv, list) or not all(isinstance(x, str) for x in lv):
                die(f"场景 {sid} 的 failure_levels 必须是字符串数组", "VALIDATION")
        # 报告归档：同卡重评覆盖，保留最近一次
        proj.reports.mkdir(parents=True, exist_ok=True)
        report_id = f"RPT-{args.demand}"
        actor = args.actor or "evaluator"
        totals = [e.get("total") for e in evals if isinstance(e.get("total"), (int, float))]
        avg_total = round(sum(totals) / len(totals), 2) if totals else None
        failed = [e.get("scenario_id") for e in evals if e.get("failure_levels")]
        report = {
            "report_id": report_id, "demand_id": args.demand,
            "suite_id": card.get("suite_id"), "actor": actor,
            "evaluated_at": now_iso(),
            "scenario_evals": [
                {k: e.get(k) for k in ("scenario_id", "scores", "total",
                                        "failure_levels", "summary")}
                for e in evals],
            "avg_total": avg_total, "failed_scenarios": failed,
            "summary": evidence.get("summary", ""),
        }
        dump_json(proj.reports / f"{report_id}.json", apply_actor(report))
        # 报告即流转：delivered → evaluated（重评仅覆盖报告）
        if cur == "delivered":
            card["status"] = "evaluated"
            card.setdefault("history", []).append(
                {"ts": now_iso(), "from": "delivered", "to": "evaluated",
                 "actor": actor, "via": "report",
                 **{k: v for k, v in (actor_context() or {}).items()
                    if k in ("actor_id", "actor_name", "run_id")}})
            dump_json(path, card)
        # 台账逐场景（recent_failures / 失败优先组卷按 scenario_id + failure_level 读台账）
        for e in evals:
            lv = e.get("failure_levels", [])
            append_ledger(proj, {
                "ts": now_iso(), "op": "report", "scenario_id": e.get("scenario_id", ""),
                "reason": e.get("summary", ""), "evidence_ref": e,
                "failure_level": lv[0] if lv else "",
                "demand_id": args.demand, "report_ref": report_id})
        # 逐场景失败回流（F1/F2 + new_failure_mode）
        pr_for = [e["scenario_id"] for e in evals
                  if _autopr_failure_mode(proj, e["scenario_id"], e)]
        print(json.dumps({"ok": True, "demand": args.demand,
                          "report_id": report_id, "demand_status": "evaluated",
                          "evaluated": len(evals), "avg_total": avg_total,
                          "failed_scenarios": failed, "prd_for": pr_for,
                          "ledgered": True}, ensure_ascii=False))
        return
    # ---- 遗留路径：--scenario 仅挂台账（历史数据兼容） ----
    if not args.scenario:
        die("report 需要 --demand（推荐：按需求卡归档并自动结单）或 --scenario（遗留：仅挂台账）",
            "MISSING_FIELD", {"missing": ["demand 或 scenario"]})
    sid = args.scenario
    sc = read_scenario(proj, sid)
    if sc is None:
        die(f"场景 {sid} 不存在", "NOT_FOUND")
    evidence = _parse_evidence(args.evidence)
    _check_rubric_ref(proj, sid)
    levels = evidence.get("failure_levels", [])
    ev = append_ledger(proj, {
        "ts": now_iso(), "op": "report", "scenario_id": sid,
        "reason": evidence.get("summary", ""), "evidence_ref": evidence,
        "failure_level": levels[0] if levels else "",
    })
    out = {"ok": True, "scenario_id": sid, "ledgered": True, "legacy_mode": True,
           "ledger_event": ev["event_id"]}
    if _autopr_failure_mode(proj, sid, evidence):
        out["pr_created"] = True
    print(json.dumps(out, ensure_ascii=False))


# ---------------------------------------------------------------- 落库与审批

def apply_proposal(proj, pr, approval="human"):
    """把一条提案提交入活库并记台账，返回台账事件。

    人工批准（approve）与自动生效（auto:rule / auto:policy-vN）共用此函数，
    校验与写入路径不分叉：自动生效不等于免校验，只是换了个拍板人。
    本函数只改活库与台账，不改提案文件状态（由调用方决定）。
    """
    op = pr["op"]
    ev = None
    if op == "new_scenario":
        sc = pr["scenario"]
        sid = sc["id"]
        if read_scenario(proj, sid) is not None:
            die(f"场景 {sid} 已存在，拒绝重复批准", "CONFLICT")
        # 生命周期：candidate →（判据齐全 + 人批准）→ active；批准动作即升格闸门
        if sc.get("status") == "candidate":
            sc["status"] = "active"
        dump_json(proj.scenarios / f"{sid}.json", sc)
        # 更新网格：挂到对应格子（键 = 画像显示名|任务轴id）
        grid = load_json(proj.grid)
        name_map = anchor_to_name_map(proj)
        pname = name_map.get(sc["persona_anchor"], sc["persona_anchor"])
        tid = _task_axis_of(sc)
        cell_key = f"{pname}|{tid}" if tid else pname
        grid.setdefault("cells", {}).setdefault(cell_key, [])
        if sid not in grid["cells"][cell_key]:
            grid["cells"][cell_key].append(sid)
        dump_json(proj.grid, grid)
        ev = append_ledger(proj, {"ts": now_iso(), "op": "created", "scenario_id": sid,
                             "reason": pr.get("reason", ""), "evidence_ref": pr["pr_id"],
                             "pr_id": pr["pr_id"], "approval": approval})
    elif op == "append_failure_mode":
        sid = pr["scenario_id"]
        sc = read_scenario(proj, sid)
        if sc is None:
            die(f"场景 {sid} 不存在", "NOT_FOUND")
        if pr["failure_mode"] not in sc.get("failure_modes", []):
            sc.setdefault("failure_modes", []).append(pr["failure_mode"])
            dump_json(proj.scenarios / f"{sid}.json", sc)
        ev = append_ledger(proj, {"ts": now_iso(), "op": "updated", "scenario_id": sid,
                                 "reason": "append_failure_mode",
                             "evidence_ref": pr.get("evidence_ref", ""),
                             "pr_id": pr["pr_id"], "approval": approval})
    elif op == "update_scenario":
        sid = pr["scenario_id"]
        changes = pr.get("changes", {})
        sc = read_scenario(proj, sid)
        if sc is None:
            die(f"场景 {sid} 不存在", "NOT_FOUND")
        # 网格重挂：画像/任务轴变更时从旧格移除、挂到新格
        grid = load_json(proj.grid)
        name_map = anchor_to_name_map(proj)
        old_key_p = name_map.get(sc.get("persona_anchor", ""), sc.get("persona_anchor", ""))
        old_key_t = _task_axis_of(sc)
        old_cell = f"{old_key_p}|{old_key_t}" if old_key_t else old_key_p
        for k, v in changes.items():
            sc[k] = v
        new_key_p = name_map.get(sc.get("persona_anchor", ""), sc.get("persona_anchor", ""))
        new_key_t = _task_axis_of(sc)
        new_cell = f"{new_key_p}|{new_key_t}" if new_key_t else new_key_p
        cells = grid.setdefault("cells", {})
        if old_cell != new_cell:
            cells.setdefault(old_cell, [])
            if sid in cells[old_cell]:
                cells[old_cell].remove(sid)
            cells.setdefault(new_cell, [])
            if sid not in cells[new_cell]:
                cells[new_cell].append(sid)
        dump_json(proj.grid, grid)
        dump_json(proj.scenarios / f"{sid}.json", sc)
        ev = append_ledger(proj, {"ts": now_iso(), "op": "updated", "scenario_id": sid,
                                 "reason": f"update_scenario: {sorted(changes)}",
                             "evidence_ref": changes, "pr_id": pr["pr_id"],
                             "approval": approval})
    elif op == "delete_scenario":
        sid = pr["scenario_id"]
        sc = read_scenario(proj, sid)
        if sc is None:
            die(f"场景 {sid} 不存在", "NOT_FOUND")
        # 已消费/未关闭的场景集若引用此场景，拒绝物理删除（迭代输入不可变）
        for p in sorted(proj.suites.glob("SUITE-*.json")):
            s = load_json(p)
            if s.get("status") != "closed" and sid in \
                    [m.get("scenario_id") for m in s.get("members", [])]:
                die(f"场景 {sid} 被未关闭场景集 {s['suite_id']} 引用；请先在控制台「场景集」页点击「关闭本轮」，或改用 deprecate 软淘汰",
                    "CONFLICT", {"suite_id": s["suite_id"]})
        # 物理删除文件 + 网格除名；完整卡快照存台账供审计；id 永不复用
        (proj.scenarios / f"{sid}.json").unlink(missing_ok=True)
        (proj.scenarios / f"{sid}.md").unlink(missing_ok=True)
        grid = load_json(proj.grid)
        for key, ids in grid.setdefault("cells", {}).items():
            if sid in ids:
                ids.remove(sid)
        dump_json(proj.grid, grid)
        ev = append_ledger(proj, {"ts": now_iso(), "op": "deleted", "scenario_id": sid,
                                  "reason": pr.get("reason", ""),
                                  "evidence_ref": {"card_snapshot": sc},
                                  "pr_id": pr["pr_id"], "approval": approval})
    elif op == "status_change":
        sid = pr["scenario_id"]
        sc = read_scenario(proj, sid)
        if sc is None:
            die(f"场景 {sid} 不存在", "NOT_FOUND")
        sc["status"] = pr["new_status"]
        dump_json(proj.scenarios / f"{sid}.json", sc)
        ev = append_ledger(proj, {"ts": now_iso(), "op": "updated", "scenario_id": sid,
                                  "reason": f"status_change -> {pr['new_status']}",
                                  "evidence_ref": pr.get("evidence_ref", ""),
                                  "pr_id": pr["pr_id"], "approval": approval})
    elif op == "deprecate":
        sid = pr["scenario_id"]
        sc = read_scenario(proj, sid)
        if sc is None:
            die(f"场景 {sid} 不存在", "NOT_FOUND")
        sc["status"] = "deprecated"
        dump_json(proj.scenarios / f"{sid}.json", sc)
        # 软淘汰保留场景卡可查，但从网格格子除名（空格子进入派生任务清单）
        grid = load_json(proj.grid)
        for key, ids in grid.setdefault("cells", {}).items():
            if sid in ids:
                ids.remove(sid)
        dump_json(proj.grid, grid)
        ev = append_ledger(proj, {"ts": now_iso(), "op": "deprecated", "scenario_id": sid,
                                  "reason": pr.get("reason", ""),
                                  "evidence_ref": pr.get("evidence_ref", ""),
                                  "pr_id": pr["pr_id"], "approval": approval})
    elif op == "merge":
        sid = pr["scenario_id"]
        target = pr["target_scenario_id"]
        sc = read_scenario(proj, sid)
        tsc = read_scenario(proj, target)
        if sc is None or tsc is None:
            die("merge 的源或目标场景不存在", "NOT_FOUND")
        for fm in sc.get("failure_modes", []):
            if fm not in tsc.setdefault("failure_modes", []):
                tsc["failure_modes"].append(fm)
        dump_json(proj.scenarios / f"{target}.json", tsc)
        sc["status"] = "deprecated"
        sc["merged_into"] = target
        dump_json(proj.scenarios / f"{sid}.json", sc)
        ev = append_ledger(proj, {"ts": now_iso(), "op": "merged", "scenario_id": sid,
                                  "reason": f"merged into {target}",
                                  "evidence_ref": pr.get("evidence_ref", ""),
                                  "pr_id": pr["pr_id"], "approval": approval})
    else:
        die(f"未知 op：{op}", "VALIDATION")
    return ev


def cmd_approve(proj, args):
    """人专属：批准提案并入活库。"""
    pr_path = proj.pending / f"{args.pr}.json"
    if not pr_path.exists():
        die(f"提案 {args.pr} 不存在", "NOT_FOUND")
    pr = load_json(pr_path)
    if pr.get("status") != "pending":
        die(f"提案 {args.pr} 状态为 {pr.get('status')}，不是 pending，拒绝重复批准", "CONFLICT")
    ev = apply_proposal(proj, pr, approval="human")
    pr["status"] = "approved"
    pr["approved_at"] = now_iso()
    pr["approved_by"] = "human"
    dump_json(pr_path, pr)
    print(json.dumps({"ok": True, "project": proj.name, "pr_id": args.pr,
                      "op": pr["op"], "status": "approved",
                      "ledger_event": ev["event_id"] if ev else ""}, ensure_ascii=False))


def cmd_reject(proj, args):
    pr_path = proj.pending / f"{args.pr}.json"
    if not pr_path.exists():
        die(f"提案 {args.pr} 不存在", "NOT_FOUND")
    pr = load_json(pr_path)
    if pr.get("status") != "pending":
        die(f"提案 {args.pr} 状态为 {pr.get('status')}，不是 pending", "CONFLICT")
    if not args.reason:
        die("驳回必须填写理由（--reason）", "MISSING_FIELD", {"missing": ["reason"]})
    pr["status"] = "rejected"
    pr["rejected_at"] = now_iso()
    pr["rejected_by"] = "human"
    pr["reject_reason"] = args.reason
    dump_json(pr_path, pr)
    sid = pr.get("scenario_id") or pr.get("scenario", {}).get("id", "")
    ev = append_ledger(proj, {"ts": now_iso(), "op": "updated", "scenario_id": sid,
                              "reason": f"reject: {args.reason}",
                              "evidence_ref": pr["pr_id"], "pr_id": pr["pr_id"]})
    print(json.dumps({"ok": True, "project": proj.name, "pr_id": args.pr,
                      "status": "rejected", "ledger_event": ev["event_id"]},
                     ensure_ascii=False))


# ---------------------------------------------------------------- rubric（缺口3）

DEFAULT_RUBRIC_V1 = {
    "version": "rubric-v1",
    "description": "五维评分判据集（设计文档第 6 节），改版须开新版本文件并同步场景卡引用",
    "dimensions": {
        "D1": {"name": "可完成性", "weight": 0.3, "question": "用户按场景卡的目标能否走通？", "method": "步骤走查：能否不求助完成目标"},
        "D2": {"name": "完成效率", "weight": 0.2, "question": "走通花了多少步/多久？", "method": "计时与步数计数，对照 expected_outcome 阈值"},
        "D3": {"name": "容错与恢复", "weight": 0.2, "question": "走错一步能否自救？", "method": "故意引入 1-2 个预期卡点，看是否有可发现的出路"},
        "D4": {"name": "结果可信", "weight": 0.2, "question": "产出结果用户敢不敢直接用？", "method": "与 expected_outcome 逐条比对，查数据/文案正确性"},
        "D5": {"name": "心智负担", "weight": 0.1, "question": "用户要不要先学才会用？", "method": "术语密度、提示充分度、首次使用是否需要外部帮助"},
    },
    "pass_rule": {"min_total": 4.0, "forbidden_levels": ["F1", "F2"]},
    "failure_levels": {
        "F1": {"name": "阻断", "action": "立即打回开发，修订单含复现步骤"},
        "F2": {"name": "显著受损", "action": "打回开发，修订单指向具体判据"},
        "F3": {"name": "体验瑕疵", "action": "累积 2 次以上才打回，否则记台账观察"},
        "F4": {"name": "潜在风险", "action": "只回写场景库补 failure_modes，不打回"},
    },
    "demote_rule": "连续 3 轮通过触发降权提案",
}


def rubric_exists(proj, version):
    return (proj.rubrics / f"{version}.json").exists()


def load_rubric(proj, version):
    p = proj.rubrics / f"{version}.json"
    if not p.exists():
        return None
    return load_json(p)


def judging_decidable(proj):
    """判据可判定率：有 acceptance_ref 且指向存在的 rubric 维度的场景占比；
    无场景时返回 None（未初始化，不虚报 100%）。"""
    sids = list_scenario_ids(proj)
    if not sids:
        return None
    ok = 0
    for sid in sids:
        sc = read_scenario(proj, sid)
        ref = sc.get("acceptance_ref", "")
        if "#" in ref:
            ver, dim = ref.split("#", 1)
            r = load_rubric(proj, ver)
            if r and dim in r.get("dimensions", {}):
                ok += 1
    return round(100 * ok / len(sids), 1)


def cmd_init_rubric(proj, _args):
    """初始化 rubric-v1 判据集（设计第 6 节固化入仓，评估智能体可读）。"""
    proj.rubrics.mkdir(exist_ok=True)
    p = proj.rubrics / "rubric-v1.json"
    if p.exists():
        print(json.dumps({"ok": True, "version": "rubric-v1", "created": False,
                          "note": "已存在，不覆盖；改版请新建 rubric-vX"}, ensure_ascii=False))
        return
    dump_json(p, DEFAULT_RUBRIC_V1)
    ev = append_ledger(proj, {"ts": now_iso(), "op": "updated", "scenario_id": "",
                              "reason": "init rubric-v1", "evidence_ref": "rubrics/rubric-v1.json"})
    print(json.dumps({"ok": True, "version": "rubric-v1", "created": True,
                      "ledger_event": ev["event_id"]}, ensure_ascii=False))


def cmd_rubrics(proj, _args):
    """列出项目内全部判据集及全文（评分维度/通过规则/失败分级）——评估前先看它。"""
    versions = []
    for p in sorted(proj.rubrics.glob("rubric-v*.json")):
        versions.append(load_json(p))
    print(json.dumps({"project": proj.name, "count": len(versions),
                      "rubrics": versions}, ensure_ascii=False, indent=2))


# ---------------------------------------------------------------- 需求卡状态机（缺口4）

def cmd_demand_status(proj, args):
    """需求卡状态流转：derived → claimed(开发领取) → delivered(交付评估)
      → evaluated(评估完成)。 --actor 记录谁动的。"""
    path = proj.tasks / f"{args.demand}.json"
    if not path.exists():
        die(f"需求卡 {args.demand} 不存在", "NOT_FOUND")
    card = load_json(path)
    FLOW = {t["from"]: t["to"] for t in C.STATE_MACHINES["demand"]["transitions"]}
    cur = card.get("status", "derived")
    if cur not in FLOW:
        die(f"需求卡 {args.demand} 已终态（{cur}），不可再流转", "CONFLICT")
    if args.to and args.to != FLOW[cur]:
        die(f"状态流转非法：{cur} → {args.to}（合法的下一站是 {FLOW[cur]}）", "VALIDATION",
            {"from": cur, "to": args.to, "allowed_next": FLOW[cur]})
    if not args.actor:
        die("demand-status 需要 --actor（谁在流转：开发/评估智能体名或人）", "MISSING_FIELD",
            {"missing": ["actor"]})
    card["status"] = FLOW[cur]
    card.setdefault("history", []).append(
        {"ts": now_iso(), "from": cur, "to": FLOW[cur], "actor": args.actor,
         **{k: v for k, v in (actor_context() or {}).items()
            if k in ("actor_id", "actor_name", "run_id")}})
    dump_json(path, card)
    ev = append_ledger(proj, {"ts": now_iso(), "op": "updated", "scenario_id": "",
                              "reason": f"demand {args.demand}: {cur} -> {FLOW[cur]} ({args.actor})",
                              "evidence_ref": args.demand})
    print(json.dumps({"ok": True, "demand": args.demand, "from": cur,
                      "status": FLOW[cur], "ledger_event": ev["event_id"]},
                     ensure_ascii=False))


def cmd_demand_detail(proj, args):
    """需求卡详情：卡全文（任务/约束/预期结果/状态历史）+ 归属场景集状态 + 最新报告。"""
    path = proj.tasks / f"{args.demand}.json"
    if not path.exists():
        die(f"需求卡 {args.demand} 不存在", "NOT_FOUND")
    card = load_json(path)
    suite = None
    if card.get("suite_id"):
        sp = proj.suites / f"{card['suite_id']}.json"
        if sp.exists():
            suite = load_json(sp)
    rpt = None
    rpt_path = proj.reports / f"RPT-{args.demand}.json"
    if rpt_path.exists():
        rpt = load_json(rpt_path)
    print(json.dumps({"project": proj.name, "demand": card,
                      "suite_status": (suite or {}).get("status"),
                      "report": rpt}, ensure_ascii=False, indent=2))


def cmd_demand_delete(proj, args):
    """删需求卡（误派生清理）。分层防护：
    - derived（未流转、无报告）：直接可删
    - 已流转/有归档报告：结算链凭证，须 --force 知情越过，连带删报告
    删除记台账留痕。"""
    path = proj.tasks / f"{args.demand}.json"
    if not path.exists():
        die(f"需求卡 {args.demand} 不存在", "NOT_FOUND")
    if args.confirm != args.demand:
        die("删除需二次确认：--confirm 传需求卡编号", "VALIDATION")
    card = load_json(path)
    status = card.get("status", "derived")
    rpt_path = proj.reports / f"RPT-{args.demand}.json"
    if status != "derived" or rpt_path.exists():
        if not args.force:
            die(f"需求卡 {args.demand} 已流转到 {status}"
                f"（{'已归档报告' if rpt_path.exists() else '无报告'}），是结算链凭证；"
                "确需删除请加 --force（将连带删除归档报告）", "CONFLICT",
                {"demand": args.demand, "status": status,
                 "has_report": rpt_path.exists()})
    path.unlink()
    deleted_report = False
    if rpt_path.exists():
        rpt_path.unlink()
        deleted_report = True
    ev = append_ledger(proj, {"ts": now_iso(), "op": "deleted", "scenario_id": card.get("scenario_id", ""),
                              "reason": f"delete demand {args.demand} (status {status})"
                                        + (" with report" if deleted_report else ""),
                              "evidence_ref": args.demand})
    print(json.dumps({"ok": True, "project": proj.name, "demand": args.demand,
                      "status_at_delete": status, "report_deleted": deleted_report,
                      "ledger_event": ev["event_id"]}, ensure_ascii=False, indent=2))


def cmd_list_demands(proj, args):
    """列出需求卡（一卷一卡；控制台 demands 视图数据源），按 demand_id 倒序并支持 limit/offset 分页；
    每条内嵌对应归档报告摘要（report 为 null 表示未评估），前端无需再全量拉 /api/reports。"""
    reports_by_demand = {}
    for rp in sorted(proj.reports.glob("RPT-*.json")):
        r = load_json(rp)
        dm = r.get("demand_id")
        if dm:
            reports_by_demand[dm] = {
                "report_id": r.get("report_id"), "demand_id": dm,
                "suite_id": r.get("suite_id"),
                "evaluated": len(r.get("scenario_evals", [])),
                "avg_total": r.get("avg_total"),
                "failed_scenarios": r.get("failed_scenarios", []),
                "summary": r.get("summary", ""),
                "actor": r.get("actor"), "evaluated_at": r.get("evaluated_at")}
    items = []
    for p in sorted(proj.tasks.glob("DM-*.json")):
        card = load_json(p)
        scenarios = card.get("scenarios", [])
        items.append({"demand_id": card["demand_id"], "suite_id": card.get("suite_id"),
                      "scenarios": len(scenarios),
                      "sample_task": (scenarios[0].get("task", "") if scenarios else "")[:60],
                      "status": card.get("status", "derived"),
                      "scenario_ids": [s.get("scenario_id") for s in scenarios][:5],
                      "report": reports_by_demand.get(card["demand_id"])})
    items.sort(key=lambda x: x.get("demand_id") or "", reverse=True)
    by_status = {}
    for it in items:
        by_status.setdefault(it["status"], []).append(it["demand_id"])
    lim, off = parse_pagination(getattr(args, "limit", None), getattr(args, "offset", 0))
    sel, total, count, off, lim, truncated = window(items, lim, off)
    print(json.dumps({"project": proj.name, "count": count, "total": total,
                      "offset": off, "limit": lim, "truncated": truncated,
                      "by_status": by_status, "demands": sel},
                     ensure_ascii=False, indent=2))


def cmd_reports(proj, args):
    """评估报告清单/详情：全量按卡归档的报告；--demand 返回单卡报告全文。"""
    proj.reports.mkdir(parents=True, exist_ok=True)
    items = []
    for p in sorted(proj.reports.glob("RPT-*.json")):
        r = load_json(p)
        if args.demand:
            if r.get("demand_id") == args.demand:
                print(json.dumps({"project": proj.name, "report": r},
                                 ensure_ascii=False, indent=2))
                return
            continue
        items.append({"report_id": r.get("report_id"), "demand_id": r.get("demand_id"),
                      "suite_id": r.get("suite_id"),
                      "evaluated": len(r.get("scenario_evals", [])),
                      "avg_total": r.get("avg_total"),
                      "failed_scenarios": r.get("failed_scenarios", []),
                      "summary": r.get("summary", ""),
                      "actor": r.get("actor"), "evaluated_at": r.get("evaluated_at")})
    if args.demand:
        die(f"需求卡 {args.demand} 没有归档报告（report --demand 产生）", "NOT_FOUND",
            {"demand": args.demand})
    lim, off = parse_pagination(getattr(args, "limit", None), getattr(args, "offset", 0))
    sel, total, count, off, lim, truncated = window(items, lim, off)
    print(json.dumps({"project": proj.name, "count": count, "total": total,
                      "offset": off, "limit": lim, "truncated": truncated,
                      "reports": sel}, ensure_ascii=False, indent=2))


# ---------------------------------------------------------------- 一致性巡检（缺口7）

def cmd_check(proj, _args):
    """数据一致性巡检：孤儿引用/网格不一致/id 复用，发现问题不动手只报告。"""
    problems = []
    # ① 网格引用的场景必须存在
    sids_on_disk = set(list_scenario_ids(proj))
    grid = load_json(proj.grid)
    for key, ids in grid.get("cells", {}).items():
        for sid in ids:
            if sid not in sids_on_disk:
                problems.append(f"网格格 {key} 引用不存在的场景 {sid}（孤儿引用）")
    # ② active/candidate 场景必须挂在网格里
    for sid in sids_on_disk:
        sc = read_scenario(proj, sid)
        if sc.get("status") in ("active", "candidate"):
            in_grid = any(sid in v for v in grid.get("cells", {}).values())
            if not in_grid:
                problems.append(f"活跃场景 {sid} 未挂到任何网格格")
            # ③ persona_anchor 必须在画像库
            if sc.get("persona_anchor") not in load_persona_ids(proj):
                problems.append(f"场景 {sid} 的锚点 {sc.get('persona_anchor')} 不在画像库")
    # ④ 被未关闭场景集引用的场景必须存在且不是 deprecated
    for p in sorted(proj.suites.glob("SUITE-*.json")):
        try:
            s = load_json(p)
        except json.JSONDecodeError:
            problems.append(f"场景集文件损坏：{p.name}")
            continue
        if s.get("status") == "closed":
            continue
        for m in s.get("members", []):
            sid = m.get("scenario_id")
            if sid not in sids_on_disk:
                problems.append(f"未关闭场景集 {s['suite_id']} 引用不存在的场景 {sid}")
    # ⑤ 需求卡引用的场景集必须存在
    suite_ids = {p.stem for p in proj.suites.glob("SUITE-*.json")}
    for p in sorted(proj.tasks.glob("DM-*.json")):
        card = load_json(p)
        if card.get("suite_id") not in suite_ids:
            problems.append(f"需求卡 {card['demand_id']} 引用不存在的场景集 {card.get('suite_id')}")
    ok = not problems
    print(json.dumps({"project": proj.name, "ok": ok, "problems": problems,
                      "checked": {"scenarios": len(sids_on_disk),
                                  "grid_cells": len(grid.get("cells", {})),
                                  "suites": len(suite_ids),
                                  "pending_prs": len(list(proj.pending.glob('PR-*.json')))}},
                     ensure_ascii=False, indent=2))
    if not ok:
        sys.exit(1)

def cmd_stats(proj, _args):
    grid = load_json(proj.grid)
    total_cells = len(grid.get("cells", {}))
    nonempty = sum(1 for v in grid.get("cells", {}).values() if v)
    statuses = {}
    for sid in list_scenario_ids(proj):
        sc = read_scenario(proj, sid)
        st = sc.get("status", "?")
        statuses[st] = statuses.get(st, 0) + 1
    all_prs = [load_json(p) for p in proj.pending.glob("PR-*.json")]
    pending_count = sum(1 for pr in all_prs if pr.get("status") == "pending")
    # 健康指标（设计第 7 节）：驳回率 / 待审最久时长 / 判据可判定率
    rejected = sum(1 for pr in all_prs if pr.get("status") == "rejected")
    decided = sum(1 for pr in all_prs if pr.get("status") in ("approved", "rejected", "auto_approved"))
    reject_rate = round(rejected / decided, 3) if decided else 0
    oldest_pending_hours = None
    import math
    for pr in all_prs:
        if pr.get("status") == "pending":
            try:
                t = datetime.fromisoformat(pr["proposed_at"])
                hrs = (datetime.now(t.tzinfo) - t).total_seconds() / 3600
                oldest_pending_hours = round(hrs, 1) if oldest_pending_hours is None \
                    else max(oldest_pending_hours, round(hrs, 1))
            except (ValueError, KeyError):
                pass
    rubric_ok = rubric_exists(proj, "rubric-v1")
    decidable = judging_decidable(proj)
    suites = []
    for p in sorted(proj.suites.glob("SUITE-*.json")):
        s = load_json(p)
        suites.append({"suite_id": s["suite_id"], "status": s.get("status"),
                       "members": len(s.get("members", []))})
    entries = load_ledger(proj)
    # 最近一轮评估 = 台账倒序中同一 report_ref 的连续事件组
    # （v0.9.0 起每次评估每场景一条、共享 report_ref；遗留单场景事件自成一组）
    reports = [e for e in entries if e.get("op") == "report"]
    fail_rate = None
    last_report = None
    if reports:
        ref0, group = None, []
        for e in reversed(reports):
            ref = e.get("report_ref") or f"legacy:{e.get('ts')}"
            if ref0 is None:
                ref0 = ref
            if ref != ref0:
                break
            group.append(e)
        f12 = [e for e in group if e.get("failure_level") in ("F1", "F2")]
        fail_rate = round(len(f12) / len(group), 2) if group else 0
        last_report = {"evaluated": len(group),
                       "failed_f12": len(f12),
                       "failed_scenarios": [e.get("scenario_id") for e in f12 if e.get("scenario_id")]}
    out = {
        "project": proj.name,
        "coverage": f"{nonempty}/{total_cells}",
        "coverage_pct": round(100 * nonempty / total_cells, 1) if total_cells else 0,
        "status_distribution": statuses,
        "pending": pending_count,
        "suites": suites,
        "last_report_fail_rate": fail_rate,
        "last_report": last_report,
        "ledger_events": len(entries),
        # 健康指标（缺口 8）
        "health": {
            "reject_rate": reject_rate,
            "reject_rate_warn": reject_rate >= 0.3,
            "oldest_pending_hours": oldest_pending_hours,
            "pending_stale_warn": oldest_pending_hours is not None and oldest_pending_hours > 72,
            "judging_decidable_pct": decidable if decidable is not None else None,
            "rubric_available": rubric_ok,
        },
        # 审批策略治理指标（v0.12）：自动生效占比 / 未评估 / 首轮 F1F2
        "approval_policy": {"mode": P.load(proj).get("mode", "human"),
                            "version": P.load(proj).get("version", 0),
                            **P.stats(entries)},
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))


def cmd_projects(_args):
    print(json.dumps({"projects": list_projects(), "default": DEFAULT_PROJECT},
                     ensure_ascii=False, indent=2))


def cmd_new_project(args):
    ensure_project(args.name)


# ---------------------------------------------------------------- 项目导入导出

def cmd_export_project(proj, args):
    """导出项目包：默认 content（可复用内容），--scope full 连历史一起。"""
    try:
        data = B.export_project(proj.root, proj.name, args.scope, C.VERSION)
    except B.BundleError as e:
        die(e.message, e.code, e.details)
    text = json.dumps(data, ensure_ascii=False, indent=2)
    if args.out:
        out = Path(args.out).expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + "\n", encoding="utf-8")
        print(json.dumps({"ok": True, "project": proj.name, "scope": args.scope,
                          "out": str(out), "counts": data["counts"]},
                         ensure_ascii=False))
    else:
        print(text)


def cmd_import_project(args):
    """导入项目包为 --name；不覆盖已有项目。"""
    _safe_project_name(args.name)
    if getattr(args, "json", ""):
        text = args.json
    elif args.file and args.file != "-":
        try:
            text = Path(args.file).expanduser().read_text(encoding="utf-8")
        except OSError as e:
            die(f"读不到项目包：{args.file}（{e}）", "NOT_FOUND", {"file": args.file})
    else:
        text = sys.stdin.read()
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        die(f"项目包不是合法 JSON：{e}", "VALIDATION")
    try:
        out = B.import_project(data, PROJECTS_DIR, args.name)
    except B.BundleError as e:
        die(e.message, e.code, e.details)
    append_project_event("project_imported", args.name,
                         f"from={out.get('source_project') or '?'} scope={out.get('scope')}")
    print(json.dumps(out, ensure_ascii=False))


def _safe_project_name(name):
    if not re.fullmatch(r"[A-Za-z0-9_\-\u4e00-\u9fff]+", name):
        die(f"项目名只能含字母/数字/下划线/连字符/中文：{name}", "VALIDATION")


def cmd_delete_project(args):
    """删除项目（不可恢复）；拒绝删除 default，拒绝存在未关闭场景集的项目。"""
    name = args.name
    if name == DEFAULT_PROJECT:
        die("default 项目不可删除（它是缺省项目）", "CONFLICT")
    proj = Project(name)
    if not proj.root.is_dir():
        die(f"项目 {name} 不存在", "NOT_FOUND")
    active_suites = []
    for p in proj.root.joinpath("suites").glob("SUITE-*.json"):
        try:
            s = load_json(p)
        except json.JSONDecodeError:
            continue
        if s.get("status") != "closed":
            active_suites.append(s["suite_id"])
    if active_suites:
        die(f"项目 {name} 存在未关闭场景集 {active_suites}；请先在控制台「场景集」页逐个点击「关闭本轮」，再删除项目",
            "CONFLICT", {"unclosed_suites": active_suites})
    if args.confirm != name:
        die(f"删除项目不可恢复，需用 --confirm {name} 二次确认", "MISSING_FIELD",
            {"missing": ["confirm"]})
    shutil.rmtree(proj.root)
    append_project_event("project_deleted", name, f"confirm={args.confirm}")
    print(json.dumps({"ok": True, "project": name, "deleted": True},
                     ensure_ascii=False))


def cmd_rename_project(args):
    """重命名项目（目录改名）；新名不得与现有项目冲突，default 不可改名。"""
    old, new = args.old, args.new
    if old == DEFAULT_PROJECT:
        die("default 项目不可改名（它是缺省项目）", "CONFLICT")
    proj = Project(old)
    if not proj.exists:
        die(f"项目 {old} 不存在", "NOT_FOUND")
    _safe_project_name(new)
    target = PROJECTS_DIR / new
    if target.exists():
        die(f"项目名 {new} 已被占用", "CONFLICT")
    proj.root.rename(target)
    append_project_event("project_renamed", new, f"from={old}")
    print(json.dumps({"ok": True, "from": old, "to": new}, ensure_ascii=False))


# ------------------------------------------------- 项目初始化引导（缺口2）

def next_persona_id(proj):
    ids = [int(re.match(r"P-(\d+)", p.stem).group(1))
           for p in proj.personas.glob("P-*.md")
           if re.match(r"P-(\d+)", p.stem)]
    return f"P-{max(ids) + 1:03d}" if ids else "P-001"


def cmd_add_persona(proj, args):
    """新建画像（免手编 MD）：名称 + 锚点 + 负面属性，自动编号入画像库并挂网格轴。"""
    if not args.name or not args.anchor:
        die("add-persona 需要 --name 与 --anchor", "MISSING_FIELD",
            {"missing": [k for k in ("name", "anchor") if not getattr(args, k, "")]})
    pid = next_persona_id(proj)
    negatives = "、".join(a.strip() for a in (args.negative or "").split(",") if a.strip())
    lines = [f"# {pid} {args.name}", "",
             f"- 画像锚点：{args.anchor}",
             f"- 负面属性：{negatives or '无'}", "",
             "> AI生成", ""]
    proj.personas.mkdir(exist_ok=True)
    (proj.personas / f"{pid}.md").write_text("\n".join(lines), encoding="utf-8")
    # 挂到网格画像轴
    grid = load_json(proj.grid)
    axis = grid.setdefault("persona_axis", [])
    if args.name not in axis:
        axis.append(args.name)
        for tid in [t["id"] for t in grid.get("task_axis", [])]:
            grid.setdefault("cells", {}).setdefault(f"{args.name}|{tid}", [])
    dump_json(proj.grid, grid)
    ev = append_ledger(proj, {"ts": now_iso(), "op": "updated", "scenario_id": "",
                              "reason": f"add_persona {pid} {args.name}",
                              "evidence_ref": pid})
    print(json.dumps({"ok": True, "persona_id": pid, "name": args.name,
                      "ledger_event": ev["event_id"]}, ensure_ascii=False))


def _persona_name_from_file(pm_path):
    lines = pm_path.read_text(encoding="utf-8").splitlines()
    m = re.match(r"#\s*(P-\d+)\s+(.*)", lines[0].strip() if lines else "")
    return m.group(2).strip() if m else ""


def cmd_update_persona(proj, args):
    """改画像：名称/锚点/负面属性任选改；改名时同步迁移网格轴与 cells 键。"""
    pm = proj.personas / f"{args.persona_id}.md"
    if not pm.exists():
        die(f"画像 {args.persona_id} 不存在", "NOT_FOUND")
    if not args.name and not args.anchor and args.negative is None:
        die("update-persona 至少传 --name / --anchor / --negative 之一", "MISSING_FIELD",
            {"missing": ["name|anchor|negative"]})
    lines = [l for l in pm.read_text(encoding="utf-8").splitlines() if l.strip()]
    old_name = _persona_name_from_file(pm)
    out, changed = [], []
    for ln in lines:
        if ln.startswith("# ") and args.name:
            out.append(f"# {args.persona_id} {args.name}")
            changed.append("name")
        elif ln.startswith("- 画像锚点：") and args.anchor:
            out.append(f"- 画像锚点：{args.anchor}")
            changed.append("anchor")
        elif ln.startswith("- 负面属性：") and args.negative is not None:
            out.append(f"- 负面属性：{'、'.join(a.strip() for a in args.negative.split(',') if a.strip()) or '无'}")
            changed.append("negative")
        else:
            out.append(ln)
    pm.write_text("\n".join(out) + "\n", encoding="utf-8")
    # 改名：网格 persona_axis 与 cells 键同步迁移；场景卡不动（锚定的是 P 编号）
    if "name" in changed and old_name and args.name and old_name != args.name:
        grid = load_json(proj.grid)
        axis = grid.get("persona_axis", [])
        cells = grid.setdefault("cells", {})
        if old_name in axis:
            axis[axis.index(old_name)] = args.name
        for tid in [t["id"] for t in grid.get("task_axis", [])]:
            old_key, new_key = f"{old_name}|{tid}", f"{args.name}|{tid}"
            if old_key in cells and old_key != new_key:
                cells[new_key] = cells.pop(old_key)
        dump_json(proj.grid, grid)
    ev = append_ledger(proj, {"ts": now_iso(), "op": "updated", "scenario_id": "",
                              "reason": f"update_persona {args.persona_id} ({','.join(changed)})",
                              "evidence_ref": args.persona_id})
    print(json.dumps({"ok": True, "persona_id": args.persona_id,
                      "changed": changed, "ledger_event": ev["event_id"]},
                     ensure_ascii=False))


def cmd_delete_persona(proj, args):
    """删画像：文件 + 网格行；有未淘汰场景锚定时拒删（--force force 可越过，后果自负）。"""
    pm = proj.personas / f"{args.persona_id}.md"
    if not pm.exists():
        die(f"画像 {args.persona_id} 不存在", "NOT_FOUND")
    old_name = _persona_name_from_file(pm)
    holders = [sid for sid in list_scenario_ids(proj)
               for sc in [read_scenario(proj, sid)]
               if sc.get("persona_anchor") == args.persona_id
               and sc.get("status") in ("active", "candidate", "covered")]
    if holders and args.force != "force":
        die(f"画像 {args.persona_id} 被 {len(holders)} 个未淘汰场景锚定（{'、'.join(holders[:5])}），"
            f"先迁走（update_scenario 改锚点）或软淘汰；确认连带影响请加 --force force",
            "CONFLICT", {"holding_scenarios": holders})
    pm.unlink(missing_ok=True)
    # 网格行拆除（按原名；名字取不到时保留轴并提示）
    row_removed = False
    if old_name:
        grid = load_json(proj.grid)
        axis = grid.get("persona_axis", [])
        if old_name in axis:
            axis.remove(old_name)
        for tid in [t["id"] for t in grid.get("task_axis", [])]:
            grid.setdefault("cells", {}).pop(f"{old_name}|{tid}", None)
        dump_json(proj.grid, grid)
        row_removed = True
    ev = append_ledger(proj, {"ts": now_iso(), "op": "deleted", "scenario_id": "",
                              "reason": f"delete_persona {args.persona_id} {old_name}"
                                        + ("（force）" if holders else ""),
                              "evidence_ref": args.persona_id})
    print(json.dumps({"ok": True, "persona_id": args.persona_id, "name": old_name,
                      "grid_row_removed": row_removed,
                      "forced": bool(holders), "holding_scenarios": holders,
                      "ledger_event": ev["event_id"]}, ensure_ascii=False))


def cmd_set_grid(proj, args):
    """设置任务轴与网格（免手编 JSON）：--tasks "T1:核心:5,T2:周边:3,T3:边缘:2"。"""
    if not args.tasks:
        die('set-grid 需要 --tasks，格式 "T1:核心:5,T2:周边:3,T3:边缘:2"', "MISSING_FIELD",
            {"missing": ["tasks"]})
    grid = load_json(proj.grid)
    new_axis = []
    for chunk in args.tasks.split(","):
        parts = [x.strip() for x in chunk.split(":")]
        if len(parts) != 3 or not re.fullmatch(r"T\d+", parts[0]) \
                or not parts[2].isdigit():
            die(f'任务轴条目格式错误："{chunk}"，应为 id:名称:权重', "VALIDATION",
                {"field": "tasks", "bad_item": chunk})
        new_axis.append({"id": parts[0], "name": parts[1], "weight": int(parts[2])})
    old_ids = {t["id"] for t in grid.get("task_axis", [])}
    new_ids = {t["id"] for t in new_axis}
    # 删档防护：被退役的轴档若格内有未淘汰场景，拒收（防孤儿引用）
    dropped = old_ids - new_ids
    if dropped:
        cells = grid.get("cells", {})
        for key, ids in cells.items():
            sid_axis = key.split("|")[-1]
            if sid_axis in dropped:
                active = [s for s in ids
                          for sc in [read_scenario(proj, s)]
                          if sc and sc.get("status") in ("active", "candidate", "covered")]
                if active:
                    die(f"轴档 {sorted(dropped)} 将被删除，但格子 {key} 仍有未淘汰场景 "
                        f"（{'、'.join(active[:5])}）。先把它们迁到其他轴档"
                        f"（update_scenario 提案）或软淘汰", "CONFLICT",
                        {"dropped_axis": sorted(dropped), "cell": key, "scenarios": active})
    grid["task_axis"] = new_axis
    # 重建 cells：保留已有画像轴，新轴补空格
    cells = {}
    for persona in grid.get("persona_axis", []):
        for t in new_axis:
            key = f"{persona}|{t['id']}"
            cells[key] = grid.get("cells", {}).get(key, [])
    grid["cells"] = cells
    dump_json(proj.grid, grid)
    # 组卷规则的任务轴配比同步默认生成（若为空）
    rules = load_json(proj.rules)
    if not rules.get("task_axis_ratio"):
        rules["task_axis_ratio"] = {t["id"]: t["weight"] for t in new_axis}
        dump_json(proj.rules, rules)
    ev = append_ledger(proj, {"ts": now_iso(), "op": "updated", "scenario_id": "",
                              "reason": "set_grid tasks=" + ", ".join(
                                          f"{t['id']}:{t['name']}:w{t['weight']}" for t in new_axis),
                              "evidence_ref": "grid"})
    print(json.dumps({"ok": True, "task_axis": new_axis,
                      "ledger_event": ev["event_id"]}, ensure_ascii=False))


# ---------------------------------------------------------------- 契约自省

def cmd_contract(args):
    """输出接入契约：--out 写全量 schema；否则按 --section/--endpoint 切片。"""
    section = getattr(args, "section", "") or None
    endpoint = getattr(args, "endpoint", "") or None
    if args.out:
        data = C.describe(section="all")
        data["openapi"] = C.openapi()
        p = Path(args.out)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"ok": True, "out": str(p), "endpoints": len(C.ENDPOINTS),
                          "version": C.VERSION, "full": True}, ensure_ascii=False))
    else:
        data = C.describe(section=section, endpoint=endpoint)
        print(json.dumps(data, ensure_ascii=False, indent=2))


def cmd_enums(_args):
    """输出枚举字典（状态/op/判据维度/失败等级/错误码）。"""
    print(json.dumps(C.enums(), ensure_ascii=False, indent=2))


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description="Scenario Forge 确定性操作脚本（多项目）")
    ap.add_argument("--project", default=DEFAULT_PROJECT,
                    help=f"项目名（projects/ 下目录），缺省 {DEFAULT_PROJECT}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("projects", help="列出所有项目")
    p.set_defaults(func=cmd_projects)

    p = sub.add_parser("new-project", help="新建项目骨架")
    p.add_argument("--name", required=True)
    p.set_defaults(func=cmd_new_project)

    p = sub.add_parser("delete-project", help="删除项目（不可恢复，需 --confirm 项目名）")
    p.add_argument("--name", required=True)
    p.add_argument("--confirm", default="")
    p.set_defaults(func=cmd_delete_project)

    p = sub.add_parser("rename-project", help="重命名项目")
    p.add_argument("--old", required=True)
    p.add_argument("--new", required=True)
    p.set_defaults(func=cmd_rename_project)

    p = sub.add_parser("add-persona", help="新建画像并挂网格轴（免手编文件）")
    p.add_argument("--name", required=True, help="画像显示名，如 新手用户")
    p.add_argument("--anchor", required=True, help="画像锚点描述")
    p.add_argument("--negative", default="", help="负面属性，逗号分隔，如 不懂术语,耐心有限")
    p.set_defaults(func=cmd_add_persona)

    p = sub.add_parser("update-persona", help="改画像（名称/锚点/负面属性；改名自动迁移网格）")
    p.add_argument("--persona-id", required=True, dest="persona_id", help="画像编号，如 P-001")
    p.add_argument("--name", default="", help="新显示名")
    p.add_argument("--anchor", default="", help="新锚点描述")
    p.add_argument("--negative", default=None, help="新负面属性（逗号分隔；传空串清空）")
    p.set_defaults(func=cmd_update_persona)

    p = sub.add_parser("delete-persona", help="删画像（有未淘汰场景锚定时拒删，--force force 越过）")
    p.add_argument("--persona-id", required=True, dest="persona_id", help="画像编号，如 P-001")
    p.add_argument("--force", default="", help="确认知情越过锚定检查时传 force")
    p.set_defaults(func=cmd_delete_persona)

    p = sub.add_parser("set-grid", help="设置任务轴（免手编 JSON）")
    p.add_argument("--tasks", required=True, help='格式 "T1:核心:5,T2:周边:3,T3:边缘:2"')
    p.set_defaults(func=cmd_set_grid)

    p = sub.add_parser("init-rubric", help="初始化 rubric-v1 判据集入项目")
    p.set_defaults(func=cmd_init_rubric)

    p = sub.add_parser("rubrics", help="列出全部判据集及全文（评分维度/通过规则/失败分级）")
    p.set_defaults(func=cmd_rubrics)

    p = sub.add_parser("personas", help="画像清单（编号/名称/锚点/负面属性）")
    p.set_defaults(func=cmd_personas)

    p = sub.add_parser("grid", help="网格原文（画像轴/任务轴/格子）")
    p.set_defaults(func=cmd_grid)

    p = sub.add_parser("ledger", help="台账窗口（默认最近 20 条，支持分页/筛选/事件定位）")
    p.add_argument("--limit", default=None, help="返回条数（从最新往回，默认 20，上限 500）")
    p.add_argument("--offset", default=0, help="从最新往回跳过的条数")
    p.add_argument("--op", default="", help="按操作类型过滤")
    p.add_argument("--q", default="", help="关键字检索（场景/事件号/PR/原因等）")
    p.add_argument("--event", default="", help="按事件号定位所在页")
    p.set_defaults(func=cmd_ledger)

    p = sub.add_parser("suites", help="场景集列表（按 suite_id 倒序，支持 status/limit/offset）")
    p.add_argument("--status", default="", help="built/consumed/closed")
    p.add_argument("--limit", default=None, help="返回条数上限（默认 20，上限 500）")
    p.add_argument("--offset", default=0, help="跳过的条数")
    p.set_defaults(func=cmd_suites)

    p = sub.add_parser("suite-detail", help="场景集详情")
    p.add_argument("--suite", required=True)
    p.set_defaults(func=cmd_suite_detail)

    p = sub.add_parser("scenario-detail", help="场景详情（卡/画像/判据/台账/场景集）")
    p.add_argument("--scenario", required=True)
    p.set_defaults(func=cmd_scenario_detail)

    p = sub.add_parser("contract", help="输出接入契约（默认核心语义+目录，可 --section/--endpoint 切片）")
    p.add_argument("--out", default="", help="写入文件，如 docs/api-schema.json")
    p.add_argument("--section", default="", help="分区：endpoints/enums/state_machines/proposal_ops/"
                                                "error_codes/capabilities/mcp_http/notes/all")
    p.add_argument("--endpoint", default="", help="只输出该端点全量（如 propose）")
    p.set_defaults(func=cmd_contract)

    p = sub.add_parser("enums", help="输出枚举字典")
    p.set_defaults(func=cmd_enums)

    p = sub.add_parser("demand-status", help="需求卡状态流转（开发/评估领取交付）")
    p.add_argument("--demand", required=True)
    p.add_argument("--to", default="", help="目标状态（缺省自动流转下一站）")
    p.add_argument("--actor", required=True)
    p.set_defaults(func=cmd_demand_status)

    p = sub.add_parser("demands", help="列出需求卡及状态")
    p.add_argument("--limit", default=None, help="返回条数上限（默认 20，上限 500）")
    p.add_argument("--offset", default=0, help="跳过的条数")
    p.set_defaults(func=cmd_list_demands)

    p = sub.add_parser("reports", help="评估报告清单（--demand 看单卡报告全文）")
    p.add_argument("--demand", default="", help="需求卡编号：返回该卡报告全文")
    p.add_argument("--limit", default=None, help="返回条数上限（默认 20，上限 500）")
    p.add_argument("--offset", default=0, help="跳过的条数")
    p.set_defaults(func=cmd_reports)

    p = sub.add_parser("demand-detail", help="需求卡详情（卡全文/状态历史/归属/最新报告）")
    p.add_argument("--demand", required=True)
    p.set_defaults(func=cmd_demand_detail)

    p = sub.add_parser("delete-demand", help="删需求卡（未流转可删；已流转需 --force 并连带删报告）")
    p.add_argument("--demand", required=True)
    p.add_argument("--confirm", default="", help="二次确认：传需求卡编号")
    p.add_argument("--force", action="store_true", help="已流转/有报告时知情越过")
    p.set_defaults(func=cmd_demand_delete)

    p = sub.add_parser("check", help="数据一致性巡检（孤儿引用/网格一致/id 复用")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("propose", help="新建提案写入 pending/")
    p.add_argument("--json", help="提案载荷 JSON 字符串；缺省从 stdin 读")
    p.set_defaults(func=cmd_propose)

    p = sub.add_parser("pending", help="列出提案（待审/已通过/已驳回/自动生效/全部）")
    p.add_argument("--status", default="",
                   help="过滤：pending（默认，含自动生效）｜auto_approved｜approved｜rejected｜all")
    p.add_argument("--op", default="", help="按操作类型过滤")
    p.add_argument("--q", default="", help="关键字检索（提案号/场景/理由/幂等键等）")
    p.add_argument("--limit", default=None, help="返回条数上限（默认 20，上限 500）")
    p.add_argument("--offset", default=0, help="跳过的条数")
    p.set_defaults(func=cmd_pending)

    p = sub.add_parser("list", help="按状态/画像/关键字过滤活库")
    p.add_argument("--status", help="candidate/active/covered/deprecated")
    p.add_argument("--persona", default="", help="按画像锚点过滤（如 P-001）")
    p.add_argument("--q", default="", help="关键字检索（id/任务/预期结果/画像/判据/失败模式）")
    p.add_argument("--limit", default=None, help="返回条数上限（默认 20，上限 500）")
    p.add_argument("--offset", default=0, help="跳过的条数")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("build-suite", help="按规则组卷生成场景集")
    p.add_argument("--iteration-ref", default="")
    p.add_argument("--client-ref", default="", help="幂等键：同键重试返回既有场景集")
    p.set_defaults(func=cmd_build_suite)

    p = sub.add_parser("custom-suite", help="人工特卷：自选场景清单成卷（不经规则）")
    p.add_argument("--scenario", action="append", default=[],
                   help="入选场景编号 SC-xxx，可多次")
    p.add_argument("--iteration-ref", default="")
    p.add_argument("--note", default="", help="特卷说明（如：专项复测 SC-002")
    p.add_argument("--client-ref", default="", help="幂等键")
    p.add_argument("--confirm", action="store_true",
                   help="二次确认：30 分钟滑窗内已组过同成员特卷时确认继续")
    p.set_defaults(func=cmd_custom_suite)

    p = sub.add_parser("derive", help="从场景集派生需求卡")
    p.add_argument("--suite", required=True)
    p.add_argument("--client-ref", default="", help="幂等键（已派生时直接返回既有需求卡）")
    p.set_defaults(func=cmd_derive)

    p = sub.add_parser("report",
                       help="评估回写：--demand 按需求卡归档并自动结单（推荐）")
    p.add_argument("--demand", default="",
                   help="需求卡编号（归档 RPT 报告并自动流转 evaluated）")
    p.add_argument("--scenario", default="",
                   help="场景编号（遗留路径：仅挂台账）")
    p.add_argument("--evidence", required=True, help="JSON 字符串")
    p.add_argument("--actor", default="", help="评估方（记入报告与流转历史）")
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("close-suite", help="关轮：suite 置 closed 并回写评估结论")
    p.add_argument("--suite", required=True)
    p.add_argument("--note", default="")
    p.set_defaults(func=cmd_close_suite)

    p = sub.add_parser("approve", help="人批准提案提交入活库")
    p.add_argument("--pr", required=True)
    p.set_defaults(func=cmd_approve)

    p = sub.add_parser("reject", help="人驳回提案")
    p.add_argument("--pr", required=True)
    p.add_argument("--reason", default="")
    p.set_defaults(func=cmd_reject)

    p = sub.add_parser("stats", help="输出库统计")
    p.set_defaults(func=cmd_stats)

    p = sub.add_parser("approval-policy", help="读项目审批策略（模式/版本/自动 op/用量）")
    p.set_defaults(func=cmd_approval_policy)

    p = sub.add_parser("set-approval-policy",
                       help="【人专属】项目级授权：human ⇄ assisted（受控自动生效）")
    p.add_argument("--json", default="", help="策略载荷 JSON；省略则读 stdin")
    p.add_argument("--by", default="human", help="授权人（记入策略版本与台账）")
    p.set_defaults(func=cmd_set_approval_policy)

    p = sub.add_parser("export-project",
                       help="导出项目包 .sfproj.json（默认 content，--scope full 连历史）")
    p.add_argument("--out", default="", help="输出文件；省略则打印到 stdout")
    p.add_argument("--scope", default="content", choices=sorted(B.SCOPES),
                   help="content=可复用内容（默认）；full=含 pending/tasks/reports/ledger")
    p.set_defaults(func=cmd_export_project)

    p = sub.add_parser("import-project",
                       help="导入项目包为新项目（不覆盖已有项目；--file 省略读 stdin）")
    p.add_argument("--name", required=True, help="导入后的项目名")
    p.add_argument("--file", default="", help="项目包路径；- 或省略则读 stdin")
    p.add_argument("--json", default="", help="直接给项目包 JSON 文本（MCP/HTTP 通道用）")
    p.set_defaults(func=cmd_import_project)

    args = ap.parse_args()
    # 全局命令（不针对单个项目）不需要项目存在
    if args.cmd in ("projects", "new-project", "delete-project", "rename-project",
                    "import-project", "contract", "enums"):
        args.func(args)
        return
    proj = get_project(args.project)
    args.func(proj, args)


if __name__ == "__main__":
    main()