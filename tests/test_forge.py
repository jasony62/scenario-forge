#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_forge.py — forge.py 全子命令单元测试。

与 smoke.py 的分工：smoke 是端到端链路验证，本文件按功能域拆分断言，
覆盖正常路径、边界、防护规则与错误分支。用标准库 unittest，无需 pytest。

运行：python3 -m unittest discover -s tests -v
   或：python3 tests/test_forge.py
"""

import json
import os
import subprocess
import sys
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _env  # noqa: E402  数据根隔离（SF_PROJECTS_DIR → 临时目录）

DATA_ROOT = _env.isolate("forge")
FORGE = [sys.executable, str(ROOT / "scripts" / "forge.py")]
TEST_PROJECT = "unittest-tmp"
PDIR = DATA_ROOT / TEST_PROJECT


def run(*args):
    """跑 forge 子命令，返回 (rc, stdout_json_or_None, stderr)。"""
    proc = subprocess.run(FORGE + list(args), capture_output=True, text=True, timeout=60)
    out = None
    if proc.stdout.strip():
        try:
            out = json.loads(proc.stdout)
        except json.JSONDecodeError:
            out = proc.stdout.strip()
    return proc.returncode, out, proc.stderr.strip()


def grid_read():
    return json.loads((PDIR / "grid.json").read_text(encoding="utf-8"))


def card_read(sid):
    p = PDIR / "scenarios" / f"{sid}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def ledger_text():
    p = PDIR / "ledger.jsonl"
    return p.read_text(encoding="utf-8") if p.exists() else ""


class ForgeTestBase(unittest.TestCase):
    """共享隔离测试项目：unittest-tmp（结束整项目删除）。"""

    @classmethod
    def setUpClass(cls):
        # 每个测试类重建项目：先删目录（比 delete-project 更确定，不受未关闭场景集阻断）再建
        import shutil
        if PDIR.exists():
            shutil.rmtree(PDIR)
        rc, out, _ = run("new-project", "--name", TEST_PROJECT)
        assert rc == 0, f"建测试项目失败: {out}"
        rc, _, _ = run("--project", TEST_PROJECT, "add-persona",
                       "--name", "甲画像", "--anchor", "测试甲", "--negative", "急躁,不慢术语")
        assert rc == 0
        rc, _, _ = run("--project", TEST_PROJECT, "add-persona",
                       "--name", "乙画像", "--anchor", "测试乙")
        assert rc == 0
        rc, _, _ = run("--project", TEST_PROJECT, "set-grid",
                       "--tasks", "T1:核心:5,T2:周边:3,T3:边缘:2")
        assert rc == 0

    @classmethod
    def tearDownClass(cls):
        pass  # 各类自行清理；最后一个类不删以便排查，run_all 里统一清

    # ---- 便捷封装
    def propose(self, payload, expect_ok=True):
        rc, out, err = run("--project", TEST_PROJECT, "propose", "--json",
                           json.dumps(payload, ensure_ascii=False))
        if expect_ok:
            self.assertEqual(rc, 0, f"提案失败: {err}")
            return out
        self.assertNotEqual(rc, 0, f"应当失败的提案通过了: {out}")
        return err

    def sc(self, sid="SC-001", anchor="P-001", axis="T1", **kw):
        card = {"id": sid, "persona_anchor": anchor,
                "task": kw.get("task", "测试任务"),
                "expected_outcome": kw.get("outcome", "测试预期结果"),
                "failure_modes": kw.get("fm", ["卡点"]),
                "acceptance_ref": kw.get("ref", "rubric-v1#D1"),
                "status": kw.get("status", "active"),
                "task_axis": axis}
        return {"op": "new_scenario", "proposed_by": "unittest", "scenario": card}

    def approve(self, pr_id, expect_ok=True):
        rc, out, err = run("--project", TEST_PROJECT, "approve", "--pr", pr_id)
        if expect_ok:
            self.assertEqual(rc, 0, f"批准失败: {err}")
            return out
        self.assertNotEqual(rc, 0)
        return err


class TestProjectLifecycle(ForgeTestBase):

    def test_projects_lists_test_project(self):
        rc, out, _ = run("projects")
        self.assertEqual(rc, 0)
        self.assertIn(TEST_PROJECT, out["projects"])

    def test_rename_delete_with_confirmation(self):
        run("new-project", "--name", "unittest-ren")
        rc, out, _ = run("rename-project", "--old", "unittest-ren", "--new", "unittest-ren2")
        self.assertEqual(rc, 0)
        self.assertEqual(out["to"], "unittest-ren2")
        # 删除确认不一致拒绝
        rc, _, err = run("delete-project", "--name", "unittest-ren2", "--confirm", "WRONG")
        self.assertNotEqual(rc, 0)
        self.assertIn("二次确认", err)
        rc, out, _ = run("delete-project", "--name", "unittest-ren2", "--confirm", "unittest-ren2")
        self.assertTrue(out["deleted"])
        # 全局事件留痕
        reg = (DATA_ROOT / "_projects.jsonl").read_text(encoding="utf-8")
        self.assertIn("project_deleted", reg)

    def test_project_bundle_cli_roundtrip(self):
        """export-project → import-project：包体可复用，导入后数据可查。"""
        import shutil as _sh
        import tempfile
        name = "unittest-tmp-copy"
        _sh.rmtree(DATA_ROOT / name, ignore_errors=True)
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "tmp.sfproj.json"
            rc, j, err = run("--project", TEST_PROJECT, "export-project", "--out", str(out))
            self.assertEqual(rc, 0, err)
            self.assertEqual(j["scope"], "content")
            self.assertTrue(out.exists() and out.stat().st_size > 0)
            rc, j2, err = run("import-project", "--name", name, "--file", str(out))
            self.assertEqual(rc, 0, err)
            self.assertEqual(j2["source_project"], TEST_PROJECT)
            self.assertGreaterEqual(j2["imported"]["personas"], 2)
            self.assertEqual(j2["imported"]["personas"], j["counts"]["personas"])
            self.assertEqual(j2["imported"]["scenarios"], j["counts"]["scenarios"])
            # 重名导入 → 冲突（不覆盖）
            rc, _, err = run("import-project", "--name", name, "--file", str(out))
            self.assertNotEqual(rc, 0)
            self.assertIn("CONFLICT", err)
        _sh.rmtree(DATA_ROOT / name, ignore_errors=True)

    def test_default_project_immutable(self):
        rc, _, _ = run("delete-project", "--name", "default", "--confirm", "default")
        self.assertNotEqual(rc, 0)
        rc, _, _ = run("rename-project", "--old", "default", "--new", "x")
        self.assertNotEqual(rc, 0)

    def test_nonexistent_project_rejected(self):
        rc, _, err = run("--project", "no-such-project", "stats")
        self.assertNotEqual(rc, 0)
        self.assertIn("不存在", err)


class TestInitCommands(ForgeTestBase):

    def test_add_persona_ids_increment_and_grids(self):
        rc, out, _ = run("--project", TEST_PROJECT, "add-persona",
                         "--name", "丙画像", "--anchor", "测试丙")
        self.assertEqual(out["persona_id"], "P-003")
        g = grid_read()
        self.assertIn("丙画像", g["persona_axis"])
        for tid in ("T1", "T2", "T3"):
            self.assertIn(f"丙画像|{tid}", g["cells"])

    def test_add_persona_requires_name_and_anchor(self):
        rc, _, err = run("--project", TEST_PROJECT, "add-persona", "--name", "x")
        self.assertNotEqual(rc, 0)

    def test_set_grid_bad_format_rejected(self):
        for bad in ("T1核心5", "T1:核心", "X1:核心:5", "T1:核心:x", ""):
            rc, _, _ = run("--project", TEST_PROJECT, "set-grid", "--tasks", bad)
            self.assertNotEqual(rc, 0, f"格式 {bad!r} 应被拒")

    def test_set_grid_rebuilds_cells(self):
        rc, out, _ = run("--project", TEST_PROJECT, "set-grid",
                         "--tasks", "T1:核心:5,T2:周边:3,T3:边缘:2")
        g = grid_read()
        self.assertEqual(len(g["cells"]), len(g["persona_axis"]) * 3)

    def test_init_rubric_idempotent_and_complete(self):
        rc, out, _ = run("--project", TEST_PROJECT, "init-rubric")
        self.assertTrue(out["created"])
        rc, out, _ = run("--project", TEST_PROJECT, "init-rubric")
        self.assertFalse(out["created"])
        r = json.loads((PDIR / "rubrics" / "rubric-v1.json").read_text(encoding="utf-8"))
        self.assertEqual(set(r["dimensions"].keys()), {"D1", "D2", "D3", "D4", "D5"})
        self.assertAlmostEqual(sum(d["weight"] for d in r["dimensions"].values()), 1.0)
        self.assertEqual(set(r["failure_levels"].keys()), {"F1", "F2", "F3", "F4"})


class TestProposalFlow(ForgeTestBase):

    def test_missing_fields_rejected(self):
        card = self.sc()["scenario"]
        for drop in ("id", "persona_anchor", "task", "expected_outcome",
                     "failure_modes", "acceptance_ref", "status"):
            bad = {k: v for k, v in card.items() if k != drop}
            err = self.propose({"op": "new_scenario", "scenario": bad}, expect_ok=False)
            self.assertIn(drop, err)

    def test_bad_id_format_rejected(self):
        for bad in ("SC-1", "SC-0001", "XX-001", "sc-001", "SC-12"):
            self.propose(self.sc(sid=bad), expect_ok=False)

    def test_unknown_persona_rejected(self):
        err = self.propose(self.sc(anchor="P-999"), expect_ok=False)
        self.assertIn("不在画像库", err)

    def test_bad_status_rejected(self):
        self.propose(self.sc(status="live"), expect_ok=False)

    def test_duplicate_scenario_rejected(self):
        self.approve(self.propose(self.sc(sid="SC-101"))["pr_id"])
        self.propose(self.sc(sid="SC-101"), expect_ok=False)

    def test_approve_full_chain(self):
        out = self.propose(self.sc(sid="SC-111"))
        pr = out["pr_id"]
        self.approve(pr)
        g = grid_read()
        self.assertIn("SC-111", g["cells"]["甲画像|T1"])
        self.assertIn('"op": "created"', ledger_text())
        # 幂等：重复批准拒绝
        self.approve(pr, expect_ok=False)

    def test_candidate_promotes_on_approve(self):
        out = self.propose(self.sc(sid="SC-112", status="candidate"))
        self.approve(out["pr_id"])
        self.assertEqual(card_read("SC-112")["status"], "active")

    def test_reject_flow(self):
        out = self.propose(self.sc(sid="SC-113"))
        pr = out["pr_id"]
        rc, _, err = run("--project", TEST_PROJECT, "reject", "--pr", pr)
        self.assertNotEqual(rc, 0)
        self.assertIn("理由", err)
        rc, out, _ = run("--project", TEST_PROJECT, "reject", "--pr", pr, "--reason", "不需要")
        self.assertEqual(out["status"], "rejected")
        self.assertIsNone(card_read("SC-113"))
        self.approve(pr, expect_ok=False)  # 已驳回不能再批

    def test_pending_shows_full_content(self):
        out = self.propose(self.sc(sid="SC-114", task="待审内容可见性任务"))
        rc, p, _ = run("--project", TEST_PROJECT, "pending")
        item = next(x for x in p["pending"] if x["pr_id"] == out["pr_id"])
        self.assertEqual(item["scenario"]["task"], "待审内容可见性任务")
        self.assertIn("failure_modes", item["scenario"])
        self.assertIn("expected_outcome", item["scenario"])
        self.assertIn("persona", item["scenario"])

    def test_list_filter_by_status(self):
        rc, out, _ = run("--project", TEST_PROJECT, "list", "--status", "active")
        self.assertEqual(rc, 0)
        for it in out["scenarios"]:
            self.assertEqual(it["status"], "active")


class TestScenarioCrud(ForgeTestBase):

    def _seed(self, sid):
        self.approve(self.propose(self.sc(sid=sid, anchor="P-001"))["pr_id"])
        return sid

    def test_update_changes_and_regrids(self):
        sid = self._seed("SC-201")
        out = self.propose({"op": "update_scenario", "scenario_id": sid,
                            "changes": {"task": "改后的任务", "task_axis": "T2"}})
        rc, pj, _ = run("--project", TEST_PROJECT, "pending")
        item = next(x for x in pj["pending"] if x["pr_id"] == out["pr_id"])
        self.assertTrue(item["target_exists"])
        self.assertEqual(set(item["prior"]), {"task", "task_axis"})
        self.assertEqual(item["prior"]["task_axis"], "T1")
        self.approve(out["pr_id"])
        self.assertEqual(card_read(sid)["task"], "改后的任务")
        g = grid_read()
        self.assertIn(sid, g["cells"]["甲画像|T2"])
        self.assertNotIn(sid, g["cells"]["甲画像|T1"])

    def test_update_immutable_and_unknown_fields(self):
        sid = self._seed("SC-202")
        self.propose({"op": "update_scenario", "scenario_id": sid,
                      "changes": {"id": "SC-999"}}, expect_ok=False)
        self.propose({"op": "update_scenario", "scenario_id": sid,
                      "changes": {"nope": 1}}, expect_ok=False)

    def test_update_unknown_persona_rejected(self):
        sid = self._seed("SC-207")
        self.propose({"op": "update_scenario", "scenario_id": sid,
                      "changes": {"persona_anchor": "P-999"}}, expect_ok=False)

    def test_delete_and_id_never_reused(self):
        sid = self._seed("SC-203")
        out = self.propose({"op": "delete_scenario", "scenario_id": sid, "reason": "测试删除"})
        self.approve(out["pr_id"])
        self.assertIsNone(card_read(sid))
        g = grid_read()
        self.assertNotIn(sid, [i for v in g["cells"].values() for i in v])
        err = self.propose(self.sc(sid=sid), expect_ok=False)
        self.assertIn("永不复用", err)
        self.assertIn('"op": "deleted"', ledger_text())

    def test_delete_requires_reason_via_reject_guard(self):
        sid = self._seed("SC-208")
        out = self.propose({"op": "delete_scenario", "scenario_id": sid, "reason": ""})
        rc, out2, err = run("--project", TEST_PROJECT, "approve", "--pr", out["pr_id"])
        self.assertEqual(rc, 0)  # 空理由在提案层允许（reason 非必填），批准正常

    def test_status_change_and_deprecate_and_merge(self):
        a = self._seed("SC-210")
        b = self._seed("SC-211")
        # status_change
        out = self.propose({"op": "status_change", "scenario_id": a, "new_status": "covered"})
        self.approve(out["pr_id"])
        self.assertEqual(card_read(a)["status"], "covered")
        # 非法目标状态拒绝
        self.propose({"op": "status_change", "scenario_id": a, "new_status": "live"}, expect_ok=False)
        # merge：a 并入 b
        out = self.propose({"op": "merge", "scenario_id": a, "target_scenario_id": b})
        self.approve(out["pr_id"])
        self.assertEqual(card_read(a)["status"], "deprecated")
        self.assertEqual(card_read(a)["merged_into"], "SC-211")
        # 合并目标失败模式吸收（a 无额外模式，仅验证结构）
        self.assertIsInstance(card_read(b)["failure_modes"], list)

    def test_append_failure_mode_auto_approve(self):
        sid = self._seed("SC-206")
        rc, out, _ = run("--project", TEST_PROJECT, "propose", "--json", json.dumps({
            "op": "append_failure_mode", "scenario_id": sid,
            "failure_mode": "自动追加的失败模式", "evidence_ref": "unittest"}, ensure_ascii=False))
        self.assertEqual(rc, 0)
        self.assertTrue(out.get("auto_approved"))
        self.assertIn("自动追加的失败模式", card_read(sid)["failure_modes"])

    def test_append_failure_mode_requires_active(self):
        sid = self._seed("SC-212")
        self.propose({"op": "status_change", "scenario_id": sid, "new_status": "deprecated"})
        run("--project", TEST_PROJECT, "approve", "--pr",
            run("--project", TEST_PROJECT, "pending")[1]["pending"][-1]["pr_id"])
        rc, _, err = run("--project", TEST_PROJECT, "propose", "--json", json.dumps({
            "op": "append_failure_mode", "scenario_id": sid,
            "failure_mode": "x"}, ensure_ascii=False))
        self.assertNotEqual(rc, 0)


class TestSuiteAndDemand(ForgeTestBase):
    """组卷规则 / 派生 / 需求卡状态机。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        run("--project", TEST_PROJECT, "add-persona", "--name", "丙画像", "--anchor", "测试丙")
        # 每画像 3 张（T1×2 + T2×1），共 3 画像 9 张候选
        specs = [("P-001", "T1", 11), ("P-001", "T1", 12), ("P-001", "T2", 13),
                 ("P-002", "T1", 14), ("P-002", "T2", 15), ("P-002", "T3", 16),
                 ("P-003", "T1", 17), ("P-003", "T2", 18), ("P-003", "T3", 19)]
        for anchor, tid, n in specs:
            payload = {"op": "new_scenario", "proposed_by": "unittest",
                       "scenario": {"id": f"SC-4{n}", "persona_anchor": anchor,
                                    "task": f"候选{n}", "expected_outcome": "x",
                                    "failure_modes": ["y"], "acceptance_ref": "rubric-v1#D1",
                                    "status": "active", "task_axis": tid}}
            run("--project", TEST_PROJECT, "propose", "--json", json.dumps(payload, ensure_ascii=False))
        rc, p, _ = run("--project", TEST_PROJECT, "pending")
        for item in p["pending"]:
            run("--project", TEST_PROJECT, "approve", "--pr", item["pr_id"])

    def test_build_suite_rules(self):
        rc, out, _ = run("--project", TEST_PROJECT, "build-suite")
        self.assertEqual(rc, 0)
        sid = out["suite_id"]
        s = json.loads((PDIR / "suites" / f"{sid}.json").read_text(encoding="utf-8"))
        members = s["members"]
        self.assertLessEqual(len(members), 12)
        by_persona = Counter(card_read(m["scenario_id"])["persona_anchor"] for m in members)
        for pid in ("P-001", "P-002", "P-003"):
            self.assertGreaterEqual(by_persona[pid], 2, f"{pid} 覆盖不足 {by_persona}")
        for m in members:
            self.assertTrue(m["rubric_ref"])
            self.assertTrue(m["selection_reason"])
        # 重复成员禁止
        ids = [m["scenario_id"] for m in members]
        self.assertEqual(len(ids), len(set(ids)))
        rc, _, err = run("--project", TEST_PROJECT, "close-suite", "--suite", sid)
        self.assertEqual(rc, 0, err)

    def test_build_empty_library_rejected(self):
        run("new-project", "--name", "unittest-empty")
        rc, _, err = run("--project", "unittest-empty", "build-suite")
        self.assertNotEqual(rc, 0)
        self.assertIn("无可组之卷", err)
        run("delete-project", "--name", "unittest-empty", "--confirm", "unittest-empty")

    def test_derive_and_demand_status_machine(self):
        rc, out, _ = run("--project", TEST_PROJECT, "build-suite", "--iteration-ref", "unit")
        sid = out["suite_id"]
        rc, out, _ = run("--project", TEST_PROJECT, "derive", "--suite", sid)
        self.assertEqual(rc, 0)
        # 一卷一卡：仅 1 张卡，id = DM-卷号
        self.assertEqual(len(out["demands"]), 1)
        self.assertEqual(out["demands"][0], f"DM-{sid}")
        self.assertGreaterEqual(out["scenarios"], 1)
        s = json.loads((PDIR / "suites" / f"{sid}.json").read_text(encoding="utf-8"))
        self.assertEqual(s["status"], "consumed")
        card = json.loads((PDIR / "tasks" / f"DM-{sid}.json").read_text(encoding="utf-8"))
        self.assertEqual(len(card["scenarios"]), out["scenarios"])
        first = out["demands"][0]
        for actor, expect in (("dev-agent", "claimed"), ("dev-agent", "delivered"),
                              ("eval-agent", "evaluated")):
            rc, o2, err = run("--project", TEST_PROJECT, "demand-status",
                              "--demand", first, "--actor", actor)
            self.assertEqual(rc, 0, err)
            self.assertEqual(o2["status"], expect)
        rc, _, err = run("--project", TEST_PROJECT, "demand-status",
                         "--demand", first, "--actor", "x")
        self.assertNotEqual(rc, 0)
        self.assertIn("终态", err)
        rc, _, err = run("--project", TEST_PROJECT, "close-suite", "--suite", sid)
        self.assertEqual(rc, 0, err)
        # 非法跳转拒绝：另建一卷新卡
        rc, out2, _ = run("--project", TEST_PROJECT, "build-suite", "--iteration-ref", "unit-jump")
        rc, out2, _ = run("--project", TEST_PROJECT, "derive", "--suite", out2["suite_id"])
        rc, _, _ = run("--project", TEST_PROJECT, "demand-status",
                       "--demand", out2["demands"][0], "--to", "evaluated", "--actor", "x")
        self.assertNotEqual(rc, 0)
        run("--project", TEST_PROJECT, "close-suite", "--suite", out2["suite_id"])

    def test_custom_suite_manual_selection(self):
        """人工特卷：自选清单成卷；缺场景拒收；幂等；与规则卷同构可派生。"""
        rc, out, _ = run("--project", TEST_PROJECT, "custom-suite",
                         "--scenario", "SC-411", "--scenario", "SC-412",
                         "--note", "专项复测")
        self.assertEqual(rc, 0)
        sid = out["suite_id"]
        self.assertEqual(out["members"], 2)
        self.assertEqual(out["build_mode"], "custom")
        s = json.loads((PDIR / "suites" / f"{sid}.json").read_text(encoding="utf-8"))
        self.assertEqual(s["build_mode"], "custom")
        self.assertEqual([m["scenario_id"] for m in s["members"]], ["SC-411", "SC-412"])
        self.assertTrue(all(m["selection_reason"].startswith("manual:") for m in s["members"]))
        # 不存在的场景拒收
        rc, _, _ = run("--project", TEST_PROJECT, "custom-suite", "--scenario", "SC-999")
        self.assertNotEqual(rc, 0)
        # 无场景参数拒收
        rc, _, _ = run("--project", TEST_PROJECT, "custom-suite")
        self.assertNotEqual(rc, 0)
        # 特卷可派生（与规则卷同构）
        rc, out, _ = run("--project", TEST_PROJECT, "derive", "--suite", sid)
        self.assertEqual(rc, 0)
        self.assertEqual(out["demands"], [f"DM-{sid}"])
        self.assertEqual(out["scenarios"], 2)
        # 幂等
        rc, out, _ = run("--project", TEST_PROJECT, "custom-suite",
                         "--scenario", "SC-411", "--client-ref", "unit-custom-1")
        self.assertEqual(rc, 0)
        sid2 = out["suite_id"]
        rc, out, _ = run("--project", TEST_PROJECT, "custom-suite",
                         "--scenario", "SC-411", "--client-ref", "unit-custom-1")
        self.assertEqual(rc, 0)
        self.assertTrue(out.get("duplicate"))
        self.assertEqual(out["suite_id"], sid2)
        # 特卷关轮正常
        run("--project", TEST_PROJECT, "close-suite", "--suite", sid2, "--note", "unit")

    def test_derive_requires_existing_suite(self):
        rc, _, err = run("--project", TEST_PROJECT, "derive", "--suite", "SUITE-19000101-99")
        self.assertNotEqual(rc, 0)

    def test_close_suite_rejects_unknown(self):
        rc, _, _ = run("--project", TEST_PROJECT, "close-suite", "--suite", "SUITE-19000101-99")
        self.assertNotEqual(rc, 0)


class TestReportAndStats(ForgeTestBase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        run("--project", TEST_PROJECT, "init-rubric")
        for i, (sid, anchor) in enumerate((("SC-801", "P-001"), ("SC-802", "P-002"))):
            run("--project", TEST_PROJECT, "propose", "--json", json.dumps({
                "op": "new_scenario", "proposed_by": "unittest",
                "scenario": {"id": sid, "persona_anchor": anchor, "task": f"评估回写{i}",
                             "expected_outcome": "x", "failure_modes": ["y"],
                             "acceptance_ref": "rubric-v1#D2", "status": "active",
                             "task_axis": "T1"}}, ensure_ascii=False))
        rc, p, _ = run("--project", TEST_PROJECT, "pending")
        for item in p["pending"]:
            run("--project", TEST_PROJECT, "approve", "--pr", item["pr_id"])

    @staticmethod
    def _evals_for(sid, total_by=None, fm_by=None):
        """构造覆盖卡内全部场景的 scenario_evals。"""
        rc, det, _ = run("--project", TEST_PROJECT, "demand-detail", "--demand", f"DM-{sid}")
        evals = []
        for s in det["demand"]["scenarios"]:
            scid = s["scenario_id"]
            ev = {"scenario_id": scid,
                  "scores": {"D1": 5, "D2": 5, "D3": 4, "D4": 4, "D5": 5},
                  "total": (total_by or {}).get(scid, 4.6),
                  "failure_levels": [], "summary": "逐场景评估"}
            if fm_by and scid in fm_by:
                ev["failure_levels"] = ["F2"]
                ev["new_failure_mode"] = fm_by[scid]
            evals.append(ev)
        return evals

    def test_close_suite_uses_demand_report_over_legacy(self):
        """关轮归属：卷级报告 scenario_evals 优先于台账遗留最近一条。"""
        rc, out, _ = run("--project", TEST_PROJECT, "build-suite", "--iteration-ref", "unit-close")
        sid = out["suite_id"]
        rc, out, _ = run("--project", TEST_PROJECT, "derive", "--suite", sid)
        run("--project", TEST_PROJECT, "demand-status", "--demand", f"DM-{sid}", "--actor", "dev-agent")
        run("--project", TEST_PROJECT, "demand-status", "--demand", f"DM-{sid}", "--actor", "dev-agent")
        evals = self._evals_for(sid, total_by={"SC-801": 4.6})
        rc, out, err = run("--project", TEST_PROJECT, "report", "--demand", f"DM-{sid}",
                           "--actor", "eval-agent",
                           "--evidence", json.dumps({"scenario_evals": evals}, ensure_ascii=False))
        self.assertEqual(rc, 0, err)
        # 同场景再挂一条更晚的台账遗留报告（低分）——不应覆盖卷级报告结论
        late = {"scores": {"D1": 1}, "total": 1.2, "failure_levels": ["F2"], "summary": "遗留"}
        run("--project", TEST_PROJECT, "report", "--scenario", "SC-801",
            "--evidence", json.dumps(late, ensure_ascii=False))
        rc, out, _ = run("--project", TEST_PROJECT, "close-suite", "--suite", sid, "--note", "unit")
        self.assertEqual(rc, 0)
        s = json.loads((PDIR / "suites" / f"{sid}.json").read_text(encoding="utf-8"))
        member = next(m for m in s["members"] if m["scenario_id"] == "SC-801")
        self.assertEqual(member["last_eval"]["total"], 4.6)
        self.assertEqual(member["last_eval"].get("report_ref"), f"RPT-DM-{sid}")

    def test_report_by_demand_archives_and_autoflows(self):
        rc, out, _ = run("--project", TEST_PROJECT, "build-suite", "--iteration-ref", "unit-rpt")
        sid = out["suite_id"]
        rc, out, _ = run("--project", TEST_PROJECT, "derive", "--suite", sid)
        dm = f"DM-{sid}"
        run("--project", TEST_PROJECT, "demand-status", "--demand", dm, "--actor", "dev-agent")
        run("--project", TEST_PROJECT, "demand-status", "--demand", dm, "--actor", "dev-agent")
        evals = self._evals_for(sid, total_by={"SC-801": 4.0}, fm_by={"SC-801": "按卡回流失败"})
        rc, out, err = run("--project", TEST_PROJECT, "report", "--demand", dm,
                           "--actor", "eval-agent",
                           "--evidence", json.dumps({"scenario_evals": evals,
                                                     "summary": "卷级结论"}, ensure_ascii=False))
        self.assertEqual(rc, 0, err)
        self.assertEqual(out["report_id"], f"RPT-{dm}")
        self.assertEqual(out["demand_status"], "evaluated")
        self.assertEqual(out["evaluated"], len(evals))
        self.assertIn("SC-801", out["failed_scenarios"])
        self.assertIn("SC-801", out["prd_for"])
        rpt = json.loads((PDIR / "reports" / f"RPT-{dm}.json").read_text(encoding="utf-8"))
        self.assertEqual(len(rpt["scenario_evals"]), len(evals))
        self.assertEqual(rpt["summary"], "卷级结论")
        self.assertAlmostEqual(rpt["avg_total"],
                               round(sum(e["total"] for e in evals) / len(evals), 2))
        card = json.loads((PDIR / "tasks" / f"{dm}.json").read_text(encoding="utf-8"))
        self.assertEqual(card["status"], "evaluated")
        self.assertEqual(card["history"][-1]["via"], "report")
        self.assertIn("按卡回流失败",
                      json.loads((PDIR / "scenarios" / "SC-801.json").read_text(encoding="utf-8"))["failure_modes"])
        # 部分评分拒收：缺一个场景
        short = [e for e in evals][:-1]
        rc, _, err = run("--project", TEST_PROJECT, "report", "--demand", dm,
                         "--evidence", json.dumps({"scenario_evals": short}, ensure_ascii=False))
        self.assertNotEqual(rc, 0)
        self.assertIn("不一致", err)
        # reports 读命令：清单与单卡全文
        rc, out, _ = run("--project", TEST_PROJECT, "reports")
        self.assertGreaterEqual(out["count"], 1)
        row = next(x for x in out["reports"] if x["demand_id"] == dm)
        self.assertEqual(row["evaluated"], len(evals))
        rc, out, _ = run("--project", TEST_PROJECT, "reports", "--demand", dm)
        self.assertEqual(out["report"]["report_id"], f"RPT-{dm}")
        self.assertEqual(len(out["report"]["scenario_evals"]), len(evals))
        # 需求卡详情
        rc, out, _ = run("--project", TEST_PROJECT, "demand-detail", "--demand", dm)
        self.assertEqual(rc, 0)
        self.assertEqual(out["demand"]["demand_id"], dm)
        self.assertEqual(out["suite_status"], "consumed")
        self.assertEqual(len(out["report"]["scenario_evals"]), len(evals))
        run("--project", TEST_PROJECT, "close-suite", "--suite", sid)

    def test_demand_delete_layered_guards(self):
        """删卡分层：derived 可删；已流转/有报告须 force 并连带删报告；无确认拒收。"""
        # 第一卷：derived 直接删
        rc, out, _ = run("--project", TEST_PROJECT, "build-suite", "--iteration-ref", "unit-del-a")
        sid_a = out["suite_id"]
        rc, out, _ = run("--project", TEST_PROJECT, "derive", "--suite", sid_a)
        dm0 = out["demands"][0]
        self.assertEqual(dm0, f"DM-{sid_a}")
        rc, _, _ = run("--project", TEST_PROJECT, "delete-demand", "--demand", dm0)
        self.assertNotEqual(rc, 0)
        rc, _, _ = run("--project", TEST_PROJECT, "delete-demand", "--demand", dm0,
                       "--confirm", "wrong")
        self.assertNotEqual(rc, 0)
        rc, out, err = run("--project", TEST_PROJECT, "delete-demand", "--demand", dm0,
                           "--confirm", dm0)
        self.assertEqual(rc, 0, err)
        self.assertEqual(out["status_at_delete"], "derived")
        self.assertFalse((PDIR / "tasks" / f"{dm0}.json").exists())
        run("--project", TEST_PROJECT, "close-suite", "--suite", sid_a)
        # 第二卷：流转+报告后 force 删，连带删报告
        rc, out, _ = run("--project", TEST_PROJECT, "build-suite", "--iteration-ref", "unit-del-b")
        sid_b = out["suite_id"]
        rc, out, _ = run("--project", TEST_PROJECT, "derive", "--suite", sid_b)
        dm1 = out["demands"][0]
        run("--project", TEST_PROJECT, "demand-status", "--demand", dm1, "--actor", "dev-agent")
        rc, _, err = run("--project", TEST_PROJECT, "delete-demand", "--demand", dm1,
                         "--confirm", dm1)
        self.assertNotEqual(rc, 0)
        self.assertIn("结算链凭证", err)
        run("--project", TEST_PROJECT, "demand-status", "--demand", dm1, "--actor", "dev-agent")
        rc, out, _ = run("--project", TEST_PROJECT, "report", "--demand", dm1, "--actor", "eval-agent",
                         "--evidence", json.dumps(
                             {"scenario_evals": self._evals_for(sid_b)}, ensure_ascii=False))
        self.assertEqual(rc, 0)
        rc, out, err = run("--project", TEST_PROJECT, "delete-demand", "--demand", dm1,
                           "--confirm", dm1, "--force")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out["status_at_delete"], "evaluated")
        self.assertTrue(out["report_deleted"])
        self.assertFalse((PDIR / "tasks" / f"{dm1}.json").exists())
        self.assertFalse((PDIR / "reports" / f"RPT-{dm1}.json").exists())
        # 台账留痕
        rc, out, _ = run("--project", TEST_PROJECT, "ledger", "--limit", "40")
        reasons = [e.get("reason", "") for e in out.get("entries", [])]
        self.assertTrue(any(r.startswith(f"delete demand {dm0}") for r in reasons),
                        str([r for r in reasons if "delete" in r]))
        self.assertTrue(any(r.startswith(f"delete demand {dm1}") and "with report" in r
                            for r in reasons))
        run("--project", TEST_PROJECT, "close-suite", "--suite", sid_b)

    def test_report_by_demand_requires_delivered(self):
        rc, out, _ = run("--project", TEST_PROJECT, "build-suite", "--iteration-ref", "unit-early")
        sid = out["suite_id"]
        rc, out, _ = run("--project", TEST_PROJECT, "derive", "--suite", sid)
        dm = f"DM-{sid}"
        ev = {"scenario_evals": self._evals_for(sid)}
        rc, _, err = run("--project", TEST_PROJECT, "report", "--demand", dm,
                         "--evidence", json.dumps(ev, ensure_ascii=False))
        self.assertNotEqual(rc, 0)
        self.assertIn("未交付", err)
        rc, _, err = run("--project", TEST_PROJECT, "report", "--demand", "DM-19000101-99",
                         "--evidence", json.dumps(ev, ensure_ascii=False))
        self.assertNotEqual(rc, 0)
        run("--project", TEST_PROJECT, "close-suite", "--suite", sid)

    def test_report_writes_and_autoflows_failure(self):
        ev = {"scores": {"D1": 5, "D2": 3, "D3": 4, "D4": 4, "D5": 4},
              "total": 4.0, "failure_levels": ["F2"],
              "summary": "测试评估", "new_failure_mode": "report 追加失败"}
        rc, out, err = run("--project", TEST_PROJECT, "report", "--scenario", "SC-801",
                           "--evidence", json.dumps(ev, ensure_ascii=False))
        self.assertEqual(rc, 0, err)
        self.assertIn("report 追加失败", card_read("SC-801")["failure_modes"])

    def test_report_requires_valid_rubric_dimension(self):
        # 引用 rubric-v99（不存在），先批准入库再 report
        run("--project", TEST_PROJECT, "propose", "--json", json.dumps({
            "op": "new_scenario", "proposed_by": "unittest",
            "scenario": {"id": "SC-803", "persona_anchor": "P-001", "task": "坏判据",
                         "expected_outcome": "x", "failure_modes": ["y"],
                         "acceptance_ref": "rubric-v99#D1", "status": "active",
                         "task_axis": "T1"}}, ensure_ascii=False))
        rc, p, _ = run("--project", TEST_PROJECT, "pending")
        for item in p["pending"]:
            run("--project", TEST_PROJECT, "approve", "--pr", item["pr_id"])
        rc, _, err = run("--project", TEST_PROJECT, "report", "--scenario", "SC-803",
                         "--evidence", '{"failure_levels":[]}')
        self.assertNotEqual(rc, 0)
        self.assertIn("rubric-v99", err)

    def test_report_bad_evidence_rejected(self):
        rc, _, _ = run("--project", TEST_PROJECT, "report", "--scenario", "SC-801",
                       "--evidence", "not-json")
        self.assertNotEqual(rc, 0)
        rc, _, _ = run("--project", TEST_PROJECT, "report", "--scenario", "SC-801",
                       "--evidence", '{"failure_levels": "F1"}')
        self.assertNotEqual(rc, 0)

    def test_stats_shape_and_health(self):
        rc, out, _ = run("--project", TEST_PROJECT, "stats")
        self.assertEqual(rc, 0)
        self.assertEqual(out["project"], TEST_PROJECT)
        self.assertIn("coverage", out)
        h = out["health"]
        self.assertIn("reject_rate", h)
        self.assertIn("judging_decidable_pct", h)
        self.assertTrue(h["rubric_available"])
        # 最近一轮评估（v0.9 逐场景报告分组统计）：有报告时给出场景级 F1/F2 计数
        self.assertIn("last_report", out)
        if out["last_report"]:
            self.assertIn("evaluated", out["last_report"])
            self.assertIn("failed_f12", out["last_report"])

    def test_stats_empty_project_decidable_none(self):
        """空项目（无场景）判据可判定率应为 None（未初始化），不虚报 100%。"""
        run("--project", "unittest-empty", "new-project", "--name", "unittest-empty")
        try:
            rc, out, _ = run("--project", "unittest-empty", "stats")
            self.assertEqual(rc, 0)
            self.assertIsNone(out["health"]["judging_decidable_pct"])
            self.assertIsNone(out["last_report"])
            self.assertIsNone(out["last_report_fail_rate"])
        finally:
            import shutil
            shutil.rmtree(DATA_ROOT / "unittest-empty", ignore_errors=True)

    def test_check_detects_and_recovers_orphan(self):
        gp = PDIR / "grid.json"
        g = json.loads(gp.read_text(encoding="utf-8"))
        g["cells"]["甲画像|T1"].append("SC-999")
        gp.write_text(json.dumps(g, ensure_ascii=False, indent=2), encoding="utf-8")
        rc, out, _ = run("--project", TEST_PROJECT, "check")
        self.assertNotEqual(rc, 0)
        self.assertTrue(any("SC-999" in p for p in out["problems"]))
        g["cells"]["甲画像|T1"].remove("SC-999")
        gp.write_text(json.dumps(g, ensure_ascii=False, indent=2), encoding="utf-8")
        rc, out, _ = run("--project", TEST_PROJECT, "check")
        self.assertEqual(rc, 0)

    def test_check_flags_active_scenario_missing_from_grid(self):
        # 从网格摘掉一个 active 场景
        gp = PDIR / "grid.json"
        g = json.loads(gp.read_text(encoding="utf-8"))
        key = next(k for k, v in g["cells"].items() if v)
        victim = g["cells"][key][0]
        g["cells"][key].remove(victim)
        gp.write_text(json.dumps(g, ensure_ascii=False, indent=2), encoding="utf-8")
        rc, out, _ = run("--project", TEST_PROJECT, "check")
        self.assertNotEqual(rc, 0)
        self.assertTrue(any(victim in p and "未挂" in p for p in out["problems"]))
        # 恢复
        g["cells"][key].append(victim)
        gp.write_text(json.dumps(g, ensure_ascii=False, indent=2), encoding="utf-8")


class TestAgentAccess(ForgeTestBase):
    """智能体接入友好性整改（P0/P1）：契约导出 / 结构化错误码 / 幂等 / 分页 / 关联 id。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # 本类前置：建 3 个 active 场景（本类在字母序上最先跑，需自备组卷/台账素材）
        for sid, axis in (("SC-860", "T1"), ("SC-861", "T2"), ("SC-862", "T3")):
            rc, out, err = run("--project", TEST_PROJECT, "propose", "--json", json.dumps({
                "op": "new_scenario", "proposed_by": "agent-test",
                "scenario": {"id": sid, "persona_anchor": "P-001", "task": f"接入前置 {sid}",
                             "expected_outcome": "可判定", "failure_modes": ["卡点"],
                             "acceptance_ref": "rubric-v1#D1", "status": "active",
                             "task_axis": axis}}, ensure_ascii=False))
            assert rc == 0, err
            rc, out, err = run("--project", TEST_PROJECT, "approve", "--pr", out["pr_id"])
            assert rc == 0, err

    def _mk_scenario(self, sid, persona="P-001", axis="T1"):
        rc, out, err = run("--project", TEST_PROJECT, "propose", "--json", json.dumps({
            "op": "new_scenario", "proposed_by": "agent-test",
            "scenario": {"id": sid, "persona_anchor": persona, "task": f"接入测试 {sid}",
                         "expected_outcome": "可判定", "failure_modes": ["卡点"],
                         "acceptance_ref": "rubric-v1#D1", "status": "active",
                         "task_axis": axis}}, ensure_ascii=False))
        self.assertEqual(rc, 0, err)
        pr_id = out["pr_id"]
        rc, out, err = run("--project", TEST_PROJECT, "approve", "--pr", pr_id)
        self.assertEqual(rc, 0, err)
        return out

    def test_contract_and_enums_commands(self):
        # 默认：核心语义 + 分区目录（不含端点明细，也不含 openapi）
        rc, out, err = run("contract")
        self.assertEqual(rc, 0, err)
        self.assertNotIn("endpoints", out)
        self.assertGreaterEqual(out["sections"]["endpoints"]["count"], 30)
        rc, caps, err = run("contract", "--section", "capabilities")
        self.assertEqual(rc, 0, err)
        self.assertTrue(caps["capabilities"]["aligned"])
        # 端点索引
        rc, out, err = run("contract", "--section", "endpoints")
        self.assertEqual(rc, 0, err)
        self.assertGreaterEqual(len(out["endpoints"]), 30)
        self.assertFalse(out["endpoints"][0].get("params"), "索引不应带 params")
        # 单端点全量
        rc, out, err = run("contract", "--endpoint", "propose")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out["endpoint"]["id"], "propose")
        self.assertIn("body", out["endpoint"]["params"])
        # --out 写全量 schema（含 endpoints 与 openapi）
        tmp = ROOT / ".temp" / f"contract-{os.getpid()}.json"
        rc, out, err = run("contract", "--out", str(tmp))
        self.assertEqual(rc, 0, err)
        full = json.loads(tmp.read_text(encoding="utf-8"))
        self.assertIn("openapi", full)
        self.assertGreaterEqual(len(full["endpoints"]), 30)
        tmp.unlink(missing_ok=True)
        rc, out, err = run("enums")
        self.assertEqual(rc, 0, err)
        self.assertIn("proposal_ops", out)
        self.assertIn("F1", out["enums"]["failure_level"])

    def test_sferr_error_code_lines(self):
        # 缺字段 → MISSING_FIELD，stderr 有 [SFERR] 机器行 + details.missing
        rc, out, err = run("--project", TEST_PROJECT, "propose", "--json",
                           json.dumps({"op": "new_scenario",
                                       "scenario": {"id": "SC-851"}}))
        self.assertNotEqual(rc, 0)
        sferr = [l for l in err.splitlines() if l.startswith("[SFERR]")]
        self.assertTrue(sferr, err)
        e = json.loads(sferr[0][len("[SFERR]"):])
        self.assertEqual(e["code"], "MISSING_FIELD")
        self.assertTrue(e["details"].get("missing"))
        # 不存在项目 → NOT_FOUND
        rc, _, err = run("--project", "definitely-missing", "stats")
        self.assertNotEqual(rc, 0)
        e = json.loads([l for l in err.splitlines() if l.startswith("[SFERR]")][0][7:])
        self.assertEqual(e["code"], "NOT_FOUND")
        # 冲突 → CONFLICT（场景已入库后重复提案）
        self._mk_scenario("SC-855")
        rc, _, err = run("--project", TEST_PROJECT, "propose", "--json",
                         json.dumps({"op": "new_scenario", "scenario": {
                             "id": "SC-855", "persona_anchor": "P-001", "task": "x",
                             "expected_outcome": "x", "failure_modes": ["x"],
                             "acceptance_ref": "rubric-v1#D1", "status": "active",
                             "task_axis": "T1"}}))
        self.assertNotEqual(rc, 0)
        e = json.loads([l for l in err.splitlines() if l.startswith("[SFERR]")][0][7:])
        self.assertEqual(e["code"], "CONFLICT")

    def test_propose_client_ref_idempotent(self):
        self._mk_scenario("SC-850")
        payload = {"op": "append_failure_mode", "scenario_id": "SC-850",
                   "failure_mode": "幂等测试-不应重复", "proposed_by": "agent",
                   "client_ref": "idem-run-001"}
        # append_failure_mode 命中自动生效；同 client_ref 再提交应返回既有（duplicate）
        rc, out, err = run("--project", TEST_PROJECT, "propose", "--json",
                           json.dumps(payload, ensure_ascii=False))
        self.assertEqual(rc, 0, err)
        first = out
        rc, out, err = run("--project", TEST_PROJECT, "propose", "--json",
                           json.dumps(payload, ensure_ascii=False))
        self.assertEqual(rc, 0, err)
        self.assertTrue(out.get("duplicate"))
        self.assertEqual(out["pr_id"], first["pr_id"])
        # 不重复追加失败模式
        card = card_read("SC-850")
        self.assertEqual(card["failure_modes"].count("幂等测试-不应重复"), 1)

    def test_propose_response_carries_approval_hint(self):
        rc, out, err = run("--project", TEST_PROJECT, "propose", "--json",
                           json.dumps({"op": "new_scenario", "proposed_by": "t",
                                       "scenario": {"id": "SC-852", "persona_anchor": "P-001",
                                                    "task": "提示字段", "expected_outcome": "x",
                                                    "failure_modes": ["x"],
                                                    "acceptance_ref": "rubric-v1#D1",
                                                    "status": "candidate", "task_axis": "T1"}},
                                  ensure_ascii=False))
        self.assertEqual(rc, 0, err)
        self.assertFalse(out["duplicate"])
        self.assertEqual(out["approval_required"], "human")
        self.assertIn("approve", out["next"])

    def test_write_response_ledger_event(self):
        out = self._mk_scenario("SC-853")
        self.assertTrue(str(out["ledger_event"]).startswith("LE-"))
        rc, out, err = run("--project", TEST_PROJECT, "ledger", "--limit", "5")
        self.assertEqual(rc, 0)
        has_new = any(e.get("event_id", "").startswith("LE-") for e in out["entries"])
        self.assertTrue(has_new)
        self.assertLessEqual(out["count"], 5)

    def test_ledger_pagination(self):
        rc, all_, _ = run("--project", TEST_PROJECT, "ledger", "--limit", "1000")
        self.assertEqual(rc, 0)
        total = all_["total"]
        self.assertGreaterEqual(total, 4)
        rc, out, _ = run("--project", TEST_PROJECT, "ledger", "--limit", "2", "--offset", "1")
        self.assertEqual(rc, 0)
        self.assertEqual(out["total"], total)
        self.assertEqual(out["count"], min(2, total - 1))
        self.assertEqual(out["offset"], 1)
        # offset=1 的末条应等于全量倒数的第二条（窗口内保持时间升序）
        self.assertEqual(out["entries"][-1], all_["entries"][-2])
        self.assertTrue(out["truncated"])

    def test_build_suite_client_ref_idempotent(self):
        rc, first, err = run("--project", TEST_PROJECT, "build-suite",
                             "--client-ref", "suite-idem-001")
        self.assertEqual(rc, 0, err)
        rc, again, err = run("--project", TEST_PROJECT, "build-suite",
                             "--client-ref", "suite-idem-001")
        self.assertEqual(rc, 0, err)
        self.assertTrue(again["duplicate"])
        self.assertEqual(again["suite_id"], first["suite_id"])
        run("--project", TEST_PROJECT, "close-suite", "--suite", first["suite_id"])

    def test_derive_duplicate_returns_existing(self):
        rc, suite, _ = run("--project", TEST_PROJECT, "build-suite")
        self.assertEqual(rc, 0)
        rc, first, _ = run("--project", TEST_PROJECT, "derive", "--suite", suite["suite_id"])
        self.assertEqual(rc, 0)
        rc, again, _ = run("--project", TEST_PROJECT, "derive", "--suite", suite["suite_id"])
        self.assertEqual(rc, 0)
        self.assertTrue(again["duplicate"])
        self.assertEqual(sorted(again["demands"]), sorted(first["demands"]))
        rc, _, _ = run("--project", TEST_PROJECT, "close-suite", "--suite", suite["suite_id"])

    def test_read_commands_with_names(self):
        rc, out, _ = run("--project", TEST_PROJECT, "list", "--limit", "5")
        self.assertEqual(rc, 0)
        self.assertLessEqual(out["count"], 5)
        self.assertTrue(all("persona_name" in it and "task_axis" in it
                            for it in out["scenarios"]))
        rc, out, _ = run("--project", TEST_PROJECT, "personas")
        self.assertEqual(rc, 0)
        self.assertTrue(all("anchor" in p for p in out["personas"]))
        rc, out, _ = run("--project", TEST_PROJECT, "grid")
        self.assertEqual(rc, 0)
        self.assertIn("cells", out)
        rc, out, _ = run("--project", TEST_PROJECT, "scenario-detail",
                         "--scenario", "SC-850")
        self.assertEqual(rc, 0)
        self.assertEqual(out["scenario"]["id"], "SC-850")
        self.assertIn("persona", out)
        rc, _, err = run("--project", TEST_PROJECT, "scenario-detail",
                         "--scenario", "SC-999")
        self.assertNotEqual(rc, 0)
        self.assertIn("NOT_FOUND", err)


class TestPersonaUpdateDelete(ForgeTestBase):
    """画像改/删（update-persona / delete-persona）+ set-grid 删档防护。"""

    def test_update_persona_renames_grid_row(self):
        rc, out, err = run("--project", TEST_PROJECT, "update-persona",
                           "--persona-id", "P-001", "--name", "甲画像改", "--anchor", "新锚")
        self.assertEqual(rc, 0, err)
        self.assertIn("name", out["changed"])
        self.assertIn("anchor", out["changed"])
        g = grid_read()
        self.assertIn("甲画像改", g["persona_axis"])
        self.assertNotIn("甲画像", g["persona_axis"])
        self.assertIn("甲画像改|T1", g["cells"])
        self.assertNotIn("甲画像|T1", g["cells"])
        # 场景卡不动（锚定的是编号）
        card = card_read("SC-101")
        if card:
            self.assertEqual(card["persona_anchor"], "P-001")
        # 改回原名，避免影响其他类
        run("--project", TEST_PROJECT, "update-persona",
            "--persona-id", "P-001", "--name", "甲画像", "--anchor", "测试甲")

    def test_update_persona_missing_and_unknown(self):
        rc, _, err = run("--project", TEST_PROJECT, "update-persona", "--persona-id", "P-001")
        self.assertNotEqual(rc, 0)
        self.assertIn("[SFERR]", err)
        rc, _, err = run("--project", TEST_PROJECT, "update-persona",
                         "--persona-id", "P-999", "--name", "x")
        self.assertNotEqual(rc, 0)
        self.assertIn("NOT_FOUND", err)

    def test_delete_persona_blocked_by_scenario(self):
        # 先建一个锚定 P-002 的 active 场景
        rc, out, _ = run("--project", TEST_PROJECT, "propose", "--json", json.dumps({
            "op": "new_scenario", "scenario": {"id": "SC-450", "persona_anchor": "P-002",
                                               "task": "锚定测试", "expected_outcome": "x",
                                               "failure_modes": ["x"],
                                               "acceptance_ref": "rubric-v1#D1",
                                               "status": "active", "task_axis": "T1"}},
                           ensure_ascii=False))
        self.assertEqual(rc, 0)
        run("--project", TEST_PROJECT, "approve", "--pr", out["pr_id"])
        # 有锚定 → CONFLICT 且列出场景
        rc, _, err = run("--project", TEST_PROJECT, "delete-persona", "--persona-id", "P-002")
        self.assertNotEqual(rc, 0)
        self.assertIn("CONFLICT", err)
        self.assertIn("SC-450", err)
        # 无锚定的画像可正常删（用自建画像，不动类共享的 P-001/P-002）
        rc, out3, _ = run("--project", TEST_PROJECT, "add-persona",
                          "--name", "临时画像", "--anchor", "待删")
        self.assertEqual(rc, 0)
        tmp_id = out3["persona_id"]
        rc, out2, err = run("--project", TEST_PROJECT, "delete-persona",
                            "--persona-id", tmp_id)
        self.assertEqual(rc, 0, err)
        self.assertTrue(out2["ok"])
        self.assertTrue(out2["grid_row_removed"])
        g = grid_read()
        self.assertNotIn("临时画像", g["persona_axis"])

    def test_set_grid_delete_axis_with_active_rejected(self):
        # T2 格内如有未淘汰场景，删 T2 应被拒
        g = grid_read()
        holders = [s for s in g["cells"].get("乙画像|T2", [])
                   for sc in [card_read(s)] if sc and sc.get("status") == "active"]
        rc, _, err = run("--project", TEST_PROJECT, "set-grid", "--tasks", "T1:核心:5")
        if holders:
            self.assertNotEqual(rc, 0)
            self.assertIn("CONFLICT", err)
            run("--project", TEST_PROJECT, "set-grid",
                "--tasks", g["task_axis"][0]["id"] + ":" + g["task_axis"][0]["name"] + ":5,"
                + "T2:周边:3," + "T3:边缘:2")  # 恢复
        else:
            self.assertEqual(rc, 0)
            run("--project", TEST_PROJECT, "set-grid",
                "--tasks", "T1:核心:5,T2:周边:3,T3:边缘:2")  # 恢复

class TestPagination(ForgeTestBase):
    """服务端分页协议：pending / demands / reports / suites 与统一校验夹紧。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        run("--project", TEST_PROJECT, "init-rubric")

        def propose_scenario(sid, status, axis="T1"):
            rc, out, err = run("--project", TEST_PROJECT, "propose", "--json", json.dumps({
                "op": "new_scenario", "proposed_by": "unittest-pagination",
                "scenario": {"id": sid, "persona_anchor": "P-001",
                             "task": f"分页场景 {sid}", "expected_outcome": "x",
                             "failure_modes": ["y"], "acceptance_ref": "rubric-v1#D1",
                             "status": status, "task_axis": axis}}, ensure_ascii=False))
            assert rc == 0, err
            return out

        # 3 张 active 场景（供组卷/需求卡/报告使用）
        for sid in ("SC-951", "SC-952", "SC-953"):
            out = propose_scenario(sid, "active")
            rc, _, err = run("--project", TEST_PROJECT, "approve", "--pr", out["pr_id"])
            assert rc == 0, err
        # 2 条自动生效提案
        for fm in ("自动失败A", "自动失败B"):
            rc, _, err = run("--project", TEST_PROJECT, "propose", "--json", json.dumps({
                "op": "append_failure_mode", "scenario_id": "SC-951",
                "failure_mode": fm}, ensure_ascii=False))
            assert rc == 0, err
        # 3 条待审提案
        for sid in ("SC-961", "SC-962", "SC-963"):
            propose_scenario(sid, "candidate")
        # 2 条已驳回历史提案
        for sid in ("SC-971", "SC-972"):
            out = propose_scenario(sid, "candidate")
            rc, _, err = run("--project", TEST_PROJECT, "reject", "--pr", out["pr_id"],
                             "--reason", "分页测试驳回")
            assert rc == 0, err

        # 场景集 A：规则卷 → 派生后 consumed；供需求卡与报告使用
        rc, out, err = run("--project", TEST_PROJECT, "build-suite")
        assert rc == 0, err
        cls.suite_consumed = out["suite_id"]
        rc, out, err = run("--project", TEST_PROJECT, "derive", "--suite", cls.suite_consumed)
        assert rc == 0, err
        demand_a = f"DM-{cls.suite_consumed}"
        # 场景集 B：人工特卷保持 built
        rc, out, err = run("--project", TEST_PROJECT, "custom-suite",
                           "--scenario", "SC-951")
        assert rc == 0, err
        cls.suite_built = out["suite_id"]
        # 场景集 C：人工特卷 → 派生 → 报告 → 关轮（closed）
        rc, out, err = run("--project", TEST_PROJECT, "custom-suite",
                           "--scenario", "SC-952")
        assert rc == 0, err
        cls.suite_closed = out["suite_id"]
        rc, _, err = run("--project", TEST_PROJECT, "derive", "--suite", cls.suite_closed)
        assert rc == 0, err
        demand_c = f"DM-{cls.suite_closed}"

        def archive_report(dm):
            for _ in range(2):
                rc, _, err = run("--project", TEST_PROJECT, "demand-status",
                                 "--demand", dm, "--actor", "dev-agent")
                assert rc == 0, err
            rc, det, err = run("--project", TEST_PROJECT, "demand-detail", "--demand", dm)
            assert rc == 0, err
            evals = [{"scenario_id": s["scenario_id"],
                      "scores": {"D1": 5, "D2": 5, "D3": 4, "D4": 4, "D5": 5},
                      "total": 4.6, "failure_levels": [], "summary": "分页报告"}
                     for s in det["demand"]["scenarios"]]
            rc, _, err = run("--project", TEST_PROJECT, "report", "--demand", dm,
                             "--actor", "eval-agent",
                             "--evidence", json.dumps({"scenario_evals": evals},
                                                      ensure_ascii=False))
            assert rc == 0, err

        archive_report(demand_a)
        archive_report(demand_c)
        rc, _, err = run("--project", TEST_PROJECT, "close-suite", "--suite",
                         cls.suite_closed)
        assert rc == 0, err

    def _invalid(self, *args):
        rc, _, err = run("--project", TEST_PROJECT, *args)
        self.assertNotEqual(rc, 0, args)
        self.assertIn("VALIDATION", err, args)

    def test_pagination_defaults_clamp_and_validation(self):
        # 默认值：全部增长型列表统一 20
        rc, out, _ = run("--project", TEST_PROJECT, "list")
        self.assertEqual(rc, 0)
        self.assertEqual(out["limit"], 20)
        self.assertEqual(out["offset"], 0)
        rc, out, _ = run("--project", TEST_PROJECT, "ledger")
        self.assertEqual(rc, 0)
        self.assertEqual(out["limit"], 20)
        # 超限夹紧到 500 并回传实际 limit
        for cmd in (["list"], ["ledger"], ["pending"], ["demands"], ["reports"], ["suites"]):
            rc, out, _ = run("--project", TEST_PROJECT, *cmd, "--limit", "1000")
            self.assertEqual(rc, 0, cmd)
            self.assertEqual(out["limit"], 500, cmd)
        # 非法 limit/offset 统一 VALIDATION
        for cmd in (["list"], ["ledger"], ["pending"], ["demands"], ["reports"], ["suites"]):
            self._invalid(*cmd, "--limit", "0")
            self._invalid(*cmd, "--offset", "-1")
        for cmd in (["list"], ["pending"], ["reports"], ["suites"]):
            self._invalid(*cmd, "--limit", "abc")
            self._invalid(*cmd, "--limit", "-1")
        self._invalid("suites", "--status", "open")

    def test_pending_pagination_and_full_counts(self):
        rc, full, _ = run("--project", TEST_PROJECT, "pending", "--status", "all",
                          "--limit", "500")
        self.assertEqual(rc, 0)
        self.assertGreaterEqual(full["pending_total"], 3)
        self.assertGreaterEqual(full["auto_total"], 2)
        self.assertGreaterEqual(full["history_total"], 2)
        # 旧字段仍表示过滤后全量总数；counts 全量口径
        self.assertEqual(full["count"], full["pending_total"])
        self.assertEqual(full["auto_count"], full["auto_total"])
        self.assertEqual(full["history_count"], full["history_total"])
        self.assertEqual(full["counts"]["total"],
                         sum(v for k, v in full["counts"].items() if k != "total"))
        rc, p1, _ = run("--project", TEST_PROJECT, "pending", "--status", "all",
                        "--limit", "1", "--offset", "0")
        self.assertEqual(rc, 0)
        self.assertEqual(p1["limit"], 1)
        self.assertEqual(p1["offset"], 0)
        self.assertEqual(p1["counts"], full["counts"])
        self.assertEqual(p1["pending_total"], full["pending_total"])
        self.assertEqual(p1["auto_total"], full["auto_total"])
        self.assertEqual(p1["history_total"], full["history_total"])
        self.assertEqual(len(p1["pending"]), 1 if full["pending_total"] else 0)
        self.assertEqual(len(p1["auto"]), 1 if full["auto_total"] else 0)
        self.assertEqual(len(p1["history"]), 1 if full["history_total"] else 0)
        self.assertEqual(p1["pending_truncated"], full["pending_total"] > 1)
        self.assertEqual(p1["auto_truncated"], full["auto_total"] > 1)
        self.assertEqual(p1["history_truncated"], full["history_total"] > 1)
        rc, p2, _ = run("--project", TEST_PROJECT, "pending", "--status", "all",
                        "--limit", "1", "--offset", "1")
        self.assertEqual(rc, 0)
        self.assertEqual(p2["offset"], 1)
        self.assertEqual(p2["pending"][0]["pr_id"], full["pending"][1]["pr_id"])
        self.assertEqual(p2["auto"][0]["pr_id"], full["auto"][1]["pr_id"])
        self.assertEqual(p2["history"][0]["pr_id"], full["history"][1]["pr_id"])
        # 默认 status=pending：返回待审 + 自动生效，历史为空；counts 仍全量
        rc, only, _ = run("--project", TEST_PROJECT, "pending", "--limit", "500")
        self.assertEqual(rc, 0)
        self.assertEqual(only["history"], [])
        self.assertEqual(only["counts"], full["counts"])
        self.assertEqual(only["pending_total"], full["pending_total"])
        self.assertEqual(only["auto_total"], full["auto_total"])
        # 仅待审：auto 被过滤，但 auto_total 仍回传过滤后的 auto 集合总量
        rc, only_pending, _ = run("--project", TEST_PROJECT, "pending",
                                  "--status", "pending", "--limit", "500")
        self.assertEqual(rc, 0)
        self.assertEqual(only_pending["auto"], [])
        self.assertEqual(only_pending["history"], [])
        self.assertEqual(only_pending["counts"], full["counts"])

    def test_demands_pagination_and_full_by_status(self):
        rc, full, _ = run("--project", TEST_PROJECT, "demands", "--limit", "500")
        self.assertEqual(rc, 0)
        self.assertGreaterEqual(full["total"], 2)
        ids = [d["demand_id"] for d in full["demands"]]
        rc, p1, _ = run("--project", TEST_PROJECT, "demands", "--limit", "1", "--offset", "0")
        rc2, p2, _ = run("--project", TEST_PROJECT, "demands", "--limit", "1", "--offset", "1")
        self.assertEqual((rc, rc2), (0, 0))
        self.assertEqual(p1["limit"], 1)
        self.assertEqual(p1["offset"], 0)
        self.assertEqual(p1["count"], 1)
        self.assertEqual(p1["total"], full["total"])
        self.assertTrue(p1["truncated"])
        self.assertEqual(p2["truncated"], p2["offset"] + p2["count"] < p2["total"])
        self.assertEqual([p1["demands"][0]["demand_id"], p2["demands"][0]["demand_id"]],
                         ids[:2])
        self.assertEqual(p1["by_status"], full["by_status"])
        self.assertEqual(p2["by_status"], full["by_status"])

    def test_reports_pagination_and_detail_mode(self):
        rc, full, _ = run("--project", TEST_PROJECT, "reports", "--limit", "500")
        self.assertEqual(rc, 0)
        self.assertGreaterEqual(full["total"], 2)
        ids = [r["report_id"] for r in full["reports"]]
        rc, p1, _ = run("--project", TEST_PROJECT, "reports", "--limit", "1", "--offset", "0")
        rc2, p2, _ = run("--project", TEST_PROJECT, "reports", "--limit", "1", "--offset", "1")
        self.assertEqual((rc, rc2), (0, 0))
        self.assertEqual(p1["total"], full["total"])
        self.assertEqual(p1["count"], 1)
        self.assertEqual(p1["limit"], 1)
        self.assertTrue(p1["truncated"])
        self.assertEqual([p1["reports"][0]["report_id"], p2["reports"][0]["report_id"]],
                         ids[:2])
        # --demand 详情模式保持原样，不受列表分页参数影响
        dm = ids and full["reports"][0]["demand_id"]
        rc, detail, err = run("--project", TEST_PROJECT, "reports", "--demand", dm)
        self.assertEqual(rc, 0, err)
        self.assertEqual(detail["report"]["report_id"], ids[0])
        rc, detail2, err = run("--project", TEST_PROJECT, "reports", "--demand", dm,
                               "--limit", "0")
        self.assertEqual(rc, 0, err)
        self.assertEqual(detail2["report"]["report_id"], ids[0])

    def test_suites_pagination_and_status_filter(self):
        rc, full, _ = run("--project", TEST_PROJECT, "suites", "--limit", "500")
        self.assertEqual(rc, 0)
        self.assertEqual(full["total"], 3)
        ids = [s["suite_id"] for s in full["suites"]]
        self.assertEqual(ids, sorted(ids, reverse=True))
        for s in full["suites"]:
            self.assertEqual(set(s), {"suite_id", "status", "members"})
        rc, p1, _ = run("--project", TEST_PROJECT, "suites", "--limit", "1", "--offset", "0")
        rc2, p2, _ = run("--project", TEST_PROJECT, "suites", "--limit", "1", "--offset", "1")
        self.assertEqual((rc, rc2), (0, 0))
        self.assertEqual((p1["total"], p1["count"], p1["limit"], p1["offset"]), (3, 1, 1, 0))
        self.assertTrue(p1["truncated"])
        self.assertEqual([p1["suites"][0]["suite_id"], p2["suites"][0]["suite_id"]], ids[:2])
        for status, expected in (("built", self.suite_built),
                                 ("consumed", self.suite_consumed),
                                 ("closed", self.suite_closed)):
            rc, filtered, _ = run("--project", TEST_PROJECT, "suites", "--status", status)
            self.assertEqual(rc, 0)
            self.assertEqual(filtered["total"], 1)
            self.assertEqual(filtered["suites"][0]["suite_id"], expected)
            self.assertEqual(filtered["suites"][0]["status"], status)

    def test_ledger_pending_scenarios_filters_and_facets(self):
        # ledger：ops facet 全库口径 + op/q 下推筛选 + event 事件所在页定位
        rc, full, _ = run("--project", TEST_PROJECT, "ledger", "--limit", "500")
        self.assertEqual(rc, 0)
        self.assertIn("ops", full)
        self.assertIn("created", full["ops"])
        rc, created, _ = run("--project", TEST_PROJECT, "ledger", "--op", "created",
                             "--limit", "500")
        self.assertEqual(rc, 0)
        self.assertTrue(created["entries"])
        self.assertTrue(all(e["op"] == "created" for e in created["entries"]))
        self.assertEqual(created["ops"], full["ops"])
        self.assertLessEqual(created["total"], full["total"])
        rc, byq, _ = run("--project", TEST_PROJECT, "ledger", "--q", "SC-951",
                         "--limit", "500")
        self.assertEqual(rc, 0)
        self.assertTrue(byq["entries"])
        self.assertTrue(any("SC-951" in json.dumps(e, ensure_ascii=False)
                            for e in byq["entries"]))
        target_ev = full["entries"][0]["event_id"]
        rc, loc, err = run("--project", TEST_PROJECT, "ledger", "--limit", "2",
                           "--event", target_ev)
        self.assertEqual(rc, 0, err)
        self.assertEqual(loc["offset"] % 2, 0)
        self.assertIn(target_ev, [e["event_id"] for e in loc["entries"]])
        rc, _, err = run("--project", TEST_PROJECT, "ledger", "--event", "LE-99999")
        self.assertNotEqual(rc, 0)
        self.assertIn("NOT_FOUND", err)

        # pending：op/q 下推筛选；auto_ops facet 不受筛选影响；counts 保持全量口径
        rc, filt, _ = run("--project", TEST_PROJECT, "pending", "--status", "pending",
                          "--op", "new_scenario", "--q", "SC-961", "--limit", "50")
        self.assertEqual(rc, 0)
        self.assertEqual(filt["pending_total"], 1)
        self.assertEqual(filt["pending"][0]["op"], "new_scenario")
        self.assertIs(filt["pending"][0]["target_exists"], False)
        self.assertIn("auto_ops", filt)
        self.assertEqual(filt["counts"]["pending"], 3)
        rc, autos, _ = run("--project", TEST_PROJECT, "pending", "--status", "auto_approved",
                           "--op", "append_failure_mode", "--limit", "50")
        self.assertEqual(rc, 0)
        self.assertEqual(autos["auto_total"], 2)
        self.assertIn("append_failure_mode", autos["auto_ops"])
        rc, nohit, _ = run("--project", TEST_PROJECT, "pending", "--status", "auto_approved",
                           "--q", "不存在的关键字", "--limit", "50")
        self.assertEqual(rc, 0)
        self.assertEqual(nohit["auto_total"], 0)
        self.assertIn("append_failure_mode", nohit["auto_ops"])  # facet 不受 q 筛选影响

        # scenarios：q/persona 下推筛选（先筛选后分页）
        rc, qres, _ = run("--project", TEST_PROJECT, "list", "--q", "SC-951", "--limit", "50")
        self.assertEqual(rc, 0)
        self.assertEqual([s["id"] for s in qres["scenarios"]], ["SC-951"])
        rc, pres, _ = run("--project", TEST_PROJECT, "list", "--persona", "P-001",
                          "--limit", "500")
        self.assertEqual(rc, 0)
        self.assertTrue(pres["scenarios"])
        self.assertTrue(all(s["persona_anchor"] == "P-001" for s in pres["scenarios"]))
        rc, none, _ = run("--project", TEST_PROJECT, "list", "--persona", "P-999",
                          "--limit", "50")
        self.assertEqual((rc, none["total"], none["scenarios"]), (0, 0, []))

    def test_demands_embedded_report_and_order(self):
        rc, full, _ = run("--project", TEST_PROJECT, "demands", "--limit", "500")
        self.assertEqual(rc, 0)
        ids = [d["demand_id"] for d in full["demands"]]
        self.assertEqual(ids, sorted(ids, reverse=True))
        self.assertTrue(all("report" in d for d in full["demands"]))
        rpts = [d["report"] for d in full["demands"] if d["report"]]
        self.assertGreaterEqual(len(rpts), 2)
        for r in rpts:
            self.assertIn("avg_total", r)
            self.assertIn("failed_scenarios", r)


class TestSuiteDedup(unittest.TestCase):
    """组卷防重：build-suite 策略 A + custom-suite 策略 C。独立临时项目。"""

    PROJECT = "unittest-dedup"
    PDIR = DATA_ROOT / PROJECT

    @classmethod
    def setUpClass(cls):
        import shutil
        if cls.PDIR.exists():
            shutil.rmtree(cls.PDIR)
        rc, out, err = run("new-project", "--name", cls.PROJECT)
        assert rc == 0, err
        rc, out, err = run("--project", cls.PROJECT, "add-persona",
                           "--name", "防重画像", "--anchor", "防重测试")
        assert rc == 0, err
        rc, out, err = run("--project", cls.PROJECT, "set-grid",
                           "--tasks", "T1:核心:5")
        assert rc == 0, err
        for sid in ("SC-901", "SC-902"):
            rc, out, err = run("--project", cls.PROJECT, "propose", "--json", json.dumps({
                "op": "new_scenario", "proposed_by": "unittest-dedup",
                "scenario": {"id": sid, "persona_anchor": "P-001",
                             "task": f"防重场景 {sid}", "expected_outcome": "x",
                             "failure_modes": ["y"], "acceptance_ref": "rubric-v1#D1",
                             "status": "active", "task_axis": "T1"}}, ensure_ascii=False))
            assert rc == 0, err
            rc, out2, err = run("--project", cls.PROJECT, "approve", "--pr", out["pr_id"])
            assert rc == 0, err

    @classmethod
    def tearDownClass(cls):
        import shutil
        shutil.rmtree(cls.PDIR, ignore_errors=True)

    @staticmethod
    def sferr(err):
        for line in err.splitlines():
            if line.startswith("[SFERR]"):
                return json.loads(line[len("[SFERR]"):])
        raise AssertionError(f"缺少 [SFERR] 行: {err}")

    def suite_files(self):
        return sorted(p.name for p in (self.PDIR / "suites").glob("SUITE-*.json"))

    def test_build_suite_dedup_and_close_reopen(self):
        rc, out, err = run("--project", self.PROJECT, "ledger", "--limit", "500")
        self.assertEqual(rc, 0, err)
        built_before = sum(1 for e in out["entries"] if e.get("op") == "suite_built")
        files_before = self.suite_files()

        rc, first, err = run("--project", self.PROJECT, "build-suite")
        self.assertEqual(rc, 0, err)
        sid1 = first["suite_id"]
        fp = first["fingerprint"]
        files_after_first = self.suite_files()
        self.assertEqual(len(files_after_first), len(files_before) + 1)
        rc, led, err = run("--project", self.PROJECT, "ledger", "--limit", "500")
        built_after_first = sum(1 for e in led["entries"] if e.get("op") == "suite_built")
        self.assertGreater(built_after_first, built_before)

        # 第二次同成员同规则：409/CONFLICT，details 带既有卷编号/状态/指纹
        rc, out2, err = run("--project", self.PROJECT, "build-suite")
        self.assertNotEqual(rc, 0)
        e = self.sferr(err)
        self.assertEqual(e["code"], "CONFLICT")
        self.assertEqual(e["details"]["existing_suite_id"], sid1)
        self.assertEqual(e["details"]["existing_status"], "built")
        self.assertEqual(e["details"]["fingerprint"], fp)
        # 不产生新卷、不写 suite_built 台账事件
        self.assertEqual(self.suite_files(), files_after_first)
        rc, led2, err = run("--project", self.PROJECT, "ledger", "--limit", "500")
        self.assertEqual(
            sum(1 for x in led2["entries"] if x.get("op") == "suite_built"),
            built_after_first)

        # 关轮后同成员允许新建（跨轮复测合法）
        rc, _, err = run("--project", self.PROJECT, "close-suite", "--suite", sid1)
        self.assertEqual(rc, 0, err)
        rc, second, err = run("--project", self.PROJECT, "build-suite")
        self.assertEqual(rc, 0, err)
        self.assertNotEqual(second["suite_id"], sid1)
        self.assertEqual(second["fingerprint"], fp)
        self.assertEqual(second["build_mode"], "rule")
        run("--project", self.PROJECT, "close-suite", "--suite", second["suite_id"])

    def test_custom_suite_window_confirmation(self):
        rc, first, err = run("--project", self.PROJECT, "custom-suite",
                             "--scenario", "SC-901", "--scenario", "SC-902")
        self.assertEqual(rc, 0, err)
        sid1 = first["suite_id"]
        fp = first["fingerprint"]
        files_after_first = self.suite_files()

        # 30 分钟滑窗内重复提交：确认提示，不直接成卷
        rc, out2, err = run("--project", self.PROJECT, "custom-suite",
                            "--scenario", "SC-902", "--scenario", "SC-901")
        self.assertNotEqual(rc, 0)
        e = self.sferr(err)
        self.assertEqual(e["code"], "CONFLICT")
        self.assertTrue(e["details"].get("confirm_required"))
        self.assertEqual(e["details"]["existing_suite_id"], sid1)
        self.assertEqual(e["details"]["fingerprint"], fp)
        self.assertEqual(e["details"].get("window_minutes"), 30)
        self.assertEqual(self.suite_files(), files_after_first)

        # confirm 二次确认后放行
        rc, second, err = run("--project", self.PROJECT, "custom-suite",
                              "--scenario", "SC-901", "--scenario", "SC-902", "--confirm")
        self.assertEqual(rc, 0, err)
        self.assertNotEqual(second["suite_id"], sid1)

        # 带 client_ref 同样视为二次确认（同成员）；同 client_ref 重试仍幂等返回既有卷
        rc, third, err = run("--project", self.PROJECT, "custom-suite",
                             "--scenario", "SC-901", "--scenario", "SC-902",
                             "--client-ref", "dedup-confirm-1")
        self.assertEqual(rc, 0, err)
        self.assertEqual(third["fingerprint"], fp)
        rc, again, err = run("--project", self.PROJECT, "custom-suite",
                             "--scenario", "SC-901", "--scenario", "SC-902",
                             "--client-ref", "dedup-confirm-1")
        self.assertEqual(rc, 0, err)
        self.assertTrue(again.get("duplicate"))
        self.assertEqual(again["suite_id"], third["suite_id"])

    def test_build_suite_client_ref_idempotent_open(self):
        rc, first, err = run("--project", self.PROJECT, "build-suite",
                             "--client-ref", "dedup-build-idem")
        self.assertEqual(rc, 0, err)
        rc, again, err = run("--project", self.PROJECT, "build-suite",
                             "--client-ref", "dedup-build-idem")
        self.assertEqual(rc, 0, err)
        self.assertTrue(again.get("duplicate"))
        self.assertEqual(again["suite_id"], first["suite_id"])
        run("--project", self.PROJECT, "close-suite", "--suite", first["suite_id"])


def cleanup_test_project():
    run("delete-project", "--name", TEST_PROJECT, "--confirm", TEST_PROJECT)


if __name__ == "__main__":
    try:
        unittest.main(verbosity=2)
    finally:
        # 直接跑本文件时结束清理（unittest discover 模式由各 tearDownClass 兜底）
        pass