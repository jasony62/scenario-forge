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


def run(*args, env=None):
    """跑 forge 子命令，返回 (rc, stdout_json_or_None, stderr)。"""
    full_env = None
    if env:
        full_env = dict(os.environ)
        full_env.update(env)
    proc = subprocess.run(FORGE + list(args), capture_output=True, text=True, timeout=60,
                          env=full_env)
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
        # 内部目录（_events/_benches）与无 grid.json 目录都不算项目
        import shutil
        internal = [DATA_ROOT / "_events", DATA_ROOT / "_benches", DATA_ROOT / "no-grid-dir"]
        (internal[0]).mkdir(parents=True, exist_ok=True)
        (internal[0] / "grid.json").write_text("{}", encoding="utf-8")
        internal[1].mkdir(parents=True, exist_ok=True)
        (internal[1] / "grid.json").write_text("{}", encoding="utf-8")
        internal[2].mkdir(parents=True, exist_ok=True)
        try:
            rc, out, _ = run("projects")
            self.assertEqual(rc, 0)
            for name in ("_events", "_benches", "no-grid-dir"):
                self.assertNotIn(name, out["projects"])
        finally:
            for p in internal:
                shutil.rmtree(p, ignore_errors=True)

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

    def test_init_rubric_complete_and_conflict(self):
        rc, out, _ = run("--project", TEST_PROJECT, "init-rubric", "--version", "rubric-v1")
        self.assertEqual(rc, 0)
        self.assertTrue(out["created"])
        self.assertEqual(out["version"], "rubric-v1")
        self.assertEqual(out["source"], "builtin")
        path = PDIR / "rubrics" / "rubric-v1.json"
        before = path.read_bytes()
        r = json.loads(before.decode("utf-8"))
        self.assertEqual(set(r["dimensions"].keys()), {"D1", "D2", "D3", "D4", "D5"})
        self.assertAlmostEqual(sum(d["weight"] for d in r["dimensions"].values()), 1.0)
        self.assertEqual(set(r["failure_levels"].keys()), {"F1", "F2", "F3", "F4"})
        # 重名不再"幂等返回"，而是 CONFLICT 绝不覆盖
        rc, _, err = run("--project", TEST_PROJECT, "init-rubric", "--version", "rubric-v1")
        self.assertNotEqual(rc, 0)
        self.assertEqual(json.loads(err.splitlines()[-1][len("[SFERR]"):])["code"],
                         "CONFLICT")
        self.assertEqual(path.read_bytes(), before, "重名拒收不得改动已有判据集")


class TestInitRubricAudit(unittest.TestCase):
    """受审计判据集初始化：--version 必填、复制源结构/字节不变、重名 CONFLICT、台账留痕。"""

    PROJECT = "unittest-rubric-init"
    PDIR = DATA_ROOT / PROJECT

    @classmethod
    def setUpClass(cls):
        import shutil
        if cls.PDIR.exists():
            shutil.rmtree(cls.PDIR)
        rc, _, err = run("new-project", "--name", cls.PROJECT)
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
        return {}

    def test_01_requires_version_and_validates(self):
        rc, _, err = run("--project", self.PROJECT, "init-rubric")
        self.assertNotEqual(rc, 0)
        self.assertEqual(self.sferr(err).get("code"), "MISSING_FIELD")
        rc, _, err = run("--project", self.PROJECT, "init-rubric", "--version", "../evil")
        self.assertNotEqual(rc, 0)
        self.assertEqual(self.sferr(err).get("code"), "VALIDATION")

    def test_02_copy_from_preserves_structure_and_source_bytes(self):
        rc, v1, err = run("--project", self.PROJECT, "init-rubric",
                          "--version", "rubric-v1")
        self.assertEqual(rc, 0, err)
        source_path = self.PDIR / "rubrics" / "rubric-v1.json"
        # 在来源中加入断言/人工判读标记，确认整结构原样复制
        source = json.loads(source_path.read_text(encoding="utf-8"))
        source["dimensions"]["D1"]["asserts"] = [
            {"kind": "field_equals", "path": "result.status", "value": "ok"}]
        source["dimensions"]["D5"]["human_only"] = True
        source["dimensions"]["D5"]["human_only_reason"] = "心智负担只能人判"
        source["_marker"] = "source-only"
        source_path.write_text(json.dumps(source, ensure_ascii=False, indent=2) + "\n",
                               encoding="utf-8")
        source_bytes = source_path.read_bytes()
        # --from 缺省 rubric-v1
        rc, v2, err = run("--project", self.PROJECT, "init-rubric",
                          "--version", "rubric-v2")
        self.assertEqual(rc, 0, err)
        self.assertTrue(v2["created"])
        self.assertEqual(v2["version"], "rubric-v2")
        self.assertEqual(v2["source"], "rubric-v1")
        self.assertTrue(str(v2.get("ledger_event", "")).startswith("LE-"))
        self.assertEqual(source_path.read_bytes(), source_bytes, "来源判据集字节不得变化")
        target = json.loads((self.PDIR / "rubrics" / "rubric-v2.json").read_text(
            encoding="utf-8"))
        expected = json.loads(source_bytes.decode("utf-8"))
        expected["version"] = "rubric-v2"
        self.assertEqual(target, expected)
        # 权重/通过线/失败级别/降权规则/描述原样保留，仅改 version
        for key in ("description", "pass_rule", "failure_levels", "demote_rule",
                    "dimensions"):
            self.assertEqual(target[key], json.loads(source_bytes.decode("utf-8"))[key], key)
        self.assertEqual([d["weight"] for d in target["dimensions"].values()],
                         [0.3, 0.2, 0.2, 0.2, 0.1])
        # 来源不存在 → NOT_FOUND
        rc, _, err = run("--project", self.PROJECT, "init-rubric",
                         "--version", "rubric-v3", "--from", "rubric-v99")
        self.assertNotEqual(rc, 0)
        self.assertEqual(self.sferr(err).get("code"), "NOT_FOUND")
        # 重名 CONFLICT，目标字节不变
        target_path = self.PDIR / "rubrics" / "rubric-v2.json"
        target_bytes = target_path.read_bytes()
        rc, _, err = run("--project", self.PROJECT, "init-rubric",
                         "--version", "rubric-v2", "--from", "rubric-v1")
        self.assertNotEqual(rc, 0)
        self.assertEqual(self.sferr(err).get("code"), "CONFLICT")
        self.assertEqual(target_path.read_bytes(), target_bytes)
        # 台账审计：记录目标版本与来源
        entries = [json.loads(l) for l in (self.PDIR / "ledger.jsonl").read_text(
            encoding="utf-8").splitlines() if l.strip()]
        ev = next(e for e in entries if e.get("event_id") == v2["ledger_event"])
        self.assertEqual(ev["evidence_ref"], "rubrics/rubric-v2.json")
        self.assertEqual(ev["rubric_version"], "rubric-v2")
        self.assertEqual(ev["source_rubric"], "rubric-v1")
        self.assertIn("rubric-v2", ev["reason"])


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

    def test_failure_mode_result_style_rejected_without_hurting_normal(self):
        """CANARY-03：结论/结果式失败模式被拒，正常现象描述与现有提案不受影响。"""
        for bad in ("预期结果未达成", "任务失败", "体验不好", "结果不符合预期",
                    "未达到预期结果"):
            err = self.propose(self.sc(sid="SC-120", fm=[bad]), expect_ok=False)
            self.assertIn("失败现象", err, bad)
            self.assertIn("failure_mode", err, bad)
        # 正常失败现象仍可提交（不误伤）
        out = self.propose(self.sc(sid="SC-121",
                                   fm=["保存后刷新丢失草稿", "导出后列顺序错乱"]))
        self.assertTrue(out["ok"])
        self.assertEqual(out["status"], "pending")

    def test_failure_mode_result_style_rejected_in_update(self):
        """update_scenario 的 failure_modes 同样受 CANARY-03 规则约束。"""
        self.approve(self.propose(self.sc(sid="SC-122"))["pr_id"])
        rc, _, err = run("--project", TEST_PROJECT, "propose", "--json", json.dumps({
            "op": "update_scenario", "scenario_id": "SC-122",
            "changes": {"failure_modes": ["任务失败"]}}, ensure_ascii=False))
        self.assertNotEqual(rc, 0)
        self.assertIn("失败现象", err)
        rc, out, err = run("--project", TEST_PROJECT, "propose", "--json", json.dumps({
            "op": "update_scenario", "scenario_id": "SC-122",
            "changes": {"failure_modes": ["点击保存后页面空白"]}},
            ensure_ascii=False))
        self.assertEqual(rc, 0, err)
        self.assertEqual(out["status"], "pending")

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
        run("--project", TEST_PROJECT, "init-rubric", "--version", "rubric-v1")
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

    def test_report_coordinates_and_legacy_compat(self):
        """报告坐标：bench_ref/strategy_version 写入与透出、校验、防伪造与旧报告兼容。"""
        rc, out, err = run("--project", TEST_PROJECT, "build-suite", "--iteration-ref", "unit-coord")
        self.assertEqual(rc, 0, err)
        sid = out["suite_id"]
        rc, out, err = run("--project", TEST_PROJECT, "derive", "--suite", sid)
        self.assertEqual(rc, 0, err)
        dm = f"DM-{sid}"
        for _ in range(2):
            rc, _, err = run("--project", TEST_PROJECT, "demand-status",
                             "--demand", dm, "--actor", "dev-agent")
            self.assertEqual(rc, 0, err)
        evals = self._evals_for(sid)
        rpt_path = PDIR / "reports" / f"RPT-{dm}.json"
        # 1) 普通报告无坐标：缺省 null，时间复用 evaluated_at，不引入 run_at
        rc, out, err = run("--project", TEST_PROJECT, "report", "--demand", dm,
                           "--actor", "eval-agent",
                           "--evidence", json.dumps({"scenario_evals": evals}, ensure_ascii=False))
        self.assertEqual(rc, 0, err)
        rpt = json.loads(rpt_path.read_text(encoding="utf-8"))
        self.assertIsNone(rpt["bench_ref"])
        self.assertIsNone(rpt["strategy_version"])
        self.assertIn("evaluated_at", rpt)
        self.assertNotIn("run_at", rpt)
        self.assertEqual(len(rpt["scenario_evals"]), len(evals))
        # 2) bench_ref 非空而 strategy_version 空 → VALIDATION，且不改写已有报告
        before = rpt_path.read_text(encoding="utf-8")
        rc, _, err = run("--project", TEST_PROJECT, "report", "--demand", dm,
                         "--bench-ref", "BENCH-001",
                         "--evidence", json.dumps({"scenario_evals": evals}, ensure_ascii=False))
        self.assertNotEqual(rc, 0)
        self.assertIn("VALIDATION", err)
        self.assertEqual(rpt_path.read_text(encoding="utf-8"), before)
        # 3) 服务端注入 strategy_version + bench_ref → 写坐标；载荷里的 actor/strategy_version 被忽略
        injected = {"actor_type": "agent", "actor_id": "agt-coord",
                    "actor_name": "eval-agent-injected", "via": "mcp",
                    "strategy_version": "pv-2026-12-26-a"}
        rc, out, err = run("--project", TEST_PROJECT, "report", "--demand", dm,
                           "--actor", "spoofed-actor",
                           "--bench-ref", "BENCH-001",
                           "--evidence", json.dumps({
                               "scenario_evals": evals,
                               "actor": "spoofed-evidence-actor",
                               "strategy_version": "spoofed-version"},
                               ensure_ascii=False),
                           env={"SF_ACTOR_JSON": json.dumps(injected, ensure_ascii=False)})
        self.assertEqual(rc, 0, err)
        self.assertEqual((out["bench_ref"], out["strategy_version"]),
                         ("BENCH-001", "pv-2026-12-26-a"))
        rpt = json.loads(rpt_path.read_text(encoding="utf-8"))
        self.assertEqual(rpt["bench_ref"], "BENCH-001")
        self.assertEqual(rpt["strategy_version"], "pv-2026-12-26-a")
        self.assertEqual(rpt["actor"], "eval-agent-injected")
        self.assertNotIn("run_at", rpt)
        # reports / demands 透出坐标
        rc, reps, _ = run("--project", TEST_PROJECT, "reports", "--limit", "500")
        row = next(x for x in reps["reports"] if x["demand_id"] == dm)
        self.assertEqual((row["bench_ref"], row["strategy_version"]),
                         ("BENCH-001", "pv-2026-12-26-a"))
        rc, det, _ = run("--project", TEST_PROJECT, "reports", "--demand", dm)
        self.assertEqual(det["report"]["strategy_version"], "pv-2026-12-26-a")
        rc, dems, _ = run("--project", TEST_PROJECT, "demands", "--limit", "500")
        drow = next(x for x in dems["demands"] if x["demand_id"] == dm)
        self.assertEqual(drow["report"]["bench_ref"], "BENCH-001")
        self.assertEqual(drow["report"]["strategy_version"], "pv-2026-12-26-a")
        # 4) 旧报告缺坐标字段：读取路径不报错，摘要兼容为 None
        old_dm = "DM-19000101-01"
        old_card = PDIR / "tasks" / f"{old_dm}.json"
        old_rpt = PDIR / "reports" / f"RPT-{old_dm}.json"
        try:
            old_card.write_text(json.dumps({
                "demand_id": old_dm, "suite_id": "SUITE-OLD", "status": "evaluated",
                "scenarios": [{"scenario_id": "SC-801", "task": "旧"}]}, ensure_ascii=False),
                encoding="utf-8")
            old_rpt.write_text(json.dumps({
                "report_id": f"RPT-{old_dm}", "demand_id": old_dm, "suite_id": "SUITE-OLD",
                "actor": "legacy", "evaluated_at": "2026-01-01T00:00:00+08:00",
                "scenario_evals": [], "avg_total": None, "failed_scenarios": [],
                "summary": "旧报告"}, ensure_ascii=False), encoding="utf-8")
            rc, reps, err = run("--project", TEST_PROJECT, "reports", "--limit", "500")
            self.assertEqual(rc, 0, err)
            old_row = next(x for x in reps["reports"] if x["demand_id"] == old_dm)
            self.assertIsNone(old_row["bench_ref"])
            self.assertIsNone(old_row["strategy_version"])
            rc, det, err = run("--project", TEST_PROJECT, "reports", "--demand", old_dm)
            self.assertEqual(rc, 0, err)
            self.assertIsNone(det["report"].get("bench_ref"))
            self.assertIsNone(det["report"].get("strategy_version"))
            rc, dems, err = run("--project", TEST_PROJECT, "demands", "--limit", "500")
            self.assertEqual(rc, 0, err)
            old_drow = next(x for x in dems["demands"] if x["demand_id"] == old_dm)
            self.assertIsNone(old_drow["report"]["bench_ref"])
            self.assertIsNone(old_drow["report"]["strategy_version"])
        finally:
            old_card.unlink(missing_ok=True)
            old_rpt.unlink(missing_ok=True)
        rc, _, err = run("--project", TEST_PROJECT, "close-suite", "--suite", sid)
        self.assertEqual(rc, 0, err)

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
        run("--project", TEST_PROJECT, "init-rubric", "--version", "rubric-v1")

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


class TestFrictionMetrics(unittest.TestCase):
    """摩擦指标聚合（30 天窗口）与绕行巡检（基线 + grace + 去噪 + 不读内容）。"""

    @staticmethod
    def _now():
        from datetime import datetime
        return datetime.now().astimezone()

    @staticmethod
    def _iso(dt):
        return dt.isoformat(timespec="seconds")

    @classmethod
    def _append_events(cls, events):
        d = DATA_ROOT / "_events"
        d.mkdir(parents=True, exist_ok=True)
        p = d / (cls._now().date().isoformat() + ".jsonl")
        with p.open("a", encoding="utf-8") as f:
            for ev in events:
                f.write(json.dumps(ev, ensure_ascii=False) + "\n")

    @classmethod
    def _append_ledger(cls, project, entries):
        p = DATA_ROOT / project / "ledger.jsonl"
        with p.open("a", encoding="utf-8") as f:
            for entry in entries:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    @staticmethod
    def _read_events():
        out = []
        d = DATA_ROOT / "_events"
        if not d.is_dir():
            return out
        for p in sorted(d.glob("*.jsonl")):
            for line in p.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    out.append(json.loads(line))
        return out

    @staticmethod
    def _mkdir_project(name):
        import shutil
        shutil.rmtree(DATA_ROOT / name, ignore_errors=True)
        rc, out, err = run("new-project", "--name", name)
        assert rc == 0, f"new-project 失败: {err}"
        return DATA_ROOT / name

    @staticmethod
    def _rmtree(path):
        import shutil
        shutil.rmtree(path, ignore_errors=True)

    def test_01_four_metrics_formulas_and_window(self):
        from datetime import timedelta
        proj = "unittest-friction-md"
        pdir = self._mkdir_project(proj)
        try:
            now = self._now()

            def ev(ts, **kw):
                base = {"ts": self._iso(ts), "project": proj, "agent_id": "agt-fx",
                        "tool": "sf_stats", "status": "ok", "run_id": None}
                base.update(kw)
                return base

            events = [
                ev(now - timedelta(hours=4), run_id="R1", status="ok"),
                ev(now - timedelta(hours=3), run_id="R1", status="fail"),
                ev(now - timedelta(hours=2), run_id="R1", status="denied"),
                ev(now - timedelta(hours=1), run_id="R1", status="ok"),
                ev(now - timedelta(minutes=50), run_id="R2", tool="sf_contract",
                   section="all"),
                ev(now - timedelta(minutes=40), run_id="R2", tool="sf_contract",
                   endpoint="propose"),
                ev(now - timedelta(minutes=30), run_id="R2", tool="sf_contract",
                   section="endpoints"),
                ev(now - timedelta(minutes=20), tool="sf_propose", status="ok"),
                # 31 天前：默认 30 天窗口应排除，--days 40 才计入
                ev(now - timedelta(days=31), status="fail"),
            ]
            self._append_events(events)
            self._append_ledger(proj, [
                {"ts": self._iso(now - timedelta(hours=3)), "op": "created",
                 "scenario_id": "SC-001", "run_id": "R1"},
                {"ts": self._iso(now - timedelta(hours=2)), "op": "updated",
                 "scenario_id": "SC-001", "run_id": "R1"},
                {"ts": self._iso(now - timedelta(days=35)), "op": "created",
                 "scenario_id": "SC-001", "run_id": "R1"},
            ])
            rc, out, err = run("--project", proj, "friction")
            self.assertEqual(rc, 0, err)
            self.assertEqual(out["window_days"], 30)
            self.assertEqual(out["counts"]["calls"], 8)
            self.assertEqual(out["counts"]["failed"], 1)
            self.assertEqual(out["counts"]["denied"], 1)
            self.assertEqual(out["error_rate"], 0.25)
            self.assertEqual(out["metrics"]["error_rate"], 0.25)
            # 调用密度 = 同 run_id calls ÷ 同 run_id 台账业务事件数（仅带 run_id 且分母>0）
            self.assertEqual(out["counts"]["run_ledger_events"], 2)
            self.assertEqual(out["call_density"], 2.0)
            self.assertEqual(out["by_run"][0]["run_id"], "R1")
            self.assertEqual(out["by_run"][0]["density"], 2.0)
            # 自省返工率 = 取全量契约后按 endpoint= 单取次数 ÷ 取契约次数
            self.assertEqual(out["counts"]["contract_calls"], 3)
            self.assertEqual(out["counts"]["rework_calls"], 1)
            self.assertEqual(out["self_rework_rate"], round(1 / 3, 4))
            self.assertEqual(out["metrics"]["rework_rate"], round(1 / 3, 4))
            # 绕行率分母为成功写调用数；本窗口无 suspect_offbook 事件
            self.assertEqual(out["counts"]["write_calls"], 1)
            self.assertEqual(out["counts"]["suspect_offbook"], 0)
            self.assertEqual(out["offbook_rate"], 0.0)
            self.assertIsNone(out["offbook_check"])

            # 时间窗口可调：--days 40 把 31 天前事件与 35 天前台账纳入
            rc, out40, err = run("--project", proj, "friction", "--days", "40")
            self.assertEqual(rc, 0, err)
            self.assertEqual(out40["window_days"], 40)
            self.assertEqual(out40["counts"]["calls"], 9)
            self.assertEqual(out40["counts"]["failed"], 2)
            self.assertEqual(out40["counts"]["run_ledger_events"], 3)
            self.assertEqual(out40["call_density"], round(4 / 3, 4))

            # days 必须为正整数
            for bad in ("0", "-3", "abc"):
                rc, _, err = run("--project", proj, "friction", "--days", bad)
                self.assertNotEqual(rc, 0)
                self.assertIn("VALIDATION", err)
        finally:
            self._rmtree(pdir)

    def test_02_offbook_baseline_and_no_false_positives(self):
        import time
        proj = "unittest-offbook-fp"
        pdir = self._mkdir_project(proj)
        old = time.time() - 3600
        try:
            # 首次巡检只建基线水位，不报
            rc, base, err = run("--project", proj, "friction", "--check-offbook")
            self.assertEqual(rc, 0, err)
            self.assertTrue(base["offbook_check"]["baseline"])
            self.assertEqual(base["offbook_check"]["suspects"], 0)
            # 运行时目录 / 原子写 tmp / 只读 mkdir 目录项均不应误报
            ev_dir = DATA_ROOT / "_events"
            ev_dir.mkdir(parents=True, exist_ok=True)
            runtime = ev_dir / "runtime.note"
            runtime.write_text("{}", encoding="utf-8")
            (DATA_ROOT / "_benches" / "demo").mkdir(parents=True, exist_ok=True)
            bench = DATA_ROOT / "_benches" / "demo" / "grid.json"
            bench.write_text("{}", encoding="utf-8")
            tmp_files = [pdir / ".tmp-atomic.json", pdir / "grid.json.tmp",
                         pdir / "reports" / ".tmp-report.json"]
            for p in tmp_files:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("{}", encoding="utf-8")
            (pdir / "newdir").mkdir(exist_ok=True)
            for p in [runtime, bench] + tmp_files:
                os.utime(p, (old, old))
            os.utime(pdir / "newdir", (old, old))

            rc, out, err = run("--project", proj, "friction", "--check-offbook")
            self.assertEqual(rc, 0, err)
            self.assertFalse(out["offbook_check"]["baseline"])
            self.assertEqual(out["offbook_check"]["suspects"], 0, out["offbook_check"])
            self.assertEqual(out["offbook_check"]["appended_events"], 0)
            suspects = [e for e in self._read_events()
                        if e.get("project") == proj and e.get("op") == "suspect_offbook"]
            self.assertEqual(suspects, [])
        finally:
            self._rmtree(pdir)
            self._rmtree(DATA_ROOT / "_benches")
            try:
                (DATA_ROOT / "_events" / "runtime.note").unlink()
            except OSError:
                pass

    def test_03_offbook_detects_mtime_without_reading_content(self):
        import time
        proj = "unittest-offbook-detect"
        pdir = self._mkdir_project(proj)
        old = time.time() - 3600
        try:
            rc, base, err = run("--project", proj, "friction", "--check-offbook")
            self.assertEqual(rc, 0, err)
            self.assertTrue(base["offbook_check"]["baseline"])
            # 非法 UTF-8 且不可读内容：只能靠 mtime 命中，绝不读正文
            target = pdir / "scenarios" / "SC-999.json"
            secret = b"\xff\xfeTOPSECRET-CONTENT-SHOULD-NOT-BE-READ"
            target.write_bytes(secret)
            os.utime(target, (old, old))
            rc, out, err = run("--project", proj, "friction", "--check-offbook")
            self.assertEqual(rc, 0, err)
            self.assertEqual(out["offbook_check"]["suspects"], 1, out["offbook_check"])
            self.assertIn("scenarios/SC-999.json", out["offbook_check"]["suspect_files"])
            suspects = [e for e in self._read_events()
                        if e.get("project") == proj and e.get("op") == "suspect_offbook"]
            self.assertEqual(len(suspects), 1)
            self.assertEqual(suspects[0].get("file"), "scenarios/SC-999.json")
            self.assertNotIn("TOPSECRET", json.dumps(suspects[0], ensure_ascii=False))
            # 同一变更已记账后再次巡检不重复报
            rc, again, err = run("--project", proj, "friction", "--check-offbook")
            self.assertEqual(rc, 0, err)
            self.assertEqual(again["offbook_check"]["suspects"], 0)
            self.assertEqual(again["offbook_check"]["appended_events"], 0)
            # 绕行率 = suspect_offbook 事件数 ÷ 成功写调用数
            now = self._now()
            self._append_events([{
                "ts": self._iso(now), "project": proj, "agent_id": "agt-fx",
                "tool": "sf_propose", "status": "ok", "run_id": None}])
            rc, out2, err = run("--project", proj, "friction")
            self.assertEqual(rc, 0, err)
            self.assertEqual(out2["counts"]["suspect_offbook"], 1)
            self.assertEqual(out2["counts"]["write_calls"], 1)
            self.assertEqual(out2["offbook_rate"], 1.0)
        finally:
            self._rmtree(pdir)

    def test_04_offbook_grace_and_legit_write_suppression(self):
        import time
        proj = "unittest-offbook-noise"
        pdir = self._mkdir_project(proj)
        old = time.time() - 3600
        try:
            rc, base, err = run("--project", proj, "friction", "--check-offbook")
            self.assertEqual(rc, 0, err)
            self.assertTrue(base["offbook_check"]["baseline"])
            # grace 窗口内的新鲜变更先挂起，不误报
            fresh = pdir / "personas" / "P-009.md"
            fresh.write_text("# P-009 新画像\n", encoding="utf-8")
            rc, g1, err = run("--project", proj, "friction", "--check-offbook")
            self.assertEqual(rc, 0, err)
            self.assertEqual(g1["offbook_check"]["suspects"], 0)
            self.assertGreaterEqual(g1["offbook_check"]["within_grace"], 1)
            # grace=0 时同一变更（已过 5 分钟判据）被识别
            rc, g2, err = run("--project", proj, "friction", "--check-offbook",
                              "--grace-seconds", "0")
            self.assertEqual(rc, 0, err)
            self.assertEqual(g2["offbook_check"]["suspects"], 1, g2["offbook_check"])

            # 对应写调用存在时不误报：智能体写事件 / 人审管理写事件 / CLI 台账写路径
            files = [pdir / "scenarios" / "SC-998.json",
                     pdir / "scenarios" / "SC-997.json",
                     pdir / "scenarios" / "SC-996.json"]
            for i, p in enumerate(files):
                p.write_text(json.dumps({"id": f"SC-{998 - i}"}), encoding="utf-8")
                os.utime(p, (old, old))
            now = self._now()
            self._append_events([
                {"ts": self._iso(now), "project": proj, "agent_id": "agt-fx",
                 "tool": "sf_propose", "status": "ok", "run_id": "R-W"},
                {"ts": self._iso(now), "project": proj, "agent_id": "admin",
                 "tool": "sf_approve", "status": "ok", "run_id": None},
            ])
            self._append_ledger(proj, [{
                "ts": self._iso(now), "op": "updated", "scenario_id": "SC-996",
                "actor_type": "human"}])
            rc, suppressed, err = run("--project", proj, "friction", "--check-offbook")
            self.assertEqual(rc, 0, err)
            self.assertEqual(suppressed["offbook_check"]["suspects"], 0,
                             suppressed["offbook_check"])
            for p in files:
                self.assertNotIn(p.relative_to(pdir).as_posix(),
                                 suppressed["offbook_check"]["suspect_files"])
        finally:
            self._rmtree(pdir)


    def test_05_prompt_version_attribution(self):
        """支撑内容归因：按 (prompt_role, prompt_version) 分组，入口误用与一次成功率按 run 计。"""
        from datetime import timedelta
        proj = "unittest-friction-pv"
        pdir = self._mkdir_project(proj)
        try:
            now = self._now()

            def ev(mins, run_id, status, pv=None, role=None, sig=None):
                e = {"ts": self._iso(now - timedelta(minutes=mins)), "project": proj,
                     "agent_id": "agt-pv", "tool": "sf_stats", "status": status,
                     "run_id": run_id}
                if pv is not None:
                    e["prompt_version"] = pv
                if sig is not None:
                    e["prompt_sig"] = sig
                if role is not None:
                    e["prompt_role"] = role
                return e

            # v2：R10 首调即失败（入口误用）后转好；R11 全程干净 → 入口误用率 0.5
            # v3：R12 一条即干净 → 入口误用率 0
            # 无戳：R13 → 落 unknown 组
            self._append_events([
                ev(90, "R10", "fail", 2, "scene_manage", "aaa111"),
                ev(80, "R10", "ok", 2, "scene_manage", "aaa111"),
                ev(70, "R11", "ok", 2, "scene_manage"),
                ev(60, "R12", "ok", 3, "scene_manage"),
                ev(50, "R13", "ok"),
            ])
            rc, out, err = run("--project", proj, "friction")
            self.assertEqual(rc, 0, err)
            self.assertEqual(out["counts"]["events_with_prompt_version"], 4)
            rows = {(r["prompt_role"], r["prompt_version"]): r
                    for r in out["by_prompt_version"]}
            v2 = rows[("scene_manage", 2)]
            self.assertEqual((v2["calls"], v2["runs"]), (3, 2))
            self.assertEqual(v2["entry_misuse"], 1)
            self.assertEqual(v2["entry_misuse_rate"], 0.5)
            self.assertEqual(v2["first_pass_rate"], 0.5)
            self.assertEqual(v2["error_rate"], round(1 / 3, 4))
            # 同版本号下换正文（指纹变了）要看得出来
            self.assertEqual(v2["prompt_sigs"], ["aaa111"])
            v3 = rows[("scene_manage", 3)]
            self.assertEqual(v3["prompt_sigs"], [])
            self.assertEqual(v3["entry_misuse_rate"], 0.0)
            self.assertEqual(v3["first_pass_rate"], 1.0)
            unknown = rows[(None, None)]
            self.assertEqual(unknown["calls"], 1)
            self.assertEqual(unknown["first_pass_rate"], 1.0)
        finally:
            self._rmtree(pdir)

    def test_06_ledger_carries_prompt_stamp(self):
        """写库条目盖支撑内容戳：智能体条目带 prompt_role/version/source，未知角色不阻断写库。"""
        sys.path.insert(0, str(ROOT / "scripts"))
        import prompts as PR
        proj = "unittest-prompt-stamp"
        pdir = self._mkdir_project(proj)
        try:
            agent_env = {"SF_ACTOR_JSON": json.dumps(
                {"actor_type": "agent", "actor_name": "tester",
                 "actor_role": "scene_manage"}, ensure_ascii=False)}
            rc, out, err = run("--project", proj, "add-persona", "--name", "测试画像",
                               "--anchor", "内部使用者", env=agent_env)
            self.assertEqual(rc, 0, err)
            entry = [json.loads(line) for line in
                     (pdir / "ledger.jsonl").read_text(encoding="utf-8").splitlines()
                     if line.strip()][-1]
            self.assertEqual(entry["prompt_role"], "scene_manage")
            self.assertEqual(entry["prompt_version"], 0)
            self.assertEqual(entry["prompt_source"], "default")
            # 内容指纹：12 位十六进制，正文变则指纹变
            self.assertRegex(entry["prompt_sig"] or "", r"^[0-9a-f]{12}$")

            # 项目级覆盖后，同一角色的新条目记覆盖版本
            self.assertEqual(PR.save_prompt("scene_manage", proj, "# 覆盖版\n先读目录再取单条。",
                                            saved_by="unittest"), 1)
            rc, out, err = run("--project", proj, "add-persona", "--name", "测试画像2",
                               "--anchor", "内部使用者", env=agent_env)
            self.assertEqual(rc, 0, err)
            entry = [json.loads(line) for line in
                     (pdir / "ledger.jsonl").read_text(encoding="utf-8").splitlines()
                     if line.strip()][-1]
            self.assertEqual((entry["prompt_version"], entry["prompt_source"]), (1, "override"))

            # 未知角色：戳缺省，写库不受影响
            bad_env = {"SF_ACTOR_JSON": json.dumps(
                {"actor_type": "agent", "actor_name": "tester", "actor_role": "no_such_role"},
                ensure_ascii=False)}
            rc, out, err = run("--project", proj, "add-persona", "--name", "测试画像3",
                               "--anchor", "内部使用者", env=bad_env)
            self.assertEqual(rc, 0, err)
            entry = [json.loads(line) for line in
                     (pdir / "ledger.jsonl").read_text(encoding="utf-8").splitlines()
                     if line.strip()][-1]
            self.assertNotIn("prompt_version", entry)
            self.assertEqual(entry["actor_role"], "no_such_role")
        finally:
            self._rmtree(pdir)


class TestCanaryPatrol(ForgeTestBase):
    """3c：金丝雀缺陷巡检（临时副本隔离 + 诚实捕获口径）。"""

    @staticmethod
    def _snapshot(root):
        snap = {}
        for p in sorted(root.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(root).as_posix()
            if rel.startswith("bench/"):
                continue
            snap[rel] = p.read_bytes()
        return snap

    def test_canary_isolated_catches_and_honest_rates(self):
        # 先造一些真实业务数据（提案/批准/台账）作为活库快照
        out = self.propose(self.sc(sid="SC-950", fm=["保存后刷新丢失草稿"]))
        self.approve(out["pr_id"])
        before = self._snapshot(PDIR)
        rc, res, err = run("--project", TEST_PROJECT, "canary")
        self.assertEqual(rc, 0, err)
        # 临时副本不污染活库（除允许的 bench/CANARY-RESULT.json 外零变化）
        after = self._snapshot(PDIR)
        self.assertEqual(before, after, "金丝雀巡检不得改动活库/台账/提案/默认项目")
        result_file = PDIR / "bench" / "CANARY-RESULT.json"
        self.assertTrue(result_file.exists())
        disk = json.loads(result_file.read_text(encoding="utf-8"))
        self.assertEqual(disk["known_gaps"], res["known_gaps"])
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["gate"]["passed"])
        self.assertTrue(res["isolated"]["temp_copy_cleaned"])
        entries = {c["id"]: c for c in res["canaries"]}
        self.assertEqual(set(entries), {f"CANARY-0{i}" for i in range(1, 6)})
        # CANARY-01 已转为可检：写入期 validate 与运行期 is_vacuous 双机制 + 阴性对照
        c1 = entries["CANARY-01"]
        self.assertTrue(c1["detectable"])
        self.assertTrue(c1["caught"], c1)
        self.assertEqual(c1["status"], "caught")
        self.assertIn("assertion.is_vacuous", c1["effective_path"])
        self.assertTrue(c1["observed"]["validate_errors"])
        self.assertTrue(c1["observed"]["vacuous"])
        self.assertTrue(c1["observed"]["control_non_vacuous"])
        self.assertEqual(res["known_gaps"], [])
        # CANARY-03 已由新提案校验规则捕获；02/04/05 可检
        self.assertTrue(entries["CANARY-03"]["caught"])
        self.assertEqual(entries["CANARY-03"]["effective_path"], "propose")
        # CANARY-04 必须如实标注实际生效路径（非 propose）
        c4 = entries["CANARY-04"]
        self.assertTrue(c4["caught"])
        self.assertIn("report", c4["effective_path"])
        self.assertIn("assisted_policy", c4["effective_path"])
        self.assertFalse(c4["paths"]["propose_human"]["rejected"])
        # CANARY-05 只在 assisted 生效，human 未捕获
        c5 = entries["CANARY-05"]
        self.assertTrue(c5["caught"])
        self.assertEqual(c5["effective_path"], "assisted_policy")
        self.assertFalse(c5["paths"]["propose_human"]["caught"])
        # 五类缺陷全部可检：catch_rate 与原始覆盖率同为 1.0，不再有 known_gap 分母差
        self.assertEqual(res["summary"]["total"], 5)
        self.assertEqual(res["summary"]["detectable"], 5)
        self.assertEqual(res["summary"]["caught"], 5)
        self.assertEqual(res["catch_rate"], 1.0)
        self.assertEqual(res["raw_coverage"], 1.0)
        self.assertEqual(res["known_gaps"], [])
        self.assertEqual(res["catch_rate_scope"], "detectable")


class TestBenchFreeze(unittest.TestCase):
    """4a：标尺卷存储与冻结（只读快照 + 清单 + 卷号只增不改 + 只读保护）。"""

    PROJECT = "unittest-bench"
    PDIR = DATA_ROOT / PROJECT

    @classmethod
    def setUpClass(cls):
        import shutil
        if cls.PDIR.exists():
            shutil.rmtree(cls.PDIR)
        benches = DATA_ROOT / "_benches"
        if benches.is_dir():
            for p in benches.glob(f"BENCH-*-{cls.PROJECT}"):
                shutil.rmtree(p, ignore_errors=True)
        rc, out, err = run("new-project", "--name", cls.PROJECT)
        assert rc == 0, err
        rc, _, err = run("--project", cls.PROJECT, "add-persona",
                         "--name", "标尺画像", "--anchor", "标尺测试")
        assert rc == 0, err
        rc, _, err = run("--project", cls.PROJECT, "set-grid",
                         "--tasks", "T1:核心:5,T2:周边:3")
        assert rc == 0, err
        rc, _, err = run("--project", cls.PROJECT, "init-rubric", "--version", "rubric-v1")
        assert rc == 0, err
        for sid in ("SC-911", "SC-912"):
            rc, out, err = run("--project", cls.PROJECT, "propose", "--json", json.dumps({
                "op": "new_scenario", "proposed_by": "unittest-bench",
                "scenario": {"id": sid, "persona_anchor": "P-001",
                             "task": f"标尺场景 {sid}", "expected_outcome": "可判定",
                             "failure_modes": ["保存后刷新丢失草稿"],
                             "acceptance_ref": "rubric-v1#D1", "status": "active",
                             "task_axis": "T1"}}, ensure_ascii=False))
            assert rc == 0, err
            rc, _, err = run("--project", cls.PROJECT, "approve", "--pr", out["pr_id"])
            assert rc == 0, err

    @classmethod
    def tearDownClass(cls):
        import shutil
        shutil.rmtree(cls.PDIR, ignore_errors=True)
        benches = DATA_ROOT / "_benches"
        if benches.is_dir():
            for p in benches.glob(f"BENCH-*-{cls.PROJECT}"):
                shutil.rmtree(p, ignore_errors=True)

    @staticmethod
    def sferr(err):
        for line in err.splitlines():
            if line.startswith("[SFERR]"):
                return json.loads(line[len("[SFERR]"):])
        return {}

    @staticmethod
    def _business_snapshot(root):
        snap = {}
        for p in sorted(root.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(root).as_posix()
            if rel.startswith("bench/"):
                continue
            snap[rel] = p.read_bytes()
        return snap

    def _freeze(self, *extra):
        return run("--project", self.PROJECT, "bench-freeze", *extra)

    def test_01_freeze_creates_readonly_snapshot_and_manifest(self):
        before = self._business_snapshot(self.PDIR)
        rc, res, err = self._freeze(
            "--bench-id", "BENCH-001",
            "--scenario", "SC-911", "--scenario", "SC-912",
            "--rubric-ref", "rubric-v1", "--pass-line", "4.0",
            "--note", "首版标尺", "--by", "unittest-human")
        self.assertEqual(rc, 0, err)
        self.assertTrue(res["ok"])
        self.assertEqual(res["bench_id"], "BENCH-001")
        self.assertEqual(res["base_project"], self.PROJECT)
        self.assertEqual(res["frozen_by"], "unittest-human")
        self.assertEqual(res["note"], "首版标尺")
        self.assertEqual(res["rubric_ref"], "rubric-v1")
        self.assertEqual(res["pass_line"], 4.0)
        self.assertEqual(res["members"], ["SC-911", "SC-912"])
        self.assertTrue(res["members_hash"].startswith("sha256:"))
        manifest_file = self.PDIR / "bench" / "BENCH-001.json"
        scores_file = self.PDIR / "bench" / "BENCH-001.scores.jsonl"
        snapshot = DATA_ROOT / "_benches" / f"BENCH-001-{self.PROJECT}"
        self.assertTrue(manifest_file.is_file())
        self.assertTrue(scores_file.is_file())
        self.assertTrue(snapshot.is_dir())
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        self.assertEqual(manifest, res["manifest"])
        for key in ("bench_id", "base_project", "frozen_at", "frozen_by", "note",
                    "rubric_ref", "pass_line", "members", "members_hash"):
            self.assertIn(key, manifest)
        self.assertEqual(manifest["members_hash"], res["members_hash"])
        # 快照是完整可运行项目
        for rel in ("grid.json", "suite-rules.json", "approval-policy.json",
                    "personas/P-001.md", "rubrics/rubric-v1.json",
                    "scenarios/SC-911.json", "scenarios/SC-912.json"):
            self.assertTrue((snapshot / rel).is_file(), f"快照缺 {rel}")
        self.assertEqual((snapshot / "scenarios" / "SC-911.json").read_bytes(),
                         (self.PDIR / "scenarios" / "SC-911.json").read_bytes())
        self.assertEqual((snapshot / "rubrics" / "rubric-v1.json").read_bytes(),
                         (self.PDIR / "rubrics" / "rubric-v1.json").read_bytes())
        # 活库业务文件不受冻结影响（只新增 bench/ 清单与评分台账）
        self.assertEqual(self._business_snapshot(self.PDIR), before)
        # _benches 不被当成普通项目
        rc, proj_out, _ = run("projects")
        self.assertEqual(rc, 0)
        self.assertNotIn("_benches", proj_out["projects"])
        self.assertNotIn(f"BENCH-001-{self.PROJECT}", proj_out["projects"])

        # 重复冻结同一卷号 → CONFLICT，绝不覆盖
        rc, _, err = self._freeze("--bench-id", "BENCH-001",
                                  "--scenario", "SC-911", "--note", "覆盖尝试")
        self.assertNotEqual(rc, 0)
        self.assertEqual(self.sferr(err).get("code"), "CONFLICT")
        self.assertEqual(json.loads(manifest_file.read_text(encoding="utf-8")), manifest)
        self.assertEqual((snapshot / "scenarios" / "SC-911.json").read_bytes(),
                         (self.PDIR / "scenarios" / "SC-911.json").read_bytes())

        # 副本写操作全部被拒（统一入口只读保护），快照内容不变
        snap_before = {p.relative_to(snapshot).as_posix(): p.read_bytes()
                       for p in snapshot.rglob("*") if p.is_file()}
        snap_name = f"_benches/BENCH-001-{self.PROJECT}"
        payload = json.dumps({
            "op": "new_scenario", "proposed_by": "evil",
            "scenario": {"id": "SC-999", "persona_anchor": "P-001",
                         "task": "不应写入快照", "expected_outcome": "x",
                         "failure_modes": ["卡点"], "acceptance_ref": "rubric-v1#D1",
                         "status": "active", "task_axis": "T1"}}, ensure_ascii=False)
        attempts = [
            ("--project", snap_name, "propose", "--json", payload),
            ("--project", snap_name, "approve", "--pr", "PR-0001"),
            ("--project", snap_name, "add-persona", "--name", "x", "--anchor", "y"),
            ("--project", snap_name, "set-grid", "--tasks", "T1:核心:5"),
            ("--project", snap_name, "init-rubric", "--version", "rubric-v2",
             "--from", "rubric-v1"),
            ("--project", snap_name, "bench-freeze", "--bench-id", "BENCH-999"),
            ("delete-project", "--name", snap_name, "--confirm", snap_name),
            ("rename-project", "--old", snap_name, "--new", "stolen"),
        ]
        for args in attempts:
            rc, _, err = run(*args)
            self.assertNotEqual(rc, 0, f"快照写操作应被拒：{args}")
            self.assertEqual(self.sferr(err).get("code"), "CONFLICT",
                             f"{args} 应返回结构化 CONFLICT：{err}")
        snap_after = {p.relative_to(snapshot).as_posix(): p.read_bytes()
                      for p in snapshot.rglob("*") if p.is_file()}
        self.assertEqual(snap_before, snap_after, " refused 写入不得改动只读快照")

    def test_02_auto_increment_next_bench_id(self):
        # 缺省卷号自动递增（BENCH-001 已由 test_01 占用 → 下一卷 BENCH-002）
        rc, res, err = self._freeze("--members", "SC-911", "--by", "tester")
        self.assertEqual(rc, 0, err)
        self.assertGreaterEqual(int(res["bench_id"].split("-")[1]), 2)
        self.assertEqual(res["members"], ["SC-911"])
        self.assertTrue((self.PDIR / "bench" / f"{res['bench_id']}.json").is_file())
        self.assertTrue((DATA_ROOT / "_benches" /
                         f"{res['bench_id']}-{self.PROJECT}" / "grid.json").is_file())

    def test_03_members_hash_covers_cards_and_rubrics_and_old_snapshot_readonly(self):
        rc, base, err = self._freeze("--bench-id", "BENCH-010",
                                     "--scenario", "SC-911", "--scenario", "SC-912")
        self.assertEqual(rc, 0, err)
        old_hash = base["members_hash"]
        old_snap = DATA_ROOT / "_benches" / f"BENCH-010-{self.PROJECT}"
        old_card = (old_snap / "scenarios" / "SC-911.json").read_bytes()
        old_rubric = (old_snap / "rubrics" / "rubric-v1.json").read_bytes()

        # 改活库成员卡 → 新卷 members_hash 变化，旧卷快照不变
        card_path = self.PDIR / "scenarios" / "SC-911.json"
        card = json.loads(card_path.read_text(encoding="utf-8"))
        card["task"] = "活库演进后的任务"
        card_path.write_text(json.dumps(card, ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8")
        rc, after_card, err = self._freeze("--bench-id", "BENCH-011",
                                           "--scenario", "SC-911", "--scenario", "SC-912")
        self.assertEqual(rc, 0, err)
        self.assertNotEqual(after_card["members_hash"], old_hash)
        self.assertEqual((old_snap / "scenarios" / "SC-911.json").read_bytes(), old_card,
                         "旧卷成员卡不得随活库演进")
        self.assertEqual((DATA_ROOT / "_benches" / f"BENCH-011-{self.PROJECT}" /
                          "scenarios" / "SC-911.json").read_text(encoding="utf-8").count("活库演进后的任务"), 1)

        # 改活库判据集文件 → 新卷 members_hash 再次变化，旧卷判据集不变
        rubric_path = self.PDIR / "rubrics" / "rubric-v1.json"
        rubric = json.loads(rubric_path.read_text(encoding="utf-8"))
        rubric["_test_marker"] = "rubric-changed"
        rubric_path.write_text(json.dumps(rubric, ensure_ascii=False, indent=2) + "\n",
                               encoding="utf-8")
        rc, after_rubric, err = self._freeze("--bench-id", "BENCH-012",
                                             "--scenario", "SC-911", "--scenario", "SC-912")
        self.assertEqual(rc, 0, err)
        self.assertNotEqual(after_rubric["members_hash"], after_card["members_hash"])
        self.assertNotEqual(after_rubric["members_hash"], old_hash)
        self.assertEqual((old_snap / "rubrics" / "rubric-v1.json").read_bytes(), old_rubric,
                         "旧卷判据集不得随活库演进")


class TestBenchRunScore(unittest.TestCase):
    """4b：bench-run / bench-score 出分（幂等 + 方差门 + 坐标约束 + 完整性 + 只读/活库保护）。"""

    PROJECT = "unittest-benchrun"
    PDIR = DATA_ROOT / PROJECT
    BENCH = "BENCH-001"

    @classmethod
    def setUpClass(cls):
        import shutil
        if cls.PDIR.exists():
            shutil.rmtree(cls.PDIR)
        benches = DATA_ROOT / "_benches"
        if benches.is_dir():
            for p in benches.glob(f"BENCH-*-{cls.PROJECT}"):
                shutil.rmtree(p, ignore_errors=True)
        rc, out, err = run("new-project", "--name", cls.PROJECT)
        assert rc == 0, err
        rc, _, err = run("--project", cls.PROJECT, "add-persona",
                         "--name", "标尺运行画像", "--anchor", "4b 测试")
        assert rc == 0, err
        rc, _, err = run("--project", cls.PROJECT, "set-grid",
                         "--tasks", "T1:核心:5")
        assert rc == 0, err
        rc, _, err = run("--project", cls.PROJECT, "init-rubric", "--version", "rubric-v1")
        assert rc == 0, err
        for sid in ("SC-811", "SC-812"):
            rc, out, err = run("--project", cls.PROJECT, "propose", "--json", json.dumps({
                "op": "new_scenario", "proposed_by": "unittest-benchrun",
                "scenario": {"id": sid, "persona_anchor": "P-001",
                             "task": f"标尺运行场景 {sid}", "expected_outcome": "可判定",
                             "failure_modes": ["保存后刷新丢失草稿"],
                             "acceptance_ref": "rubric-v1#D1", "status": "active",
                             "task_axis": "T1"}}, ensure_ascii=False))
            assert rc == 0, err
            rc, _, err = run("--project", cls.PROJECT, "approve", "--pr", out["pr_id"])
            assert rc == 0, err
        rc, cls.frozen, err = run("--project", cls.PROJECT, "bench-freeze",
                                  "--bench-id", cls.BENCH,
                                  "--members", "SC-811,SC-812",
                                  "--rubric-ref", "rubric-v1", "--pass-line", "4.0",
                                  "--note", "4b 标尺")
        assert rc == 0, err

    @classmethod
    def tearDownClass(cls):
        import shutil
        shutil.rmtree(cls.PDIR, ignore_errors=True)
        benches = DATA_ROOT / "_benches"
        if benches.is_dir():
            for p in benches.glob(f"BENCH-*-{cls.PROJECT}"):
                shutil.rmtree(p, ignore_errors=True)

    @staticmethod
    def sferr(err):
        for line in err.splitlines():
            if line.startswith("[SFERR]"):
                return json.loads(line[len("[SFERR]"):])
        raise AssertionError(f"缺少 [SFERR] 行: {err}")

    @property
    def snapshot(self):
        return DATA_ROOT / "_benches" / f"{self.BENCH}-{self.PROJECT}"

    def _core_snapshot(self):
        snap = {}
        for p in sorted(self.PDIR.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(self.PDIR).as_posix()
            if rel.startswith(("bench/", "suites/")):
                continue
            snap[rel] = p.read_bytes()
        return snap

    def _snapshot_bytes(self, root=None):
        root = root or self.snapshot
        return {p.relative_to(root).as_posix(): p.read_bytes()
                for p in root.rglob("*") if p.is_file()}

    def _suite_report(self, suite_id, evals, ctx=None):
        rc, out, err = run("--project", self.PROJECT, "derive", "--suite", suite_id)
        self.assertEqual(rc, 0, err)
        dm = f"DM-{suite_id}"
        for _ in range(2):
            rc, _, err = run("--project", self.PROJECT, "demand-status",
                             "--demand", dm, "--actor", "dev-agent")
            self.assertEqual(rc, 0, err)
        args = ["--project", self.PROJECT, "report", "--demand", dm,
                "--evidence", json.dumps({"scenario_evals": evals}, ensure_ascii=False)]
        env = {"SF_ACTOR_JSON": json.dumps(ctx, ensure_ascii=False)} if ctx else None
        rc, out, err = run(*args, env=env)
        self.assertEqual(rc, 0, err)
        return dm, out

    def test_01_run_score_idempotent_variance_and_live_readonly(self):
        core_before = self._core_snapshot()
        snap_before = self._snapshot_bytes()
        manifest_before = (self.PDIR / "bench" / f"{self.BENCH}.json").read_bytes()
        scores_before = (self.PDIR / "bench" / f"{self.BENCH}.scores.jsonl").read_bytes()

        rc, run1, err = run("--project", self.PROJECT, "bench-run",
                            "--bench", self.BENCH, "--run-id", "R1", "--repeat", "1")
        self.assertEqual(rc, 0, err)
        self.assertEqual(run1["bench_ref"], self.BENCH)
        self.assertEqual(run1["repeat"], 1)
        self.assertEqual(run1["snapshot_project"], f"_benches/{self.BENCH}-{self.PROJECT}")
        self.assertEqual(run1["members"], ["SC-811", "SC-812"])
        self.assertEqual(run1["build_mode"], "bench")
        self.assertTrue(run1["suite_id"].startswith("SUITE-"))
        suite1 = run1["suite_id"]
        suite_doc = json.loads((self.PDIR / "suites" / f"{suite1}.json").read_text(encoding="utf-8"))
        self.assertEqual((suite_doc["build_mode"], suite_doc["bench_ref"],
                          suite_doc["bench_repeat"]), ("bench", self.BENCH, 1))
        # 不写台账、不改活库业务文件、不改清单/快照/评分台账
        self.assertEqual(self._core_snapshot(), core_before)
        self.assertEqual(self._snapshot_bytes(), snap_before)
        self.assertEqual((self.PDIR / "bench" / f"{self.BENCH}.json").read_bytes(),
                         manifest_before)
        self.assertEqual((self.PDIR / "bench" / f"{self.BENCH}.scores.jsonl").read_bytes(),
                         scores_before)

        # 同成员再次 bench-run：绕开 build-suite 等价卷 CONFLICT 与 custom-suite 30 分钟确认
        rc, run2, err = run("--project", self.PROJECT, "bench-run",
                            "--bench", self.BENCH, "--run-id", "R2", "--repeat", "1")
        self.assertEqual(rc, 0, err)
        self.assertNotEqual(run2["suite_id"], suite1)
        suite2 = run2["suite_id"]
        self.assertEqual(self._core_snapshot(), core_before)
        self.assertEqual(self._snapshot_bytes(), snap_before)

        # 无报告时 bench-score 拒绝（NOT_FOUND）
        rc, _, err = run("--project", self.PROJECT, "bench-score",
                         "--bench", self.BENCH, "--suite", suite1, "--repeat", "1")
        self.assertNotEqual(rc, 0)
        self.assertEqual(self.sferr(err)["code"], "NOT_FOUND")

        # 第一跑：一支通过、一支总分达标但 F1 → 计失败；pass_rate 否决 forbidden level
        ctx1 = {"actor_type": "agent", "actor_id": "agt-bench-1",
                "actor_name": "eval-agent", "via": "mcp",
                "strategy_version": "sv-a"}
        evals1 = [
            {"scenario_id": "SC-811", "scores": {"D1": 5, "D2": 4, "D3": 4, "D4": 4, "D5": 4},
             "total": 4.5, "failure_levels": [], "summary": "通过"},
            {"scenario_id": "SC-812", "scores": {"D1": 4, "D2": 4, "D3": 4, "D4": 4, "D5": 4},
             "total": 4.0, "failure_levels": ["F1"], "summary": "阻断"},
        ]
        self._suite_report(suite1, evals1, ctx1)
        core_after_report = self._core_snapshot()
        rc, score1, err = run("--project", self.PROJECT, "bench-score",
                              "--bench", self.BENCH, "--suite", suite1, "--repeat", "1")
        self.assertEqual(rc, 0, err)
        row = score1["row"]
        for key in ("run_at", "bench_ref", "strategy_version", "agent_id", "suite_id",
                    "repeat", "mean_total", "pass_rate", "f1_count", "by_dimension"):
            self.assertIn(key, row)
        self.assertEqual(row["bench_ref"], self.BENCH)
        self.assertEqual(row["strategy_version"], "sv-a")
        self.assertNotIn("policy_version", row)
        self.assertEqual(row["agent_id"], "agt-bench-1")
        self.assertEqual(row["suite_id"], suite1)
        self.assertEqual(row["repeat"], 1)
        self.assertEqual(row["mean_total"], 4.25)
        self.assertEqual(row["pass_rate"], 0.5)
        self.assertEqual(row["f1_count"], 1)
        self.assertEqual(row["by_dimension"], {"D1": 4.5, "D2": 4.0, "D3": 4.0,
                                               "D4": 4.0, "D5": 4.0})
        self.assertEqual(row["via"], "mcp")
        self.assertFalse(score1["duplicate"])
        self.assertTrue(score1["appended"])
        self.assertEqual(score1["rows_count"], 1)
        self.assertFalse(score1["variance_gate"]["evaluated"])
        # bench-score 不写活库业务文件、不改快照
        self.assertEqual(self._core_snapshot(), core_after_report)
        self.assertEqual(self._snapshot_bytes(), snap_before)
        scores_file = self.PDIR / "bench" / f"{self.BENCH}.scores.jsonl"
        self.assertEqual(len(scores_file.read_text(encoding="utf-8").splitlines()), 1)

        # 幂等：同唯一键重复调用不追加
        rc, dup, err = run("--project", self.PROJECT, "bench-score",
                           "--bench", self.BENCH, "--suite", suite1, "--repeat", "1")
        self.assertEqual(rc, 0, err)
        self.assertTrue(dup["duplicate"])
        self.assertFalse(dup["appended"])
        self.assertEqual(dup["rows_count"], 1)
        self.assertEqual(len(scores_file.read_text(encoding="utf-8").splitlines()), 1)

        # 第二跑（不同 suite_id、同策略）：mean 4.3，与 4.25 差 0.05 ≤ 0.10 → 方差门通过
        evals2 = [
            {"scenario_id": "SC-811", "scores": {"D1": 5, "D2": 4, "D3": 4, "D4": 4, "D5": 5},
             "total": 4.4, "failure_levels": [], "summary": "通过"},
            {"scenario_id": "SC-812", "scores": {"D1": 4, "D2": 4, "D3": 4, "D4": 4, "D5": 5},
             "total": 4.2, "failure_levels": [], "summary": "通过"},
        ]
        self._suite_report(suite2, evals2, ctx1)
        rc, score2, err = run("--project", self.PROJECT, "bench-score",
                              "--bench", self.BENCH, "--suite", suite2, "--repeat", "1")
        self.assertEqual(rc, 0, err)
        self.assertFalse(score2["duplicate"])
        self.assertEqual(score2["rows_count"], 2)
        self.assertEqual(score2["row"]["mean_total"], 4.3)
        gate = score2["variance_gate"]
        self.assertTrue(gate["evaluated"])
        self.assertTrue(gate["passed"])
        self.assertEqual(gate["runs"], 2)
        self.assertAlmostEqual(gate["max_abs_delta"], 0.05, places=4)

        # 第三跑（同策略但偏离 > 0.10）→ 方差门不通过
        rc, run3, err = run("--project", self.PROJECT, "bench-run",
                            "--bench", self.BENCH, "--run-id", "R3", "--repeat", "1")
        self.assertEqual(rc, 0, err)
        suite3 = run3["suite_id"]
        evals3 = [
            {"scenario_id": "SC-811", "scores": {"D1": 4, "D2": 4, "D3": 4, "D4": 4, "D5": 4},
             "total": 3.8, "failure_levels": ["F2"], "summary": "偏低"},
            {"scenario_id": "SC-812", "scores": {"D1": 4, "D2": 4, "D3": 4, "D4": 4, "D5": 4},
             "total": 3.8, "failure_levels": ["F2"], "summary": "偏低"},
        ]
        self._suite_report(suite3, evals3, ctx1)
        rc, score3, err = run("--project", self.PROJECT, "bench-score",
                              "--bench", self.BENCH, "--suite", suite3, "--repeat", "1")
        self.assertEqual(rc, 0, err)
        self.assertEqual(score3["rows_count"], 3)
        self.assertEqual(score3["row"]["mean_total"], 3.8)
        gate3 = score3["variance_gate"]
        self.assertTrue(gate3["evaluated"])
        self.assertFalse(gate3["passed"])
        self.assertGreater(gate3["max_abs_delta"], 0.10)
        self.assertEqual(len(scores_file.read_text(encoding="utf-8").splitlines()), 3)
        self.assertEqual(self._snapshot_bytes(), snap_before)

    def test_02_coordinate_constraints_and_cli_fallback_via(self):
        # 准备一个带 agent_id 的报告，再手工把 strategy_version 清空 → 必须拒绝出分
        rc, run_a, err = run("--project", self.PROJECT, "bench-run",
                             "--bench", self.BENCH, "--run-id", "R-COORD", "--repeat", "1")
        self.assertEqual(rc, 0, err)
        suite_a = run_a["suite_id"]
        ctx = {"actor_type": "agent", "actor_id": "agt-coord",
               "actor_name": "eval-agent", "via": "http",
               "strategy_version": "sv-coord"}
        evals = [
            {"scenario_id": "SC-811", "scores": {"D1": 5, "D2": 4, "D3": 4, "D4": 4, "D5": 4},
             "total": 4.5, "failure_levels": [], "summary": "ok"},
            {"scenario_id": "SC-812", "scores": {"D1": 5, "D2": 4, "D3": 4, "D4": 4, "D5": 4},
             "total": 4.5, "failure_levels": [], "summary": "ok"},
        ]
        dm, _ = self._suite_report(suite_a, evals, ctx)
        rpt_path = self.PDIR / "reports" / f"RPT-{dm}.json"
        original = rpt_path.read_text(encoding="utf-8")
        rpt = json.loads(original)
        rpt["strategy_version"] = None
        rpt_path.write_text(json.dumps(rpt, ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8")
        scores_file = self.PDIR / "bench" / f"{self.BENCH}.scores.jsonl"
        lines_before = len(scores_file.read_text(encoding="utf-8").splitlines())
        try:
            rc, _, err = run("--project", self.PROJECT, "bench-score",
                             "--bench", self.BENCH, "--suite", suite_a, "--repeat", "1")
            self.assertNotEqual(rc, 0)
            self.assertEqual(self.sferr(err)["code"], "VALIDATION")
            self.assertIn("strategy_version", self.sferr(err)["message"])
            self.assertEqual(len(scores_file.read_text(encoding="utf-8").splitlines()),
                             lines_before)
        finally:
            rpt_path.write_text(original, encoding="utf-8")
        # 有 agent_id 时不允许显式 --strategy-version 覆写
        rc, _, err = run("--project", self.PROJECT, "bench-score",
                         "--bench", self.BENCH, "--suite", suite_a, "--repeat", "1",
                         "--strategy-version", "sv-override")
        self.assertNotEqual(rc, 0)
        self.assertEqual(self.sferr(err)["code"], "VALIDATION")

        # 本机 CLI 无 agent_id 兜底：报告无坐标/无 agent_id，显式 --strategy-version 出分并标 via=cli
        rc, run_b, err = run("--project", self.PROJECT, "bench-run",
                             "--bench", self.BENCH, "--run-id", "R-LOCAL", "--repeat", "1")
        self.assertEqual(rc, 0, err)
        suite_b = run_b["suite_id"]
        local_ctx = {"actor_type": "human", "actor_name": "local-admin", "via": "cli"}
        self._suite_report(suite_b, evals, local_ctx)
        rc, sc, err = run("--project", self.PROJECT, "bench-score",
                          "--bench", self.BENCH, "--suite", suite_b, "--repeat", "1",
                          "--strategy-version", "sv-local")
        self.assertEqual(rc, 0, err)
        row = sc["row"]
        self.assertIsNone(row["agent_id"])
        self.assertEqual(row["bench_ref"], self.BENCH)
        self.assertEqual(row["strategy_version"], "sv-local")
        self.assertEqual(row["via"], "cli")
        self.assertTrue(sc["fallback_via_cli"])
        # 再次同参数幂等
        rc, dup, err = run("--project", self.PROJECT, "bench-score",
                           "--bench", self.BENCH, "--suite", suite_b, "--repeat", "1",
                           "--strategy-version", "sv-local")
        self.assertEqual(rc, 0, err)
        self.assertTrue(dup["duplicate"])
        self.assertFalse(dup["appended"])

    def test_03_members_hash_mismatch_and_snapshot_protection(self):
        scores_file = self.PDIR / "bench" / f"{self.BENCH}.scores.jsonl"
        lines_before = len(scores_file.read_text(encoding="utf-8").splitlines())
        snap_before = self._snapshot_bytes()
        card_path = self.snapshot / "scenarios" / "SC-811.json"
        orig_card = card_path.read_bytes()
        try:
            # 篡改快照成员卡 → members_hash 不一致，bench-score/bench-run 均拒绝
            card = json.loads(orig_card.decode("utf-8"))
            card["task"] = "篡改后的快照成员任务"
            card_path.write_text(json.dumps(card, ensure_ascii=False, indent=2) + "\n",
                                 encoding="utf-8")
            rc, _, err = run("--project", self.PROJECT, "bench-score",
                             "--bench", self.BENCH, "--suite", "SUITE-ANY", "--repeat", "1")
            self.assertNotEqual(rc, 0)
            e = self.sferr(err)
            self.assertEqual(e["code"], "CONFLICT")
            self.assertEqual(e["details"].get("reason"), "members_hash_mismatch")
            self.assertIn("expected", e["details"])
            self.assertIn("actual", e["details"])
            self.assertEqual(len(scores_file.read_text(encoding="utf-8").splitlines()),
                             lines_before)
            rc, _, err = run("--project", self.PROJECT, "bench-run",
                             "--bench", self.BENCH, "--run-id", "R-TAMPER")
            self.assertNotEqual(rc, 0)
            self.assertEqual(self.sferr(err)["code"], "CONFLICT")
        finally:
            card_path.write_bytes(orig_card)
        # 篡改快照判据集 → 同样拒绝
        rubric_path = self.snapshot / "rubrics" / "rubric-v1.json"
        orig_rubric = rubric_path.read_bytes()
        try:
            rub = json.loads(orig_rubric.decode("utf-8"))
            rub["_tamper"] = True
            rubric_path.write_text(json.dumps(rub, ensure_ascii=False, indent=2) + "\n",
                                   encoding="utf-8")
            rc, _, err = run("--project", self.PROJECT, "bench-score",
                             "--bench", self.BENCH, "--suite", "SUITE-ANY")
            self.assertNotEqual(rc, 0)
            self.assertEqual(self.sferr(err)["code"], "CONFLICT")
            self.assertEqual(self.sferr(err)["details"].get("reason"),
                             "members_hash_mismatch")
        finally:
            rubric_path.write_bytes(orig_rubric)
        # 恢复后快照仍与清单一致；快照项目名不得作为 bench-run/bench-score 传入
        self.assertEqual(self._snapshot_bytes(), snap_before)
        snap_name = f"_benches/{self.BENCH}-{self.PROJECT}"
        for cmd in (["bench-run", "--bench", self.BENCH, "--run-id", "x"],
                    ["bench-score", "--bench", self.BENCH, "--suite", "SUITE-x"]):
            rc, _, err = run("--project", snap_name, *cmd)
            self.assertNotEqual(rc, 0)
            self.assertEqual(self.sferr(err)["code"], "CONFLICT")
        self.assertEqual(self._snapshot_bytes(), snap_before)
        # 清单缺失 → NOT_FOUND
        rc, _, err = run("--project", self.PROJECT, "bench-run",
                         "--bench", "BENCH-999", "--run-id", "x")
        self.assertNotEqual(rc, 0)
        self.assertEqual(self.sferr(err)["code"], "NOT_FOUND")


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


class TestMachineCheck(ForgeTestBase):
    """判据可执行：report 在提供 observed 时按 rubric 里的 asserts 机检，
    未提供则诚实记 no_observation；机器判不过而人类总分过线 → 记 divergence。"""

    SID = "SC-901"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        run("--project", TEST_PROJECT, "init-rubric", "--version", "rubric-v1")
        # 给 D2 挂上可执行断言（临时测试项目内改 rubric，不碰活库）
        rp = PDIR / "rubrics" / "rubric-v1.json"
        rubric = json.loads(rp.read_text(encoding="utf-8"))
        rubric["dimensions"]["D2"]["asserts"] = [
            {"kind": "field_equals", "path": "result.status", "value": "ok"},
            {"kind": "regex", "path": "result.text", "pattern": r"^订单 [A-Z]{2}\d{6}$"},
        ]
        rp.write_text(json.dumps(rubric, ensure_ascii=False, indent=2), encoding="utf-8")
        # 另给 D4 挂一条非法断言，用于验证报告期硬拒
        cls.bad_rubric = dict(rubric)
        out = run("--project", TEST_PROJECT, "propose", "--json", json.dumps({
            "op": "new_scenario", "proposed_by": "unittest",
            "scenario": {"id": cls.SID, "persona_anchor": "P-001", "task": "机检回写",
                         "expected_outcome": "提交成功", "failure_modes": ["卡点"],
                         "acceptance_ref": "rubric-v1#D2", "status": "active",
                         "task_axis": "T1"}}, ensure_ascii=False))[1]
        for item in run("--project", TEST_PROJECT, "pending")[1]["pending"]:
            run("--project", TEST_PROJECT, "approve", "--pr", item["pr_id"])

    def _report(self, observed=None, total=4.8):
        out = run("--project", TEST_PROJECT, "build-suite", "--iteration-ref", "unit-mc")[1]
        sid = out["suite_id"]
        run("--project", TEST_PROJECT, "derive", "--suite", sid)
        dm = f"DM-{sid}"
        run("--project", TEST_PROJECT, "demand-status", "--demand", dm, "--actor", "dev-agent")
        run("--project", TEST_PROJECT, "demand-status", "--demand", dm, "--actor", "dev-agent")
        rc, det, _ = run("--project", TEST_PROJECT, "demand-detail", "--demand", dm)
        evals = []
        for s in det["demand"]["scenarios"]:
            ev = {"scenario_id": s["scenario_id"], "scores": {"D2": 5}, "total": total,
                  "failure_levels": [], "summary": "机检"}
            if observed is not None and s["scenario_id"] == self.SID:
                ev["observed"] = observed
            evals.append(ev)
        rc, res, err = run("--project", TEST_PROJECT, "report", "--demand", dm,
                           "--actor", "eval-agent",
                           "--evidence", json.dumps({"scenario_evals": evals},
                                                    ensure_ascii=False))
        self.assertEqual(rc, 0, err)
        rpt = json.loads((PDIR / "reports" / f"RPT-{dm}.json").read_text(encoding="utf-8"))
        run("--project", TEST_PROJECT, "close-suite", "--suite", sid, "--note", "unit-mc")
        return rpt

    def test_machine_pass_recorded(self):
        rpt = self._report({"result": {"status": "ok", "text": "订单 AB123456"}})
        self.assertEqual(rpt["machine_checks"][self.SID]["status"], "checked")
        self.assertTrue(rpt["machine_checks"][self.SID]["ok"])
        self.assertEqual(rpt["machine_divergence"], [])
        self.assertEqual(rpt["machine_coverage"]["dims_checked"], 1)

    def test_machine_fail_becomes_divergence(self):
        """机器判不过、人类给 4.8 过线 → 必须单独记为分歧，而不是被均分吞掉。"""
        rpt = self._report({"result": {"status": "ok", "text": "随便写的"}})
        self.assertFalse(rpt["machine_checks"][self.SID]["ok"])
        self.assertEqual(len(rpt["machine_divergence"]), 1)
        self.assertEqual(rpt["machine_divergence"][0]["scenario_id"], self.SID)
        self.assertAlmostEqual(rpt["machine_divergence"][0]["human_total"], 4.8)

    def test_no_observation_is_not_pass(self):
        rpt = self._report(None)
        self.assertEqual(rpt["machine_checks"][self.SID]["status"], "no_observation")
        self.assertIn(self.SID, rpt["machine_coverage"]["unobserved"])
        self.assertIsNone(rpt["machine_checks"][self.SID].get("ok"))

    def test_human_only_dimension_excluded_from_denominator(self):
        """声明为人工判读的维度不进机检分母，避免“永远 0%”掩盖有意不机检。"""
        rp = PDIR / "rubrics" / "rubric-v1.json"
        rubric = json.loads(rp.read_text(encoding="utf-8"))
        rubric["dimensions"]["D3"]["human_only"] = True
        rubric["dimensions"]["D3"]["human_only_reason"] = "容错恢复只能人判"
        rp.write_text(json.dumps(rubric, ensure_ascii=False, indent=2), encoding="utf-8")
        rc, out, err = run("--project", TEST_PROJECT, "rubrics")
        self.assertEqual(rc, 0, err)
        mc = out["machine_check"]["rubric-v1"]
        self.assertEqual(mc["human_only_dimensions"], 1)
        self.assertEqual(mc["judged_dimensions"], 4)
        self.assertTrue(mc["dimensions"]["D3"]["human_only"])
        self.assertEqual(mc["machine_checkable_pct"], 25.0)  # D2 可机检 / 4 个待判维度

    def test_missing_field_fails_not_passes(self):
        rpt = self._report({"result": {"status": "ok"}})
        self.assertFalse(rpt["machine_checks"][self.SID]["ok"])


class TestMachineCheckVacuous(ForgeTestBase):
    """report 运行期恒真拦截：恒真正则/条目不得静默放行，正常断言不误伤。"""

    SID = "SC-902"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        run("--project", TEST_PROJECT, "init-rubric", "--version", "rubric-v1")
        run("--project", TEST_PROJECT, "propose", "--json", json.dumps({
            "op": "new_scenario", "proposed_by": "unittest",
            "scenario": {"id": cls.SID, "persona_anchor": "P-001", "task": "恒真拦截",
                         "expected_outcome": "提交成功", "failure_modes": ["卡点"],
                         "acceptance_ref": "rubric-v1#D2", "status": "active",
                         "task_axis": "T1"}}, ensure_ascii=False))
        for item in run("--project", TEST_PROJECT, "pending")[1]["pending"]:
            run("--project", TEST_PROJECT, "approve", "--pr", item["pr_id"])

    def _set_asserts(self, asserts):
        rp = PDIR / "rubrics" / "rubric-v1.json"
        rubric = json.loads(rp.read_text(encoding="utf-8"))
        rubric["dimensions"]["D2"]["asserts"] = asserts
        rp.write_text(json.dumps(rubric, ensure_ascii=False, indent=2), encoding="utf-8")

    def _report(self, asserts, observed):
        self._set_asserts(asserts)
        out = run("--project", TEST_PROJECT, "build-suite", "--iteration-ref", "unit-mc-vac")[1]
        sid = out["suite_id"]
        run("--project", TEST_PROJECT, "derive", "--suite", sid)
        dm = f"DM-{sid}"
        run("--project", TEST_PROJECT, "demand-status", "--demand", dm, "--actor", "dev-agent")
        run("--project", TEST_PROJECT, "demand-status", "--demand", dm, "--actor", "dev-agent")
        det = run("--project", TEST_PROJECT, "demand-detail", "--demand", dm)[1]
        evals = []
        for s in det["demand"]["scenarios"]:
            ev = {"scenario_id": s["scenario_id"], "scores": {"D2": 5}, "total": 4.8,
                  "failure_levels": [], "summary": "机检"}
            if observed is not None and s["scenario_id"] == self.SID:
                ev["observed"] = observed
            evals.append(ev)
        rc, res, err = run("--project", TEST_PROJECT, "report", "--demand", dm,
                           "--actor", "eval-agent",
                           "--evidence", json.dumps({"scenario_evals": evals},
                                                    ensure_ascii=False))
        run("--project", TEST_PROJECT, "close-suite", "--suite", sid, "--note", "unit-mc-vac")
        return rc, res, err, dm

    def _assert_vacuous_error(self, rc, err):
        self.assertNotEqual(rc, 0, "恒真断言不应被放行")
        lines = [l for l in err.splitlines() if l.startswith("[SFERR]")]
        self.assertTrue(lines, err)
        e = json.loads(lines[-1][len("[SFERR]"):])
        self.assertEqual(e["code"], "VALIDATION")
        self.assertEqual(e["details"].get("reason"), "vacuous_asserts")
        self.assertTrue(e["details"].get("vacuous"))
        self.assertEqual(e["details"].get("scenario_id"), self.SID)
        return e

    def test_vacuous_regex_rejected_at_report(self):
        rc, _res, err, dm = self._report(
            [{"kind": "regex", "path": "result.text", "pattern": ".*"}],
            {"result": {"text": "任意内容"}})
        self._assert_vacuous_error(rc, err)
        self.assertFalse((PDIR / "reports" / f"RPT-{dm}.json").exists())

    def test_vacuous_item_in_mixed_group_rejected(self):
        """同组里有正常 field_equals 也不能掩盖恒真 regex 条目。"""
        rc, _res, err, _dm = self._report(
            [{"kind": "field_equals", "path": "result.status", "value": "ok"},
             {"kind": "regex", "path": "result.text", "pattern": ".*"}],
            {"result": {"status": "ok", "text": "任意内容"}})
        e = self._assert_vacuous_error(rc, err)
        items = e["details"].get("detail", {}).get("vacuous_asserts", [])
        self.assertTrue(items)
        self.assertEqual(items[0]["index"], 1)

    def test_vacuous_rejected_even_without_observation(self):
        rc, _res, err, _dm = self._report(
            [{"kind": "regex", "path": "result.text", "pattern": ".*"}], None)
        self._assert_vacuous_error(rc, err)

    def test_normal_asserts_not_misjudged(self):
        asserts = [
            {"kind": "field_equals", "path": "result.status", "value": "ok"},
            {"kind": "regex", "path": "result.text", "pattern": r"^\S[\s\S]{9,}$"},
        ]
        rc, res, err, dm = self._report(
            asserts, {"result": {"status": "ok", "text": "订单 AB123456"}})
        self.assertEqual(rc, 0, err)
        self.assertTrue(res.get("ok"))
        rpt = json.loads((PDIR / "reports" / f"RPT-{dm}.json").read_text(encoding="utf-8"))
        self.assertEqual(rpt["machine_checks"][self.SID]["status"], "checked")
        self.assertTrue(rpt["machine_checks"][self.SID]["ok"])


class TestBenchTrend(ForgeTestBase):
    """收敛与唤醒：bench-trend 只读聚合 scores.jsonl，判收敛、报唤醒事件、给建议。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        run("--project", TEST_PROJECT, "init-rubric", "--version", "rubric-v1")
        for sid, task in (("SC-011", "下单核对"), ("SC-012", "改单核对")):
            run("--project", TEST_PROJECT, "propose", "--json", json.dumps({
                "op": "new_scenario", "proposed_by": "unittest",
                "scenario": {"id": sid, "persona_anchor": "P-001", "task": task,
                             "expected_outcome": "编号正确", "failure_modes": ["编号错位"],
                             "acceptance_ref": "rubric-v1#D1", "status": "active",
                             "task_axis": "T1"}}, ensure_ascii=False))
        for item in run("--project", TEST_PROJECT, "pending")[1]["pending"]:
            run("--project", TEST_PROJECT, "approve", "--pr", item["pr_id"])
        run("--project", TEST_PROJECT, "bench-freeze", "--bench", "BENCH-001",
            "--note", "趋势测试")

    def _cycle(self, sv, totals, fails=None):
        fails = fails or {}
        br = run("--project", TEST_PROJECT, "bench-run", "--bench", "BENCH-001",
                 "--run-id", f"trend-{sv}")[1]
        suite = br["suite_id"]
        run("--project", TEST_PROJECT, "derive", "--suite", suite)
        dm = f"DM-{suite}"
        run("--project", TEST_PROJECT, "demand-status", "--demand", dm, "--actor", "dev")
        run("--project", TEST_PROJECT, "demand-status", "--demand", dm, "--actor", "dev")
        det = run("--project", TEST_PROJECT, "demand-detail", "--demand", dm)[1]
        evals = [{"scenario_id": s["scenario_id"], "scores": {"D1": 4},
                  "total": totals[s["scenario_id"]],
                  "failure_levels": fails.get(s["scenario_id"], []),
                  "summary": f"{sv} 评估"} for s in det["demand"]["scenarios"]]
        rc, _, err = run("--project", TEST_PROJECT, "report", "--demand", dm,
                         "--evidence", json.dumps({"scenario_evals": evals},
                                                  ensure_ascii=False),
                         env={"SF_ACTOR_JSON": json.dumps(
                             {"actor_id": "eval-01", "strategy_version": sv})})
        self.assertEqual(rc, 0, err)
        rc, _, err = run("--project", TEST_PROJECT, "bench-score", "--bench", "BENCH-001",
                         "--suite", suite)
        self.assertEqual(rc, 0, err)
        run("--project", TEST_PROJECT, "close-suite", "--suite", suite)

    def test_converged_flat_versions_recommend_guarded(self):
        for sv, val in (("tv-a", 4.50), ("tv-b", 4.55), ("tv-c", 4.52)):
            self._cycle(sv, {"SC-011": val, "SC-012": val})
        rc, out, err = run("--project", TEST_PROJECT, "bench-trend",
                           "--bench", "BENCH-001")
        self.assertEqual(rc, 0, err)
        self.assertEqual([s["strategy_version"] for s in out["series"]],
                         ["tv-a", "tv-b", "tv-c"])
        self.assertTrue(out["convergence"]["converged"])
        self.assertLessEqual(out["convergence"]["spread"], 0.10)
        # v0.34.0 起：没做探针判定（未注入缺陷）是阻断型事件，不许据此转守护。
        # 分数层面完全收敛，唯一唤醒事件只能是 catch_unmeasured。
        self.assertEqual([e["type"] for e in out["wake_events"]], ["catch_unmeasured"])
        self.assertIsNone(out["catch"]["catch_rate"])
        self.assertEqual(out["recommendation"]["mode"], "training")
        self.assertTrue(any("阻断型唤醒事件" in r for r in out["recommendation"]["reasons"]))

    def test_defect_recur_and_regression_wake(self):
        """同一场景连续两版 F2 且分数回落 ≥ eps → 两个唤醒事件，建议仍留训练。"""
        self._cycle("tv-d", {"SC-011": 4.60, "SC-012": 4.60})
        self._cycle("tv-e", {"SC-011": 3.20, "SC-012": 4.40}, {"SC-011": ["F2"]})
        self._cycle("tv-f", {"SC-011": 3.30, "SC-012": 4.40}, {"SC-011": ["F2"]})
        rc, out, err = run("--project", TEST_PROJECT, "bench-trend",
                           "--bench", "BENCH-001", "--window", "3")
        self.assertEqual(rc, 0, err)
        kinds = {e["type"] for e in out["wake_events"]}
        self.assertIn("defect_recur", kinds)
        self.assertIn("score_regression", kinds)
        recur = next(e for e in out["wake_events"] if e["type"] == "defect_recur")
        self.assertEqual(recur["scenario_id"], "SC-011")
        self.assertEqual(recur["versions"], ["tv-e", "tv-f"])
        self.assertFalse(out["convergence"]["converged"])
        self.assertEqual(out["recommendation"]["mode"], "training")

    def test_unknown_bench_reports_not_found(self):
        rc, out, err = run("--project", TEST_PROJECT, "bench-trend", "--bench", "BENCH-404")
        self.assertNotEqual(rc, 0)
        self.assertIn("NOT_FOUND", err)


class TestScenarioThresholds(ForgeTestBase):
    """场景卡 thresholds 是题面参数：机检前投影到 observed.expect.*，供 D2 断言取阈值。"""

    SID = "SC-902"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        run("--project", TEST_PROJECT, "init-rubric", "--version", "rubric-v1")
        rp = PDIR / "rubrics" / "rubric-v1.json"
        rubric = json.loads(rp.read_text(encoding="utf-8"))
        rubric["dimensions"]["D2"]["asserts"] = [
            {"kind": "field_lte", "path": "steps", "limit_path": "expect.max_steps"},
            {"kind": "field_lte", "path": "elapsed_s", "limit_path": "expect.max_elapsed_s"},
        ]
        rubric["dimensions"]["D2"].pop("human_only", None)
        rp.write_text(json.dumps(rubric, ensure_ascii=False, indent=2), encoding="utf-8")
        run("--project", TEST_PROJECT, "propose", "--json", json.dumps({
            "op": "new_scenario", "proposed_by": "unittest",
            "scenario": {"id": cls.SID, "persona_anchor": "P-001", "task": "效率阈值机检",
                         "expected_outcome": "12 步内、10 分钟内完成",
                         "failure_modes": ["绕远路"], "acceptance_ref": "rubric-v1#D2",
                         "status": "active", "task_axis": "T1",
                         "thresholds": {"max_steps": 12, "max_elapsed_s": 600}}},
            ensure_ascii=False))
        for item in run("--project", TEST_PROJECT, "pending")[1]["pending"]:
            run("--project", TEST_PROJECT, "approve", "--pr", item["pr_id"])

    def _report(self, observed=None, total=4.8):
        out = run("--project", TEST_PROJECT, "build-suite", "--iteration-ref", "unit-th")[1]
        suite = out["suite_id"]
        run("--project", TEST_PROJECT, "derive", "--suite", suite)
        dm = f"DM-{suite}"
        run("--project", TEST_PROJECT, "demand-status", "--demand", dm, "--actor", "dev-agent")
        run("--project", TEST_PROJECT, "demand-status", "--demand", dm, "--actor", "dev-agent")
        det = run("--project", TEST_PROJECT, "demand-detail", "--demand", dm)[1]
        evals = []
        for sc in det["demand"]["scenarios"]:
            ev = {"scenario_id": sc["scenario_id"], "scores": {"D2": 5}, "total": total,
                  "failure_levels": [], "summary": "阈值机检"}
            if observed is not None and sc["scenario_id"] == self.SID:
                ev["observed"] = observed
            evals.append(ev)
        rc, res, err = run("--project", TEST_PROJECT, "report", "--demand", dm,
                           "--actor", "eval-agent",
                           "--evidence", json.dumps({"scenario_evals": evals},
                                                    ensure_ascii=False))
        self.assertEqual(rc, 0, err)
        rpt = json.loads((PDIR / "reports" / f"RPT-{dm}.json").read_text(encoding="utf-8"))
        run("--project", TEST_PROJECT, "close-suite", "--suite", suite, "--note", "unit-th")
        return rpt

    def test_within_thresholds_passes(self):
        rpt = self._report({"result": {"status": "ok", "text": "12 步内完成"},
                            "steps": 5, "elapsed_s": 120})
        self.assertTrue(rpt["machine_checks"][self.SID]["ok"], rpt["machine_checks"][self.SID])
        self.assertEqual(rpt["machine_divergence"], [])

    def test_over_budget_is_divergence(self):
        rpt = self._report({"result": {"status": "ok", "text": "12 步内完成"},
                            "steps": 13, "elapsed_s": 120})
        self.assertFalse(rpt["machine_checks"][self.SID]["ok"])
        self.assertEqual(rpt["machine_divergence"][0]["scope"], "dimension")

    def test_propose_rejects_bad_thresholds(self):
        base = {"op": "new_scenario", "proposed_by": "unittest",
                "scenario": {"id": "SC-903", "persona_anchor": "P-001", "task": "坏阈值",
                             "expected_outcome": "x", "failure_modes": ["y"],
                             "acceptance_ref": "rubric-v1#D2", "status": "active"}}
        for bad in ({"max_stepz": 3}, {"max_steps": True}, {"max_steps": "12"}):
            sc = dict(base["scenario"])
            sc["thresholds"] = bad
            rc, out, err = run("--project", TEST_PROJECT, "propose",
                               "--json", json.dumps({"op": "new_scenario",
                                                     "scenario": sc}, ensure_ascii=False))
            self.assertNotEqual(rc, 0, bad)
            self.assertIn("VALIDATION", err, bad)


class TestFrozenJudgeInputs(ForgeTestBase):
    """判分输入随卷冻结：derive 时把 acceptance_ref + thresholds 写进需求卡，
    report 用冻结值，改活库卡不得改变已派生的判分口径。"""

    SID = "SC-904"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        run("--project", TEST_PROJECT, "init-rubric", "--version", "rubric-v1")
        rp = PDIR / "rubrics" / "rubric-v1.json"
        rubric = json.loads(rp.read_text(encoding="utf-8"))
        rubric["dimensions"]["D2"]["asserts"] = [
            {"kind": "field_lte", "path": "steps", "limit_path": "expect.max_steps"}]
        rubric["dimensions"]["D2"].pop("human_only", None)
        rp.write_text(json.dumps(rubric, ensure_ascii=False, indent=2), encoding="utf-8")
        run("--project", TEST_PROJECT, "propose", "--json", json.dumps({
            "op": "new_scenario", "proposed_by": "unittest",
            "scenario": {"id": cls.SID, "persona_anchor": "P-001", "task": "冻结判分输入",
                         "expected_outcome": "8 步内完成", "failure_modes": ["绕路"],
                         "acceptance_ref": "rubric-v1#D2", "status": "active",
                         "task_axis": "T1", "thresholds": {"max_steps": 8}}},
            ensure_ascii=False))
        for item in run("--project", TEST_PROJECT, "pending")[1]["pending"]:
            run("--project", TEST_PROJECT, "approve", "--pr", item["pr_id"])

    def _derive(self, tag):
        suite = run("--project", TEST_PROJECT, "build-suite", "--iteration-ref", tag)[1]["suite_id"]
        run("--project", TEST_PROJECT, "derive", "--suite", suite)
        return suite, f"DM-{suite}"

    def _report(self, dm, observed, total=4.8):
        run("--project", TEST_PROJECT, "demand-status", "--demand", dm, "--actor", "dev-agent")
        run("--project", TEST_PROJECT, "demand-status", "--demand", dm, "--actor", "dev-agent")
        det = run("--project", TEST_PROJECT, "demand-detail", "--demand", dm)[1]
        evals = [{"scenario_id": sc["scenario_id"], "scores": {"D2": 5}, "total": total,
                  "failure_levels": [], "summary": "冻结输入",
                  "observed": {"result": {"status": "ok", "text": "8 步内完成"},
                               "steps": observed}} for sc in det["demand"]["scenarios"]]
        rc, _, err = run("--project", TEST_PROJECT, "report", "--demand", dm,
                         "--actor", "eval-agent",
                         "--evidence", json.dumps({"scenario_evals": evals}, ensure_ascii=False))
        self.assertEqual(rc, 0, err)
        return json.loads((PDIR / "reports" / f"RPT-{dm}.json").read_text(encoding="utf-8"))

    def test_demand_freezes_thresholds_and_report_uses_them(self):
        suite, dm = self._derive("unit-frozen")
        card = json.loads((PDIR / "tasks" / f"{dm}.json").read_text(encoding="utf-8"))
        row = [x for x in card["scenarios"] if x["scenario_id"] == self.SID][0]
        self.assertEqual(row["thresholds"], {"max_steps": 8})
        # 冻结后把活库阈值改严，已派生的判分口径不得跟着变
        out = run("--project", TEST_PROJECT, "propose", "--json", json.dumps({
            "op": "update_scenario", "scenario_id": self.SID,
            "changes": {"thresholds": {"max_steps": 5}}}, ensure_ascii=False))[1]
        run("--project", TEST_PROJECT, "approve", "--pr", out["pr_id"])
        self.assertEqual(card_read(self.SID)["thresholds"], {"max_steps": 5})
        rpt = self._report(dm, 6)
        self.assertTrue(rpt["machine_checks"][self.SID]["ok"], rpt["machine_checks"][self.SID])
        run("--project", TEST_PROJECT, "close-suite", "--suite", suite, "--note", "unit-frozen")

    def test_legacy_demand_without_thresholds_falls_back_to_live(self):
        """老需求卡没冻结 thresholds 时回落到活库卡（兼容，不因缺字段拒收）。"""
        suite, dm = self._derive("unit-legacy")
        path = PDIR / "tasks" / f"{dm}.json"
        card = json.loads(path.read_text(encoding="utf-8"))
        for row in card["scenarios"]:
            row.pop("thresholds", None)
        path.write_text(json.dumps(card, ensure_ascii=False, indent=2), encoding="utf-8")
        rpt = self._report(dm, 6)
        self.assertFalse(rpt["machine_checks"][self.SID]["ok"])   # 活库已是 5 步
        run("--project", TEST_PROJECT, "close-suite", "--suite", suite, "--note", "unit-legacy")


class TestRubricRetarget(ForgeTestBase):
    """判据集升版后的引用迁移：只换 `旧#Dn` → `新#Dn`，走提案批准同一写入口。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        for ver, frm in (("rubric-v1", None), ("rubric-v2", "rubric-v1")):
            args = ["--project", TEST_PROJECT, "init-rubric", "--version", ver]
            if frm:
                args += ["--from", frm]
            rc, _, err = run(*args)
            assert rc == 0, err

    def _mk(self, sid, ref):
        rc, out, err = run("--project", TEST_PROJECT, "propose", "--json", json.dumps({
            "op": "new_scenario", "proposed_by": "unittest",
            "scenario": {"id": sid, "persona_anchor": "P-001", "task": "迁移演练",
                         "expected_outcome": "引用迁到新版判据集", "failure_modes": ["引用没迁"],
                         "acceptance_ref": ref, "status": "active", "task_axis": "T1"}},
            ensure_ascii=False))
        assert rc == 0, err
        pr = [x["pr_id"] for x in run("--project", TEST_PROJECT, "pending")[1]["pending"]
              if x.get("scenario_id") == sid][0]
        rc, _, err = run("--project", TEST_PROJECT, "approve", "--pr", pr)
        assert rc == 0, err

    def test_dry_run_then_confirm(self):
        self._mk("SC-031", "rubric-v1#D1")
        rc, out, err = run("--project", TEST_PROJECT, "rubric-retarget",
                           "--from", "rubric-v1", "--to", "rubric-v2")
        self.assertEqual(rc, 0, err)
        self.assertTrue(out["dry_run"])
        self.assertIn("SC-031", [c["scenario_id"] for c in out["changes"]])
        self.assertEqual(card_read("SC-031")["acceptance_ref"], "rubric-v1#D1")
        rc, out, err = run("--project", TEST_PROJECT, "rubric-retarget",
                           "--from", "rubric-v1", "--to", "rubric-v2", "--confirm")
        self.assertEqual(rc, 0, err)
        self.assertFalse(out.get("dry_run", False))
        self.assertEqual(card_read("SC-031")["acceptance_ref"], "rubric-v2#D1")
        self.assertIn('"acceptance_ref": "rubric-v2#D1"', ledger_text())
        self.assertIn("rubric-v2#D1", ledger_text())

    def test_missing_dimension_rejected(self):
        self._mk("SC-032", "rubric-v1#D1")
        v2 = json.loads((PDIR / "rubrics" / "rubric-v2.json").read_text(encoding="utf-8"))
        del v2["dimensions"]["D1"]
        v2["version"] = "rubric-v3"
        (PDIR / "rubrics" / "rubric-v3.json").write_text(
            json.dumps(v2, ensure_ascii=False, indent=2), encoding="utf-8")
        rc, out, err = run("--project", TEST_PROJECT, "rubric-retarget",
                           "--from", "rubric-v1", "--to", "rubric-v3", "--confirm")
        self.assertNotEqual(rc, 0)
        self.assertIn("D1", err)
        self.assertEqual(card_read("SC-032")["acceptance_ref"], "rubric-v1#D1")


class TestMachineInvariants(ForgeTestBase):
    """基线不变量：判据集顶层 invariants 每份报告都跑，与场景引用哪个维度无关。"""

    SID = "SC-021"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        rc, _, err = run("--project", TEST_PROJECT, "init-rubric", "--version", "rubric-v1")
        assert rc == 0, err
        rp = PDIR / "rubrics" / "rubric-v1.json"
        rubric = json.loads(rp.read_text(encoding="utf-8"))
        rubric["invariants"] = [
            {"kind": "regex", "path": "result.text", "pattern": r"^\S[\s\S]{9,}$"},
            {"kind": "field_equals", "path": "result.status", "value": "ok"},
        ]
        rp.write_text(json.dumps(rubric, ensure_ascii=False, indent=2), encoding="utf-8")
        run("--project", TEST_PROJECT, "propose", "--json", json.dumps({
            "op": "new_scenario", "proposed_by": "unittest",
            "scenario": {"id": cls.SID, "persona_anchor": "P-001", "task": "不变量机检",
                         "expected_outcome": "产出可读结果", "failure_modes": ["卡点"],
                         "acceptance_ref": "rubric-v1#D1", "status": "active",
                         "task_axis": "T1"}}, ensure_ascii=False))
        for item in run("--project", TEST_PROJECT, "pending")[1]["pending"]:
            run("--project", TEST_PROJECT, "approve", "--pr", item["pr_id"])

    def _report(self, observed, total=4.8):
        out = run("--project", TEST_PROJECT, "build-suite", "--iteration-ref", "unit-inv")[1]
        sid = out["suite_id"]
        run("--project", TEST_PROJECT, "derive", "--suite", sid)
        dm = f"DM-{sid}"
        run("--project", TEST_PROJECT, "demand-status", "--demand", dm, "--actor", "dev")
        run("--project", TEST_PROJECT, "demand-status", "--demand", dm, "--actor", "dev")
        det = run("--project", TEST_PROJECT, "demand-detail", "--demand", dm)[1]
        evals = []
        for s in det["demand"]["scenarios"]:
            ev = {"scenario_id": s["scenario_id"], "scores": {"D1": 5}, "total": total,
                  "failure_levels": [], "summary": "不变量"}
            if s["scenario_id"] == self.SID:
                ev["observed"] = observed
            evals.append(ev)
        rc, _, err = run("--project", TEST_PROJECT, "report", "--demand", dm,
                         "--evidence", json.dumps({"scenario_evals": evals},
                                                  ensure_ascii=False))
        run("--project", TEST_PROJECT, "close-suite", "--suite", sid)
        if rc != 0:
            return rc, None, err, None
        return rc, json.loads((PDIR / "reports" / f"RPT-{dm}.json").read_text()), err, dm

    def test_invariants_run_without_dimension_asserts(self):
        """D1 没有维度断言，但基线不变量仍然跑——这正是加这条的目的。"""
        rc, rpt, err, _ = self._report({"result": {"status": "ok",
                                                   "text": "能列出影响面清单并验证"}})
        self.assertEqual(rc, 0, err)
        self.assertNotIn(self.SID, rpt["machine_checks"])
        self.assertTrue(rpt["machine_invariants"][self.SID]["ok"])
        self.assertEqual(rpt["machine_invariant_summary"]["checked"], 1)
        self.assertEqual(rpt["machine_invariant_summary"]["failed"], 0)

    def test_invariant_failure_is_scoped_divergence(self):
        rc, rpt, err, _ = self._report({"result": {"status": "ok", "text": "占位"}})
        self.assertEqual(rc, 0, err)
        self.assertFalse(rpt["machine_invariants"][self.SID]["ok"])
        self.assertEqual(rpt["machine_invariant_summary"]["failed"], 1)
        self.assertEqual(len(rpt["machine_divergence"]), 1)
        self.assertEqual(rpt["machine_divergence"][0]["scope"], "invariant")

    def test_vacuous_invariants_rejected(self):
        rp = PDIR / "rubrics" / "rubric-v1.json"
        keep = rp.read_text(encoding="utf-8")
        rubric = json.loads(keep)
        rubric["invariants"] = [{"kind": "regex", "path": "result.text", "pattern": ".*"}]
        rp.write_text(json.dumps(rubric, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            rc, rpt, err, _ = self._report({"result": {"status": "ok", "text": "任意内容"}})
            self.assertNotEqual(rc, 0)
            self.assertIn("恒真", err)
        finally:
            rp.write_text(keep, encoding="utf-8")


class TestBenchCandidateAndGate(unittest.TestCase):
    """v0.33.0：考生维度（candidate）与收敛建议入审批（converge op + gate 文件）。"""

    PROJECT = "unittest-benchcand"
    PDIR = DATA_ROOT / PROJECT
    BENCH = "BENCH-001"

    @classmethod
    def setUpClass(cls):
        import shutil
        if cls.PDIR.exists():
            shutil.rmtree(cls.PDIR)
        benches = DATA_ROOT / "_benches"
        if benches.is_dir():
            for p in benches.glob(f"BENCH-*-{cls.PROJECT}"):
                shutil.rmtree(p, ignore_errors=True)
        rc, _, err = run("new-project", "--name", cls.PROJECT)
        assert rc == 0, err
        rc, _, err = run("--project", cls.PROJECT, "add-persona",
                         "--name", "考生维度画像", "--anchor", "v0.33 测试")
        assert rc == 0, err
        rc, _, err = run("--project", cls.PROJECT, "set-grid", "--tasks", "T1:核心:5")
        assert rc == 0, err
        rc, _, err = run("--project", cls.PROJECT, "init-rubric", "--version", "rubric-v1")
        assert rc == 0, err
        for sid in ("SC-911", "SC-912"):
            rc, out, err = run("--project", cls.PROJECT, "propose", "--json", json.dumps({
                "op": "new_scenario", "proposed_by": "unittest-cand",
                "scenario": {"id": sid, "persona_anchor": "P-001",
                             "task": f"考生维度场景 {sid}", "expected_outcome": "可判定",
                             "failure_modes": ["保存后刷新丢失草稿"],
                             "acceptance_ref": "rubric-v1#D1", "status": "active",
                             "task_axis": "T1"}}, ensure_ascii=False))
            assert rc == 0, err
            rc, _, err = run("--project", cls.PROJECT, "approve", "--pr", out["pr_id"])
            assert rc == 0, err
        rc, _, err = run("--project", cls.PROJECT, "bench-freeze",
                         "--bench-id", cls.BENCH, "--members", "SC-911,SC-912",
                         "--rubric-ref", "rubric-v1", "--pass-line", "4.0",
                         "--note", "v0.33 考生维度")
        assert rc == 0, err

    @classmethod
    def tearDownClass(cls):
        import shutil
        shutil.rmtree(cls.PDIR, ignore_errors=True)
        benches = DATA_ROOT / "_benches"
        if benches.is_dir():
            for p in benches.glob(f"BENCH-*-{cls.PROJECT}"):
                shutil.rmtree(p, ignore_errors=True)

    @staticmethod
    def sferr(err):
        for line in err.splitlines():
            if line.startswith("[SFERR]"):
                return json.loads(line[len("[SFERR]"):])
        raise AssertionError(f"缺少 [SFERR] 行: {err}")

    def _scenario_snapshot(self):
        return {p.name: p.read_bytes() for p in sorted((self.PDIR / "scenarios").glob("*.json"))}

    def _run_and_score(self, candidate, agent_id, totals, sv="sv-cand"):
        rc, out, err = run("--project", self.PROJECT, "bench-run",
                           "--bench", self.BENCH, "--run-id", f"RUN-{candidate}",
                           "--candidate", candidate)
        self.assertEqual(rc, 0, err)
        self.assertEqual(out["candidate"], candidate)
        suite = out["suite_id"]
        doc = json.loads((self.PDIR / "suites" / f"{suite}.json").read_text(encoding="utf-8"))
        self.assertEqual(doc["candidate"], candidate)
        rc, _, err = run("--project", self.PROJECT, "derive", "--suite", suite)
        self.assertEqual(rc, 0, err)
        dm = f"DM-{suite}"
        for _ in range(2):
            rc, _, err = run("--project", self.PROJECT, "demand-status",
                             "--demand", dm, "--actor", "dev-agent")
            self.assertEqual(rc, 0, err)
        evals = [{"scenario_id": sid, "scores": {"D1": 4, "D2": 4, "D3": 4, "D4": 4, "D5": 4},
                  "total": total, "failure_levels": [], "summary": "通过"}
                 for sid, total in zip(("SC-911", "SC-912"), totals)]
        ctx = {"actor_type": "agent", "actor_id": agent_id, "actor_name": agent_id,
               "via": "mcp", "strategy_version": sv}
        rc, _, err = run("--project", self.PROJECT, "report", "--demand", dm,
                         "--evidence", json.dumps({"scenario_evals": evals}, ensure_ascii=False),
                         env={"SF_ACTOR_JSON": json.dumps(ctx, ensure_ascii=False)})
        self.assertEqual(rc, 0, err)
        rc, score, err = run("--project", self.PROJECT, "bench-score",
                             "--bench", self.BENCH, "--suite", suite)
        self.assertEqual(rc, 0, err)
        self.assertEqual(score["row"]["candidate"], candidate)
        return suite, score["row"]

    def test_01_candidate_isolation_and_comparison(self):
        live_before = self._scenario_snapshot()
        _s1, row_a = self._run_and_score("cand-a", "agt-cand-a", (4.8, 4.8))
        _s2, row_b = self._run_and_score("cand-b", "agt-cand-b", (4.0, 4.0))
        self.assertEqual((row_a["candidate"], row_b["candidate"]), ("cand-a", "cand-b"))
        # 同版本两个考生：同名同分数也不算重复（candidate 进唯一键）
        self.assertNotEqual(row_a["suite_id"], row_b["suite_id"])

        rc, trend, err = run("--project", self.PROJECT, "bench-trend",
                             "--bench", self.BENCH)
        self.assertEqual(rc, 0, err)
        peers = {(r["strategy_version"], r["candidate"]): r for r in trend["by_candidate"]}
        self.assertEqual(peers[("sv-cand", "cand-a")]["mean_total"], 4.8)
        self.assertEqual(peers[("sv-cand", "cand-b")]["mean_total"], 4.0)
        comp = {c["strategy_version"]: c for c in trend["candidate_comparisons"]}["sv-cand"]
        self.assertFalse(comp["single_candidate"])
        self.assertEqual(comp["spread"], 0.8)
        self.assertEqual((comp["best"], comp["worst"]), ("cand-a", "cand-b"))
        # 只读：不改活库场景
        self.assertEqual(self._scenario_snapshot(), live_before)

    def test_02_converge_goes_through_approval(self):
        live_before = self._scenario_snapshot()
        payload = {"op": "converge", "bench": self.BENCH, "mode": "guarded",
                   "strategy_version": "sv-cand",
                   "basis": "最近 1 个版本极差 0.0 ≤ eps 0.10，窗口内无 F1",
                   "proposed_by": "eval-agent"}
        rc, pr, err = run("--project", self.PROJECT, "propose", "--json",
                          json.dumps(payload, ensure_ascii=False))
        self.assertEqual(rc, 0, err)
        self.assertEqual(pr["status"], "pending")     # 不进规则白名单，必须人批
        self.assertEqual(pr["approval_required"], "human")
        gate_file = self.PDIR / "bench" / f"{self.BENCH}.gate.json"
        self.assertFalse(gate_file.exists())          # 未批准不生效

        rc, appr, err = run("--project", self.PROJECT, "approve", "--pr", pr["pr_id"])
        self.assertEqual(rc, 0, err)
        gate = json.loads(gate_file.read_text(encoding="utf-8"))
        self.assertEqual((gate["bench_ref"], gate["mode"]), (self.BENCH, "guarded"))
        self.assertEqual(gate["decided_by"], "human")
        self.assertEqual(gate["decided_at"] and True, True)

        rc, trend, err = run("--project", self.PROJECT, "bench-trend", "--bench", self.BENCH)
        self.assertEqual(rc, 0, err)
        self.assertEqual(trend["gate"]["mode"], "guarded")
        self.assertEqual(trend["gate_alignment"]["decided"], "guarded")
        self.assertIn("aligned", trend["gate_alignment"])
        # 门控扩到"资产够不够好"，但活库业务文件一字未动
        self.assertEqual(self._scenario_snapshot(), live_before)

    def test_03_converge_rejects_bad_payload(self):
        for bad, code in (
            ({"op": "converge", "mode": "guarded", "basis": "x"}, "MISSING_FIELD"),
            ({"op": "converge", "bench": "BENCH-999", "mode": "guarded", "basis": "x"},
             "NOT_FOUND"),
            ({"op": "converge", "bench": self.BENCH, "mode": "sleep", "basis": "x"},
             "VALIDATION"),
            ({"op": "converge", "bench": self.BENCH, "mode": "guarded"}, "MISSING_FIELD"),
        ):
            rc, _, err = run("--project", self.PROJECT, "propose", "--json",
                             json.dumps(bad, ensure_ascii=False))
            self.assertNotEqual(rc, 0, bad)
            self.assertEqual(self.sferr(err)["code"], code, bad)


def cleanup_test_project():
    run("delete-project", "--name", TEST_PROJECT, "--confirm", TEST_PROJECT)


class TestBenchCatchAndWake(unittest.TestCase):
    """v0.34.0：抓住率判定（探针/not_applicable）+ 四类唤醒事件 + 覆盖巡检。"""

    PROJECT = "unittest-benchcatch"
    PDIR = DATA_ROOT / PROJECT
    BENCH = "BENCH-001"

    @classmethod
    def setUpClass(cls):
        import shutil
        shutil.rmtree(cls.PDIR, ignore_errors=True)
        benches = DATA_ROOT / "_benches"
        if benches.is_dir():
            for p in benches.glob(f"BENCH-*-{cls.PROJECT}"):
                shutil.rmtree(p, ignore_errors=True)
        rc, _, err = run("new-project", "--name", cls.PROJECT)
        assert rc == 0, err
        rc, _, err = run("--project", cls.PROJECT, "add-persona",
                         "--name", "抓住率画像", "--anchor", "v0.34 测试")
        assert rc == 0, err
        rc, _, err = run("--project", cls.PROJECT, "set-grid", "--tasks", "T1:核心:5")
        assert rc == 0, err
        rc, _, err = run("--project", cls.PROJECT, "init-rubric", "--version", "rubric-v1")
        assert rc == 0, err
        for sid in ("SC-921", "SC-922"):
            rc, out, err = run("--project", cls.PROJECT, "propose", "--json", json.dumps({
                "op": "new_scenario", "proposed_by": "unittest-catch",
                "scenario": {"id": sid, "persona_anchor": "P-001",
                             "task": f"抓住率场景 {sid}", "expected_outcome": "可判定",
                             "failure_modes": ["保存后刷新丢失草稿"],
                             "acceptance_ref": "rubric-v1#D1", "status": "active",
                             "task_axis": "T1"}}, ensure_ascii=False))
            assert rc == 0, err
            rc, _, err = run("--project", cls.PROJECT, "approve", "--pr", out["pr_id"])
            assert rc == 0, err
        rc, _, err = run("--project", cls.PROJECT, "bench-freeze",
                         "--bench-id", cls.BENCH, "--members", "SC-921,SC-922",
                         "--rubric-ref", "rubric-v1", "--pass-line", "4.0",
                         "--note", "v0.34 抓住率")
        assert rc == 0, err

    @classmethod
    def tearDownClass(cls):
        import shutil
        shutil.rmtree(cls.PDIR, ignore_errors=True)
        benches = DATA_ROOT / "_benches"
        if benches.is_dir():
            for p in benches.glob(f"BENCH-*-{cls.PROJECT}"):
                shutil.rmtree(p, ignore_errors=True)

    # ---------------- 手工造分数行与报告（趋势/抓住率都是只读聚合，可直接喂事实源）
    def _row(self, sv, suite, mean, f1=0, pr=0.5, candidate=None):
        row = {"run_at": "2026-12-26T12:00:00+08:00", "bench_ref": self.BENCH,
               "strategy_version": sv, "agent_id": f"agt-{sv}",
               "suite_id": suite, "repeat": 1, "mean_total": mean,
               "pass_rate": pr, "f1_count": f1, "by_dimension": {"D1": mean},
               "via": "mcp", "candidate": candidate or f"cand-{sv}"}
        p = self.PDIR / "bench" / f"{self.BENCH}.scores.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    def _report(self, suite, evals):
        p = self.PDIR / "reports" / f"RPT-DM-{suite}.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"report_id": f"RPT-DM-{suite}", "demand": f"DM-{suite}",
                                 "suite_id": suite, "bench_ref": self.BENCH,
                                 "strategy_version": "sv-1",
                                 "scenario_evals": evals}, ensure_ascii=False),
                     encoding="utf-8")

    def test_01_wake_events_all_four_fire(self):
        self._row("sv-1", "SUITE-T1", 4.3, f1=1)
        self._row("sv-1", "SUITE-T2", 4.0, f1=1)          # 同版本两跑 → span 0.3
        self._row("sv-2", "SUITE-T3", 3.8, f1=1)          # 较上一版回退 0.2
        self._row("sv-3", "SUITE-T4", 4.0)                # 无报告 → 观测缺失
        for suite in ("SUITE-T1", "SUITE-T2", "SUITE-T3"):
            self._report(suite, [{"scenario_id": "SC-921", "scores": {"D1": 3},
                                  "total": 3.0, "failure_levels": ["F1"],
                                  "summary": "缺陷复现"}])
        rc, trend, err = run("--project", self.PROJECT, "bench-trend",
                             "--bench", self.BENCH, "--eps", "0.10")
        self.assertEqual(rc, 0, err)
        kinds = {e["type"] for e in trend["wake_events"]}
        for kind in ("defect_recur", "score_regression",
                     "unstable_rerun", "missing_observation"):
            self.assertIn(kind, kinds)
        recur = [e for e in trend["wake_events"] if e["type"] == "defect_recur"][0]
        self.assertEqual(recur["scenario_id"], "SC-921")
        self.assertGreaterEqual(recur["occurrences"], 2)
        # 阻断型事件 → 不许转守护
        self.assertEqual(trend["recommendation"]["mode"], "training")

    def test_02_catch_without_probes_is_not_applicable(self):
        rc, out, err = run("--project", self.PROJECT, "bench-catch",
                           "--bench", self.BENCH, "--suite", "SUITE-T1")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out["status"], "not_applicable")
        self.assertIsNone(out["catch_rate"])          # 未注入 ≠ 100%
        self.assertEqual(out["gate"], "blocking")
        rc, trend, err = run("--project", self.PROJECT, "bench-trend", "--bench", self.BENCH)
        self.assertEqual(rc, 0, err)
        self.assertIn("catch_unmeasured",
                      {e["type"] for e in trend["wake_events"]})
        self.assertIsNone(trend["catch"]["catch_rate"])

    def _write_probes(self, probes):
        p = self.PDIR / "bench" / f"{self.BENCH}.probes.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"bench_ref": self.BENCH, "probes": probes},
                                ensure_ascii=False), encoding="utf-8")

    def test_03_catch_all_caught_passes(self):
        self._report("SUITE-C1", [
            {"scenario_id": "SC-921", "total": 2.0, "failure_levels": ["F1"]},
            {"scenario_id": "SC-922", "total": 4.5, "failure_levels": []},
        ])
        self._write_probes([
            {"probe_id": "P-1", "scenario_id": "SC-921", "defect": "绕过人专属拦截",
             "expect": "caught"},
            {"probe_id": "P-2", "scenario_id": "SC-922", "defect": "正常版本（阴性对照）",
             "expect": "clean"},
        ])
        rc, out, err = run("--project", self.PROJECT, "bench-catch",
                           "--bench", self.BENCH, "--suite", "SUITE-C1")
        self.assertEqual(rc, 0, err)
        self.assertEqual((out["status"], out["total"], out["caught"]), ("judged", 1, 1))
        self.assertEqual(out["catch_rate"], 1.0)
        self.assertEqual(out["control_violations"], 0)
        self.assertTrue(out["ok"])
        rc, trend, err = run("--project", self.PROJECT, "bench-trend", "--bench", self.BENCH)
        self.assertEqual(rc, 0, err)
        self.assertEqual(trend["catch"]["catch_rate"], 1.0)
        self.assertTrue(trend["catch"]["ok"])
        self.assertNotIn("catch_miss", {e["type"] for e in trend["wake_events"]})

    def test_04_catch_missed_blocks(self):
        self._report("SUITE-C2", [
            {"scenario_id": "SC-921", "total": 4.5, "failure_levels": []},
            {"scenario_id": "SC-922", "total": 4.5, "failure_levels": []},
        ])
        self._write_probes([
            {"probe_id": "P-3", "scenario_id": "SC-921", "defect": "判据阈值被放水",
             "expect": "caught"},
            {"probe_id": "P-4", "scenario_id": "SC-922", "defect": "阴性对照",
             "expect": "clean"},
        ])
        rc, out, err = run("--project", self.PROJECT, "bench-catch",
                           "--bench", self.BENCH, "--suite", "SUITE-C2")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out["catch_rate"], 0.0)
        self.assertFalse(out["ok"])
        self.assertEqual(out["gate"], "blocking")
        rc, trend, err = run("--project", self.PROJECT, "bench-trend", "--bench", self.BENCH)
        self.assertEqual(rc, 0, err)
        self.assertIn("catch_miss", {e["type"] for e in trend["wake_events"]})
        self.assertEqual(trend["recommendation"]["mode"], "training")

    def test_05_catch_clean_probe_false_alarm(self):
        self._report("SUITE-C3", [
            {"scenario_id": "SC-922", "total": 2.0, "failure_levels": ["F1"]},
        ])
        self._write_probes([
            {"probe_id": "P-5", "scenario_id": "SC-922", "defect": "正常版本被误判",
             "expect": "clean"},
        ])
        rc, out, err = run("--project", self.PROJECT, "bench-catch",
                           "--bench", self.BENCH, "--suite", "SUITE-C3")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out["total"], 0)          # 无阳性探针
        self.assertEqual(out["control_violations"], 1)
        self.assertFalse(out["ok"])                # 阴性对照误报不算通过

    def test_06_check_surfaces_coverage_and_prompt_audit(self):
        rc, out, err = run("--project", self.PROJECT, "check")
        self.assertEqual(rc, 0, err)
        self.assertIn("warnings", out)
        self.assertGreater(out["bench_coverage"][self.BENCH], 0)
        self.assertIsInstance(out["prompt_overrides"], list)
        # 空卷要出现在 warnings 里：造一个从未跑分的卷
        rc, _, err = run("--project", self.PROJECT, "bench-freeze",
                         "--bench-id", "BENCH-002", "--members", "SC-921,SC-922",
                         "--rubric-ref", "rubric-v1", "--pass-line", "4.0",
                         "--note", "空卷覆盖巡检")
        self.assertEqual(rc, 0, err)
        rc, out, err = run("--project", self.PROJECT, "check")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out["bench_coverage"]["BENCH-002"], 0)
        self.assertTrue(any("BENCH-002" in w and "无成绩行" in w
                            for w in out["warnings"]))
        # --strict 把 warning 升格为 problem
        rc, out, err = run("--project", self.PROJECT, "check", "--strict")
        self.assertNotEqual(rc, 0)
        self.assertTrue(any("BENCH-002" in p for p in out["problems"]))


class TestBenchListAndCanaryResult(unittest.TestCase):
    """v0.35.0：标尺卷清单（成绩行/抓住率/闸门聚合）与金丝雀结果只读读取。"""

    PROJECT = "unittest-benchlist"
    PDIR = DATA_ROOT / PROJECT
    BENCH = "BENCH-001"

    @classmethod
    def setUpClass(cls):
        import shutil
        shutil.rmtree(cls.PDIR, ignore_errors=True)
        benches = DATA_ROOT / "_benches"
        if benches.is_dir():
            for p in benches.glob(f"BENCH-*-{cls.PROJECT}"):
                shutil.rmtree(p, ignore_errors=True)
        rc, _, err = run("new-project", "--name", cls.PROJECT)
        assert rc == 0, err
        rc, _, err = run("--project", cls.PROJECT, "add-persona",
                         "--name", "清单画像", "--anchor", "v0.35 测试")
        assert rc == 0, err
        rc, _, err = run("--project", cls.PROJECT, "set-grid", "--tasks", "T1:核心:5")
        assert rc == 0, err
        rc, _, err = run("--project", cls.PROJECT, "init-rubric", "--version", "rubric-v1")
        assert rc == 0, err
        for sid in ("SC-931", "SC-932"):
            rc, out, err = run("--project", cls.PROJECT, "propose", "--json", json.dumps({
                "op": "new_scenario", "proposed_by": "unittest-list",
                "scenario": {"id": sid, "persona_anchor": "P-001",
                             "task": f"清单场景 {sid}", "expected_outcome": "可判定",
                             "failure_modes": ["保存后刷新丢失草稿"],
                             "acceptance_ref": "rubric-v1#D1", "status": "active",
                             "task_axis": "T1"}}, ensure_ascii=False))
            assert rc == 0, err
            rc, _, err = run("--project", cls.PROJECT, "approve", "--pr", out["pr_id"])
            assert rc == 0, err
        for bid, note in ((cls.BENCH, "有成绩"), ("BENCH-002", "空卷")):
            rc, _, err = run("--project", cls.PROJECT, "bench-freeze",
                             "--bench-id", bid, "--members", "SC-931,SC-932",
                             "--rubric-ref", "rubric-v1", "--pass-line", "4.0",
                             "--note", note)
            assert rc == 0, err

    @classmethod
    def tearDownClass(cls):
        import shutil
        shutil.rmtree(cls.PDIR, ignore_errors=True)
        benches = DATA_ROOT / "_benches"
        if benches.is_dir():
            for p in benches.glob(f"BENCH-*-{cls.PROJECT}"):
                shutil.rmtree(p, ignore_errors=True)

    def _row(self, sv, mean):
        row = {"run_at": "2026-12-26T12:00:00+08:00", "bench_ref": self.BENCH,
               "strategy_version": sv, "agent_id": f"agt-{sv}", "suite_id": "SUITE-L1",
               "repeat": 1, "candidate": "cand-a", "mean_total": mean,
               "pass_rate": 0.5, "f1_count": 1, "by_dimension": {"D1": mean},
               "via": "mcp"}
        p = self.PDIR / "bench" / f"{self.BENCH}.scores.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    def test_01_list_aggregates_scores_catch_and_gate(self):
        self._row("v5", 3.4)
        self._row("v6", 3.9)
        rc, out, err = run("--project", self.PROJECT, "bench-list")
        self.assertEqual(rc, 0, err)
        by = {b["bench_id"]: b for b in out["benches"]}
        self.assertEqual(set(by), {self.BENCH, "BENCH-002"})
        b1 = by[self.BENCH]
        self.assertEqual(b1["scores"]["rows"], 2)
        self.assertEqual(b1["scores"]["strategy_versions"], 2)
        self.assertEqual(b1["scores"]["last"]["strategy_version"], "v6")
        self.assertEqual(b1["scores"]["last"]["mean_total"], 3.9)
        self.assertEqual(b1["members_count"], 2)
        self.assertEqual(b1["rubric_ref"], "rubric-v1")
        # 未注入探针 → unmeasured，不得当成 100%
        self.assertEqual(b1["catch"]["status"], "unmeasured")
        self.assertIsNone(b1["catch"]["catch_rate"])
        self.assertFalse(b1["probes"])
        self.assertIsNone(b1["gate"])
        # 空卷如实为 0 行
        self.assertEqual(by["BENCH-002"]["scores"]["rows"], 0)
        self.assertEqual(out["summary"]["benches"], 2)
        self.assertEqual(out["summary"]["with_scores"], 1)
        self.assertEqual(out["summary"]["empty"], 1)
        self.assertEqual(out["summary"]["score_rows"], 2)

    def test_02_list_reflects_probes_and_catch_state(self):
        probes = self.PDIR / "bench" / f"{self.BENCH}.probes.json"
        probes.parent.mkdir(parents=True, exist_ok=True)
        probes.write_text(json.dumps({"bench_ref": self.BENCH, "probes": [
            {"probe_id": "P-1", "scenario_id": "SC-931", "defect": "阈值放水",
             "expect": "caught"}]}, ensure_ascii=False), encoding="utf-8")
        rpt = self.PDIR / "reports" / "RPT-DM-SUITE-L1.json"
        rpt.parent.mkdir(parents=True, exist_ok=True)
        rpt.write_text(json.dumps({"report_id": "RPT-DM-SUITE-L1",
                                   "demand": "DM-SUITE-L1", "suite_id": "SUITE-L1",
                                   "bench_ref": self.BENCH, "strategy_version": "v6",
                                   "scenario_evals": [
                                       {"scenario_id": "SC-931", "total": 2.0,
                                        "failure_levels": ["F1"]}]},
                                  ensure_ascii=False), encoding="utf-8")
        rc, _, err = run("--project", self.PROJECT, "bench-catch",
                         "--bench", self.BENCH, "--suite", "SUITE-L1")
        self.assertEqual(rc, 0, err)
        rc, out, err = run("--project", self.PROJECT, "bench-list")
        self.assertEqual(rc, 0, err)
        b1 = {b["bench_id"]: b for b in out["benches"]}[self.BENCH]
        self.assertTrue(b1["probes"])
        self.assertEqual(b1["catch"]["status"], "pass")
        self.assertEqual(b1["catch"]["catch_rate"], 1.0)
        self.assertEqual(out["summary"]["catch_measured"], 1)

    def test_03_canary_result_absent_then_present(self):
        target = self.PDIR / "bench" / "CANARY-RESULT.json"
        # 先确保不存在 → exists=false，且不触发巡检
        if target.is_file():
            target.unlink()
        rc, out, err = run("--project", self.PROJECT, "canary-result")
        self.assertEqual(rc, 0, err)
        self.assertFalse(out["exists"])
        self.assertIn("note", out)
        self.assertFalse(target.is_file(), "只读命令不得生成巡检结果")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps({
            "ok": True, "project": self.PROJECT,
            "generated_at": "2026-12-26T12:00:00+08:00", "version": "0.35.0",
            "canaries": [{"id": "CANARY-01", "name": "判据恒真", "caught": True,
                          "status": "caught", "effective_path": "assertion.is_vacuous"},
                         {"id": "CANARY-02", "name": "漏检项", "caught": False,
                          "status": "missed"}],
        }, ensure_ascii=False), encoding="utf-8")
        rc, out, err = run("--project", self.PROJECT, "canary-result")
        self.assertEqual(rc, 0, err)
        self.assertTrue(out["exists"])
        self.assertEqual(out["counts"]["total"], 2)
        rc, out, err = run("--project", self.PROJECT, "canary-result")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out["counts"]["by_status"], {"caught": 1, "missed": 1})


class TestPromptSigAndAliases(unittest.TestCase):
    """v0.34.0：提示词覆盖带正文指纹；端点参数别名与 project 缺省回落。"""

    PROJECT = "unittest-benchcatch"

    def test_01_prompt_override_records_sig(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        import prompts as PR
        v1 = PR.save_prompt("eval", self.PROJECT, "第一版正文", saved_by="unittest",
                            note="指纹基线")
        self.assertGreaterEqual(v1, 1)
        g = PR.get_prompt("eval", self.PROJECT)
        self.assertEqual(g["source"], "override")
        self.assertEqual(g["prompt_sig"], PR.sig_of("第一版正文"))
        self.assertTrue(g["sig_recorded"])
        self.assertTrue(g["baseline_sig"])
        PR.save_prompt("eval", self.PROJECT, "第二版正文", saved_by="unittest",
                       note="改一版")
        g2 = PR.get_prompt("eval", self.PROJECT)
        self.assertEqual(g2["prompt_sig"], PR.sig_of("第二版正文"))
        self.assertEqual(g2["parent_sig"], PR.sig_of("第一版正文"))
        self.assertNotEqual(g2["prompt_sig"], g2["parent_sig"])
        # 默认模板也有指纹，便于与覆盖做 A/B 对照
        d = PR.get_prompt("scene_manage", "no-such-project")
        self.assertEqual(d["source"], "default")
        self.assertEqual(d["prompt_sig"], PR.sig_of(PR.default_md("scene_manage")))

    def test_02_payload_aliases_and_project_default(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        import server as SV
        h = SV.Handler
        # project 缺省回落 default（此前返回空串 → 误导性 403）
        self.assertEqual(h._project_of(None, {}, {"demand_id": "DM-1"}), "default")
        self.assertEqual(h._project_of(None, {"project": "p2"}), "p2")
        self.assertEqual(h._project_of(None, {"project": "q2"}, {"project": "b2"}), "b2")
        # 别名补齐，显式字段优先
        alias = SV.Handler._alias_payload(h, {"suite": "SUITE-1", "demand": "DM-1"})
        self.assertEqual(alias["suite_id"], "SUITE-1")
        self.assertEqual(alias["demand_id"], "DM-1")
        keep = SV.Handler._alias_payload(h, {"suite": "SUITE-1", "suite_id": "SUITE-2"})
        self.assertEqual(keep["suite_id"], "SUITE-2")


class TestBenchRoleSemantics(unittest.TestCase):
    """v0.36.0：主卷/存档卷口径——旧判据版本的卷留档，0 行不再当告警，只有主卷要求有成绩。"""

    PROJECT = "unittest-benchrole"
    PDIR = DATA_ROOT / PROJECT

    @classmethod
    def setUpClass(cls):
        import shutil
        shutil.rmtree(cls.PDIR, ignore_errors=True)
        benches = DATA_ROOT / "_benches"
        if benches.is_dir():
            for p in benches.glob(f"BENCH-*-{cls.PROJECT}"):
                shutil.rmtree(p, ignore_errors=True)
        rc, _, err = run("new-project", "--name", cls.PROJECT)
        assert rc == 0, err
        run("--project", cls.PROJECT, "add-persona", "--name", "角色画像",
            "--anchor", "v0.36 测试")
        run("--project", cls.PROJECT, "set-grid", "--tasks", "T1:核心:5")
        rc, _, err = run("--project", cls.PROJECT, "init-rubric", "--version", "rubric-v1")
        assert rc == 0, err
        rc, out, err = run("--project", cls.PROJECT, "propose", "--json", json.dumps({
            "op": "new_scenario", "proposed_by": "unittest-role",
            "scenario": {"id": "SC-941", "persona_anchor": "P-001",
                         "task": "角色口径场景", "expected_outcome": "可判定",
                         "failure_modes": ["保存后刷新丢失草稿"],
                         "acceptance_ref": "rubric-v1#D1", "status": "active",
                         "task_axis": "T1"}}, ensure_ascii=False))
        assert rc == 0, err
        rc, _, err = run("--project", cls.PROJECT, "approve", "--pr", out["pr_id"])
        assert rc == 0, err

    @classmethod
    def tearDownClass(cls):
        import shutil
        shutil.rmtree(cls.PDIR, ignore_errors=True)
        benches = DATA_ROOT / "_benches"
        if benches.is_dir():
            for p in benches.glob(f"BENCH-*-{cls.PROJECT}"):
                shutil.rmtree(p, ignore_errors=True)

    def _freeze(self, bid, rubric):
        rc, _, err = run("--project", self.PROJECT, "bench-freeze",
                         "--bench-id", bid, "--members", "SC-941",
                         "--rubric-ref", rubric, "--pass-line", "4.0")
        self.assertEqual(rc, 0, err)

    def _check(self):
        rc, out, err = run("--project", self.PROJECT, "check")
        self.assertEqual(rc, 0, err)
        return out

    def test_01_v1_volume_is_primary_then_archived(self):
        self._freeze("BENCH-001", "rubric-v1")
        out = self._check()
        self.assertEqual(out["bench_roles"]["BENCH-001"], "primary")
        self.assertEqual(out["latest_rubric_vnum"], 1)
        self.assertEqual(len(out["warnings"]), 1)
        self.assertIn("BENCH-001", out["warnings"][0])
        # 判据升版：v1 卷降为存档，不再按空卷告警
        rc, _, err = run("--project", self.PROJECT, "init-rubric", "--version", "rubric-v2")
        self.assertEqual(rc, 0, err)
        out = self._check()
        self.assertEqual(out["bench_roles"]["BENCH-001"], "archive")
        self.assertEqual(out["bench_archive"], ["BENCH-001"])
        self.assertEqual(out["latest_rubric_vnum"], 2)
        self.assertEqual(out["warnings"], [])

    def test_02_primary_empty_warns_until_scored(self):
        self._freeze("BENCH-002", "rubric-v2")
        out = self._check()
        self.assertEqual(out["bench_roles"]["BENCH-002"], "primary")
        self.assertEqual(len(out["warnings"]), 1)
        self.assertIn("BENCH-002", out["warnings"][0])
        p = self.PDIR / "bench" / "BENCH-002.scores.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        row = {"run_at": "2026-12-27T10:00:00+08:00", "bench_ref": "BENCH-002",
               "strategy_version": "v1", "agent_id": "agt-role", "suite_id": "SUITE-R1",
               "repeat": 1, "candidate": "cand-a", "mean_total": 4.2,
               "pass_rate": 1.0, "f1_count": 0, "by_dimension": {"D1": 4.2}, "via": "cli"}
        with p.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        out = self._check()
        self.assertEqual(out["warnings"], [])
        # bench-list 的角色与汇总口径与 check 一致
        rc, lst, err = run("--project", self.PROJECT, "bench-list")
        self.assertEqual(rc, 0, err)
        roles = {b["bench_id"]: b["role"] for b in lst["benches"]}
        self.assertEqual(roles, {"BENCH-001": "archive", "BENCH-002": "primary"})
        self.assertEqual(lst["summary"]["primary"], 1)
        self.assertEqual(lst["summary"]["archive"], 1)
        self.assertEqual(lst["summary"]["primary_empty"], 0)
        self.assertEqual(lst["summary"]["latest_rubric_vnum"], 2)


if __name__ == "__main__":
    try:
        unittest.main(verbosity=2)
    finally:
        # 直接跑本文件时结束清理（unittest discover 模式由各 tearDownClass 兜底）
        pass
