#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""acceptance.py — 智能体接入面验收（以外部智能体身份经 MCP 全链自检）。

用途：契约或工具面改动后，确认「智能体真的能仅凭契约把这个库用起来」。
与单元测试的分工：单元测试用隔离测试项目验行为；本脚本对指定真实项目做
只读验收（不写数据），适合接入前/改动后跑一遍。

用法：
  python3 scripts/acceptance.py                # 默认验收 default 项目
  python3 scripts/acceptance.py --project X    # 指定项目
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MCP = ROOT / "scripts" / "mcp-server.py"


class Client:
    def __init__(self):
        self.proc = subprocess.Popen([sys.executable, str(MCP)],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     text=True)
        self._id = 0

    def rpc(self, method, params=None):
        req = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            req["params"] = params
        self._id += 1
        req["id"] = self._id
        self.proc.stdin.write(json.dumps(req) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline().strip()
        return json.loads(line) if line else None

    def call(self, name, args=None):
        return self.rpc("tools/call", {"name": name, "arguments": args or {}})

    @staticmethod
    def sc(resp):
        return resp["result"]["structuredContent"]

    def close(self):
        self.proc.terminate()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)


def main():
    ap = argparse.ArgumentParser(description="Scenario Forge 智能体接入面验收")
    ap.add_argument("--project", default="default")
    args = ap.parse_args()
    proj = args.project

    results = []

    def check(name, cond, detail=""):
        results.append(bool(cond))
        print(f"{'✓' if cond else '✗'} {name}" + (f"  ({detail})" if detail and not cond else ""))

    c = Client()
    try:
        r = c.rpc("initialize", {"protocolVersion": "2024-11-05"})
        check("握手：serverInfo 返回", r["result"]["serverInfo"]["name"] == "scenario-forge")
        r = c.rpc("tools/list")
        n_tools = len(r["result"]["tools"])
        check("工具面列举（≥27）", n_tools >= 27, f"actual={n_tools}")

        contract = c.sc(c.call("sf_contract"))["result"]
        check("契约：默认返回核心语义", "sections" in contract and "proposal_ops" in contract)
        eps = c.sc(c.call("sf_contract", {"section": "endpoints"}))["result"]["endpoints"]
        check("契约：端点索引可取", len(eps) >= 30, f"actual={len(eps)}")
        check("契约：proposal 七种 op", len(contract["proposal_ops"]) == 7)
        caps = c.sc(c.call("sf_contract", {"section": "capabilities"}))["result"]["capabilities"]
        check("契约：三端能力无差集", caps["aligned"] is True)

        stats = c.sc(c.call("sf_stats", {"project": proj}))
        check(f"库况可读（{proj}）", stats["ok"] and stats["result"]["project"] == proj)
        check("巡检通过", c.sc(c.call("sf_check", {"project": proj}))["result"]["ok"] is True)

        grid = c.sc(c.call("sf_grid", {"project": proj}))["result"]
        check("网格可读（含 cells）", "cells" in grid and "task_axis" in grid)

        personas = c.sc(c.call("sf_personas", {"project": proj}))["result"]["personas"]
        check("画像可读（带锚点）", all("anchor" in p for p in personas), f"n={len(personas)}")

        ledger = c.sc(c.call("sf_ledger", {"project": proj, "limit": "3"}))["result"]
        check("台账分页生效", ledger["count"] <= 3 and "total" in ledger)
        check("台账带 event_id", all(str(e.get("event_id", "")).startswith("LE-")
                                    for e in ledger["entries"]))
        ledger2 = c.sc(c.call("sf_ledger", {"project": proj, "limit": "1",
                                            "offset": "1"}))["result"]
        check("台账 offset 翻页生效",
              ledger2["offset"] == 1 and ledger2["limit"] == 1
              and ledger2["count"] <= 1 and ledger2["total"] == ledger["total"])

        # 只读分页协议自检：增长型列表均回传 total/count/offset/limit/truncated
        for tool, list_key in (("sf_demands", "demands"), ("sf_reports", "reports"),
                               ("sf_suites", "suites")):
            res = c.sc(c.call(tool, {"project": proj, "limit": "1"}))["result"]
            check(f"{tool} 分页字段一致",
                  res.get("limit") == 1 and res.get("offset") == 0
                  and isinstance(res.get("total"), int)
                  and isinstance(res.get("count"), int)
                  and isinstance(res.get("truncated"), bool)
                  and isinstance(res.get(list_key), list))
        pend = c.sc(c.call("sf_pending", {"project": proj, "limit": "1"}))["result"]
        check("sf_pending 分页与全量计数",
              pend.get("limit") == 1 and pend.get("offset") == 0
              and isinstance(pend.get("pending_total"), int)
              and isinstance(pend.get("history_total"), int)
              and "counts" in pend)

        suites = stats["result"].get("suites") or []
        if suites:
            sd = c.sc(c.call("sf_suite_detail", {"project": proj,
                                                 "suite_id": suites[0]["suite_id"]}))
            check("场景集详情可读", sd["ok"] and sd["result"]["suite_id"] == suites[0]["suite_id"])
        else:
            check("场景集详情可读（无场景集，跳过）", True)

        scen = c.sc(c.call("sf_list_scenarios", {"project": proj,
                                                 "status": "active", "limit": "1"}))["result"]
        check("场景列表分页字段一致",
              scen.get("limit") == 1 and scen.get("offset") == 0
              and "truncated" in scen and isinstance(scen.get("total"), int))
        if scen["scenarios"]:
            sid = scen["scenarios"][0]["id"]
            detail = c.sc(c.call("sf_scenario_detail", {"project": proj,
                                                        "scenario_id": sid}))
            check("场景详情五段齐", detail["ok"] and all(
                k in detail["result"] for k in ("scenario", "persona", "rubric", "history", "suites")))
            check("详情历史带 event_id", all(
                str(e.get("event_id", "")).startswith("LE-")
                for e in detail["result"]["history"]))
        else:
            check("场景详情（无 active 场景，跳过）", True)

        # 错误契约
        r = c.call("sf_approve", {"project": proj, "pr_id": "PR-9999"})
        check("失败置 isError", r["result"]["isError"] is True)
        check("失败带结构化错误码",
              r["result"]["structuredContent"]["error"]["code"] == "NOT_FOUND")
        r = c.call("sf_ledger", {"project": proj, "limit": "abc"})
        check("整型参数前置校验", "整数" in r.get("error", {}).get("message", ""))
        r = c.call("sf_ledger", {"project": proj, "limit": "0"})
        check("limit=0 统一 VALIDATION",
              r["result"]["isError"] is True
              and r["result"]["structuredContent"]["error"]["code"] == "VALIDATION")
        check("未知工具被拒", "error" in c.call("sf_nope"))
    finally:
        c.close()

    passed, total = sum(results), len(results)
    print("-" * 44)
    print(f"接入面验收：{passed}/{total} 通过（项目 {proj}）")
    sys.exit(0 if passed == total else 1)


if __name__ == "__main__":
    main()
