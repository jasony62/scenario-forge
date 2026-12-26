#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""assertion.py — 判据的可执行断言（零依赖小 DSL）。

目的：让 rubric 的某个维度从「读着打分」变成「算得出来」。故意只支持四种原子形式，
**不做通用表达式求值**（不 eval、不引解析器），因为判据要能被审计、被冻结、被写进
快照哈希；一个图灵完备的判据语言会立刻变成第二个被测系统。

    {"kind": "field_equals", "path": "result.status", "value": "ok"}
    {"kind": "contains",     "path": "result.text",   "value": "提交成功"}
    {"kind": "regex",        "path": "result.text",   "pattern": "^订单号 [A-Z]{2}\\d{6}$"}
    {"kind": "exit_code",    "command": ["probe.sh"], "expect": 0}

语义硬约定：
- `path` 支持 `a.b.c` 与 `a[0].b`；**取值缺失即不通过**，不把缺失当空串（否则拼写
  错误会静默变成"通过"）。
- 一组断言之间是 AND：全过才算该维度机检通过。
- `contains` 的 value 不得为空串：空串包含恒真，是最常见的"判据空转"。
- 恒真检测（vacuous）：同一组断言对若干明显错误的观测仍全部通过，或组内任一条断言
  单独对错误观测恒过，即为恒真——这类判据等于没写，必须报出来，不能让它混进分数。
- `regex` 使用 `re.search`（部分匹配）；要做整串匹配，pattern 必须自带 `^...$` 锚点。
- `field_lte` / `field_gte`：数值比较。阈值二选一——写死 `value`，或用 `limit_path`
  从同一份观测的另一个路径取（如场景卡阈值投影到 `expect.max_steps`）。
  值或阈值不是数字（含 bool、缺失、null）一律不通过；`path` 与 `limit_path` 相同一律拒收
  （自己比自己恒真）。
"""

import re
import subprocess

KINDS = ("field_equals", "contains", "regex", "exit_code",
         "field_lte", "field_gte")
NUMERIC_KINDS = ("field_lte", "field_gte")
_TOKEN = re.compile(r"[^.\[\]]+|\[\d+\]")


def get_path(observed, path):
    """按 `a.b[0].c` 取值，返回 (found, value)。"""
    if not isinstance(path, str) or not path.strip():
        return False, None
    cur = observed
    for token in _TOKEN.findall(path):
        if token.startswith("["):
            idx = int(token[1:-1])
            if not isinstance(cur, (list, tuple)) or idx >= len(cur):
                return False, None
            cur = cur[idx]
        else:
            if not isinstance(cur, dict) or token not in cur:
                return False, None
            cur = cur[token]
    return True, cur


def check_one(assertion, observed):
    """单条断言求值，返回 (ok, reason)。"""
    kind = assertion.get("kind")
    if kind == "exit_code":
        cmd = assertion.get("command")
        if not isinstance(cmd, list) or not cmd or not all(isinstance(x, str) for x in cmd):
            return False, "command 必须是非空字符串数组"
        try:
            rc = subprocess.run(cmd, capture_output=True, timeout=assertion.get("timeout", 10)).returncode
        except Exception as exc:            # 执行失败即不通过，不吞成 pass
            return False, "执行失败：%s" % exc
        expect = assertion.get("expect", 0)
        return rc == expect, "退出码 %s（期望 %s）" % (rc, expect)

    found, value = get_path(observed, assertion.get("path", ""))
    if not found:
        return False, "字段 %s 缺失" % assertion.get("path")

    if kind == "field_equals":
        return value == assertion.get("value"), "实际 %r" % (value,)

    if kind == "contains":
        needle = assertion.get("value")
        if not isinstance(needle, str) or needle == "":
            return False, "value 为空串（contains 空串恒真，拒收）"
        if not isinstance(value, str):
            return False, "字段值不是字符串（%s）" % type(value).__name__
        return needle in value, "未包含 %r" % needle

    if kind == "regex":
        pattern = assertion.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            return False, "pattern 为空"
        return re.search(pattern, str(value)) is not None, "不匹配 %s" % pattern

    if kind in NUMERIC_KINDS:
        limit, source = _limit_of(assertion, observed)
        if limit is None:
            return False, "阈值缺失或非数值（%s）" % source
        if not _is_number(value):
            return False, "字段 %s 不是数值（%s）" % (assertion.get("path"),
                                                 type(value).__name__)
        ok = value <= limit if kind == "field_lte" else value >= limit
        return ok, "实际 %r，阈值 %r（%s）" % (value, limit, source)

    return False, "未知 kind %r" % kind


def _is_number(x):
    """数值判定：排除 bool（True==1 会让 field_equals/比较静默变味）。"""
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return False
    return x == x and x not in (float("inf"), float("-inf"))


def _limit_of(assertion, observed):
    """取断言的比较阈值，返回 (数值 or None, 来源描述)。"""
    if "limit_path" in assertion:
        limit_path = assertion.get("limit_path")
        found, value = get_path(observed, limit_path)
        if not found:
            return None, "limit_path %s 缺失" % limit_path
        return (value, "limit_path %s" % limit_path) if _is_number(value) \
            else (None, "limit_path %s 非数值" % limit_path)
    value = assertion.get("value")
    return (value, "常量 value") if _is_number(value) else (None, "value 非数值")


def check(assertions, observed):
    """整组断言求值（AND）。空组视为不通过——没有断言就没有机检分。"""
    if not isinstance(assertions, list) or not assertions:
        return {"ok": False, "total": 0, "passed": 0,
                "failed": [{"reason": "断言为空，无可执行判据"}], "results": []}
    results, failed = [], []
    for a in assertions:
        ok, reason = check_one(a, observed)
        results.append({"assert": a, "ok": ok, "reason": reason})
        if not ok:
            failed.append({"assert": a, "reason": reason})
    return {"ok": not failed, "total": len(assertions),
            "passed": len(assertions) - len(failed), "failed": failed, "results": results}


def validate(assertions):
    """写入期校验：返回错误列表（空列表即合法）。"""
    if not isinstance(assertions, list) or not assertions:
        return ["asserts 必须是非空数组"]
    errors = []
    for i, a in enumerate(assertions):
        at = "asserts[%d]" % i
        if not isinstance(a, dict):
            errors.append(at + " 必须是对象")
            continue
        kind = a.get("kind")
        if kind not in KINDS:
            errors.append(at + " 的 kind 必须是 %s 之一" % "/".join(KINDS))
            continue
        if kind == "exit_code":
            cmd = a.get("command")
            if not isinstance(cmd, list) or not cmd or not all(isinstance(x, str) for x in cmd):
                errors.append(at + " 的 command 必须是非空字符串数组")
            continue
        if not isinstance(a.get("path"), str) or not a.get("path").strip():
            errors.append(at + " 缺 path")
        if kind in ("field_equals", "contains") and "value" not in a:
            errors.append(at + " 缺 value")
        if kind == "contains" and a.get("value") == "":
            errors.append(at + " 的 value 为空串——contains 空串恒真，等于没写判据")
        if kind == "regex":
            pattern = a.get("pattern")
            if not isinstance(pattern, str) or not pattern:
                errors.append(at + " 缺 pattern")
            else:
                try:
                    re.compile(pattern)
                except re.error as exc:
                    errors.append(at + " 的正则非法：%s" % exc)
        if kind in NUMERIC_KINDS:
            has_value = "value" in a
            has_limit_path = "limit_path" in a
            if has_value and has_limit_path:
                errors.append(at + " 的 value 与 limit_path 只能二选一")
            elif not has_value and not has_limit_path:
                errors.append(at + " 缺阈值（value 或 limit_path 二选一）")
            elif has_value and not _is_number(a.get("value")):
                errors.append(at + " 的 value 必须是数值（bool/字符串/null 均拒收）")
            elif has_limit_path:
                lp = a.get("limit_path")
                if not isinstance(lp, str) or not lp.strip():
                    errors.append(at + " 的 limit_path 必须是非空字符串")
                elif lp == a.get("path"):
                    errors.append(at + " 的 limit_path 与 path 相同——自己比自己恒真")
    return errors


def _set_path(observed, path, value):
    """按 `a.b[0].c` 写入，父级缺则补 dict。仅用于构造错误观测。"""
    tokens = _TOKEN.findall(path or "")
    if not tokens:
        return
    cur = observed
    for i, token in enumerate(tokens):
        last = i == len(tokens) - 1
        if token.startswith("["):
            idx = int(token[1:-1])
            while len(cur) <= idx:
                cur.append({})
            if last:
                cur[idx] = value
            else:
                cur = cur[idx]
        else:
            if last:
                cur[token] = value
            else:
                cur = cur.setdefault(token, {})


def _numeric_wrong_observations(assertions):
    """数值断言的错误观测：把被比较字段写成必然越界的方向值。

    有常量 value 时按方向造越界值（lte 造大于阈值、gte 造小于阈值），这样"阈值大到
    永远成立"能被逐条回放抓住；用 limit_path 时不写阈值，让"阈值缺失即不通过"兜住。
    """
    out = []
    for a in assertions or []:
        if not isinstance(a, dict) or a.get("kind") not in NUMERIC_KINDS:
            continue
        path = a.get("path")
        if not path:
            continue
        limit = a.get("value")
        if _is_number(limit):
            probe = limit + abs(limit) + 1 if a["kind"] == "field_lte" \
                else limit - abs(limit) - 1
        else:
            probe = 1e9
        obs = {}
        _set_path(obs, path, probe)
        out.append(obs)
    return out


def _wrong_observations(assertions):
    """按断言引用的字段构造三组"值明显错误但字段存在"的观测。

    刻意不把"字段缺失"当错误观测：缺失测的是路径对不对，不是判据强弱。
    """
    paths = [a.get("path") for a in assertions or []
             if isinstance(a, dict) and a.get("kind") != "exit_code" and a.get("path")]
    junks = ["", "@@noise@@", "zzz"]
    out = []
    for junk in junks:
        obs = {}
        for p in paths:
            _set_path(obs, p, junk)
        out.append(obs)
    return out + _numeric_wrong_observations(assertions)


def _is_prohibitive(a):
    """禁止型断言：正则含否定前瞻 (?!) 或否定后顾 (?<!)，语义是"不得出现"。"""
    if not isinstance(a, dict) or a.get("kind") != "regex":
        return False
    pattern = a.get("pattern") or ""
    return "(?!" in pattern or "(?<!" in pattern


def is_vacuous(assertions):
    """恒真检测：返回 (vacuous, detail)。

    两层判定，任一命中即判恒真（空转）：
    1. 整组：三组"字段在、值错"的观测仍全过；
    2. 逐条：组内任一条非 exit_code 断言单独对三组错误观测仍全过。
       整组 AND 会被同组正常断言掩盖，例如 [field_equals ok, regex .*] 整组会因
       field_equals 失败而看似不空转，但 regex .* 本身恒真，必须逐条揪出。
    exit_code 的成败来自外部命令而非 observed，不纳入逐条观测回放，避免误判。
    """
    if not isinstance(assertions, list) or not assertions:
        return True, {"reason": "断言为空", "on_wrong": []}
    traces = []
    group_vacuous = True
    for obs in _wrong_observations(assertions):
        r = check(assertions, obs)
        traces.append({"observed": obs, "ok": r["ok"]})
        if not r["ok"]:
            group_vacuous = False
            break
    if group_vacuous:
        return True, {"reason": "三组错误观测全部通过，判据空转", "on_wrong": traces}

    vacuous_asserts = []
    skipped = []
    for i, a in enumerate(assertions):
        if not isinstance(a, dict) or a.get("kind") == "exit_code":
            continue
        if _is_prohibitive(a):
            # 「禁止型」断言（含否定前瞻/后顾）对任意普通文本天然通过，"能失败"的证据
            # 只能由组内正向断言提供；单独出现时整组回放已判空转，不进逐条回放。
            skipped.append({"index": i, "reason": "prohibitive"})
            continue
        item_traces = []
        item_vacuous = True
        probes = (_numeric_wrong_observations([a]) if a.get("kind") in NUMERIC_KINDS
                  else _wrong_observations([a]))
        for obs in probes:
            r = check([a], obs)
            item_traces.append({"observed": obs, "ok": r["ok"]})
            if not r["ok"]:
                item_vacuous = False
                break
        if item_vacuous:
            vacuous_asserts.append({"index": i, "assert": a, "on_wrong": item_traces})
    if vacuous_asserts:
        return True, {
            "reason": "存在恒真断言条目（同组其他断言会掩盖它）：asserts[%d]"
                      % vacuous_asserts[0]["index"],
            "vacuous_asserts": vacuous_asserts,
            "on_wrong": traces,
        }
    detail = {"reason": "至少一组错误观测被拒", "on_wrong": traces}
    if skipped:
        detail["skipped_prohibitive"] = skipped
    return False, detail
