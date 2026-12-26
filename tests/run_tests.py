#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""run_tests.py — 全量测试统一入口。

用法：python3 tests/run_tests.py [-v]
分层：forge（CLI 核心）→ server（HTTP 转接）→ mcp（协议层）

数据隔离：每个套件经 tests/_env.py 把 SF_PROJECTS_DIR 指向一次性目录
（.temp/test-projects/<suite>-<pid>/），跑完自动删除；仓库内 projects/
不再收到测试项目登记、智能体、事件与提示词覆盖。

与 scripts/smoke.py 的分工：smoke 是端到端链路清单（13 步全链），
本套件是按功能域拆分的单元/接口测试，两者互补。
"""

import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEST_PROJECTS = ["unittest-tmp", "unittest-srv", "unittest-srv2", "unittest-srv3",
                 "unittest-srv4", "unittest-mcp", "unittest-empty", "unittest-ren",
                 "unittest-ren2", "unittest-pol"]

SUITES = ("test_forge", "test_server", "test_agents", "test_mcp_http", "test_assertion",
          "test_mcp", "test_contract", "test_policy", "test_bundle", "test_clock")


def run_suite(module, verbose=False):
    cmd = [sys.executable, f"tests/{module}.py"]
    if verbose:
        cmd.append("-v")
    print(f"\n===== {module} =====")
    r = subprocess.run(cmd, cwd=ROOT, timeout=300, capture_output=True, text=True)
    outp = (r.stdout + r.stderr).strip()
    print(outp)
    m = re.search(r"Ran (\d+) tests?", outp)
    return r.returncode, (int(m.group(1)) if m else 0)


def cleanup():
    # 隔离根：整目录清掉（各套件在自建时也会 atexit 清理，这里兜底）
    shutil.rmtree(ROOT / ".temp" / "test-projects", ignore_errors=True)
    # 兼容旧版测试留下的真实目录残留（迁移期兜底，正常情况下为空）
    for name in TEST_PROJECTS:
        d = ROOT / "projects" / name
        if d.exists():
            shutil.rmtree(d)


def main():
    verbose = "-v" in sys.argv
    failures = 0
    counts = []
    for module in SUITES:
        rc, n = run_suite(module, verbose)
        counts.append(f"{module.split('_')[-1]} {n}")
        if rc != 0:
            failures += 1
    cleanup()
    print("\n" + "=" * 44)
    if failures:
        print(f"测试未全过：{failures} 个套件有失败")
        sys.exit(1)
    print("全部测试通过（" + " + ".join(counts) + "）")
    print("测试数据根已隔离并清理（仓库 projects/ 未被写入）")


if __name__ == "__main__":
    main()