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
        forge("--project", TEST_PROJECT, "init-rubric")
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

    def test_23_add_persona_set_grid_init_rubric_via_api(self):
        s, d = post("/api/add-persona", {"project": TEST_PROJECT, "name": "API画像",
                                         "anchor": "api", "negative": "急"})
        self.assertEqual(s, 200)
        self.assertEqual(d["persona_id"], "P-002")
        s, d = post("/api/set-grid", {"project": TEST_PROJECT, "tasks": "T1:核心:5"})
        self.assertEqual(s, 200)
        s, d = post("/api/init-rubric", {"project": TEST_PROJECT})
        self.assertEqual(s, 200)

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


if __name__ == "__main__":
    unittest.main(verbosity=2)