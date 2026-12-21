#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""smoke.py — Scenario Forge 一键端到端冒烟。

在临时项目 projects/smoke-tmp/ 上跑通全链，跑完删除项目：
  new-project → 画像/网格准备 → propose ×2 → approve ×2 → list
  → build-suite → derive → report(含自动回写) → stats → 清理

只做「验证仓库可用」这一件事，不碰 default 等真实项目。
仅用 Python 3 标准库。
"""

import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FORGE = ROOT / "scripts" / "forge.py"
TMP_PROJECT = "smoke-tmp"

PASS, FAIL = "✓", "✗"
results = []


def run(*args, expect_ok=True):
    proc = subprocess.run([sys.executable, str(FORGE)] + list(args),
                          capture_output=True, text=True, timeout=60)
    out = proc.stdout.strip()
    ok = proc.returncode == 0
    if ok != expect_ok:
        print(f"{FAIL} {' '.join(args[:3])} -> rc={proc.returncode}")
        print("   ", (proc.stderr.strip() or out)[:200])
        results.append(False)
        return {}
    if not ok:
        # 预期失败：返回空，由调用方 check
        return {}
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        results.append(False)
        return {}


def check(name, cond, detail=""):
    results.append(bool(cond))
    print(f"{PASS if cond else FAIL} {name}" + (f"  ({detail})" if detail else ""))


def main():
    pdir = ROOT / "projects" / TMP_PROJECT
    if pdir.exists():
        shutil.rmtree(pdir)

    # 0) 新建项目骨架
    r = run("new-project", "--name", TMP_PROJECT)
    check("new-project 建骨架", r.get("created") is True)

    # 1) 补画像库与网格（冒烟用最小画像集）
    pdir.joinpath("personas", "P-001.md").write_text(
        "# P-001 冒烟画像\n\n- 画像锚点：冒烟测试用\n\n> AI生成\n", encoding="utf-8")
    pdir.joinpath("personas", "P-002.md").write_text(
        "# P-002 冒烟画像二\n\n- 画像锚点：冒烟测试用二\n\n> AI生成\n", encoding="utf-8")
    grid = json.loads(pdir.joinpath("grid.json").read_text(encoding="utf-8"))
    grid["persona_axis"] = ["冒烟画像", "冒烟画像二"]
    grid["task_axis"] = [{"id": "T1", "name": "核心", "weight": 5},
                         {"id": "T2", "name": "周边", "weight": 3}]
    grid["cells"] = {f"{p}|{t}": [] for p in grid["persona_axis"]
                     for t in ("T1", "T2")}
    pdir.joinpath("grid.json").write_text(
        json.dumps(grid, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 2) 提案（含缺字段拒收验证）
    sc1 = {"id": "SC-901", "persona_anchor": "P-001", "task": "冒烟任务一",
           "expected_outcome": "能走通", "failure_modes": ["卡点A"],
           "acceptance_ref": "rubric-v1#D1", "status": "active", "task_axis": "T1"}
    sc2 = {"id": "SC-902", "persona_anchor": "P-002", "task": "冒烟任务二",
           "expected_outcome": "能走通", "failure_modes": ["卡点B"],
           "acceptance_ref": "rubric-v1#D2", "status": "active", "task_axis": "T2"}
    pa = ["--project", TMP_PROJECT]
    r = run(*pa, "propose", "--json", json.dumps({"op": "new_scenario", "scenario": sc1},
                                                 ensure_ascii=False))
    check("propose SC-901", r.get("pr_id") == "PR-0001")
    r = run(*pa, "propose", "--json", json.dumps({"op": "new_scenario", "scenario": sc2},
                                                 ensure_ascii=False))
    check("propose SC-902", r.get("pr_id") == "PR-0002")
    bad = dict(sc1); bad.pop("expected_outcome")
    run(*pa, "propose", "--json", json.dumps({"op": "new_scenario", "scenario": bad},
                                             ensure_ascii=False), expect_ok=False)
    check("缺字段拒收", True)

    # 3) 批准入库
    r = run(*pa, "approve", "--pr", "PR-0001")
    check("approve PR-0001", r.get("status") == "approved")
    r = run(*pa, "approve", "--pr", "PR-0002")
    check("approve PR-0002", r.get("status") == "approved")

    # 4) 活库与网格挂格
    r = run(*pa, "list", "--status", "active")
    check("list active=2", r.get("count") == 2)
    g = json.loads(pdir.joinpath("grid.json").read_text(encoding="utf-8"))
    nonempty = sum(1 for v in g["cells"].values() if v)
    check("网格自动挂格 2 格", nonempty == 2, f"actual {nonempty}")

    # 5) 组卷与派生
    r = run(*pa, "build-suite")
    suite_id = r.get("suite_id", "")
    check("build-suite", bool(suite_id), suite_id)
    r = run(*pa, "derive", "--suite", suite_id)
    check("derive 2 需求卡", len(r.get("demands", [])) == 2)

    # 6) report 回写（F2 自动产低影响提案并生效）
    ev = {"summary": "冒烟评估", "scores": {"D1": 5, "D2": 3, "D3": 4, "D4": 4, "D5": 4},
          "failure_levels": ["F2"], "new_failure_mode": "冒烟新增失败模式"}
    r = run(*pa, "report", "--scenario", "SC-901",
            "--evidence", json.dumps(ev, ensure_ascii=False))
    check("report 记台账", r.get("ledgered") is True)
    sc = json.loads(pdir.joinpath("scenarios", "SC-901.json").read_text(encoding="utf-8"))
    check("F2 失败模式自动回流", "冒烟新增失败模式" in sc.get("failure_modes", []))

    # 7) 统计
    r = run(*pa, "stats")
    check("stats 覆盖 2/4（两场景各占一格）", r.get("coverage") == "2/4", r.get("coverage", ""))

    # 8) 重复批准应拒绝（幂等）
    run(*pa, "approve", "--pr", "PR-0001", expect_ok=False)
    check("重复批准被拒", True)

    # 9) 清理
    shutil.rmtree(pdir)
    check("清理临时项目", not pdir.exists())

    print("-" * 40)
    total, passed = len(results), sum(results)
    print(f"冒烟结果：{passed}/{total} 通过")
    sys.exit(0 if passed == total else 1)


if __name__ == "__main__":
    main()