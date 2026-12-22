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

    # ---- 写端点（经 forge）
    def test_20_approve_flow_via_api(self):
        s, d = post("/api/approve", {"project": TEST_PROJECT, "pr_id": "PR-0001"})
        self.assertEqual(s, 200)
        self.assertEqual(d["status"], "approved")
        # 重复批准 400
        s, d = post("/api/approve", {"project": TEST_PROJECT, "pr_id": "PR-0001"})
        self.assertEqual(s, 400)

    def test_21_reject_requires_reason(self):
        s, d = post("/api/reject", {"project": TEST_PROJECT, "pr_id": "PR-0001"})
        self.assertEqual(s, 400)
        self.assertIn("理由", d["error"])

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

    def test_30_build_suite_and_derive_via_api(self):
        s, d = post("/api/build-suite", {"project": TEST_PROJECT})
        self.assertEqual(s, 200)
        self.assertGreater(d["members"], 0)
        sid = d["suite_id"]
        s, d = post("/api/derive", {"project": TEST_PROJECT, "suite_id": sid})
        self.assertEqual(s, 200)
        self.assertGreater(len(d["demands"]), 0)
        # 关轮
        rc, out, _ = forge("--project", TEST_PROJECT, "close-suite", "--suite", sid, "--note", "test")
        self.assertEqual(rc, 0)

    def test_31_report_via_api(self):
        s, d = post("/api/report", {"project": TEST_PROJECT, "scenario_id": "SC-601",
                                    "evidence": {"scores": {"D1": 5, "D2": 4, "D3": 4, "D4": 4, "D5": 4},
                                                 "total": 4.4, "failure_levels": [], "summary": "api 测试"}})
        self.assertEqual(s, 200)
        # 缺参数 400
        s, d = post("/api/report", {"project": TEST_PROJECT})
        self.assertEqual(s, 400)


if __name__ == "__main__":
    unittest.main(verbosity=2)