#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""mcp_http.py — MCP Streamable HTTP 传输层（POST /mcp），供远程接入。

面向「远程 / 多机 / 容器」接入：客户端不再以 stdio 启动子进程，而是直接连
    POST http(s)://<host>:<port>/mcp
    Authorization: Bearer sfk_…（或 X-SF-Agent-Token；管理员可用 X-SF-Token / 会话）
协议按 MCP Streamable HTTP（2025-06-18 / 2025-03-26 / 2024-11-05）实现。

职责边界（与既有单点保持一致，不另起一套口径）：
  - 工具定义、"工具 → HTTP 接口"映射：单点在 scripts/mcp-server.py，
    本文件用 importlib 读取（不拷贝一份，改工具只改一处）；
  - 鉴权 / 项目×能力组 scope / 事件日志 / run 心跳：单点在 scripts/server.py
    中间件。本文件收到 tools/call 后带同一凭据回环调用本服务 /api/*，
    由中间件做 scope 校验并落盘事件（via=mcp-http），不做第二套判断；
  - 本文件只管传输：JSON-RPC 编解码、会话（Mcp-Session-Id）、协议版本协商、
    工具清单按 scope 过滤、错误映射。

零第三方依赖：http.server 承接请求，http.client 回环，JSON-RPC 手写。

接口：
  handle(method, body, headers, ctx) -> (http_status, resp_headers, body_bytes)
  ctx 由 server.py 组装：host/port（回环出口）、resolve_credential（凭据解析，
  复用控制台同一套）、credential_required（--token 是否开启）、remote_ok
  （是否本机）、origin_ok（Cookie POST 同源校验）、forward（凭据头转发）、
  allowed_tools（本请求可用工具名）、stateless（?stateless=1 免会话）、
  url（对外可访问的 /mcp 地址，仅用于 instructions 提示）。
"""

import http.client
import importlib.util
import json
import secrets
import sys
import time
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import contract as C  # noqa: E402
import agents as AG     # noqa: E402

SPEC = C.MCP_HTTP
PROTOCOLS = list(SPEC["protocol_versions"])
DEFAULT_PROTOCOL = SPEC["default_protocol_version"]
SESSION_HEADER = SPEC["session_header"]

SESSION_TTL = 24 * 3600
MAX_SESSIONS = 200
CALL_TIMEOUT = 65          # > server 侧 forge 30s 超时，留出转接余量

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602

SESSIONS = {}              # sid -> {protocol, project, run_id, agent_id, ts}


# ---------------------------------------------------------------- 工具定义（单点读取）

def _load_tool_module():
    """读取 scripts/mcp-server.py 的工具表（文件名非模块名，故用 importlib）。"""
    path = Path(__file__).resolve().parent / "mcp-server.py"
    spec = importlib.util.spec_from_file_location("sf_mcp_tool_defs", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_MCPD = _load_tool_module()
TOOLS = _MCPD.TOOLS
TOOL_HTTP = _MCPD.TOOL_HTTP
_TOOL_INDEX = {t["name"]: t for t in TOOLS}


def tool_for(name):
    return _TOOL_INDEX.get(name)


# ---------------------------------------------------------------- 会话

def _gc():
    now = time.time()
    for sid, s in list(SESSIONS.items()):
        if now - s.get("ts", 0) > SESSION_TTL:
            SESSIONS.pop(sid, None)
    if len(SESSIONS) > MAX_SESSIONS:
        for sid, _ in sorted(SESSIONS.items(), key=lambda kv: kv[1].get("ts", 0))[:len(SESSIONS) - MAX_SESSIONS]:
            SESSIONS.pop(sid, None)


def new_session(protocol, project="", run_id="", agent_id=""):
    _gc()
    sid = secrets.token_hex(16)
    SESSIONS[sid] = {"protocol": protocol, "project": project or "",
                     "run_id": run_id or "", "agent_id": agent_id or "",
                     "ts": time.time()}
    return sid


def touch_session(sid):
    s = SESSIONS.get(sid)
    if not s:
        return None
    if time.time() - s.get("ts", 0) > SESSION_TTL:
        SESSIONS.pop(sid, None)
        return None
    s["ts"] = time.time()
    return s


def drop_session(sid):
    return SESSIONS.pop(sid, None) is not None


# ---------------------------------------------------------------- 应答工具

def _json_body(payload):
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def err_body(code, message, details=None):
    return {"error": {"code": code, "message": message, "details": details or {}}}


def rpc_ok(rid, result):
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def rpc_error(rid, code, message, data=None):
    e = {"code": code, "message": message}
    if data is not None:
        e["data"] = data
    return {"jsonrpc": "2.0", "id": rid, "error": e}


def tool_result(payload):
    """与 stdio 传输同形：content（文本 JSON）+ structuredContent + isError。"""
    is_error = isinstance(payload, dict) and payload.get("ok") is False
    return {
        "content": [{"type": "text",
                     "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
        "structuredContent": payload,
        "isError": is_error,
    }


# ---------------------------------------------------------------- 回环调用（复用服务端中间件）

def _call_api(ctx, method, path, query=None, body=None):
    """带同一凭据回环调用本服务 API：scope 校验与事件日志由 server.py 中间件负责。"""
    url = path
    if query:
        qs = {k: v for k, v in query.items() if v is not None and v != ""}
        if qs:
            url += "?" + urllib.parse.urlencode(qs)
    headers = {"X-SF-Via": "mcp-http",
               "X-SF-Client": f"mcp-http/{C.VERSION}",
               "Accept": "application/json"}
    for k, v in (ctx.get("forward") or {}).items():
        if v:
            headers[k] = v
    if ctx.get("run_id") and "X-SF-Run-Id" not in headers:
        headers["X-SF-Run-Id"] = ctx["run_id"]
    payload = None
    if body is not None:
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    conn = http.client.HTTPConnection(ctx.get("host") or "127.0.0.1",
                                     int(ctx.get("port") or 8765), timeout=CALL_TIMEOUT)
    try:
        conn.request(method, url, body=payload, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        status = resp.status
    except (ConnectionError, OSError, TimeoutError) as e:
        return {"ok": False, "error": {
            "code": "UNAVAILABLE",
            "message": f"回环调用失败（{e}）",
            "details": {"hint": "服务自身 /api 不可达：检查端口占用与启动参数"}}}
    finally:
        try:
            conn.close()
        except Exception:
            pass
    try:
        parsed = json.loads(raw.decode("utf-8")) if raw else {}
    except (json.JSONDecodeError, UnicodeDecodeError):
        parsed = {"raw": raw.decode("utf-8", "replace")[:800]}
    if status >= 400:
        err = (parsed.get("error") if isinstance(parsed, dict) else None) or {}
        details = dict(err.get("details") or {})
        details.setdefault("http_status", status)
        return {"ok": False, "error": {"code": err.get("code") or "UNKNOWN",
                                       "message": err.get("message") or f"HTTP {status}",
                                       "details": details}}
    if isinstance(parsed, dict) and parsed.get("error"):
        return {"ok": False, "error": parsed["error"]}
    return {"ok": True, "result": parsed}


# ---------------------------------------------------------------- 鉴权（复用控制台凭据解析）

def _auth(ctx):
    """返回 (kind, agent, error_payload)。

    与 server._auth_filter 的差别仅在于：本层只判「凭据是否可用」，
    项目/能力组 scope 交给回环请求里的中间件判（单点，不重复实现）。
    """
    kind, agent = (ctx.get("resolve_credential") or (lambda: ("anon", None)))()
    if kind == "agent":
        if agent is None:
            return kind, None, err_body("UNAUTHORIZED",
                                        "智能体令牌无效（不存在或已被删除/轮换）",
                                        {"hint": "到控制台「智能体 → 权限与令牌」轮换新令牌"})
        if agent.get("status") != "active":
            return kind, agent, err_body("UNAUTHORIZED", f"智能体 {agent['name']} 已停用",
                                         {"status": agent.get("status")})
        if AG.is_expired(agent):
            return kind, agent, err_body("UNAUTHORIZED", f"智能体 {agent['name']} 令牌已过期",
                                         {"expires_at": agent.get("expires_at")})
        return kind, agent, None
    if kind in ("admin", "session"):
        return kind, None, None
    # 匿名
    if ctx.get("credential_required"):
        return kind, None, err_body("UNAUTHORIZED",
                                    "服务以 --token 启动，/mcp 须带智能体令牌或管理员凭据",
                                    {"hint": "Authorization: Bearer sfk_…；"
                                             "管理员用 X-SF-Token 头"})
    if not ctx.get("remote_ok", True):
        return kind, None, err_body("UNAUTHORIZED",
                                    "未开启 --token 时 /mcp 仅允许本机访问",
                                    {"hint": "远端接入请以 --token 启动：server.py --token <管理员令牌>"})
    return kind, None, None


# ---------------------------------------------------------------- JSON-RPC 单条处理

def _protocol_of(headers, session):
    """协议版本：请求头 > 会话记录 > 默认。返回 (version, error)。"""
    h = (headers.get("MCP-Protocol-Version") or "").strip()
    if h:
        if h not in PROTOCOLS:
            return None, err_body("VALIDATION", f"不支持的 MCP 协议版本 {h}",
                                  {"supported": PROTOCOLS,
                                   "hint": "省略该头则用会话协商值或本服务默认版本"})
        return h, None
    if session and session.get("protocol"):
        return session["protocol"], None
    return DEFAULT_PROTOCOL, None


def _instructions(ctx, kind, agent):
    scope = "管理员凭据（全量工具）" if kind in ("admin", "session", "anon") else \
        f"智能体 {agent.get('name')}：项目 {', '.join(sorted(agent.get('scopes', {}))) or '（无授权）'}"
    return (
        f"Scenario Forge 场景库（v{C.VERSION}）。当前凭据：{scope}。"
        f"接入步骤：① tools/list 看可用工具（{len(ctx.get('allowed_tools') or [])} 个）；"
        "② 先调 sf_contract（默认＝枚举/状态机/错误码与目录）、sf_whoami 自检身份；"
        "端点按需：section=endpoints 看索引、endpoint=<id> 取单个，别一次读全量；"
        "③ 写操作走 sf_propose 提交提案，approve/reject/delete-* 属人专属（403 HUMAN_ONLY），"
        "不要尝试；④ 长任务用 sf_heartbeat 报 run 状态，控制台可在「智能体 → 运行监控」看到。"
        f"本端点：{ctx.get('url') or '/mcp'}。"
    )


def _validate_args(tool, args):
    """参数校验（与 stdio 传输同口径）：必填 / 白名单 / 整型。"""
    for req in tool["inputSchema"].get("required", []):
        if not args.get(req):
            return f"缺少必填参数 {req}"
    allowed = set((tool["inputSchema"].get("properties") or {}).keys())
    unknown = [k for k in args if k not in allowed]
    if unknown:
        return f"未知参数 {unknown}（允许：{sorted(allowed)}）"
    for key, spec in (tool["inputSchema"].get("properties") or {}).items():
        if spec.get("type") == "integer" and args.get(key) not in (None, ""):
            try:
                int(args[key])
            except (TypeError, ValueError):
                return f"{key} 须为整数，收到 {args[key]!r}"
    return None


def _tools_call(params, ctx, rid):
    name = params.get("name") or ""
    tool = tool_for(name)
    if not tool:
        return rpc_error(rid, INVALID_PARAMS, f"未知工具 {name}")
    raw = dict(params.get("arguments") or {})
    bad = _validate_args(tool, raw)
    if bad:
        return rpc_error(rid, INVALID_PARAMS, bad)
    build_kw = dict(raw)
    if ctx.get("default_project") and not build_kw.get("project"):
        build_kw["project"] = ctx["default_project"]
    if ctx.get("run_id") and not build_kw.get("run_id"):
        build_kw["run_id"] = ctx["run_id"]
    mapping = tool.get("http") or TOOL_HTTP.get(name)
    if not mapping:
        return rpc_error(rid, METHOD_NOT_FOUND,
                         f"工具 {name} 无 HTTP 映射（本传输只走服务端接口）")
    method, path, build = mapping
    try:
        query, body = build(build_kw)
    except KeyError as e:
        return rpc_error(rid, INVALID_PARAMS, f"参数构造失败：{e}")
    if body:
        body = {k: v for k, v in body.items() if v is not None}
    if name == "sf_heartbeat" and not (body or {}).get("run_id"):
        payload = {"ok": False, "error": {"code": "VALIDATION",
                                          "message": "心跳缺 run_id：传参数或发 X-SF-Run-Id 头",
                                          "details": {}}}
    else:
        payload = _call_api(ctx, method, path, query, body)
    return rpc_ok(rid, tool_result(payload))


def _handle_one(msg, headers, ctx, sid_holder):
    """处理单条 JSON-RPC 消息；通知返回 None。"""
    if not isinstance(msg, dict) or not isinstance(msg.get("method"), str):
        return rpc_error(msg.get("id") if isinstance(msg, dict) else None,
                         INVALID_REQUEST, "非法的 JSON-RPC 请求")
    method = msg["method"]
    rid = msg.get("id")
    params = msg.get("params") or {}
    if not isinstance(params, dict):
        return rpc_error(rid, INVALID_PARAMS, "params 须为对象")
    if method.startswith("notifications/"):
        return None
    if method == "initialize":
        req = (params.get("protocolVersion") or "").strip()
        protocol = req if req in PROTOCOLS else DEFAULT_PROTOCOL
        sid = new_session(protocol, ctx.get("default_project", ""),
                          ctx.get("run_id", ""),
                          (ctx.get("agent") or {}).get("agent_id", "")
                          if ctx.get("kind") == "agent" else "")
        sid_holder["sid"] = sid
        return rpc_ok(rid, {
            "protocolVersion": protocol,
            "capabilities": {"tools": {"listChanged": False},
                             "prompts": {"listChanged": False}},
            "serverInfo": {"name": "scenario-forge", "version": C.VERSION},
            "instructions": _instructions(ctx, ctx.get("kind"), ctx.get("agent")),
        })
    if method == "ping":
        return rpc_ok(rid, {})
    if method == "tools/list":
        allowed = set(ctx.get("allowed_tools") or [])
        tools = [{"name": t["name"], "description": t["description"],
                  "inputSchema": t["inputSchema"],
                  "annotations": {"readOnlyHint": t["annotate"] == "read"}}
                 for t in TOOLS if not allowed or t["name"] in allowed]
        return rpc_ok(rid, {"tools": tools, "nextCursor": None,
                            "x-sf-tool-count": len(tools)})
    if method == "tools/call":
        return _tools_call(params, ctx, rid)
    if method == "prompts/list":
        return rpc_ok(rid, {"prompts": [
            {"name": f"role:{r}", "description": f"{C.ROLE_PRESETS.get(r, {}).get('name', r)}提示词模板"}
            for r in SPEC["prompt_roles"]]})
    if method == "prompts/get":
        name = params.get("name") or ""
        role = name[len("role:"):] if name.startswith("role:") else name
        if role not in SPEC["prompt_roles"]:
            return rpc_error(rid, INVALID_PARAMS,
                             f"未知提示词 {name}（可用：role:{',role:'.join(SPEC['prompt_roles'])}）")
        args = params.get("arguments") or {}
        project = args.get("project") or ctx.get("default_project") or "default"
        res = _call_api(ctx, "GET", "/api/prompts", {"role": role, "project": project})
        md = res.get("result", {}).get("md", "") if res.get("ok") else \
            (res.get("error") or {}).get("message", "")
        return rpc_ok(rid, {"description": f"role:{role} 提示词模板",
                            "messages": [{"role": "user",
                                          "content": {"type": "text", "text": md}}]})
    return rpc_error(rid, METHOD_NOT_FOUND, f"未知方法 {method}")


# ---------------------------------------------------------------- 入口

def handle(method, body, headers, ctx):
    """处理一次 /mcp 请求，返回 (http_status, resp_headers, body_bytes)。"""
    method = (method or "POST").upper()
    if method == "GET":
        return (405, {"Allow": "POST, DELETE"},
                _json_body(err_body("VALIDATION",
                                    "本端点不提供服务端主动推送流（无 server-initiated SSE）；"
                                    "请用 POST /mcp 发送 JSON-RPC",
                                    {"allow": ["POST", "DELETE"]})))
    if method == "DELETE":
        sid = (headers.get(SESSION_HEADER) or "").strip()
        if not sid:
            return 400, {}, _json_body(err_body("MISSING_FIELD",
                                                f"缺少 {SESSION_HEADER} 头"))
        if drop_session(sid):
            return 204, {}, b""
        return 404, {}, _json_body(err_body("NOT_FOUND", "会话不存在或已结束",
                                            {"session_header": SESSION_HEADER}))
    if method != "POST":
        return 405, {"Allow": "POST, DELETE"}, _json_body(
            err_body("VALIDATION", f"不支持的 HTTP 方法 {method}"))

    # —— 解析
    try:
        data = json.loads(body.decode("utf-8")) if body else None
    except (json.JSONDecodeError, UnicodeDecodeError):
        return 400, {}, _json_body({"jsonrpc": "2.0", "id": None,
                                    "error": {"code": PARSE_ERROR, "message": "Parse error"}})
    if data is None:
        return 400, {}, _json_body({"jsonrpc": "2.0", "id": None,
                                    "error": {"code": INVALID_REQUEST,
                                              "message": "请求体为空（应为 JSON-RPC 对象）"}})
    is_batch = isinstance(data, list)
    messages = data if is_batch else [data]
    if not messages:
        return 400, {}, _json_body({"jsonrpc": "2.0", "id": None,
                                    "error": {"code": INVALID_REQUEST, "message": "空批次"}})

    # —— 凭据
    kind, agent, auth_err = _auth(ctx)
    if auth_err:
        return 401, {"WWW-Authenticate": "Bearer"}, _json_body(auth_err)
    if kind == "session" and not ctx.get("origin_ok", True):
        return 403, {}, _json_body(err_body("FORBIDDEN_SCOPE",
                                            "会话 Cookie 的 POST 须同源请求（Origin 校验未通过）"))
    ctx = dict(ctx, kind=kind, agent=agent)
    if ctx.get("default_project") is None:
        ctx["default_project"] = (agent or {}).get("scopes") and \
            next(iter(agent["scopes"]), "") or ""

    # —— 会话（initialize 建；其余须带，?stateless=1 免）
    sid = (headers.get(SESSION_HEADER) or "").strip()
    session = touch_session(sid) if sid else None
    has_initialize = any(isinstance(m, dict) and m.get("method") == "initialize"
                         for m in messages)
    if not has_initialize:
        stateless = bool(ctx.get("stateless"))
        if not stateless:
            if not sid:
                return 400, {}, _json_body(err_body(
                    "MISSING_FIELD", f"缺少 {SESSION_HEADER} 头（先 POST initialize 取会话）",
                    {"hint": "无状态客户端可在 URL 加 ?stateless=1，或先完成 initialize 握手"}))
            if session is None:
                return 404, {}, _json_body(err_body(
                    "NOT_FOUND", "会话不存在或已过期（24h）",
                    {"hint": "重新 POST initialize；或结束会话后重建"}))
    protocol, perr = _protocol_of(headers, session)
    if perr:
        return 400, {}, _json_body(perr)
    ctx["protocol"] = protocol
    if session:
        ctx.setdefault("default_project", session.get("project") or ctx.get("default_project"))
        ctx["run_id"] = ctx.get("run_id") or session.get("run_id") or ""

    # —— 逐条处理
    sid_holder = {}
    out = []
    for m in messages:
        r = _handle_one(m, headers, ctx, sid_holder)
        if r is not None:
            out.append(r)
    if sid_holder.get("sid"):                     # initialize：回协商后的实际版本
        protocol = (SESSIONS.get(sid_holder["sid"]) or {}).get("protocol") or protocol
    resp_headers = {"MCP-Protocol-Version": protocol}
    if sid_holder.get("sid"):
        resp_headers[SESSION_HEADER] = sid_holder["sid"]
    if not out:                                  # 只有通知：202 无正文
        return 202, resp_headers, b""
    payload = out if is_batch else out[0]
    return 200, resp_headers, _json_body(payload)
