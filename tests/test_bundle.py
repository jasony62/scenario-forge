#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_bundle.py — 项目包导出/导入（.sfproj.json）单元测试。

覆盖：①content/full 范围裁剪 ②往返导入后网格与场景一致 ③重名冲突
④包内路径越界/重复/白名单/坏 JSON/缺必需文件 ⑤导入失败不留半成品。
全部在临时目录，不读不写仓库 projects/。
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import bundle as B  # noqa: E402


def dump(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def make_project(root, name="demo"):
    proj = root / name
    dump(proj / "grid.json", {"version": "1.0", "persona_axis": [{"id": "P-001"}],
                              "task_axis": [{"id": "T1"}], "cells": {"P-001|T1": "SC-001"}})
    dump(proj / "suite-rules.json", {"version": "1.0", "task_axis_ratio": {"T1": 1},
                                     "max_suite_size": 12})
    dump(proj / "approval-policy.json", {"version": 0, "mode": "human", "ops": {}})
    (proj / "personas").mkdir(parents=True, exist_ok=True)
    (proj / "personas" / "P-001.md").write_text("# 画像\n锚点：单测\n", encoding="utf-8")
    dump(proj / "scenarios" / "SC-001.json", {"id": "SC-001", "task": "单测任务",
                                              "persona_anchor": "P-001", "status": "active"})
    dump(proj / "rubrics" / "rubric-v1.json", {"version": "rubric-v1",
                                               "dimensions": {"D1": {}}})
    dump(proj / "suites" / "SUITE-20260101-01.json", {"suite_id": "SUITE-20260101-01",
                                                      "status": "built", "members": ["SC-001"]})
    dump(proj / "pending" / "PR-0001.json", {"pr_id": "PR-0001", "op": "new_scenario"})
    dump(proj / "tasks" / "DM-001.json", {"demand_id": "DM-001", "status": "derived"})
    dump(proj / "reports" / "RPT-001.json", {"report_id": "RPT-001"})
    (proj / "ledger.jsonl").write_text(
        json.dumps({"op": "created", "scenario_id": "SC-001"}) + "\n", encoding="utf-8")
    (proj / "scripts").mkdir(exist_ok=True)
    (proj / "stray.txt").write_text("不该进包", encoding="utf-8")
    return proj


class TestBundle(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.proj = make_project(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_01_export_content_scope(self):
        data = B.export_project(self.proj, "demo", "content", "0.16.0")
        paths = [f["path"] for f in data["files"]]
        self.assertEqual(data["format"], B.FORMAT)
        self.assertIn("grid.json", paths)
        self.assertIn("personas/P-001.md", paths)
        self.assertIn("scenarios/SC-001.json", paths)
        for excluded in ("pending/PR-0001.json", "tasks/DM-001.json",
                         "reports/RPT-001.json", "ledger.jsonl", "stray.txt"):
            self.assertNotIn(excluded, paths, f"content 范围不应包含 {excluded}")
        self.assertEqual(data["counts"]["scenarios"], 1)
        self.assertTrue(all(f["sha256"].startswith("sha256:") for f in data["files"]))

    def test_02_export_full_scope(self):
        data = B.export_project(self.proj, "demo", "full")
        paths = [f["path"] for f in data["files"]]
        for included in ("pending/PR-0001.json", "tasks/DM-001.json",
                         "reports/RPT-001.json", "ledger.jsonl"):
            self.assertIn(included, paths)
        self.assertNotIn("stray.txt", paths, "白名单外的杂文件不进包")

    def test_03_roundtrip_import(self):
        data = B.export_project(self.proj, "demo", "content")
        out = B.import_project(json.loads(json.dumps(data)), self.root, "copy")
        self.assertEqual((out["project"], out["scope"]), ("copy", "content"))
        copy = self.root / "copy"
        grid = json.loads((copy / "grid.json").read_text(encoding="utf-8"))
        self.assertEqual(grid["cells"], {"P-001|T1": "SC-001"})
        sc = json.loads((copy / "scenarios" / "SC-001.json").read_text(encoding="utf-8"))
        self.assertEqual(sc["task"], "单测任务")
        self.assertFalse((copy / "pending" / "PR-0001.json").exists())
        # 骨架目录补齐（content 包不含 pending，但导入后目录要在）
        self.assertTrue((copy / "pending").is_dir())
        # 重名冲突
        with self.assertRaises(B.BundleError) as cm:
            B.import_project(data, self.root, "copy")
        self.assertEqual(cm.exception.code, "CONFLICT")

    def test_04_reject_bad_paths(self):
        base = B.export_project(self.proj, "demo", "content")
        bad = ["../evil.json", "/etc/passwd", "personas/../../x.json",
               "scripts/hack.json", ".hidden.json", "grid.exe"]
        for path in bad:
            data = json.loads(json.dumps(base))
            data["files"].append({"path": path, "content": "{}"})
            with self.assertRaises(B.BundleError, msg=path):
                B.validate_bundle(data)
        # 重复路径
        data = json.loads(json.dumps(base))
        data["files"].append({"path": "grid.json", "content": "{}"})
        with self.assertRaises(B.BundleError):
            B.validate_bundle(data)

    def test_05_reject_bad_structure(self):
        base = B.export_project(self.proj, "demo", "content")
        # 不是 SF 包
        with self.assertRaises(B.BundleError):
            B.validate_bundle({"format": "other", "files": []})
        # 缺 grid
        data = {"format": B.FORMAT, "format_version": 1,
                "files": [f for f in base["files"] if f["path"] != "grid.json"]}
        with self.assertRaises(B.BundleError) as cm:
            B.validate_bundle(data)
        self.assertEqual(cm.exception.code, "VALIDATION")
        # 坏 JSON
        data = {"format": B.FORMAT, "format_version": 1, "files": [
            {"path": "grid.json", "content": "{not json"},
            {"path": "suite-rules.json", "content": "{}"}]}
        with self.assertRaises(B.BundleError):
            B.validate_bundle(data)

    def test_06_failed_import_leaves_nothing(self):
        data = B.export_project(self.proj, "demo", "content")
        data["files"].append({"path": "../escape.json", "content": "{}"})
        with self.assertRaises(B.BundleError):
            B.import_project(data, self.root, "broken")
        self.assertFalse((self.root / "broken").exists())
        self.assertEqual(list(self.root.glob(".import-*")), [], "临时目录要清理干净")


if __name__ == "__main__":
    unittest.main(verbosity=2)
