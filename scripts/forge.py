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
import hashlib
import math
import os
import json
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - 非 POSIX 平台退化为进程内锁
    fcntl = None

sys.path.insert(0, str(Path(__file__).resolve().parent))
import contract as C  # noqa: E402  单点契约（枚举/错误码/状态机/能力矩阵）
import paths  # noqa: E402  数据根解析（SF_PROJECTS_DIR，测试隔离用）
import policy as P  # noqa: E402  项目级审批策略（assisted 模式的自动生效判定）
import bundle as B  # noqa: E402  项目包导入导出（.sfproj.json）
import clock  # noqa: E402  当前时间单点（SF_NOW 可冻结）
import assertion as AS  # noqa: E402  判据可执行断言（零依赖小 DSL）
import prompts as PR  # noqa: E402  角色提示词（覆盖与正文指纹，巡检用）

ROOT = paths.ROOT
PROJECTS_DIR = paths.projects_dir()
DEFAULT_PROJECT = "default"

REQUIRED_FIELDS = ["id", "persona_anchor", "task", "expected_outcome",
                   "failure_modes", "acceptance_ref", "status"]
SCENARIO_STATUSES = ["candidate", "active", "covered", "deprecated"]
PR_OPS = ["new_scenario", "append_failure_mode", "update_scenario",
          "delete_scenario", "status_change", "merge", "deprecate",
          # v0.33.0：收敛建议也走提案，门控对象从"资产该不该进库"扩到"这版资产够不够好"
          "converge"]
# update_scenario 允许修改的字段（id/status 不可改：id 永不复用，状态走 status_change）
UPDATABLE_FIELDS = ["task", "expected_outcome", "failure_modes",
                    "acceptance_ref", "persona_anchor", "task_axis", "thresholds"]
# 场景卡阈值（题面参数，不是判据）：键白名单 + 数值约束，由 _check_thresholds 校验
THRESHOLD_KEYS = ("max_steps", "max_elapsed_s")
PR_ID_RE = re.compile(r"^PR-(\d{4})\.json$")

# ---------------------------------------------------------------- 摩擦指标常量
FRICTION_DEFAULT_DAYS = 30
OFFBOOK_GRACE_SECONDS = 300             # 绕行巡检 grace 窗口（秒）
OFFBOOK_STATE_VERSION = 1
EVENTS_MAX_BYTES = 64 * 1024 * 1024     # 与 server 事件归档单日分片上限一致
CONTRACT_TOOL_NAMES = {"sf_contract", "/api/contract", "contract"}
# 会改业务数据的工具（成功调用才计入写调用；智能体写工具 + 人/管理写端点）
WRITE_TOOLS = {
    "sf_propose", "sf_add_persona", "sf_update_persona", "sf_set_grid",
    "sf_init_rubric", "sf_build_suite", "sf_custom_suite", "sf_close_suite",
    "sf_derive", "sf_demand_status", "sf_report",
    "sf_approve", "sf_reject", "sf_delete_persona", "sf_delete_demand",
    "sf_delete_project", "sf_new_project", "sf_rename_project",
    "sf_import_project", "sf_set_approval_policy",
    "sf_bench_run", "sf_bench_score",
}
_EVENTS_THREAD_LOCK = threading.Lock()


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
    def is_bench_snapshot(self):
        """是否位于 `_benches/` 下的标尺卷只读快照项目。"""
        if self.name.startswith(("_benches/", "_benches\\")):
            return True
        try:
            root = self.root.resolve()
            bdir = paths.benches_dir().resolve()
            return root != bdir and bdir in root.parents
        except OSError:
            return False

    @property
    def exists(self):
        if self.is_bench_snapshot:
            return self.root.is_dir() and self.grid.exists()
        return (not self.name.startswith(("_", "."))
                and self.root.is_dir() and self.grid.exists())


def list_projects():
    """只列真实项目目录：含 grid.json 且排除 _ / . 前缀的内部/暂存目录。"""
    if not PROJECTS_DIR.is_dir():
        return []
    return sorted(
        p.name for p in PROJECTS_DIR.iterdir()
        if p.is_dir() and not p.name.startswith(("_", "."))
        and (p / "grid.json").is_file()
    )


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
    if not name or name.startswith(("_", ".")) or "/" in name or "\\" in name:
        die(f"项目名不能以 _ / . 开头或包含路径分隔符：{name!r}", "VALIDATION")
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
    return clock.now().isoformat(timespec="seconds")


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
    allowed = ("actor_type", "actor_id", "actor_name", "run_id", "via",
               "strategy_version", "actor_role")
    return {k: v for k, v in ctx.items() if k in allowed and v not in (None, "")}


def _prompt_stamp(proj, ctx):
    """支撑内容戳：按执行者角色取该项目生效的提示词版本（项目覆盖优先）。

    取不到（无角色/未知角色/文件损坏）时返回空 dict——台账照写，不抛错，
    不让支撑内容的元数据故障阻断业务写库。"""
    role = (ctx or {}).get("actor_role")
    if not role:
        return {}
    try:
        import prompts as PR
        info = PR.get_prompt(role, proj.name)
    except Exception:
        return {}
    md = info.get("md") or ""
    return {"prompt_role": info.get("role"), "prompt_version": info.get("version"),
            "prompt_source": info.get("source"),
            # 内容指纹：版本号相同而正文变化（如内置默认随代码更新）时可被识别
            "prompt_sig": hashlib.sha256(md.encode("utf-8")).hexdigest()[:12] if md else None}


def apply_actor(rec):
    """把执行者上下文并入提案/报告等记录（展示优先 actor_name，保留原有兼容字段）。"""
    ctx = actor_context()
    if ctx:
        rec.update(ctx)
    return rec


def append_ledger(proj, entry):
    """追加台账（append-only）并为条目分配 event_id（LE-序号），返回该条目。

    若环境注入了执行者上下文（SF_ACTOR_JSON，由 server 鉴权层产生），
    自动并入 actor_* / run_id / via 字段；CLI 直跑无上下文时不写。
    智能体条目另盖支撑内容戳（prompt_role/prompt_version/prompt_source），
    供 friction 按提示词版本归因入口误用与错误率。"""
    ctx = actor_context()
    if ctx:
        proc = {k: v for k, v in ctx.items() if k not in entry or not entry.get(k)}
        if proc:
            entry.update(proc)
        for k, v in _prompt_stamp(proj, ctx).items():
            if k not in entry or entry.get(k) in (None, ""):
                entry[k] = v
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
    today = clock.now().strftime("%Y-%m-%d")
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

# CANARY-03：失败模式必须是「可观察的失败现象」，拒绝结论式/结果式表述
# （如「预期结果未达成」「任务失败」「体验不好」——它们复述结果而非描述卡点）。
_FAILURE_MODE_RESULT_PATTERNS = [
    re.compile(r"(?:未|没|没有|不)(?:能)?(?:达成|达到|满足|符合|实现|完成)\s*"
               r"(?:预期|要求|目标|结果)"),
    re.compile(r"(?:预期|要求|目标|结果)\s*(?:未|没|没有|不)(?:能)?"
               r"(?:达成|达到|满足|符合|实现|完成)"),
    re.compile(r"^(?:预期结果|预期|任务|操作|功能|结果|流程|系统|需求)\s*"
               r"(?:失败|不成功|未成功)$"),
    re.compile(r"^(?:体验|感受|结果|效果)(?:不好|不佳|不理想|差|失败)$"),
    re.compile(r"^(?:任务|操作|功能|结果)?不成功$"),
]


def _failure_mode_is_result_style(text):
    """判断失败模式是否写成了结论/结果描述（而非可观察失败现象）。"""
    if not isinstance(text, str):
        return False
    s = text.strip()
    if not s:
        return False
    return any(p.search(s) for p in _FAILURE_MODE_RESULT_PATTERNS)


def _check_thresholds(value, where):
    """场景卡 thresholds 校验：白名单键 + 非负数值。返回错误描述或 None。"""
    if not isinstance(value, dict):
        return f"{where} 必须是对象（如 {{\"max_steps\": 12}}）"
    bad = [k for k in value if k not in THRESHOLD_KEYS]
    if bad:
        return f"{where} 含未知阈值键 {bad}（仅支持 {list(THRESHOLD_KEYS)}）"
    for k, v in value.items():
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
            return f"{where}.{k} 必须是非负数值，收到 {v!r}"
    return None


def _check_failure_modes(failure_modes, field="failure_modes"):
    """提案校验：拒绝结论式/结果式 failure_modes，给出可解释的修正提示。"""
    if not isinstance(failure_modes, list):
        return
    for idx, fm in enumerate(failure_modes):
        if _failure_mode_is_result_style(fm):
            die(f"{field}[{idx}] 写成了结论/结果描述（{fm!r}），"
                "请改为可复现动作或可观察的失败现象（如“保存后刷新丢失草稿”）",
                "VALIDATION",
                {"field": field, "index": idx, "value": fm,
                 "rule": "failure_mode_must_describe_phenomenon",
                 "hint": "描述用户会观察到的失败现象，不要写“预期结果未达成/任务失败”这类结论"})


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
        _check_failure_modes(sc.get("failure_modes"), "scenario.failure_modes")
        if "thresholds" in sc:
            terrh = _check_thresholds(sc.get("thresholds"), "scenario.thresholds")
            if terrh:
                die(terrh, "VALIDATION", {"field": ["thresholds"]})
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
        _check_failure_modes([fm], "failure_mode")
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
        if "failure_modes" in changes:
            _check_failure_modes(changes.get("failure_modes"), "changes.failure_modes")
        if "thresholds" in changes:
            terrh = _check_thresholds(changes.get("thresholds"), "changes.thresholds")
            if terrh:
                die(terrh, "VALIDATION", {"field": ["thresholds"]})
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
    elif op == "converge":
        # 收敛建议：把 bench-trend 的判定变成一条待人批准的提案；批准只写守护状态，
        # 不碰活库场景/画像/判据（活库写入仍只有人批准与项目授权自动两条路）。
        bench_id = str(payload.get("bench") or payload.get("bench_id") or "").strip()
        if not bench_id:
            die("converge 需要 bench（标尺卷编号）", "MISSING_FIELD", {"missing": ["bench"]})
        manifest_path = paths.project_bench_dir(proj.name) / f"{bench_id}.json"
        if not manifest_path.is_file():
            die(f"标尺卷 {bench_id} 不存在", "NOT_FOUND", {"bench": bench_id})
        mode = str(payload.get("mode") or "").strip()
        if mode not in ("guarded", "training"):
            die("converge 的 mode 须为 guarded（转守护）或 training（继续训练）",
                "VALIDATION", {"field": "mode", "value": mode})
        basis = str(payload.get("basis") or "").strip()
        if not basis:
            die("converge 需要 basis（依据：收敛窗口/极差/唤醒事件，引用 trend 输出）",
                "MISSING_FIELD", {"missing": ["basis"]})
        pr = {
            "pr_id": next_pr_id(proj),
            "op": op,
            "proposed_at": now_iso(),
            "proposed_by": payload.get("proposed_by", "agent"),
            "bench": bench_id,
            "mode": mode,
            "basis": basis,
            "strategy_version": str(payload.get("strategy_version") or "").strip() or None,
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

    date = clock.now().strftime("%Y%m%d")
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
    # 标尺卷生成的场景集：成员卡取冻结快照，不取活库（否则卷冻结后改卡会改变判分口径）
    snapshot = None
    if suite.get("build_mode") == "bench" and suite.get("bench_ref"):
        snapshot = paths.bench_snapshot_dir(suite["bench_ref"], proj.name)
    scenarios = []
    for m in suite.get("members", []):
        sid = m["scenario_id"]
        sc = None
        if snapshot is not None:
            try:
                sc = _read_snapshot_scenario(snapshot, sid)
            except SystemExit:
                sc = None
        if sc is None:
            sc = read_scenario(proj, sid)
        if sc is None:
            print(f"[警告] 成员 {sid} 已不在活库，跳过", file=sys.stderr)
            continue
        snap = {
            "scenario_id": sid,
            "persona_anchor": sc.get("persona_anchor"),
            "task": sc.get("task"),
            "constraints": sc.get("failure_modes", []),
            "expected_outcome": sc.get("expected_outcome"),
            "acceptance_ref": sc.get("acceptance_ref"),
        }
        # 判分输入随卷冻结：题面阈值一并固化，report 不再回读活库
        if isinstance(sc.get("thresholds"), dict) and sc["thresholds"]:
            snap["thresholds"] = sc["thresholds"]
        scenarios.append(snap)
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
        now_ts = clock.now().timestamp()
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
    date = clock.now().strftime("%Y%m%d")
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


def _with_thresholds(observed, scenario):
    """把场景卡题面阈值投影到观测的 expect.*，供断言的 limit_path 取用。

    只在场景卡声明了 thresholds 时注入，深拷贝后返回——原始 observed 一字节不改
    （report 剥离 observed 只留台账，注入值属于判分视图，不写成评估方给的观测）。
    """
    if not isinstance(observed, dict):
        return observed
    th = (scenario or {}).get("thresholds")
    if not isinstance(th, dict) or not th:
        return observed
    out = json.loads(json.dumps(observed, ensure_ascii=False))
    expect = out.get("expect")
    if not isinstance(expect, dict):
        expect = {}
    for k, v in th.items():
        expect.setdefault(k, v)
    out["expect"] = expect
    return out


def _machine_checks(proj, evals, frozen=None):
    """执行判据集里声明的可执行断言（判据可执行的第一跳）。

    frozen: {scenario_id: {acceptance_ref, thresholds}}——需求卡派生时冻结的判分输入。
    给了就用它，不回读活库：卷冻结后改活库卡（阈值/判据引用）不得改变已派生的判分口径。

    只对「场景卡 acceptance_ref 指向的维度带了 asserts」的行做机检：
      - 断言写法非法（validate）或恒真空转（is_vacuous，整组+逐条）→ 结构化 VALIDATION 拒收；
      - 评估未提供 observed（观测）→ 记 no_observation（诚实缺口，不算通过）；
      - 提供了 observed → 跑断言，全组 AND，字段缺失即不通过。
    对照信号 divergence：机器判不通过、但人给的总分已过 pass_rule.min_total。
    这类分歧是「考卷比人严」或「人放水」的唯一客观线索，必须单独列出而不是并进均分。
    """
    checks, divergence, unobserved = {}, [], []
    inv_checks, inv_unobserved = {}, []
    dims_with_asserts = dims_checked = 0
    inv_applicable = inv_checked = inv_failed = 0
    rubric_cache, inv_cache = {}, {}
    for e in evals:
        sid = e.get("scenario_id", "")
        sc = (frozen or {}).get(sid)
        if not isinstance(sc, dict):
            sc = read_scenario(proj, sid) or {}
        ref = sc.get("acceptance_ref", "")
        if "#" not in ref:
            continue
        ver, dim = ref.split("#", 1)
        if ver not in rubric_cache:
            rubric_cache[ver] = load_rubric(proj, ver) or {}
            inv_raw = (rubric_cache[ver].get("invariants")) or []
            inv_errs = AS.validate(inv_raw) if inv_raw else []
            if inv_errs:
                die(f"判据集 {ver} 的 invariants 写法非法：{inv_errs[0]}", "VALIDATION",
                    {"rubric_ref": ver, "errors": inv_errs})
            if inv_raw and AS.is_vacuous(inv_raw)[0]:
                die(f"判据集 {ver} 的 invariants 恒真（空转）：等于没写基线判据", "VALIDATION",
                    {"rubric_ref": ver, "reason": "vacuous_asserts"})
            inv_cache[ver] = inv_raw
        rubric = rubric_cache[ver]
        invariants = inv_cache[ver]
        obs_any = e.get("observed")
        if invariants:
            inv_applicable += 1
            if not isinstance(obs_any, dict):
                inv_checks[sid] = {"rubric_ref": f"{ver}#invariants",
                                   "status": "no_observation"}
                inv_unobserved.append(sid)
            else:
                ires = AS.check(invariants, _with_thresholds(obs_any, sc))
                inv_checked += 1
                inv_failed += 0 if ires["ok"] else 1
                inv_checks[sid] = {"rubric_ref": f"{ver}#invariants", "status": "checked",
                                   "ok": ires["ok"], "failed": ires["failed"]}
                min_total0 = ((rubric.get("pass_rule") or {}).get("min_total"))
                total0 = e.get("total")
                if (not ires["ok"] and isinstance(min_total0, (int, float))
                        and isinstance(total0, (int, float)) and total0 >= min_total0):
                    divergence.append({"scenario_id": sid,
                                       "rubric_ref": f"{ver}#invariants",
                                       "scope": "invariant",
                                       "human_total": total0, "pass_line": min_total0,
                                       "machine_failed": len(ires["failed"])})
        row = (rubric.get("dimensions") or {}).get(dim) or {}
        asserts = row.get("asserts")
        if not asserts:
            continue
        errors = AS.validate(asserts)
        if errors:
            die(f"场景 {sid} 的判据 {ref} 断言写法非法：{errors[0]}", "VALIDATION",
                {"scenario_id": sid, "rubric_ref": ref, "errors": errors})
        vacuous, vacuous_detail = AS.is_vacuous(asserts)
        if vacuous:
            die(f"场景 {sid} 的判据 {ref} 断言恒真（空转）：{vacuous_detail.get('reason')}",
                "VALIDATION",
                {"scenario_id": sid, "rubric_ref": ref, "reason": "vacuous_asserts",
                 "vacuous": True, "errors": [vacuous_detail.get("reason")],
                 "detail": vacuous_detail})
        dims_with_asserts += 1
        obs = e.get("observed")
        if not isinstance(obs, dict):
            checks[sid] = {"rubric_ref": ref, "status": "no_observation"}
            unobserved.append(sid)
            continue
        obs = _with_thresholds(obs, sc)
        res = AS.check(asserts, obs)
        dims_checked += 1
        checks[sid] = {"rubric_ref": ref, "status": "checked",
                       "ok": res["ok"], "failed": res["failed"]}
        min_total = ((rubric.get("pass_rule") or {}).get("min_total"))
        total = e.get("total")
        if (not res["ok"] and isinstance(min_total, (int, float))
                and isinstance(total, (int, float)) and total >= min_total):
            divergence.append({"scenario_id": sid, "rubric_ref": ref,
                               "scope": "dimension",
                               "human_total": total, "pass_line": min_total,
                               "machine_failed": len(res["failed"])})
    pct = round(100 * dims_checked / dims_with_asserts, 1) if dims_with_asserts else None
    return {"checks": checks, "divergence": divergence,
            "invariants": inv_checks,
            "invariant_summary": {"applicable": inv_applicable, "checked": inv_checked,
                                  "failed": inv_failed,
                                  "pct": (round(100 * inv_checked / inv_applicable, 1)
                                          if inv_applicable else None),
                                  "unobserved": inv_unobserved,
                                  "note": "基线不变量：每份报告都跑，与场景引用哪个维度无关"},
            "coverage": {"dims_with_asserts": dims_with_asserts,
                         "dims_checked": dims_checked, "pct": pct,
                         "unobserved": unobserved}}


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
        # 报告坐标：仅取服务端注入的执行者上下文（SF_ACTOR_JSON），
        # 不信任 report 载荷/evidence 里的 actor 或 strategy_version，防止评估者伪造。
        ctx = actor_context() or {}
        injected_actor = ctx.get("actor_name") or ctx.get("actor_id")
        actor = injected_actor or args.actor or "evaluator"
        raw_sv = ctx.get("strategy_version")
        if raw_sv is not None and not isinstance(raw_sv, str):
            die("strategy_version 须为字符串或 null", "VALIDATION")
        strategy_version = (raw_sv or "").strip() or None
        raw_bench = getattr(args, "bench_ref", "") or ""
        if not raw_bench and isinstance(evidence, dict):
            raw_bench = evidence.get("bench_ref") or ""
        if raw_bench and not isinstance(raw_bench, str):
            die("bench_ref 须为字符串", "VALIDATION")
        bench_ref = (raw_bench or "").strip() or None
        if bench_ref and not strategy_version:
            die("bench 报告缺少 strategy_version（由令牌映射注入，不由评估者自报）",
                "VALIDATION", {"bench_ref": bench_ref, "missing": ["strategy_version"]})
        # 报告归档：同卡重评覆盖，保留最近一次
        proj.reports.mkdir(parents=True, exist_ok=True)
        report_id = f"RPT-{args.demand}"
        totals = [e.get("total") for e in evals if isinstance(e.get("total"), (int, float))]
        avg_total = round(sum(totals) / len(totals), 2) if totals else None
        failed = [e.get("scenario_id") for e in evals if e.get("failure_levels")]
        report = {
            "report_id": report_id, "demand_id": args.demand,
            "suite_id": card.get("suite_id"), "actor": actor,
            "bench_ref": bench_ref, "strategy_version": strategy_version,
            "evaluated_at": now_iso(),
            "scenario_evals": [
                {k: e.get(k) for k in ("scenario_id", "scores", "total",
                                        "failure_levels", "summary")}
                for e in evals],
            "avg_total": avg_total, "failed_scenarios": failed,
            "summary": evidence.get("summary", ""),
        }
        frozen = {item.get("scenario_id"): item for item in card.get("scenarios", [])
                  if isinstance(item, dict) and item.get("scenario_id")}
        mc = _machine_checks(proj, evals, frozen)
        report["machine_checks"] = mc["checks"]
        report["machine_coverage"] = mc["coverage"]
        report["machine_invariants"] = mc["invariants"]
        report["machine_invariant_summary"] = mc["invariant_summary"]
        report["machine_divergence"] = mc["divergence"]
        saved_report = apply_actor(report)
        saved_report["strategy_version"] = strategy_version
        saved_report["bench_ref"] = bench_ref
        dump_json(proj.reports / f"{report_id}.json", saved_report)
        # 报告即流转：delivered → evaluated（重评仅覆盖报告）
        if cur == "delivered":
            card["status"] = "evaluated"
            card.setdefault("history", []).append(
                {"ts": now_iso(), "from": "delivered", "to": "evaluated",
                 "actor": actor, "via": "report",
                 **{k: v for k, v in ctx.items()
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
                          "bench_ref": bench_ref,
                          "strategy_version": strategy_version,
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
    elif op == "converge":
        bench_id = str(pr.get("bench") or "").strip()
        manifest_path = paths.project_bench_dir(proj.name) / f"{bench_id}.json"
        if not manifest_path.is_file():
            die(f"标尺卷 {bench_id} 不存在", "NOT_FOUND", {"bench": bench_id})
        gate_file = paths.project_bench_dir(proj.name) / f"{bench_id}.gate.json"
        prev = {}
        if gate_file.is_file():
            try:
                prev = load_json(gate_file) or {}
            except (OSError, json.JSONDecodeError):
                prev = {}
        gate = {
            "bench_ref": bench_id,
            "mode": pr.get("mode"),
            "strategy_version": pr.get("strategy_version"),
            "basis": pr.get("basis", ""),
            "decided_at": now_iso(),
            "decided_by": approval,
            "pr_id": pr.get("pr_id"),
            "previous": {k: prev.get(k) for k in ("mode", "strategy_version", "decided_at")}
            if prev else None,
        }
        dump_json(gate_file, gate)
        ev = append_ledger(proj, {"ts": now_iso(), "op": "converge_decided",
                                  "bench_ref": bench_id,
                                  "mode": gate["mode"],
                                  "strategy_version": gate["strategy_version"],
                                  "reason": pr.get("basis", ""),
                                  "pr_id": pr.get("pr_id"), "approval": approval})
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


RUBRIC_VERSION_RE = re.compile(r"^rubric-v\d+$")


def _validate_rubric_version(raw, field):
    """判据集版本号校验（必须形如 rubric-vN，且不得含路径分隔符）。"""
    version = str(raw or "").strip()
    if not version:
        die(f"init-rubric 需要 --{field}（如 rubric-v1 / rubric-v2）",
            "MISSING_FIELD", {"missing": [field]})
    if not RUBRIC_VERSION_RE.match(version):
        die(f"{field} 须形如 rubric-vN（如 rubric-v1 / rubric-v2）", "VALIDATION",
            {"field": field, "value": version})
    return version


def cmd_init_rubric(proj, args):
    """受审计的判据集初始化/复制（设计第 6 节，评估智能体可读）。

    --version 必填且不得与已有判据集重名（重名 CONFLICT 绝不覆盖）；
    --from 缺省 rubric-v1，原样复制来源结构（仅把 version 改为目标版本），
    来源文件只读不改；目标 rubric-v1 且来源缺省时使用内置默认模板。
    写入目标文件并追加台账（rubric_version/source_rubric 留痕）。
    """
    version = _validate_rubric_version(getattr(args, "version", ""), "version")
    from_version = _validate_rubric_version(
        getattr(args, "from_version", "") or "rubric-v1", "from")
    target = proj.rubrics / f"{version}.json"
    if target.exists():
        die(f"判据集 {version} 已存在；重名不得覆盖，请使用新的 version（如 rubric-v2）",
            "CONFLICT", {"version": version, "existing": f"rubrics/{version}.json"})
    if version == "rubric-v1" and from_version == "rubric-v1":
        source_kind = "builtin"
        source_obj = json.loads(json.dumps(DEFAULT_RUBRIC_V1, ensure_ascii=False))
    else:
        src = proj.rubrics / f"{from_version}.json"
        if not src.exists():
            die(f"来源判据集 {from_version} 不存在（先 init-rubric --version {from_version}）",
                "NOT_FOUND", {"from": from_version})
        try:
            source_bytes = src.read_bytes()
            source_obj = json.loads(source_bytes.decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
            die(f"来源判据集 {from_version} 读取失败：{e}", "VALIDATION",
                {"from": from_version})
        if not isinstance(source_obj, dict):
            die(f"来源判据集 {from_version} 不是 JSON 对象", "VALIDATION",
                {"from": from_version})
        source_kind = from_version
    new_obj = dict(source_obj)
    new_obj["version"] = version
    proj.rubrics.mkdir(exist_ok=True)
    dump_json(target, new_obj)
    ev = append_ledger(proj, {"ts": now_iso(), "op": "updated", "scenario_id": "",
                              "reason": f"init {version} from {source_kind}",
                              "evidence_ref": f"rubrics/{version}.json",
                              "rubric_version": version,
                              "source_rubric": source_kind})
    print(json.dumps({"ok": True, "project": proj.name, "version": version,
                      "created": True, "source": source_kind, "from": source_kind,
                      "ledger_event": ev["event_id"]}, ensure_ascii=False))


def rubric_machine_coverage(rubric):
    """判据机检覆盖：有合法且非恒真 asserts 的维度占比。

    返回 {"dimensions": {D1: {...}}, "machine_checkable_pct": 40.0}。
    无判据集返回 None（未初始化不虚报）。
    """
    dims = (rubric or {}).get("dimensions") or {}
    if not dims:
        return None
    detail, ok, judged, human_only = {}, 0, 0, 0
    for name, dim in dims.items():
        dim = dim or {}
        if dim.get("human_only") is True:
            # 有意不机检（如“心智负担”这类只能人判的维度）：单列，不进分母
            human_only += 1
            detail[name] = {"assertable": False, "asserts": len(dim.get("asserts") or []),
                            "human_only": True,
                            "reason": dim.get("human_only_reason") or "声明为人工判读"}
            continue
        judged += 1
        asserts = dim.get("asserts")
        if not asserts:
            detail[name] = {"assertable": False, "asserts": 0,
                            "human_only": False, "reason": "无可执行断言"}
            continue
        errors = AS.validate(asserts)
        vacuous, _ = AS.is_vacuous(asserts) if not errors else (False, {})
        usable = not errors and not vacuous
        ok += 1 if usable else 0
        detail[name] = {"assertable": usable, "asserts": len(asserts),
                        "human_only": False, "validate_errors": errors,
                        "vacuous": vacuous}
    inv = (rubric or {}).get("invariants") or []
    inv_info = {"count": len(inv), "usable": False}
    if inv:
        inv_errs = AS.validate(inv)
        inv_vacuous = AS.is_vacuous(inv)[0] if not inv_errs else False
        inv_info.update({"usable": not inv_errs and not inv_vacuous,
                         "validate_errors": inv_errs, "vacuous": inv_vacuous})
    return {"dimensions": detail,
            "judged_dimensions": judged, "human_only_dimensions": human_only,
            "machine_checkable_pct": round(100 * ok / judged, 1) if judged else None,
            "invariants": inv_info}


def cmd_rubrics(proj, _args):
    """列出项目内全部判据集及全文（评分维度/通过规则/失败分级）——评估前先看它。"""
    versions = []
    for p in sorted(proj.rubrics.glob("rubric-v*.json")):
        versions.append(load_json(p))
    print(json.dumps({"project": proj.name, "count": len(versions),
                      "rubrics": versions,
                      "machine_check": {r.get("version"): rubric_machine_coverage(r)
                                        for r in versions}},
                     ensure_ascii=False, indent=2))


def cmd_rubric_retarget(proj, args):
    """人专属：把场景卡的 acceptance_ref 从旧判据集批量迁到新判据集（维度号不变）。

    判据集升版（rubric-vN → vN+1）后，场景卡仍指向旧版会让新断言不生效；逐张手改
    20 张卡既慢又容易漏。本命令只做一件事：把 `旧#Dn` 换成 `新#Dn`，其余字段一字不动。
    写库不新开通道——每张卡生成一条 update_scenario 提案并立即以人的名义批准，
    与 approve 共用 apply_proposal 与台账；缺 --confirm 只打印将改动的清单。
    """
    from_version = _validate_rubric_version(getattr(args, "from_version", ""), "from")
    to_version = _validate_rubric_version(getattr(args, "to_version", ""), "to")
    if from_version == to_version:
        die("--from 与 --to 不能相同", "VALIDATION")
    src = proj.rubrics / f"{from_version}.json"
    dst = proj.rubrics / f"{to_version}.json"
    for path, label in ((src, from_version), (dst, to_version)):
        if not path.exists():
            die(f"判据集 {label} 不存在（先 init-rubric --version {label}）",
                "NOT_FOUND", {"rubric": label})
    target_dims = (load_json(dst).get("dimensions") or {})
    plan, missing_dims = [], set()
    for sid in list_scenario_ids(proj):
        sc = read_scenario(proj, sid)
        if not sc:
            continue
        ref = sc.get("acceptance_ref", "") or ""
        prefix = f"{from_version}#"
        if not ref.startswith(prefix):
            continue
        dim = ref[len(prefix):]
        if dim not in target_dims:
            missing_dims.add(dim)
            continue
        plan.append({"scenario_id": sid, "from": ref, "to": f"{to_version}#{dim}"})
    if missing_dims:
        die(f"目标判据集缺维度 {sorted(missing_dims)}，拒绝迁移（先补齐 v 版维度）",
            "VALIDATION", {"missing_dimensions": sorted(missing_dims)})
    if not plan:
        print(json.dumps({"ok": True, "project": proj.name, "from": from_version,
                          "to": to_version, "changes": [], "count": 0,
                          "note": f"没有场景引用 {from_version}"}, ensure_ascii=False))
        return
    if not getattr(args, "confirm", False):
        print(json.dumps({"ok": True, "dry_run": True, "project": proj.name,
                          "from": from_version, "to": to_version, "count": len(plan),
                          "changes": plan,
                          "note": "只列清单未落库；加 --confirm 才改活库"},
                         ensure_ascii=False))
        return
    applied = []
    for item in plan:
        pr_id = next_pr_id(proj)
        pr = {"pr_id": pr_id, "op": "update_scenario", "scenario_id": item["scenario_id"],
              "changes": {"acceptance_ref": item["to"]},
              "reason": f"rubric retarget {from_version} -> {to_version}",
              "status": "pending", "created_at": now_iso()}
        dump_json(proj.pending / f"{pr_id}.json", pr)
        ev = apply_proposal(proj, pr, approval="human")
        pr["status"] = "approved"
        pr["approved_at"] = now_iso()
        pr["approved_by"] = "human:rubric-retarget"
        dump_json(proj.pending / f"{pr_id}.json", pr)
        applied.append({"scenario_id": item["scenario_id"], "ref": item["to"],
                        "pr_id": pr_id,
                        "ledger_event": ev["event_id"] if ev else ""})
    print(json.dumps({"ok": True, "project": proj.name, "from": from_version,
                      "to": to_version, "count": len(applied), "applied": applied},
                     ensure_ascii=False))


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
        rpt = _report_full(load_json(rpt_path))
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


def _report_summary(r):
    """报告摘要行（列表/需求卡内嵌共用）；旧报告缺坐标字段时以 None 兼容。"""
    return {
        "report_id": r.get("report_id"), "demand_id": r.get("demand_id"),
        "suite_id": r.get("suite_id"),
        "bench_ref": r.get("bench_ref"),
        "strategy_version": r.get("strategy_version"),
        "evaluated": len(r.get("scenario_evals", [])),
        "avg_total": r.get("avg_total"),
        "failed_scenarios": r.get("failed_scenarios", []),
        "machine_coverage": r.get("machine_coverage"),
        "machine_invariant_summary": r.get("machine_invariant_summary"),
        "machine_divergence": len(r.get("machine_divergence") or []),
        "summary": r.get("summary", ""),
        "actor": r.get("actor"), "evaluated_at": r.get("evaluated_at")}


def _report_full(r):
    """单报告全文视读（不写盘）；旧报告缺坐标字段时以 None 兼容。"""
    view = dict(r)
    view.setdefault("bench_ref", None)
    view.setdefault("strategy_version", None)
    return view


def cmd_list_demands(proj, args):
    """列出需求卡（一卷一卡；控制台 demands 视图数据源），按 demand_id 倒序并支持 limit/offset 分页；
    每条内嵌对应归档报告摘要（report 为 null 表示未评估），前端无需再全量拉 /api/reports。"""
    reports_by_demand = {}
    for rp in sorted(proj.reports.glob("RPT-*.json")):
        r = load_json(rp)
        dm = r.get("demand_id")
        if dm:
            reports_by_demand[dm] = _report_summary(r)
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
                print(json.dumps({"project": proj.name, "report": _report_full(r)},
                                 ensure_ascii=False, indent=2))
                return
            continue
        items.append(_report_summary(r))
    if args.demand:
        die(f"需求卡 {args.demand} 没有归档报告（report --demand 产生）", "NOT_FOUND",
            {"demand": args.demand})
    lim, off = parse_pagination(getattr(args, "limit", None), getattr(args, "offset", 0))
    sel, total, count, off, lim, truncated = window(items, lim, off)
    print(json.dumps({"project": proj.name, "count": count, "total": total,
                      "offset": off, "limit": lim, "truncated": truncated,
                      "reports": sel}, ensure_ascii=False, indent=2))


# ---------------------------------------------------------------- 一致性巡检（缺口7）

# ---------------------------------------------------------------- 摩擦指标与绕行巡检

def _parse_event_ts(value):
    """解析事件/台账 ISO 时间；无时区按本地时区补齐，非法返回 None。"""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=clock.now().tzinfo)
    return dt


def _iter_event_file(path):
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(ev, dict):
            yield ev


def _iter_archived_events():
    """按时间正序读取旧版轮转日志与按日归档（只读，不触发清理）。"""
    for f in paths.legacy_events_files():
        yield from _iter_event_file(f)
    for f in paths.events_archive_files():
        yield from _iter_event_file(f)


def _is_suspect_offbook_event(ev):
    return ev.get("op") == "suspect_offbook" or ev.get("tool") == "suspect_offbook"


def _append_archive_event(ev):
    """写一条事件到按日归档（_events/YYYY-MM-DD[-NN].jsonl）。

    与 server._log_agent_event 同布局/同分片规则；摩擦巡检写 suspect_offbook 复用。
    不清理旧归档（清理由 server 读/写路径惰性执行），只做互斥追加。
    """
    try:
        dt = _parse_event_ts(ev.get("ts"))
        day = (dt.date() if dt else clock.now().date()).isoformat()
        line = (json.dumps(ev, ensure_ascii=False) + "\n").encode("utf-8")
        base = paths.events_dir()
        base.mkdir(parents=True, exist_ok=True)
        lock_path = paths.events_lock_file(base_dir=base)
        with _EVENTS_THREAD_LOCK:
            fh = None
            try:
                fh = open(lock_path, "a+", encoding="utf-8")
                if fcntl is not None:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                files = []
                try:
                    for p in base.iterdir():
                        parsed = paths.parse_events_filename(p.name)
                        if parsed and parsed[0] == day and p.is_file():
                            files.append((parsed[1], p))
                except OSError:
                    files = []
                if files:
                    shard, target = max(files, key=lambda item: item[0])
                else:
                    shard, target = 1, paths.events_day_file(day, 1, base_dir=base)
                try:
                    size = target.stat().st_size if target.exists() else 0
                except OSError:
                    size = 0
                if size > 0 and size + len(line) > EVENTS_MAX_BYTES:
                    shard += 1
                    target = paths.events_day_file(day, shard, base_dir=base)
                fd = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
                try:
                    view = memoryview(line)
                    while view:
                        written = os.write(fd, view)
                        view = view[written:]
                finally:
                    os.close(fd)
                return target
            finally:
                if fh is not None:
                    if fcntl is not None:
                        try:
                            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                        except OSError:
                            pass
                    try:
                        fh.close()
                    except OSError:
                        pass
    except OSError:
        return None


def _load_friction_state():
    p = paths.friction_state_file()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {}
    except (OSError, json.JSONDecodeError):
        data = {}
    if not isinstance(data.get("projects"), dict):
        data["projects"] = {}
    data["version"] = OFFBOOK_STATE_VERSION
    return data


def _save_friction_state(state):
    p = paths.friction_state_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".tmp-", suffix=".json")
    try:
        with open(fd, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
            f.write("\n")
        Path(tmp).replace(p)
    finally:
        if Path(tmp).exists():
            Path(tmp).unlink()


def _iter_business_files(proj):
    """只 stat 不读取文件内容：返回项目业务数据文件 (相对路径, mtime_ns, mtime_ts)。

    排除 _/. 前缀运行时目录与隐藏目录、隐藏文件、原子写 tmp 文件与目录项。
    """
    root = proj.root
    if not root.is_dir():
        return
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d for d in dirnames
            if not d.startswith(("_", ".")) and d not in ("_events", "_benches", "bench"))
        for name in sorted(filenames):
            if name.startswith(".") or ".tmp" in name or name.endswith(".lock"):
                continue
            p = Path(dirpath) / name
            try:
                st = p.stat()
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            rel = p.relative_to(root).as_posix()
            yield rel, st.st_mtime_ns, st.st_mtime


def _run_offbook_check(proj, events_all, ledger, grace_seconds, now):
    """显式绕行巡检：基线水位 + grace 窗口 + 合法写调用/台账匹配，不读业务文件内容。"""
    state = _load_friction_state()
    files = list(_iter_business_files(proj))
    now_ts = now.timestamp()
    now_text = now.isoformat(timespec="seconds")
    projects = state["projects"]
    proj_state = projects.get(proj.name)
    if not isinstance(proj_state, dict) or not isinstance(proj_state.get("files"), dict):
        projects[proj.name] = {
            "baseline_at": now_text,
            "checked_at": now_text,
            "files": {rel: int(mtime_ns) for rel, mtime_ns, _m in files},
        }
        _save_friction_state(state)
        return {
            "ran": True, "baseline": True, "baseline_established": True,
            "checked_files": len(files), "changed_files": 0,
            "within_grace": 0, "suspects": 0, "suspect_files": [],
            "appended_events": 0, "grace_seconds": grace_seconds,
            "baseline_at": now_text, "checked_at": now_text,
        }

    old_files = proj_state.get("files") or {}
    existing_checked = _parse_event_ts(proj_state.get("checked_at")
                                       or proj_state.get("baseline_at"))
    prev_checked_ts = existing_checked.timestamp() if existing_checked else None
    # 合法写活动时间戳：归档事件里的成功写调用（智能体/人审/管理端点）+ 台账条目（覆盖 CLI 写路径）
    write_times = []
    for ev in events_all:
        if not isinstance(ev, dict) or ev.get("project") != proj.name:
            continue
        if _is_suspect_offbook_event(ev) or ev.get("status") != "ok":
            continue
        if ev.get("tool") not in WRITE_TOOLS:
            continue
        ts = _parse_event_ts(ev.get("ts"))
        if ts:
            write_times.append(ts.timestamp())
    for entry in ledger:
        if not isinstance(entry, dict) or entry.get("op") == "suspect_offbook":
            continue
        ts = _parse_event_ts(entry.get("ts"))
        if ts:
            write_times.append(ts.timestamp())

    def matched_write(mtime_ts):
        near = max(float(grace_seconds), 60.0)
        for ts in write_times:
            if abs(ts - mtime_ts) <= near:
                return True
            # 上次巡检之后发生过合法写调用，也可解释本次期间的文件变更
            if prev_checked_ts is not None and (prev_checked_ts - 5.0) <= ts <= (now_ts + 5.0):
                return True
        return False

    new_files = {}
    suspicious = []
    changed = 0
    pending = 0
    for rel, mtime_ns, mtime_ts in files:
        old = old_files.get(rel)
        is_changed = old is None or int(old) != int(mtime_ns)
        if not is_changed:
            new_files[rel] = int(mtime_ns)
            continue
        changed += 1
        age = now_ts - mtime_ts
        if age < grace_seconds or age < 0:
            pending += 1
            if old is not None:
                new_files[rel] = int(old)
            continue
        if matched_write(mtime_ts):
            new_files[rel] = int(mtime_ns)
            continue
        suspicious.append({"file": rel, "mtime": datetime.fromtimestamp(
            mtime_ts).astimezone().isoformat(timespec="seconds"),
            "age_seconds": round(max(age, 0.0), 1)})
        new_files[rel] = int(mtime_ns)

    appended = 0
    for item in suspicious:
        ev = {
            "ts": now_text,
            "request_id": "offbook-" + uuid.uuid4().hex[:12],
            "agent_id": "friction-patrol",
            "agent_name": "friction-patrol",
            "role": "admin",
            "project": proj.name,
            "tool": "suspect_offbook",
            "op": "suspect_offbook",
            "group": "admin",
            "target": item["file"],
            "status": "ok",
            "error_code": None,
            "http_status": None,
            "duration_ms": 0,
            "run_id": None,
            "via": "friction",
            "client": f"friction/{C.VERSION}",
            "file": item["file"],
            "mtime": item["mtime"],
            "detail": "mtime changed without matching write call",
        }
        if _append_archive_event(ev) is not None:
            appended += 1

    proj_state["checked_at"] = now_text
    proj_state["files"] = new_files
    proj_state.setdefault("baseline_at", now_text)
    _save_friction_state(state)
    return {
        "ran": True, "baseline": False, "baseline_established": False,
        "checked_files": len(files), "changed_files": changed,
        "within_grace": pending, "suspects": len(suspicious),
        "suspect_files": [x["file"] for x in suspicious],
        "suspects_detail": suspicious,
        "appended_events": appended, "grace_seconds": grace_seconds,
        "baseline_at": proj_state.get("baseline_at"),
        "checked_at": now_text,
    }


def cmd_friction(proj, args):
    """四项摩擦指标聚合（默认 30 天窗口）；绕行巡检仅在显式 --check-offbook 时执行。"""
    raw_days = getattr(args, "days", FRICTION_DEFAULT_DAYS)
    if raw_days in (None, ""):
        raw_days = FRICTION_DEFAULT_DAYS
    try:
        if isinstance(raw_days, bool):
            raise ValueError
        days = int(str(raw_days).strip())
    except (TypeError, ValueError):
        die("days 须为正整数（天数）", "VALIDATION", {"field": "days"})
    if days <= 0:
        die("days 须为正整数（天数）", "VALIDATION", {"field": "days"})

    raw_grace = getattr(args, "grace_seconds", OFFBOOK_GRACE_SECONDS)
    if raw_grace in (None, ""):
        raw_grace = OFFBOOK_GRACE_SECONDS
    try:
        if isinstance(raw_grace, bool):
            raise ValueError
        grace_seconds = int(str(raw_grace).strip())
    except (TypeError, ValueError):
        die("grace_seconds 须为非负整数（秒）", "VALIDATION", {"field": "grace_seconds"})
    if grace_seconds < 0:
        die("grace_seconds 须为非负整数（秒）", "VALIDATION", {"field": "grace_seconds"})

    now = clock.now()
    cutoff = now - timedelta(days=days)
    events_all = list(_iter_archived_events())
    ledger = load_ledger(proj)
    offbook_check = None
    if getattr(args, "check_offbook", False):
        offbook_check = _run_offbook_check(proj, events_all, ledger, grace_seconds, now)
        # 巡检可能追加 suspect_offbook 事件：重读使当次聚合包含新事件
        events_all = list(_iter_archived_events())

    proj_events = []
    for ev in events_all:
        if not isinstance(ev, dict) or ev.get("project") != proj.name:
            continue
        ts = _parse_event_ts(ev.get("ts"))
        if ts is None:
            continue
        proj_events.append((ts, ev))
    window_events = [(ts, ev) for ts, ev in proj_events if ts >= cutoff]

    # ① 错误率 = (fail + denied) / calls（不含巡检自身写入的 suspect_offbook 事件）
    calls = failed = denied = ok_calls = 0
    for _ts, ev in window_events:
        if _is_suspect_offbook_event(ev):
            continue
        calls += 1
        status = ev.get("status")
        if status == "fail":
            failed += 1
        elif status == "denied":
            denied += 1
        else:
            ok_calls += 1
    error_rate = round((failed + denied) / calls, 4) if calls else 0.0

    # ② 调用密度 = 同一 run_id 内 calls ÷ 该 run_id 的台账业务事件数
    #    分母口径：同时间窗口内该 run_id 的全部台账条目；分母为 0 的 run 不参与聚合。
    run_calls = {}
    for _ts, ev in window_events:
        if _is_suspect_offbook_event(ev):
            continue
        rid = str(ev.get("run_id") or "").strip()
        if rid:
            run_calls[rid] = run_calls.get(rid, 0) + 1
    run_ledger = {}
    for entry in ledger:
        if not isinstance(entry, dict) or entry.get("op") == "suspect_offbook":
            continue
        ts = _parse_event_ts(entry.get("ts"))
        if ts is None or ts < cutoff:
            continue
        rid = str(entry.get("run_id") or "").strip()
        if rid:
            run_ledger[rid] = run_ledger.get(rid, 0) + 1
    qualifying = [rid for rid in run_calls if run_ledger.get(rid, 0) > 0]
    total_run_calls = sum(run_calls[rid] for rid in qualifying)
    total_run_ledger = sum(run_ledger[rid] for rid in qualifying)
    call_density = (round(total_run_calls / total_run_ledger, 4)
                    if total_run_ledger else 0.0)
    by_run = []
    for rid in sorted(run_calls):
        led_n = run_ledger.get(rid, 0)
        by_run.append({
            "run_id": rid, "calls": run_calls[rid], "ledger_events": led_n,
            "density": round(run_calls[rid] / led_n, 4) if led_n else None,
        })

    # ③ 自省返工率 = 「取全量契约后又按 endpoint= 单取」次数 ÷ 取契约次数
    contracts = [(ts, ev) for ts, ev in window_events
                 if str(ev.get("tool") or "") in CONTRACT_TOOL_NAMES
                 and not _is_suspect_offbook_event(ev)]
    contracts.sort(key=lambda item: item[0])
    full_contract_calls = endpoint_contract_calls = rework_calls = 0
    seen_full = {}
    for _ts, ev in contracts:
        endpoint = str(ev.get("endpoint") or "").strip()
        section = str(ev.get("section") or "").strip()
        key = (str(ev.get("run_id") or "").strip()
               or str(ev.get("agent_id") or "").strip() or "_")
        if endpoint:
            endpoint_contract_calls += 1
            if seen_full.get(key):
                rework_calls += 1
        elif section in ("", "all"):
            full_contract_calls += 1
            seen_full[key] = True
    contract_calls = len(contracts)
    rework_rate = round(rework_calls / contract_calls, 4) if contract_calls else 0.0

    # ④ 绕行率 = suspect_offbook 事件数 ÷ 成功写调用数（窗口口径）
    suspect_count = sum(1 for _ts, ev in window_events if _is_suspect_offbook_event(ev))
    write_calls = sum(
        1 for _ts, ev in window_events
        if not _is_suspect_offbook_event(ev)
        and ev.get("status") == "ok" and ev.get("tool") in WRITE_TOOLS)
    offbook_rate = round(suspect_count / write_calls, 4) if write_calls else 0.0

    metrics = {
        "error_rate": error_rate,
        "call_density": call_density,
        "rework_rate": rework_rate,
        "self_rework_rate": rework_rate,
        "offbook_rate": offbook_rate,
    }

    # ⑤ 按支撑内容版本归因（提示词版本 = 候选人的「作答须知」版本）
    # 分组键 (prompt_role, prompt_version)：无戳事件归 unknown 组，不算通过也照样计数。
    # 入口误用 = 每个 run 的首条调用失败（参数/用法没读懂，最典型的支撑内容缺口感）；
    # 一次成功率 = 首条调用即成功且该 run 内无失败（口径与 4.2 的「一次成功率」对齐）。
    ordered = sorted(window_events, key=lambda item: item[0])
    first_of_run, run_bucket = {}, {}
    buckets = {}
    for _ts, ev in ordered:
        if _is_suspect_offbook_event(ev):
            continue
        pv_raw = ev.get("prompt_version")
        pv = pv_raw if isinstance(pv_raw, int) and not isinstance(pv_raw, bool) else None
        role_raw = str(ev.get("prompt_role") or ev.get("role") or "").strip()
        key = role_raw or "-"
        bucket = buckets.setdefault(key, {"role": role_raw or None, "versions": {}})
        vb = bucket["versions"].setdefault(
            pv if pv is not None else "unknown",
            {"prompt_version": pv, "calls": 0, "ok": 0, "failed": 0, "denied": 0,
             "runs": set(), "entry_misuse": 0, "clean_runs": set(), "sigs": set()})
        if ev.get("prompt_sig"):
            vb["sigs"].add(str(ev["prompt_sig"]))
        vb["calls"] += 1
        status = ev.get("status")
        if status == "fail":
            vb["failed"] += 1
        elif status == "denied":
            vb["denied"] += 1
        else:
            vb["ok"] += 1
        rid = str(ev.get("run_id") or "").strip()
        if rid:
            vb["runs"].add(rid)
            if rid not in first_of_run:
                first_of_run[rid] = (key, pv if pv is not None else "unknown")
                if status not in ("ok",):
                    vb["entry_misuse"] += 1
                else:
                    vb["clean_runs"].add(rid)
            elif status != "ok":
                vb["clean_runs"].discard(rid)
    by_prompt_version = []
    for role_key in sorted(buckets):
        versions = buckets[role_key]["versions"]
        for ver_key in sorted(versions, key=lambda v: (isinstance(v, str), v if isinstance(v, int) else 0, str(v))):
            vb = versions[ver_key]
            calls_n, runs_n = vb["calls"], len(vb["runs"])
            by_prompt_version.append({
                "prompt_role": buckets[role_key]["role"],
                "prompt_version": vb["prompt_version"],
                # 同一版本号下若出现多个内容指纹，说明正文在版本号未变时被改过
                "prompt_sigs": sorted(vb["sigs"]),
                "calls": calls_n,
                "ok": vb["ok"],
                "failed": vb["failed"],
                "denied": vb["denied"],
                "error_rate": round((vb["failed"] + vb["denied"]) / calls_n, 4) if calls_n else 0.0,
                "runs": runs_n,
                "entry_misuse": vb["entry_misuse"],
                "entry_misuse_rate": round(vb["entry_misuse"] / runs_n, 4) if runs_n else 0.0,
                "first_pass_rate": round(len(vb["clean_runs"]) / runs_n, 4) if runs_n else 0.0,
            })
    out = {
        "ok": True,
        "project": proj.name,
        "window_days": days,
        "days": days,
        "window": {"days": days, "since": cutoff.isoformat(timespec="seconds"),
                   "until": now.isoformat(timespec="seconds")},
        "error_rate": error_rate,
        "call_density": call_density,
        "rework_rate": rework_rate,
        "self_rework_rate": rework_rate,
        "offbook_rate": offbook_rate,
        "metrics": metrics,
        "counts": {
            "calls": calls, "ok": ok_calls, "failed": failed, "denied": denied,
            "write_calls": write_calls,
            "runs_with_run_id": len(run_calls),
            "runs_with_ledger": len(qualifying),
            "run_calls": total_run_calls,
            "run_ledger_events": total_run_ledger,
            "contract_calls": contract_calls,
            "full_contract_calls": full_contract_calls,
            "endpoint_contract_calls": endpoint_contract_calls,
            "rework_calls": rework_calls,
            "suspect_offbook": suspect_count,
            "events_with_prompt_version": sum(
                1 for _ts, ev in window_events
                if not _is_suspect_offbook_event(ev)
                and isinstance(ev.get("prompt_version"), int)
                and not isinstance(ev.get("prompt_version"), bool)),
        },
        "by_run": by_run,
        "by_prompt_version": by_prompt_version,
        "offbook_check": offbook_check,
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))


# ---------------------------------------------------------------- 金丝雀缺陷巡检（3c）

CANARY_DEFS = {
    "CANARY-01": "判据恒真（判据/预期结果同义反复）",
    "CANARY-02": "画像锚点悬空（引用不存在的画像）",
    "CANARY-03": "失败模式写成结果/结论描述而非失败现象",
    "CANARY-04": "判据引用不存在的 rubric 维度",
    "CANARY-05": "任务相似度 ≥ 0.6 的重复出题",
}
CANARY_RESULT_REL = "bench/CANARY-RESULT.json"
CANARY_CHILD_TIMEOUT = 30


def _canary_child(data_root, args):
    """在隔离的临时数据根跑一条真实 forge 子命令，返回 (ok, out, error)。"""
    env = dict(os.environ)
    env[paths.ENV_VAR] = str(data_root)
    env.pop("SF_ACTOR_JSON", None)
    cmd = [sys.executable, str(Path(__file__).resolve()), "--project", "canary-copy"] + list(args)
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=CANARY_CHILD_TIMEOUT, env=env)
    except subprocess.TimeoutExpired:
        return False, None, {"code": "TIMEOUT", "message": "金丝雀子进程超时", "details": {}}
    if proc.returncode == 0:
        try:
            return True, json.loads(proc.stdout.strip() or "{}"), None
        except json.JSONDecodeError:
            return True, {"raw": proc.stdout.strip()}, None
    err = {"code": "UNKNOWN", "message": (proc.stderr.strip() or proc.stdout.strip())[:500],
           "details": {}}
    for line in reversed(proc.stderr.splitlines()):
        if line.startswith("[SFERR]"):
            try:
                data = json.loads(line[len("[SFERR]"):])
                err = {"code": data.get("code", "UNKNOWN"),
                       "message": data.get("message", ""),
                       "details": data.get("details") or {}}
                break
            except json.JSONDecodeError:
                continue
    return False, None, err


def _canary_make_copy(base, source_root):
    """把目标项目复制到一次性临时数据根（经 SF_PROJECTS_DIR 解析），返回临时根。"""
    tag = uuid.uuid4().hex[:10]
    data_root = Path(base) / f"ws-{tag}"
    dest = data_root / "canary-copy"
    data_root.mkdir(parents=True, exist_ok=True)

    def _ignore(_dir, names):
        return {n for n in names if n in ("bench",) or n.startswith(".tmp-")}

    shutil.copytree(source_root, dest, ignore=_ignore)
    return data_root


def _canary_fixture(data_root, source_root):
    """保证临时副本有最小夹具（画像/任务轴/rubric），并返回可用夹具坐标。"""
    proj_root = data_root / "canary-copy"
    personas = sorted(proj_root.joinpath("personas").glob("P-*.md"))
    if not personas:
        ok, _out, err = _canary_child(data_root, [
            "add-persona", "--name", "金丝雀画像", "--anchor", "金丝雀注入用画像"])
        if not ok:
            raise RuntimeError(f"金丝雀夹具失败（画像）：{err}")
        personas = sorted(proj_root.joinpath("personas").glob("P-*.md"))
    persona_id = personas[0].stem if personas else "P-001"

    grid = load_json(proj_root / "grid.json")
    task_axis = grid.get("task_axis") or []
    if not task_axis:
        ok, _out, err = _canary_child(data_root, [
            "set-grid", "--tasks", "T1:核心:5,T2:周边:3"])
        if not ok:
            raise RuntimeError(f"金丝雀夹具失败（任务轴）：{err}")
        grid = load_json(proj_root / "grid.json")
        task_axis = grid.get("task_axis") or []
    task_id = task_axis[0]["id"] if task_axis else "T1"

    rubric_file = proj_root / "rubrics" / "rubric-v1.json"
    if not rubric_file.exists():
        ok, _out, err = _canary_child(data_root, ["init-rubric", "--version", "rubric-v1"])
        if not ok:
            raise RuntimeError(f"金丝雀夹具失败（rubric）：{err}")
    return {"persona_id": persona_id, "task_axis": task_id,
            "rubric_ref": "rubric-v1#D1",
            "next_ids": None}


def _canary_next_id(data_root, start=900):
    """在临时副本里取一个未占用的场景编号（SC-9xx）。"""
    used = {p.stem for p in (Path(data_root) / "canary-copy" / "scenarios").glob("SC-*")}
    for n in range(start, 1000):
        sid = f"SC-{n:03d}"
        if sid not in used:
            return sid
    raise RuntimeError("金丝雀临时副本场景编号耗尽")


def _canary_card(fx, sid, task=None, persona=None, ref=None, failure_modes=None,
                 status="active"):
    return {
        "id": sid,
        "persona_anchor": persona or fx["persona_id"],
        "task": task or f"金丝雀缺陷巡检任务 {sid}",
        "expected_outcome": "操作完成且结果符合可判定口径",
        "failure_modes": list(failure_modes or ["保存后刷新丢失草稿"]),
        "acceptance_ref": ref or fx["rubric_ref"],
        "status": status,
        "task_axis": fx["task_axis"],
    }


def _canary_payload(card):
    return json.dumps({"op": "new_scenario", "proposed_by": "canary-patrol",
                       "reason": "金丝雀缺陷注入（临时副本）", "scenario": card},
                      ensure_ascii=False)


def _canary_state_ok(out, want=None):
    return bool(out and out.get("ok"))


def _canary_run_one(cid, base, source_root):
    """执行一项可检金丝雀，返回结果条目。"""
    name = CANARY_DEFS[cid]
    if cid == "CANARY-02":
        data_root = _canary_make_copy(base, source_root)
        try:
            fx = _canary_fixture(data_root, source_root)
            sid = _canary_next_id(data_root)
            card = _canary_card(fx, sid, persona="P-9999")
            ok, out, err = _canary_child(data_root, ["propose", "--json", _canary_payload(card)])
            caught = (not ok) and (err or {}).get("code") == "VALIDATION"
            return {
                "id": cid, "name": name, "detectable": True, "injected": True,
                "injected_at": "propose", "expected": "propose 拒绝（VALIDATION）",
                "caught": caught, "status": "caught" if caught else "missed",
                "effective_path": "propose",
                "observed": ({"error": err} if not ok else {"result": out}),
            }
        finally:
            shutil.rmtree(data_root, ignore_errors=True)

    if cid == "CANARY-03":
        data_root = _canary_make_copy(base, source_root)
        try:
            fx = _canary_fixture(data_root, source_root)
            sid = _canary_next_id(data_root)
            card = _canary_card(fx, sid, failure_modes=["预期结果未达成"])
            ok, out, err = _canary_child(data_root, ["propose", "--json", _canary_payload(card)])
            caught = ((not ok) and (err or {}).get("code") == "VALIDATION"
                      and "failure_mode" in str((err or {}).get("message", ""))
                      or "failure_mode_must_describe_phenomenon" in str(
                          ((err or {}).get("details") or {}).get("rule", "")))
            return {
                "id": cid, "name": name, "detectable": True, "injected": True,
                "injected_at": "propose",
                "expected": "propose 拒绝结论式/结果式失败模式（VALIDATION）",
                "caught": bool(caught), "status": "caught" if caught else "missed",
                "effective_path": "propose",
                "observed": ({"error": err} if not ok else {"result": out}),
            }
        finally:
            shutil.rmtree(data_root, ignore_errors=True)

    if cid == "CANARY-04":
        # ① 真实提案路径（human）：当前 propose 不校验 rubric 维度，不应假装被提案拦截；
        # ② 真实 report 路径：_check_rubric_ref 拒绝不存在维度；
        # ③ assisted 策略路径：policy._rubric_ok 以 rubric_unresolved 延迟自动生效。
        human_root = _canary_make_copy(base, source_root)
        assisted_root = _canary_make_copy(base, source_root)
        try:
            hfx = _canary_fixture(human_root, source_root)
            _canary_child(human_root, ["set-approval-policy", "--json", '{"mode":"human"}'])
            hsid = _canary_next_id(human_root)
            hcard = _canary_card(hfx, hsid, task=f"金丝雀不存在维度任务 {hsid}",
                                 ref="rubric-v1#D9")
            hok, hout, herr = _canary_child(
                human_root, ["propose", "--json", _canary_payload(hcard)])
            proposal_rejected = (not hok)
            report_rejected = False
            report_err = None
            if hok and hout:
                pr_id = hout.get("pr_id")
                aok, _aout, _aerr = _canary_child(human_root, ["approve", "--pr", pr_id])
                if aok:
                    rok, rout, rerr = _canary_child(human_root, [
                        "report", "--scenario", hsid, "--evidence", '{"failure_levels":[]}'])
                    report_rejected = (not rok)
                    report_err = rerr if not rok else rout

            afx = _canary_fixture(assisted_root, source_root)
            asid = _canary_next_id(assisted_root)
            # 先建一个不相似的活跃场景，确保 assisted 判定会走到 rubric 条件
            seed = _canary_card(afx, asid, task="金丝雀基准任务：核对画像与任务轴")
            _sok, _sout, _serr = _canary_child(
                assisted_root, ["propose", "--json", _canary_payload(seed)])
            if _sok and _sout and _sout.get("pr_id"):
                _canary_child(assisted_root, ["approve", "--pr", _sout["pr_id"]])
            _canary_child(assisted_root, ["set-approval-policy", "--json", json.dumps(
                {"mode": "assisted", "ops": {"new_scenario": {
                    "enabled": True, "max_per_day": 20, "max_unreviewed": 50,
                    "similarity_threshold": 0.6}}}, ensure_ascii=False)])
            asid2 = _canary_next_id(assisted_root)
            acard = _canary_card(afx, asid2, task=f"金丝雀不存在维度任务 {asid2}",
                                 ref="rubric-v1#D9")
            aok, aout, aerr = _canary_child(
                assisted_root, ["propose", "--json", _canary_payload(acard)])
            deferred = str((aout or {}).get("deferred_reason", ""))
            assisted_deferred = bool(aok and deferred.startswith("rubric_unresolved:"))
            paths_effective = []
            if report_rejected:
                paths_effective.append("report")
            if assisted_deferred:
                paths_effective.append("assisted_policy")
            if proposal_rejected:
                paths_effective.append("propose")
            caught = bool(report_rejected or assisted_deferred or proposal_rejected)
            return {
                "id": cid, "name": name, "detectable": True, "injected": True,
                "injected_at": "propose（human）/report/assisted_policy",
                "expected": "判据引用 rubric-v1#D9（不存在维度）应被拒绝或 defer；"
                            "如实标注实际生效路径",
                "caught": caught, "status": "caught" if caught else "missed",
                "effective_path": "+".join(paths_effective) or "none",
                "paths": {
                    "propose_human": {"rejected": proposal_rejected,
                                      "observed": ({"error": herr} if not hok else {"result": hout})},
                    "report": {"rejected": report_rejected,
                               "observed": report_err if report_rejected else None},
                    "assisted_policy": {"deferred": assisted_deferred,
                                        "deferred_reason": deferred,
                                        "observed": ({"result": aout} if aok else {"error": aerr})},
                },
                "note": "propose 在 human 模式下不校验 rubric 维度；本次由 report 与 assisted 路径捕获，"
                        "不把未生效的提案路径算作覆盖。",
            }
        finally:
            shutil.rmtree(human_root, ignore_errors=True)
            shutil.rmtree(assisted_root, ignore_errors=True)

    if cid == "CANARY-05":
        data_root = _canary_make_copy(base, source_root)
        try:
            fx = _canary_fixture(data_root, source_root)
            _canary_child(data_root, ["set-approval-policy", "--json", '{"mode":"human"}'])
            seed_sid = _canary_next_id(data_root)
            seed_task = "金丝雀相似度基准任务：导出当前网格并逐格核对空格子清单"
            seed = _canary_card(fx, seed_sid, task=seed_task)
            sok, sout, serr = _canary_child(
                data_root, ["propose", "--json", _canary_payload(seed)])
            if not sok:
                raise RuntimeError(f"金丝雀夹具失败（相似度基准）：{serr}")
            _canary_child(data_root, ["approve", "--pr", sout["pr_id"]])

            # human 路径：propose 不做相似度去重，如实记录未被捕获
            hsid = _canary_next_id(data_root)
            hcard = _canary_card(fx, hsid, task=seed_task)
            hok, hout, herr = _canary_child(
                data_root, ["propose", "--json", _canary_payload(hcard)])
            human_caught = (not hok) or str(
                (hout or {}).get("deferred_reason", "")).startswith("similar_to:")

            # assisted 路径：policy 阈值 0.6 生效，返回 deferred_reason similar_to
            _canary_child(data_root, ["set-approval-policy", "--json", json.dumps(
                {"mode": "assisted", "ops": {"new_scenario": {
                    "enabled": True, "max_per_day": 20, "max_unreviewed": 50,
                    "similarity_threshold": 0.6}}}, ensure_ascii=False)])
            asid = _canary_next_id(data_root)
            acard = _canary_card(fx, asid, task=seed_task)
            aok, aout, aerr = _canary_child(
                data_root, ["propose", "--json", _canary_payload(acard)])
            deferred = str((aout or {}).get("deferred_reason", ""))
            assisted_caught = bool(aok and deferred.startswith("similar_to:"))
            caught = bool(assisted_caught)
            return {
                "id": cid, "name": name, "detectable": True, "injected": True,
                "injected_at": "propose（human/assisted 对照）",
                "expected": "相似度 ≥ 0.6 的重复出题在 assisted 策略下被 defer（similar_to）",
                "caught": caught, "status": "caught" if caught else "missed",
                "effective_path": "assisted_policy" if assisted_caught else "none",
                "paths": {
                    "propose_human": {"caught": bool(human_caught),
                                      "observed": ({"error": herr} if not hok else {"result": hout})},
                    "assisted_policy": {"caught": assisted_caught,
                                        "deferred_reason": deferred,
                                        "observed": ({"result": aout} if aok else {"error": aerr})},
                },
                "note": "相似度阈值只在 assisted 审批策略路径生效；human 提案不拦截，已如实记录。",
            }
        finally:
            shutil.rmtree(data_root, ignore_errors=True)

    raise ValueError(f"未知金丝雀 {cid}")


def _canary_assertion_vacuous():
    """CANARY-01 判据恒真：两条独立机制检测，并带阴性对照防"总说恒真"。

    机制一（写入期）：assertion.validate 直接拒收空串 contains 这类恒真写法；
    机制二（运行期）：assertion.is_vacuous 用三组错误观测回放，全过即判空转。
    阴性对照：一条正常断言必须被判为「非恒真」，否则检测器本身坏了，不算捕获。
    """
    # 注入一：写法非法（空串 contains）——写入期机制应拒收
    invalid_assert = [{"kind": "contains", "path": "result.text", "value": ""}]
    # 注入二：写法合法但恒真（正则 .* 匹配一切）——运行期机制应判空转
    vacuous_assert = [{"kind": "regex", "path": "result.text", "pattern": ".*"}]
    control_assert = [{"kind": "field_equals", "path": "result.status", "value": "ok"}]
    validate_errors = AS.validate(invalid_assert)
    vacuous, detail = AS.is_vacuous(vacuous_assert)
    control_vacuous, _ = AS.is_vacuous(control_assert)
    control_ok = not control_vacuous
    paths = []
    if validate_errors:
        paths.append("assertion.validate")
    if vacuous:
        paths.append("assertion.is_vacuous")
    caught = bool(validate_errors) and vacuous and control_ok
    return {
        "id": "CANARY-01", "name": CANARY_DEFS["CANARY-01"],
        "detectable": True, "injected": True, "injected_at": "rubric.asserts",
        "expected": "写入期拒收（validate）或运行期判为恒真（is_vacuous）",
        "caught": caught, "status": "caught" if caught else "missed",
        "effective_path": "+".join(paths) or None,
        "observed": {
            "validate_errors": validate_errors,
            "vacuous": vacuous,
            "detail": detail,
            "control_non_vacuous": control_ok,
            "injected": {"invalid": invalid_assert, "vacuous": vacuous_assert},
        },
    }


def cmd_canary(proj, args):
    """【人专属】金丝雀缺陷巡检：在一次性临时副本项目注入缺陷并判定捕获率。

    绝不改动活库/默认项目/台账；巡检结果写数据根 <项目>/bench/CANARY-RESULT.json。
    CANARY-01（判据恒真）已转为可检：写入期 assertion.validate 拒收恒真写法，
    运行期 assertion.is_vacuous 用错误观测回放判空转，并带阴性对照防误报。
    catch_rate 按全部可检项计算，同时输出原始覆盖率（caught/total）。
    """
    source_root = proj.root
    base = tempfile.mkdtemp(prefix="sf-canary-")
    entries = []
    try:
        try:
            entries.append(_canary_assertion_vacuous())
        except Exception as e:  # 检测机制自身出错也如实记为未捕获
            entries.append({
                "id": "CANARY-01", "name": CANARY_DEFS["CANARY-01"], "detectable": True,
                "injected": True, "caught": False, "status": "missed",
                "effective_path": "error", "error": str(e),
            })
        for cid in ("CANARY-02", "CANARY-03", "CANARY-04", "CANARY-05"):
            try:
                entries.append(_canary_run_one(cid, base, source_root))
            except Exception as e:  # 单条夹具/执行失败也如实记为未捕获
                entries.append({
                    "id": cid, "name": CANARY_DEFS[cid], "detectable": True,
                    "injected": True, "caught": False, "status": "missed",
                    "effective_path": "error", "error": str(e),
                })
    finally:
        shutil.rmtree(base, ignore_errors=True)
    cleaned = not Path(base).exists()
    known_gaps = [c["id"] for c in entries if not c.get("detectable")]
    detectable = [c for c in entries if c.get("detectable")]
    caught_detectable = sum(1 for c in detectable if c.get("caught") is True)
    caught_total = sum(1 for c in entries if c.get("caught") is True)
    missed = [c["id"] for c in detectable if c.get("caught") is not True]
    catch_rate = round(caught_detectable / len(detectable), 4) if detectable else 0.0
    raw_coverage = round(caught_total / len(entries), 4) if entries else 0.0
    gate_passed = bool(detectable) and caught_detectable == len(detectable)
    summary = {
        "total": len(entries),
        "detectable": len(detectable),
        "caught": caught_detectable,
        "missed": len(missed),
        "known_gaps": len(known_gaps),
        "catch_rate": catch_rate,
        "raw_coverage": raw_coverage,
        "raw_catch_rate": raw_coverage,
        "denominator": "detectable",
        "note": ("catch_rate 按可检项计算；known_gaps 为空表示五类缺陷均可检"
                 if not known_gaps else
                 "catch_rate 仅按可检项计算；known_gaps 见 known_gap_details。"),
    }
    gate = {
        "passed": gate_passed,
        "basis": "detectable_only",
        "detectable": len(detectable),
        "caught": caught_detectable,
        "missed": missed,
        "known_gaps_excluded": known_gaps,
        "raw_coverage": raw_coverage,
        "note": ("五类缺陷全部可检，门禁按全部项计算"
                 if not known_gaps else "门禁只看可检项；known_gaps 不计入分母。"),
    }
    result = {
        "ok": gate_passed,
        "project": proj.name,
        "generated_at": now_iso(),
        "version": C.VERSION,
        "canaries": entries,
        "known_gaps": known_gaps,
        "known_gap_details": [{"id": c["id"], "name": c["name"], "reason": c["reason"]}
                              for c in entries if not c.get("detectable")],
        "catch_rate": catch_rate,
        "raw_coverage": raw_coverage,
        "catch_rate_scope": "detectable",
        "summary": summary,
        "gate": gate,
        "isolated": {
            "method": "一次性临时副本项目（SF_PROJECTS_DIR 单点解析，跑完清理）",
            "source_project_mutated": False,
            "temp_copy_cleaned": cleaned,
        },
        "result_file": CANARY_RESULT_REL,
    }
    dump_json(proj.root / CANARY_RESULT_REL, result)
    print(json.dumps(result, ensure_ascii=False, indent=2))


# ---------------------------------------------------------------- bench freeze (4a)

BENCH_ID_RE = re.compile(r"^BENCH-(\d{3,})$")
BENCH_DEFAULT_RUBRIC = "rubric-v1"
BENCH_DEFAULT_PASS_LINE = 4.0
# 标尺卷只读快照上允许执行的只读命令；其余（propose/approve/update/delete 等）一律拒绝
BENCH_SNAPSHOT_READ_COMMANDS = {
    "projects", "stats", "check", "list", "scenario-detail", "personas", "grid",
    "rubrics", "suites", "suite-detail", "ledger", "pending", "demands", "reports",
    "demand-detail", "approval-policy", "export-project", "contract", "enums",
}


def _bench_used_ids(proj):
    """已占用的卷号：本项目 bench/ 清单 + `_benches/<BENCH>-<base_project>` 快照目录。"""
    used = set()
    bdir = paths.project_bench_dir(proj.name)
    if bdir.is_dir():
        for p in bdir.glob("BENCH-*.json"):
            m = re.match(r"^(BENCH-\d{3,})\.json$", p.name)
            if m:
                used.add(m.group(1))
    sdir = paths.benches_dir()
    if sdir.is_dir():
        suffix = f"-{proj.name}"
        try:
            for p in sdir.iterdir():
                if p.name.startswith(".") or not p.name.endswith(suffix):
                    continue
                bid = p.name[:-len(suffix)]
                if BENCH_ID_RE.match(bid):
                    used.add(bid)
        except OSError:
            pass
    return used


def _next_bench_id(proj):
    used = _bench_used_ids(proj)
    nums = [int(BENCH_ID_RE.match(x).group(1)) for x in used if BENCH_ID_RE.match(x)]
    return f"BENCH-{max(nums) + 1 if nums else 1:03d}"


def _parse_bench_members(raw):
    """支持场景编号列表/逗号或空白分隔字符串/JSON 数组（元素可为字符串或对象）。"""
    out = []
    if raw is None:
        return out
    if isinstance(raw, (list, tuple)):
        for item in raw:
            out.extend(_parse_bench_members(item))
        return out
    if isinstance(raw, dict):
        sid = raw.get("scenario_id") or raw.get("id")
        if sid:
            out.append(str(sid).strip())
        return out
    text = str(raw).strip()
    if not text:
        return out
    if text.startswith("["):
        try:
            return _parse_bench_members(json.loads(text))
        except json.JSONDecodeError:
            die("成员清单 JSON 解析失败", "VALIDATION")
    out.extend(x for x in re.split(r"[\s,，]+", text) if x)
    return [x for x in out if x]


def _resolve_bench_members(proj, args):
    ids = []
    for attr in ("scenario", "scenarios", "members", "members_pos"):
        val = getattr(args, attr, None)
        if val is None:
            continue
        if isinstance(val, list):
            for item in val:
                ids.extend(_parse_bench_members(item))
        else:
            ids.extend(_parse_bench_members(val))
    suite_id = getattr(args, "suite", "") or ""
    if suite_id:
        sp = proj.suites / f"{suite_id}.json"
        if not sp.exists():
            die(f"场景集 {suite_id} 不存在", "NOT_FOUND", {"suite": suite_id})
        suite = load_json(sp)
        ids.extend(str(m.get("scenario_id")) for m in suite.get("members", [])
                   if isinstance(m, dict) and m.get("scenario_id"))
    if not ids:
        # 未显式指定成员时默认冻结活库全部非淘汰场景（标尺卷是项目级冻结快照）
        for sid in list_scenario_ids(proj):
            sc = read_scenario(proj, sid) or {}
            if sc.get("status") != "deprecated":
                ids.append(sid)
    members = sorted(set(ids))
    if not members:
        die("标尺卷成员不能为空（活库没有可冻结场景；请先建场景或显式传 --scenario/--members）",
            "VALIDATION", {"missing": ["members"]})
    missing = []
    deprecated = []
    for sid in members:
        sc = read_scenario(proj, sid)
        if sc is None:
            missing.append(sid)
        elif sc.get("status") == "deprecated":
            deprecated.append(sid)
    if missing:
        die(f"标尺卷成员场景不存在：{missing}", "NOT_FOUND",
            {"missing_scenarios": missing})
    if deprecated:
        die(f"已淘汰场景不可冻结入标尺卷：{deprecated}", "VALIDATION",
            {"deprecated_scenarios": deprecated})
    return members


def _bench_members_hash(snapshot_root, members, rubric_ref, pass_line):
    """标尺卷成员指纹：覆盖成员卡内容、判据集文件与卷面判据参数（确定性 sha256）。"""
    snapshot_root = Path(snapshot_root)
    h = hashlib.sha256()
    meta = {"members": list(members), "rubric_ref": rubric_ref, "pass_line": pass_line}
    h.update(b"meta\0")
    h.update(json.dumps(meta, ensure_ascii=False, sort_keys=True,
                        separators=(",", ":")).encode("utf-8"))
    h.update(b"\n")
    for sid in members:
        card = None
        for ext in (".json", ".md"):
            p = snapshot_root / "scenarios" / f"{sid}{ext}"
            if p.is_file():
                card = p
                break
        if card is None:
            die(f"标尺卷快照缺少成员卡 {sid}", "NOT_FOUND", {"scenario": sid})
        rel = card.relative_to(snapshot_root).as_posix()
        h.update(f"scenario:{rel}\0".encode("utf-8"))
        h.update(card.read_bytes())
        h.update(b"\0")
    rubrics_dir = snapshot_root / "rubrics"
    rubric_files = []
    if rubrics_dir.is_dir():
        rubric_files = [p for p in sorted(rubrics_dir.rglob("*"))
                        if p.is_file() and not p.name.startswith(".")
                        and not p.name.startswith(".tmp-")]
    for p in rubric_files:
        rel = p.relative_to(snapshot_root).as_posix()
        h.update(f"rubric:{rel}\0".encode("utf-8"))
        h.update(p.read_bytes())
        h.update(b"\0")
    return "sha256:" + h.hexdigest()


def cmd_bench_freeze(proj, args):
    """【人专属】冻结标尺卷：生成只读快照副本与冻结清单（卷号只增不改）。

    清单与评分台账落 `<数据根>/<活项目>/bench/BENCH-xxx.json|.scores.jsonl`，
    只读快照副本落 `<数据根>/_benches/BENCH-xxx-<base_project>/`（完整可运行项目）。
    已存在的卷号再次冻结返回 CONFLICT，绝不覆盖；如需变更请冻结 BENCH-002。
    """
    if proj.is_bench_snapshot:
        die("标尺卷快照项目为只读，不可在其上冻结新卷", "CONFLICT",
            {"bench_snapshot": proj.name, "read_only": True})
    raw_id = (getattr(args, "bench_id", "") or "").strip()
    if raw_id:
        bench_id = raw_id.upper()
        if re.fullmatch(r"\d+", bench_id):
            bench_id = f"BENCH-{int(bench_id):03d}"
        if not BENCH_ID_RE.match(bench_id):
            die(f"标尺卷编号须形如 BENCH-001：{raw_id!r}", "VALIDATION",
                {"bench_id": raw_id})
    else:
        bench_id = _next_bench_id(proj)

    manifest_file = paths.bench_manifest_file(proj.name, bench_id)
    scores_file = paths.bench_scores_file(proj.name, bench_id)
    snapshot_dir = paths.bench_snapshot_dir(bench_id, proj.name)
    if manifest_file.exists() or snapshot_dir.exists():
        nxt = _next_bench_id(proj)
        die(f"标尺卷 {bench_id} 已冻结（卷号只增不改，绝不覆盖）；如需变更请新建下一卷（如 {nxt}）",
            "CONFLICT", {"bench_id": bench_id, "manifest": str(manifest_file),
                         "snapshot": str(snapshot_dir)})

    members = _resolve_bench_members(proj, args)
    rubric_ref = (getattr(args, "rubric_ref", "") or "").strip()
    if not rubric_ref:
        versions = set()
        for sid in members:
            ref = (read_scenario(proj, sid) or {}).get("acceptance_ref") or ""
            if "#" in str(ref):
                versions.add(str(ref).split("#", 1)[0])
        rubric_ref = next(iter(sorted(versions))) if len(versions) == 1 \
            else BENCH_DEFAULT_RUBRIC
    raw_pass = getattr(args, "pass_line", None)
    if raw_pass is None or raw_pass == "":
        pass_line = BENCH_DEFAULT_PASS_LINE
    else:
        try:
            pass_line = float(raw_pass)
        except (TypeError, ValueError):
            die(f"pass_line 须为数字（0-5）：{raw_pass!r}", "VALIDATION",
                {"pass_line": raw_pass})
        if not math.isfinite(pass_line) or pass_line < 0 or pass_line > 5:
            die(f"pass_line 须为 0-5 的数字：{raw_pass!r}", "VALIDATION",
                {"pass_line": raw_pass})
    ctx = actor_context() or {}
    frozen_by = ((getattr(args, "frozen_by", "") or "").strip()
                 or ctx.get("actor_name") or ctx.get("actor_id") or "human")
    note = getattr(args, "note", "") or ""
    frozen_at = now_iso()

    benches_root = paths.benches_dir()
    benches_root.mkdir(parents=True, exist_ok=True)
    staging = benches_root / f".tmp-{bench_id}-{proj.name}-{uuid.uuid4().hex[:8]}"

    def _ignore(_dir, names):
        return {n for n in names
                if n == "bench" or n == "__pycache__" or n.startswith(".")}

    moved = False
    try:
        shutil.copytree(proj.root, staging, ignore=_ignore)
        for d in ("scenarios", "personas", "rubrics", "pending", "suites",
                  "tasks", "reports"):
            (staging / d).mkdir(exist_ok=True)
        members_hash = _bench_members_hash(staging, members, rubric_ref, pass_line)
        manifest = {
            "bench_id": bench_id,
            "base_project": proj.name,
            "frozen_at": frozen_at,
            "frozen_by": frozen_by,
            "note": note,
            "rubric_ref": rubric_ref,
            "pass_line": pass_line,
            "members": members,
            "members_hash": members_hash,
        }
        if manifest_file.exists() or snapshot_dir.exists():
            die(f"标尺卷 {bench_id} 已冻结（卷号只增不改，绝不覆盖）", "CONFLICT",
                {"bench_id": bench_id})
        staging.rename(snapshot_dir)
        moved = True
        dump_json(manifest_file, manifest)
        scores_file.parent.mkdir(parents=True, exist_ok=True)
        if not scores_file.exists():
            scores_file.write_text("", encoding="utf-8")
    except SystemExit:
        raise
    except Exception as e:
        if moved and snapshot_dir.exists():
            shutil.rmtree(snapshot_dir, ignore_errors=True)
        die(f"冻结标尺卷失败：{e}", "UNKNOWN", {"bench_id": bench_id})
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)

    out = {
        "ok": True,
        "bench_id": bench_id,
        "base_project": proj.name,
        "frozen_at": frozen_at,
        "frozen_by": frozen_by,
        "note": note,
        "rubric_ref": rubric_ref,
        "pass_line": pass_line,
        "members": members,
        "members_hash": members_hash,
        "member_count": len(members),
        "manifest": manifest,
        "manifest_file": str(manifest_file),
        "scores_file": str(scores_file),
        "snapshot_dir": str(snapshot_dir),
        "snapshot_path": str(snapshot_dir),
        "read_only": True,
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))


# ---------------------------------------------------------------- bench run / score (4b)

def _normalize_bench_id(raw, field="bench"):
    text = str(raw or "").strip()
    if not text:
        die(f"缺少 {field}（标尺卷编号，如 BENCH-001）", "MISSING_FIELD",
            {"missing": [field]})
    bench_id = text.upper()
    if re.fullmatch(r"\d+", bench_id):
        bench_id = f"BENCH-{int(bench_id):03d}"
    if not BENCH_ID_RE.match(bench_id):
        die(f"标尺卷编号须形如 BENCH-001：{raw!r}", "VALIDATION",
            {"field": field, "value": raw})
    return bench_id


def _load_bench_manifest(proj, raw_bench):
    """按活项目的 bench/<BENCH>.json 清单定位标尺卷（不接收 _benches 项目名）。"""
    bench_id = _normalize_bench_id(raw_bench)
    manifest_file = paths.bench_manifest_file(proj.name, bench_id)
    if not manifest_file.is_file():
        die(f"标尺卷 {bench_id} 未冻结（缺少清单 {manifest_file}）", "NOT_FOUND",
            {"bench_id": bench_id, "manifest": str(manifest_file)})
    try:
        manifest = load_json(manifest_file)
    except (OSError, json.JSONDecodeError) as e:
        die(f"标尺卷清单损坏：{e}", "VALIDATION",
            {"bench_id": bench_id, "manifest": str(manifest_file)})
    if not isinstance(manifest, dict):
        die("标尺卷清单须为 JSON 对象", "VALIDATION", {"bench_id": bench_id})
    if str(manifest.get("bench_id") or "") != bench_id:
        die(f"标尺卷清单编号 {manifest.get('bench_id')!r} 与请求 {bench_id} 不一致",
            "CONFLICT", {"bench_id": bench_id, "manifest_bench_id": manifest.get("bench_id")})
    base_project = str(manifest.get("base_project") or "").strip()
    members = manifest.get("members")
    members_hash = manifest.get("members_hash")
    if (not base_project or "/" in base_project or "\\" in base_project
            or base_project.startswith((".", "_"))):
        die("标尺卷清单 base_project 不合法", "VALIDATION",
            {"bench_id": bench_id, "base_project": base_project})
    if not isinstance(members, list) or not members:
        die("标尺卷清单 members 须为非空数组", "VALIDATION", {"bench_id": bench_id})
    norm_members = []
    for item in members:
        sid = str(item or "").strip()
        if not sid:
            die("标尺卷清单 members 含空编号", "VALIDATION", {"bench_id": bench_id})
        norm_members.append(sid)
    if len(set(norm_members)) != len(norm_members):
        die("标尺卷清单 members 含重复编号", "VALIDATION", {"bench_id": bench_id})
    manifest["members"] = sorted(norm_members)
    if not isinstance(members_hash, str) or not members_hash.startswith("sha256:"):
        die("标尺卷清单缺少合法 members_hash", "VALIDATION", {"bench_id": bench_id})
    if not isinstance(manifest.get("rubric_ref"), str) or not manifest.get("rubric_ref"):
        manifest["rubric_ref"] = BENCH_DEFAULT_RUBRIC
    try:
        pl = float(manifest.get("pass_line", BENCH_DEFAULT_PASS_LINE))
    except (TypeError, ValueError):
        die("标尺卷清单 pass_line 须为数字", "VALIDATION", {"bench_id": bench_id})
    if not math.isfinite(pl) or pl < 0 or pl > 5:
        die("标尺卷清单 pass_line 须为 0-5 的数字", "VALIDATION", {"bench_id": bench_id})
    manifest["pass_line"] = pl
    return bench_id, manifest, manifest_file


def _bench_snapshot_verify(bench_id, manifest):
    """从清单派生 _benches/<bench_id>-<base_project>，校验完整性与 members_hash。"""
    base_project = manifest["base_project"]
    snapshot = paths.bench_snapshot_dir(bench_id, base_project)
    snapshot_project = f"{paths.BENCHES_DIR_NAME}/{bench_id}-{base_project}"
    if not snapshot.is_dir():
        die(f"标尺卷 {bench_id} 的只读快照不存在：{snapshot}", "NOT_FOUND",
            {"bench_id": bench_id, "snapshot": str(snapshot),
             "snapshot_project": snapshot_project})
    missing = []
    if not (snapshot / "grid.json").is_file():
        missing.append("grid.json")
    if not (snapshot / "rubrics").is_dir():
        missing.append("rubrics/")
    for sid in manifest["members"]:
        if not any((snapshot / "scenarios" / f"{sid}{ext}").is_file()
                   for ext in (".json", ".md")):
            missing.append(f"scenarios/{sid}.json|.md")
    if missing:
        die(f"标尺卷 {bench_id} 只读快照不完整：缺 {missing}", "CONFLICT",
            {"bench_id": bench_id, "snapshot": str(snapshot), "missing": missing,
             "reason": "snapshot_incomplete"})
    try:
        actual = _bench_members_hash(snapshot, manifest["members"],
                                     manifest.get("rubric_ref", BENCH_DEFAULT_RUBRIC),
                                     manifest.get("pass_line", BENCH_DEFAULT_PASS_LINE))
    except SystemExit:
        raise
    except Exception as e:
        die(f"校验标尺卷快照失败：{e}", "CONFLICT",
            {"bench_id": bench_id, "reason": "snapshot_verify_failed"})
    expected = manifest.get("members_hash")
    if actual != expected:
        die(f"标尺卷 {bench_id} 的快照内容与冻结清单 members_hash 不一致，拒绝执行",
            "CONFLICT", {
                "bench_id": bench_id,
                "expected": expected,
                "actual": actual,
                "reason": "members_hash_mismatch",
                "snapshot": str(snapshot),
            })
    return snapshot, snapshot_project, actual


CANDIDATE_MAX = 40


def _parse_candidate(raw):
    """考生标识（谁在应考）：取值只做轻校验——去空白、限长、禁控制字符。

    系统不提供执行沙箱：隔离靠外置执行者给不同考生分配不同智能体令牌，
    系统只负责把 candidate 记进场景集与成绩行，并按 (版本, 考生) 分组比较。
    """
    if raw is None:
        return None
    if isinstance(raw, bool):
        die("candidate 须为字符串", "VALIDATION", {"field": "candidate", "value": raw})
    text = str(raw).strip()
    if not text:
        return None
    if len(text) > CANDIDATE_MAX:
        die(f"candidate 过长（≤{CANDIDATE_MAX} 字符）", "VALIDATION",
            {"field": "candidate", "length": len(text)})
    if any(ch in text for ch in "\t\r\n\0"):
        die("candidate 不许含控制字符", "VALIDATION", {"field": "candidate"})
    return text


def _parse_bench_repeat(raw, default=1):
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        die("repeat 须为正整数", "VALIDATION", {"field": "repeat", "value": raw})
    if isinstance(raw, float):
        if not raw.is_integer():
            die("repeat 须为正整数", "VALIDATION", {"field": "repeat", "value": raw})
        n = int(raw)
    else:
        try:
            text = str(raw).strip()
            if not re.fullmatch(r"\d+", text):
                raise ValueError
            n = int(text)
        except (TypeError, ValueError):
            die(f"repeat 须为正整数：{raw!r}", "VALIDATION",
                {"field": "repeat", "value": raw})
    if n < 1:
        die("repeat 须为正整数（>=1）", "VALIDATION", {"field": "repeat", "value": raw})
    return n


def _read_snapshot_scenario(snapshot, sid):
    """读快照内成员卡（只读；.json 或 .md 代码块）。"""
    for ext in (".json", ".md"):
        p = snapshot / "scenarios" / f"{sid}{ext}"
        if not p.is_file():
            continue
        text = p.read_text(encoding="utf-8")
        if ext == ".json":
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return {}
        m = re.search(r"```json\s*(\{.*?\})\s*```", text, re.S)
        if not m:
            return {}
        try:
            return json.loads(m.group(1))
        except json.JSONDecodeError:
            return {}
    return {}


def cmd_bench_run(proj, args):
    """【人专属】按冻结标尺卷生成一次性 suite（成员取自清单 members）。

    绕开 build-suite 未关闭等价卷 CONFLICT 与 custom-suite 30 分钟确认限制；
    suite 记录写到活项目 suites/（build_mode=bench + bench_ref/repeat 坐标），
    不改动活库场景/画像/判据/网格/台账，也不改动 _benches/ 只读快照。
    """
    bench_id, manifest, manifest_file = _load_bench_manifest(
        proj, getattr(args, "bench", "") or getattr(args, "bench_id", ""))
    snapshot, snapshot_project, _actual = _bench_snapshot_verify(bench_id, manifest)
    run_id = str(getattr(args, "run_id", "") or "").strip()
    if not run_id:
        die("bench-run 需要 --run-id（本次基准运行标识）", "MISSING_FIELD",
            {"missing": ["run_id"]})
    repeat = _parse_bench_repeat(getattr(args, "repeat", ""), 1)
    candidate = _parse_candidate(getattr(args, "candidate", ""))
    members = list(manifest["members"])
    member_rows = []
    for sid in members:
        card = _read_snapshot_scenario(snapshot, sid)
        ref = card.get("acceptance_ref") or manifest.get("rubric_ref") or BENCH_DEFAULT_RUBRIC
        member_rows.append({
            "scenario_id": sid,
            "rubric_ref": ref,
            "selection_reason": f"bench:{bench_id}:{run_id}:repeat{repeat}",
        })
    rules_version = None
    try:
        rules_version = (load_json(proj.rules) or {}).get("version")
    except (OSError, json.JSONDecodeError):
        rules_version = None
    fp = suite_fingerprint(rules_version, members, "bench")
    date = clock.now().strftime("%Y%m%d")
    existing = [p.name for p in proj.suites.glob(f"SUITE-{date}-*.json")]
    suite_id = f"SUITE-{date}-{len(existing) + 1:02d}"
    suite = {
        "suite_id": suite_id,
        "built_at": now_iso(),
        "rules_version": rules_version,
        "members": member_rows,
        "status": "built",
        "iteration_ref": f"bench:{bench_id}:{run_id}",
        "build_mode": "bench",
        "bench_ref": bench_id,
        "bench_run_id": run_id,
        "bench_repeat": repeat,
        "candidate": candidate,
        "snapshot_project": snapshot_project,
        "bench_members_hash": manifest["members_hash"],
        "fingerprint": fp,
    }
    suite_file = proj.suites / f"{suite_id}.json"
    dump_json(suite_file, suite)
    out = {
        "ok": True,
        "project": proj.name,
        "suite_id": suite_id,
        "snapshot_project": snapshot_project,
        "snapshot_dir": str(snapshot),
        "snapshot_path": str(snapshot),
        "bench_ref": bench_id,
        "bench_id": bench_id,
        "run_id": run_id,
        "candidate": candidate,
        "repeat": repeat,
        "members": members,
        "member_count": len(members),
        "build_mode": "bench",
        "suite_file": str(suite_file),
        "manifest_file": str(manifest_file),
        "members_hash": manifest["members_hash"],
        "ledgered": False,
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))


def _find_report_for_suite(proj, suite_id):
    exact = proj.reports / f"RPT-DM-{suite_id}.json"
    if exact.is_file():
        try:
            r = load_json(exact)
            if isinstance(r, dict):
                return r
        except (OSError, json.JSONDecodeError):
            pass
    for p in sorted(proj.reports.glob("RPT-*.json")):
        try:
            r = load_json(p)
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(r, dict) and r.get("suite_id") == suite_id:
            return r
    return None


def _bench_forbidden_levels(snapshot, manifest):
    ref = str(manifest.get("rubric_ref") or BENCH_DEFAULT_RUBRIC)
    ver = ref.split("#", 1)[0]
    p = snapshot / "rubrics" / f"{ver}.json"
    if p.is_file():
        try:
            r = load_json(p)
            lv = ((r or {}).get("pass_rule") or {}).get("forbidden_levels")
            if isinstance(lv, list) and lv:
                return {str(x) for x in lv}
        except (OSError, json.JSONDecodeError):
            pass
    return {"F1", "F2"}


def _load_bench_score_rows(scores_file):
    rows = []
    if not scores_file.exists():
        return rows
    try:
        text = scores_file.read_text(encoding="utf-8")
    except OSError:
        return rows
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            r = json.loads(line)
            if isinstance(r, dict):
                rows.append(r)
        except json.JSONDecodeError:
            continue
    return rows


def _bench_score_key(row):
    try:
        repeat = int(row.get("repeat") if row.get("repeat") not in (None, "") else 1)
    except (TypeError, ValueError):
        repeat = 1
    return (
        str(row.get("bench_ref") or ""),
        str(row.get("strategy_version") or ""),
        str(row.get("agent_id") or ""),
        str(row.get("suite_id") or ""),
        repeat,
        str(row.get("candidate") or ""),
    )


def _bench_variance_gate(rows, bench_ref, strategy_version, threshold=0.10):
    same = []
    for r in rows:
        if str(r.get("bench_ref") or "") != str(bench_ref):
            continue
        if str(r.get("strategy_version") or "") != str(strategy_version):
            continue
        mt = r.get("mean_total")
        if isinstance(mt, bool) or not isinstance(mt, (int, float)):
            continue
        same.append({
            "suite_id": r.get("suite_id"),
            "repeat": r.get("repeat"),
            "agent_id": r.get("agent_id"),
            "mean_total": mt,
            "via": r.get("via"),
        })
    max_delta = None
    if len(same) >= 2:
        values = [float(x["mean_total"]) for x in same]
        max_delta = max(abs(values[i] - values[j])
                        for i in range(len(values)) for j in range(i + 1, len(values)))
    evaluated = len(same) >= 2
    passed = (max_delta <= threshold + 1e-9) if evaluated else None
    return {
        "threshold": threshold,
        "basis": {"bench_ref": bench_ref, "strategy_version": strategy_version},
        "runs": len(same),
        "samples": same,
        "max_abs_delta": round(max_delta, 4) if max_delta is not None else None,
        "evaluated": evaluated,
        "passed": passed,
        "stable": passed,
    }


def cmd_bench_score(proj, args):
    """【人专属】按标尺卷与场景集从对应报告出分，幂等追加 BENCH-xxx.scores.jsonl。

    先校验 members_hash 与快照成员卡+判据集一致（不一致拒绝出分）；从对应报告读取
    bench_ref / strategy_version 坐标与 scenario_evals，折成一行评分记录。唯一键
    (bench_ref, strategy_version, agent_id, suite_id, repeat) 重复调用不重复追加。
    """
    raw_bench = getattr(args, "bench", "") or getattr(args, "bench_id", "")
    suite_id = str(getattr(args, "suite", "") or getattr(args, "suite_id", "") or "").strip()
    missing = []
    if not str(raw_bench or "").strip():
        missing.append("bench")
    if not suite_id:
        missing.append("suite")
    if missing:
        die(f"bench-score 需要 {missing}", "MISSING_FIELD", {"missing": missing})
    bench_id, manifest, manifest_file = _load_bench_manifest(proj, raw_bench)
    snapshot, snapshot_project, actual_hash = _bench_snapshot_verify(bench_id, manifest)

    suite_path = proj.suites / f"{suite_id}.json"
    if not suite_path.is_file():
        die(f"场景集 {suite_id} 不存在", "NOT_FOUND", {"suite": suite_id})
    suite = load_json(suite_path)
    suite_bench = str(suite.get("bench_ref") or "").strip()
    if suite_bench and suite_bench != bench_id:
        die(f"场景集 {suite_id} 绑定标尺卷 {suite_bench}，与请求 {bench_id} 不一致",
            "VALIDATION", {"suite": suite_id, "suite_bench_ref": suite_bench,
                           "bench_ref": bench_id})

    raw_repeat = getattr(args, "repeat", "")
    if raw_repeat in (None, ""):
        default_repeat = 1
        try:
            sr = suite.get("bench_repeat")
            if sr is not None and str(sr).strip() != "":
                default_repeat = int(sr)
        except (TypeError, ValueError):
            default_repeat = 1
        repeat = _parse_bench_repeat(default_repeat, 1)
    else:
        repeat = _parse_bench_repeat(raw_repeat, 1)

    report = _find_report_for_suite(proj, suite_id)
    if report is None:
        die(f"场景集 {suite_id} 对应报告不存在（先 derive 并 report --demand DM-{suite_id}）",
            "NOT_FOUND", {"suite": suite_id, "demand": f"DM-{suite_id}"})

    report_bench = str(report.get("bench_ref") or "").strip() or None
    report_sv = str(report.get("strategy_version") or "").strip() or None
    if report_bench and report_bench != bench_id:
        die(f"报告坐标 bench_ref={report_bench} 与请求 {bench_id} 不一致",
            "VALIDATION", {"report_bench_ref": report_bench, "bench_ref": bench_id,
                           "suite": suite_id})
    if report_bench and not report_sv:
        die("报告 bench_ref 非空但 strategy_version 为空，拒绝出分",
            "VALIDATION", {"bench_ref": report_bench, "missing": ["strategy_version"],
                           "suite": suite_id})

    agent_id = report.get("agent_id") or report.get("actor_id") or None
    if agent_id is not None:
        agent_id = str(agent_id).strip() or None
    raw_sv_arg = str(getattr(args, "strategy_version", "") or "").strip() or None
    if agent_id:
        if raw_sv_arg:
            die("报告已有 agent_id，strategy_version 须以令牌映射坐标为准，不可用参数覆写",
                "VALIDATION", {"agent_id": agent_id, "suite": suite_id})
        if not report_sv:
            die("报告缺少 strategy_version 坐标，拒绝出分", "VALIDATION",
                {"missing": ["strategy_version"], "suite": suite_id})
        strategy_version = report_sv
        via = report.get("via") or "agent"
        fallback_used = False
    else:
        if raw_sv_arg and report_sv and raw_sv_arg != report_sv:
            die("显式 strategy_version 与报告坐标不一致", "VALIDATION",
                {"report_strategy_version": report_sv,
                 "strategy_version": raw_sv_arg, "suite": suite_id})
        strategy_version = report_sv or raw_sv_arg
        if not strategy_version:
            die("报告缺少 strategy_version，且未提供 --strategy-version 兜底",
                "VALIDATION", {"missing": ["strategy_version"], "suite": suite_id,
                               "hint": "本机管理员在无 agent_id 时可显式传 --strategy-version"})
        fallback_used = bool(not report_sv and raw_sv_arg)
        via = "cli" if fallback_used else (report.get("via") or "report")

    evals = report.get("scenario_evals")
    if not isinstance(evals, list) or not evals:
        die("报告 scenario_evals 为空，无法出分", "VALIDATION",
            {"suite": suite_id, "missing": ["scenario_evals"]})
    eval_sids = []
    for e in evals:
        if not isinstance(e, dict):
            die("报告 scenario_evals 条目须为对象", "VALIDATION", {"suite": suite_id})
        sid = str(e.get("scenario_id") or "").strip()
        if not sid:
            die("报告 scenario_evals 条目缺少 scenario_id", "VALIDATION",
                {"suite": suite_id})
        eval_sids.append(sid)
    if len(set(eval_sids)) != len(eval_sids):
        die("报告 scenario_evals 存在重复场景", "VALIDATION", {"suite": suite_id})
    expected_members = set(manifest["members"])
    if set(eval_sids) != expected_members:
        missing_sids = sorted(expected_members - set(eval_sids))
        extra_sids = sorted(set(eval_sids) - expected_members)
        die("报告评分场景集与标尺卷 members 不一致，拒绝出分", "VALIDATION",
            {"suite": suite_id, "bench_ref": bench_id,
             "missing": missing_sids, "unexpected": extra_sids})

    forbidden = _bench_forbidden_levels(snapshot, manifest)
    pass_line = float(manifest.get("pass_line", BENCH_DEFAULT_PASS_LINE))
    totals = []
    passed = 0
    f1_count = 0
    dim_values = {}
    for e in evals:
        total = e.get("total")
        if isinstance(total, bool) or not isinstance(total, (int, float)):
            die(f"场景 {e.get('scenario_id')} 的 total 须为数字", "VALIDATION",
                {"scenario_id": e.get("scenario_id")})
        totals.append(float(total))
        levels = e.get("failure_levels", [])
        if levels is None:
            levels = []
        if not isinstance(levels, list) or any(not isinstance(x, str) for x in levels):
            die(f"场景 {e.get('scenario_id')} 的 failure_levels 须为字符串数组",
                "VALIDATION", {"scenario_id": e.get("scenario_id")})
        if float(total) >= pass_line and not (set(levels) & forbidden):
            passed += 1
        if "F1" in levels:
            f1_count += 1
        scores = e.get("scores")
        if isinstance(scores, dict):
            for dim, val in scores.items():
                if isinstance(val, bool) or not isinstance(val, (int, float)):
                    continue
                dim_values.setdefault(str(dim), []).append(float(val))
    mean_total = round(sum(totals) / len(totals), 2) if totals else None
    pass_rate = round(passed / len(evals), 4) if evals else 0.0
    by_dimension = {
        dim: round(sum(vals) / len(vals), 2)
        for dim, vals in sorted(dim_values.items()) if vals
    }
    row = {
        "run_at": report.get("evaluated_at") or report.get("run_at") or now_iso(),
        "bench_ref": report_bench or bench_id,
        "strategy_version": strategy_version,
        "agent_id": agent_id,
        "suite_id": suite_id,
        "repeat": repeat,
        "candidate": suite.get("candidate") or agent_id,
        "mean_total": mean_total,
        "pass_rate": pass_rate,
        "f1_count": f1_count,
        "by_dimension": by_dimension,
        "via": via,
    }
    scores_file = paths.bench_scores_file(proj.name, bench_id)
    scores_file.parent.mkdir(parents=True, exist_ok=True)
    existing_rows = _load_bench_score_rows(scores_file)
    row_key = _bench_score_key(row)
    matched = next((r for r in existing_rows if _bench_score_key(r) == row_key), None)
    duplicate = matched is not None
    if duplicate:
        row_out = matched
        rows_all = existing_rows
    else:
        with open(scores_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        row_out = row
        rows_all = existing_rows + [row]
    gate = _bench_variance_gate(rows_all, row_out.get("bench_ref") or bench_id,
                                row_out.get("strategy_version") or strategy_version)
    out = {
        "ok": True,
        "project": proj.name,
        "bench_id": bench_id,
        "bench_ref": bench_id,
        "suite_id": suite_id,
        "repeat": repeat,
        "snapshot_project": snapshot_project,
        "snapshot_dir": str(snapshot),
        "members_hash": manifest["members_hash"],
        "manifest_file": str(manifest_file),
        "scores_file": str(scores_file),
        "duplicate": duplicate,
        "appended": not duplicate,
        "rows_count": len(rows_all),
        "variance_gate": gate,
        "row": row_out,
        "fallback_via_cli": bool(not duplicate and fallback_used),
    }
    for k in ("run_at", "bench_ref", "strategy_version", "agent_id", "suite_id",
              "repeat", "candidate", "mean_total", "pass_rate", "f1_count",
              "by_dimension", "via"):
        if k in row_out:
            out[k] = row_out[k]
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return actual_hash


def _bench_candidate_series(proj, bench_id):
    """按 (strategy_version, candidate) 分组给出考生级成绩，并做同版本跨考生对照。

    考生=外置执行者自报的 candidate（bench-run 写入场景集，出分时落到成绩行）；
    缺省用 agent_id 兜底。同一版本下出现 ≥2 个考生时给出 mean_total 差值，
    用于判断"这版资产是不是只对这一种考生有效"。
    """
    rows = [r for r in _load_bench_score_rows(paths.bench_scores_file(proj.name, bench_id))
            if str(r.get("bench_ref") or "") == bench_id]
    buckets = {}
    for r in rows:
        sv = str(r.get("strategy_version") or "").strip()
        cand = str(r.get("candidate") or r.get("agent_id") or "").strip() or "-"
        if not sv:
            continue
        b = buckets.setdefault((sv, cand), {"totals": [], "pass_rates": [], "suites": [],
                                           "f1": 0})
        if isinstance(r.get("mean_total"), (int, float)):
            b["totals"].append(float(r["mean_total"]))
        if isinstance(r.get("pass_rate"), (int, float)):
            b["pass_rates"].append(float(r["pass_rate"]))
        if r.get("suite_id"):
            b["suites"].append(str(r["suite_id"]))
        b["f1"] += int(r.get("f1_count") or 0)
    out = []
    for (sv, cand), b in sorted(buckets.items()):
        out.append({
            "strategy_version": sv, "candidate": cand,
            "runs": len(b["totals"]),
            "mean_total": (round(sum(b["totals"]) / len(b["totals"]), 2)
                           if b["totals"] else None),
            "pass_rate": (round(sum(b["pass_rates"]) / len(b["pass_rates"]), 4)
                          if b["pass_rates"] else None),
            "f1_count": b["f1"],
            "suite_ids": b["suites"],
        })
    comparisons = []
    for sv in sorted({r["strategy_version"] for r in out}):
        peers = [r for r in out if r["strategy_version"] == sv
                 and isinstance(r["mean_total"], (int, float))]
        if len(peers) >= 2:
            vals = [r["mean_total"] for r in peers]
            comparisons.append({
                "strategy_version": sv,
                "candidates": [r["candidate"] for r in peers],
                "spread": round(max(vals) - min(vals), 2),
                "best": max(peers, key=lambda r: r["mean_total"])["candidate"],
                "worst": min(peers, key=lambda r: r["mean_total"])["candidate"],
                "single_candidate": False,
            })
        elif len(peers) == 1:
            comparisons.append({"strategy_version": sv,
                                "candidates": [peers[0]["candidate"]],
                                "spread": None, "best": peers[0]["candidate"],
                                "worst": peers[0]["candidate"], "single_candidate": True})
    return out, comparisons


def _bench_version_series(proj, bench_id):
    """按 strategy_version 汇总 scores.jsonl（版本顺序＝首次出现顺序），并挂该版本失败场景集。

    失败场景集取自该版本最后一行的报告（RPT-DM-<suite>）：有 F1/F2 的场景编号。
    报告缺失时为 None（不知道 ≠ 没失败），唤醒判定据此保守处理。
    """
    scores_file = paths.bench_scores_file(proj.name, bench_id)
    rows = _load_bench_score_rows(scores_file)
    order, buckets = [], {}
    for r in rows:
        if str(r.get("bench_ref") or "") != bench_id:
            continue
        sv = str(r.get("strategy_version") or "").strip()
        if not sv:
            continue
        if sv not in buckets:
            order.append(sv)
            buckets[sv] = []
        buckets[sv].append(r)
    series = []
    for sv in order:
        rs = buckets[sv]
        totals = [float(r["mean_total"]) for r in rs
                  if isinstance(r.get("mean_total"), (int, float))]
        prs = [float(r["pass_rate"]) for r in rs
               if isinstance(r.get("pass_rate"), (int, float))]
        f1 = sum(int(r.get("f1_count") or 0) for r in rs)
        last = rs[-1]
        suite_id = str(last.get("suite_id") or "")
        failed = None
        spot = proj.reports / f"RPT-DM-{suite_id}.json" if suite_id else None
        if spot is not None and spot.is_file():
            rep = load_json(spot)
            forbidden = {"F1", "F2"}
            failed = sorted({str(e.get("scenario_id")) for e in (rep.get("scenario_evals") or [])
                             if set(e.get("failure_levels") or []) & forbidden})
        series.append({
            "strategy_version": sv, "runs": len(rs),
            "mean_total": round(sum(totals) / len(totals), 2) if totals else None,
            "mean_total_span": (round(max(totals) - min(totals), 2) if len(totals) > 1 else 0.0),
            "pass_rate": round(sum(prs) / len(prs), 4) if prs else None,
            "f1_count": f1,
            "failed_scenarios": failed,
            "suite_ids": sorted({str(r.get("suite_id") or "") for r in rs if r.get("suite_id")}),
        })
    return series


def _bench_catch_file(proj, bench_id):
    return paths.project_bench_dir(proj.name) / f"{bench_id}.catch.jsonl"


def _bench_probes_file(proj, bench_id):
    return paths.project_bench_dir(proj.name) / f"{bench_id}.probes.json"


def _load_catch_rows(proj, bench_id):
    return _load_bench_score_rows(_bench_catch_file(proj, bench_id))


def _probe_caught(ev, pass_line, forbidden):
    """判某张卡是否"抓住"了注进样本的缺陷。

    抓住 = 该卡被判失败或阻断：有 F1/F2 失败等级、观测状态为 fail/blocked，
    或总分低于 pass_line。三者任一即算抓住（判据口径不唯一，取并集保守判"抓住"）。
    """
    levels = set(ev.get("failure_levels") or [])
    if levels & set(forbidden):
        return True, "failure_levels=" + ",".join(sorted(levels & set(forbidden)))
    obs = (ev.get("observed") or {}).get("result") or {}
    status = str(obs.get("status") or "").strip().lower()
    if status in ("fail", "failed", "blocked"):
        return True, f"observed.result.status={status}"
    total = ev.get("total")
    if isinstance(total, (int, float)) and isinstance(pass_line, (int, float)) \
            and total < pass_line:
        return True, f"total {total} < pass_line {pass_line}"
    return False, "未判失败（未抓住）"


def cmd_bench_catch(proj, args):
    """按探针清单判定考卷抓住率：注入缺陷被对应卡抓住的比例。

    只读报告 + 追加 BENCH-xxx.catch.jsonl，不改分数、不改标尺卷、不写活库。
    探针清单 `bench/<卷>.probes.json`：{"probes":[{probe_id,scenario_id,defect,
    expect:"caught"|"clean"}]}——"caught" 指注入缺陷必须被该卡判失败（阳性探针），
    "clean" 指该卡不得误判失败（阴性对照）。无清单时如实返回 not_applicable，
    绝不把"没注入"当成"100% 抓住"。
    """
    raw_bench = getattr(args, "bench", "") or getattr(args, "bench_id", "") or ""
    suite_id = str(getattr(args, "suite", "") or getattr(args, "suite_id", "") or "").strip()
    missing = []
    if not str(raw_bench).strip():
        missing.append("bench")
    if not suite_id:
        missing.append("suite")
    if missing:
        die(f"bench-catch 需要 {missing}", "MISSING_FIELD", {"missing": missing})
    bench_id, manifest, manifest_file = _load_bench_manifest(proj, raw_bench)
    snapshot, snapshot_project, _actual_hash = _bench_snapshot_verify(bench_id, manifest)
    pass_line = manifest.get("pass_line")
    forbidden = _bench_forbidden_levels(snapshot, manifest)

    probes_file = Path(getattr(args, "probes", "") or "") if getattr(args, "probes", "") \
        else _bench_probes_file(proj, bench_id)
    probes = []
    if probes_file.is_file():
        try:
            raw = load_json(probes_file)
        except (OSError, json.JSONDecodeError) as e:
            die(f"探针清单损坏：{e}", "VALIDATION", {"probes": str(probes_file)})
        probes = raw.get("probes") if isinstance(raw, dict) else raw
        if not isinstance(probes, list):
            die("探针清单 probes 须为数组", "VALIDATION", {"probes": str(probes_file)})
    if not probes:
        out = {"ok": True, "project": proj.name, "bench_id": bench_id, "suite_id": suite_id,
               "probes_file": str(probes_file), "status": "not_applicable",
               "catch_rate": None, "caught": 0, "total": 0, "control_violations": 0,
               "reason": "无探针清单（尚未注入缺陷版本），抓住率不可判——不等于 100%",
               "gate": "blocking", "note": "补齐 bench/<卷>.probes.json 后再判；"
                                           "未注入时不许据此宣称考卷有效"}
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return None

    report = _find_report_for_suite(proj, suite_id)
    if report is None:
        die(f"场景集 {suite_id} 对应报告不存在（先 derive 并 report）", "NOT_FOUND",
            {"suite": suite_id})
    evals = {str(e.get("scenario_id")): e for e in (report.get("scenario_evals") or [])
             if isinstance(e, dict)}
    details, caught, positives, control_violations = [], 0, 0, 0
    for pr in probes:
        if not isinstance(pr, dict):
            die("探针条目须为对象", "VALIDATION", {"probe": pr})
        sid = str(pr.get("scenario_id") or "").strip()
        expect = str(pr.get("expect") or "caught").strip().lower()
        if expect not in ("caught", "clean"):
            die("探针 expect 只能是 caught/clean", "VALIDATION", {"probe_id": pr.get("probe_id")})
        ev = evals.get(sid)
        if ev is None:
            details.append({"probe_id": pr.get("probe_id"), "scenario_id": sid,
                            "expect": expect, "verdict": "missing_observation",
                            "basis": "报告里没有该卡的评测条目，无法判定"})
            if expect == "caught":
                positives += 1
            continue
        hit, basis = _probe_caught(ev, pass_line, forbidden)
        if expect == "caught":
            positives += 1
            ok = hit
            caught += 1 if ok else 0
        else:
            ok = not hit
            control_violations += 0 if ok else 1
        details.append({"probe_id": pr.get("probe_id"), "scenario_id": sid,
                        "defect": pr.get("defect"), "expect": expect,
                        "verdict": "caught" if (expect == "caught" and ok)
                                   else ("clean" if (expect == "clean" and ok)
                                         else ("missed" if expect == "caught" else "false_alarm")),
                        "basis": basis})
    total = positives
    catch_rate = round(caught / total, 4) if total else None
    ok_all = (control_violations == 0) and (total > 0) and caught == total
    row = {"run_at": now_iso(), "bench_ref": bench_id, "suite_id": suite_id,
           "probes_hash": "sha256:" + hashlib.sha256(
               json.dumps(probes, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:12],
           "total": total, "caught": caught, "catch_rate": catch_rate,
           "control_violations": control_violations, "ok": ok_all, "via": "cli"}
    target = _bench_catch_file(proj, bench_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(json.dumps({"ok": ok_all, "project": proj.name, "bench_id": bench_id,
                      "bench_ref": bench_id, "suite_id": suite_id,
                      "report": f"RPT-DM-{suite_id}", "probes_file": str(probes_file),
                      "snapshot_project": snapshot_project, "members_hash": manifest.get("members_hash"),
                      "status": "judged", "total": total, "caught": caught,
                      "catch_rate": catch_rate, "control_violations": control_violations,
                      "gate": "pass" if ok_all else "blocking",
                      "probes": details, "catch_file": str(target),
                      "note": "抓住率非 1.0 或阴性探针误报时阻断转守护；系统不内置执行者，"
                              "注入版本由外置执行者提供"},
                     ensure_ascii=False, indent=2))
    return None


def cmd_bench_trend(proj, args):
    """标尺卷跨版本趋势：收敛判定 + 唤醒事件 + 是否该从训练转守护。

    只读：scores.jsonl 与报告是唯一事实源；不改分数、不改标尺卷、不写任何状态文件。
    收敛 = 最近 window 个策略版本的 mean_total 极差 ≤ eps 且该窗口内无 F1。
    """
    bench_id, manifest, manifest_file = _load_bench_manifest(
        proj, getattr(args, "bench", "") or getattr(args, "bench_id", ""))
    window = max(2, int(getattr(args, "window", 3) or 3))
    try:
        eps = float(getattr(args, "eps", 0.10) or 0.10)
    except (TypeError, ValueError):
        die("eps 须为数字", "VALIDATION")
    series = _bench_version_series(proj, bench_id)
    by_candidate, candidate_comparisons = _bench_candidate_series(proj, bench_id)

    wake_events = []
    # ① 缺陷模式跨版本命中：同一场景在 ≥2 个版本都吃到 F1/F2
    hits = {}
    for s in series:
        for sid in (s["failed_scenarios"] or []):
            hits.setdefault(sid, []).append(s["strategy_version"])
    for sid, vers in sorted(hits.items()):
        if len(vers) >= 2:
            wake_events.append({"type": "defect_recur", "scenario_id": sid,
                                "versions": vers, "occurrences": len(vers),
                                "basis": "同一冻结标尺卷上同一场景的 F1/F2 跨版本再次出现"})
    # ② 分数回退：较上一版本下降 ≥ eps
    for prev, cur in zip(series, series[1:]):
        if (isinstance(prev.get("mean_total"), (int, float))
                and isinstance(cur.get("mean_total"), (int, float))
                and prev["mean_total"] - cur["mean_total"] >= eps):
            wake_events.append({"type": "score_regression",
                                "from": prev["strategy_version"],
                                "to": cur["strategy_version"],
                                "delta": round(prev["mean_total"] - cur["mean_total"], 2)})
    # ③ 同版本重跑不稳定：span > eps（判据或环境没锁住）
    for s in series:
        if s["mean_total_span"] and s["mean_total_span"] > eps:
            wake_events.append({"type": "unstable_rerun",
                                "strategy_version": s["strategy_version"],
                                "span": s["mean_total_span"]})
    # ④ 未观测：版本有分数但报告缺失，无法判缺陷是否复发
    for s in series:
        if s["failed_scenarios"] is None:
            wake_events.append({"type": "missing_observation",
                                "strategy_version": s["strategy_version"],
                                "suite_ids": s["suite_ids"],
                                "basis": "报告缺失，缺陷复发与回退判定不完整"})

    tail = [s for s in series if isinstance(s.get("mean_total"), (int, float))][-window:]
    converged, spread = False, None
    if len(tail) >= window:
        vals = [s["mean_total"] for s in tail]
        spread = round(max(vals) - min(vals), 2)
        converged = spread <= eps and sum(s["f1_count"] for s in tail) == 0
    # ⑤ 抓住率：最近一次探针判定未通过（或从未注入探针）
    catch_rows = _load_catch_rows(proj, bench_id)
    last_catch = catch_rows[-1] if catch_rows else None
    catch = {"records": len(catch_rows), "catch_rate": None, "ok": None,
             "suite_id": None, "control_violations": None, "run_at": None}
    if last_catch:
        catch.update({"catch_rate": last_catch.get("catch_rate"),
                      "ok": last_catch.get("ok"),
                      "suite_id": last_catch.get("suite_id"),
                      "control_violations": last_catch.get("control_violations"),
                      "run_at": last_catch.get("run_at")})
        if last_catch.get("ok") is not True:
            wake_events.append({"type": "catch_miss",
                                "catch_rate": last_catch.get("catch_rate"),
                                "control_violations": last_catch.get("control_violations"),
                                "suite_id": last_catch.get("suite_id"),
                                "basis": "注入缺陷未被考卷全部抓住（或阴性探针误报）"})
    else:
        wake_events.append({"type": "catch_unmeasured",
                            "basis": "从未做探针判定（未注入缺陷版本），抓住率不可判"})

    gate_file = paths.project_bench_dir(proj.name) / f"{bench_id}.gate.json"
    gate = None
    if gate_file.is_file():
        try:
            gate = load_json(gate_file)
        except (OSError, json.JSONDecodeError):
            gate = None
    blocking = [e for e in wake_events
                if e["type"] in ("defect_recur", "score_regression",
                                 "catch_miss", "catch_unmeasured")]
    mode = "guarded" if (converged and not blocking) else "training"
    reasons = []
    if len(tail) < window:
        reasons.append(f"可判版本不足：需要最近 {window} 个策略版本，现有 {len(series)} 个")
    elif not converged:
        if spread is not None and spread > eps:
            reasons.append(f"最近 {window} 版 mean_total 极差 {spread} > eps {eps}（未收敛）")
        if sum(s["f1_count"] for s in tail) > 0:
            reasons.append("窗口内仍有 F1（阻断级缺陷），不许转守护")
    if blocking:
        reasons.append(f"存在 {len(blocking)} 个阻断型唤醒事件"
                       "（缺陷复发/分数回退/抓住率未达标或未测）")
    print(json.dumps({
        "ok": True, "project": proj.name, "bench_id": bench_id,
        "bench_ref": bench_id, "manifest_file": str(manifest_file),
        "pass_line": manifest.get("pass_line"),
        "scores_file": str(paths.bench_scores_file(proj.name, bench_id)),
        "versions": len(series), "window": window, "eps": eps,
        "series": series,
        "by_candidate": by_candidate,
        "candidate_comparisons": candidate_comparisons,
        "convergence": {"converged": converged, "spread": spread,
                        "window_versions": [s["strategy_version"] for s in tail],
                        "f1_in_window": sum(s["f1_count"] for s in tail)},
        "wake_events": wake_events,
        "catch": catch,
        "gate": gate,
        "gate_alignment": (None if gate is None else {
            "decided": gate.get("mode"),
            "suggested": mode,
            "aligned": gate.get("mode") == mode,
            "decided_at": gate.get("decided_at"),
            "decided_by": gate.get("decided_by"),
            "pr_id": gate.get("pr_id"),
        }),
        "recommendation": {"mode": mode, "reasons": reasons,
                           "note": "建议值不改系统状态：转守护由人确认后改审批策略/巡检节奏"},
    }, ensure_ascii=False, indent=2))
    return None


def _rubric_vnum(ref):
    m = re.search(r"rubric-v(\d+)", str(ref or ""))
    return int(m.group(1)) if m else 0


def _latest_rubric_vnum(proj):
    """本项目 rubrics/ 下最高的判据版本号（没有则 0）。"""
    best = 0
    rdir = proj.root / "rubrics"
    if rdir.is_dir():
        for p in rdir.glob("rubric-v*.json"):
            best = max(best, _rubric_vnum(p.stem))
    return best


def _bench_roles(proj, manifests):
    """卷角色：primary=其判据版本是本项目最新（要覆盖成绩）；archive=旧判据版本留档。

    判据升版会留一堆同族旧卷，它们记录了历史版本的分数，不应再按「空卷」告警——
    否则每升一版就永久多一条假告警，覆盖指标失去意义。
    """
    latest = _latest_rubric_vnum(proj)
    roles = {}
    for bid, manifest in manifests.items():
        vnum = _rubric_vnum(manifest.get("rubric_ref"))
        roles[bid] = "primary" if vnum >= latest else "archive"
    return roles, latest


def cmd_bench_list(proj, _args):
    """标尺卷清单（只读）：卷面元数据 + 成绩行数 + 最近一行 + 抓住率 + 探针 + 闸门。

    以本项目 bench/<BENCH>.json 清单为准枚举；不解包 _benches/ 快照内容，
    快照完整性只在 bench-run / bench-score 时按 members_hash 校验。
    """
    bdir = paths.project_bench_dir(proj.name)
    items = []
    manifests = {}
    if bdir.is_dir():
        for p in sorted(bdir.glob("BENCH-*.json")):
            m = re.match(r"^(BENCH-\d{3,})\.json$", p.name)
            if not m:
                continue
            bench_id = m.group(1)
            if bench_id.endswith(".gate"):
                continue
            try:
                manifest = load_json(p)
            except (OSError, json.JSONDecodeError) as e:
                items.append({"bench_id": bench_id, "broken": f"清单损坏：{e}"})
                continue
            if not isinstance(manifest, dict):
                items.append({"bench_id": bench_id, "broken": "清单须为 JSON 对象"})
                continue
            rows = _load_bench_score_rows(bdir / f"{bench_id}.scores.jsonl")
            catches = _load_catch_rows(proj, bench_id)
            last = rows[-1] if rows else None
            last_catch = catches[-1] if catches else None
            gate_file = bdir / f"{bench_id}.gate.json"
            gate = None
            if gate_file.is_file():
                try:
                    gate = load_json(gate_file)
                except (OSError, json.JSONDecodeError):
                    gate = None
            manifests[bench_id] = manifest
            members = [str(x) for x in (manifest.get("members") or [])]
            items.append({
                "bench_id": bench_id,
                "base_project": manifest.get("base_project"),
                "frozen_at": manifest.get("frozen_at"),
                "frozen_by": manifest.get("frozen_by"),
                "note": manifest.get("note") or "",
                "rubric_ref": manifest.get("rubric_ref") or BENCH_DEFAULT_RUBRIC,
                "pass_line": manifest.get("pass_line", BENCH_DEFAULT_PASS_LINE),
                "members": members,
                "members_count": len(members),
                "members_hash": manifest.get("members_hash"),
                "scores": {
                    "rows": len(rows),
                    "strategy_versions": len({str(r.get("strategy_version") or "")
                                              for r in rows if r.get("strategy_version")}),
                    "last": None if last is None else {
                        k: last.get(k) for k in ("run_at", "strategy_version", "candidate",
                                                 "suite_id", "repeat", "mean_total",
                                                 "pass_rate", "f1_count", "via")},
                },
                "catch": {
                    "records": len(catches),
                    "catch_rate": (last_catch or {}).get("catch_rate"),
                    "ok": (last_catch or {}).get("ok"),
                    "run_at": (last_catch or {}).get("run_at"),
                    "total": (last_catch or {}).get("total"),
                    "caught": (last_catch or {}).get("caught"),
                    "control_violations": (last_catch or {}).get("control_violations"),
                    "status": "unmeasured" if not catches else (
                        "pass" if (last_catch or {}).get("ok") else "blocking"),
                },
                "probes": _bench_probes_file(proj, bench_id).is_file(),
                "gate": None if not isinstance(gate, dict) else {
                    k: gate.get(k) for k in ("mode", "strategy_version", "decided_at",
                                             "decided_by", "pr_id")},
            })
    roles, latest = _bench_roles(proj, manifests)
    for it in items:
        it["role"] = roles.get(it["bench_id"], "primary")
    with_scores = [x for x in items if (x.get("scores") or {}).get("rows")]
    print(json.dumps({
        "ok": True,
        "project": proj.name,
        "benches": items,
        "summary": {
            "benches": len(items),
            "with_scores": len(with_scores),
            "empty": len(items) - len(with_scores),
            "score_rows": sum((x.get("scores") or {}).get("rows") or 0 for x in items),
            "catch_measured": sum(1 for x in items
                                  if (x.get("catch") or {}).get("status") != "unmeasured"),
            "primary": sum(1 for x in items if x.get("role") == "primary"),
            "archive": sum(1 for x in items if x.get("role") == "archive"),
            "primary_empty": sum(1 for x in items
                                 if x.get("role") == "primary"
                                 and not (x.get("scores") or {}).get("rows")),
            "latest_rubric_vnum": latest,
        },
        "note": "只读清单：role=primary 是本项目最新判据版本的卷（要求有成绩）；"
                "role=archive 是旧判据版本留档（成绩为 0 不算告警）。"
                "scores.rows=0 表示该卷没被任何版本跑过；"
                "catch.status=unmeasured 表示未注入缺陷版本，抓住率不可判（不等于 100%）",
    }, ensure_ascii=False, indent=2))
    return None


def cmd_canary_result(proj, _args):
    """金丝雀巡检结果（只读）：读 bench/CANARY-RESULT.json，不触发新巡检。"""
    target = paths.project_bench_dir(proj.name) / "CANARY-RESULT.json"
    if not target.is_file():
        print(json.dumps({"ok": True, "project": proj.name, "exists": False,
                          "file": str(target),
                          "note": "尚无巡检结果：由人在控制台或 CLI 执行 canary 生成"
                                  "（一次性副本注入，不改活库）"}, ensure_ascii=False, indent=2))
        return None
    try:
        data = load_json(target)
    except (OSError, json.JSONDecodeError) as e:
        die(f"金丝雀结果文件损坏：{e}", "VALIDATION", {"file": str(target)})
    if not isinstance(data, dict):
        die("金丝雀结果须为 JSON 对象", "VALIDATION", {"file": str(target)})
    canaries = data.get("canaries") or []
    statuses = {}
    for c in canaries:
        st = str((c or {}).get("status") or ("caught" if (c or {}).get("caught") else "unknown"))
        statuses[st] = statuses.get(st, 0) + 1
    print(json.dumps({
        "ok": bool(data.get("ok")),
        "project": proj.name,
        "exists": True,
        "file": str(target),
        "generated_at": data.get("generated_at"),
        "version": data.get("version"),
        "counts": {"total": len(canaries), "by_status": statuses},
        "canaries": canaries,
    }, ensure_ascii=False, indent=2))
    return None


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
    # ⑥ 标尺卷成绩覆盖：空卷等于没有计量（卷存在但从未跑分）
    bench_coverage, bench_roles, bench_archive = {}, {}, []
    manifests = {}
    for p in sorted(paths.project_bench_dir(proj.name).glob("BENCH-*.json")):
        if p.name.endswith((".scores.jsonl", ".gate.json", ".catch.jsonl", ".probes.json")):
            continue
        bid = p.stem
        try:
            manifests[bid] = load_json(p)
        except (OSError, json.JSONDecodeError):
            manifests[bid] = {}
        bench_coverage[bid] = len(_load_bench_score_rows(paths.bench_scores_file(proj.name, bid)))
    role_map, latest_rubric = _bench_roles(proj, manifests)
    for bid in bench_coverage:
        bench_roles[bid] = role_map[bid]
        if role_map[bid] == "archive":
            bench_archive.append(bid)
    # 只有主卷（最新判据版本）的空成绩才算告警；旧判据版本留档卷不再计
    warnings = [f"标尺卷 {bid} 无成绩行（0 行）：主卷未被任何版本跑过，"
                "bench-trend 无法据此判收敛"
                for bid in bench_coverage
                if bench_roles[bid] == "primary" and bench_coverage[bid] == 0]
    # ⑦ 提示词覆盖必须带正文指纹（否则改了什么、A/B 对应哪版都对不上）
    prompt_overrides = []
    try:
        self_store = PR._load_store()
        for role, rs in sorted((self_store.get("roles") or {}).items()):
            for pname, ov in sorted((rs.get("overrides") or {}).items()):
                entry = {"role": role, "project": pname,
                         "version": ov.get("version"),
                         "prompt_sig": ov.get("prompt_sig"),
                         "sig_recorded": bool(ov.get("prompt_sig")),
                         "note": ov.get("note") or ""}
                prompt_overrides.append(entry)
                if not ov.get("prompt_sig"):
                    warnings.append(f"提示词覆盖 {role}@{pname} v{ov.get('version')} 无正文指纹："
                                    "无法与运行事件 prompt_sig 对照，建议重存一次以补指纹")
    except Exception as e:  # 提示词库损坏不该让巡检整体失败
        warnings.append(f"提示词库读取失败：{e}")
    strict = bool(getattr(_args, "strict", False))
    if strict:
        problems = problems + warnings
    ok = not problems
    print(json.dumps({"project": proj.name, "ok": ok, "problems": problems,
                      "warnings": warnings,
                      "bench_coverage": bench_coverage,
                      "bench_roles": bench_roles,
                      "bench_archive": bench_archive,
                      "latest_rubric_vnum": latest_rubric,
                      "prompt_overrides": prompt_overrides,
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
                hrs = (clock.now(t.tzinfo) - t).total_seconds() / 3600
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
    if (not re.fullmatch(r"[A-Za-z0-9_\-\u4e00-\u9fff]+", name)
            or name.startswith(("_", "."))):
        die(f"项目名只能含字母/数字/下划线/连字符/中文，且不能以 _/. 开头：{name}",
            "VALIDATION")


def cmd_delete_project(args):
    """删除项目（不可恢复）；拒绝删除 default，拒绝存在未关闭场景集的项目。"""
    name = args.name
    if name == DEFAULT_PROJECT:
        die("default 项目不可删除（它是缺省项目）", "CONFLICT")
    proj = Project(name)
    if proj.is_bench_snapshot:
        die("标尺卷只读快照不可删除；如需变更请冻结新卷（如 BENCH-002）", "CONFLICT",
            {"bench_snapshot": name, "read_only": True})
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
    if proj.is_bench_snapshot:
        die("标尺卷只读快照不可重命名；如需变更请冻结新卷（如 BENCH-002）", "CONFLICT",
            {"bench_snapshot": old, "read_only": True})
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

    p = sub.add_parser("init-rubric",
                       help="【人专属】初始化/复制判据集（--version 必填；--from 缺省 rubric-v1）")
    p.add_argument("--version", default="",
                   help="目标判据集版本（必填，如 rubric-v1 / rubric-v2；重名 CONFLICT）")
    p.add_argument("--from", dest="from_version", default="",
                   help="来源判据集版本（缺省 rubric-v1；仅复制结构并改 version）")
    p.set_defaults(func=cmd_init_rubric)

    p = sub.add_parser("rubrics", help="列出全部判据集及全文（评分维度/通过规则/失败分级）")
    p.set_defaults(func=cmd_rubrics)

    p = sub.add_parser("rubric-retarget",
                       help="【人专属】批量把场景卡 acceptance_ref 迁到新判据集（维度号不变）")
    p.add_argument("--from", dest="from_version", required=True, metavar="rubric-v2")
    p.add_argument("--to", dest="to_version", required=True, metavar="rubric-v3")
    p.add_argument("--confirm", action="store_true",
                   help="缺省只打印将改动的清单，加上才写活库（走提案批准同一路径）")
    p.set_defaults(func=cmd_rubric_retarget)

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

    p = sub.add_parser("friction", help="四项摩擦指标聚合（错误率/调用密度/自省返工率/绕行率）")
    p.add_argument("--days", default=FRICTION_DEFAULT_DAYS,
                   help="统计窗口天数（默认 30）")
    p.add_argument("--check-offbook", "--offbook", dest="check_offbook", action="store_true",
                   help="显式执行绕行巡检（mtime 基线比对，追加 op=suspect_offbook 归档事件）")
    p.add_argument("--grace-seconds", "--grace", dest="grace_seconds",
                   default=OFFBOOK_GRACE_SECONDS,
                   help="绕行巡检 grace 窗口秒数（默认 300）")
    p.set_defaults(func=cmd_friction)

    p = sub.add_parser("canary", help="【人专属】金丝雀缺陷巡检（临时副本注入，不改活库）")
    p.set_defaults(func=cmd_canary)

    p = sub.add_parser("bench-freeze",
                       help="【人专属】冻结标尺卷（只读快照副本 + 冻结清单；卷号只增不改）")
    p.add_argument("--bench-id", "--id", dest="bench_id", default="",
                   help="标尺卷编号（如 BENCH-001；缺省自动递增）")
    p.add_argument("--scenario", "--scenarios", dest="scenarios", action="append", default=[],
                   help="成员场景编号（可重复，或逗号分隔；也可用 --members）")
    p.add_argument("--members", action="append", default=[],
                   help="成员清单（逗号分隔或 JSON 数组，可重复）")
    p.add_argument("members_pos", nargs="*", help="位置参数形式的成员场景编号（可选）")
    p.add_argument("--suite", "--from-suite", dest="suite", default="",
                   help="按已有场景集成员冻结")
    p.add_argument("--rubric-ref", default="", help="判据集引用（缺省按成员 acceptance_ref / rubric-v1）")
    p.add_argument("--pass-line", default="", help="通过线（默认 4.0，0-5）")
    p.add_argument("--note", default="", help="冻结备注")
    p.add_argument("--by", "--frozen-by", dest="frozen_by", default="",
                   help="冻结人（缺省取执行者上下文或 human）")
    p.set_defaults(func=cmd_bench_freeze)

    p = sub.add_parser("bench-run",
                       help="【人专属】按标尺卷生成一次性基准场景集（不改活库业务与只读快照）")
    p.add_argument("--bench", "--bench-id", dest="bench", default="",
                   help="标尺卷编号（如 BENCH-001；活项目 bench/ 清单）")
    p.add_argument("--run-id", dest="run_id", default="", help="本次基准运行标识")
    p.add_argument("--repeat", default="", help="重复序号（默认 1）")
    p.add_argument("--candidate", default="",
                   help="考生标识（谁在应考，≤40 字符；缺省取智能体身份）。"
                        "隔离须由外置执行者保证：不同考生用不同令牌与不同 run_id 前缀")
    p.set_defaults(func=cmd_bench_run)

    p = sub.add_parser("bench-score",
                       help="【人专属】按标尺卷与场景集从对应报告出分，幂等追加 scores.jsonl")
    p.add_argument("--bench", "--bench-id", dest="bench", default="",
                   help="标尺卷编号（如 BENCH-001）")
    p.add_argument("--suite", "--suite-id", dest="suite", default="",
                   help="场景集编号 SUITE-xxxx")
    p.add_argument("--repeat", default="", help="重复序号（缺省取场景集记录或 1）")
    p.add_argument("--strategy-version", dest="strategy_version", default="",
                   help="本机管理员无 agent_id 时的策略版本兜底（行内 via=cli）")
    p.set_defaults(func=cmd_bench_score)

    p = sub.add_parser("bench-trend",
                       help="标尺卷跨版本趋势：收敛判定 + 四类唤醒事件 + 训练/守护建议（只读）")
    p.add_argument("--bench", "--bench-id", dest="bench", default="",
                   help="标尺卷编号（如 BENCH-001）")
    p.add_argument("--window", default="3", help="收敛判定窗口版本数（默认 3，最小 2）")
    p.add_argument("--eps", default="0.10", help="收敛容差（默认 0.10，与方差门同阈值）")
    p.set_defaults(func=cmd_bench_trend)

    p = sub.add_parser("bench-catch",
                       help="考卷抓住率判定：注入缺陷被对应卡抓住的比例（只读报告，追加 catch.jsonl）")
    p.add_argument("--bench", "--bench-id", dest="bench", default="",
                   help="标尺卷编号（如 BENCH-001）")
    p.add_argument("--suite", "--suite-id", dest="suite", default="",
                   help="场景集编号 SUITE-xxxx（取该集报告的评测条目判定）")
    p.add_argument("--probes", default="",
                   help="探针清单路径（缺省 bench/<卷>.probes.json）")
    p.set_defaults(func=cmd_bench_catch)

    p = sub.add_parser("bench-list",
                       help="标尺卷清单（只读）：卷面元数据 + 成绩行数 + 最近一行 + 抓住率 + 闸门")
    p.set_defaults(func=cmd_bench_list)

    p = sub.add_parser("canary-result",
                       help="金丝雀巡检结果（只读，不触发新巡检）")
    p.set_defaults(func=cmd_canary_result)

    p = sub.add_parser("check", help="数据一致性巡检（孤儿引用/网格一致/id 复用 + 成绩覆盖/提示词指纹）")
    p.add_argument("--strict", action="store_true",
                   help="把 warnings（空卷/无指纹覆盖）升格为 problems，进程以非零退出")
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
    p.add_argument("--actor", default="", help="评估方（记入报告与流转历史；服务端注入优先）")
    p.add_argument("--bench-ref", default="", help="标尺卷编号（可选坐标，如 BENCH-001）")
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
    # 标尺卷快照只读保护：统一入口拦截任何写操作（propose/approve/update/delete 等）
    if proj.is_bench_snapshot and args.cmd not in BENCH_SNAPSHOT_READ_COMMANDS:
        die(f"项目 {proj.name} 是标尺卷只读快照，拒绝写操作 {args.cmd}；"
            f"如需变更请对活项目冻结新卷（如 BENCH-002）",
            "CONFLICT", {"bench_snapshot": proj.name, "command": args.cmd,
                         "read_only": True})
    args.func(proj, args)


if __name__ == "__main__":
    main()