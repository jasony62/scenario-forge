#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_server.py — server.py API 转接层测试。

起真实 server 子进程（随机端口），覆盖全部 GET/POST 端点、
错误分支与控制台页面下发。标准库 unittest，无需第三方。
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
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _env  # noqa: E402  数据根隔离

DATA_ROOT = _env.isolate("server")
PORT = 18765
BASE = f"http://127.0.0.1:{PORT}"
TEST_PROJECT = "unittest-srv"


def get(path):
    try:
        with urllib.request.urlopen(BASE + path, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def post(path, obj):
    req = urllib.request.Request(BASE + path, data=json.dumps(obj).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def forge(*args):
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "forge.py")] + list(args),
                       capture_output=True, text=True, timeout=30)
    return r.returncode, r.stdout.strip(), r.stderr.strip()


class TestServerAPI(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        # 准备一个有数据的测试项目
        forge("delete-project", "--name", TEST_PROJECT, "--confirm", TEST_PROJECT)
        forge("new-project", "--name", TEST_PROJECT)
        forge("--project", TEST_PROJECT, "add-persona", "--name", "服务画像", "--anchor", "API测试")
        forge("--project", TEST_PROJECT, "set-grid", "--tasks", "T1:核心:5")
        forge("--project", TEST_PROJECT, "init-rubric", "--version", "rubric-v1")
        forge("--project", TEST_PROJECT, "propose", "--json", json.dumps({
            "op": "new_scenario", "proposed_by": "unittest",
            "scenario": {"id": "SC-601", "persona_anchor": "P-001", "task": "API 项目场景",
                         "expected_outcome": "x", "failure_modes": ["y"],
                         "acceptance_ref": "rubric-v1#D1", "status": "active",
                         "task_axis": "T1"}}, ensure_ascii=False))
        # 启动 server
        cls.proc = subprocess.Popen(
            [sys.executable, str(ROOT / "scripts" / "server.py"),
             "--port", str(PORT), "--no-open"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(30):
            try:
                urllib.request.urlopen(BASE + "/api/stats?project=" + TEST_PROJECT, timeout=1)
                break
            except Exception:
                time.sleep(0.2)

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
            cls.proc.wait(timeout=5)
        forge("delete-project", "--name", TEST_PROJECT, "--confirm", TEST_PROJECT)

    # ---- 页面与静态
    # 注意：方法名前缀保证执行顺序（字母序），状态依赖链：approve → build/derive → report
    def test_10_console_page_served(self):
        with urllib.request.urlopen(BASE + "/", timeout=5) as r:
            html = r.read().decode()
        self.assertIn("Scenario Forge 控制台", html)
        self.assertIn("modal-mask", html)          # 模态框结构在
        self.assertIn("setup-wizard", html)        # 向导在
        self.assertNotIn("prompt(", html)          # 无系统弹窗
        self.assertIn("/js/main.js", html)          # ES 模块入口

    def test_10b_console_static_assets_served(self):
        for path, ctype in (
            ("/styles/tokens.css", "text/css"),
            ("/styles/components.css", "text/css"),
            ("/js/main.js", "text/javascript"),
            ("/js/views/overview.js", "text/javascript"),
        ):
            with urllib.request.urlopen(BASE + path, timeout=5) as r:
                self.assertEqual(r.status, 200)
                self.assertIn(ctype, r.headers.get("Content-Type", ""))
                self.assertGreater(len(r.read()), 0)
        # 目录穿越与未知静态路径拒绝
        for path in ("/js/../scripts/server.py", "/styles/../console.html", "/js/nope.js"):
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(BASE + path, timeout=5)
            self.assertIn(cm.exception.code, (400, 404))

    # ---- 只读端点
    def test_11_stats_with_project(self):
        s, d = get(f"/api/stats?project={TEST_PROJECT}")
        self.assertEqual(s, 200)
        self.assertEqual(d["project"], TEST_PROJECT)
        self.assertIn("health", d)

    def test_12_projects_endpoint(self):
        s, d = get("/api/projects")
        self.assertEqual(s, 200)
        self.assertIn(TEST_PROJECT, d["projects"])

    def test_13_grid_and_personas(self):
        s, g = get(f"/api/grid?project={TEST_PROJECT}")
        self.assertEqual(s, 200)
        self.assertIn("服务画像", g["persona_axis"])   # 包含式断言（其他测试可能加画像）
        s, p = get(f"/api/personas?project={TEST_PROJECT}")
        self.assertEqual(s, 200)
        first = next(x for x in p["personas"] if x["name"] == "服务画像")
        self.assertEqual(first["id"], "P-001")
        self.assertIn("anchor", first)   # 带画像定义

    def test_14_scenarios_and_pending_and_demands(self):
        s, d = get(f"/api/scenarios?project={TEST_PROJECT}")
        self.assertEqual(s, 200)
        s, d = get(f"/api/pending?project={TEST_PROJECT}")
        self.assertEqual(s, 200)
        s, d = get(f"/api/demands?project={TEST_PROJECT}")
        self.assertEqual(s, 200)
        self.assertIn("demands", d)

    def test_scenaro_detail_endpoint(self):
        s, d = get(f"/api/scenario-detail?scenario=SC-601&project={TEST_PROJECT}")
        self.assertEqual(s, 200)
        self.assertEqual(d["scenario"]["id"], "SC-601")
        self.assertIn("rubric", d)      # rubric 维度带回
        self.assertIn("history", d)     # 台账历史带回
        self.assertIn("suites", d)
        # 不存在的场景 404
        s, d = get(f"/api/scenario-detail?scenario=SC-999&project={TEST_PROJECT}")
        self.assertEqual(s, 404)

    def test_ledger_endpoint(self):
        s, d = get(f"/api/ledger?project={TEST_PROJECT}")
        self.assertEqual(s, 200)
        self.assertGreater(d["count"], 0)
        self.assertLessEqual(len(d["entries"]), 200)

    def test_unknown_api_404(self):
        s, d = get("/api/nope")
        self.assertEqual(s, 404)
        self.assertEqual(d["error"]["code"], "NOT_FOUND")

    # ---- P0：健康/契约/自省与错误码（接入友好性整改）
    def test_15_health(self):
        with urllib.request.urlopen(BASE + "/health", timeout=5) as r:
            d = json.loads(r.read())
        self.assertEqual(d["status"], "ok")

        self.assertIn("default_project", d)
        # project_count 只计含 grid.json 的真实项目，排除 _ / . 前缀内部目录
        import shutil
        before = d["project_count"]
        internal = DATA_ROOT / "_events"
        internal.mkdir(parents=True, exist_ok=True)
        internal_grid = internal / "grid.json"
        added_internal_grid = not internal_grid.exists()
        if added_internal_grid:
            internal_grid.write_text("{}", encoding="utf-8")
        benches = DATA_ROOT / "_benches"
        benches.mkdir(parents=True, exist_ok=True)
        (benches / "grid.json").write_text("{}", encoding="utf-8")
        junk = DATA_ROOT / "unittest-no-grid"
        junk.mkdir(parents=True, exist_ok=True)
        try:
            with urllib.request.urlopen(BASE + "/health", timeout=5) as r:
                d2 = json.loads(r.read())
            self.assertEqual(d2["project_count"], before)
        finally:
            if added_internal_grid:
                internal_grid.unlink(missing_ok=True)
            for p in (benches, junk):
                shutil.rmtree(p, ignore_errors=True)

    def test_16_openapi(self):
        s, d = get("/openapi.json")
        self.assertEqual(s, 200)
        self.assertEqual(d["openapi"], "3.1.0")
        # 差集端点必须在契约里
        for p in ("/api/demand-status", "/api/check", "/api/close-suite", "/health"):
            self.assertIn(p, d["paths"], f"缺少 {p}")
        self.assertIn("x-sf-enums", d)
        self.assertIn("x-sf-state-machines", d)

    def test_17_capabilities_enums_state_machines(self):
        s, d = get("/api/capabilities")
        self.assertEqual(s, 200)
        self.assertTrue(d["aligned"])          # 三端能力矩阵无差集
        self.assertGreaterEqual(d["count"], 27)
        s, d = get("/api/enums")
        self.assertEqual(s, 200)
        for k in ("scenario_status", "proposal_op", "demand_status", "failure_level",
                  "rubric_dimension", "error_code"):
            self.assertIn(k, d["enums"])
        s, d = get("/api/state-machines")
        self.assertEqual(s, 200)
        self.assertIn("demand", d["state_machines"])

    def test_17b_contract_slicing(self):
        s, d = get("/api/contract")
        self.assertEqual(s, 200)
        self.assertEqual(d["contract_version"], "1.0")
        self.assertNotIn("endpoints", d)
        self.assertGreaterEqual(d["sections"]["endpoints"]["count"], 30)
        s, d = get("/api/contract?section=endpoints")
        self.assertEqual(s, 200)
        self.assertFalse(d["endpoints"][0].get("params"))
        s, d = get("/api/contract?endpoint=propose")
        self.assertEqual(s, 200)
        self.assertEqual(d["endpoint"]["id"], "propose")
        self.assertIn("body", d["endpoint"]["params"])
        s, d = get("/api/contract?section=all")
        self.assertEqual(s, 200)
        self.assertIn("endpoints", d)
        s, d = get("/api/contract?section=nope")
        self.assertEqual(s, 400)
        self.assertEqual(d["error"]["code"], "VALIDATION")

    def test_18_structured_errors(self):
        # 不存在项目 → 404 NOT_FOUND
        s, d = get("/api/stats?project=unittest-none")
        self.assertEqual(s, 404)
        self.assertEqual(d["error"]["code"], "NOT_FOUND")
        # 非法 JSON → 400 VALIDATION
        req = urllib.request.Request(BASE + "/api/approve", data=b"{bad",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                d = json.loads(r.read())
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 400)
            d = json.loads(e.read())
        self.assertEqual(d["error"]["code"], "VALIDATION")

    def test_19_check_endpoint(self):
        s, d = get(f"/api/check?project={TEST_PROJECT}")
        self.assertEqual(s, 200)
        self.assertIn("ok", d)
        self.assertIn("problems", d)

    # ---- 写端点（经 forge）
    def test_20_approve_flow_via_api(self):
        s, d = post("/api/approve", {"project": TEST_PROJECT, "pr_id": "PR-0001"})
        self.assertEqual(s, 200)
        self.assertEqual(d["status"], "approved")
        self.assertIn("ledger_event", d)          # 写响应回传台账事件 id（P1-5）
        # 重复批准 → CONFLICT 409 + 结构化错误码（P0-3）
        s, d = post("/api/approve", {"project": TEST_PROJECT, "pr_id": "PR-0001"})
        self.assertEqual(s, 409)
        self.assertEqual(d["error"]["code"], "CONFLICT")

    def test_21_reject_requires_reason(self):
        s, d = post("/api/reject", {"project": TEST_PROJECT, "pr_id": "PR-0001"})
        self.assertEqual(s, 400)
        self.assertIn("理由", d["error"]["message"])
        self.assertEqual(d["error"]["code"], "MISSING_FIELD")
        self.assertEqual(d["error"]["details"]["missing"], ["reason"])

    def test_22_new_rename_delete_project_via_api(self):
        s, d = post("/api/new-project", {"name": "unittest-srv2"})
        self.assertEqual(s, 200)
        s, d = post("/api/rename-project", {"old": "unittest-srv2", "new": "unittest-srv3"})
        self.assertEqual(s, 200)
        s, d = post("/api/delete-project", {"name": "unittest-srv3", "confirm": "unittest-srv3"})
        self.assertEqual(s, 200)
        self.assertTrue(d["deleted"])
        # confirm 不一致拒绝
        s, d = post("/api/new-project", {"name": "unittest-srv4"})
        self.assertEqual(s, 200)
        s, d = post("/api/delete-project", {"name": "unittest-srv4", "confirm": "x"})
        self.assertEqual(s, 400)
        s, d = post("/api/delete-project", {"name": "unittest-srv4", "confirm": "unittest-srv4"})
        self.assertEqual(s, 200)

    def test_22b_project_bundle_export_import_via_api(self):
        """项目包：导出当前项目 → 导入成新项目 → 数据可用 → 不覆盖已有项目。"""
        name = "unittest-srv-import"
        s, bundle = get(f"/api/projects/export?project={TEST_PROJECT}&scope=content")
        self.assertEqual(s, 200)
        self.assertEqual(bundle["format"], "scenario-forge/project")
        self.assertGreaterEqual(bundle["counts"]["scenarios"], 1)
        self.assertTrue(any(f["path"] == "grid.json" for f in bundle["files"]))
        # 导入成新项目
        s, j = post("/api/projects/import", {"name": name, "bundle": bundle})
        self.assertEqual(s, 200, j)
        self.assertEqual(j["project"], name)
        s, st = get(f"/api/stats?project={name}")
        self.assertEqual(s, 200)
        self.assertGreaterEqual(sum(st["status_distribution"].values()), 1)
        # 同包同项目名 → 冲突，不覆盖
        s, j = post("/api/projects/import", {"name": name, "bundle": bundle})
        self.assertEqual((s, j["error"]["code"]), (409, "CONFLICT"))
        # 越界路径的包被拒
        bad = json.loads(json.dumps(bundle))
        bad["files"].append({"path": "../escape.json", "content": "{}"})
        s, j = post("/api/projects/import", {"name": name + "-x", "bundle": bad})
        self.assertEqual((s, j["error"]["code"]), (400, "VALIDATION"))
        s, j = post("/api/delete-project", {"name": name, "confirm": name})
        self.assertEqual(s, 200)
        self.assertFalse((DATA_ROOT / name).exists())

    def test_23_add_persona_set_grid_init_rubric_via_api(self):
        s, d = post("/api/add-persona", {"project": TEST_PROJECT, "name": "API画像",
                                         "anchor": "api", "negative": "急"})
        self.assertEqual(s, 200)
        self.assertEqual(d["persona_id"], "P-002")
        s, d = post("/api/set-grid", {"project": TEST_PROJECT, "tasks": "T1:核心:5"})
        self.assertEqual(s, 200)
        # --version 必填；缺 version → 400 MISSING_FIELD
        s, d = post("/api/init-rubric", {"project": TEST_PROJECT})
        self.assertEqual((s, d["error"]["code"]), (400, "MISSING_FIELD"))
        # 复制 rubric-v1 → rubric-v2，仅改 version，源不变
        src = (DATA_ROOT / TEST_PROJECT / "rubrics" / "rubric-v1.json").read_bytes()
        s, d = post("/api/init-rubric", {"project": TEST_PROJECT,
                                         "version": "rubric-v2",
                                         "from": "rubric-v1"})
        self.assertEqual(s, 200, d)
        self.assertEqual((d["version"], d["created"], d["source"]),
                         ("rubric-v2", True, "rubric-v1"))
        target = json.loads((DATA_ROOT / TEST_PROJECT / "rubrics" /
                             "rubric-v2.json").read_text(encoding="utf-8"))
        source = json.loads(src.decode("utf-8"))
        expected = dict(source, version="rubric-v2")
        self.assertEqual(target, expected)
        self.assertEqual((DATA_ROOT / TEST_PROJECT / "rubrics" /
                          "rubric-v1.json").read_bytes(), src)
        # 重名 → 409 CONFLICT
        s, d = post("/api/init-rubric", {"project": TEST_PROJECT,
                                         "version": "rubric-v2",
                                         "from": "rubric-v1"})
        self.assertEqual((s, d["error"]["code"]), (409, "CONFLICT"))

    def test_24_pending_history_via_api(self):
        """待审变更页要能回看全部历史：已通过/已驳回都在 /api/pending?status= 里。"""
        # 造一条将被驳回的提案
        s, d = post("/api/propose", {
            "project": TEST_PROJECT,
            "op": "new_scenario", "proposed_by": "unittest",
            "scenario": {"id": "SC-602", "persona_anchor": "P-001", "task": "将被驳回的场景",
                         "expected_outcome": "x", "failure_modes": ["y"],
                         "acceptance_ref": "rubric-v1#D1", "status": "candidate",
                         "task_axis": "T1"}})
        self.assertEqual(s, 200, d)
        pr2 = d["pr_id"]
        s, d = post("/api/reject", {"project": TEST_PROJECT, "pr_id": pr2, "reason": "与 SC-601 重复"})
        self.assertEqual(s, 200, d)

        q = "?project=" + TEST_PROJECT
        # 已通过（PR-0001 在 test_20 批准）
        s, d = get("/api/pending" + q + "&status=approved")
        self.assertEqual(s, 200)
        self.assertEqual(d["status"], "approved")
        self.assertEqual(d["history_count"], 1)
        h = d["history"][0]
        self.assertEqual(h["status"], "approved")
        self.assertTrue(h["decided_at"])
        self.assertEqual(h["decided_by"], "human")
        self.assertIn("scenario", h)                       # 全量内容可回看
        self.assertEqual(d["pending"], [])                 # 非本状态不混入
        # 已驳回
        s, d = get("/api/pending" + q + "&status=rejected")
        self.assertEqual(d["history_count"], 1)
        self.assertEqual(d["history"][0]["pr_id"], pr2)
        self.assertEqual(d["history"][0]["reject_reason"], "与 SC-601 重复")
        # 计数随每次返回（四类 + 总数），供子标签显示
        self.assertEqual(d["counts"]["approved"], 1)
        self.assertEqual(d["counts"]["rejected"], 1)
        self.assertEqual(d["counts"]["pending"], 0)
        self.assertEqual(d["counts"]["total"], 2)
        # all：两类历史一起给
        s, d = get("/api/pending" + q + "&status=all")
        self.assertEqual(d["history_count"], 2)
        # 默认行为不变：只给待审 + 自动生效
        s, d = get("/api/pending" + q)
        self.assertEqual(d["status"], "pending")
        self.assertEqual(d["count"], 0)
        self.assertEqual(d["history_count"], 0)
        # 未知 status → 结构化校验错误
        s, d = get("/api/pending" + q + "&status=nope")
        self.assertEqual(s, 400)
        self.assertEqual(d["error"]["code"], "VALIDATION")
        self.assertIn("approved", d["error"]["details"]["allowed"])

    def test_25_pending_status_mcp_tool(self):
        """sf_pending 带上 status 参数后能查历史（MCP 侧同一口径）。"""
        sys.path.insert(0, str(ROOT / "scripts"))
        import mcp_http as MH
        tool = MH.tool_for("sf_pending")
        self.assertIn("status", (tool["inputSchema"].get("properties") or {}))
        method, path, build = tool.get("http") or MH.TOOL_HTTP["sf_pending"]
        q, body = build({"project": TEST_PROJECT, "status": "rejected"})
        self.assertEqual(method, "GET")
        self.assertEqual(path, "/api/pending")
        self.assertEqual(q["status"], "rejected")
        self.assertIsNone(body)

    def test_26_post_query_project_applies(self):
        """POST 也认查询串 project：否则 /api/propose?project=x 会静默写进默认项目。"""
        s, d = post("/api/propose?project=" + TEST_PROJECT, {
            "op": "new_scenario", "proposed_by": "unittest",
            "scenario": {"id": "SC-603", "persona_anchor": "P-001", "task": "查询串定向项目",
                         "expected_outcome": "x", "failure_modes": ["y"],
                         "acceptance_ref": "rubric-v1#D1", "status": "candidate",
                         "task_axis": "T1"}})
        self.assertEqual(s, 200, d)
        self.assertTrue(d.get("pr_id"))
        s, d = get("/api/pending?project=" + TEST_PROJECT + "&status=pending")
        self.assertEqual(d["history_count"], 0)          # 待审不走 history
        self.assertIn("SC-603", json.dumps(d, ensure_ascii=False))

    def test_30_build_suite_and_derive_via_api(self):
        s, d = post("/api/build-suite", {"project": TEST_PROJECT,
                                         "client_ref": "srv-run-1"})
        self.assertEqual(s, 200)
        self.assertGreater(d["members"], 0)
        sid = d["suite_id"]
        # 幂等：同 client_ref 重复组卷返回既有场景集
        s, d2 = post("/api/build-suite", {"project": TEST_PROJECT,
                                          "client_ref": "srv-run-1"})
        self.assertEqual(s, 200)
        self.assertTrue(d2["duplicate"])
        self.assertEqual(d2["suite_id"], sid)
        s, d = post("/api/derive", {"project": TEST_PROJECT, "suite_id": sid})
        self.assertEqual(s, 200)
        self.assertGreater(len(d["demands"]), 0)
        # 幂等：重复派生返回既有需求卡
        s, d2 = post("/api/derive", {"project": TEST_PROJECT, "suite_id": sid})
        self.assertTrue(d2["duplicate"])
        self.assertEqual(d2["demands"], d["demands"])
        # HTTP 补齐的 P0 端点：demand-status / close-suite
        s, d3 = post("/api/demand-status", {"project": TEST_PROJECT,
                                            "demand_id": d["demands"][0],
                                            "actor": "dev-agent"})
        self.assertEqual(s, 200)
        self.assertEqual(d3["status"], "claimed")
        s, d4 = post("/api/close-suite", {"project": TEST_PROJECT, "suite_id": sid,
                                          "note": "api test"})
        self.assertEqual(s, 200)
        self.assertEqual(d4["status"], "closed")
        # 重复关轮 → CONFLICT
        s, d5 = post("/api/close-suite", {"project": TEST_PROJECT, "suite_id": sid})
        self.assertEqual(s, 409)

    def test_30b_build_suite_dedup_and_custom_confirm_via_api(self):
        # 规则组卷：连续两次 -> 第二次 409 CONFLICT，details 含既有卷编号；不新增卷
        s, first = post("/api/build-suite", {"project": TEST_PROJECT})
        self.assertEqual(s, 200, first)
        sid = first["suite_id"]
        s, stats_before = get("/api/stats?project=" + TEST_PROJECT)
        s, d = post("/api/build-suite", {"project": TEST_PROJECT})
        self.assertEqual(s, 409, d)
        self.assertEqual(d["error"]["code"], "CONFLICT")
        self.assertEqual(d["error"]["details"]["existing_suite_id"], sid)
        self.assertEqual(d["error"]["details"]["existing_status"], "built")
        self.assertTrue(d["error"]["details"]["fingerprint"])
        s, stats_after = get("/api/stats?project=" + TEST_PROJECT)
        self.assertEqual(len(stats_after["suites"]), len(stats_before["suites"]))
        # 关轮后允许新建
        s, _ = post("/api/close-suite", {"project": TEST_PROJECT, "suite_id": sid})
        self.assertEqual(s, 200)
        s, reopened = post("/api/build-suite", {"project": TEST_PROJECT})
        self.assertEqual(s, 200, reopened)
        self.assertNotEqual(reopened["suite_id"], sid)
        post("/api/close-suite", {"project": TEST_PROJECT, "suite_id": reopened["suite_id"]})

        # 人工特卷：30 分钟滑窗内重复同成员 -> 确认提示（409 details.confirm_required）
        payload = {"project": TEST_PROJECT, "scenario_ids": ["SC-601"]}
        s, c1 = post("/api/custom-suite", payload)
        self.assertEqual(s, 200, c1)
        s, c2 = post("/api/custom-suite", payload)
        self.assertEqual(s, 409, c2)
        self.assertEqual(c2["error"]["code"], "CONFLICT")
        self.assertTrue(c2["error"]["details"]["confirm_required"])
        self.assertEqual(c2["error"]["details"]["existing_suite_id"], c1["suite_id"])
        # confirm=true 二次确认后放行
        s, c3 = post("/api/custom-suite", {"project": TEST_PROJECT,
                                           "scenario_ids": ["SC-601"], "confirm": True})
        self.assertEqual(s, 200, c3)
        self.assertNotEqual(c3["suite_id"], c1["suite_id"])
        # 清理：关轮，避免 tearDownClass 删除项目被未关闭场景集阻断
        for sid in (c1["suite_id"], c3["suite_id"]):
            s, _ = post("/api/close-suite", {"project": TEST_PROJECT, "suite_id": sid})
            self.assertEqual(s, 200)

    def test_31_report_via_api(self):
        s, d = post("/api/report", {"project": TEST_PROJECT, "scenario_id": "SC-601",
                                    "evidence": {"scores": {"D1": 5, "D2": 4, "D3": 4, "D4": 4, "D5": 4},
                                                 "total": 4.4, "failure_levels": [], "summary": "api 测试"}})
        self.assertEqual(s, 200)
        self.assertTrue(str(d.get("ledger_event", "")).startswith("LE-"))
        # 缺参数 400 + 结构化错误
        s, d = post("/api/report", {"project": TEST_PROJECT})
        self.assertEqual(s, 400)
        self.assertEqual(d["error"]["code"], "MISSING_FIELD")

    def test_34_approval_policy_api(self):
        """审批策略经 HTTP：默认人审 → 授权 assisted → 非法 op 拒收 → 关回人审。"""
        s, d = get(f"/api/approval-policy?project={TEST_PROJECT}")
        self.assertEqual(s, 200)
        self.assertTrue(d["ok"])
        self.assertEqual(d["policy"]["mode"], "human")
        self.assertEqual(d["effective"]["auto_ops"], [])

        s, d = post("/api/set-approval-policy", {
            "project": TEST_PROJECT, "mode": "assisted", "note": "HTTP 单测",
            "ops": {"new_scenario": {"enabled": True, "max_per_day": 2}}})
        self.assertEqual(s, 200, d)
        self.assertTrue(d["changed"])
        self.assertEqual(d["policy"]["mode"], "assisted")
        ver = d["policy"]["version"]
        self.assertGreaterEqual(ver, 1)
        self.assertEqual(d["effective"]["auto_ops"], ["new_scenario"])
        self.assertTrue(str(d["ledger_event"]).startswith("LE-"))

        s, d = get(f"/api/approval-policy?project={TEST_PROJECT}")
        self.assertEqual(d["policy"]["version"], ver)
        self.assertEqual(d["usage"]["auto_today"], 0)

        s, d = post("/api/set-approval-policy",
                    {"project": TEST_PROJECT, "ops": {"delete_scenario": {}}})
        self.assertEqual(s, 400)
        self.assertEqual(d["error"]["code"], "VALIDATION")
        self.assertIn("never_auto", d["error"]["details"])

        s, d = post("/api/set-approval-policy", {"project": TEST_PROJECT, "mode": "human"})
        self.assertEqual(s, 200)
        self.assertEqual(d["effective"]["auto_ops"], [])

    def test_35_bench_freeze_via_api(self):
        """标尺卷冻结经 HTTP 转接：生成清单与只读快照，重复冻结 409 CONFLICT。"""
        s, d = post("/api/bench-freeze", {
            "project": TEST_PROJECT, "bench_id": "BENCH-090",
            "members": ["SC-601"], "pass_line": 4.0,
            "note": "HTTP 冻结", "frozen_by": "api-human"})
        self.assertEqual(s, 200, d)
        self.assertTrue(d["ok"])
        self.assertEqual(d["bench_id"], "BENCH-090")
        self.assertEqual(d["members"], ["SC-601"])
        self.assertTrue(d["members_hash"].startswith("sha256:"))
        manifest = DATA_ROOT / TEST_PROJECT / "bench" / "BENCH-090.json"
        snapshot = DATA_ROOT / "_benches" / f"BENCH-090-{TEST_PROJECT}"
        self.assertTrue(manifest.is_file())
        self.assertTrue((snapshot / "grid.json").is_file())
        self.assertTrue((snapshot / "rubrics" / "rubric-v1.json").is_file())
        s, d2 = post("/api/bench-freeze", {
            "project": TEST_PROJECT, "bench_id": "BENCH-090",
            "members": ["SC-601"]})
        self.assertEqual((s, d2["error"]["code"]), (409, "CONFLICT"))

    def test_36_bench_run_score_via_api(self):
        """4b：bench-run / bench-score 经 HTTP 转接（含 CLI 兜底 via 与幂等/方差门）。"""
        s, run_out = post("/api/bench-run", {
            "project": TEST_PROJECT, "bench": "BENCH-090",
            "run_id": "api-run-1", "repeat": 1})
        self.assertEqual(s, 200, run_out)
        self.assertEqual(run_out["bench_ref"], "BENCH-090")
        self.assertEqual(run_out["snapshot_project"],
                         f"_benches/BENCH-090-{TEST_PROJECT}")
        suite_id = run_out["suite_id"]
        s, der = post("/api/derive", {"project": TEST_PROJECT, "suite_id": suite_id})
        self.assertEqual(s, 200, der)
        dm = der["demands"][0]
        for _ in range(2):
            s, _ = post("/api/demand-status", {"project": TEST_PROJECT,
                                               "demand_id": dm, "actor": "api-dev"})
            self.assertEqual(s, 200)
        evals = [{"scenario_id": "SC-601",
                  "scores": {"D1": 5, "D2": 4, "D3": 4, "D4": 4, "D5": 4},
                  "total": 4.5, "failure_levels": [], "summary": "API 出分"}]
        s, rep = post("/api/report", {"project": TEST_PROJECT, "demand_id": dm,
                                      "evidence": {"scenario_evals": evals}})
        self.assertEqual(s, 200, rep)
        sc_body = {"project": TEST_PROJECT, "bench": "BENCH-090",
                   "suite": suite_id, "repeat": 1, "strategy_version": "sv-api"}
        s, sc = post("/api/bench-score", sc_body)
        self.assertEqual(s, 200, sc)
        self.assertEqual(sc["row"]["bench_ref"], "BENCH-090")
        self.assertEqual(sc["row"]["strategy_version"], "sv-api")
        self.assertEqual(sc["row"]["via"], "cli")
        self.assertEqual(sc["row"]["mean_total"], 4.5)
        self.assertFalse(sc["duplicate"])
        s, dup = post("/api/bench-score", sc_body)
        self.assertEqual(s, 200, dup)
        self.assertTrue(dup["duplicate"])
        self.assertEqual(dup["rows_count"], 1)
        # 同策略同一 suite 改用 repeat=2 形成独立行 → 方差门通过
        s, sc2 = post("/api/bench-score", {**sc_body, "repeat": 2})
        self.assertEqual(s, 200, sc2)
        self.assertFalse(sc2["duplicate"])
        self.assertEqual(sc2["rows_count"], 2)
        self.assertTrue(sc2["variance_gate"]["passed"])
        scores_file = DATA_ROOT / TEST_PROJECT / "bench" / "BENCH-090.scores.jsonl"
        self.assertEqual(len(scores_file.read_text(encoding="utf-8").splitlines()), 2)

    def test_32_scenario_detail_and_personas_names(self):
        s, d = get(f"/api/scenarios?project={TEST_PROJECT}")
        self.assertEqual(s, 200)
        self.assertTrue(all("persona_name" in s2 for s2 in d["scenarios"]))
        s, d = get(f"/api/scenario-detail?scenario=SC-601&project={TEST_PROJECT}")
        self.assertEqual(s, 200)
        self.assertEqual(d["scenario"]["id"], "SC-601")
        self.assertTrue(d["history"])
        self.assertTrue(all(str(e.get("event_id", "")).startswith("LE-")
                            for e in d["history"]))

    def test_33_pagination_all_endpoints(self):
        """HTTP 分页协议：全部增长型列表 limit/offset、总数/截断、筛选先于分页。"""
        proj = "unittest-page"
        agent_id = None

        def req_json(method, path, body=None, headers=None):
            h = {"Content-Type": "application/json"}
            h.update(headers or {})
            req = urllib.request.Request(
                BASE + path,
                data=json.dumps(body).encode() if body is not None else None,
                headers=h, method=method)
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    return r.status, json.loads(r.read())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read())

        def must_forge(*args):
            rc, out, err = forge(*args)
            self.assertEqual(rc, 0, f"{args}: {err}")
            return json.loads(out)

        def make_report(scid):
            suite_id = must_forge("--project", proj, "custom-suite",
                                  "--scenario", scid)["suite_id"]
            must_forge("--project", proj, "derive", "--suite", suite_id)
            dm = f"DM-{suite_id}"
            for _ in range(2):
                must_forge("--project", proj, "demand-status",
                           "--demand", dm, "--actor", "dev-agent")
            det = must_forge("--project", proj, "demand-detail", "--demand", dm)
            evals = [{"scenario_id": s["scenario_id"],
                      "scores": {"D1": 5, "D2": 5, "D3": 4, "D4": 4, "D5": 4},
                      "total": 4.4, "failure_levels": [], "summary": "分页测试"}
                     for s in det["demand"]["scenarios"]]
            must_forge("--project", proj, "report", "--demand", dm,
                       "--actor", "eval-agent",
                       "--evidence", json.dumps({"scenario_evals": evals},
                                                ensure_ascii=False))
            must_forge("--project", proj, "close-suite", "--suite", suite_id)
            return suite_id

        forge("delete-project", "--name", proj, "--confirm", proj)
        try:
            must_forge("new-project", "--name", proj)
            must_forge("--project", proj, "add-persona", "--name", "分页画像",
                       "--anchor", "分页锚")
            must_forge("--project", proj, "set-grid", "--tasks", "T1:核心:5")
            must_forge("--project", proj, "init-rubric", "--version", "rubric-v1")
            for sid in ("SC-961", "SC-962"):
                out = must_forge("--project", proj, "propose", "--json", json.dumps({
                    "op": "new_scenario", "proposed_by": "unittest-http",
                    "scenario": {"id": sid, "persona_anchor": "P-001",
                                 "task": f"分页场景 {sid}", "expected_outcome": "x",
                                 "failure_modes": ["y"], "acceptance_ref": "rubric-v1#D1",
                                 "status": "active", "task_axis": "T1"}},
                    ensure_ascii=False))
                must_forge("--project", proj, "approve", "--pr", out["pr_id"])
            # 两条待审提案（历史里已有 2 条 approved）
            for sid in ("SC-971", "SC-972"):
                must_forge("--project", proj, "propose", "--json", json.dumps({
                    "op": "new_scenario", "proposed_by": "unittest-http",
                    "scenario": {"id": sid, "persona_anchor": "P-001",
                                 "task": f"待审场景 {sid}", "expected_outcome": "x",
                                 "failure_modes": ["y"], "acceptance_ref": "rubric-v1#D1",
                                 "status": "candidate", "task_axis": "T1"}},
                    ensure_ascii=False))
            make_report("SC-961")
            make_report("SC-962")

            base_q = f"project={proj}"
            # ---- suites（倒序 + status 过滤）
            s, d = get(f"/api/suites?{base_q}&limit=1&offset=0")
            self.assertEqual(s, 200, d)
            self.assertEqual((d["total"], d["count"], d["limit"], d["offset"]), (2, 1, 1, 0))
            self.assertTrue(d["truncated"])
            s, d2 = get(f"/api/suites?{base_q}&limit=1&offset=1")
            self.assertEqual(s, 200, d2)
            self.assertFalse(d2["truncated"])
            self.assertNotEqual(d["suites"][0]["suite_id"], d2["suites"][0]["suite_id"])
            self.assertGreater(d["suites"][0]["suite_id"], d2["suites"][0]["suite_id"])
            s, d = get(f"/api/suites?{base_q}&status=closed")
            self.assertEqual((s, d["total"]), (200, 2))
            s, d = get(f"/api/suites?{base_q}&status=built")
            self.assertEqual((s, d["total"], d["suites"]), (200, 0, []))
            for bad in ("limit=0", "limit=abc", "offset=-1", "status=open"):
                s, d = get(f"/api/suites?{base_q}&{bad}")
                self.assertEqual(s, 400, (bad, d))
                self.assertEqual(d["error"]["code"], "VALIDATION", bad)

            # ---- demands / reports（分页 + by_status 全量 + 详情模式）
            s, d = get(f"/api/demands?{base_q}&limit=1")
            self.assertEqual(s, 200, d)
            self.assertEqual((d["total"], d["count"], d["limit"], d["offset"]), (2, 1, 1, 0))
            self.assertTrue(d["truncated"])
            self.assertEqual(sum(len(v) for v in d["by_status"].values()), 2)
            s, d2 = get(f"/api/demands?{base_q}&limit=1&offset=1")
            self.assertEqual((s, d2["count"]), (200, 1))
            self.assertEqual(d["by_status"], d2["by_status"])
            for bad in ("limit=0", "offset=-1"):
                s, d = get(f"/api/demands?{base_q}&{bad}")
                self.assertEqual((s, d["error"]["code"]), (400, "VALIDATION"))
            s, dall = get(f"/api/demands?{base_q}&limit=500")
            self.assertEqual(s, 200, dall)
            dids = [x["demand_id"] for x in dall["demands"]]
            self.assertEqual(dids, sorted(dids, reverse=True))
            self.assertTrue(all("report" in x for x in dall["demands"]))
            self.assertTrue(all(x["report"] for x in dall["demands"]))
            self.assertIn("avg_total", dall["demands"][0]["report"])

            s, d = get(f"/api/reports?{base_q}&limit=1&offset=0")
            self.assertEqual(s, 200, d)
            self.assertEqual((d["total"], d["count"], d["limit"], d["offset"]), (2, 1, 1, 0))
            self.assertTrue(d["truncated"])
            s, d2 = get(f"/api/reports?{base_q}&limit=1&offset=1")
            self.assertEqual((s, d2["count"]), (200, 1))
            dm = d["reports"][0]["demand_id"]
            s, det = get(f"/api/reports?{base_q}&demand={dm}")
            self.assertEqual(s, 200, det)
            self.assertEqual(det["report"]["report_id"], d["reports"][0]["report_id"])
            s, d = get(f"/api/reports?{base_q}&limit=0")
            self.assertEqual((s, d["error"]["code"]), (400, "VALIDATION"))

            # ---- pending（三个结果集分别分页；旧计数与 counts 全量口径）
            s, d = get(f"/api/pending?{base_q}&status=all&limit=1")
            self.assertEqual(s, 200, d)
            self.assertEqual((d["limit"], d["offset"]), (1, 0))
            self.assertEqual((d["pending_total"], d["auto_total"], d["history_total"]),
                             (2, 0, 2))
            self.assertEqual((d["count"], d["auto_count"], d["history_count"]), (2, 0, 2))
            self.assertEqual(len(d["pending"]), 1)
            self.assertEqual(len(d["history"]), 1)
            self.assertTrue(d["pending_truncated"] and d["history_truncated"])
            self.assertEqual(d["counts"]["pending"], 2)
            self.assertEqual(d["counts"]["approved"], 2)
            s, d2 = get(f"/api/pending?{base_q}&status=all&limit=1&offset=1")
            self.assertEqual(s, 200, d2)
            self.assertNotEqual(d["pending"][0]["pr_id"], d2["pending"][0]["pr_id"])
            self.assertNotEqual(d["history"][0]["pr_id"], d2["history"][0]["pr_id"])
            self.assertEqual(d["counts"], d2["counts"])
            s, d = get(f"/api/pending?{base_q}&limit=0")
            self.assertEqual((s, d["error"]["code"]), (400, "VALIDATION"))
            # op/q 下推筛选 + target_exists/auto_ops
            s, d = get(f"/api/pending?{base_q}&status=pending&q=SC-971")
            self.assertEqual(s, 200, d)
            self.assertEqual(d["pending_total"], 1)
            self.assertEqual(d["pending"][0]["scenario_id"], "SC-971")
            self.assertIs(d["pending"][0]["target_exists"], False)
            self.assertIn("auto_ops", d)
            s, d = get(f"/api/pending?{base_q}&status=pending&op=append_failure_mode")
            self.assertEqual((s, d["pending_total"]), (200, 0))
            self.assertEqual(d["counts"]["pending"], 2)

            # ---- scenarios / ledger（默认值、夹紧、非法校验）
            s, d = get(f"/api/scenarios?{base_q}&q=SC-961")
            self.assertEqual(s, 200, d)
            self.assertEqual((d["total"], [x["id"] for x in d["scenarios"]]),
                             (1, ["SC-961"]))
            s, d = get(f"/api/scenarios?{base_q}&persona=P-001")
            self.assertEqual((s, d["total"]), (200, 2))
            s, d = get(f"/api/scenarios?{base_q}&persona=P-999")
            self.assertEqual((s, d["total"]), (200, 0))
            s, d = get(f"/api/scenarios?{base_q}")
            self.assertEqual(s, 200, d)
            self.assertIsInstance(d["limit"], int)
            self.assertEqual((d["limit"], d["offset"], d["total"]), (20, 0, 2))
            s, d = get(f"/api/scenarios?{base_q}&limit=1")
            self.assertEqual((d["total"], d["count"], d["limit"], d["offset"]), (2, 1, 1, 0))
            self.assertTrue(d["truncated"])
            s, d = get(f"/api/scenarios?{base_q}&limit=1&offset=1")
            self.assertEqual((d["count"], d["truncated"]), (1, False))
            for bad in ("limit=0", "limit=-1", "limit=abc", "offset=-1"):
                s, d = get(f"/api/scenarios?{base_q}&{bad}")
                self.assertEqual((s, d["error"]["code"]), (400, "VALIDATION"), bad)
            s, d = get(f"/api/ledger?{base_q}&limit=1000")
            self.assertEqual(s, 200, d)
            self.assertEqual(d["limit"], 500)
            self.assertLessEqual(d["count"], 500)
            s, d = get(f"/api/ledger?{base_q}&limit=1&offset=0")
            self.assertEqual((s, d["count"], d["limit"], d["offset"]), (200, 1, 1, 0))
            self.assertTrue(d["truncated"])
            for bad in ("limit=0", "limit=abc", "offset=-1"):
                s, d = get(f"/api/ledger?{base_q}&{bad}")
                self.assertEqual((s, d["error"]["code"]), (400, "VALIDATION"), bad)
            # ledger：ops facet + op/q 筛选下推 + event 定位所在页
            s, lfull = get(f"/api/ledger?{base_q}&limit=500")
            self.assertEqual(s, 200, lfull)
            self.assertIn("created", lfull["ops"])
            s, lcreated = get(f"/api/ledger?{base_q}&op=created&limit=500")
            self.assertEqual(s, 200, lcreated)
            self.assertTrue(lcreated["entries"])
            self.assertTrue(all(e["op"] == "created" for e in lcreated["entries"]))
            self.assertEqual(lcreated["ops"], lfull["ops"])
            s, lq = get(f"/api/ledger?{base_q}&q=SC-961&limit=500")
            self.assertEqual(s, 200, lq)
            self.assertTrue(lq["entries"])
            ev_id = lfull["entries"][0]["event_id"]
            s, lloc = get(f"/api/ledger?{base_q}&limit=2&event={ev_id}")
            self.assertEqual(s, 200, lloc)
            self.assertEqual(lloc["offset"] % 2, 0)
            self.assertIn(ev_id, [e["event_id"] for e in lloc["entries"]])
            s, lnf = get(f"/api/ledger?{base_q}&event=LE-99999")
            self.assertEqual((s, lnf["error"]["code"]), (404, "NOT_FOUND"))

            # ---- agents / runs / run-detail / agent-activity
            s, ag = req_json("POST", "/api/agents/create", {
                "name": "unittest-srv-page", "role": "custom",
                "scopes": {proj: ["read"]}})
            self.assertEqual(s, 200, ag)
            agent_id = ag["agent"]["agent_id"]
            tok = ag["token"]
            run_tag = f"PAGE-RUN-{int(time.time() * 1000)}-"
            run_ids = [run_tag + n for n in ("1", "2", "3")]
            for rid in run_ids:
                s, hb = req_json("POST", "/api/run-heartbeat",
                                 {"project": proj, "run_id": rid, "note": "pagination"},
                                 headers={"Authorization": "Bearer " + tok})
                self.assertEqual(s, 200, hb)
            # 给首个运行关联 3 条事件（筛选在分页前生效）
            run1 = run_ids[0]
            for _ in range(3):
                s, _st = req_json("GET", f"/api/stats?{base_q}",
                                  headers={"X-SF-Run-Id": run1})
                self.assertEqual(s, 200)
            s, d = get(f"/api/agents?limit=1&offset=0")
            self.assertEqual(s, 200, d)
            self.assertGreaterEqual(d["total"], 1)
            self.assertEqual((d["count"], d["limit"], d["offset"]), (1, 1, 0))
            s, d2 = get(f"/api/agents?limit=1&offset={d['total']}")
            self.assertEqual((s, d2["count"], d2["truncated"]), (200, 0, False))
            for bad in ("limit=0", "limit=abc", "offset=-1"):
                s, d = get(f"/api/agents?{bad}")
                self.assertEqual((s, d["error"]["code"]), (400, "VALIDATION"), bad)

            s, d = get(f"/api/runs?{base_q}&limit=1&offset=0")
            self.assertEqual(s, 200, d)
            self.assertEqual((d["total"], d["count"], d["limit"], d["offset"]), (3, 1, 1, 0))
            self.assertTrue(d["truncated"])
            s, d2 = get(f"/api/runs?{base_q}&limit=1&offset=2")
            self.assertEqual((s, d2["count"], d2["truncated"]), (200, 1, False))
            s, d = get(f"/api/runs?{base_q}&status=completed")
            self.assertEqual((s, d["total"]), (200, 0))
            for bad in ("limit=0", "offset=-1"):
                s, d = get(f"/api/runs?{base_q}&{bad}")
                self.assertEqual((s, d["error"]["code"]), (400, "VALIDATION"), bad)

            s, d = get(f"/api/run-detail?run_id={run1}&limit=1&offset=0")
            self.assertEqual(s, 200, d)
            self.assertEqual(d["run"]["run_id"], run1)
            self.assertEqual((d["count"], d["limit"], d["offset"]), (1, 1, 0))
            self.assertEqual(d["total"], 3)
            self.assertTrue(d["truncated"])
            self.assertEqual(d["events"][0]["run_id"], run1)
            s, d2 = get(f"/api/run-detail?run_id={run1}&limit=1&offset=2")
            self.assertEqual((s, d2["count"], d2["truncated"]), (200, 1, False))
            s, d = get(f"/api/run-detail?run_id={run1}&limit=0")
            self.assertEqual((s, d["error"]["code"]), (400, "VALIDATION"))

            s, d = get(f"/api/agent-activity?{base_q}&agent_id={agent_id}&limit=1&offset=0")
            self.assertEqual(s, 200, d)
            self.assertGreaterEqual(d["total"], 3)
            self.assertEqual((d["count"], d["limit"], d["offset"]), (1, 1, 0))
            self.assertTrue(d["truncated"])
            self.assertEqual(d["items"][0]["agent_id"], agent_id)
            s, d2 = get(f"/api/agent-activity?{base_q}&agent_id={agent_id}&limit=1&offset=1")
            self.assertEqual((s, d2["count"], d2["offset"]), (200, 1, 1))
            self.assertNotEqual(d["items"][0]["request_id"], d2["items"][0]["request_id"])
            self.assertEqual(d["total"], d2["total"])
            # stats_24h：后端全量 24h 聚合，与分页/筛选无关
            self.assertIn("stats_24h", d)
            st24 = d["stats_24h"]
            for k in ("calls", "failed", "denied", "agent_calls", "agent_failed",
                      "agent_denied", "last_agent"):
                self.assertIn(k, st24)
            self.assertGreaterEqual(st24["calls"], 1)
            self.assertGreaterEqual(st24["agent_calls"], 1)
            self.assertIsNotNone(st24["last_agent"])
            self.assertIn("tool", st24["last_agent"])
            for bad in ("limit=0", "limit=abc", "offset=-1"):
                s, d = get(f"/api/agent-activity?{base_q}&{bad}")
                self.assertEqual((s, d["error"]["code"]), (400, "VALIDATION"), bad)
        finally:
            if agent_id:
                post("/api/agents/delete", {"agent_id": agent_id})
            forge("delete-project", "--name", proj, "--confirm", proj)
            # 清理本用例登记的运行记录，避免污染全局 _runs.json
            runs_file = DATA_ROOT / "_runs.json"
            if runs_file.exists():
                try:
                    store = json.loads(runs_file.read_text(encoding="utf-8"))
                    store["runs"] = [r for r in store.get("runs", [])
                                     if not str(r.get("run_id", "")).startswith("PAGE-RUN-")]
                    runs_file.write_text(
                        json.dumps(store, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")
                except (OSError, json.JSONDecodeError):
                    pass
            # 清理本用例产生的调用事件（旧版日志 + 按日归档）
            events_files = [DATA_ROOT / "_agent_events.jsonl",
                            DATA_ROOT / "_agent_events.jsonl.1"]
            ev_dir = DATA_ROOT / "_events"
            if ev_dir.is_dir():
                events_files.extend(sorted(ev_dir.glob("*.jsonl")))
            for events_file in events_files:
                if not events_file.exists():
                    continue
                try:
                    lines = [l for l in events_file.read_text(encoding="utf-8").splitlines()
                             if l.strip() and json.loads(l).get("project") != proj]
                    events_file.write_text("".join(l + "\n" for l in lines),
                                           encoding="utf-8")
                except (OSError, json.JSONDecodeError):
                    pass


if __name__ == "__main__":
    unittest.main(verbosity=2)