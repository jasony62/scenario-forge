#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""smoke.py — Scenario Forge 一键端到端冒烟。

在临时数据根 `.temp/smoke-<pid>/` 上跑通全链，跑完整个目录删除：
  new-project → 画像/网格准备 → propose ×2 → approve ×2 → list
  → build-suite → derive → report(含自动回写) → stats → 清理

数据根经 SF_PROJECTS_DIR 注入（缺省临时目录），不读写仓库内 projects/，
也不在 _projects.jsonl / _events / 旧版 _agent_events.jsonl 留测试登记。
仅用 Python 3 标准库。
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FORGE = ROOT / "scripts" / "forge.py"
TMP_PROJECT = "smoke-tmp"

# 数据根隔离：外部指定 SF_PROJECTS_DIR 就用它，否则用一次性临时目录
_OWN_ROOT = not os.environ.get("SF_PROJECTS_DIR", "").strip()
DATA_ROOT = Path(os.environ["SF_PROJECTS_DIR"]).expanduser().resolve() if not _OWN_ROOT \
    else ROOT / ".temp" / f"smoke-{os.getpid()}"
os.environ["SF_PROJECTS_DIR"] = str(DATA_ROOT)

PASS, FAIL = "✓", "✗"
results = []


def run(*args, expect_ok=True):
    proc = subprocess.run([sys.executable, str(FORGE)] + list(args),
                          capture_output=True, text=True, timeout=60)
    out = proc.stdout.strip()
    ok = proc.returncode == 0
    if ok != expect_ok:
        # 与预期不符才算失败；预期失败（expect_ok=False 且真的失败）不计
        print(f"{FAIL} {' '.join(args[:3])} -> rc={proc.returncode}（预期 {'成功' if expect_ok else '失败'}）")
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
    shutil.rmtree(DATA_ROOT, ignore_errors=True)
    DATA_ROOT.mkdir(parents=True, exist_ok=True)
    pdir = DATA_ROOT / TMP_PROJECT
    if pdir.exists():
        shutil.rmtree(pdir)

    # 0) 数据根只有 default 骨架（隔离环境里自建，不读真实 default 数据）
    run("new-project", "--name", "default")

    # 1) 新建项目骨架
    r = run("new-project", "--name", TMP_PROJECT)
    check("new-project 建骨架", r.get("created") is True)

    # 1b) 初始化引导：add-persona + set-grid 免手编文件（缺口2）
    r = run("--project", TMP_PROJECT, "add-persona", "--name", "冒烟画像", "--anchor", "冒烟测试用", "--negative", "不懂术语")
    check("add-persona 自动编号 P-001", r.get("persona_id") == "P-001")
    r = run("--project", TMP_PROJECT, "add-persona", "--name", "冒烟画像二", "--anchor", "冒烟测试用二")
    check("add-persona 编号递增 P-002", r.get("persona_id") == "P-002")
    r = run("--project", TMP_PROJECT, "set-grid", "--tasks", "T1:核心:5,T2:周边:3")
    check("set-grid 设置任务轴", len(r.get("task_axis", [])) == 2)
    g = json.loads((DATA_ROOT / TMP_PROJECT / "grid.json").read_text(encoding="utf-8"))
    check("网格自动生成 2×2 格", len(g["cells"]) == 4 and all(k in g["cells"] for k in ("冒烟画像|T1", "冒烟画像二|T2")))
    bad_task = run("--project", TMP_PROJECT, "set-grid", "--tasks", "T1核心", expect_ok=False)  # 缺分隔应报错
    check("set-grid 格式错误拒收", True)

    # 1c) rubric 初始化（缺口3；受审计：--version 必填，重名 CONFLICT）
    r = run("--project", TMP_PROJECT, "init-rubric", "--version", "rubric-v1")
    check("init-rubric 入库", r.get("created") is True)
    proc = subprocess.run([sys.executable, str(FORGE), "--project", TMP_PROJECT,
                           "init-rubric", "--version", "rubric-v1"],
                          capture_output=True, text=True)
    sferrs = [l for l in proc.stderr.splitlines() if l.startswith("[SFERR]")]
    check("init-rubric 重名拒收（CONFLICT）",
          proc.returncode != 0 and bool(sferrs)
          and json.loads(sferrs[-1][len("[SFERR]"):])["code"] == "CONFLICT")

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

    # 3b) 待审提案全量内容（缺口1：审核可见场景卡详情，不盲批）
    r = run(*pa, "propose", "--json", json.dumps({
        "op": "new_scenario", "scenario": {**sc1, "id": "SC-903", "task": "审核可视场景"},
        "reason": "待审内容可见性测试"}, ensure_ascii=False))
    r2 = run(*pa, "pending")
    vis = next((p for p in r2.get("pending", []) if p.get("scenario", {}).get("task") == "审核可视场景"), None)
    check("待审提案带全量内容（不盲批）", bool(vis and vis["scenario"].get("expected_outcome")
          and "failure_modes" in vis["scenario"] and "persona" in vis["scenario"]))

    # 4) 活库与网格挂格
    r = run(*pa, "list", "--status", "active")
    check("list active=2", r.get("count") == 2)
    g = json.loads(pdir.joinpath("grid.json").read_text(encoding="utf-8"))
    nonempty = sum(1 for v in g["cells"].values() if v)
    check("网格自动挂格 2 格", nonempty == 2, f"actual {nonempty}")

    # 5) 组卷与派生（一卷一卡）
    r = run(*pa, "build-suite")
    suite_id = r.get("suite_id", "")
    check("build-suite", bool(suite_id), suite_id)
    r = run(*pa, "derive", "--suite", suite_id)
    check("derive 一卷一卡", len(r.get("demands", [])) == 1 and r.get("scenarios") == 2,
          json.dumps(r, ensure_ascii=False)[:120])

    # 6) report 回写（F2 自动产低影响提案并生效）；rubric 校验（缺口3）
    ev = {"summary": "冒烟评估", "scores": {"D1": 5, "D2": 3, "D3": 4, "D4": 4, "D5": 4},
          "failure_levels": ["F2"], "new_failure_mode": "冒烟新增失败模式"}
    r = run(*pa, "report", "--scenario", "SC-901",
            "--evidence", json.dumps(ev, ensure_ascii=False))
    check("report 记台账", r.get("ledgered") is True)
    sc = json.loads(pdir.joinpath("scenarios", "SC-901.json").read_text(encoding="utf-8"))
    check("F2 失败模式自动回流", "冒烟新增失败模式" in sc.get("failure_modes", []))

    # 6a) 评估报告独立化（一卷一卡）：卷级卡逐场景评分 → 归档报告并自动结单
    r = run(*pa, "demands")
    dm = r["demands"][0]["demand_id"]
    check("derive 一卷一卡（demands 单卡）", r["demands"][0]["scenarios"] == 2, str(r["demands"][0]))
    run(*pa, "demand-status", "--demand", dm, "--actor", "dev-agent")
    run(*pa, "demand-status", "--demand", dm, "--actor", "dev-agent")
    # 构造覆盖卡内全部场景的逐场景评分（SC-902 F2 带新失败模式回流）
    det = run(*pa, "demand-detail", "--demand", dm)
    evals = [{"scenario_id": s["scenario_id"],
              "scores": {"D1": 5, "D2": 4, "D3": 4, "D4": 3, "D5": 5},
              "total": 4.2 if s["scenario_id"] == "SC-901" else 3.1,
              "failure_levels": [] if s["scenario_id"] == "SC-901" else ["F2"],
              "summary": "冒烟逐场景",
              **({"new_failure_mode": "冒烟逐场景新增失败模式"} if s["scenario_id"] != "SC-901" else {})}
             for s in det["demand"]["scenarios"]]
    r = run(*pa, "report", "--demand", dm, "--actor", "eval-agent",
            "--evidence", json.dumps({"scenario_evals": evals, "summary": "卷级冒烟"}, ensure_ascii=False))
    check("report --demand 卷级报告并自动结单",
          r.get("report_id") == f"RPT-{dm}" and r.get("demand_status") == "evaluated"
          and r.get("evaluated") == 2)
    check("F2 场景逐场景回流", "SC-902" in (r.get("prd_for") or []))
    rpt = json.loads(pdir.joinpath("reports", f"RPT-{dm}.json").read_text(encoding="utf-8"))
    check("RPT 卷级报告落盘（逐场景）",
          len(rpt.get("scenario_evals", [])) == 2 and "SC-902" in rpt.get("failed_scenarios", []))
    sc = json.loads(pdir.joinpath("scenarios", "SC-902.json").read_text(encoding="utf-8"))
    check("F2 失败模式自动回流场景卡", "冒烟逐场景新增失败模式" in sc.get("failure_modes", []))
    # 部分评分拒收
    run(*pa, "report", "--demand", dm, "--evidence",
        json.dumps({"scenario_evals": evals[:1]}, ensure_ascii=False), expect_ok=False)
    check("缺场景的评分拒收", True)

    # 7) 统计
    r = run(*pa, "stats")
    check("stats 覆盖 2/4（两场景各占一格）", r.get("coverage") == "2/4", r.get("coverage", ""))

    # 7b) 改场景：update_scenario 提案 → 人批准 → 内容生效；画像/轴变更重挂网格
    r = run(*pa, "propose", "--json", json.dumps({
        "op": "update_scenario", "scenario_id": "SC-901",
        "changes": {"task": "冒烟任务一（改）", "failure_modes": ["卡点A", "新卡点"]},
        "reason": "smoke 改场景"}, ensure_ascii=False))
    update_pr = r.get("pr_id", "")
    check(f"propose update_scenario {update_pr}", bool(update_pr))
    r = run(*pa, "approve", "--pr", update_pr)
    check("approve 改场景", r.get("status") == "approved")
    sc = json.loads(pdir.joinpath("scenarios", "SC-901.json").read_text(encoding="utf-8"))
    check("改场景内容生效", sc.get("task") == "冒烟任务一（改）" and "新卡点" in sc.get("failure_modes", []))
    # 不可改字段拒收
    run(*pa, "propose", "--json", json.dumps({
        "op": "update_scenario", "scenario_id": "SC-901",
        "changes": {"id": "SC-999"}}, ensure_ascii=False), expect_ok=False)
    check("改 id 字段拒收", True)

    # 7c) 删场景前先关轮：未关闭场景集引用的场景应拒删（防护优先验证）
    sc2 = {"id": "SC-902", "persona_anchor": "P-002", "task": "占位（不入库）",
           "expected_outcome": "x", "failure_modes": ["x"],
           "acceptance_ref": "rubric-v1#D1", "status": "active", "task_axis": "T2"}
    r = run(*pa, "propose", "--json", json.dumps({
        "op": "delete_scenario", "scenario_id": "SC-902",
        "reason": "smoke 删场景"}, ensure_ascii=False))
    del_pr = r.get("pr_id", "")
    check(f"propose delete_scenario {del_pr}", bool(del_pr))
    run(*pa, "approve", "--pr", del_pr, expect_ok=False)
    check("被未关闭场景集引用时拒删（防护）", True)
    r = run(*pa, "close-suite", "--suite", suite_id, "--note", "smoke close")
    check("close-suite 关轮", r.get("status") == "closed")
    check("close-suite 回传台账事件 id", str(r.get("ledger_event", "")).startswith("LE-"))
    r = run(*pa, "approve", "--pr", del_pr)
    check("关轮后批准删场景", r.get("status") == "approved")
    check("场景文件已删", not pdir.joinpath("scenarios", "SC-902.json").exists())
    g = json.loads(pdir.joinpath("grid.json").read_text(encoding="utf-8"))
    leftover = [k for k, v in g["cells"].items() if "SC-902" in v]
    check("网格已除名", not leftover, str(leftover))
    # id 复用拒收
    run(*pa, "propose", "--json", json.dumps({"op": "new_scenario", "scenario": sc2},
                                             ensure_ascii=False), expect_ok=False)
    check("删除后 id 复用拒收", True)

    # 6b) 需求卡状态机（缺口4）+ 一致性巡检（缺口7）+ 健康指标（缺口8）：另建一卷取未流转卡
    r = run(*pa, "build-suite")
    suite_b = r.get("suite_id", "")
    run(*pa, "derive", "--suite", suite_b)
    r = run(*pa, "demands")
    check("demands 列表返回", r.get("count", 0) >= 2)
    first = f"DM-{suite_b}"
    r = run(*pa, "demand-status", "--demand", first, "--actor", "dev-agent")
    check("需求卡 derived→claimed", r.get("status") == "claimed")
    r = run(*pa, "demand-status", "--demand", first, "--actor", "dev-agent")
    check("需求卡 claimed→delivered", r.get("status") == "delivered")
    run(*pa, "demand-status", "--demand", first, "--to", "claimed", "--actor", "x", expect_ok=False)
    check("需求卡非法回退拒收", True)
    r = run(*pa, "check")
    check("一致性巡检通过", r.get("ok") is True, f"problems={r.get('problems', [])}")
    # 人为制造孤儿引用 → 巡检应报警
    g = json.loads(pdir.joinpath("grid.json").read_text(encoding="utf-8"))
    g["cells"]["冒烟画像|T1"].append("SC-999")
    pdir.joinpath("grid.json").write_text(json.dumps(g, ensure_ascii=False, indent=2), encoding="utf-8")
    run(*pa, "check", expect_ok=False)
    check("孤儿引用被巡检发现", True)
    g["cells"]["冒烟画像|T1"].remove("SC-999")
    pdir.joinpath("grid.json").write_text(json.dumps(g, ensure_ascii=False, indent=2), encoding="utf-8")
    # 重复批准应拒绝（幂等）
    run(*pa, "approve", "--pr", "PR-0001", expect_ok=False)
    check("重复批准被拒", True)
    r = run(*pa, "stats")
    h = r.get("health", {})
    check("stats 健康指标就绪", "reject_rate" in h and "judging_decidable_pct" in h
          and h.get("rubric_available") is True, f"health={h}")

    # 6c) 智能体接入面（接入友好性整改验收：契约/枚举/错误码/分页/幂等/并置名称）
    r = run("contract")
    check("contract 默认只给语义与目录（不含端点明细）",
          "endpoints" not in r and r.get("sections", {}).get("endpoints", {}).get("count", 0) >= 30)
    check("contract 含 proposal 七种 op 变体", len(r.get("proposal_ops", {})) == 7)
    r = run("contract", "--section", "capabilities")
    check("contract 三端能力对齐", r.get("capabilities", {}).get("aligned") is True)
    r = run("contract", "--endpoint", "propose")
    check("contract 单端点可取", r.get("endpoint", {}).get("id") == "propose"
          and "body" in r["endpoint"].get("params", {}))
    r = run("enums")
    check("enums 枚举字典齐备", all(k in r.get("enums", {}) for k in
          ("scenario_status", "proposal_op", "demand_status", "failure_level", "error_code")))
    r = run(*pa, "ledger", "--limit", "2")
    check("ledger 分页生效", r.get("count") == 2 and r.get("total", 0) >= 2
          and r.get("truncated") is True, f"total={r.get('total')}")
    check("台账事件 id 齐备（LE-xxxxx）", all(
          str(e.get("event_id", "")).startswith("LE-") for e in r.get("entries", [])))
    proc = subprocess.run([sys.executable, str(FORGE), "--project", "no-such-proj", "stats"],
                          capture_output=True, text=True)
    sferr = [l for l in proc.stderr.splitlines() if l.startswith("[SFERR]")]
    check("错误带回结构化错误码 NOT_FOUND", bool(sferr) and
          json.loads(sferr[0][len("[SFERR]"):])["code"] == "NOT_FOUND")
    idem = {"op": "append_failure_mode", "scenario_id": "SC-901",
            "failure_mode": "幂等冒烟模式", "client_ref": "smoke-idem-1"}
    r1 = run(*pa, "propose", "--json", json.dumps(idem, ensure_ascii=False))
    r2 = run(*pa, "propose", "--json", json.dumps(idem, ensure_ascii=False))
    check("propose client_ref 幂等", r2.get("duplicate") is True
          and r2.get("pr_id") == r1.get("pr_id"))
    r = run(*pa, "list", "--limit", "2")
    check("list 分页并置画像名", 0 < r.get("count", 0) <= 2
          and all("persona_name" in x and "task_axis" in x for x in r.get("scenarios", [])))

    # 7d) 项目改名与删除 + default 不受影响（先收口 6b 的第二卷）
    run(*pa, "close-suite", "--suite", suite_b, "--note", "smoke close 2")
    r = run("rename-project", "--old", TMP_PROJECT, "--new", TMP_PROJECT + "2")
    check("项目改名", r.get("ok") is True)
    check("改名后目录存在", (DATA_ROOT / (TMP_PROJECT + "2")).is_dir())
    run("delete-project", "--name", TMP_PROJECT + "2", expect_ok=False)  # 缺 confirm 应失败
    check("删项目缺 confirm 拒收", True)
    run("delete-project", "--name", "default", "--confirm", "default", expect_ok=False)
    check("default 项目拒删", True)
    r = run("delete-project", "--name", TMP_PROJECT + "2", "--confirm", TMP_PROJECT + "2")
    check("删项目（带 confirm）", r.get("deleted") is True)
    check("项目目录已删", not (DATA_ROOT / (TMP_PROJECT + "2")).exists())
    r = run("--project", "default", "stats")
    check("default 项目完好", r.get("project") == "default")
    reg = DATA_ROOT / "_projects.jsonl"
    check("全局事件登记存在", reg.exists())
    # 收尾：任何路径下的临时项目残留都清掉
    for _name in (TMP_PROJECT, TMP_PROJECT + "2"):
        _d = DATA_ROOT / _name
        if _d.exists():
            shutil.rmtree(_d)
    check("清理临时项目", not (DATA_ROOT / TMP_PROJECT).exists()
          and not (DATA_ROOT / (TMP_PROJECT + "2")).exists())
    # 隔离校验：仓库内 projects/ 不得出现冒烟项目（数据根全程在临时目录）
    check("数据根已隔离（仓库 projects/ 未写入）",
          not (ROOT / "projects" / TMP_PROJECT).exists())
    if _OWN_ROOT:
        shutil.rmtree(DATA_ROOT, ignore_errors=True)

    print("-" * 40)
    total, passed = len(results), sum(results)
    print(f"冒烟结果：{passed}/{total} 通过")
    sys.exit(0 if passed == total else 1)


if __name__ == "__main__":
    main()