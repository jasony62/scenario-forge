#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_policy.py — 项目级审批策略（assisted 受控自动生效）单元测试。

覆盖：默认人审 / 策略校验（不可自动 op、未知 op、mode 非法）/ 自动生效
（硬条件 + 台账 + 网格）/ 相似度与配额 defer / kill switch / 人批准仍可用 /
控制台待审页可见 auto:policy 来源。
"""

import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FORGE = [sys.executable, str(ROOT / "scripts" / "forge.py")]
PROJECT = "unittest-pol"
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _env  # noqa: E402  数据根隔离

DATA_ROOT = _env.isolate("policy")
PDIR = DATA_ROOT / PROJECT


def run(*args):
    proc = subprocess.run(FORGE + list(args), capture_output=True, text=True, timeout=60)
    out = None
    for raw in (proc.stdout, proc.stderr):
        text = raw.strip()
        if text:
            try:
                out = json.loads(text)
                break
            except json.JSONDecodeError:
                pass
        for line in raw.splitlines():
            if line.startswith("[SFERR]"):
                try:
                    out = json.loads(line[len("[SFERR]"):])
                except json.JSONDecodeError:
                    out = None
                break
        if out is not None:
            break
    return proc.returncode, out, proc.stderr.strip()


def policy_get():
    rc, out, _ = run("--project", PROJECT, "approval-policy")
    assert rc == 0, out
    return out


def set_policy(payload, expect_ok=True):
    rc, out, err = run("--project", PROJECT, "set-approval-policy", "--json",
                       json.dumps(payload, ensure_ascii=False))
    if expect_ok:
        assert rc == 0, f"设置策略失败: {out} {err}"
    return rc, out


def err(out):
    """统一取错误体：进程级 SFERR 是 {code,message,details}，HTTP 是 {error:{...}}。"""
    return (out or {}).get("error") or (out or {})


def card(sid):
    p = PDIR / "scenarios" / f"{sid}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def ledger():
    p = PDIR / "ledger.jsonl"
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def sc(sid, task, axis="T1", persona="P-001", dim="D1"):
    return {"op": "new_scenario", "proposed_by": "policy-agent",
            "scenario": {"id": sid, "persona_anchor": persona, "task": task,
                         "expected_outcome": "按迭代目录能找到全部交付物，命名一致",
                         "failure_modes": ["复制出两份导致版本分叉"],
                         "acceptance_ref": f"rubric-v1#{dim}", "status": "candidate",
                         "task_axis": axis}}


class PolicyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if PDIR.exists():
            shutil.rmtree(PDIR)
        assert run("new-project", "--name", PROJECT)[0] == 0
        assert run("--project", PROJECT, "set-grid",
                   "--tasks", "T1:核心:5,T2:周边:3")[0] == 0
        assert run("--project", PROJECT, "add-persona", "--name", "甲",
                   "--anchor", "测试甲", "--negative", "不熟目录")[0] == 0
        assert run("--project", PROJECT, "init-rubric", "--version", "rubric-v1")[0] == 0

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(PDIR, ignore_errors=True)

    def test_10_new_project_ships_human_policy(self):
        self.assertTrue((PDIR / "approval-policy.json").exists(), "新项目应带默认策略文件")
        p = policy_get()
        self.assertEqual(p["policy"]["mode"], "human")
        self.assertEqual(p["effective"]["auto_ops"], [])

    def test_20_default_propose_is_pending(self):
        rc, out, _ = run("--project", PROJECT, "propose", "--json",
                         json.dumps(sc("SC-001", "首次配置数据源并跑通样例"), ensure_ascii=False))
        self.assertEqual(rc, 0)
        self.assertEqual(out["status"], "pending")
        self.assertEqual(out["approval_required"], "human")
        self.assertNotIn("deferred_reason", out, "策略未开启时不该出现 defer 原因")
        self.assertIsNone(card("SC-001"))

    def test_30_reject_never_auto_ops(self):
        rc, out = set_policy({"mode": "assisted", "ops": {"delete_scenario": {"enabled": True}}},
                             expect_ok=False)
        self.assertNotEqual(rc, 0)
        e = err(out)
        self.assertEqual(e["code"], "VALIDATION")
        self.assertIn("delete_scenario", e["message"])
        self.assertIn("never_auto", e["details"])

    def test_40_reject_unknown_op_and_mode(self):
        rc, out = set_policy({"mode": "assisted", "ops": {"status_change": {}}}, expect_ok=False)
        self.assertNotEqual(rc, 0)
        rc, out = set_policy({"mode": "assisted", "ops": {"merge": {}}}, expect_ok=False)
        self.assertNotEqual(rc, 0)
        rc, out = set_policy({"mode": "yolo"}, expect_ok=False)
        self.assertNotEqual(rc, 0)
        self.assertEqual(err(out)["code"], "VALIDATION")

    def test_50_enable_assisted_auto_applies(self):
        _, out = set_policy({"mode": "assisted", "note": "单测授权",
                             "ops": {"new_scenario": {"enabled": True, "max_per_day": 10,
                                                      "max_unreviewed": 50,
                                                      "similarity_threshold": 0.6}}})
        ver = out["policy"]["version"]
        self.assertGreaterEqual(ver, 1)
        rc, out, _ = run("--project", PROJECT, "propose", "--json",
                         json.dumps(sc("SC-002", "把季度评审材料汇总成可投屏的现状页",
                                       axis="T2", dim="D2"), ensure_ascii=False))
        self.assertEqual(rc, 0)
        self.assertEqual(out["status"], "auto_approved")
        self.assertEqual(out["approval"], f"auto:policy-v{ver}")
        self.assertTrue(out["auto_approved"])
        c = card("SC-002")
        self.assertIsNotNone(c, "自动生效应直接入活库")
        self.assertEqual(c["status"], "active")
        grid = json.loads((PDIR / "grid.json").read_text(encoding="utf-8"))
        self.assertIn("SC-002", grid["cells"]["甲|T2"])
        created = [e for e in ledger() if e.get("op") == "created"
                   and e.get("scenario_id") == "SC-002"]
        self.assertEqual(created[-1]["approval"], f"auto:policy-v{ver}")
        self.assertEqual(created[-1]["pr_id"], out["pr_id"])

    def test_60_similarity_defers(self):
        rc, out, _ = run("--project", PROJECT, "propose", "--json", json.dumps(
            sc("SC-003", "把季度评审材料汇总成一份可投屏的现状页面", axis="T2", dim="D2"),
            ensure_ascii=False))
        self.assertEqual(rc, 0)
        self.assertEqual(out["status"], "pending")
        self.assertTrue(out["deferred_reason"].startswith("similar_to:SC-002"),
                        out["deferred_reason"])
        self.assertIsNone(card("SC-003"))

    def test_70_quota_defers(self):
        use = policy_get()["usage"]
        self.assertGreaterEqual(use["auto_today"], 1)
        set_policy({"ops": {"new_scenario": {"max_per_day": use["auto_today"]}}})
        rc, out, _ = run("--project", PROJECT, "propose", "--json",
                         json.dumps(sc("SC-004", "把线下评审意见逐条落到任务清单"),
                                    ensure_ascii=False))
        self.assertEqual(rc, 0)
        self.assertEqual(out["status"], "pending")
        self.assertTrue(out["deferred_reason"].startswith("quota_daily:"),
                        out["deferred_reason"])

    def test_80_kill_switch_back_to_human(self):
        set_policy({"mode": "human"})
        p = policy_get()
        self.assertEqual(p["policy"]["mode"], "human")
        self.assertEqual(p["effective"]["auto_ops"], [])
        rc, out, _ = run("--project", PROJECT, "propose", "--json",
                         json.dumps(sc("SC-005", "把例会结论整理成一页进展同步"),
                                    ensure_ascii=False))
        self.assertEqual(rc, 0)
        self.assertEqual(out["approval_required"], "human")
        self.assertNotIn("deferred_reason", out)

    def test_90_human_approve_still_works(self):
        rc, out, _ = run("--project", PROJECT, "approve", "--pr",
                         self._pending_pr("SC-005"))
        self.assertEqual(rc, 0)
        self.assertEqual(out["status"], "approved")
        c = card("SC-005")
        self.assertEqual(c["status"], "active")
        created = [e for e in ledger() if e.get("op") == "created"
                   and e.get("scenario_id") == "SC-005"]
        self.assertEqual(created[-1]["approval"], "human")

    def test_95_pending_auto_surfaces_source(self):
        rc, out, _ = run("--project", PROJECT, "pending", "--status", "auto_approved")
        self.assertEqual(rc, 0)
        rows = {x["pr_id"]: x for x in out["auto"]}
        self.assertTrue(rows, "应有自动生效记录")
        for row in rows.values():
            self.assertTrue(row["approval"].startswith("auto:policy-v"))

    # ------------------------------------------------------------ helpers
    def _pending_pr(self, sid):
        rc, out, _ = run("--project", PROJECT, "pending", "--status", "pending")
        assert rc == 0
        for p in out["pending"]:
            if p.get("scenario_id") == sid or (p.get("scenario") or {}).get("id") == sid:
                return p["pr_id"]
        raise AssertionError(f"{sid} 的待审提案不存在")


if __name__ == "__main__":
    unittest.main()
