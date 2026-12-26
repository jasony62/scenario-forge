#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_mcp_http.py — MCP Streamable HTTP（POST /mcp）远程接入测试。

覆盖设计文档「远程接入」链路：
  ① 凭据：无凭据 401 / 坏令牌 401 / 智能体令牌可用；
  ② 握手：initialize 协商协议版本并下发 Mcp-Session-Id；通知 202；
  ③ 会话：缺会话 400 / 未知会话 404 / DELETE 204 后再用 404 / ?stateless=1 免会话；
  ④ 工具面：按 scope 过滤（含人专属剔除）、tools/call 正常、HUMAN_ONLY 403、
     越权 FORBIDDEN_SCOPE（均为 isError 结构，与 stdio 同形）；
  ⑤ 协议：未知方法 -32601、协议版本不支持 400、GET 405；
  ⑥ 审计：tools/call 的调用事件经服务端中间件落盘，via=mcp-http。

真实 server 子进程（随机端口 + --token），测试智能体与事件在 tearDownClass 清理。
"""

import json
import subprocess
import sys
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
import contract as C  # noqa: E402

PORT = 18768
BASE = f"http://127.0.0.1:{PORT}"
MCP_URL = BASE + C.MCP_HTTP["path"]
ADMIN_TOKEN = "unittest-mcp-http-token"
TEST_AGENT_NAME = "unittest-mcph-reader"
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _env  # noqa: E402  数据根隔离

DATA_ROOT = _env.isolate("mcp-http")
EVENTS_FILE = DATA_ROOT / "_agent_events.jsonl"
EVENTS_DIR = DATA_ROOT / "_events"


def read_recent_events(limit=200):
    files = [EVENTS_FILE, Path(str(EVENTS_FILE) + ".1")]
    if EVENTS_DIR.is_dir():
        files.extend(sorted(EVENTS_DIR.glob("*.jsonl")))
    out = []
    for f in files:
        if not f.exists():
            continue
        for line in f.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out[-limit:]


def api(method, path, body=None, headers=None):
    h = {"Content-Type": "application/json"}
    h.update(headers if headers is not None else {"X-SF-Token": ADMIN_TOKEN})
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else {}), dict(r.headers)
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, (json.loads(raw) if raw else {}), dict(e.headers)
        except Exception:
            return e.code, {}, dict(e.headers)


def mcp(payload, token=None, admin=False, sid=None, path=None, extra=None):
    """发一条 JSON-RPC；返回 (status, headers, body)。"""
    h = {"Content-Type": "application/json",
         "Accept": "application/json, text/event-stream"}
    if admin:
        h["X-SF-Token"] = ADMIN_TOKEN
    if token:
        h["Authorization"] = f"Bearer {token}"
    if sid:
        h["Mcp-Session-Id"] = sid
    h.update(extra or {})
    data = json.dumps(payload).encode() if payload is not None else b""
    req = urllib.request.Request(BASE + (path or C.MCP_HTTP["path"]), data=data,
                                 headers=h, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            raw = r.read()
            return r.status, dict(r.headers), (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, dict(e.headers), (json.loads(raw) if raw else None)
        except Exception:
            return e.code, dict(e.headers), {"raw": raw[:300]}


def init(token=None, admin=False, protocol="2025-06-18"):
    return mcp({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": protocol,
                           "clientInfo": {"name": "unittest", "version": "0"}}},
               token=token, admin=admin)


class TestMcpHttp(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.proc = subprocess.Popen(
            [sys.executable, str(ROOT / "scripts" / "server.py"),
             "--port", str(PORT), "--no-open", "--token", ADMIN_TOKEN],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(40):
            try:
                urllib.request.urlopen(BASE + "/health", timeout=1)
                break
            except Exception:
                time.sleep(0.2)
        # 只读智能体（评估角色 + read 能力组）；先清同名残留，避免上次中断污染
        _st, _j, _h = api("GET", "/api/agents")
        for a in _j.get("agents", []):
            if a.get("name") == TEST_AGENT_NAME:
                api("POST", "/api/agents/delete", {"agent_id": a["agent_id"]})
        st, j, _ = api("POST", "/api/agents/create",
                       {"name": TEST_AGENT_NAME, "role": "custom",
                        "scopes": {"default": ["read"]}})
        assert st == 200, f"创建测试智能体失败: {st} {j}"
        cls.agent_id = j["agent"]["agent_id"]
        cls.token = j["token"]
        # 一个可复用的管理员会话
        st, hd, _ = init(admin=True)
        assert st == 200 and hd.get("Mcp-Session-Id")
        cls.admin_sid = hd["Mcp-Session-Id"]

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "agent_id", None):
            api("POST", "/api/agents/delete", {"agent_id": cls.agent_id})
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
            cls.proc.wait(timeout=5)

    # ---------------------------------------------------------- ① 凭据
    def test_01_no_credential_401(self):
        st, hd, body = init()
        self.assertEqual(st, 401)
        self.assertEqual(body["error"]["code"], "UNAUTHORIZED")
        self.assertIn("Bearer", hd.get("WWW-Authenticate", ""))

    def test_02_bad_token_401(self):
        st, _hd, body = init(token="sfk_x_bad_deadbeef")
        self.assertEqual(st, 401)
        self.assertEqual(body["error"]["code"], "UNAUTHORIZED")

    def test_03_admin_token_ok(self):
        st, hd, body = init(admin=True)
        self.assertEqual(st, 200)
        self.assertEqual(body["result"]["serverInfo"]["name"], "scenario-forge")
        self.assertTrue(hd.get("Mcp-Session-Id"))
        self.assertIn("instructions", body["result"])

    # ---------------------------------------------------------- ② 握手
    def test_04_protocol_negotiation(self):
        st, hd, body = init(admin=True, protocol="2025-03-26")
        self.assertEqual(st, 200)
        self.assertEqual(body["result"]["protocolVersion"], "2025-03-26")
        self.assertEqual(hd.get("MCP-Protocol-Version"), "2025-03-26")
        # 请求了不支持的版本：回本服务默认版本（由客户端决定是否继续）
        st, _hd, body = init(admin=True, protocol="1999-01-01")
        self.assertEqual(body["result"]["protocolVersion"],
                         C.MCP_HTTP["default_protocol_version"])

    def test_05_notification_202(self):
        st, _hd, body = mcp({"jsonrpc": "2.0", "method": "notifications/initialized"},
                            admin=True, sid=self.admin_sid)
        self.assertEqual(st, 202)
        self.assertIsNone(body)

    # ---------------------------------------------------------- ③ 会话
    def test_06_missing_session_400(self):
        st, _hd, body = mcp({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, admin=True)
        self.assertEqual(st, 400)
        self.assertEqual(body["error"]["code"], "MISSING_FIELD")

    def test_07_unknown_session_404(self):
        st, _hd, body = mcp({"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
                            admin=True, sid="deadbeef" * 4)
        self.assertEqual(st, 404)
        self.assertEqual(body["error"]["code"], "NOT_FOUND")

    def test_08_stateless_and_delete(self):
        st, _hd, body = mcp({"jsonrpc": "2.0", "id": 4, "method": "tools/list"},
                            admin=True, path=C.MCP_HTTP["path"] + "?stateless=1")
        self.assertEqual(st, 200)
        self.assertTrue(body["result"]["tools"])
        # 建一个临时会话再结束
        _st, hd, _b = init(admin=True)
        sid = hd["Mcp-Session-Id"]
        req = urllib.request.Request(MCP_URL, method="DELETE",
                                     headers={"X-SF-Token": ADMIN_TOKEN,
                                              "Mcp-Session-Id": sid})
        with urllib.request.urlopen(req, timeout=10) as r:
            self.assertEqual(r.status, 204)
        st, _hd, body = mcp({"jsonrpc": "2.0", "id": 5, "method": "tools/list"},
                            admin=True, sid=sid)
        self.assertEqual(st, 404)

    # ---------------------------------------------------------- ④ 工具面
    def test_10_tools_list_filtered_by_scope(self):
        st, hd, body = init(token=self.token)
        self.assertEqual(st, 200)
        sid = hd["Mcp-Session-Id"]
        st, _hd, body = mcp({"jsonrpc": "2.0", "id": 6, "method": "tools/list"},
                            token=self.token, sid=sid)
        names = {t["name"] for t in body["result"]["tools"]}
        self.assertIn("sf_contract", names)          # 元工具
        self.assertIn("sf_stats", names)             # read 组
        self.assertNotIn("sf_approve", names)        # 人专属：不进清单
        self.assertNotIn("sf_init_rubric", names)    # 受审计人专属：不进清单
        self.assertNotIn("sf_new_project", names)    # admin 组
        self.assertTrue(set(C.HUMAN_ONLY_TOOLS).isdisjoint(names))

    def test_11_tools_call_ok(self):
        st, hd, _b = init(token=self.token)
        sid = hd["Mcp-Session-Id"]
        st, _hd, body = mcp({"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                             "params": {"name": "sf_stats", "arguments": {"project": "default"}}},
                            token=self.token, sid=sid)
        self.assertEqual(st, 200)
        res = body["result"]
        self.assertFalse(res["isError"])
        self.assertTrue(res["structuredContent"]["ok"])
        self.assertIn("content", res)                # 文本 JSON 向后兼容
        # 审计：事件经中间件落盘到按日归档，via=mcp-http
        last = None
        for ev in read_recent_events():
            if ev.get("tool") == "sf_stats" and ev.get("via") == "mcp-http":
                last = ev
        self.assertIsNotNone(last, "未找到 via=mcp-http 的调用事件")
        self.assertEqual(last["agent_id"], self.agent_id)
        self.assertEqual(last["status"], "ok")

    def test_11b_contract_tool_slices(self):
        st, hd, _b = init(token=self.token)
        sid = hd["Mcp-Session-Id"]
        st, _hd, body = mcp({"jsonrpc": "2.0", "id": 71, "method": "tools/call",
                             "params": {"name": "sf_contract",
                                        "arguments": {"endpoint": "propose"}}},
                            token=self.token, sid=sid)
        self.assertEqual(st, 200)
        sc = body["result"]["structuredContent"]
        self.assertTrue(sc["ok"])
        self.assertEqual(sc["result"]["endpoint"]["id"], "propose")
        st, _hd, body = mcp({"jsonrpc": "2.0", "id": 72, "method": "tools/call",
                             "params": {"name": "sf_contract", "arguments": {}}},
                            token=self.token, sid=sid)
        sc = body["result"]["structuredContent"]
        self.assertTrue(sc["ok"])
        self.assertNotIn("endpoints", sc["result"])

    def test_12_human_only_is_error(self):
        st, hd, _b = init(token=self.token)
        sid = hd["Mcp-Session-Id"]
        st, _hd, body = mcp({"jsonrpc": "2.0", "id": 8, "method": "tools/call",
                             "params": {"name": "sf_approve",
                                        "arguments": {"pr_id": "PR-0001"}}},
                            token=self.token, sid=sid)
        self.assertEqual(st, 200)                    # 协议层成功，业务层 isError
        res = body["result"]
        self.assertTrue(res["isError"])
        self.assertEqual(res["structuredContent"]["error"]["code"], "HUMAN_ONLY")
        # 受审计 init-rubric 同样人专属硬拦
        st, _hd, body = mcp({"jsonrpc": "2.0", "id": 81, "method": "tools/call",
                             "params": {"name": "sf_init_rubric",
                                        "arguments": {"project": "default",
                                                      "version": "rubric-v2",
                                                      "from": "rubric-v1"}}},
                            token=self.token, sid=sid)
        res = body["result"]
        self.assertTrue(res["isError"])
        self.assertEqual(res["structuredContent"]["error"]["code"], "HUMAN_ONLY")

    def test_13_out_of_scope_forbidden(self):
        st, hd, _b = init(token=self.token)
        sid = hd["Mcp-Session-Id"]
        st, _hd, body = mcp({"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                             "params": {"name": "sf_stats",
                                        "arguments": {"project": "ontology_agent"}}},
                            token=self.token, sid=sid)
        res = body["result"]
        self.assertTrue(res["isError"])
        err = res["structuredContent"]["error"]
        self.assertEqual(err["code"], "FORBIDDEN_SCOPE")
        self.assertEqual(err["details"]["allowed"], ["default"])

    def test_14_unknown_tool_and_params(self):
        st, hd, _b = init(admin=True)
        sid = hd["Mcp-Session-Id"]
        st, _hd, body = mcp({"jsonrpc": "2.0", "id": 10, "method": "tools/call",
                             "params": {"name": "sf_nope", "arguments": {}}},
                            admin=True, sid=sid)
        self.assertEqual(body["error"]["code"], -32602)
        st, _hd, body = mcp({"jsonrpc": "2.0", "id": 11, "method": "tools/call",
                             "params": {"name": "sf_stats", "arguments": {"bogus": 1}}},
                            admin=True, sid=sid)
        self.assertEqual(body["error"]["code"], -32602)
        self.assertIn("未知参数", body["error"]["message"])

    # ---------------------------------------------------------- ⑤ 协议边界
    def test_20_unknown_method(self):
        st, hd, _b = init(admin=True)
        sid = hd["Mcp-Session-Id"]
        st, _hd, body = mcp({"jsonrpc": "2.0", "id": 12, "method": "nope"}, admin=True, sid=sid)
        self.assertEqual(st, 200)
        self.assertEqual(body["error"]["code"], -32601)

    def test_21_bad_protocol_header(self):
        st, hd, _b = init(admin=True)
        sid = hd["Mcp-Session-Id"]
        st, _hd, body = mcp({"jsonrpc": "2.0", "id": 13, "method": "tools/list"},
                            admin=True, sid=sid,
                            extra={"MCP-Protocol-Version": "1999-01-01"})
        self.assertEqual(st, 400)
        self.assertEqual(body["error"]["code"], "VALIDATION")

    def test_22_get_not_allowed(self):
        req = urllib.request.Request(MCP_URL, headers={"X-SF-Token": ADMIN_TOKEN})
        try:
            urllib.request.urlopen(req, timeout=10)
            self.fail("GET /mcp 应返回 405")
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 405)
            self.assertIn("POST", e.headers.get("Allow", ""))

    def test_23_parse_error(self):
        req = urllib.request.Request(MCP_URL, data=b"{not json",
                                     headers={"Content-Type": "application/json",
                                              "X-SF-Token": ADMIN_TOKEN}, method="POST")
        try:
            urllib.request.urlopen(req, timeout=10)
            self.fail("非法 JSON 应返回 400")
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 400)
            self.assertEqual(json.loads(e.read())["error"]["code"], -32700)

    def test_24_prompts_available(self):
        st, hd, _b = init(admin=True)
        sid = hd["Mcp-Session-Id"]
        st, _hd, body = mcp({"jsonrpc": "2.0", "id": 14, "method": "prompts/list"},
                            admin=True, sid=sid)
        names = [p["name"] for p in body["result"]["prompts"]]
        self.assertIn("role:eval", names)
        st, _hd, body = mcp({"jsonrpc": "2.0", "id": 15, "method": "prompts/get",
                             "params": {"name": "role:eval",
                                        "arguments": {"project": "default"}}},
                            admin=True, sid=sid)
        self.assertTrue(body["result"]["messages"][0]["content"]["text"])

    def test_25_contract_exposes_mcp_http(self):
        """契约升级不漂移：/openapi.json 带 x-sf-mcp-http，与实现同一份定义。"""
        st, j, _ = api("GET", "/openapi.json", headers={})
        self.assertEqual(st, 200)
        spec = j["x-sf-mcp-http"]
        self.assertEqual(spec["path"], C.MCP_HTTP["path"])
        self.assertIn(C.MCP_HTTP["default_protocol_version"], spec["protocol_versions"])

    def test_26_remote_requires_token(self):
        """未开 --token 时，非本机来源的 /mcp 直接 401（防无意暴露到局域网）。"""
        import mcp_http as MH
        ctx = {"host": "127.0.0.1", "port": PORT,
               "resolve_credential": lambda: ("anon", None),
               "credential_required": False, "remote_ok": False,
               "origin_ok": True, "forward": {}, "allowed_tools": [],
               "stateless": True, "url": "http://10.0.0.9/mcp"}
        st, _hd, body = MH.handle(
            "POST", json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode(),
            {}, ctx)
        self.assertEqual(st, 401)
        self.assertEqual(json.loads(body)["error"]["code"], "UNAUTHORIZED")


if __name__ == "__main__":
    unittest.main(verbosity=2)
