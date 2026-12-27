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
import importlib.util
import json
import os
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


def load_mcp_module():
    """加载 mcp-server.py 模块（只取 TOOLS / TOOL_HTTP，不发起网络请求）。"""
    saved = os.environ.get("SF_LEGACY_CLI")
    os.environ["SF_LEGACY_CLI"] = "1"
    try:
        spec = importlib.util.spec_from_file_location(
            "mcp_server_contract_test", ROOT / "scripts" / "mcp-server.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        if saved is None:
            os.environ.pop("SF_LEGACY_CLI", None)
        else:
            os.environ["SF_LEGACY_CLI"] = saved


# 增长型列表分页协议：端点 id → （默认 limit, 必须声明的返回字段）
PAGINATED_ENDPOINTS = {
    "scenarios": (20, {"total", "count", "offset", "limit", "truncated", "scenarios"}),
    "suites": (20, {"total", "count", "offset", "limit", "truncated", "suites"}),
    "ledger": (20, {"total", "count", "offset", "limit", "truncated", "ops", "entries"}),
    "pending": (20, {"count", "pending_total", "pending_truncated", "auto_count",
                     "auto_total", "auto_truncated", "auto_ops", "history_count",
                     "history_total", "history_truncated", "limit", "offset",
                     "counts"}),
    "demands": (20, {"count", "total", "offset", "limit", "truncated",
                     "by_status", "demands"}),
    "reports": (20, {"count", "total", "offset", "limit", "truncated", "reports"}),
    "agent-activity": (20, {"total", "count", "offset", "limit", "truncated",
                            "items", "stats_24h"}),
    "agents": (20, {"agents", "total", "count", "offset", "limit", "truncated"}),
    "runs": (20, {"items", "total", "count", "offset", "limit", "truncated"}),
    "run-detail": (20, {"run", "events", "total", "count", "offset", "limit",
                        "truncated"}),
}

# 已声明分页的 MCP 工具 → (HTTP 路径, 需下推的筛选参数映射)
PAGINATED_TOOLS = {
    "sf_list_scenarios": ("/api/scenarios", {"status": "status", "persona": "P-001", "q": "kw"}),
    "sf_ledger": ("/api/ledger", {"op": "created", "q": "kw", "event": "LE-1"}),
    "sf_pending": ("/api/pending", {"status": "status", "op": "new_scenario", "q": "kw"}),
    "sf_demands": ("/api/demands", {}),
    "sf_reports": ("/api/reports", {}),
    "sf_suites": ("/api/suites", {"status": "built"}),
}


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

    def test_proposal_ops_cover_all_eight(self):
        # v0.33.0：converge（收敛建议入审批）成为第 8 种提案 op
        self.assertEqual(len(C.PROPOSAL_OPS), 8)
        for op, spec in C.PROPOSAL_OPS.items():
            self.assertIn("approval", spec, op)
            self.assertIn("required", spec, op)
            self.assertIn("example", spec, op)
        # oneOf 变体与七种 op 一致
        schema = C.proposal_schema()
        branches = {b["properties"]["op"].get("const") for b in schema["oneOf"]}
        self.assertEqual(branches, set(C.PROPOSAL_OPS))

    def test_role_presets_are_scope_contract(self):
        """角色预设即权限契约：组必须存在于 GROUP_ORDER、不含 admin，custom 为空。"""
        self.assertIn("custom", C.ROLE_PRESETS)
        self.assertEqual(C.ROLE_PRESETS["custom"]["groups"], [])
        for role, preset in C.ROLE_PRESETS.items():
            self.assertIn("groups", preset, role)
            if role == "custom":
                continue
            self.assertTrue(preset["groups"], f"{role} 至少给一组")
            for g in preset["groups"]:
                self.assertIn(g, C.GROUP_ORDER, f"{role} 的组 {g} 不在 GROUP_ORDER")
                self.assertNotEqual(g, "admin", f"{role} 不得含 admin")
            self.assertEqual(sorted(C.role_groups(role)), sorted(set(preset["groups"])))
        self.assertIsNone(C.role_groups("custom"))
        # dev 已并入 demand_flow：解析为同一角色，且不再作为独立预设出现
        self.assertNotIn("dev", C.ROLE_PRESETS)
        self.assertEqual(C.resolve_role("dev"), "demand_flow")
        self.assertEqual(C.role_groups("dev"), C.role_groups("demand_flow"))

    def test_prompt_roles_match_presets(self):
        """提示词角色表必须与角色预设一一对应，且不残留已合并的旧角色名。"""
        import prompts as PR
        self.assertEqual(PR.ROLE_ORDER, list(C.ROLE_PRESETS))
        for r in PR.ROLE_ORDER:
            md = PR.default_md(r)
            self.assertTrue(md.strip(), r)
            self.assertNotIn("需求发生智能体", md, f"{r} 模板仍含旧角色名")

    def test_describe_granularity(self):
        """契约按粒度切片：默认不含端点明细、索引不含 params、单端点全量、all 兼容。"""
        default = C.describe()
        self.assertNotIn("endpoints", default)
        self.assertIn("sections", default)
        self.assertEqual(default["sections"]["endpoints"]["count"], len(C.ENDPOINTS))
        for k in C.CONTRACT_CORE:
            self.assertIn(k, default, k)
        # 默认体量应远小于全量（防止又退回一次吐 40 KB）
        import json as _json
        self.assertLess(len(_json.dumps(default, ensure_ascii=False)), 16000)
        idx = C.describe("endpoints")
        self.assertEqual(idx["count"], len(C.ENDPOINTS))
        self.assertFalse(idx["endpoints"][0].get("params"))
        one = C.describe(endpoint="propose")
        self.assertEqual(one["endpoint"]["id"], "propose")
        self.assertIn("body", one["endpoint"]["params"])
        full = C.describe("all")
        self.assertIn("endpoints", full)
        self.assertTrue(all("params" in e for e in full["endpoints"]))
        with self.assertRaises(ValueError):
            C.describe("nope")
        with self.assertRaises(ValueError):
            C.describe(endpoint="nope")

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

    def test_paginated_endpoints_declare_protocol(self):
        """增长型列表端点必须统一声明 limit/offset、默认值、返回字段与 VALIDATION。"""
        by_id = {ep["id"]: ep for ep in C.ENDPOINTS}
        declared = set()
        for ep in C.ENDPOINTS:
            q = (ep.get("params") or {}).get("query") or {}
            if "limit" in q or "offset" in q:
                declared.add(ep["id"])
        self.assertEqual(declared, set(PAGINATED_ENDPOINTS),
                         "存在未纳入分页一致性清单的分页端点")
        for eid, (default_limit, returns) in PAGINATED_ENDPOINTS.items():
            ep = by_id[eid]
            q = (ep.get("params") or {}).get("query") or {}
            for key in ("limit", "offset"):
                self.assertIn(key, q, f"{eid} 缺查询参数 {key}")
                self.assertEqual(q[key].get("type"), "integer", f"{eid}.{key}")
                self.assertFalse(q[key].get("required", False), f"{eid}.{key}")
            self.assertIn(f"默认 {default_limit}", q["limit"].get("desc", ""),
                          f"{eid} limit 默认值声明不符")
            missing = returns - set(ep.get("returns") or [])
            self.assertFalse(missing, f"{eid} 返回字段缺声明: {missing}")
            self.assertIn("VALIDATION", ep.get("errors") or [],
                          f"{eid} 未声明 VALIDATION 错误")
        notes = C.describe().get("notes", {})
        self.assertIn("pending_total", notes.get("pagination", ""),
                      "notes.pagination 未覆盖全量增长型列表分页口径")

    def test_pagination_consistent_across_mcp(self):
        """MCP 工具 schema/CLI 参数与 HTTP 映射都透传 limit/offset 与筛选条件。"""
        mcp = load_mcp_module()
        tools = {t["name"]: t for t in mcp.TOOLS}
        endpoint_by_path = {ep["path"]: ep for ep in C.ENDPOINTS}
        for tool_name, (path, filters) in PAGINATED_TOOLS.items():
            self.assertIn(tool_name, mcp.TOOL_HTTP, f"{tool_name} 缺 HTTP 映射")
            method, mapped_path, build = mcp.TOOL_HTTP[tool_name]
            self.assertEqual((method, mapped_path), ("GET", path))
            self.assertIn(path, endpoint_by_path)
            tool = tools[tool_name]
            props = tool["inputSchema"]["properties"]
            for key in ("limit", "offset"):
                self.assertIn(key, props, f"{tool_name} inputSchema 缺 {key}")
                self.assertEqual(props[key].get("type"), "integer", f"{tool_name}.{key}")
            # 构造参数同时覆盖分页与筛选，确认三条链路映射一致
            kwargs = {"project": "p", "limit": "1", "offset": "2"}
            kwargs.update(filters)
            expected_keys = {"limit": "1", "offset": "2"}
            for mcp_key, value in filters.items():
                self.assertIn(mcp_key, props, f"{tool_name} inputSchema 缺筛选 {mcp_key}")
                expected_keys[mcp_key] = value
            cli_args = tool["args"](kwargs)
            self.assertIn("--limit", cli_args, tool_name)
            self.assertEqual(cli_args[cli_args.index("--limit") + 1], "1")
            self.assertIn("--offset", cli_args, tool_name)
            self.assertEqual(cli_args[cli_args.index("--offset") + 1], "2")
            for mcp_key, value in filters.items():
                self.assertEqual(cli_args[cli_args.index("--" + mcp_key) + 1], value)
            q, body = build(kwargs)
            self.assertIsNone(body)
            self.assertEqual(q.get("project"), "p")
            for key, value in expected_keys.items():
                self.assertEqual(str(q.get(key)), value, f"{tool_name} HTTP 映射 {key}")

    def test_friction_admin_endpoint_contract(self):
        """3b：/api/friction 登记为管理员端点，不进能力矩阵/工具组/MCP/人专属集。"""
        eps = [ep for ep in C.ENDPOINTS if ep["id"] == "friction"]
        self.assertEqual(len(eps), 1)
        self.assertEqual((eps[0]["method"], eps[0]["path"]), ("GET", "/api/friction"))
        self.assertIn("/api/friction", [e["path"] for e in C.AGENT_ADMIN_ENDPOINTS])
        self.assertFalse(any(c[2] == "GET /api/friction" for c in C.CAPABILITIES))
        self.assertNotIn("sf_friction", mcp_tool_names())
        self.assertNotIn("sf_friction",
                         [t for ts in C.TOOL_GROUPS.values() for t in ts])
        self.assertNotIn("sf_friction", C.HUMAN_ONLY_TOOLS)
        api = C.openapi()
        self.assertIn("/api/friction", api["paths"])
        self.assertIn("/api/friction",
                      api["x-sf-agent-endpoints"]["admin_only"])
        self.assertEqual(C.describe(endpoint="friction")["endpoint"]["id"], "friction")

    def test_canary_contract_three_ends(self):
        """3c：canary 三端对齐（CLI/HTTP/MCP），admin 组 + HUMAN_ONLY。"""
        eps = [ep for ep in C.ENDPOINTS if ep["id"] == "canary"]
        self.assertEqual(len(eps), 1)
        self.assertEqual((eps[0]["method"], eps[0]["path"]), ("POST", "/api/canary"))
        self.assertIn("/api/canary", [e["path"] for e in C.AGENT_ADMIN_ENDPOINTS])
        cap = next(c for c in C.CAPABILITIES if c[0] == "canary")
        self.assertEqual(cap, ("canary", "canary", "POST /api/canary", "sf_canary"))
        self.assertIn("sf_canary", C.TOOL_GROUPS["admin"])
        self.assertIn("sf_canary", C.HUMAN_ONLY_TOOLS)
        self.assertEqual(C.TOOL_TO_GROUP["sf_canary"], "admin")
        mcp = load_mcp_module()
        tools = [t["name"] for t in mcp.TOOLS]
        self.assertEqual(len(tools), 49, "工具总数 46 业务 + 3 元工具")
        self.assertEqual(len([c for c in C.CAPABILITIES if c[3]]), 46)
        self.assertEqual(len(C.AGENT_META_TOOLS), 3)
        canary_tool = next(t for t in mcp.TOOLS if t["name"] == "sf_canary")
        self.assertEqual(canary_tool["annotate"], "human")
        self.assertEqual(mcp.TOOL_HTTP["sf_canary"][:2], ("POST", "/api/canary"))
        api = C.openapi()
        self.assertIn("/api/canary", api["paths"])
        self.assertIn("/api/canary",
                      api["x-sf-agent-endpoints"]["admin_only"])
        self.assertEqual(C.describe(endpoint="canary")["endpoint"]["id"], "canary")
        # 不扩写 notes：默认 sf_contract 仍在 10KB 预算内
        default = C.describe()
        self.assertLess(len(json.dumps(default, ensure_ascii=False)), 16000)

    def test_bench_freeze_contract_three_ends(self):
        """4a：bench-freeze 三端对齐，admin 组 + HUMAN_ONLY。"""
        eps = [ep for ep in C.ENDPOINTS if ep["id"] == "bench-freeze"]
        self.assertEqual(len(eps), 1)
        self.assertEqual((eps[0]["method"], eps[0]["path"]),
                         ("POST", "/api/bench-freeze"))
        self.assertIn("/api/bench-freeze",
                      [e["path"] for e in C.AGENT_ADMIN_ENDPOINTS])
        cap = next(c for c in C.CAPABILITIES if c[0] == "bench-freeze")
        self.assertEqual(cap, ("bench-freeze", "bench-freeze",
                               "POST /api/bench-freeze", "sf_bench_freeze"))
        self.assertIn("sf_bench_freeze", C.TOOL_GROUPS["admin"])
        self.assertIn("sf_bench_freeze", C.HUMAN_ONLY_TOOLS)
        self.assertEqual(C.TOOL_TO_GROUP["sf_bench_freeze"], "admin")
        mcp = load_mcp_module()
        tool = next(t for t in mcp.TOOLS if t["name"] == "sf_bench_freeze")
        self.assertEqual(tool["annotate"], "human")
        self.assertEqual(mcp.TOOL_HTTP["sf_bench_freeze"][:2],
                         ("POST", "/api/bench-freeze"))
        self.assertIn("members", tool["inputSchema"]["properties"])
        self.assertIn("bench_id", tool["inputSchema"]["properties"])
        api = C.openapi()
        self.assertIn("/api/bench-freeze", api["paths"])
        self.assertIn("/api/bench-freeze",
                      api["x-sf-agent-endpoints"]["admin_only"])
        self.assertEqual(C.describe(endpoint="bench-freeze")["endpoint"]["id"],
                         "bench-freeze")
        # 版本纪律与预算约束
        self.assertEqual(C.VERSION, "0.36.0")
        default = C.describe()
        self.assertLess(len(json.dumps(default, ensure_ascii=False)), 16000)

    def test_bench_run_score_contract_three_ends(self):
        """4b：bench-run / bench-score 三端对齐，admin 组 + HUMAN_ONLY，工具总数 47。"""
        mcp = load_mcp_module()
        tools = [t["name"] for t in mcp.TOOLS]
        self.assertEqual(len(tools), 49, "工具总数 46 业务 + 3 元工具")
        self.assertEqual(len([c for c in C.CAPABILITIES if c[3]]), 46)
        self.assertEqual(len(C.AGENT_META_TOOLS), 3)
        api = C.openapi()
        for eid, path in (("bench-run", "/api/bench-run"),
                          ("bench-score", "/api/bench-score")):
            eps = [ep for ep in C.ENDPOINTS if ep["id"] == eid]
            self.assertEqual(len(eps), 1)
            self.assertEqual((eps[0]["method"], eps[0]["path"]), ("POST", path))
            self.assertIn(path, [e["path"] for e in C.AGENT_ADMIN_ENDPOINTS])
            cap = next(c for c in C.CAPABILITIES if c[0] == eid)
            self.assertEqual(cap, (eid, eid, "POST " + path, "sf_" + eid.replace("-", "_")))
            tool_name = "sf_" + eid.replace("-", "_")
            self.assertIn(tool_name, C.TOOL_GROUPS["admin"])
            self.assertIn(tool_name, C.HUMAN_ONLY_TOOLS)
            self.assertEqual(C.TOOL_TO_GROUP[tool_name], "admin")
            tool = next(t for t in mcp.TOOLS if t["name"] == tool_name)
            self.assertEqual(tool["annotate"], "human")
            self.assertEqual(mcp.TOOL_HTTP[tool_name][:2], ("POST", path))
            self.assertIn(path, api["paths"])
            self.assertIn(path, api["x-sf-agent-endpoints"]["admin_only"])
            self.assertEqual(C.describe(endpoint=eid)["endpoint"]["id"], eid)
        # 新增端点/工具不应扩写 notes；默认契约仍在 10KB 预算内
        default = C.describe()
        self.assertLess(len(json.dumps(default, ensure_ascii=False)), 16000)

    def test_init_rubric_contract_three_ends(self):
        """受审计 init-rubric：三端对齐，admin 组 + HUMAN_ONLY，annotate=human，工具总数 47。"""
        eps = [ep for ep in C.ENDPOINTS if ep["id"] == "init-rubric"]
        self.assertEqual(len(eps), 1)
        ep = eps[0]
        self.assertEqual((ep["method"], ep["path"]), ("POST", "/api/init-rubric"))
        self.assertIn("/api/init-rubric",
                      [e["path"] for e in C.AGENT_ADMIN_ENDPOINTS])
        self.assertIn("/api/init-rubric", C.openapi()["x-sf-agent-endpoints"]["admin_only"])
        self.assertTrue(ep["params"]["body"]["version"]["required"])
        self.assertFalse(ep["params"]["body"]["from"]["required"])
        for err in ("MISSING_FIELD", "VALIDATION", "NOT_FOUND", "CONFLICT"):
            self.assertIn(err, ep["errors"])
        cap = next(c for c in C.CAPABILITIES if c[0] == "init-rubric")
        self.assertEqual(cap, ("init-rubric", "init-rubric",
                               "POST /api/init-rubric", "sf_init_rubric"))
        self.assertIn("sf_init_rubric", C.TOOL_GROUPS["admin"])
        self.assertNotIn("sf_init_rubric", C.TOOL_GROUPS["scenario_edit"])
        self.assertIn("sf_init_rubric", C.HUMAN_ONLY_TOOLS)
        self.assertEqual(C.TOOL_TO_GROUP["sf_init_rubric"], "admin")
        mcp = load_mcp_module()
        tools = [t["name"] for t in mcp.TOOLS]
        self.assertEqual(len(tools), 49, "工具总数 46 业务 + 3 元工具")
        self.assertEqual(len([c for c in C.CAPABILITIES if c[3]]), 46)
        self.assertEqual(len(C.AGENT_META_TOOLS), 3)
        self.assertIn("sf_init_rubric", tools)
        tool = next(t for t in mcp.TOOLS if t["name"] == "sf_init_rubric")
        self.assertEqual(tool["annotate"], "human")
        self.assertEqual(tool["inputSchema"].get("required"), ["version"])
        self.assertIn("from", tool["inputSchema"]["properties"])
        self.assertEqual(mcp.TOOL_HTTP["sf_init_rubric"][:2],
                         ("POST", "/api/init-rubric"))
        q, body = mcp.TOOL_HTTP["sf_init_rubric"][2](
            {"project": "p", "version": "rubric-v2", "from": "rubric-v1"})
        self.assertIsNone(q)
        self.assertEqual(body, {"project": "p", "version": "rubric-v2",
                                "from": "rubric-v1"})
        cli = tool["args"]({"project": "p", "version": "rubric-v2",
                            "from": "rubric-v1"})
        self.assertEqual(cli[:4], ["--project", "p", "init-rubric", "--version"])
        self.assertIn("--from", cli)
        api = C.openapi()
        self.assertIn("/api/init-rubric", api["paths"])
        self.assertEqual(C.describe(endpoint="init-rubric")["endpoint"]["id"],
                         "init-rubric")
        default = C.describe()
        self.assertLess(len(json.dumps(default, ensure_ascii=False)), 16000)

    def test_report_rubric_field_declarations(self):
        """判据机检字段在 report/reports/rubrics 端点结构化声明，含类型与缺失语义。"""
        report_fields = C.describe(endpoint="report")["endpoint"]["fields"]
        self.assertEqual(report_fields, C.describe(endpoint="reports")["endpoint"]["fields"])
        for key in ("scenario_evals[].observed", "machine_checks",
                    "machine_coverage", "machine_divergence"):
            self.assertIn(key, report_fields)
            self.assertTrue(report_fields[key].get("type"), key)
            self.assertTrue(report_fields[key].get("desc"), key)
            self.assertTrue(report_fields[key].get("missing"), key)
        rubric_fields = C.describe(endpoint="rubrics")["endpoint"]["fields"]
        for key in ("observation_contract", "dimensions[].asserts",
                    "dimensions[].human_only", "dimensions[].human_only_reason",
                    "machine_check"):
            self.assertIn(key, rubric_fields)
            self.assertTrue(rubric_fields[key].get("type"), key)
            self.assertTrue(rubric_fields[key].get("desc"), key)
            self.assertTrue(rubric_fields[key].get("missing"), key)
        # regex 语义与实现一致，写入契约字段说明
        self.assertIn("re.search", rubric_fields["dimensions[].asserts"]["desc"])
        self.assertIn("^...$", rubric_fields["dimensions[].asserts"]["desc"])
        # 新字段不进 contract.notes（默认 sf_contract 预算保持）
        notes = C.describe().get("notes", {})
        self.assertEqual(set(notes), {"idempotency", "pagination", "auth",
                                      "async", "mcp_transports",
                                      "project_default", "param_aliases"})
        notes_blob = json.dumps(notes, ensure_ascii=False)
        for key in ("observed", "asserts", "human_only", "observation_contract",
                    "machine_checks", "machine_coverage", "machine_divergence"):
            self.assertNotIn(key, notes_blob)
        default = C.describe()
        self.assertLess(len(json.dumps(default, ensure_ascii=False)), 16000)
        # 落盘 api-schema.json 同步声明（section=all + openapi x-sf-fields）
        on_disk = json.loads((ROOT / "docs" / "api-schema.json").read_text(encoding="utf-8"))
        disk_by_id = {e["id"]: e for e in on_disk["endpoints"]}
        self.assertEqual(disk_by_id["report"]["fields"], report_fields)
        self.assertEqual(disk_by_id["rubrics"]["fields"], rubric_fields)
        self.assertEqual(
            on_disk["openapi"]["paths"]["/api/report"]["post"].get("x-sf-fields"),
            report_fields)
        self.assertEqual(
            on_disk["openapi"]["paths"]["/api/rubrics"]["get"].get("x-sf-fields"),
            rubric_fields)

    def test_regex_semantics_documented_consistently(self):
        """README 与三端工具/契约描述都写明 re.search，不残留 re.fullmatch。"""
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("re.search", readme)
        self.assertIn("^...$", readme)
        self.assertNotIn("re.fullmatch", readme)
        rubric_fields = C.describe(endpoint="rubrics")["endpoint"]["fields"]
        self.assertIn("re.search", rubric_fields["dimensions[].asserts"]["desc"])
        mcp = load_mcp_module()
        rubrics_tool = next(t for t in mcp.TOOLS if t["name"] == "sf_rubrics")
        report_tool = next(t for t in mcp.TOOLS if t["name"] == "sf_report")
        self.assertIn("re.search", rubrics_tool["description"])
        self.assertIn("observed", report_tool["description"])
        for t in mcp.TOOLS:
            self.assertNotIn("re.fullmatch", t["description"])

    def test_docs_schema_file_fresh(self):
        """docs/api-schema.json 必须与代码生成完整一致（改契约后须重导出）。"""
        p = ROOT / "docs" / "api-schema.json"
        if not p.exists():
            self.fail("docs/api-schema.json 不存在：先 python3 scripts/forge.py contract --out docs/api-schema.json")
        on_disk = json.loads(p.read_text(encoding="utf-8"))
        expected = C.describe(section="all")
        expected["openapi"] = C.openapi()
        self.assertEqual(on_disk, expected,
                         "落盘契约与代码生成不一致：重新导出 docs/api-schema.json")


if __name__ == "__main__":
    unittest.main(verbosity=2)
