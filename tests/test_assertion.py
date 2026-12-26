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

    def test_regex_uses_search_not_fullmatch(self):
        """实现是 re.search（部分匹配）：整串匹配必须自带 ^...$ 锚点。"""
        unanchored = {"kind": "regex", "path": "t", "pattern": "abc"}
        self.assertTrue(AS.check_one(unanchored, {"t": "xxabcxx"})[0])
        anchored = {"kind": "regex", "path": "t", "pattern": "^abc$"}
        self.assertFalse(AS.check_one(anchored, {"t": "xxabcxx"})[0])
        self.assertTrue(AS.check_one(anchored, {"t": "abc"})[0])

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

    def test_mixed_group_hidden_vacuous_detected(self):
        """同组正常断言会掩盖恒真条目：逐条检测必须把恒真 regex 揪出来。"""
        asserts = [
            {"kind": "field_equals", "path": "result.status", "value": "ok"},
            {"kind": "regex", "path": "result.text", "pattern": ".*"},
        ]
        vacuous, detail = AS.is_vacuous(asserts)
        self.assertTrue(vacuous, detail)
        self.assertIn("vacuous_asserts", detail)
        self.assertEqual(detail["vacuous_asserts"][0]["index"], 1)

    def test_mixed_group_normal_not_misjudged(self):
        """含正常锚定正则与 field_equals 的组不能被误判为恒真。"""
        asserts = [
            {"kind": "field_equals", "path": "result.status", "value": "ok"},
            {"kind": "regex", "path": "result.text", "pattern": r"^\S[\s\S]{9,}$"},
        ]
        vacuous, detail = AS.is_vacuous(asserts)
        self.assertFalse(vacuous, detail)

    def test_exit_code_not_flagged_inside_normal_group(self):
        """exit_code 成败来自命令而非 observed，不纳入逐条观测回放误判。"""
        asserts = [
            {"kind": "field_equals", "path": "result.status", "value": "ok"},
            {"kind": "exit_code", "command": [sys.executable, "-c", "pass"], "expect": 0},
        ]
        vacuous, detail = AS.is_vacuous(asserts)
        self.assertFalse(vacuous, detail)

    def test_prohibitive_assert_not_misjudged_inside_group(self):
        """禁止型断言（否定前瞻）对普通文本天然通过，不能靠逐条回放判空转；
        它的"能失败"由组内正向断言提供，整组仍被判非空转。"""
        asserts = [
            {"kind": "field_equals", "path": "result.status", "value": "ok"},
            {"kind": "regex", "path": "result.text", "pattern": r"^\S[\s\S]{9,}$"},
            {"kind": "regex", "path": "result.text", "pattern": "^(?!.*(TODO|待补充))"},
        ]
        vacuous, detail = AS.is_vacuous(asserts)
        self.assertFalse(vacuous, detail)
        self.assertEqual(detail["skipped_prohibitive"][0]["index"], 2)
        self.assertTrue(AS.check(asserts, {"result": {"status": "ok", "text": "先列影响面清单，再逐项验证结论。"}})["ok"])
        self.assertFalse(AS.check(asserts, {"result": {"status": "ok", "text": "先列影响面清单，再逐项验证 TODO 待补充。"}})["ok"])

    def test_prohibitive_alone_still_vacuous(self):
        """禁止型断言单独成组仍判空转：对任何普通文本都通过，等于没判。"""
        vacuous, _ = AS.is_vacuous([
            {"kind": "regex", "path": "result.text", "pattern": "^(?!.*TODO)"},
        ])
        self.assertTrue(vacuous)


class TestNumericComparison(unittest.TestCase):
    """field_lte / field_gte：常量阈值与 limit_path 取阈值两条路。"""

    def test_lte_pass_and_fail_with_constant(self):
        a = [{"kind": "field_lte", "path": "steps", "value": 12}]
        self.assertTrue(AS.check(a, {"steps": 12})["ok"])
        self.assertTrue(AS.check(a, {"steps": 5})["ok"])
        self.assertFalse(AS.check(a, {"steps": 13})["ok"])

    def test_limit_path_takes_threshold_from_observation(self):
        a = [{"kind": "field_lte", "path": "steps", "limit_path": "expect.max_steps"}]
        self.assertTrue(AS.check(a, {"steps": 12, "expect": {"max_steps": 12}})["ok"])
        self.assertFalse(AS.check(a, {"steps": 13, "expect": {"max_steps": 12}})["ok"])

    def test_missing_limit_is_not_pass(self):
        a = [{"kind": "field_lte", "path": "steps", "limit_path": "expect.max_steps"}]
        r = AS.check(a, {"steps": 1})
        self.assertFalse(r["ok"])
        self.assertIn("阈值缺失", r["failed"][0]["reason"])

    def test_non_numeric_value_is_not_pass(self):
        a = [{"kind": "field_gte", "path": "elapsed_s", "value": 0}]
        self.assertFalse(AS.check(a, {"elapsed_s": "120"})["ok"])
        self.assertTrue(AS.check(a, {"elapsed_s": 120})["ok"])

    def test_validate_rejects_bad_threshold_forms(self):
        bad = [
            [{"kind": "field_lte", "path": "s", "value": 1, "limit_path": "e.m"}],
            [{"kind": "field_lte", "path": "s"}],
            [{"kind": "field_lte", "path": "s", "value": True}],
            [{"kind": "field_lte", "path": "s", "limit_path": "s"}],
        ]
        for asserts in bad:
            self.assertTrue(AS.validate(asserts), asserts)

    def test_numeric_assert_not_vacuous(self):
        for asserts in ([{"kind": "field_lte", "path": "steps", "value": 12}],
                        [{"kind": "field_lte", "path": "steps",
                          "limit_path": "expect.max_steps"}]):
            self.assertFalse(AS.is_vacuous(asserts)[0], asserts)


class TestDocsConsistency(unittest.TestCase):
    def test_readme_regex_semantics_matches_implementation(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("`re.search`", readme)
        self.assertIn("`^...$`", readme)
        self.assertNotIn("re.fullmatch", readme)
        src = (ROOT / "scripts" / "assertion.py").read_text(encoding="utf-8")
        self.assertIn("re.search(pattern", src)


if __name__ == "__main__":
    unittest.main(verbosity=2)
