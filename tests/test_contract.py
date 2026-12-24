#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_contract.py — 契约与实现一致性测试（防漂移）。

契约单点在 scripts/contract.py。本套件验证：
  1. 契约端点与 server.py 实际路由一一对应（不漏不多）；
  2. 契约能力矩阵与 mcp-server.py 实际工具名一一对应；
  3. docs/api-schema.json 落盘文件与代码生成结果一致（改契约须重新导出）；
  4. 错误码 → HTTP 状态映射完备；op 变体覆盖全部七种。
"""

import ast
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import contract as C  # noqa: E402


def server_routes():
    """静态提取 server.py 里出现的全部 API 路径与方法。"""
    src = (ROOT / "scripts" / "server.py").read_text(encoding="utf-8")
    routes = set()
    for m in re.finditer(r'(?:path|u\.path)\s*==\s*"(/[^"]*)"', src):
        routes.add(m.group(1))
    return routes


def startswith_routes():
    src = (ROOT / "scripts" / "server.py").read_text(encoding="utf-8")
    return set(re.findall(r'startswith\("(/[^"]*)', src))


def mcp_tool_names():
    """静态提取 mcp-server.py TOOLS 里声明的工具名。"""
    src = (ROOT / "scripts" / "mcp-server.py").read_text(encoding="utf-8")
    return set(re.findall(r'"name":\s*"(sf_[a-z_]+)"', src))


class TestContractConsistency(unittest.TestCase):

    def test_every_endpoint_route_exists_in_server(self):
        """契约里的每个 API 路径都能在 server.py 找到对应处理。"""
        routes = server_routes()
        missing = [ep["path"] for ep in C.ENDPOINTS if ep["path"] not in routes]
        self.assertFalse(missing, f"契约端点在 server.py 缺实现: {missing}")

    def test_server_api_routes_are_in_contract(self):
        """server.py 的 API 路径都在契约里（页面路径除外），契约路径也都有实现。"""
        all_routes = server_routes()
        api_routes = {r for r in all_routes if r.startswith("/api/")}
        contract_paths = {ep["path"] for ep in C.ENDPOINTS}
        extra = api_routes - contract_paths
        self.assertFalse(extra, f"server 路由未入契约: {extra}")
        missing = contract_paths - all_routes
        self.assertFalse(missing, f"契约路径 server 未实现: {missing}")

    def test_capability_matrix_matches_mcp_tools(self):
        """能力矩阵声明的能力与 MCP 工具一一对应（元工具另行对账）。"""
        tools = mcp_tool_names()
        for _cap, _cli, _http, mcp in C.CAPABILITIES:
            self.assertIn(mcp, tools, f"契约声明 MCP 工具 {mcp}，但 mcp-server.py 未实现")
        declared = {c[3] for c in C.CAPABILITIES} | C.AGENT_META_TOOLS
        ghost = tools - declared
        self.assertFalse(ghost, f"mcp-server.py 有工具未入能力矩阵/元工具表: {ghost}")
        # 元工具不在能力矩阵（不进能力组），但必须已实现且确属 mcp-server 声明集
        self.assertTrue(C.AGENT_META_TOOLS <= tools,
                        f"元工具未实现: {C.AGENT_META_TOOLS - tools}")
        self.assertFalse(C.AGENT_META_TOOLS & {c[3] for c in C.CAPABILITIES},
                         "元工具不应进入能力矩阵")

    def test_capabilities_have_no_gaps(self):
        d = C.capabilities()
        self.assertTrue(d["aligned"], f"三端能力矩阵存在差集: {d['diff']}")

    def test_error_codes_have_http_and_desc(self):
        for code, spec in C.ERROR_CODES.items():
            self.assertIn("http", spec, code)
            self.assertIn("desc", spec, code)
        self.assertEqual(C.ERROR_CODES["MISSING_FIELD"]["http"], 400)
        self.assertEqual(C.ERROR_CODES["NOT_FOUND"]["http"], 404)
        self.assertEqual(C.ERROR_CODES["CONFLICT"]["http"], 409)

    def test_proposal_ops_cover_all_seven(self):
        self.assertEqual(len(C.PROPOSAL_OPS), 7)
        for op, spec in C.PROPOSAL_OPS.items():
            self.assertIn("approval", spec, op)
            self.assertIn("required", spec, op)
            self.assertIn("example", spec, op)
        # oneOf 变体与七种 op 一致
        schema = C.proposal_schema()
        branches = {b["properties"]["op"].get("const") for b in schema["oneOf"]}
        self.assertEqual(branches, set(C.PROPOSAL_OPS))

    def test_state_machines_complete(self):
        for name in ("scenario", "demand", "suite", "proposal"):
            self.assertIn(name, C.STATE_MACHINES)
            sm = C.STATE_MACHINES[name]
            self.assertIn("initial", sm)
            self.assertIn("terminal", sm)
            self.assertTrue(sm["transitions"])

    def test_openapi_covers_all_endpoints(self):
        api = C.openapi()
        paths = set(api["paths"])
        for ep in C.ENDPOINTS:
            self.assertIn(ep["path"], paths, f"openapi 缺 {ep['path']}")
        self.assertEqual(api["info"]["version"], C.VERSION)

    def test_docs_schema_file_fresh(self):
        """docs/api-schema.json 必须与代码生成一致（改契约后须 forge.py contract --out 重导出）。"""
        p = ROOT / "docs" / "api-schema.json"
        if not p.exists():
            self.fail("docs/api-schema.json 不存在：先 python3 scripts/forge.py contract --out docs/api-schema.json")
        on_disk = json.loads(p.read_text(encoding="utf-8"))
        expected = C.describe()
        expected["openapi"] = C.openapi()
        self.assertEqual(on_disk.get("version"), C.VERSION,
                         "落盘契约版本过期：重新导出 docs/api-schema.json")
        self.assertEqual(on_disk.get("contract_version"), C.CONTRACT_VERSION)
        self.assertEqual(
            sorted(e["id"] for e in on_disk["endpoints"]),
            sorted(e["id"] for e in expected["endpoints"]),
            "落盘契约端点与代码不一致：重新导出 docs/api-schema.json")
        self.assertEqual(len(on_disk["endpoints"]), len(C.ENDPOINTS))


if __name__ == "__main__":
    unittest.main(verbosity=2)
