#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""server.py — Scenario Forge 本地薄服务（Python 标准库，零依赖）。

多项目支持：所有 API 带 project 参数（POST 体 > 查询串 > default）。
职责（与 forge.py 单点业务逻辑一致，HTTP 只做转接）：
  1. 托管 web/console.html（GET /）；
  2. 提供 JSON API（端点契约见 scripts/contract.py，OpenAPI 见 /openapi.json）。

错误模型：统一 {"error":{code,message,details}}，HTTP 状态按 code 映射：
  MISSING_FIELD/VALIDATION→400，NOT_FOUND→404，CONFLICT→409，
  TIMEOUT→504，UNKNOWN→500。

部署边界（默认本地回环、无鉴权）：
  --token T   开启令牌校验（须带 X-SF-Token: T；此模式下 Web 控制台无法直连，
              供跨进程/容器接入的场景使用）
  --cors      允许跨源（默认仅同源；开启会增加所有 API 的 CORS 头）
长操作：无异步任务接口，同步超时 30s（超时返回 TIMEOUT，建议拆小）。
"""

import argparse
import json
import subprocess
import sys
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

sys.path.insert(0, str(Path(__file__).resolve().parent))
import contract as C  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
FORGE = ROOT / "scripts" / "forge.py"
CONSOLE = ROOT / "web" / "console.html"

MAX_BODY = 64 * 1024        # 64 KB
FORGE_TIMEOUT = 30          # 同步超时；批量操作建议拆小（无异步任务接口）
STATE = {"token": "", "cors": False}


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


def run_forge(args_list, stdin_text=None):
    """调 forge.py，返回 (status_code, dict)。非零退出按 [SFERR] 行结构化报错。"""
    try:
        proc = subprocess.run(
            [sys.executable, str(FORGE)] + args_list,
            capture_output=True, text=True, input=stdin_text, timeout=FORGE_TIMEOUT,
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


class Handler(BaseHTTPRequestHandler):
    server_version = f"ScenarioForge/{C.VERSION}"

    # ------------------------------------------------------------ 下发
    def _send(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        rid = self.headers.get("X-Request-Id") or uuid.uuid4().hex[:12]
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Request-Id", rid)
        self.send_header("X-SF-Version", C.VERSION)
        if STATE["cors"]:
            self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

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

    # ------------------------------------------------------------ 通用
    def _read_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            return None
        return self.rfile.read(length).decode("utf-8") if length else ""

    def _project_of(self, q, payload=None):
        """项目名优先级：POST 体 project > 查询串 project > default。"""
        if payload and payload.get("project"):
            return str(payload["project"])
        return q.get("project", "")

    def _check_token(self):
        """--token 模式下校验 X-SF-Token；未开启直接放行。"""
        if not STATE["token"]:
            return True
        if self.headers.get("X-SF-Token") == STATE["token"]:
            return True
        self._err("VALIDATION", "缺少或错误的 X-SF-Token（服务以 --token 启动，须带请求头）",
                  {"header": "X-SF-Token"})
        return False

    def _do_preflight(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-SF-Token, X-Request-Id")
        self.end_headers()

    # ------------------------------------------------------------ GET
    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        proj = self._project_of(q)
        pa = project_arg(proj)
        path = u.path

        # 页面与免鉴权自省（/、/health、/openapi.json 不查 token）
        if path in ("/", "/index.html", "/console"):
            if not CONSOLE.exists():
                return self._err("UNKNOWN", "web/console.html 不存在", http=500)
            return self._send_html(CONSOLE.read_text(encoding="utf-8"))
        if path == "/health":
            nprojs = None
            try:
                for p in (ROOT / "projects").iterdir():
                    if p.is_dir() and p.name != "_projects.jsonl":
                        nprojs = (nprojs or 0) + 1
            except OSError:
                nprojs = None
            return self._send(200, {
                "status": "ok", "name": "scenario-forge", "version": C.VERSION,
                "contract_version": C.CONTRACT_VERSION,
                "default_project": "default",
                "project_count": nprojs,
                "forge": str(FORGE.relative_to(ROOT)),
                "auth": "token" if STATE["token"] else "none",
                "timeout_s": FORGE_TIMEOUT,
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

        # 其余 API 均过 token
        if not self._check_token():
            return
        if path == "/api/projects":
            return self._send(*run_forge(["projects"]))
        if path == "/api/stats":
            return self._send(*run_forge(pa + ["stats"]))
        if path == "/api/check":
            # 巡检发现问题（rc!=0）时 forge 仍输出完整报告：run_forge 已透传为 (200, 报告)
            return self._send(*run_forge(pa + ["check"]))
        if path == "/api/scenarios":
            args = pa + ["list"]
            if q.get("status"):
                args += ["--status", q["status"]]
            if q.get("limit"):
                args += ["--limit", q["limit"]]
            if q.get("offset"):
                args += ["--offset", q["offset"]]
            return self._send(*run_forge(args))
        if path == "/api/scenario-detail":
            sid = q.get("scenario", "")
            if not sid:
                return self._err("MISSING_FIELD", "缺少 scenario", {"missing": ["scenario"]})
            return self._send(*run_forge(pa + ["scenario-detail", "--scenario", sid]))
        if path == "/api/personas":
            return self._send(*run_forge(pa + ["personas"]))
        if path == "/api/rubrics":
            return self._send(*run_forge(pa + ["rubrics"]))
        if path == "/api/grid":
            return self._send(*run_forge(pa + ["grid"]))
        if path == "/api/suite-detail":
            su = q.get("suite", "")
            if not su:
                return self._err("MISSING_FIELD", "缺少 suite", {"missing": ["suite"]})
            return self._send(*run_forge(pa + ["suite-detail", "--suite", su]))
        if path == "/api/ledger":
            args = pa + ["ledger"]
            if q.get("limit"):
                if not str(q["limit"]).isdigit():
                    return self._err("VALIDATION", "limit 须为非负整数", {"field": "limit"})
                args += ["--limit", q["limit"]]
            if q.get("offset"):
                if not str(q["offset"]).isdigit():
                    return self._err("VALIDATION", "offset 须为非负整数", {"field": "offset"})
                args += ["--offset", q["offset"]]
            return self._send(*run_forge(args))
        if path == "/api/pending":
            return self._send(*run_forge(pa + ["pending"]))
        if path == "/api/demands":
            return self._send(*run_forge(pa + ["demands"]))
        if path == "/api/reports":
            args = pa + ["reports"]
            if q.get("demand"):
                args += ["--demand", q["demand"]]
            return self._send(*run_forge(args))
        if path == "/api/demand-detail":
            dm = q.get("demand", "")
            if not dm:
                return self._err("MISSING_FIELD", "缺少 demand", {"missing": ["demand"]})
            return self._send(*run_forge(pa + ["demand-detail", "--demand", dm]))
        self._err("NOT_FOUND", f"未知路径 {path}")

    # ------------------------------------------------------------ POST
    def do_POST(self):
        u = urlparse(self.path)
        body = self._read_body()
        if body is None:
            return self._err("VALIDATION", "请求体过大", http=413)
        try:
            payload = json.loads(body) if body else {}
        except json.JSONDecodeError:
            return self._err("VALIDATION", "请求体不是合法 JSON")
        if not self._check_token():
            return
        proj = self._project_of({}, payload)
        pa = project_arg(proj)
        path = u.path

        if path == "/api/new-project":
            name = payload.get("name", "")
            if not name:
                return self._err("MISSING_FIELD", "缺少 name", {"missing": ["name"]})
            return self._send(*run_forge(["new-project", "--name", name]))
        if path == "/api/delete-project":
            name = payload.get("name", "")
            confirm = payload.get("confirm", "")
            if not name or confirm != name:
                return self._err("MISSING_FIELD",
                                 "缺少 name，或 confirm 与 name 不一致（删除项目需二次确认）",
                                 {"missing": [k for k in ("name", "confirm") if not payload.get(k)]})
            return self._send(*run_forge(["delete-project", "--name", name, "--confirm", confirm]))
        if path == "/api/rename-project":
            old, new = payload.get("old", ""), payload.get("new", "")
            if not old or not new:
                return self._err("MISSING_FIELD", "缺少 old 或 new",
                                 {"missing": [k for k in ("old", "new") if not payload.get(k)]})
            return self._send(*run_forge(["rename-project", "--old", old, "--new", new]))
        if path == "/api/add-persona":
            name = payload.get("name", "")
            anchor = payload.get("anchor", "")
            if not name or not anchor:
                return self._err("MISSING_FIELD", "缺少 name 或 anchor",
                                 {"missing": [k for k in ("name", "anchor") if not payload.get(k)]})
            args = pa + ["add-persona", "--name", name, "--anchor", anchor]
            if payload.get("negative"):
                args += ["--negative", payload["negative"]]
            return self._send(*run_forge(args))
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
            return self._send(*run_forge(args))
        if path == "/api/delete-persona":
            pid = payload.get("persona_id", "")
            if not pid:
                return self._err("MISSING_FIELD", "缺少 persona_id", {"missing": ["persona_id"]})
            args = pa + ["delete-persona", "--persona-id", pid]
            if payload.get("force") == "force":
                args += ["--force", "force"]
            return self._send(*run_forge(args))
        if path == "/api/set-grid":
            tasks = payload.get("tasks", "")
            if not tasks:
                return self._err("MISSING_FIELD", "缺少 tasks（格式 T1:核心:5,T2:周边:3）",
                                 {"missing": ["tasks"]})
            return self._send(*run_forge(pa + ["set-grid", "--tasks", tasks]))
        if path == "/api/init-rubric":
            return self._send(*run_forge(pa + ["init-rubric"]))
        if path == "/api/propose":
            return self._send(*run_forge(pa + ["propose", "--json", json.dumps(
                payload, ensure_ascii=False)]))
        if path == "/api/approve":
            pr = payload.get("pr_id", "")
            if not pr:
                return self._err("MISSING_FIELD", "缺少 pr_id", {"missing": ["pr_id"]})
            return self._send(*run_forge(pa + ["approve", "--pr", pr]))
        if path == "/api/reject":
            pr = payload.get("pr_id", "")
            reason = payload.get("reason", "")
            if not pr or not reason:
                return self._err("MISSING_FIELD", "缺少 pr_id 或 reason（驳回必填理由）",
                                 {"missing": [k for k in ("pr_id", "reason") if not payload.get(k)]})
            return self._send(*run_forge(pa + ["reject", "--pr", pr, "--reason", reason]))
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
                if payload.get("actor"):
                    args += ["--actor", payload["actor"]]
            else:
                args += ["--scenario", sid]
            return self._send(*run_forge(args))
        if path == "/api/delete-demand":
            did = payload.get("demand_id", "")
            if not did:
                return self._err("MISSING_FIELD", "缺少 demand_id", {"missing": ["demand_id"]})
            args = pa + ["delete-demand", "--demand", did, "--confirm", did]
            if payload.get("force"):
                args += ["--force"]
            return self._send(*run_forge(args))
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
            return self._send(*run_forge(args))
        if path == "/api/build-suite":
            args = pa + ["build-suite"]
            if payload.get("iteration_ref"):
                args += ["--iteration-ref", payload["iteration_ref"]]
            if payload.get("client_ref"):
                args += ["--client-ref", payload["client_ref"]]
            return self._send(*run_forge(args))
        if path == "/api/derive":
            suite = payload.get("suite_id", "")
            if not suite:
                return self._err("MISSING_FIELD", "缺少 suite_id", {"missing": ["suite_id"]})
            args = pa + ["derive", "--suite", suite]
            if payload.get("client_ref"):
                args += ["--client-ref", payload["client_ref"]]
            return self._send(*run_forge(args))
        if path == "/api/demand-status":
            did = payload.get("demand_id", "")
            actor = payload.get("actor", "")
            if not did or not actor:
                return self._err("MISSING_FIELD", "缺少 demand_id 或 actor",
                                 {"missing": [k for k in ("demand_id", "actor") if not payload.get(k)]})
            args = pa + ["demand-status", "--demand", did, "--actor", actor]
            if payload.get("to"):
                args += ["--to", payload["to"]]
            return self._send(*run_forge(args))
        if path == "/api/close-suite":
            suite = payload.get("suite_id", "")
            if not suite:
                return self._err("MISSING_FIELD", "缺少 suite_id", {"missing": ["suite_id"]})
            args = pa + ["close-suite", "--suite", suite]
            if payload.get("note"):
                args += ["--note", payload["note"]]
            return self._send(*run_forge(args))
        self._err("NOT_FOUND", f"未知路径 {path}")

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
                    help="开启令牌鉴权：所有 /api/* 须带 X-SF-Token 头（控制台此模式不可直连）")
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
