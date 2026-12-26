#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""policy.py — 项目级审批策略（assisted 模式）与自动生效判定。

设计口径（v0.12）：
- 审批策略是「项目级、人授权、版本化」的文件（projects/<项目>/approval-policy.json）；
- 三段式：不可逆 op 永不自动（NEVER_AUTO_OPS）；可自动 op 须同时满足硬条件与配额
  （SUPPORTED_OPS，v1 只放开 new_scenario）；其余一律人审；
- 自动生效≠免校验：条件判定只决定「谁来拍板」，七字段/锚点/判据校验仍在
  forge.cmd_propose 与 apply_proposal 里完整执行；
- 判定失败必须给出可读的 deferred_reason（智能体据此改写，而不是反复重试）。

仅用 Python 标准库。
"""

import json
import unicodedata
from copy import deepcopy
from datetime import datetime

import clock  # noqa: E402  当前时间单点（SF_NOW 可冻结）

POLICY_FILE = "approval-policy.json"

# v1 只放开「新建场景」：可撤回、可观察、影响面局部。
SUPPORTED_OPS = ("new_scenario",)
# 不可逆或会丢信息的 op：无论策略怎么写都不自动（写策略时就拒收）。
NEVER_AUTO_OPS = ("delete_scenario", "merge", "deprecate", "status_change")

DEFAULT_OP = {
    "enabled": True,
    "max_per_day": 3,
    "max_unreviewed": 6,
    "similarity_threshold": 0.6,
}

LIMITS = {
    "max_per_day": (0, 20),
    "max_unreviewed": (0, 50),
    "similarity_threshold": (0.3, 0.95),
}


class PolicyError(Exception):
    """策略校验失败（forge 捕获后转统一错误码）。"""

    def __init__(self, message, code="VALIDATION", details=None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.details = details or {}


def default_policy():
    return {
        "version": 0,
        "mode": "human",
        "ops": {},
        "updated_at": None,
        "updated_by": None,
        "note": "",
    }


def load(proj):
    """读项目策略；文件不存在时返回默认（human）。解析失败按默认并标注损坏。"""
    path = proj.root / POLICY_FILE
    if not path.exists():
        return default_policy()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        base = default_policy()
        base["broken"] = True
        return base
    base = default_policy()
    base.update({k: v for k, v in data.items() if k in base or k == "broken"})
    if not isinstance(base.get("ops"), dict):
        base["ops"] = {}
    return base


def save(proj, policy):
    path = proj.root / POLICY_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(policy, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _num(value, field, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PolicyError(f"{field} 须为数字，收到 {value!r}", details={"field": field})
    if not (low <= value <= high):
        raise PolicyError(f"{field} 须在 {low}–{high} 之间，收到 {value}",
                          details={"field": field, "range": [low, high]})
    return value


def validate(payload, current):
    """把 set 请求合并到现有策略上，逐字段校验，返回新策略（不含 version/时间）。"""
    if not isinstance(payload, dict) or not payload:
        raise PolicyError("策略载荷必须是非空对象：{mode, ops?, note?}",
                          code="MISSING_FIELD", details={"missing": ["mode 或 ops"]})
    mode = payload.get("mode", current.get("mode", "human"))
    if mode not in ("human", "assisted"):
        raise PolicyError(f"mode 须为 human 或 assisted，收到 {mode!r}",
                          details={"allowed": ["human", "assisted"]})
    ops = deepcopy(current.get("ops") or {})
    incoming = payload.get("ops", {}) or {}
    if not isinstance(incoming, dict):
        raise PolicyError("ops 须为对象：{op: {enabled, max_per_day, ...}}")
    for op, cfg in incoming.items():
        if op in NEVER_AUTO_OPS:
            raise PolicyError(f"{op} 属不可自动 op（不可逆/高影响），永不开放自动生效",
                              details={"never_auto": list(NEVER_AUTO_OPS)})
        if op not in SUPPORTED_OPS:
            raise PolicyError(f"暂不支持自动生效的 op：{op}",
                              details={"allowed": list(SUPPORTED_OPS),
                                       "never_auto": list(NEVER_AUTO_OPS)})
        if not isinstance(cfg, dict):
            raise PolicyError(f"ops.{op} 须为对象")
        merged = {**DEFAULT_OP, **(ops.get(op) or {})}
        if "enabled" in cfg:
            if not isinstance(cfg["enabled"], bool):
                raise PolicyError(f"ops.{op}.enabled 须为布尔值")
            merged["enabled"] = cfg["enabled"]
        if "max_per_day" in cfg:
            merged["max_per_day"] = int(_num(cfg["max_per_day"], "max_per_day", *LIMITS["max_per_day"]))
        if "max_unreviewed" in cfg:
            merged["max_unreviewed"] = int(_num(cfg["max_unreviewed"], "max_unreviewed",
                                               *LIMITS["max_unreviewed"]))
        if "similarity_threshold" in cfg:
            merged["similarity_threshold"] = float(_num(cfg["similarity_threshold"],
                                                        "similarity_threshold",
                                                        *LIMITS["similarity_threshold"]))
        ops[op] = merged
    note = payload.get("note", current.get("note", ""))
    if not isinstance(note, str):
        raise PolicyError("note 须为字符串")
    return {"mode": mode, "ops": ops, "note": note}


# ---------------------------------------------------------------- 判定

def _norm(text):
    s = unicodedata.normalize("NFKC", str(text or "")).lower()
    keep = []
    for ch in s:
        if ch.isalnum() or "\u4e00" <= ch <= "\u9fff":
            keep.append(ch)
    return "".join(keep)


def _bigrams(text):
    s = _norm(text)
    if len(s) < 2:
        return set()
    return {s[i:i + 2] for i in range(len(s) - 1)}


def similarity(a, b):
    """字符 bigram Jaccard（零依赖）。用于挡住「同一道题换个说法」的重复出题。"""
    ga, gb = _bigrams(a), _bigrams(b)
    if not ga or not gb:
        return 0.0
    return round(len(ga & gb) / len(ga | gb), 3)


def _rubric_ok(ref, rubric_dims):
    if "#" not in (ref or ""):
        return False
    ver, dim = ref.split("#", 1)
    return dim in (rubric_dims.get(ver) or set())


def evaluate(pr, policy, ctx):
    """判定一条提案能否自动生效。返回 (ok, reason, meta)。

    ctx: {persona_ids:set, task_axis_ids:set, rubric_dims:{ver:set(dim)},
          scenarios:[card], auto_today:int, auto_unreviewed:int}
    reason 是可读的 defer 原因（ok=True 时为 policy 命中说明）。
    """
    op = pr.get("op", "")
    if policy.get("mode") != "assisted":
        return False, "policy_mode:human", {}
    cfg = (policy.get("ops") or {}).get(op)
    if not cfg:
        return False, f"policy_op_not_enabled:{op}", {}
    if not cfg.get("enabled"):
        return False, f"policy_op_disabled:{op}", {}

    if op != "new_scenario":
        return False, f"policy_op_unsupported:{op}", {}

    sc = pr.get("scenario") or {}
    sid = str(sc.get("id") or "")
    anchor = str(sc.get("persona_anchor") or "")
    if anchor not in ctx.get("persona_ids", set()):
        return False, f"persona_unknown:{anchor}", {}
    axis = str(sc.get("task_axis") or "")
    if axis not in ctx.get("task_axis_ids", set()):
        return False, f"task_axis_unknown:{axis or '（空）'}", {}
    ref = str(sc.get("acceptance_ref") or "")
    if not _rubric_ok(ref, ctx.get("rubric_dims") or {}):
        return False, f"rubric_unresolved:{ref}", {}
    existing = ctx.get("existing_ids") or set()
    retired = ctx.get("retired_ids") or set()
    if sid in existing:
        return False, f"id_conflict:{sid}", {}
    if sid in retired:
        return False, f"id_retired:{sid}", {}

    threshold = float(cfg.get("similarity_threshold") or 0.6)
    best_sid, best = "", 0.0
    for other in ctx.get("scenarios") or []:
        if other.get("id") == sid or other.get("status") == "deprecated":
            continue
        score = similarity(sc.get("task"), other.get("task"))
        if score > best:
            best, best_sid = score, other.get("id", "")
    if best >= threshold and best_sid:
        return False, f"similar_to:{best_sid}({best:.2f})", {"similarity": best,
                                                             "similar_to": best_sid}
    daily = int(cfg.get("max_per_day") or 0)
    if ctx.get("auto_today", 0) >= daily:
        return False, f"quota_daily:{ctx.get('auto_today', 0)}/{daily}", {}
    unreviewed = int(cfg.get("max_unreviewed") or 0)
    if ctx.get("auto_unreviewed", 0) >= unreviewed:
        return False, (f"quota_unreviewed:{ctx.get('auto_unreviewed', 0)}/{unreviewed}"),
    return True, "policy_conditions_met", {"similarity": best}


# ---------------------------------------------------------------- 用量与统计

def _is_auto_policy(entry):
    return str(entry.get("approval") or "").startswith("auto:policy")


def usage(entries, today_prefix=""):
    """从台账算用量：今日自动生效数 + 尚未评估的自动卡数（不另存状态）。"""
    auto_sids, today = set(), 0
    for e in entries:
        if e.get("op") != "created" or not _is_auto_policy(e):
            continue
        sid = e.get("scenario_id") or ""
        if sid:
            auto_sids.add(sid)
            if today_prefix and str(e.get("ts") or "").startswith(today_prefix):
                today += 1
    reported = {e.get("scenario_id") for e in entries if e.get("op") == "report"}
    return {"auto_today": today, "auto_unreviewed": len(auto_sids - reported)}


def stats(entries):
    """自动生效治理指标：占比 / 未评估 / 首轮 F1F2（观察期用）。"""
    created = [e for e in entries if e.get("op") == "created" and e.get("scenario_id")]
    auto = [e for e in created if _is_auto_policy(e)]
    auto_sids = {e.get("scenario_id") for e in auto}
    first_eval = {}
    for e in entries:
        if e.get("op") != "report":
            continue
        sid = e.get("scenario_id")
        if sid and sid not in first_eval:
            first_eval[sid] = e.get("failure_level") or ""
    reported = set(first_eval)
    failed = [sid for sid in auto_sids
              if first_eval.get(sid) in ("F1", "F2")]
    return {
        "auto_created_total": len(auto_sids),
        "auto_share": round(len(auto_sids) / len(created), 3) if created else 0,
        "auto_unreviewed": len(auto_sids - reported),
        "auto_failed_first_eval": len(failed),
        "auto_failed_scenarios": sorted(failed),
    }


def view(proj, entries):
    """读策略的完整视图：策略 + 生效范围 + 当前用量 + 支持/禁止清单。"""
    policy = load(proj)
    today = clock.now().strftime("%Y-%m-%d")
    use = usage(entries, today)
    effective = []
    if policy.get("mode") == "assisted":
        for op, cfg in (policy.get("ops") or {}).items():
            if cfg.get("enabled"):
                effective.append(op)
    return {
        "project": proj.name,
        "policy": policy,
        "effective": {"mode": policy.get("mode", "human"), "auto_ops": effective},
        "usage": use,
        "supported_ops": list(SUPPORTED_OPS),
        "never_auto_ops": list(NEVER_AUTO_OPS),
    }
