#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""agents.py — 智能体注册表与令牌管理（Python 标准库，零依赖）。

存储 projects/_agents.json（全局单文件，平铺风格与 projects/ 一致）：
  {version, agents:[{agent_id, name, display_name, role, token_prefix,
                     token_hash, scopes{project:[groups]}, status, expires_at,
                     created_at, created_by, rotated_at, last_seen_at, notes,
                     strategy_version}]}

strategy_version 为可选字符串或 null，由人维护；评估报告按令牌映射注入
（不由评估者自报），与审批策略整数 version（auto:policy-vN）互不混用。

令牌策略：
  - 格式 sfk_<env>_<agent_id 后 4 位>_<随机串>（secrets.token_urlsafe(24)）；
  - 只落盘 sha256(token)，比较用 hmac.compare_digest；
  - 明文仅在创建/轮换响应里返回一次；
  - 不把 token 传给 forge.py。

last_seen_at 更新节流：内存缓存每 30 秒落盘一次，避免高频写文件。
"""

import hashlib
import hmac
import json
import secrets
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import contract as C  # noqa: E402  角色预设（角色即权限契约）
import paths  # noqa: E402  数据根解析（SF_PROJECTS_DIR）
import clock  # noqa: E402  当前时间单点（SF_NOW 可冻结）

ROOT = paths.ROOT
AGENTS_FILE = paths.projects_dir() / "_agents.json"
TOKEN_TTL_DEFAULT_DAYS = None      # None = 永不过期
LAST_SEEN_FLUSH_INTERVAL = 30.0    # 秒

_lock = threading.Lock()
_last_seen_cache = {}              # agent_id -> (timestamp, dirty)
_loaded = {"mtime": None, "data": None}


def _now_iso():
    return clock.now().isoformat(timespec="seconds")


def _hash_token(token):
    return "sha256:" + hashlib.sha256(token.encode("utf-8")).hexdigest()


def _load():
    """读注册表（按 mtime 缓存；并发读多写少，粗锁足够）。"""
    with _lock:
        if not AGENTS_FILE.exists():
            return {"version": 1, "agents": []}
        mtime = AGENTS_FILE.stat().st_mtime
        if _loaded["data"] is None or mtime != _loaded["mtime"]:
            try:
                _loaded["data"] = json.loads(AGENTS_FILE.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                return {"version": 1, "agents": []}
            _loaded["mtime"] = mtime
        return _loaded["data"]


def _save(data):
    """写回注册表（原子写；更新缓存）。"""
    AGENTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = AGENTS_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(AGENTS_FILE)
    with _lock:
        _loaded["data"] = data
        _loaded["mtime"] = AGENTS_FILE.stat().st_mtime


class RoleScopeError(ValueError):
    """角色与能力组不匹配（非 custom 角色的组必须等于预设组）。"""

    def __init__(self, role, expected, given):
        self.role = role
        self.expected = expected
        self.given = given
        super().__init__(
            f"角色 {role} 的能力组固定为 {expected}，收到 {given}；"
            f"需要自由组合请把角色改为 custom")


def _check_role_scopes(role, scopes):
    """校验「角色即权限契约」：非 custom 角色逐项目的组必须等于预设组。"""
    role = C.resolve_role(role)
    if role not in C.ROLE_PRESETS:
        raise ValueError(f"未知角色 {role}（可选：{list(C.ROLE_PRESETS)}）")
    expected = C.role_groups(role)
    if expected is None:            # custom：自由组合
        return
    exp = sorted(set(expected))
    if not scopes:
        raise RoleScopeError(role, exp, [])
    for proj, groups in scopes.items():
        got = sorted(set(groups or []))
        if got != exp:
            raise RoleScopeError(role, exp, got)


def effective_role(agent):
    """实际生效角色：非 custom 角色但能力组已偏离预设时，返回 custom（防止名实不符）。"""
    role = C.resolve_role((agent or {}).get("role") or "")
    expected = C.role_groups(role)
    if expected is None:
        return "custom"
    exp = sorted(set(expected))
    scopes = agent.get("scopes") or {}
    if not scopes:
        return "custom"
    for groups in scopes.values():
        if sorted(set(groups or [])) != exp:
            return "custom"
    return role


def _check_strategy_version(value):
    """策略版本坐标：字符串或 null（由人维护；不得复用审批策略整数 version）。"""
    if value is not None and not isinstance(value, str):
        raise ValueError("strategy_version 须为字符串或 null")
    return value


def _public(agent):
    """脱敏视图：不含 token_hash；只留 token_prefix，并附角色生效情况。"""
    view = {k: v for k, v in agent.items() if k != "token_hash"}
    view.setdefault("strategy_version", None)
    eff = effective_role(agent)
    view["effective_role"] = eff
    view["role_drift"] = bool(C.resolve_role((agent or {}).get("role") or "") != eff)
    return view


def public_view(agent):
    """对外调用的脱敏视图（server 与 CLI 共用）。"""
    return _public(agent)


def create_agent(name, role, scopes, expires_days=None, notes="", created_by="console",
                 display_name=None, env="live", strategy_version=None):
    """新建智能体并签发令牌。返回 (agent_view, token)。"""
    data = _load()
    if any(a["name"] == name for a in data["agents"]):
        raise ValueError(f"智能体名称 {name} 已存在")
    _check_strategy_version(strategy_version)
    _check_role_scopes(role, scopes)
    agent_id = "agt-" + secrets.token_hex(3)
    rand = secrets.token_urlsafe(24)
    token = f"sfk_{env}_{agent_id[-4:]}_{rand}"
    expires_at = None
    if expires_days:
        expires_at = (clock.now()
                      + timedelta(days=int(expires_days))).isoformat(timespec="seconds")
    agent = {
        "agent_id": agent_id,
        "name": name,
        "display_name": display_name or name,
        "role": role,
        "token_prefix": token[:16] + "…",
        "token_hash": _hash_token(token),
        "scopes": scopes or {},
        "status": "active",
        "expires_at": expires_at,
        "created_at": _now_iso(),
        "created_by": created_by,
        "rotated_at": None,
        "last_seen_at": None,
        "notes": notes or "",
        "strategy_version": strategy_version,
    }
    data["agents"].append(agent)
    _save(data)
    return _public(agent), token


def find_by_token(token):
    """令牌 → 智能体（常数时间比较）。返回 agent dict 或 None；
    过期/停用的也返回（由调用方判 status/expires_at 决定 401 细节）。"""
    if not token or not token.startswith("sfk_"):
        return None
    h = _hash_token(token)
    for a in _load()["agents"]:
        if a.get("token_hash") and hmac.compare_digest(a["token_hash"], h):
            return a
    return None


def find_by_id(agent_id):
    for a in _load()["agents"]:
        if a["agent_id"] == agent_id:
            return a
    return None


def find_by_name(name):
    for a in _load()["agents"]:
        if a["name"] == name:
            return a
    return None


def is_expired(agent):
    if not agent.get("expires_at"):
        return False
    try:
        return datetime.fromisoformat(agent["expires_at"]) <= clock.now()
    except ValueError:
        return False


def touch_last_seen(agent_id):
    """记最近活跃（30 秒节流落盘）。"""
    now = time.time()
    with _lock:
        prev = _last_seen_cache.get(agent_id)
        if prev and now - prev[0] < LAST_SEEN_FLUSH_INTERVAL:
            _last_seen_cache[agent_id] = (now, True)
            return
        _last_seen_cache[agent_id] = (now, False)
    data = _load()
    for a in data["agents"]:
        if a["agent_id"] == agent_id:
            a["last_seen_at"] = _now_iso()
    _save(data)


def update_agent(agent_id, patch):
    """局部更新（name/display_name/role/scopes/status/expires_at/notes/strategy_version）。"""
    data = _load()
    for a in data["agents"]:
        if a["agent_id"] == agent_id:
            allowed = ("name", "display_name", "role", "scopes",
                       "status", "expires_at", "notes", "strategy_version")
            if "strategy_version" in patch:
                _check_strategy_version(patch["strategy_version"])
            if "role" in patch or "scopes" in patch:
                _check_role_scopes(patch.get("role", a.get("role")),
                                   patch.get("scopes", a.get("scopes") or {}))
            for k, v in patch.items():
                if k not in allowed:
                    raise ValueError(f"不允许更新的字段：{k}")
                a[k] = v
            _save(data)
            return _public(a)
    return None


def rotate_token(agent_id, env="live"):
    """轮换令牌：旧令牌立即失效，返回新明文令牌（仅此次返回）。"""
    data = _load()
    for a in data["agents"]:
        if a["agent_id"] == agent_id:
            rand = secrets.token_urlsafe(24)
            token = f"sfk_{env}_{agent_id[-4:]}_{rand}"
            a["token_hash"] = _hash_token(token)
            a["token_prefix"] = token[:16] + "…"
            a["rotated_at"] = _now_iso()
            _save(data)
            return token
    return None


def delete_agent(agent_id):
    data = _load()
    before = len(data["agents"])
    data["agents"] = [a for a in data["agents"] if a["agent_id"] != agent_id]
    if len(data["agents"]) == before:
        return False
    _save(data)
    return True


def list_agents():
    return [_public(a) for a in _load()["agents"]]


def agent_stats_from_events(events, hours=24):
    """每智能体近 N 小时调用统计（从事件对象序列聚合）。"""
    cutoff = clock.now() - timedelta(hours=hours)
    stats = {}
    for e in events:
        if not isinstance(e, dict):
            continue
        try:
            if datetime.fromisoformat(e["ts"]) < cutoff:
                continue
        except (ValueError, KeyError, TypeError):
            continue
        aid = e.get("agent_id")
        if not aid:
            continue
        s = stats.setdefault(aid, {"calls": 0, "failed": 0, "denied": 0})
        s["calls"] += 1
        if e.get("status") == "fail":
            s["failed"] += 1
        elif e.get("status") == "denied":
            s["denied"] += 1
    return stats


def agent_stats(events_file, hours=24):
    """每智能体近 N 小时调用统计（从单一日志文件聚合，保留旧接口）。"""
    try:
        lines = Path(events_file).read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    events = []
    for line in lines[-2000:]:
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return agent_stats_from_events(events, hours=hours)
