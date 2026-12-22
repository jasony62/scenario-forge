#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""run_tests.py — 全量测试统一入口。

用法：python3 tests/run_tests.py [-v]
分层：forge（CLI 核心）→ server（HTTP 转接）→ mcp（协议层）
结束后统一清理测试项目残留，防止测试垃圾污染真实项目列表。

与 scripts/smoke.py 的分工：smoke 是端到端链路清单（13 步全链），
本套件是按功能域拆分的单元/接口测试，两者互补。
"""

import subprocess
import sys
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEST_PROJECTS = ["unittest-tmp", "unittest-srv", "unittest-srv2", "unittest-srv3",
                 "unittest-srv4", "unittest-mcp", "unittest-empty", "unittest-ren",
                 "unittest-ren2"]


def run_suite(module, verbose=False):
    cmd = [sys.executable, f"tests/{module}.py"]
    if verbose:
        cmd.append("-v")
    print(f"\n===== {module} =====")
    r = subprocess.run(cmd, cwd=ROOT, timeout=300)
    return r.returncode


def cleanup():
    for name in TEST_PROJECTS:
        d = ROOT / "projects" / name
        if d.exists():
            shutil.rmtree(d)
    # mcp 测试结束已按 confirm 流程删除，此处兜底幂等


def main():
    verbose = "-v" in sys.argv
    failures = 0
    for module in ("test_forge", "test_server", "test_mcp"):
        if run_suite(module, verbose) != 0:
            failures += 1
    cleanup()
    print("\n" + "=" * 44)
    if failures:
        print(f"测试未全过：{failures} 个套件有失败")
        sys.exit(1)
    print("全部测试通过（forge 38 + server 14 + mcp 10）")
    print("测试项目残留已清理")


if __name__ == "__main__":
    main()