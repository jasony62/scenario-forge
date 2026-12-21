#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""server.py — Scenario Forge 本地薄服务（Python 标准库，零依赖）。

职责（与 Web 控制台职责边界一致，只两件事）：
  1. 托管 web/console.html（GET /）；
  2. 提供 JSON API：stats / scenarios / personas / pending / ledger /
     suites / propose / approve / reject / report / build-suite / derive。

API 经 subprocess 调用 forge.py，不重复实现业务逻辑；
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


class Handler(BaseHTTPRequestHandler):
    server_version = "ScenarioForge/0.1"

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

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if u.path in ("/", "/index.html", "/console"):
            if not CONSOLE.exists():
                return self._send(500, {"error": "web/console.html 不存在"})
            return self._send_html(CONSOLE.read_text(encoding="utf-8"))
        if u.path == "/api/stats":
            return self._send(*run_forge(["stats"]))
        if u.path == "/api/scenarios":
            args = ["list"]
            if q.get("status"):
                args += ["--status", q["status"]]
            return self._send(*run_forge(args))
        if u.path == "/api/pending":
            return self._send(*run_forge(["pending"]))
        if u.path == "/api/suites":
            return self._send(*run_forge(["stats"]))  # stats 内含 suites；简化
        if u.path == "/api/grid":
            grid_path = ROOT / "grid.json"
            if not grid_path.exists():
                return self._send(500, {"error": "grid.json 不存在"})
            return self._send(200, json.loads(grid_path.read_text(encoding="utf-8")))
        if u.path == "/api/personas":
            return self._send(200, {"personas": sorted(
                p.stem for p in (ROOT / "personas").glob("P-*.md"))})
        if u.path == "/api/ledger":
            led = ROOT / "ledger.jsonl"
            entries = []
            if led.exists():
                for line in led.read_text(encoding="utf-8").splitlines():
                    if line.strip():
                        try:
                            entries.append(json.loads(line))
                        except json.JSONDecodeError:
                            pass
            return self._send(200, {"count": len(entries), "entries": entries[-200:]})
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

        if u.path == "/api/propose":
            return self._send(*run_forge(["propose", "--json", json.dumps(
                payload, ensure_ascii=False)]))
        if u.path == "/api/approve":
            pr = payload.get("pr_id", "")
            if not pr:
                return self._send(400, {"error": "缺少 pr_id"})
            return self._send(*run_forge(["approve", "--pr", pr]))
        if u.path == "/api/reject":
            pr = payload.get("pr_id", "")
            reason = payload.get("reason", "")
            if not pr or not reason:
                return self._send(400, {"error": "缺少 pr_id 或 reason（驳回必填理由）"})
            return self._send(*run_forge(["reject", "--pr", pr, "--reason", reason]))
        if u.path == "/api/report":
            sid = payload.get("scenario_id", "")
            ev = payload.get("evidence", {})
            if not sid or not ev:
                return self._send(400, {"error": "缺少 scenario_id 或 evidence"})
            return self._send(*run_forge(["report", "--scenario", sid,
                                          "--evidence", json.dumps(ev, ensure_ascii=False)]))
        if u.path == "/api/build-suite":
            args = ["build-suite"]
            if payload.get("iteration_ref"):
                args += ["--iteration-ref", payload["iteration_ref"]]
            return self._send(*run_forge(args))
        if u.path == "/api/derive":
            suite = payload.get("suite_id", "")
            if not suite:
                return self._send(400, {"error": "缺少 suite_id"})
            return self._send(*run_forge(["derive", "--suite", suite]))
        self._send(404, {"error": f"未知路径 {u.path}"})

    def log_message(self, fmt, *args):
        sys.stderr.write(f"[server] {self.address_string()} {fmt % args}\n")


def main():
    ap = argparse.ArgumentParser(description="Scenario Forge 本地薄服务")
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