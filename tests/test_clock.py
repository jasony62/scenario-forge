#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_clock.py — 时间单点与 SF_NOW 冻结。

覆盖：SF_NOW 生效（iso/日期两种格式）、非法值回落真实时间、时区参数、
以及注入是否真的到达命令行链路（friction 窗口跟随冻结时刻）。
目的：让「同一实验可重放」成为可断言的能力，而不是口头约定。
"""

import json
import os
import shutil
import subprocess
import sys
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FORGE = [sys.executable, str(ROOT / "scripts" / "forge.py")]
PROJECT = "unittest-clock"
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "scripts"))
import _env  # noqa: E402  数据根隔离
import clock  # noqa: E402

DATA_ROOT = _env.isolate("clock")


def cli(*args, env_extra=None):
    env = dict(os.environ)
    env["SF_PROJECTS_DIR"] = str(DATA_ROOT)
    env.pop("SF_NOW", None)
    if env_extra:
        env.update(env_extra)
    r = subprocess.run(FORGE + list(args), capture_output=True, text=True,
                       env=env, cwd=ROOT)
    out = (r.stdout or "").strip()
    try:
        return json.loads(out[out.index("{"):])
    except Exception:
        return {"ok": False, "raw": out, "err": (r.stderr or "")[-400:]}


class TestClockFreeze(unittest.TestCase):
    def setUp(self):
        self._saved = os.environ.get("SF_NOW")

    def tearDown(self):
        if self._saved is None:
            os.environ.pop("SF_NOW", None)
        else:
            os.environ["SF_NOW"] = self._saved

    def test_iso_freeze(self):
        os.environ["SF_NOW"] = "2026-01-02T03:04:05+08:00"
        self.assertEqual(clock.now_iso(), "2026-01-02T03:04:05+08:00")
        self.assertEqual(clock.today_str(), "2026-01-02")
        self.assertEqual(clock.datestr(), "20260102")

    def test_z_suffix_freeze(self):
        os.environ["SF_NOW"] = "2026-01-02T00:00:00Z"
        self.assertEqual(clock.now().date().isoformat(), "2026-01-02")
        self.assertEqual(clock.now(timezone.utc).utcoffset().total_seconds(), 0)

    def test_invalid_falls_back(self):
        os.environ["SF_NOW"] = "not-a-time"
        self.assertLess(abs((clock.now() - datetime.now(timezone.utc)).total_seconds()), 120)

    def test_unset_is_real(self):
        os.environ.pop("SF_NOW", None)
        self.assertLess(abs((clock.now() - datetime.now(timezone.utc)).total_seconds()), 120)

    def test_no_caller_bypasses_clock(self):
        """六条链路里不应再有裸 datetime.now()（clock.py 自身除外）。"""
        import re
        offenders = []
        for p in sorted((ROOT / "scripts").glob("*.py")):
            if p.name == "clock.py":
                continue
            if re.search(r"datetime\.now\(", p.read_text(encoding="utf-8")):
                offenders.append(p.name)
        self.assertEqual(offenders, [], f"仍有绕过 clock 的调用：{offenders}")


class TestClockReachesCli(unittest.TestCase):
    def test_friction_window_follows_frozen_now(self):
        cli("new-project", "--name", PROJECT)
        r = cli("--project", PROJECT, "friction", "--days", "30",
                env_extra={"SF_NOW": "2026-01-02T03:04:05+08:00"})
        self.assertTrue(r.get("ok"), r)
        self.assertTrue(r["window"]["until"].startswith("2026-01-02T03:04:05"),
                        r["window"])
        self.assertTrue(r["window"]["since"].startswith("2025-12-03"), r["window"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
