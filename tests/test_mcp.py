#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_mcp.py — mcp-server.py 协议层测试。

通过 stdio 与 MCP 服务进程对话，覆盖握手 / 工具列举 / 工具调用 /
必填校验 / 参数白名单。标准库 unittest。
"""

import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MCP = [sys.executable, str(ROOT / "scripts" / "mcp-server.py")]
TEST_PROJECT = "unittest-mcp"


class MCPClient:
    """极简 MCP stdio 客户端（测试用）。"""

    def __init__(self):
        self.proc = subprocess.Popen(MCP, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, text=True)
        self._id = 0

    def rpc(self, method, params=None, want_reply=True):
        req = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            req["params"] = params
        if want_reply:
            self._id += 1
            req["id"] = self._id
        self.proc.stdin.write(json.dumps(req) + "\n")
        self.proc.stdin.flush()
        if not want_reply:
            return None
        line = self.proc.stdout.readline().strip()
        return json.loads(line) if line else None

    def call(self, name, args=None):
        return self.rpc("tools/call", {"name": name, "arguments": args or {}})

    def payload(self, resp):
        """取 tools/call 响应里的 JSON 内容。"""
        try:
            return json.loads(resp["result"]["content"][0]["text"])
        except (KeyError, IndexError, json.JSONDecodeError):
            return None

    def close(self):
        self.proc.terminate()
        self.proc.wait(timeout=5)


class TestMCPProtocol(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        subprocess.run([sys.executable, str(ROOT / "scripts" / "forge.py"),
                        "delete-project", "--name", TEST_PROJECT, "--confirm", TEST_PROJECT],
                       capture_output=True, text=True)
        subprocess.run([sys.executable, str(ROOT / "scripts" / "forge.py"),
                        "new-project", "--name", TEST_PROJECT], capture_output=True, text=True)
        subprocess.run([sys.executable, str(ROOT / "scripts" / "forge.py"),
                        "--project", TEST_PROJECT, "add-persona",
                        "--name", "MCP画像", "--anchor", "协议测试"], capture_output=True, text=True)
        subprocess.run([sys.executable, str(ROOT / "scripts" / "forge.py"),
                        "--project", TEST_PROJECT, "set-grid", "--tasks", "T1:核心:5"],
                       capture_output=True, text=True)
        cls.client = MCPClient()
        cls.client.rpc("initialize", {"protocolVersion": "2024-11-05"})
        cls.client.rpc("notifications/initialized", want_reply=False)

    @classmethod
    def tearDownClass(cls):
        cls.client.close()
        subprocess.run([sys.executable, str(ROOT / "scripts" / "forge.py"),
                        "delete-project", "--name", TEST_PROJECT, "--confirm", TEST_PROJECT],
                       capture_output=True, text=True)

    def test_initialize_handshake(self):
        c = MCPClient()
        r = c.rpc("initialize", {"protocolVersion": "2024-11-05"})
        self.assertEqual(r["result"]["serverInfo"]["name"], "scenario-forge")
        self.assertIn("tools", r["result"]["capabilities"])
        c.close()

    def test_ping(self):
        r = self.client.rpc("ping")
        self.assertEqual(r["result"], {})

    def test_tools_list_schema_and_annotations(self):
        r = self.client.rpc("tools/list")
        tools = r["result"]["tools"]
        names = {t["name"] for t in tools}
        # 全部工具在列
        expected = {"sf_projects", "sf_new_project", "sf_stats", "sf_check",
                    "sf_list_scenarios", "sf_propose", "sf_pending", "sf_approve",
                    "sf_reject", "sf_build_suite", "sf_derive", "sf_demands",
                    "sf_demand_status", "sf_report", "sf_close_suite",
                    "sf_add_persona", "sf_set_grid", "sf_init_rubric",
                    "sf_delete_project"}
        self.assertTrue(expected <= names, f"缺工具: {expected - names}")
        for t in tools:
            self.assertIn("inputSchema", t)
            self.assertIn("description", t)
            self.assertIn("readOnlyHint", t["annotations"])  # 注解齐全

    def test_readonly_tools_call(self):
        d = self.client.payload(self.client.call("sf_projects"))
        self.assertIn(TEST_PROJECT, d["result"]["projects"])
        d = self.client.payload(self.client.call("sf_stats", {"project": TEST_PROJECT}))
        self.assertEqual(d["result"]["project"], TEST_PROJECT)
        d = self.client.payload(self.client.call("sf_check", {"project": TEST_PROJECT}))
        self.assertTrue(d["ok"])

    def test_write_tools_full_chain(self):
        # 加画像 → 提场景 → 批准 → list 可见
        d = self.client.payload(self.client.call("sf_add_persona", {
            "project": TEST_PROJECT, "name": "MCP画像B", "anchor": "协议B"}))
        self.assertTrue(d["ok"])
        d = self.client.payload(self.client.call("sf_propose", {"project": TEST_PROJECT, "payload": {
            "op": "new_scenario", "proposed_by": "mcp-test",
            "scenario": {"id": "SC-701", "persona_anchor": "P-001", "task": "MCP 工具链场景",
                         "expected_outcome": "x", "failure_modes": ["y"],
                         "acceptance_ref": "rubric-v1#D1", "status": "active",
                         "task_axis": "T1"}}}))
        pr = d["result"]["pr_id"]
        d = self.client.payload(self.client.call("sf_approve", {"project": TEST_PROJECT, "pr_id": pr}))
        self.assertEqual(d["result"]["status"], "approved")
        d = self.client.payload(self.client.call("sf_list_scenarios", {"project": TEST_PROJECT}))
        ids = [s["id"] for s in d["result"]["scenarios"]]
        self.assertIn("SC-701", ids)

    def test_required_param_validation(self):
        r = self.client.call("sf_approve", {})                       # 缺 pr_id
        self.assertIn("error", r)
        self.assertIn("pr_id", r["error"]["message"])
        r = self.client.call("sf_propose", {})                       # 缺 payload
        self.assertIn("error", r)

    def test_unknown_param_whitelist(self):
        r = self.client.call("sf_stats", {"project": TEST_PROJECT, "evil": "rm -rf"})
        self.assertIn("error", r)
        self.assertIn("未知参数", r["error"]["message"])

    def test_unknown_tool_rejected(self):
        r = self.client.call("sf_nope")
        self.assertIn("error", r)

    def test_unknown_method_error(self):
        r = self.client.rpc("resources/list")
        self.assertIn("error", r)

    def test_malformed_json_gets_parse_error(self):
        self.client.proc.stdin.write("not-json\n")
        self.client.proc.stdin.flush()
        line = self.client.proc.stdout.readline().strip()
        r = json.loads(line)
        self.assertEqual(r["error"]["code"], -32700)


if __name__ == "__main__":
    unittest.main(verbosity=2)