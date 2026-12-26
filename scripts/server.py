#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""server.py — Scenario Forge 本地薄服务（Python 标准库，零依赖）。

多项目支持：所有 API 带 project 参数（POST 体 > 查询串 > default）。
职责（与 forge.py 单点业务逻辑一致，HTTP 只做转接）：
  1. 托管 web/console.html 及 web/ 下的前端静态资源（GET /、/js/*、/styles/*）；
  2. 提供 JSON API（端点契约见 scripts/contract.py，OpenAPI 见 /openapi.json）。

错误模型：统一 {"error":{code,message,details}}，HTTP 状态按 code 映射：
  MISSING_FIELD/VALIDATION→400，NOT_FOUND→404，CONFLICT→409，
  TIMEOUT→504，UNKNOWN→500。

部署边界（默认本地回环、无鉴权）：
  --token T   开启令牌鉴权。管理员凭据：X-SF-Token 头，或控制台经
              POST /api/session/pair 配对获得的 sf_session 会话 Cookie（12h）；
              智能体凭据：Authorization: Bearer sfk_… 或 X-SF-Agent-Token 头，
              按「项目 × 能力组」scope 授权（见 contract.TOOL_GROUPS）
  --cors      允许跨源（默认仅同源；开启会增加所有 API 的 CORS 头）
智能体调用日志：projects/_events/YYYY-MM-DD.jsonl（按日归档，单日超 64MB 分片；
含被拒请求，不记请求/响应正文）；旧版 projects/_agent_events.jsonl 与 .1 只读兼容。
长操作：无异步任务接口，同步超时 30s（超时返回 TIMEOUT，建议拆小）。
"""

import argparse
import hashlib
import hmac
import json
import os
import secrets
import re
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from contextlib import contextmanager
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

try:
    import fcntl
except ImportError:  # pragma: no cover - 非 POSIX 平台退化为进程内锁
    fcntl = None

sys.path.insert(0, str(Path(__file__).resolve().parent))
import contract as C  # noqa: E402
import agents as AG   # noqa: E402
import paths  # noqa: E402  数据根解析（SF_PROJECTS_DIR）
import prompts as PR  # noqa: E402
import clock  # noqa: E402  当前时间单点（SF_NOW 可冻结）
import mcp_http as MH  # noqa: E402  远程接入：MCP Streamable HTTP 传输层（POST /mcp）

ROOT = Path(__file__).resolve().parent.parent
FORGE = ROOT / "scripts" / "forge.py"
MCP = ROOT / "scripts" / "mcp-server.py"
WEB = ROOT / "web"
CONSOLE = WEB / "console.html"
ASSET_TYPES = {
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".json": "application/json; charset=utf-8",
}

MAX_BODY = 64 * 1024        # 64 KB
DEFAULT_PROJECT = "default"  # 未指定 project 时的回落项目（与智能体 scope 校验同口径）
FORGE_TIMEOUT = 30          # 同步超时；批量操作建议拆小（无异步任务接口）
STATE = {"token": "", "cors": False, "sessions": {}}   # sessions: sid → expires_ts
SESSION_TTL = 12 * 3600     # 管理员会话有效期（秒）
PROJECTS_DIR = paths.projects_dir()
EVENTS_FILE = PROJECTS_DIR / "_agent_events.jsonl"   # 旧版日志：只读兼容，不再写入
EVENTS_DIR = paths.events_dir()                      # 按日归档目录（_events/）
EVENTS_MAX_BYTES = 64 * 1024 * 1024                  # 单日单分片上限 64MB
EVENTS_DAY_MAX_BYTES = EVENTS_MAX_BYTES              # 兼容别名（取较小值生效）
EVENTS_KEEP_DAYS = 180                               # 归档保留天数（惰性清理）
EVENTS_ROTATE_BYTES = EVENTS_MAX_BYTES               # 兼容旧常量名（同上，仅语义为分片上限）
RUNS_FILE = PROJECTS_DIR / "_runs.json"
RUNS_KEEP = 200
RUN_STALLED_AFTER = 30 * 60             # 无心跳超过 30 分钟读时算 stalled


def err_payload(code, message, details=None):
    """结构化错误体（与 contract.ERROR_CODES 对齐）。"""
    return {"error": {"code": code, "message": message, "details": details or {}}}


def parse_sferr(stderr):
    """解析 forge stderr 的 [SFERR] 机器行 → (error dict, http code) 或 None。"""
    for line in reversed(stderr.splitlines()):
        if line.startswith("[SFERR]"):
            try:
                e = json.loads(line[len("[SFERR]"):])
            except json.JSONDecodeError:
                continue
            code = e.get("code", "UNKNOWN")
            http = C.ERROR_CODES.get(code, {}).get("http", 400)
            return {"code": code, "message": e.get("message", ""), "details": e.get("details", {})}, http
    return None


def run_forge(args_list, stdin_text=None, actor=None):
    """调 forge.py，返回 (status_code, dict)。非零退出按 [SFERR] 行结构化报错。

    actor：服务端注入的执行者上下文（鉴权中间件产生），经环境变量
    SF_ACTOR_JSON 传子进程，由 forge.append_ledger 写入台账（有则写，不传递则不写）。
    """
    env = None
    if actor:
        env = dict(os.environ)
        env["SF_ACTOR_JSON"] = json.dumps(actor, ensure_ascii=False)
    try:
        proc = subprocess.run(
            [sys.executable, str(FORGE)] + args_list,
            capture_output=True, text=True, input=stdin_text, timeout=FORGE_TIMEOUT,
            env=env,
        )
    except subprocess.TimeoutExpired:
        return 504, err_payload("TIMEOUT",
                                f"forge 子进程超时（{FORGE_TIMEOUT}s），批量操作建议拆小")
    if proc.returncode == 0:
        try:
            return 200, json.loads(proc.stdout)
        except json.JSONDecodeError:
            return 200, {"raw": proc.stdout}
    parsed = parse_sferr(proc.stderr)
    if parsed:
        body, http = parsed
        return http, {"error": body}
    # 无 SFERR 的失败：若 stdout 仍是合法 JSON（如 check 发现问题仍输出报告），透传
    try:
        return 200, json.loads(proc.stdout)
    except (json.JSONDecodeError, ValueError):
        msg = proc.stderr.strip() or proc.stdout.strip() or "forge.py 执行失败"
        return 500, err_payload("UNKNOWN", msg)


def project_arg(project):
    """把项目名转成 forge.py 参数；空值用缺省。"""
    return ["--project", project] if project else []


PAGE_LIMIT_DEFAULT = 20
PAGE_LIMIT_MAX = 500


class PaginationError(Exception):
    """分页参数校验失败（统一映射 VALIDATION 400）。"""
    def __init__(self, field, message):
        super().__init__(message)
        self.field = field
        self.message = message


def _pagination(q, default_limit=PAGE_LIMIT_DEFAULT, max_limit=PAGE_LIMIT_MAX):
    """统一解析 HTTP 查询串 limit/offset：默认值、上限夹紧、非法值 VALIDATION。"""
    def parse(raw, field, allow_zero):
        if raw is None or raw == "":
            return None
        s = str(raw).strip()
        ok_digits = bool(re.fullmatch(r"\d+", s)) if s else False
        if not ok_digits:
            if field == "limit":
                raise PaginationError(field, "limit 须为正整数（1-500）")
            raise PaginationError(field, "offset 须为非负整数")
        n = int(s)
        if n == 0 and not allow_zero:
            raise PaginationError(field, "limit 须为正整数（1-500）")
        return n
    lim_raw = parse(q.get("limit"), "limit", allow_zero=False)
    lim = default_limit if lim_raw is None else min(lim_raw, max_limit)
    off_raw = parse(q.get("offset"), "offset", allow_zero=True)
    off = 0 if off_raw is None else off_raw
    return lim, off


def _page_window(items, limit, offset):
    """对已排序列表做内存分页切片，返回 (选中, total, count, offset, limit, truncated)。"""
    total = len(items)
    sel = items[offset:offset + limit]
    return sel, total, len(sel), offset, limit, offset + len(sel) < total


# ------------------------------------------------------------ 智能体：路径映射 / 事件 / 运行

# 端点 → 工具与能力组（由契约能力矩阵推导；未命中 = 自由端点）
PATH_TO_TOOL, PATH_TO_GROUP = {}, {}
for _cap, _cli, _http, _tool in C.CAPABILITIES:
    if _http and _tool:
        _m, _sep, _p = _http.partition(" ")
        if _p.startswith("/api/"):
            PATH_TO_TOOL[_p] = _tool
            PATH_TO_GROUP[_p] = C.TOOL_TO_GROUP.get(_tool)
# 元端点事件也记工具名（不裸露内部路径）
PATH_TO_TOOL["/api/whoami"] = "sf_whoami"
PATH_TO_TOOL["/api/run-heartbeat"] = "sf_heartbeat"
PATH_TO_TOOL["/api/agent-kit"] = "agent-kit（接入包生成）"
PATH_TO_TOOL["/api/agent-activity"] = "agent-activity（调用记录查询）"

# 智能体可调的元端点（任何有效令牌；会话端口点除外）与禁调的管理端点
AGENT_META_PATHS = ({e["path"] for e in C.AGENT_ENDPOINTS}
                    - {"/api/session/pair", "/api/session/logout"})
AGENT_ADMIN_PATHS = ({e["path"] for e in C.AGENT_ADMIN_ENDPOINTS}
                     | {"/api/session/pair", "/api/session/logout"})


def _now_iso():
    return clock.now().isoformat(timespec="seconds")


def _iso_from_ts(ts):
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


_EVENTS_THREAD_LOCK = threading.Lock()


def _events_dir():
    return Path(EVENTS_DIR)


def _max_event_bytes():
    return min(EVENTS_MAX_BYTES, EVENTS_DAY_MAX_BYTES, EVENTS_ROTATE_BYTES)


@contextmanager
def _events_mutex():
    """事件归档互斥（进程内锁 + 文件锁）；跨线程/跨进程保护分片选择与追加。"""
    base = _events_dir()
    base.mkdir(parents=True, exist_ok=True)
    lock_path = paths.events_lock_file(base_dir=base)
    with _EVENTS_THREAD_LOCK:
        fh = None
        try:
            fh = open(lock_path, "a+", encoding="utf-8")
            if fcntl is not None:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            yield base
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


def _event_day(ev):
    """优先按事件 ts 的本地日期归档；缺失/非法 ts 退回当前日期。"""
    ts = ev.get("ts") if isinstance(ev, dict) else None
    if isinstance(ts, str):
        try:
            return datetime.fromisoformat(ts).date().isoformat()
        except ValueError:
            pass
    return clock.now().date().isoformat()


def _cleanup_old_events(base=None):
    """惰性清理：只删 _events/ 下文件名日期早于保留期的归档（不动旧版日志）。"""
    base = Path(base) if base is not None else _events_dir()
    cutoff = (clock.now().date()
              - timedelta(days=EVENTS_KEEP_DAYS)).isoformat()
    if not base.is_dir():
        return
    try:
        entries = list(base.iterdir())
    except OSError:
        return
    for p in entries:
        parsed = paths.parse_events_filename(p.name)
        if not parsed or not p.is_file():
            continue
        if parsed[0] < cutoff:
            try:
                p.unlink()
            except OSError:
                pass


def _log_agent_event(ev):
    """追加智能体调用事件到按日归档（_events/YYYY-MM-DD[-NN].jsonl）。

    - 单日当前分片写满 64MB 后追加切到下一分片（-02、-03…）；
    - 进程内线程锁 + 文件锁串行化追加与分片选择，单次 O_APPEND 写入；
    - 写入后惰性清理 180 天前归档；
    - 事件字段原样落盘（可选 section/endpoint 仅透传记录，不记请求正文）。
    """
    try:
        day = _event_day(ev)
        line = (json.dumps(ev, ensure_ascii=False) + "\n").encode("utf-8")
        max_bytes = _max_event_bytes()
        with _events_mutex() as base:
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
            if size > 0 and size + len(line) > max_bytes:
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
        _cleanup_old_events(_events_dir())
    except OSError:
        pass


def _iter_file_events(path):
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            yield json.loads(line)
        except json.JSONDecodeError:
            continue


def _iter_events():
    """按时间正序产出事件：旧版轮转文件在前，随后按日/分片升序读归档。"""
    _cleanup_old_events(_events_dir())
    for f in (Path(str(EVENTS_FILE) + ".1"), EVENTS_FILE):
        yield from _iter_file_events(f)
    for f in paths.events_archive_files(base_dir=_events_dir()):
        yield from _iter_file_events(f)


def _read_events(project=None, agent_id=None, status=None, since=None, run_id=None,
                 limit=100, offset=0):
    """倒序（最新在前）读事件日志并过滤；筛选全部在分页前生效。
    返回 {total, count, limit, offset, truncated, items}。"""
    items = []
    for e in _iter_events():
        if project and e.get("project") != project:
            continue
        if agent_id and e.get("agent_id") != agent_id:
            continue
        if status and e.get("status") != status:
            continue
        if run_id and e.get("run_id") != run_id:
            continue
        if since:
            try:
                if datetime.fromisoformat(e["ts"]) < datetime.fromisoformat(since):
                    continue
            except (KeyError, ValueError):
                continue
        items.append(e)
    items.reverse()
    total = len(items)
    sel = items[offset:offset + limit]
    return {"total": total, "count": len(sel), "limit": limit, "offset": offset,
            "truncated": offset + len(sel) < total, "items": sel}


def _activity_stats(project=None):
    """近 24h 调用聚合（按项目过滤，不受 agent_id/status/since/limit/offset 影响）。

    给控制台指标卡与总览状态卡用，避免按当前页数组计算失真：
    calls/failed/denied 含全部调用；agent_* 仅统计真实智能体（排除 admin/local-anon/invalid-token）；
    last_agent 为近 24h 最近一次智能体调用摘要。
    """
    cutoff = clock.now() - timedelta(hours=24)
    stats = {"calls": 0, "failed": 0, "denied": 0,
             "agent_calls": 0, "agent_failed": 0, "agent_denied": 0,
             "last_agent": None}
    for e in _iter_events():
        if project and e.get("project") != project:
            continue
        try:
            if datetime.fromisoformat(e["ts"]) < cutoff:
                continue
        except (KeyError, ValueError, TypeError):
            continue
        status = e.get("status")
        stats["calls"] += 1
        if status == "fail":
            stats["failed"] += 1
        elif status == "denied":
            stats["denied"] += 1
        aid = e.get("agent_id")
        if aid and aid not in ("admin", "local-anon", "invalid-token"):
            stats["agent_calls"] += 1
            if status == "fail":
                stats["agent_failed"] += 1
            elif status == "denied":
                stats["agent_denied"] += 1
            stats["last_agent"] = {
                k: e.get(k) for k in ("tool", "ts", "status", "agent_id", "project", "target")
                if e.get(k) is not None}
    return stats


def _load_runs():
    try:
        return json.loads(RUNS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"version": 1, "runs": []}


def _save_runs(store):
    RUNS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = RUNS_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(store, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(RUNS_FILE)


def _upsert_run(agent, project, run_id, note=None, status=None):
    """登记/心跳一次运行（保留最近 RUNS_KEEP 条；无 run_id 不归并）。"""
    if not run_id:
        return
    store = _load_runs()
    runs = store.setdefault("runs", [])
    run = next((r for r in runs if r.get("run_id") == run_id), None)
    if run is None:
        run = {"run_id": run_id,
               "agent_id": (agent or {}).get("agent_id") or "unknown",
               "agent_name": (agent or {}).get("name") or "",
               "project": project or "default",
               "started_at": _now_iso(), "status": "running", "work_refs": []}
        runs.append(run)
    if agent:
        run["agent_id"] = agent.get("agent_id")
        run["agent_name"] = agent.get("name")
        run["project"] = project or run.get("project")
    run["last_heartbeat"] = _now_iso()
    if note:
        run["note"] = str(note)[:200]
    if status in ("running", "completed", "failed"):
        run["status"] = status
        if status in ("completed", "failed"):
            run["ended_at"] = _now_iso()
    store["runs"] = runs[-RUNS_KEEP:]
    _save_runs(store)


def _runs_view(project=None, agent_id=None, status=None):
    """运行列表（最新在前；running 超 30 分钟无心跳读时算 stalled）。"""
    out = []
    now = time.time()
    for r in _load_runs().get("runs", []):
        view = dict(r)
        try:
            if (view.get("status", "running") == "running"
                    and now - datetime.fromisoformat(view["last_heartbeat"]).timestamp()
                    > RUN_STALLED_AFTER):
                view["status"] = "stalled"
        except (KeyError, ValueError, OSError):
            pass
        if project and view.get("project") != project:
            continue
        if agent_id and view.get("agent_id") != agent_id:
            continue
        if status and view.get("status") != status:
            continue
        out.append(view)
    out.reverse()
    return out


def _agent_view(agent):
    """脱敏视图（去 token_hash；附 effective_role / role_drift）。"""
    return AG.public_view(agent)


def _allowed_tools(agent):
    """智能体全量可用工具（元工具 + 所有授权项目的组合并集，剔除人专属）。"""
    tools = set(C.AGENT_META_TOOLS)
    for groups in agent.get("scopes", {}).values():
        for g in groups:
            tools.update(C.TOOL_GROUPS.get(g, []))
    return sorted(tools - C.HUMAN_ONLY_TOOLS)


class Handler(BaseHTTPRequestHandler):
    server_version = f"ScenarioForge/{C.VERSION}"

    # ------------------------------------------------------------ 下发
    def _send(self, code, payload, set_cookie=None):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        rid = self.headers.get("X-Request-Id") or uuid.uuid4().hex[:12]
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Request-Id", rid)
        self.send_header("X-SF-Version", C.VERSION)
        if STATE["cors"]:
            self.send_header("Access-Control-Allow-Origin", "*")
        if set_cookie:
            self.send_header("Set-Cookie", set_cookie)
        self.end_headers()
        self.wfile.write(body)
        # 智能体事件落盘（鉴权中间件登记过事件时）；被拒路径已在 _deny 落盘
        ev = getattr(self, "_ev", None)
        if ev:
            ev["http_status"] = code
            ev["duration_ms"] = int((time.time() - getattr(self, "_ev_start", time.time())) * 1000)
            if (code >= 400 and isinstance(payload, dict) and payload.get("error")):
                ev["status"] = "fail"
                ev["error_code"] = payload["error"].get("code")
            _log_agent_event(ev)
            self._ev = None

    def _send_html(self, html_text):
        body = html_text.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-SF-Version", C.VERSION)
        self.end_headers()
        self.wfile.write(body)

    def _err(self, code, message, details=None, http=None):
        http = http or C.ERROR_CODES.get(code, {}).get("http", 400)
        return self._send(http, err_payload(code, message, details))

    def _page_or_none(self, q, default_limit=PAGE_LIMIT_DEFAULT):
        """解析分页参数；非法时已发 400 VALIDATION 并返回 None。"""
        try:
            return _pagination(q, default_limit)
        except PaginationError as e:
            self._err("VALIDATION", e.message, {"field": e.field})
            return None

    def _try_serve_static(self, path):
        """托管 web/ 下的前端静态资源；拒绝目录穿越与非白名单后缀。"""
        rel = path.lstrip("/")
        if not rel or rel.startswith("api/"):
            return False
        target = (WEB / rel).resolve()
        web_root = WEB.resolve()
        if web_root not in target.parents or not target.is_file():
            return False
        ctype = ASSET_TYPES.get(target.suffix.lower())
        if not ctype:
            return False
        body = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-SF-Version", C.VERSION)
        self.end_headers()
        self.wfile.write(body)
        return True

    # ------------------------------------------------------------ 通用
    def _read_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            return None
        return self.rfile.read(length).decode("utf-8") if length else ""

    def _project_of(self, q, payload=None):
        """项目名优先级：POST 体 project > 查询串 project > default。

        缺省回落到 default（与智能体 scope 校验同一口径）：此前缺省返回空串，
        会让只授权了 default 的智能体收到"项目 default 不在授权范围"的误导 403。
        """
        if payload and payload.get("project"):
            return str(payload["project"])
        return str(q.get("project") or "") or DEFAULT_PROJECT

    # 端点参数别名：外部智能体常按直觉写 suite/demand/scenario/bench，
    # 缺规范字段名时按别名补齐（显式字段优先，不覆盖）。
    PAYLOAD_ALIASES = {"suite": "suite_id", "demand": "demand_id",
                       "scenario": "scenario_id", "bench": "bench_ref",
                       "status": "to", "evidence_json": "evidence"}

    def _alias_payload(self, payload):
        if not isinstance(payload, dict):
            return payload
        for src, dst in self.PAYLOAD_ALIASES.items():
            if src in payload and dst not in payload:
                payload[dst] = payload[src]
        return payload

    # ------------------------------------------------------------ 鉴权中间件（设计文档 §5.3）
    def _session_id(self):
        for pair in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = pair.strip().partition("=")
            if k == "sf_session" and v:
                return v
        return ""

    def _origin_ok(self):
        """Cookie 鉴权的 POST 需同源（浏览器必带 Origin；缺省视为工具调用放行）。"""
        origin = self.headers.get("Origin")
        if not origin:
            return True
        try:
            return urlparse(origin).netloc == (self.headers.get("Host") or "")
        except ValueError:
            return False

    def _credential(self):
        """凭据优先级：管理员头 > 管理员 Cookie > 智能体令牌 > 匿名。
        返回 (kind, agent)；kind ∈ admin|session|agent|anon。"""
        h = self.headers.get("X-SF-Token")
        if STATE["token"] and h and hmac.compare_digest(h, STATE["token"]):
            return "admin", None
        if STATE["token"]:
            sid = self._session_id()
            exp = STATE["sessions"].get(sid) if sid else None
            if exp and exp > time.time():
                return "session", None
        tok = ""
        authz = self.headers.get("Authorization") or ""
        if authz.startswith("Bearer "):
            tok = authz[len("Bearer "):].strip()
        tok = tok or (self.headers.get("X-SF-Agent-Token") or "").strip()
        if tok.startswith("sfk_"):
            return "agent", AG.find_by_token(tok)
        return "anon", None

    def _target_of(self):
        """从请求里提取目标 id（尽力而为，仅记 id 不记正文）。"""
        src = dict(getattr(self, "_q", {}) or {})
        src.update(getattr(self, "_payload", {}) or {})
        for k in ("scenario", "scenario_id", "suite", "suite_id", "demand", "demand_id",
                  "pr_id", "run_id", "agent_id", "name"):
            v = src.get(k)
            if v:
                return str(v)[:64]
        return None

    def _make_event(self, path, proj, agent, target=None):
        """构造一条调用事件（字段见设计文档 §4.5）。"""
        kind = self._cred[0] if getattr(self, "_cred", None) else "anon"
        ua = self.headers.get("User-Agent") or ""
        if agent:
            aid, aname = agent.get("agent_id"), agent.get("name")
        elif kind in ("admin", "session"):
            aid, aname = "admin", "admin"
        elif kind == "agent":
            aid, aname = "invalid-token", ""
        else:
            aid, aname = "local-anon", "本机"
        ev = {
            "ts": _now_iso(),
            "request_id": self.headers.get("X-Request-Id") or uuid.uuid4().hex[:12],
            "agent_id": aid,
            "agent_name": aname,
            "role": (agent or {}).get("role"),
            "project": proj or "default",
            "tool": PATH_TO_TOOL.get(path) or path,
            "group": PATH_TO_GROUP.get(path),
            "target": target or self._target_of(),
            "status": "ok",
            "error_code": None,
            "http_status": None,
            "duration_ms": None,
            "run_id": self.headers.get("X-SF-Run-Id") or None,
            "via": self.headers.get("X-SF-Via") or ("console" if "Mozilla" in ua else "http"),
            "client": self.headers.get("X-SF-Client") or (ua[:60] or "unknown"),
        }
        # 可选自省坐标（为后续「自省返工率」预留）：仅在请求带对应字段时透传记录
        src = dict(getattr(self, "_q", {}) or {})
        payload = getattr(self, "_payload", None)
        if isinstance(payload, dict):
            src.update(payload)
        for k in ("section", "endpoint"):
            v = src.get(k)
            if v:
                ev[k] = str(v)[:128]
        # 支撑内容戳：该角色在此项目当前生效的提示词版本（项目覆盖优先）。
        # 取不到就留 None，绝不因元数据故障影响请求本身。
        role = ev.get("role")
        if role:
            try:
                import prompts as _PR
                info = _PR.get_prompt(role, ev.get("project") or "default")
                ev["prompt_role"] = info.get("role")
                ev["prompt_version"] = info.get("version")
                ev["prompt_source"] = info.get("source")
                _md = info.get("md") or ""
                ev["prompt_sig"] = (
                    hashlib.sha256(_md.encode("utf-8")).hexdigest()[:12] if _md else None)
            except Exception:
                pass
        return ev

    def _begin_event(self, path, proj, agent):
        """登记待落盘事件（响应发送时补 status/耗时）；智能体带 run_id 时刷心跳。"""
        self._ev = self._make_event(path, proj, agent)
        self._ev_start = time.time()
        if agent and self._ev["run_id"]:
            _upsert_run(agent, proj, run_id=self._ev["run_id"])

    def _deny(self, code, message, details, agent=None, path="", proj=""):
        """拒绝：先记 denied 事件再应答。"""
        ev = self._make_event(path, proj, agent)
        ev.update({"status": "denied", "error_code": code,
                   "http_status": C.ERROR_CODES.get(code, {}).get("http", 400),
                   "duration_ms": 0})
        _log_agent_event(ev)
        return self._err(code, message, details)

    def _auth_filter(self, path, proj):
        """鉴权与授权中间件。返回 True 放行；False 已应答。

        顺序（设计文档 §5.3）：凭据优先级 → 智能体五步校验
        （注册表/状态/过期 → 管理端点 → scope.project → 能力组 → 人专属硬拦）
        → 匿名+--token→401 → 放行前写执行者上下文。
        """
        self._ev = None
        self._cred = ("anon", None)
        self._actor = None
        kind, agent = self._credential()
        if kind in ("admin", "session"):
            if kind == "session" and self.command == "POST" and not self._origin_ok():
                self._deny("FORBIDDEN_SCOPE",
                           "会话 Cookie 的 POST 须同源请求（Origin 校验未通过）",
                           {"origin": self.headers.get("Origin") or ""})
                return False
            self._cred = (kind, None)
            self._actor = {"actor_type": "human", "actor_name": "admin",
                           "via": "token" if kind == "admin" else "session"}
            self._begin_event(path, proj, None)
            return True
        if kind == "agent":
            if agent is None:
                self._deny("UNAUTHORIZED", "智能体令牌无效（不存在或已被删除/轮换）",
                           {"token_prefix": (self.headers.get("X-SF-Agent-Token")
                                             or (self.headers.get("Authorization") or ""))[0:12] + "…"})
                return False
            if agent.get("status") != "active":
                self._deny("UNAUTHORIZED", f"智能体 {agent['name']} 已停用",
                           {"status": agent.get("status")}, agent, path, proj)
                return False
            if AG.is_expired(agent):
                self._deny("UNAUTHORIZED", f"智能体 {agent['name']} 令牌已过期",
                           {"expires_at": agent.get("expires_at")}, agent, path, proj)
                return False
            AG.touch_last_seen(agent["agent_id"])
            self._cred = ("agent", agent)
            self._actor = {"actor_type": "agent", "actor_id": agent["agent_id"],
                           "actor_name": agent["name"],
                           "actor_role": AG.effective_role(agent),
                           "strategy_version": agent.get("strategy_version"),
                           "run_id": self.headers.get("X-SF-Run-Id") or None,
                           "via": self.headers.get("X-SF-Via") or "http"}
            # 契约自省可被任何有效智能体令牌拉取（不绑定项目 scope），并记事件以统计自省返工
            if path == "/api/contract":
                # 未显式给 project 时，自省事件记到该智能体唯一授权的项目上
                # （project 缺省回落 default 后，不能把事件错记到 default）
                requested = bool((self._payload or {}).get("project")
                                 or (self._q or {}).get("project"))
                ev_proj = proj
                if not requested:
                    scoped = sorted(agent.get("scopes") or {})
                    if len(scoped) == 1:
                        ev_proj = scoped[0]
                self._begin_event(path, ev_proj, agent)
                return True
            if path in AGENT_META_PATHS:
                self._begin_event(path, proj, agent)
                return True
            scopes = agent.get("scopes", {})
            tool = PATH_TO_TOOL.get(path)
            # 人专属硬拦优先于 scope / 管理员端点判断（全局端点无 project 语义，也必须拦住）
            if tool in C.HUMAN_ONLY_TOOLS:
                self._deny("HUMAN_ONLY", f"{tool} 为人专属操作，智能体不可调用",
                           {"tool": tool}, agent, path, proj)
                return False
            if path in AGENT_ADMIN_PATHS:
                self._deny("FORBIDDEN_SCOPE", "该端点为管理员专属，智能体不可调用",
                           {"path": path}, agent, path, proj)
                return False
            group = PATH_TO_GROUP.get(path)
            if group == "admin":
                # admin 组端点（建/改名项目等）不对智能体开放，且无法按项目鉴权
                self._deny("FORBIDDEN_SCOPE",
                           f"{path} 属 admin 能力组（全局管理端点），智能体不可调用",
                           {"path": path, "group": "admin"}, agent, path, proj)
                return False
            if proj not in scopes:
                self._deny("FORBIDDEN_SCOPE",
                           f"项目 {proj} 不在智能体 {agent['name']} 的授权范围",
                           {"project": proj, "allowed": sorted(scopes),
                            "hint": (f"请求未带 project 时回落 {DEFAULT_PROJECT}；"
                                     f"可在请求体或查询串显式指定 project")
                                    if proj == DEFAULT_PROJECT else
                                    "请求体或查询串的 project 须在 allowed 内"},
                           agent, path, proj)
                return False
            groups = scopes.get(proj) or []
            if group is not None and group not in groups:
                self._deny("FORBIDDEN_SCOPE",
                           f"能力组 {group} 未授权（项目 {proj or 'default'}）",
                           {"group": group, "project": proj or "default", "allowed": list(groups)},
                           agent, path, proj)
                return False
            self._begin_event(path, proj, agent)
            return True
        # 匿名：未开 --token 时视为本机管理员；开启则 401
        if STATE["token"]:
            self._deny("UNAUTHORIZED", "服务以 --token 启动，须带管理员凭据或智能体令牌",
                       {"session_pair": "/api/session/pair",
                        "hint": "控制台会弹出配对框；脚本请用 X-SF-Token 或 Bearer sfk_…"})
            return False
        self._begin_event(path, proj, None)
        return True

    def _forge(self, args_list, stdin_text=None):
        """带执行者上下文调 forge（SF_ACTOR_JSON 注入子进程环境）。"""
        return run_forge(args_list, stdin_text, actor=getattr(self, "_actor", None))

    def _do_preflight(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers",
                         "Content-Type, X-SF-Token, X-SF-Agent-Token, Authorization, "
                         "X-Request-Id, X-SF-Run-Id, X-SF-Project, Mcp-Session-Id, "
                         "MCP-Protocol-Version")
        self.send_header("Access-Control-Expose-Headers",
                         "Mcp-Session-Id, MCP-Protocol-Version, X-SF-Version")
        self.end_headers()

    # ------------------------------------------------------------ MCP Streamable HTTP（远程接入）
    def _mcp_ctx(self):
        """组装 /mcp 传输层上下文：凭据解析、可用工具、回环转发头复用服务端口径。"""
        q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
        kind, agent = self._credential()
        if kind == "agent" and agent:
            allowed = _allowed_tools(agent)
        elif kind == "agent":
            allowed = []
        else:
            allowed = sorted(set(C.TOOL_TO_GROUP) | C.AGENT_META_TOOLS)
        remote = self.client_address[0] if self.client_address else "127.0.0.1"
        forward = {}
        for k in ("Authorization", "X-SF-Agent-Token", "X-SF-Token", "Cookie", "X-SF-Run-Id"):
            v = self.headers.get(k)
            if v:
                forward[k] = v
        host = self.headers.get("Host") or f"127.0.0.1:{self.server.server_address[1]}"
        return {
            "host": "127.0.0.1", "port": self.server.server_address[1],
            "resolve_credential": self._credential,
            "credential_required": bool(STATE["token"]),
            "remote_ok": remote in ("127.0.0.1", "::1", "localhost"),
            "origin_ok": self._origin_ok(),
            "forward": forward,
            "allowed_tools": allowed,
            "stateless": str(q.get("stateless", "")) in ("1", "true"),
            "default_project": self.headers.get("X-SF-Project") or q.get("project") or "",
            "run_id": self.headers.get("X-SF-Run-Id") or "",
            "url": f"http://{host}{C.MCP_HTTP['path']}",
        }

    def _mcp(self, method, raw_body=b""):
        """MCP Streamable HTTP 入口：传输层细节全在 scripts/mcp_http.py。"""
        ctx = self._mcp_ctx()
        body = raw_body.encode("utf-8") if isinstance(raw_body, str) else (raw_body or b"")
        status, extra, payload = MH.handle(method, body, self.headers, ctx)
        payload = payload or b""
        self.send_response(status)
        if payload:
            self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("X-SF-Version", C.VERSION)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        if STATE["cors"]:
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Expose-Headers",
                             "Mcp-Session-Id, MCP-Protocol-Version, X-SF-Version")
        self.end_headers()
        if payload:
            self.wfile.write(payload)

    # ------------------------------------------------------------ GET
    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        self._q, self._payload, self._ev = q, {}, None
        proj = self._project_of(q)
        pa = project_arg(proj)
        path = u.path

        # MCP Streamable HTTP（远程接入）：GET 只回 405（无推送流）
        if path in (C.MCP_HTTP["path"], C.MCP_HTTP["path"] + "/"):
            return self._mcp("GET")

        # 页面与免鉴权自省（/、/health、/openapi.json 不查 token）
        if path in ("/", "/index.html", "/console"):
            if not CONSOLE.exists():
                return self._err("UNKNOWN", "web/console.html 不存在", http=500)
            return self._send_html(CONSOLE.read_text(encoding="utf-8"))
        if self._try_serve_static(path):
            return
        if path == "/health":
            nprojs = None
            try:
                for p in PROJECTS_DIR.iterdir():
                    # 只计真实项目目录：含 grid.json、且非 _ / . 前缀内部目录
                    if (p.is_dir() and not p.name.startswith(("_", "."))
                            and (p / "grid.json").is_file()):
                        nprojs = (nprojs or 0) + 1
            except OSError:
                nprojs = None
            return self._send(200, {
                "status": "ok", "name": "scenario-forge", "version": C.VERSION,
                "contract_version": C.CONTRACT_VERSION,
                "default_project": "default",
                "project_count": nprojs,
                "forge": str(FORGE.relative_to(ROOT)),
                "auth": ("token" if STATE["token"] else "none"),
                "timeout_s": FORGE_TIMEOUT,
                "mcp": {"stdio": "scripts/mcp-server.py",
                        "http": C.MCP_HTTP["path"],
                        "transport": C.MCP_HTTP["transport"]},
            })
        if path == "/openapi.json":
            base = f"http://127.0.0.1:{self.server.server_address[1]}"
            return self._send(200, C.openapi(base))
        if path == "/api/capabilities":
            return self._send(200, C.capabilities())
        if path == "/api/enums":
            return self._send(200, C.enums())
        if path == "/api/state-machines":
            return self._send(200, {"version": C.VERSION, "state_machines": C.STATE_MACHINES})

        # 其余 API 均过鉴权中间件（凭据 → scope → 能力组 → 人专属硬拦）
        if not self._auth_filter(path, proj):
            return
        if path == "/api/contract":
            try:
                data = C.describe(section=q.get("section") or None,
                                  endpoint=q.get("endpoint") or None)
            except ValueError as e:
                return self._err("VALIDATION", str(e),
                                 {"sections": C.CONTRACT_SECTIONS + ["all"]})
            return self._send(200, data)
        if path == "/api/friction":
            args = pa + ["friction"]
            if q.get("days"):
                args += ["--days", q["days"]]
            if str(q.get("offbook") or q.get("check_offbook") or "").strip().lower() in (
                    "1", "true", "yes", "on"):
                args += ["--check-offbook"]
            if q.get("grace_seconds"):
                args += ["--grace-seconds", q["grace_seconds"]]
            return self._send(*self._forge(args))
        if path == "/api/bench-trend":
            bench = q.get("bench") or q.get("bench_id") or ""
            if not bench:
                return self._err("MISSING_FIELD", "缺少 bench",
                                 {"missing": ["bench"]})
            args = pa + ["bench-trend", "--bench", bench]
            if q.get("window"):
                args += ["--window", q["window"]]
            if q.get("eps"):
                args += ["--eps", q["eps"]]
            return self._send(*self._forge(args))
        if path == "/api/canary":
            return self._send(*self._forge(pa + ["canary"]))
        if path == "/api/projects":
            return self._send(*self._forge(["projects"]))
        if path == "/api/projects/export":
            scope = q.get("scope") or "content"
            if scope not in ("content", "full"):
                return self._err("VALIDATION", f"未知导出范围 {scope!r}",
                                 {"allowed": ["content", "full"]})
            return self._send(*self._forge(pa + ["export-project", "--scope", scope]))
        if path == "/api/stats":
            return self._send(*self._forge(pa + ["stats"]))
        if path == "/api/benches":
            return self._send(*self._forge(pa + ["bench-list"]))
        if path == "/api/canary-result":
            return self._send(*self._forge(pa + ["canary-result"]))
        if path == "/api/check":
            # 巡检发现问题（rc!=0）时 forge 仍输出完整报告：run_forge 已透传为 (200, 报告)
            return self._send(*self._forge(pa + ["check"]))
        if path == "/api/scenarios":
            page = self._page_or_none(q, 20)
            if page is None:
                return
            limit, offset = page
            args = pa + ["list"]
            if q.get("status"):
                args += ["--status", q["status"]]
            if q.get("persona"):
                args += ["--persona", q["persona"]]
            if q.get("q"):
                args += ["--q", q["q"]]
            args += ["--limit", str(limit), "--offset", str(offset)]
            return self._send(*self._forge(args))
        if path == "/api/scenario-detail":
            sid = q.get("scenario", "")
            if not sid:
                return self._err("MISSING_FIELD", "缺少 scenario", {"missing": ["scenario"]})
            return self._send(*self._forge(pa + ["scenario-detail", "--scenario", sid]))
        if path == "/api/personas":
            return self._send(*self._forge(pa + ["personas"]))
        if path == "/api/rubrics":
            return self._send(*self._forge(pa + ["rubrics"]))
        if path == "/api/approval-policy":
            return self._send(*self._forge(pa + ["approval-policy"]))
        if path == "/api/grid":
            return self._send(*self._forge(pa + ["grid"]))
        if path == "/api/suite-detail":
            su = q.get("suite", "")
            if not su:
                return self._err("MISSING_FIELD", "缺少 suite", {"missing": ["suite"]})
            return self._send(*self._forge(pa + ["suite-detail", "--suite", su]))
        if path == "/api/ledger":
            page = self._page_or_none(q, 20)
            if page is None:
                return
            limit, offset = page
            args = pa + ["ledger", "--limit", str(limit), "--offset", str(offset)]
            if q.get("op"):
                args += ["--op", q["op"]]
            if q.get("q"):
                args += ["--q", q["q"]]
            if q.get("event"):
                args += ["--event", q["event"]]
            return self._send(*self._forge(args))
        if path == "/api/pending":
            page = self._page_or_none(q, 20)
            if page is None:
                return
            limit, offset = page
            args = pa + ["pending", "--limit", str(limit), "--offset", str(offset)]
            if q.get("status"):
                args += ["--status", q["status"]]
            if q.get("op"):
                args += ["--op", q["op"]]
            if q.get("q"):
                args += ["--q", q["q"]]
            return self._send(*self._forge(args))
        if path == "/api/demands":
            page = self._page_or_none(q, 20)
            if page is None:
                return
            limit, offset = page
            return self._send(*self._forge(pa + ["demands", "--limit", str(limit),
                                                 "--offset", str(offset)]))
        if path == "/api/reports":
            page = self._page_or_none(q, 20)
            if page is None:
                return
            limit, offset = page
            args = pa + ["reports", "--limit", str(limit), "--offset", str(offset)]
            if q.get("demand"):
                args += ["--demand", q["demand"]]
            return self._send(*self._forge(args))
        if path == "/api/suites":
            page = self._page_or_none(q, 20)
            if page is None:
                return
            limit, offset = page
            args = pa + ["suites", "--limit", str(limit), "--offset", str(offset)]
            if q.get("status"):
                args += ["--status", q["status"]]
            return self._send(*self._forge(args))
        if path == "/api/demand-detail":
            dm = q.get("demand", "")
            if not dm:
                return self._err("MISSING_FIELD", "缺少 demand", {"missing": ["demand"]})
            return self._send(*self._forge(pa + ["demand-detail", "--demand", dm]))
        # ---- 智能体：元端点（whoami / agent-kit / agent-activity / prompts / runs）
        if path == "/api/whoami":
            kind, agent = self._cred
            all_tools = sorted(set(C.TOOL_TO_GROUP) | C.AGENT_META_TOOLS)
            if kind == "agent":
                return self._send(200, {"kind": "agent", "agent": _agent_view(agent),
                                        "projects": sorted(agent.get("scopes", {})),
                                        "scopes": agent.get("scopes", {}),
                                        "allowed_tools": _allowed_tools(agent),
                                        "server_version": C.VERSION})
            if kind in ("admin", "session"):
                return self._send(200, {"kind": "admin", "agent": None,
                                        "allowed_tools": all_tools,
                                        "server_version": C.VERSION})
            return self._send(200, {"kind": "anonymous", "agent": None,
                                    "auth_enabled": bool(STATE["token"]),
                                    "allowed_tools": all_tools,
                                    "server_version": C.VERSION})
        if path == "/api/agent-kit":
            # 两种口径：
            # ① 按角色预设（role=…）——首次开通，假设令牌按预设授权；
            # ② 按智能体（agent_id=…）——custom / 已偏离预设的令牌，必须用它真实的
            #    scopes 算工具与权限，否则会给出 0 工具、错权限的接入包。
            kind, cred_agent = self._cred
            aid = q.get("agent_id", "")
            target = None
            if kind == "agent":
                target = cred_agent
                if aid and aid != cred_agent.get("agent_id"):
                    return self._err("FORBIDDEN_SCOPE", "智能体令牌只能生成自己的接入包")
            elif aid:
                target = AG.find_by_id(aid)
                if not target:
                    return self._err("NOT_FOUND", f"智能体 {aid} 不存在")
            if target:
                role = AG.effective_role(target)
                project = proj or (sorted(target.get("scopes") or {}) or ["default"])[0]
                groups = list((target.get("scopes") or {}).get(project, []))
                agent_name = target.get("name")
            else:
                role = C.resolve_role(q.get("role", "scene_manage"))
                project = proj or "default"
                groups = list(C.ROLE_PRESETS[role]["groups"])
                agent_name = C.ROLE_PRESETS[role]["name"]
            preset = C.ROLE_PRESETS.get(role)
            if not preset:
                return self._err("VALIDATION", f"未知角色 {role}",
                                 {"allowed": list(C.ROLE_PRESETS)})
            tools = set()
            for g in groups:
                tools.update(C.TOOL_GROUPS.get(g, []))
            tools = sorted(tools - C.HUMAN_ONLY_TOOLS)
            server_url = f"http://127.0.0.1:{self.server.server_address[1]}/"
            scope_summary = (f"项目 {project} × 能力组 {', '.join(groups) or '（未授权任何能力组）'}"
                             "；未授权项目/能力组由服务端拒绝")
            mcp_config = {"mcpServers": {"scenario-forge": {
                "command": sys.executable, "args": [str(MCP)],
                "env": {"SF_SERVER_URL": server_url,
                        "SF_AGENT_TOKEN": "sfk_（创建智能体后填入实际令牌）",
                        "SF_PROJECT": project}}}}
            # 远程接入（Streamable HTTP）：客户端直接连 URL，无需本机 Python 与仓库路径
            host = self.headers.get("Host") or f"127.0.0.1:{self.server.server_address[1]}"
            mcp_http_url = f"http://{host}{C.MCP_HTTP['path']}"
            mcp_http_config = {"mcpServers": {"scenario-forge": {
                "type": "http", "url": mcp_http_url,
                "headers": {"Authorization": "Bearer sfk_（创建智能体后填入实际令牌）",
                            "X-SF-Project": project}}}}
            ctx = {"project": project, "agent_name": agent_name,
                   "role_name": preset["name"], "server_url": server_url,
                   "repo_path": str(ROOT), "allowed_tools": ", ".join(tools),
                   "allowed_tool_count": len(tools), "scope_summary": scope_summary}
            raw = PR.get_prompt(role, project)
            rendered, warnings = PR.render(raw["md"], ctx)
            if target and not groups:
                warnings = list(warnings) + [
                    f"该智能体在项目 {project} 没有任何能力组，接入后只能调用元工具"]
            return self._send(200, {
                "role": role, "defaults": preset,
                "agent": ({"agent_id": target.get("agent_id"), "name": agent_name,
                           "role": C.resolve_role(target.get("role") or ""),
                           "effective_role": role,
                           "role_drift": C.resolve_role(target.get("role") or "") != role,
                           "status": target.get("status")} if target else None),
                "mcp_config": mcp_config,
                "mcp_json": json.dumps(mcp_config, ensure_ascii=False, indent=2),
                "mcp_http_config": mcp_http_config,
                "mcp_http_json": json.dumps(mcp_http_config, ensure_ascii=False, indent=2),
                "mcp_http_url": mcp_http_url,
                "mcp_http_protocols": C.MCP_HTTP["protocol_versions"],
                "prompt_md": raw["md"], "prompt_source": raw["source"],
                "prompt_version": raw["version"],
                "rendered_prompt": rendered, "scope_summary": scope_summary,
                "tool_list": tools, "variables": PR.VARIABLES, "warnings": warnings})
        if path == "/api/agent-activity":
            if self._cred[0] == "agent":
                q["agent_id"] = self._cred[1]["agent_id"]  # 智能体只看自己
            page = self._page_or_none(q, 20)
            if page is None:
                return
            limit, offset = page
            data = _read_events(project=q.get("project"),
                                agent_id=q.get("agent_id"),
                                status=q.get("status"),
                                since=q.get("since"),
                                limit=limit, offset=offset)
            data["stats_24h"] = _activity_stats(project=q.get("project"))
            return self._send(200, data)
        if path == "/api/prompts":
            kind, agent = self._cred
            role = q.get("role", "") or (agent.get("role") if kind == "agent" else "")
            if role not in PR.ROLE_ORDER or not role:
                return self._err("VALIDATION", "缺少或未知 role",
                                 {"allowed": PR.ROLE_ORDER})
            p = PR.get_prompt(role, proj or "default")
            return self._send(200, {**p, "variables": PR.VARIABLES})
        if path == "/api/agents":
            page = self._page_or_none(q, 20)
            if page is None:
                return
            limit, offset = page
            agents = AG.list_agents()
            stats = AG.agent_stats_from_events(_iter_events())
            sel, total, count, off, lim, truncated = _page_window(agents, limit, offset)
            for a in sel:
                a["stats_24h"] = stats.get(a["agent_id"], {"calls": 0, "failed": 0, "denied": 0})
            return self._send(200, {"agents": sel, "total": total, "count": count,
                                    "offset": off, "limit": lim, "truncated": truncated})
        if path == "/api/runs":
            page = self._page_or_none(q, 20)
            if page is None:
                return
            limit, offset = page
            items = _runs_view(q.get("project"), q.get("agent_id"), q.get("status"))
            sel, total, count, off, lim, truncated = _page_window(items, limit, offset)
            return self._send(200, {"items": sel, "total": total, "count": count,
                                    "offset": off, "limit": lim, "truncated": truncated})
        if path == "/api/run-detail":
            rid = q.get("run_id", "")
            if not rid:
                return self._err("MISSING_FIELD", "缺少 run_id", {"missing": ["run_id"]})
            page = self._page_or_none(q, 20)
            if page is None:
                return
            limit, offset = page
            run = next((r for r in _runs_view() if r.get("run_id") == rid), None)
            if not run:
                return self._err("NOT_FOUND", f"运行 {rid} 不存在")
            ev = _read_events(run_id=rid, limit=limit, offset=offset)
            return self._send(200, {"run": run, "events": ev["items"],
                                    "total": ev["total"], "count": ev["count"],
                                    "offset": ev["offset"], "limit": ev["limit"],
                                    "truncated": ev["truncated"]})
        self._err("NOT_FOUND", f"未知路径 {path}")

    # ------------------------------------------------------------ POST
    def do_POST(self):
        u = urlparse(self.path)
        body = self._read_body()
        if body is None:
            return self._err("VALIDATION", "请求体过大", http=413)
        # MCP Streamable HTTP（远程接入）：先于 JSON 解析，错误由传输层按 JSON-RPC 回包
        if u.path in (C.MCP_HTTP["path"], C.MCP_HTTP["path"] + "/"):
            return self._mcp("POST", body)
        try:
            payload = json.loads(body) if body else {}
        except json.JSONDecodeError:
            return self._err("VALIDATION", "请求体不是合法 JSON")
        # 查询串在 POST 也生效（与 GET 同口径：体 project > 查询串 project > default），
        # 否则 /api/propose?project=x 会静默落默认项目
        self._q = {k: v[0] for k, v in parse_qs(u.query).items()}
        self._payload, self._ev = self._alias_payload(payload), None
        proj = self._project_of(self._q, payload)
        pa = project_arg(proj)
        path = u.path

        # 会话配对/登出免鉴权（设计文档 §5.2）
        if path == "/api/session/pair":
            if not STATE["token"]:
                return self._send(200, {"ok": True, "expires_at": None,
                                        "note": "服务未开启 --token，无需配对"})
            token = payload.get("token", "")
            if not token or not hmac.compare_digest(token, STATE["token"]):
                return self._err("UNAUTHORIZED", "管理员令牌不正确",
                                 {"hint": "与服务启动参数 --token 一致"})
            sid = secrets.token_hex(16)
            exp = time.time() + SESSION_TTL
            STATE["sessions"][sid] = exp
            STATE["sessions"] = {k: v for k, v in STATE["sessions"].items()
                                 if v > time.time()}
            cookie = (f"sf_session={sid}; HttpOnly; SameSite=Strict; Path=/; "
                      f"Max-Age={SESSION_TTL}")
            return self._send(200, {"ok": True, "expires_at": _iso_from_ts(exp)},
                              set_cookie=cookie)
        if path == "/api/session/logout":
            sid = self._session_id()
            STATE["sessions"].pop(sid, None)
            return self._send(200, {"ok": True},
                              set_cookie="sf_session=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0")

        # 其余 API 过鉴权中间件（凭据 → scope → 能力组 → 人专属硬拦；Cookie POST 需同源）
        if not self._auth_filter(path, proj):
            return

        if path == "/api/new-project":
            name = payload.get("name", "")
            if not name:
                return self._err("MISSING_FIELD", "缺少 name", {"missing": ["name"]})
            return self._send(*self._forge(["new-project", "--name", name]))
        if path == "/api/projects/import":
            name = payload.get("name", "")
            data = payload.get("bundle")
            if not name or not isinstance(data, dict):
                return self._err("MISSING_FIELD", "缺少 name 或 bundle（项目包对象）",
                                 {"missing": [k for k in ("name", "bundle")
                                              if not payload.get(k)]})
            return self._send(*self._forge(
                ["import-project", "--name", name],
                stdin_text=json.dumps(data, ensure_ascii=False)))
        if path == "/api/delete-project":
            name = payload.get("name", "")
            confirm = payload.get("confirm", "")
            if not name or confirm != name:
                return self._err("MISSING_FIELD",
                                 "缺少 name，或 confirm 与 name 不一致（删除项目需二次确认）",
                                 {"missing": [k for k in ("name", "confirm") if not payload.get(k)]})
            return self._send(*self._forge(["delete-project", "--name", name, "--confirm", confirm]))
        if path == "/api/rename-project":
            old, new = payload.get("old", ""), payload.get("new", "")
            if not old or not new:
                return self._err("MISSING_FIELD", "缺少 old 或 new",
                                 {"missing": [k for k in ("old", "new") if not payload.get(k)]})
            return self._send(*self._forge(["rename-project", "--old", old, "--new", new]))
        if path == "/api/add-persona":
            name = payload.get("name", "")
            anchor = payload.get("anchor", "")
            if not name or not anchor:
                return self._err("MISSING_FIELD", "缺少 name 或 anchor",
                                 {"missing": [k for k in ("name", "anchor") if not payload.get(k)]})
            args = pa + ["add-persona", "--name", name, "--anchor", anchor]
            if payload.get("negative"):
                args += ["--negative", payload["negative"]]
            return self._send(*self._forge(args))
        if path == "/api/update-persona":
            pid = payload.get("persona_id", "")
            if not pid:
                return self._err("MISSING_FIELD", "缺少 persona_id", {"missing": ["persona_id"]})
            if not any(payload.get(k) for k in ("name", "anchor")) and \
                    "negative" not in payload:
                return self._err("MISSING_FIELD", "至少传 name / anchor / negative 之一",
                                 {"missing": ["name|anchor|negative"]})
            args = pa + ["update-persona", "--persona-id", pid]
            if payload.get("name"):
                args += ["--name", payload["name"]]
            if payload.get("anchor"):
                args += ["--anchor", payload["anchor"]]
            if "negative" in payload:
                args += ["--negative", payload.get("negative") or ""]
            return self._send(*self._forge(args))
        if path == "/api/delete-persona":
            pid = payload.get("persona_id", "")
            if not pid:
                return self._err("MISSING_FIELD", "缺少 persona_id", {"missing": ["persona_id"]})
            args = pa + ["delete-persona", "--persona-id", pid]
            if payload.get("force") == "force":
                args += ["--force", "force"]
            return self._send(*self._forge(args))
        if path == "/api/set-grid":
            tasks = payload.get("tasks", "")
            if not tasks:
                return self._err("MISSING_FIELD", "缺少 tasks（格式 T1:核心:5,T2:周边:3）",
                                 {"missing": ["tasks"]})
            return self._send(*self._forge(pa + ["set-grid", "--tasks", tasks]))
        if path == "/api/init-rubric":
            # 人专属（HUMAN_ONLY 硬拦）：受审计初始化/复制判据集（version 必填）
            version = payload.get("version", "")
            if not version:
                return self._err("MISSING_FIELD", "缺少 version（如 rubric-v1 / rubric-v2）",
                                 {"missing": ["version"]})
            args = pa + ["init-rubric", "--version", str(version)]
            from_version = payload.get("from") or payload.get("from_version")
            if from_version:
                args += ["--from", str(from_version)]
            return self._send(*self._forge(args))
        if path == "/api/propose":
            return self._send(*self._forge(pa + ["propose", "--json", json.dumps(
                payload, ensure_ascii=False)]))
        if path == "/api/approve":
            pr = payload.get("pr_id", "")
            if not pr:
                return self._err("MISSING_FIELD", "缺少 pr_id", {"missing": ["pr_id"]})
            return self._send(*self._forge(pa + ["approve", "--pr", pr]))
        if path == "/api/set-approval-policy":
            # 人专属（HUMAN_ONLY 硬拦）：项目级授权 assisted；载荷原样交给 forge 校验
            body = {k: v for k, v in payload.items() if k != "project"}
            return self._send(*self._forge(pa + ["set-approval-policy", "--json",
                                                 json.dumps(body, ensure_ascii=False)]))
        if path == "/api/canary":
            # 人专属（HUMAN_ONLY 硬拦）：金丝雀巡检只操作一次性临时副本
            return self._send(*self._forge(pa + ["canary"]))
        if path == "/api/bench-freeze":
            # 人专属（HUMAN_ONLY 硬拦）：冻结标尺卷（活项目 bench/ 清单 + _benches/ 只读快照）
            args = pa + ["bench-freeze"]
            if payload.get("bench_id") not in (None, ""):
                args += ["--bench-id", str(payload["bench_id"])]
            for key in ("members", "scenarios", "scenario_ids"):
                val = payload.get(key)
                if isinstance(val, list):
                    for item in val:
                        if isinstance(item, dict):
                            sid = item.get("scenario_id") or item.get("id")
                            if not sid:
                                return self._err("VALIDATION",
                                                 f"{key} 对象成员缺少 scenario_id")
                            args += ["--scenario", str(sid)]
                        else:
                            args += ["--scenario", str(item)]
                elif isinstance(val, str) and val.strip():
                    args += ["--members", val]
                elif val is not None and not isinstance(val, list):
                    return self._err("VALIDATION", f"{key} 须为场景编号数组或字符串")
            if payload.get("suite"):
                args += ["--suite", str(payload["suite"])]
            if payload.get("rubric_ref"):
                args += ["--rubric-ref", str(payload["rubric_ref"])]
            if payload.get("pass_line") not in (None, ""):
                if isinstance(payload["pass_line"], bool):
                    return self._err("VALIDATION", "pass_line 须为 0-5 的数字")
                args += ["--pass-line", str(payload["pass_line"])]
            if payload.get("note") not in (None, ""):
                args += ["--note", str(payload["note"])]
            by = payload.get("frozen_by") or payload.get("by")
            if by:
                args += ["--by", str(by)]
            return self._send(*self._forge(args))
        if path == "/api/bench-run":
            # 人专属（HUMAN_ONLY 硬拦）：按标尺卷清单生成一次性基准场景集
            bench = payload.get("bench") or payload.get("bench_id") or ""
            run_id = payload.get("run_id") or ""
            if not bench or not run_id:
                return self._err("MISSING_FIELD", "缺少 bench 或 run_id",
                                 {"missing": [k for k in ("bench", "run_id")
                                              if not payload.get(k)]})
            args = pa + ["bench-run", "--bench", str(bench), "--run-id", str(run_id)]
            if payload.get("candidate") not in (None, ""):
                if not isinstance(payload["candidate"], str):
                    return self._err("VALIDATION", "candidate 须为字符串")
                args += ["--candidate", payload["candidate"]]
            if payload.get("repeat") not in (None, ""):
                args += ["--repeat", str(payload["repeat"])]
            return self._send(*self._forge(args))
        if path == "/api/bench-score":
            # 人专属（HUMAN_ONLY 硬拦）：校验 members_hash 后从报告出分并幂等追加 scores.jsonl
            bench = payload.get("bench") or payload.get("bench_id") or ""
            suite = payload.get("suite") or payload.get("suite_id") or ""
            if not bench or not suite:
                return self._err("MISSING_FIELD", "缺少 bench 或 suite",
                                 {"missing": [k for k in ("bench", "suite")
                                              if not payload.get(k)]})
            args = pa + ["bench-score", "--bench", str(bench), "--suite", str(suite)]
            if payload.get("repeat") not in (None, ""):
                args += ["--repeat", str(payload["repeat"])]
            if payload.get("strategy_version") not in (None, ""):
                if not isinstance(payload["strategy_version"], str):
                    return self._err("VALIDATION", "strategy_version 须为字符串")
                args += ["--strategy-version", payload["strategy_version"]]
            return self._send(*self._forge(args))
        if path == "/api/reject":
            pr = payload.get("pr_id", "")
            reason = payload.get("reason", "")
            if not pr or not reason:
                return self._err("MISSING_FIELD", "缺少 pr_id 或 reason（驳回必填理由）",
                                 {"missing": [k for k in ("pr_id", "reason") if not payload.get(k)]})
            return self._send(*self._forge(pa + ["reject", "--pr", pr, "--reason", reason]))
        if path == "/api/bench-catch":
            bench = payload.get("bench") or payload.get("bench_ref") or payload.get("bench_id") or ""
            suite = payload.get("suite_id") or payload.get("suite") or ""
            if not bench or not suite:
                return self._err("MISSING_FIELD", "缺少 bench 或 suite_id",
                                 {"missing": [k for k, v in
                                              (("bench", bench), ("suite_id", suite)) if not v]})
            args = pa + ["bench-catch", "--bench", str(bench), "--suite", str(suite)]
            if payload.get("probes"):
                args += ["--probes", str(payload["probes"])]
            return self._send(*self._forge(args))
        if path == "/api/report":
            did = payload.get("demand_id", "")
            sid = payload.get("scenario_id", "")
            ev = payload.get("evidence", {})
            if not ev or not (did or sid):
                return self._err("MISSING_FIELD", "缺少 demand_id/scenario_id 或 evidence",
                                 {"missing": [k for k in ("demand_id 或 scenario_id", "evidence")
                                              if not payload.get(k)]})
            args = pa + ["report", "--evidence", json.dumps(ev, ensure_ascii=False)]
            if did:
                args += ["--demand", did]
                # 智能体令牌的 actor 由服务端注入上下文决定，不转发载荷自报值
                if payload.get("actor") and self._cred[0] != "agent":
                    args += ["--actor", payload["actor"]]
                if payload.get("bench_ref"):
                    if not isinstance(payload["bench_ref"], str):
                        return self._err("VALIDATION", "bench_ref 须为字符串")
                    args += ["--bench-ref", payload["bench_ref"]]
            else:
                args += ["--scenario", sid]
            # strategy_version 只经 SF_ACTOR_JSON 由令牌映射注入，不读取载荷
            return self._send(*self._forge(args))
        if path == "/api/delete-demand":
            did = payload.get("demand_id", "")
            if not did:
                return self._err("MISSING_FIELD", "缺少 demand_id", {"missing": ["demand_id"]})
            args = pa + ["delete-demand", "--demand", did, "--confirm", did]
            if payload.get("force"):
                args += ["--force"]
            return self._send(*self._forge(args))
        if path == "/api/custom-suite":
            sids = payload.get("scenario_ids", [])
            if not sids or not isinstance(sids, list):
                return self._err("MISSING_FIELD", "缺少 scenario_ids（非空数组）",
                                 {"missing": ["scenario_ids"]})
            args = pa + ["custom-suite"]
            for s in sids:
                args += ["--scenario", str(s)]
            if payload.get("iteration_ref"):
                args += ["--iteration-ref", payload["iteration_ref"]]
            if payload.get("note"):
                args += ["--note", payload["note"]]
            if payload.get("client_ref"):
                args += ["--client-ref", payload["client_ref"]]
            if payload.get("confirm") is True or \
                    str(payload.get("confirm", "")).lower() in ("true", "1", "yes", "on"):
                args += ["--confirm"]
            return self._send(*self._forge(args))
        if path == "/api/build-suite":
            args = pa + ["build-suite"]
            if payload.get("iteration_ref"):
                args += ["--iteration-ref", payload["iteration_ref"]]
            if payload.get("client_ref"):
                args += ["--client-ref", payload["client_ref"]]
            return self._send(*self._forge(args))
        if path == "/api/derive":
            suite = payload.get("suite_id", "")
            if not suite:
                return self._err("MISSING_FIELD", "缺少 suite_id", {"missing": ["suite_id"]})
            args = pa + ["derive", "--suite", suite]
            if payload.get("client_ref"):
                args += ["--client-ref", payload["client_ref"]]
            return self._send(*self._forge(args))
        if path == "/api/demand-status":
            did = payload.get("demand_id", "")
            actor = payload.get("actor", "")
            if not did or not actor:
                return self._err("MISSING_FIELD", "缺少 demand_id 或 actor",
                                 {"missing": [k for k in ("demand_id", "actor") if not payload.get(k)]})
            args = pa + ["demand-status", "--demand", did, "--actor", actor]
            if payload.get("to"):
                args += ["--to", payload["to"]]
            return self._send(*self._forge(args))
        if path == "/api/close-suite":
            suite = payload.get("suite_id", "")
            if not suite:
                return self._err("MISSING_FIELD", "缺少 suite_id", {"missing": ["suite_id"]})
            args = pa + ["close-suite", "--suite", suite]
            if payload.get("note"):
                args += ["--note", payload["note"]]
            return self._send(*self._forge(args))
        # ---- 智能体管理（仅管理员）与运行心跳
        if path == "/api/agents/create":
            name = payload.get("name", "")
            role = payload.get("role", "")
            scopes = payload.get("scopes", {})
            if not name or not role:
                return self._err("MISSING_FIELD", "缺少 name 或 role",
                                 {"missing": [k for k in ("name", "role") if not payload.get(k)]})
            role = C.resolve_role(role)
            if role not in C.ROLE_PRESETS:
                return self._err("VALIDATION", f"未知角色 {role}",
                                 {"allowed": list(C.ROLE_PRESETS)})
            if not isinstance(scopes, dict) or not scopes:
                return self._err("VALIDATION", "scopes 须为 {项目: [能力组]} 且非空")
            for p, gs in scopes.items():
                if not isinstance(gs, list) or any(g not in C.GROUP_ORDER for g in gs):
                    return self._err("VALIDATION", f"项目 {p} 的能力组不合法",
                                     {"allowed_groups": C.GROUP_ORDER, "project": p})
                if "admin" in gs:
                    return self._err("VALIDATION", "admin 组永不对智能体开放（人专属端点）",
                                     {"group": "admin", "project": p})
            try:
                expires_days = int(payload["expires_days"]) if payload.get("expires_days") else None
            except (TypeError, ValueError):
                return self._err("VALIDATION", "expires_days 须为整数（天数）")
            sv = payload.get("strategy_version")
            if sv is not None and not isinstance(sv, str):
                return self._err("VALIDATION", "strategy_version 须为字符串或 null")
            try:
                agent, token = AG.create_agent(
                    name, role, scopes, expires_days=expires_days,
                    notes=payload.get("notes", ""),
                    created_by=(self._actor or {}).get("actor_name") or "console",
                    strategy_version=sv)
            except AG.RoleScopeError as e:
                return self._err("CONFLICT", str(e),
                                 {"role": e.role, "expected": e.expected, "given": e.given})
            except ValueError as e:
                return self._err("CONFLICT", str(e))
            return self._send(200, {"agent": _agent_view(agent), "token": token,
                                    "note": "令牌明文仅此次返回，请立即保存"})
        if path == "/api/agents/update":
            aid = payload.get("agent_id", "")
            patch = payload.get("patch") or {}
            if not aid or not isinstance(patch, dict) or not patch:
                return self._err("MISSING_FIELD", "缺少 agent_id 或非空 patch",
                                 {"missing": [k for k in ("agent_id", "patch") if not payload.get(k)]})
            if "role" in patch:
                patch["role"] = C.resolve_role(patch["role"])
                if patch["role"] not in C.ROLE_PRESETS:
                    return self._err("VALIDATION", f"未知角色 {patch['role']}",
                                     {"allowed": list(C.ROLE_PRESETS)})
            if "scopes" in patch and not isinstance(patch["scopes"], dict):
                return self._err("VALIDATION", "scopes 须为 {项目: [能力组]} 对象")
            if "strategy_version" in patch and \
                    patch["strategy_version"] is not None and \
                    not isinstance(patch["strategy_version"], str):
                return self._err("VALIDATION", "strategy_version 须为字符串或 null")
            if "scopes" in patch:
                scopes = patch["scopes"]
                for p, gs in scopes.items():
                    if not isinstance(gs, list) or any(g not in C.GROUP_ORDER for g in gs):
                        return self._err("VALIDATION", f"项目 {p} 的能力组不合法",
                                         {"allowed_groups": C.GROUP_ORDER})
                    if "admin" in gs:
                        return self._err("VALIDATION", "admin 组永不对智能体开放（人专属端点）",
                                         {"group": "admin", "project": p})
            try:
                agent = AG.update_agent(aid, patch)
            except AG.RoleScopeError as e:
                return self._err("CONFLICT", str(e),
                                 {"role": e.role, "expected": e.expected, "given": e.given})
            except ValueError as e:
                return self._err("VALIDATION", str(e))
            if not agent:
                return self._err("NOT_FOUND", f"智能体 {aid} 不存在")
            return self._send(200, {"agent": _agent_view(agent)})
        if path == "/api/agents/rotate-token":
            aid = payload.get("agent_id", "")
            if not aid:
                return self._err("MISSING_FIELD", "缺少 agent_id", {"missing": ["agent_id"]})
            token = AG.rotate_token(aid)
            if not token:
                return self._err("NOT_FOUND", f"智能体 {aid} 不存在")
            return self._send(200, {"token": token,
                                    "note": "旧令牌已立即失效；新令牌明文仅此次返回"})
        if path == "/api/agents/delete":
            aid = payload.get("agent_id", "")
            if not aid:
                return self._err("MISSING_FIELD", "缺少 agent_id", {"missing": ["agent_id"]})
            if not AG.delete_agent(aid):
                return self._err("NOT_FOUND", f"智能体 {aid} 不存在")
            return self._send(200, {"ok": True, "note": "历史调用事件保留"})
        if path == "/api/prompts/save":
            role = payload.get("role", "")
            project = payload.get("project", "")
            md = payload.get("md", "")
            if not role or not project or not md:
                return self._err("MISSING_FIELD", "缺少 role/project/md",
                                 {"missing": [k for k in ("role", "project", "md")
                                              if not payload.get(k)]})
            try:
                version = PR.save_prompt(
                    role, project, md,
                    saved_by=(self._actor or {}).get("actor_name") or "console")
            except ValueError as e:
                return self._err("VALIDATION", str(e))
            return self._send(200, {"version": version})
        if path == "/api/prompts/reset":
            role = payload.get("role", "")
            project = payload.get("project", "")
            if not role or not project:
                return self._err("MISSING_FIELD", "缺少 role/project",
                                 {"missing": [k for k in ("role", "project") if not payload.get(k)]})
            try:
                PR.reset_prompt(role, project)
            except ValueError as e:
                return self._err("VALIDATION", str(e))
            return self._send(200, {"version": 0})
        if path == "/api/agent-kit/test":
            aid = payload.get("agent_id", "")
            tok = payload.get("token", "")
            t0 = time.time()
            agent = AG.find_by_token(tok) if tok.startswith("sfk_") else AG.find_by_id(aid)
            if not agent:
                return self._err("NOT_FOUND", "智能体不存在或令牌无效")
            errors = []
            if agent.get("status") != "active":
                errors.append({"code": "UNAUTHORIZED",
                               "hint": f"状态为 {agent.get('status')}，调用将被拒绝"})
            if AG.is_expired(agent):
                errors.append({"code": "UNAUTHORIZED",
                               "hint": f"令牌已过期（{agent.get('expires_at')}）"})
            role = agent.get("role") if agent.get("role") in PR.ROLE_ORDER else "custom"
            project = next(iter(agent.get("scopes", {})), "default")
            try:
                PR.get_prompt(role, project)
                prompt_ok = True
            except ValueError as e:
                prompt_ok = False
                errors.append({"code": "VALIDATION", "hint": f"提示词不可用：{e}"})
            return self._send(200, {"ok": not errors, "agent": _agent_view(agent),
                                    "server_version": C.VERSION,
                                    "latency_ms": int((time.time() - t0) * 1000) + 1,
                                    "allowed_tools": _allowed_tools(agent),
                                    "prompt_ok": prompt_ok, "errors": errors})
        if path == "/api/run-heartbeat":
            rid = payload.get("run_id", "")
            if not rid:
                return self._err("MISSING_FIELD", "缺少 run_id", {"missing": ["run_id"]})
            if self._cred[0] != "agent":
                return self._err("VALIDATION",
                                 "运行心跳仅限智能体令牌（控制台请用 GET /api/runs 查看）")
            _upsert_run(self._cred[1], payload.get("project") or proj, rid,
                        note=payload.get("note"), status=payload.get("status"))
            return self._send(200, {"ok": True, "run_id": rid})
        self._err("NOT_FOUND", f"未知路径 {path}")

    def do_DELETE(self):
        u = urlparse(self.path)
        if u.path in (C.MCP_HTTP["path"], C.MCP_HTTP["path"] + "/"):
            return self._mcp("DELETE")
        self._err("NOT_FOUND", f"未知路径 {u.path}")

    def do_OPTIONS(self):
        self._do_preflight()

    def log_message(self, fmt, *args):
        sys.stderr.write(f"[server] {self.address_string()} {fmt % args}\n")


def main():
    ap = argparse.ArgumentParser(description="Scenario Forge 本地薄服务（多项目）")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--no-open", action="store_true", help="不自动打开浏览器")
    ap.add_argument("--token", default="",
                    help="开启令牌鉴权：管理员用 X-SF-Token 头或控制台会话；"
                         "智能体用 Bearer/X-SF-Agent-Token sfk_…（按项目×能力组授权）")
    ap.add_argument("--cors", action="store_true",
                    help="允许跨源请求（默认仅同来源）")
    args = ap.parse_args()

    STATE["token"] = args.token
    STATE["cors"] = args.cors

    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    url = f"http://{args.host}:{args.port}/"
    print(f"Scenario Forge 控制台：{url}  (Ctrl-C 停止)"
          + ("  [token 鉴权已开启]" if args.token else "")
          + ("  [CORS 已开启]" if args.cors else ""))
    if not args.no_open:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")


if __name__ == "__main__":
    main()
