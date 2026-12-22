#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""server.py — Scenario Forge 本地薄服务（Python 标准库，零依赖）。

多项目支持：所有 API 带 project 参数（查询串或 POST 体），缺省 default。
职责（与 Web 控制台职责边界一致，只两件事）：
  1. 托管 web/console.html（GET /）；
  2. 提供 JSON API：projects / new-project / stats / scenarios / personas /
     pending / ledger / grid / propose / approve / reject / report /
     build-suite / derive。

API 经 subprocess 调用 forge.py --project <name>，不重复实现业务逻辑；
approve/reject 只接受 POST（人经控制台触发）。
本地回环部署：python3 scripts/server.py [--port 8765]，无账号体系。
"""

import argparse
import json
import subprocess
import sys
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

ROOT = Path(__file__).resolve().parent.parent
FORGE = ROOT / "scripts" / "forge.py"
CONSOLE = ROOT / "web" / "console.html"
PROJECTS_DIR = ROOT / "projects"

MAX_BODY = 64 * 1024  # 64 KB


def run_forge(args_list, stdin_text=None):
    """调用 forge.py，返回 (status_code, dict)。forge 非零退出视为 400。"""
    proc = subprocess.run(
        [sys.executable, str(FORGE)] + args_list,
        capture_output=True, text=True, input=stdin_text, timeout=30,
    )
    if proc.returncode == 0:
        try:
            return 200, json.loads(proc.stdout)
        except json.JSONDecodeError:
            return 200, {"raw": proc.stdout}
    err = proc.stderr.strip() or proc.stdout.strip() or "forge.py 执行失败"
    return 400, {"error": err}


def project_arg(project):
    """把项目名转成 forge.py 参数；空值用缺省。"""
    return ["--project", project] if project else []


class Handler(BaseHTTPRequestHandler):
    server_version = "ScenarioForge/0.2"

    def _send(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, html_text):
        body = html_text.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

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

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        proj = self._project_of(q)
        pa = project_arg(proj)

        if u.path in ("/", "/index.html", "/console"):
            if not CONSOLE.exists():
                return self._send(500, {"error": "web/console.html 不存在"})
            return self._send_html(CONSOLE.read_text(encoding="utf-8"))
        if u.path == "/api/projects":
            return self._send(*run_forge(["projects"]))
        if u.path == "/api/stats":
            return self._send(*run_forge(pa + ["stats"]))
        if u.path == "/api/scenarios":
            args = pa + ["list"]
            if q.get("status"):
                args += ["--status", q["status"]]
            return self._send(*run_forge(args))
        if u.path == "/api/pending":
            return self._send(*run_forge(pa + ["pending"]))
        if u.path == "/api/demands":
            return self._send(*run_forge(pa + ["demands"]))
        if u.path == "/api/grid":
            grid_path = PROJECTS_DIR / (proj or "default") / "grid.json"
            if not grid_path.exists():
                return self._send(500, {"error": f"项目 {proj or 'default'} 的 grid.json 不存在"})
            return self._send(200, json.loads(grid_path.read_text(encoding="utf-8")))
        if u.path == "/api/scenario-detail":
            sid = q.get("scenario", "")
            if not sid:
                return self._send(400, {"error": "缺少 scenario"})
            proj_dir = PROJECTS_DIR / (proj or "default")
            sc_path = proj_dir / "scenarios" / f"{sid}.json"
            if not sc_path.exists():
                return self._send(404, {"error": f"场景 {sid} 不存在"})
            sc = json.loads(sc_path.read_text(encoding="utf-8"))
            # 画像定义（名称/锚点/负面属性）
            persona = None
            pm = proj_dir / "personas" / f"{sc.get('persona_anchor','')}.md"
            if pm.exists():
                persona = {"file": pm.read_text(encoding="utf-8")}
            # 判据条目（rubric 维度全文）
            rubric = None
            ref = sc.get("acceptance_ref", "")
            if "#" in ref:
                ver, dim = ref.split("#", 1)
                rp = proj_dir / "rubrics" / f"{ver}.json"
                if rp.exists():
                    r = json.loads(rp.read_text(encoding="utf-8"))
                    rubric = {"version": ver,
                              "dimension": r.get("dimensions", {}).get(dim, {})}
            # 台账历史（该场景相关）
            history = []
            led = proj_dir / "ledger.jsonl"
            if led.exists():
                for line in led.read_text(encoding="utf-8").splitlines():
                    if not line.strip():
                        continue
                    try:
                        e = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if e.get("scenario_id") == sid:
                        history.append(e)
            # 所属场景集
            in_suites = []
            for p in sorted(proj_dir.glob("suites/SUITE-*.json")):
                s2 = json.loads(p.read_text(encoding="utf-8"))
                if sid in [m.get("scenario_id") for m in s2.get("members", [])]:
                    in_suites.append({"suite_id": s2["suite_id"], "status": s2.get("status"),
                                      "reason": next((m.get("selection_reason") for m in s2["members"] if m.get("scenario_id") == sid), "")})
            return self._send(200, {"scenario": sc, "persona": persona,
                                    "rubric": rubric, "history": history[::-1],
                                    "suites": in_suites})
        if u.path == "/api/personas":
            pdir = PROJECTS_DIR / (proj or "default") / "personas"
            import re as _re
            items = []
            if pdir.is_dir():
                for p in sorted(pdir.glob("P-*.md")):
                    text = p.read_text(encoding="utf-8")
                    lines = text.splitlines()
                    m = _re.match(r"#\s*(P-\d+)\s+(.+)", lines[0].strip() if lines else "")
                    anchor = negative = ""
                    for ln in lines:
                        if ln.startswith("- 画像锚点："):
                            anchor = ln.split("：", 1)[-1].strip()
                        elif ln.startswith("- 负面属性："):
                            negative = ln.split("：", 1)[-1].strip()
                    items.append({"id": m.group(1) if m else p.stem,
                                  "name": m.group(2).strip() if m else "",
                                  "anchor": anchor, "negative": negative})
            return self._send(200, {"project": proj or "default", "personas": items})
        if u.path == "/api/suite-detail":
            su = q.get("suite", "")
            sp = PROJECTS_DIR / (proj or "default") / "suites" / f"{su}.json"
            if not sp.exists():
                return self._send(404, {"error": f"场景集 {su} 不存在"})
            return self._send(200, json.loads(sp.read_text(encoding="utf-8")))
        if u.path == "/api/ledger":
            led = PROJECTS_DIR / (proj or "default") / "ledger.jsonl"
            entries = []
            if led.exists():
                for line in led.read_text(encoding="utf-8").splitlines():
                    if line.strip():
                        try:
                            entries.append(json.loads(line))
                        except json.JSONDecodeError:
                            pass
            return self._send(200, {"project": proj or "default",
                                    "count": len(entries), "entries": entries[-200:]})
        self._send(404, {"error": f"未知路径 {u.path}"})

    def do_POST(self):
        u = urlparse(self.path)
        body = self._read_body()
        if body is None:
            return self._send(413, {"error": "请求体过大"})
        try:
            payload = json.loads(body) if body else {}
        except json.JSONDecodeError:
            return self._send(400, {"error": "请求体不是合法 JSON"})
        proj = self._project_of({}, payload)
        pa = project_arg(proj)

        if u.path == "/api/new-project":
            name = payload.get("name", "")
            if not name:
                return self._send(400, {"error": "缺少 name"})
            return self._send(*run_forge(["new-project", "--name", name]))
        if u.path == "/api/delete-project":
            name = payload.get("name", "")
            confirm = payload.get("confirm", "")
            if not name or confirm != name:
                return self._send(400, {"error": "缺少 name，或 confirm 与 name 不一致（删除项目需二次确认）"})
            return self._send(*run_forge(["delete-project", "--name", name, "--confirm", confirm]))
        if u.path == "/api/rename-project":
            old, new = payload.get("old", ""), payload.get("new", "")
            if not old or not new:
                return self._send(400, {"error": "缺少 old 或 new"})
            return self._send(*run_forge(["rename-project", "--old", old, "--new", new]))
        if u.path == "/api/add-persona":
            name = payload.get("name", "")
            anchor = payload.get("anchor", "")
            if not name or not anchor:
                return self._send(400, {"error": "缺少 name 或 anchor"})
            args = pa + ["add-persona", "--name", name, "--anchor", anchor]
            if payload.get("negative"):
                args += ["--negative", payload["negative"]]
            return self._send(*run_forge(args))
        if u.path == "/api/set-grid":
            tasks = payload.get("tasks", "")
            if not tasks:
                return self._send(400, {"error": "缺少 tasks（格式 T1:核心:5,T2:周边:3）"})
            return self._send(*run_forge(pa + ["set-grid", "--tasks", tasks]))
        if u.path == "/api/init-rubric":
            return self._send(*run_forge(pa + ["init-rubric"]))
        if u.path == "/api/propose":
            return self._send(*run_forge(pa + ["propose", "--json", json.dumps(
                payload, ensure_ascii=False)]))
        if u.path == "/api/approve":
            pr = payload.get("pr_id", "")
            if not pr:
                return self._send(400, {"error": "缺少 pr_id"})
            return self._send(*run_forge(pa + ["approve", "--pr", pr]))
        if u.path == "/api/reject":
            pr = payload.get("pr_id", "")
            reason = payload.get("reason", "")
            if not pr or not reason:
                return self._send(400, {"error": "缺少 pr_id 或 reason（驳回必填理由）"})
            return self._send(*run_forge(pa + ["reject", "--pr", pr, "--reason", reason]))
        if u.path == "/api/report":
            sid = payload.get("scenario_id", "")
            ev = payload.get("evidence", {})
            if not sid or not ev:
                return self._send(400, {"error": "缺少 scenario_id 或 evidence"})
            return self._send(*run_forge(pa + ["report", "--scenario", sid,
                                              "--evidence", json.dumps(ev, ensure_ascii=False)]))
        if u.path == "/api/build-suite":
            args = pa + ["build-suite"]
            if payload.get("iteration_ref"):
                args += ["--iteration-ref", payload["iteration_ref"]]
            return self._send(*run_forge(args))
        if u.path == "/api/derive":
            suite = payload.get("suite_id", "")
            if not suite:
                return self._send(400, {"error": "缺少 suite_id"})
            return self._send(*run_forge(pa + ["derive", "--suite", suite]))
        self._send(404, {"error": f"未知路径 {u.path}"})

    def log_message(self, fmt, *args):
        sys.stderr.write(f"[server] {self.address_string()} {fmt % args}\n")


def main():
    ap = argparse.ArgumentParser(description="Scenario Forge 本地薄服务（多项目）")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--no-open", action="store_true", help="不自动打开浏览器")
    args = ap.parse_args()

    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    url = f"http://{args.host}:{args.port}/"
    print(f"Scenario Forge 控制台：{url}  (Ctrl-C 停止)")
    if not args.no_open:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")


if __name__ == "__main__":
    main()