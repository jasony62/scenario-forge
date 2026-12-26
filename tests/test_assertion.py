#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_assertion.py — 判据可执行断言（零依赖小 DSL）。

覆盖：取值路径（点/下标/缺失）、四种原子形式、AND 语义、空组不通过、
写入期校验（空串 contains / 非法正则 / 未知 kind）、恒真检测与阴性对照、
判据机检覆盖率。
目的：断言必须能被审计，且「恒真」要被当成缺陷而不是通过。
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import assertion as AS  # noqa: E402


class TestPath(unittest.TestCase):
    def test_dot_and_index(self):
        obs = {"a": {"b": [{"c": 7}]}}
        self.assertEqual(AS.get_path(obs, "a.b[0].c"), (True, 7))

    def test_missing_is_not_empty(self):
        self.assertEqual(AS.get_path({"a": {}}, "a.b"), (False, None))
        self.assertEqual(AS.get_path({"a": "x"}, "a.b"), (False, None))

    def test_index_out_of_range(self):
        self.assertEqual(AS.get_path({"a": [1]}, "a[3]"), (False, None))


class TestKinds(unittest.TestCase):
    def test_field_equals(self):
        self.assertTrue(AS.check_one({"kind": "field_equals", "path": "s", "value": "ok"},
                                     {"s": "ok"})[0])
        self.assertFalse(AS.check_one({"kind": "field_equals", "path": "s", "value": "ok"},
                                      {"s": "no"})[0])

    def test_contains_rejects_empty_needle(self):
        ok, reason = AS.check_one({"kind": "contains", "path": "t", "value": ""},
                                  {"t": "任意内容"})
        self.assertFalse(ok)
        self.assertIn("恒真", reason)

    def test_regex(self):
        self.assertTrue(AS.check_one({"kind": "regex", "path": "t",
                                      "pattern": r"^订单 [A-Z]{2}\d{6}$"},
                                     {"t": "订单 AB123456"})[0])
        self.assertFalse(AS.check_one({"kind": "regex", "path": "t", "pattern": r"^\d+$"},
                                      {"t": "abc"})[0])

    def test_exit_code(self):
        self.assertTrue(AS.check_one({"kind": "exit_code",
                                      "command": [sys.executable, "-c", "pass"]},
                                     {})[0])
        self.assertFalse(AS.check_one({"kind": "exit_code",
                                       "command": [sys.executable, "-c", "raise SystemExit(3)"],
                                       "expect": 0}, {})[0])

    def test_missing_field_fails(self):
        ok, reason = AS.check_one({"kind": "field_equals", "path": "nope", "value": 1}, {})
        self.assertFalse(ok)
        self.assertIn("缺失", reason)


class TestGroup(unittest.TestCase):
    def test_and_semantics(self):
        asserts = [{"kind": "field_equals", "path": "a", "value": 1},
                   {"kind": "field_equals", "path": "b", "value": 2}]
        self.assertTrue(AS.check(asserts, {"a": 1, "b": 2})["ok"])
        r = AS.check(asserts, {"a": 1, "b": 3})
        self.assertFalse(r["ok"])
        self.assertEqual(len(r["failed"]), 1)

    def test_empty_group_is_not_pass(self):
        self.assertFalse(AS.check([], {})["ok"])


class TestValidate(unittest.TestCase):
    def test_empty_contains_rejected(self):
        errs = AS.validate([{"kind": "contains", "path": "t", "value": ""}])
        self.assertTrue(errs)
        self.assertIn("恒真", errs[0])

    def test_bad_regex_rejected(self):
        errs = AS.validate([{"kind": "regex", "path": "t", "pattern": "(["}])
        self.assertTrue(errs)

    def test_unknown_kind_rejected(self):
        errs = AS.validate([{"kind": "eval", "path": "t"}])
        self.assertTrue(errs)

    def test_good_assertion_passes(self):
        self.assertEqual(AS.validate([{"kind": "field_equals", "path": "a", "value": 1}]), [])


class TestVacuous(unittest.TestCase):
    def test_vacuous_detected(self):
        """合法但恒真的写法（.* 匹配一切）必须被识别为空转。"""
        vacuous, detail = AS.is_vacuous([{"kind": "regex", "path": "result.text",
                                          "pattern": ".*"}])
        self.assertTrue(vacuous, detail)

    def test_weak_but_not_vacuous(self):
        """弱判据（只查子串）不算恒真——否则检测器会把所有判据都判死。"""
        vacuous, _ = AS.is_vacuous([{"kind": "contains", "path": "result.text",
                                     "value": "提交成功"}])
        self.assertFalse(vacuous)

    def test_normal_assertion_not_vacuous(self):
        vacuous, _ = AS.is_vacuous([{"kind": "field_equals", "path": "result.status",
                                     "value": "ok"}])
        self.assertFalse(vacuous)

    def test_empty_is_vacuous(self):
        self.assertTrue(AS.is_vacuous([])[0])


if __name__ == "__main__":
    unittest.main(verbosity=2)
