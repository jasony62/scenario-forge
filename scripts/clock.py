#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""clock.py — 当前时间单点（Python 标准库，零依赖）。

所有需要「现在」的地方都经此模块取，不再各自调用 datetime.now()。目的只有一个：
**可复现**。设 SF_NOW（ISO8601）即可把时间钉住，同一实验能原样重放——日配额、
未审配额、摩擦指标窗口、事件归档日期、报告时间戳全部跟着冻结。

用法：
    import clock
    clock.now()            # 带本地时区的当前时刻
    clock.now(timezone.utc)
    clock.now_iso()        # ISO8601 字符串（默认秒级）
    clock.today_str()      # 2026-12-26
    clock.datestr()        # 20261226

SF_NOW 非法时回落到真实时间并在 stderr 提示一次，不静默失败。
"""

import os
import sys
from datetime import datetime, timezone

ENV_VAR = "SF_NOW"
_warned = False


def _parse(raw):
    text = raw.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def now(tz=None):
    """当前时间；设 SF_NOW 时返回该时刻。tz 缺省为本地时区。"""
    global _warned
    raw = os.environ.get(ENV_VAR, "")
    fixed = _parse(raw)
    if fixed is not None:
        base = fixed if fixed.tzinfo else fixed.astimezone()
    else:
        if raw.strip() and not _warned:
            _warned = True
            print(f"[clock] 忽略非法的 {ENV_VAR}={raw!r}（需 ISO8601，如 2026-12-26T10:00:00+08:00）",
                  file=sys.stderr)
        base = datetime.now(timezone.utc).astimezone()
    return base.astimezone(tz) if tz is not None else base


def now_iso(timespec="seconds"):
    return now().isoformat(timespec=timespec)


def today_str():
    return now().strftime("%Y-%m-%d")


def datestr():
    return now().strftime("%Y%m%d")
