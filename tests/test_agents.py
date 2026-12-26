#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_agents.py — 智能体接入与运行监控测试（设计文档 §9.2）。

覆盖：①令牌签发/落盘 ②HUMAN_ONLY 硬拦 ③scope 矩阵 ④过期/停用/轮换
⑤--token 模式配对会话 ⑥事件日志与轮转 ⑦提示词版本 ⑧MCP 映射快照与代理错误。
第 9 组（全量回归）由 tests/run_tests.py 汇总执行。

真实 server 子进程（随机端口）+ 温和落盘断言；测试智能体/事件/提示词覆盖
在 tearDownClass 统一清理，不污染 default 项目。
"""

import http.cookiejar
import importlib.util
import json
import os
import subprocess
import sys
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
import contract as C  # noqa: E402

PORT = 18766
BASE = f"http://127.0.0.1:{PORT}"
TOKEN_PORT = 18767
TOKEN_BASE = f"http://127.0.0.1:{TOKEN_PORT}"
ADMIN_TOKEN = "unittest-agt-token"
TEST_PROJECT = "unittest-agt"

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _env  # noqa: E402  数据根隔离

DATA_ROOT = _env.isolate("agents")
AGENTS_FILE = DATA_ROOT / "_agents.json"
EVENTS_FILE = DATA_ROOT / "_agent_events.jsonl"
EVENTS_DIR = DATA_ROOT / "_events"
PROMPTS_FILE = DATA_ROOT / "_agent_prompts.json"
RUNS_FILE = DATA_ROOT / "_runs.json"


def event_files():
    """旧版轮转日志 + 按日归档（读侧兼容全部来源）。"""
    files = [EVENTS_FILE, Path(str(EVENTS_FILE) + ".1")]
    if EVENTS_DIR.is_dir():
        files.extend(sorted(EVENTS_DIR.glob("*.jsonl")))
    return files


def read_events():
    out = []
    for f in event_files():
        if not f.exists():
            continue
        for line in f.read_text(encoding="utf-8").splitlines():
            if line.strip():
                out.append(json.loads(line))
    return out

EVENT_FIELDS = {"ts", "request_id", "agent_id", "agent_name", "role", "project", "tool",
                "group", "target", "status", "error_code", "http_status",
                "duration_ms", "run_id", "via", "client",
                # 支撑内容戳（v0.31.0）：智能体调用带该角色在当前项目生效的提示词版本
                "prompt_role", "prompt_version", "prompt_source",
                # 内容指纹（v0.32.0）：版本号未变而正文被改时可识别
                "prompt_sig"}


def req(base, method, path, body=None, headers=None, cookiejar=None):
    """裸 HTTP 请求，返回 (status, dict, resp_headers)。"""
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(base + path, data=data, method=method)
    if data is not None:
        r.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    # 注意：空 CookieJar 是 falsy（实现 __len__），必须用 is not None 判定
    opener = (urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cookiejar))
              if cookiejar is not None else urllib.request.build_opener())
    try:
        with opener.open(r, timeout=15) as resp:
            return resp.status, json.loads(resp.read()), dict(resp.headers)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read()), dict(e.headers)
        except Exception:
            return e.code, {}, dict(e.headers)


def get(path, **kw):
    return req(BASE, "GET", path, **kw)[:2]


def post(path, body, **kw):
    return req(BASE, "POST", path, body=body, **kw)[:2]


def bearer(token):
    return {"Authorization": f"Bearer {token}",
            "X-SF-Via": "mcp", "X-SF-Client": "unit-test/0.10.0"}


def forge(*args, must=False):
    r = subprocess.run([sys.executable, str(SCRIPTS / "forge.py")] + list(args),
                       capture_output=True, text=True, timeout=30)
    if must:
        assert r.returncode == 0, f"forge 失败：{args}\n{r.stderr}"
    return r.stdout


def load_mcp(env_extra, modname):
    """按指定环境变量加载一份 mcp-server 模块（环境须在导入前生效）。"""
    saved = {}
    for k, v in env_extra.items():
        saved[k] = os.environ.get(k)
        os.environ[k] = v
    try:
        spec = importlib.util.spec_from_file_location(modname, SCRIPTS / "mcp-server.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def make_agent(name, scopes, **kw):
    payload = {"name": name, "role": kw.pop("role", "custom"), "scopes": scopes, **kw}
    s, r = post("/api/agents/create", payload)
    assert s == 200, f"创建智能体失败：{r}"
    return r


def _cleanup_global_state():
    """清理测试智能体 / 事件 / 提示词覆盖 / 运行（不触碰 default 业务数据）。"""
    if AGENTS_FILE.exists():
        data = json.loads(AGENTS_FILE.read_text(encoding="utf-8"))
        data["agents"] = [a for a in data["agents"]
                          if not str(a.get("name", "")).startswith("unittest-agt")]
        AGENTS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for f in event_files():
        if not f.exists():
            continue
        lines = [l for l in f.read_text(encoding="utf-8").splitlines()
                 if l.strip() and json.loads(l).get("project") != TEST_PROJECT]
        f.write_text("".join(l + "\n" for l in lines), encoding="utf-8")
    if PROMPTS_FILE.exists():
        store = json.loads(PROMPTS_FILE.read_text(encoding="utf-8"))
        for role_store in store.get("roles", {}).values():
            ov = role_store.get("overrides", {})
            for p in [p for p in ov if p == TEST_PROJECT]:
                del ov[p]
            role_store["history"] = [h for h in role_store.get("history", [])
                                     if h.get("project") != TEST_PROJECT]
        PROMPTS_FILE.write_text(json.dumps(store, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if RUNS_FILE.exists():
        d = json.loads(RUNS_FILE.read_text(encoding="utf-8"))
        d["runs"] = [r for r in d.get("runs", [])
                     if not str(r.get("run_id", "")).startswith("run-unit-agt")]
        RUNS_FILE.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


class TestAgentsBase(unittest.TestCase):
    """主服务（无 --token）：签发/矩阵/事件/提示词/MCP 代理。"""

    @classmethod
    def setUpClass(cls):
        forge("delete-project", "--name", TEST_PROJECT, "--confirm", TEST_PROJECT)
        forge("new-project", "--name", TEST_PROJECT)
        forge("--project", TEST_PROJECT, "add-persona", "--name", "测试画像", "--anchor", "单测")
        forge("--project", TEST_PROJECT, "set-grid", "--tasks", "T1:核心:5")
        forge("--project", TEST_PROJECT, "init-rubric", "--version", "rubric-v1")
        forge("--project", TEST_PROJECT, "propose", "--json", json.dumps({
            "op": "new_scenario", "proposed_by": "unittest",
            "scenario": {"id": "SC-701", "persona_anchor": "P-001", "task": "单测场景",
                         "expected_outOutcome": "x", "expected_outcome": "单测通过",
                         "failure_modes": ["y"], "acceptance_ref": "rubric-v1#D1",
                         "status": "active", "task_axis": "T1"}}, ensure_ascii=False))
        cls.proc = subprocess.Popen(
            [sys.executable, str(SCRIPTS / "server.py"), "--port", str(PORT), "--no-open"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(40):
            try:
                get("/api/stats?project=" + TEST_PROJECT)
                break
            except Exception:
                time.sleep(0.2)

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            # 某些环境会吞掉 SIGTERM（如受限沙箱），兜底强杀，避免占端口污染下一轮
            cls.proc.kill()
            cls.proc.wait(timeout=5)
        forge("delete-project", "--name", TEST_PROJECT, "--confirm", TEST_PROJECT)
        _cleanup_global_state()

    # ------------------------------------------------ ① 令牌签发与落盘
    def test_01_create_token_once_and_disk(self):
        r = make_agent("unittest-agt-01", {TEST_PROJECT: ["read"]})
        self.assertTrue(r["token"].startswith("sfk_"))
        self.assertNotIn("token_hash", r["agent"], "create 响应视图应脱敏（只回明文令牌）")
        raw = AGENTS_FILE.read_text(encoding="utf-8")
        self.assertNotIn(r["token"], raw, "令牌明文不得落盘")
        rec = [a for a in json.loads(raw)["agents"] if a["name"] == "unittest-agt-01"][0]
        self.assertEqual(rec["status"], "active")
        self.assertTrue(rec["token_hash"].startswith("sha256:"))
        self.assertTrue(rec["token_prefix"].endswith("…"))

    def test_02_create_rejects(self):
        s, r = post("/api/agents/create", {"name": "unittest-agt-01", "role": "dev",
                                           "scopes": {TEST_PROJECT: ["read"]}})
        self.assertEqual(s, 409)  # 重名 CONFLICT
        s, r = post("/api/agents/create", {"name": "unittest-agt-x", "role": "dev",
                                           "scopes": {TEST_PROJECT: ["nope"]}})
        self.assertEqual((s, r["error"]["code"]), (400, "VALIDATION"))
        s, r = post("/api/agents/create", {"name": "unittest-agt-x", "role": "dev",
                                           "scopes": {TEST_PROJECT: ["admin"]}})
        self.assertEqual((s, r["error"]["code"]), (400, "VALIDATION"))

    def test_03_role_is_scope_contract(self):
        """角色即权限契约：非 custom 角色的组必须等于预设组，偏离 409；custom 放行。"""
        # 角色 eval 只允许 read+eval，仅给 read → 409 CONFLICT 且 details 带 expected
        s, r = post("/api/agents/create", {"name": "unittest-agt-role1", "role": "eval",
                                           "scopes": {TEST_PROJECT: ["read"]}})
        self.assertEqual((s, r["error"]["code"]), (409, "CONFLICT"))
        self.assertEqual(r["error"]["details"]["role"], "eval")
        self.assertEqual(r["error"]["details"]["expected"], ["eval", "read"])
        self.assertIn("custom", r["error"]["message"])
        # 角色 scene_manage 给错组同样拒收
        s, r = post("/api/agents/create", {"name": "unittest-agt-role1", "role": "scene_manage",
                                           "scopes": {TEST_PROJECT: ["read", "eval"]}})
        self.assertEqual((s, r["error"]["code"]), (409, "CONFLICT"))
        # 角色与组一致 → 成功，视图带 effective_role / role_drift=false
        s, r = post("/api/agents/create", {"name": "unittest-agt-role1", "role": "eval",
                                           "scopes": {TEST_PROJECT: ["read", "eval"]}})
        self.assertEqual(s, 200, r)
        self.assertEqual(r["agent"]["effective_role"], "eval")
        self.assertFalse(r["agent"]["role_drift"])
        aid = r["agent"]["agent_id"]
        # 只改角色不给组 → 合并后偏离 → 409
        s, r = post("/api/agents/update", {"agent_id": aid, "patch": {"role": "demand_flow"}})
        self.assertEqual((s, r["error"]["code"]), (409, "CONFLICT"))
        self.assertEqual(r["error"]["details"]["given"], ["eval", "read"])
        # 角色与组一起改 → 成功
        s, r = post("/api/agents/update", {"agent_id": aid, "patch": {
            "role": "demand_flow", "scopes": {TEST_PROJECT: ["read", "demand"]}}})
        self.assertEqual(s, 200, r)
        self.assertEqual(r["agent"]["effective_role"], "demand_flow")
        # custom 自由组合放行
        s, r = post("/api/agents/create", {"name": "unittest-agt-role2", "role": "custom",
                                           "scopes": {TEST_PROJECT: ["read", "suite"]}})
        self.assertEqual(s, 200, r)
        self.assertFalse(r["agent"]["role_drift"])
        # 列表也带 effective_role（不是只有创建/更新响应带）
        s, j = get("/api/agents?limit=50")
        row = [x for x in j["agents"] if x["agent_id"] == aid][0]
        self.assertEqual((row["effective_role"], row["role_drift"]), ("demand_flow", False))
        # 旧角色名 dev 兼容：创建时归一化为 demand_flow，不算偏离
        s, r = post("/api/agents/create", {"name": "unittest-agt-role3", "role": "dev",
                                           "scopes": {TEST_PROJECT: ["read", "demand"]}})
        self.assertEqual(s, 200, r)
        self.assertEqual(r["agent"]["role"], "demand_flow")
        self.assertFalse(r["agent"]["role_drift"])

    def test_04_strategy_version_field(self):
        """strategy_version：可空字符串字段，创建/更新校验，脱敏视图透出，令牌仍只存 hash。"""
        s, r = post("/api/agents/create", {
            "name": "unittest-agt-sv", "role": "eval",
            "scopes": {TEST_PROJECT: ["read", "eval"]}, "strategy_version": "pv-a"})
        self.assertEqual(s, 200, r)
        self.assertEqual(r["agent"]["strategy_version"], "pv-a")
        self.assertNotIn("token_hash", r["agent"])
        aid = r["agent"]["agent_id"]
        raw = AGENTS_FILE.read_text(encoding="utf-8")
        self.assertNotIn(r["token"], raw, "令牌明文不得落盘")
        rec = [a for a in json.loads(raw)["agents"] if a["agent_id"] == aid][0]
        self.assertEqual(rec["strategy_version"], "pv-a")
        self.assertTrue(rec["token_hash"].startswith("sha256:"))
        # 更新为字符串 / null / 非法类型
        s, u = post("/api/agents/update", {"agent_id": aid,
                                           "patch": {"strategy_version": "pv-b"}})
        self.assertEqual((s, u["agent"]["strategy_version"]), (200, "pv-b"))
        s, u = post("/api/agents/update", {"agent_id": aid,
                                           "patch": {"strategy_version": None}})
        self.assertEqual((s, u["agent"]["strategy_version"]), (200, None))
        s, bad = post("/api/agents/update", {"agent_id": aid,
                                             "patch": {"strategy_version": 123}})
        self.assertEqual((s, bad["error"]["code"]), (400, "VALIDATION"))
        s, bad = post("/api/agents/create", {
            "name": "unittest-agt-sv-bad", "role": "eval",
            "scopes": {TEST_PROJECT: ["read", "eval"]}, "strategy_version": ["x"]})
        self.assertEqual((s, bad["error"]["code"]), (400, "VALIDATION"))
        s, j = get("/api/agents?limit=100")
        row = next(x for x in j["agents"] if x["agent_id"] == aid)
        self.assertIsNone(row["strategy_version"])
        self.assertTrue(all("token_hash" not in x for x in j["agents"]))

    def test_05_contract_redlines_unchanged(self):
        """红线快照：HUMAN_ONLY 工具、角色预设与能力组不被本改造改动。"""
        self.assertEqual(C.HUMAN_ONLY_TOOLS, {
            "sf_approve", "sf_reject", "sf_delete_project",
            "sf_delete_persona", "sf_delete_demand", "sf_set_approval_policy",
            "sf_init_rubric", "sf_canary", "sf_bench_freeze", "sf_bench_run",
            "sf_bench_score"})
        self.assertEqual(set(C.ROLE_PRESETS),
                         {"scene_manage", "demand_flow", "eval", "custom"})
        self.assertEqual(C.role_groups("eval"), ["read", "eval"])
        self.assertEqual(C.role_groups("scene_manage"), ["read", "scenario_edit", "suite"])
        self.assertEqual(C.role_groups("demand_flow"), ["read", "demand"])
        self.assertEqual(set(C.TOOL_GROUPS),
                         {"read", "scenario_edit", "suite", "demand", "eval", "admin"})

    # ------------------------------------------------ ③ scope 矩阵
    def test_10_scope_matrix(self):
        r = make_agent("unittest-agt-02", {TEST_PROJECT: ["read"]})
        tok = r["token"]
        # read 放行
        s, j, _ = req(BASE, "GET", f"/api/scenarios?project={TEST_PROJECT}", headers=bearer(tok))
        self.assertEqual(s, 200)
        # 未授权能力组（scenario_edit 经 POST /api/propose）→ 403，details 带项目与允许列表
        s, j = post("/api/propose", {"project": TEST_PROJECT, "op": "status_change",
                                     "scenario_id": "SC-701", "new_status": "deprecated"},
                    headers=bearer(tok))
        self.assertEqual((s, j["error"]["code"]), (403, "FORBIDDEN_SCOPE"))
        self.assertIn("group", j["error"]["details"])
        self.assertEqual(j["error"]["details"]["project"], TEST_PROJECT)
        # 跨项目 → 403，details 带允许项目
        s, j = get("/api/scenarios?project=default", headers=bearer(tok))
        self.assertEqual((s, j["error"].get("code")), (403, "FORBIDDEN_SCOPE"))

    def test_11_denied_calls_leave_no_business_trace(self):
        s, before = get(f"/api/ledger?project={TEST_PROJECT}&limit=1")
        total_before = before["total"]
        tok = make_agent("unittest-agt-03", {TEST_PROJECT: ["read"]})["token"]
        post("/api/propose", {"project": TEST_PROJECT, "op": "status_change",
                              "scenario_id": "SC-701", "new_status": "deprecated"},
             headers=bearer(tok))
        post("/api/build-suite", {"project": TEST_PROJECT}, headers=bearer(tok))
        s, after = get(f"/api/ledger?project={TEST_PROJECT}&limit=1")
        self.assertEqual(after["total"], total_before, "被拒调用不得写台账")

    # ------------------------------------------------ ② HUMAN_ONLY 硬拦
    def test_20_human_only_hard_block(self):
        r = make_agent("unittest-agt-04", {TEST_PROJECT: ["read"]})
        tok, aid = r["token"], r["agent"]["agent_id"]
        # 手改注册表注入 admin 组（模拟越权授权）
        data = json.loads(AGENTS_FILE.read_text(encoding="utf-8"))
        for a in data["agents"]:
            if a["agent_id"] == aid:
                a["scopes"][TEST_PROJECT] = ["read", "admin"]
        AGENTS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        # admin 组非人专属（new-project）：组在 scope 内 → 经业务校验执行，不 403
        # 人专属工具：无论 scope 怎么写一律 403 HUMAN_ONLY
        for path, body in [
            ("/api/approve", {"project": TEST_PROJECT, "pr_id": "PR-0001"}),
            ("/api/reject", {"project": TEST_PROJECT, "pr_id": "PR-0001", "reason": "单测"}),
            ("/api/delete-demand", {"project": TEST_PROJECT, "demand_id": "DM-x"}),
            ("/api/delete-persona", {"project": TEST_PROJECT, "persona_id": "P-001"}),
            ("/api/set-approval-policy", {"project": TEST_PROJECT, "mode": "assisted"}),
            ("/api/init-rubric", {"project": TEST_PROJECT, "version": "rubric-v2",
                                  "from": "rubric-v1"}),
            ("/api/canary", {"project": TEST_PROJECT}),
            ("/api/bench-freeze", {"project": TEST_PROJECT, "bench_id": "BENCH-001"}),
            ("/api/bench-run", {"project": TEST_PROJECT, "bench": "BENCH-001",
                                "run_id": "unit"}),
            ("/api/bench-score", {"project": TEST_PROJECT, "bench": "BENCH-001",
                                  "suite": "SUITE-x"}),
        ]:
            s, j = post(path, body, headers=bearer(tok))
            self.assertEqual((s, j["error"]["code"]), (403, "HUMAN_ONLY"), f"{path} 应被人专属硬拦")
        s, j = post("/api/delete-project", {"name": TEST_PROJECT, "confirm": TEST_PROJECT},
                    headers=bearer(tok))
        self.assertEqual((s, j["error"]["code"]), (403, "HUMAN_ONLY"))

    # ------------------------------------------------ ④ 过期/停用/删除/轮换
    def test_30_lifecycle(self):
        r = make_agent("unittest-agt-05", {TEST_PROJECT: ["read"]})
        tok, aid = r["token"], r["agent"]["agent_id"]
        self.assertEqual(get("/api/whoami", headers=bearer(tok))[0], 200)
        # 停用 → 401
        post("/api/agents/update", {"agent_id": aid, "patch": {"status": "inactive"}})
        s, j = get("/api/whoami", headers=bearer(tok))
        self.assertEqual((s, j["error"]["code"]), (401, "UNAUTHORIZED"))
        # 恢复并手工置过期 → 401
        post("/api/agents/update", {"agent_id": aid, "patch": {"status": "active"}})
        data = json.loads(AGENTS_FILE.read_text(encoding="utf-8"))
        for a in data["agents"]:
            if a["agent_id"] == aid:
                a["expires_at"] = "2000-01-01T00:00:00+08:00"
        AGENTS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        s, j = get("/api/whoami", headers=bearer(tok))
        self.assertEqual((s, j["error"]["code"]), (401, "UNAUTHORIZED"))
        # 轮换：旧 401 新可用
        post("/api/agents/update", {"agent_id": aid, "patch": {"expires_at": None}})
        rot = post("/api/agents/rotate-token", {"agent_id": aid})
        self.assertTrue(rot[1]["token"].startswith("sfk_"))
        s, _ = get("/api/whoami", headers=bearer(tok))
        self.assertEqual(s, 401)
        s, _ = get("/api/whoami", headers=bearer(rot[1]["token"]))
        self.assertEqual(s, 200)
        # 删除 → 401
        post("/api/agents/delete", {"agent_id": aid})
        s, _ = get("/api/whoami", headers=bearer(rot[1]["token"]))
        self.assertEqual(s, 401)

    # ------------------------------------------------ ⑥ 事件日志
    def test_40_event_log_shape(self):
        tok = make_agent("unittest-agt-06", {TEST_PROJECT: ["read"]})["token"]
        get(f"/api/scenarios?project={TEST_PROJECT}", headers=bearer(tok))
        post("/api/propose", {"project": TEST_PROJECT, "op": "status_change",
                              "scenario_id": "SC-701", "new_status": "deprecated"},
             headers=bearer(tok))
        events = read_events()
        mine_ok = [e for e in events
                   if e["project"] == TEST_PROJECT and e["status"] == "ok" and e["via"] == "mcp"]
        mine_denied = [e for e in events
                       if e["project"] == TEST_PROJECT and e["status"] == "denied"]
        self.assertTrue(mine_ok, "成功调用应记事件")
        self.assertTrue(mine_denied, "越权调用应记 denied 事件")
        for e in mine_ok + mine_denied:
            self.assertTrue(EVENT_FIELDS.issuperset(e.keys()), f"事件字段越界：{e}")
            self.assertGreaterEqual(e["duration_ms"], 0)
            self.assertTrue(e["tool"])
        # 成功调用记 MCP 工具名（sf_list_scenarios）而非路径
        self.assertTrue(any(e["tool"] == "sf_list_scenarios" for e in mine_ok))
        # 新事件按日归档到 _events/YYYY-MM-DD.jsonl（不再写旧版根文件）
        self.assertTrue(any(EVENTS_DIR.glob("*.jsonl")), "事件应落入 _events 按日归档")
        # 不记请求正文
        raw = "\n".join(f.read_text(encoding="utf-8") for f in event_files() if f.exists())
        self.assertNotIn("new_status", raw.split("unittest-agt")[-1][:2000] if "unittest-agt" in raw else "")

    def test_41_event_rotation_in_process(self):
        """按日归档切分 + 旧日志兼容 + 180 天惰性清理 + 并发追加（进程内注入临时目录）。"""
        spec = importlib.util.spec_from_file_location("srv_rot", SCRIPTS / "server.py")
        srv = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(srv)
        import tempfile
        import threading
        from datetime import datetime, timedelta
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            srv.EVENTS_FILE = root / "_agent_events.jsonl"
            srv.EVENTS_DIR = root / "_events"
            srv.EVENTS_MAX_BYTES = 250
            srv.EVENTS_DAY_MAX_BYTES = 250
            srv.EVENTS_ROTATE_BYTES = 250
            for i in range(6):
                ev = {"ts": f"2026-12-24T00:00:0{i}", "agent_id": "x",
                      "project": "p", "tool": f"t{i}", "status": "ok"}
                if i == 0:
                    ev.update({"section": "endpoints", "endpoint": "propose"})
                srv._log_agent_event(ev)
            day_file = srv.paths.events_day_file("2026-12-24", 1, base_dir=srv.EVENTS_DIR)
            shard2 = srv.paths.events_day_file("2026-12-24", 2, base_dir=srv.EVENTS_DIR)
            shard3 = srv.paths.events_day_file("2026-12-24", 3, base_dir=srv.EVENTS_DIR)
            self.assertTrue(day_file.exists(), "主分片应为 YYYY-MM-DD.jsonl")
            self.assertTrue(shard2.exists() and shard3.exists(), "超阈值应切分 -02/-03")
            self.assertFalse(day_file.with_suffix(".jsonl.1").exists(), "不再使用旧版 .1 轮转")
            self.assertLessEqual(day_file.stat().st_size, 250)
            self.assertLessEqual(shard2.stat().st_size, 250)
            self.assertFalse(srv.paths.events_day_file(
                "2026-12-24", 4, base_dir=srv.EVENTS_DIR).exists())
            # 旧版轮转日志继续读取且排在新归档之前；两文件都保留
            legacy1 = root / "_agent_events.jsonl.1"
            legacy2 = root / "_agent_events.jsonl"
            legacy1.write_text(json.dumps({
                "ts": "2026-12-23T00:00:00", "agent_id": "legacy1",
                "project": "p", "tool": "legacy1", "status": "ok"}) + "\n", encoding="utf-8")
            legacy2.write_text(json.dumps({
                "ts": "2026-12-23T00:00:01", "agent_id": "legacy2",
                "project": "p", "tool": "legacy2", "status": "ok"}) + "\n", encoding="utf-8")
            # 惰性清理：180 天前归档被删，179 天前与旧版日志保留
            today = datetime.now().astimezone().date()
            old_day = (today - timedelta(days=181)).isoformat()
            recent_day = (today - timedelta(days=179)).isoformat()
            old_file = srv.paths.events_day_file(old_day, 1, base_dir=srv.EVENTS_DIR)
            recent_file = srv.paths.events_day_file(recent_day, 1, base_dir=srv.EVENTS_DIR)
            old_file.write_text(json.dumps({
                "ts": old_day + "T00:00:00", "agent_id": "cleanup-old",
                "project": "p", "tool": "old", "status": "ok"}) + "\n", encoding="utf-8")
            recent_file.write_text(json.dumps({
                "ts": recent_day + "T00:00:00", "agent_id": "cleanup-recent",
                "project": "p", "tool": "recent", "status": "ok"}) + "\n",
                encoding="utf-8")
            events = list(srv._iter_events())
            self.assertFalse(old_file.exists(), "超过 180 天归档应被惰性清理")
            self.assertTrue(recent_file.exists(), "保留期内归档不应被删")
            self.assertTrue(legacy1.exists() and legacy2.exists(), "旧版日志不在清理范围")
            ordered = [e for e in events if e.get("agent_id") in ("legacy1", "legacy2", "x")]
            self.assertEqual([e["agent_id"] for e in ordered[:2]], ["legacy1", "legacy2"])
            x_events = [e for e in ordered if e["agent_id"] == "x"]
            self.assertEqual([e["tool"] for e in x_events], [f"t{i}" for i in range(6)])
            self.assertEqual((x_events[0].get("section"), x_events[0].get("endpoint")),
                             ("endpoints", "propose"), "可选 section/endpoint 应原样透传")
            # 并发追加 + 分片：多线程同时写同一日，不丢事件、行仍为合法 JSON
            errors = []

            def writer(n):
                try:
                    for i in range(10):
                        srv._log_agent_event({
                            "ts": "2026-12-25T00:00:00", "agent_id": "conc",
                            "project": "p", "tool": f"c{n}-{i}", "status": "ok"})
                except Exception as e:  # pragma: no cover - 失败时给出原因
                    errors.append(e)
            threads = [threading.Thread(target=writer, args=(n,)) for n in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errors, [])
            conc = [e for e in srv._iter_events() if e.get("agent_id") == "conc"]
            self.assertEqual(len(conc), 40)
            self.assertEqual({e["tool"] for e in conc},
                             {f"c{n}-{i}" for n in range(4) for i in range(10)})
            self.assertTrue(srv.paths.events_day_file(
                "2026-12-25", 2, base_dir=srv.EVENTS_DIR).exists(),
                "并发写入超阈值同样应切分")

    # ------------------------------------------------ ⑦ 提示词
    def test_50_prompts_versions(self):
        s, p = get(f"/api/prompts?role=demand_flow&project={TEST_PROJECT}")
        self.assertEqual((s, p["source"]), (200, "default"))
        self.assertIn("{{project}}", p["md"], "内置模板保留变量")
        # 渲染预览：变量全部替换
        s, kit = get(f"/api/agent-kit?role=demand_flow&project={TEST_PROJECT}")
        self.assertEqual(s, 200)
        self.assertNotIn("{{", kit["rendered_prompt"])
        self.assertIn(TEST_PROJECT, kit["rendered_prompt"])
        self.assertIn("mcpServers", kit["mcp_config"])
        # 保存 → 项目覆盖优先 → v2 → 重置回默认
        md1 = p["md"].replace("# Scenario Forge 开发智能体", "# ScenarioForge 开发智能体（单测 v1）")
        s, j = post("/api/prompts/save", {"role": "demand_flow", "project": TEST_PROJECT, "md": md1})
        self.assertEqual(j["version"], 1)
        s, p2 = get(f"/api/prompts?role=demand_flow&project={TEST_PROJECT}")
        self.assertEqual((p2["source"], p2["version"], p2["md"]), ("override", 1, md1))
        md2 = md1 + "\n## 8. 单测追加段"
        post("/api/prompts/save", {"role": "demand_flow", "project": TEST_PROJECT, "md": md2})
        s, p3 = get(f"/api/prompts?role=demand_flow&project={TEST_PROJECT}")
        self.assertEqual(p3["version"], 2)
        s, j = post("/api/prompts/reset", {"role": "demand_flow", "project": TEST_PROJECT})
        self.assertEqual(j["version"], 0)
        s, p4 = get(f"/api/prompts?role=demand_flow&project={TEST_PROJECT}")
        self.assertEqual(p4["source"], "default")
        # 未知变量：原样保留 + warning
        import prompts as PR
        rendered, warns = PR.render("{{project}} {{not_a_var}}",
                                    {"project": "x"})
        self.assertEqual(rendered, "x {{not_a_var}}")
        self.assertTrue(any("not_a_var" in w for w in warns))

    def test_51_kit_by_agent_for_custom(self):
        """接入包可按具体智能体生成：custom 用到真实 scopes，而不是空预设。"""
        r = make_agent("unittest-agt-custom", {TEST_PROJECT: [
            "read", "scenario_edit", "suite", "demand", "eval"]}, role="custom")
        aid = r["agent"]["agent_id"]
        # 按角色预设：custom 预设无能力组 → 0 工具（这是「必须按智能体」的原因）
        s, bare = get(f"/api/agent-kit?role=custom&project={TEST_PROJECT}")
        self.assertEqual((s, len(bare["tool_list"]), bare["agent"]), (200, 0, None))
        # 按智能体：工具/权限取自真实 scopes，提示词用它的生效角色
        s, kit = get(f"/api/agent-kit?agent_id={aid}&project={TEST_PROJECT}")
        self.assertEqual(s, 200)
        self.assertEqual((kit["role"], kit["agent"]["name"]), ("custom", "unittest-agt-custom"))
        self.assertGreater(len(kit["tool_list"]), 10, "应取到并集工具，而不是 0")
        self.assertIn("demand", kit["scope_summary"])
        self.assertIn("unittest-agt-custom", kit["rendered_prompt"])
        self.assertNotIn("{{", kit["rendered_prompt"])
        self.assertEqual(kit["warnings"], [])
        # 未知智能体 → 404
        s, j = get(f"/api/agent-kit?agent_id=agt-nope&project={TEST_PROJECT}")
        self.assertEqual((s, j["error"]["code"]), (404, "NOT_FOUND"))
        # 智能体令牌只能给自己生成
        s, j = req(BASE, "GET", f"/api/agent-kit?agent_id=agt-nope",
                   headers={"Authorization": "Bearer " + r["token"]})[:2]
        self.assertEqual((s, j["error"]["code"]), (403, "FORBIDDEN_SCOPE"))

    def test_52_report_coordinates_token_mapped(self):
        """报告坐标：令牌映射 strategy_version 不可由载荷伪造；bench 缺版本 VALIDATION。"""
        forge("--project", TEST_PROJECT, "approve", "--pr", "PR-0001", must=True)
        suite_out = json.loads(forge("--project", TEST_PROJECT, "build-suite",
                                     "--iteration-ref", "unit-sv", must=True))
        suite_id = suite_out["suite_id"]
        self.addCleanup(forge, "--project", TEST_PROJECT, "close-suite", "--suite", suite_id)
        derived = json.loads(forge("--project", TEST_PROJECT, "derive",
                                   "--suite", suite_id, must=True))
        dm = derived["demands"][0]
        for _ in range(2):
            forge("--project", TEST_PROJECT, "demand-status", "--demand", dm,
                  "--actor", "dev-agent", must=True)
        det = json.loads(forge("--project", TEST_PROJECT, "demand-detail",
                               "--demand", dm, must=True))
        evals = [{"scenario_id": s["scenario_id"],
                  "scores": {"D1": 5, "D2": 4, "D3": 4, "D4": 4, "D5": 4},
                  "total": 4.5, "failure_levels": [], "summary": "sv 坐标"}
                 for s in det["demand"]["scenarios"]]
        r = make_agent("unittest-agt-eval-sv", {TEST_PROJECT: ["read", "eval"]},
                       role="eval", strategy_version="pv-token-1")
        tok = r["token"]
        # 载荷试图伪造 actor / strategy_version 均被忽略
        s, rep = post("/api/report", {
            "project": TEST_PROJECT, "demand_id": dm,
            "actor": "spoofed-actor", "strategy_version": "spoofed-top",
            "bench_ref": "BENCH-001",
            "evidence": {"scenario_evals": evals,
                         "actor": "spoofed-evidence-actor",
                         "strategy_version": "spoofed-evidence"}},
            headers=bearer(tok))
        self.assertEqual(s, 200, rep)
        self.assertEqual((rep["bench_ref"], rep["strategy_version"]),
                         ("BENCH-001", "pv-token-1"))
        s, detail = get(f"/api/reports?project={TEST_PROJECT}&demand={dm}")
        self.assertEqual(s, 200, detail)
        rpt = detail["report"]
        self.assertEqual(rpt["bench_ref"], "BENCH-001")
        self.assertEqual(rpt["strategy_version"], "pv-token-1")
        self.assertEqual(rpt["actor"], "unittest-agt-eval-sv")
        self.assertIn("evaluated_at", rpt)
        self.assertNotIn("run_at", rpt)
        s, reps = get(f"/api/reports?project={TEST_PROJECT}&limit=500")
        row = next(x for x in reps["reports"] if x["demand_id"] == dm)
        self.assertEqual((row["bench_ref"], row["strategy_version"]),
                         ("BENCH-001", "pv-token-1"))
        s, dems = get(f"/api/demands?project={TEST_PROJECT}&limit=500")
        drow = next(x for x in dems["demands"] if x["demand_id"] == dm)
        self.assertEqual((drow["report"]["bench_ref"], drow["report"]["strategy_version"]),
                         ("BENCH-001", "pv-token-1"))
        # 令牌未登记 strategy_version：bench_ref 非空必须 VALIDATION，载荷自报无效
        r2 = make_agent("unittest-agt-eval-nosv", {TEST_PROJECT: ["read", "eval"]},
                        role="eval")
        s, bad = post("/api/report", {
            "project": TEST_PROJECT, "demand_id": dm, "actor": "spoofed-actor",
            "strategy_version": "spoofed-top", "bench_ref": "BENCH-001",
            "evidence": {"scenario_evals": evals,
                         "strategy_version": "spoofed-evidence"}},
            headers=bearer(r2["token"]))
        self.assertEqual((s, bad["error"]["code"]), (400, "VALIDATION"))
        s, detail2 = get(f"/api/reports?project={TEST_PROJECT}&demand={dm}")
        self.assertEqual(detail2["report"]["strategy_version"], "pv-token-1")

    def test_53_friction_admin_endpoint_permissions(self):
        """摩擦指标管理员端点：智能体 403，管理员/本机可调；/health 不含绕行巡检。"""
        r = make_agent("unittest-agt-friction", {TEST_PROJECT: ["read"]})
        tok = r["token"]
        s, j = get(f"/api/friction?project={TEST_PROJECT}", headers=bearer(tok))
        self.assertEqual((s, j["error"]["code"]), (403, "FORBIDDEN_SCOPE"))
        # sf_contract 调用事件记录可选 section/endpoint（供自省返工率聚合）
        s, _c1 = get("/api/contract?section=all", headers=bearer(tok))
        self.assertEqual(s, 200)
        s, _c2 = get("/api/contract?endpoint=propose", headers=bearer(tok))
        self.assertEqual(s, 200)
        cevs = [e for e in read_events()
                if e.get("project") == TEST_PROJECT and e.get("tool") == "sf_contract"]
        self.assertTrue(any(e.get("section") == "all" for e in cevs), cevs)
        self.assertTrue(any(e.get("endpoint") == "propose" for e in cevs), cevs)
        # 管理员通道（无 --token 的本机控制台/CLI）可调
        s, j = get(f"/api/friction?project={TEST_PROJECT}&days=30")
        self.assertEqual(s, 200, j)
        for k in ("error_rate", "call_density", "self_rework_rate", "offbook_rate",
                  "metrics", "counts"):
            self.assertIn(k, j)
        self.assertIsNone(j["offbook_check"])
        # 非法窗口参数走统一 VALIDATION
        s, j = get(f"/api/friction?project={TEST_PROJECT}&days=abc")
        self.assertEqual((s, j["error"]["code"]), (400, "VALIDATION"))
        # 显式 offbook=1 才执行绕行巡检并建立基线
        s, j = get(f"/api/friction?project={TEST_PROJECT}&offbook=1")
        self.assertEqual(s, 200, j)
        self.assertTrue(j["offbook_check"]["ran"])
        self.assertTrue(j["offbook_check"]["baseline"])
        # /health 免鉴权且不做绕行巡检（不暴露 friction/offbook 字段）
        s, h = get("/health")
        self.assertEqual(s, 200)
        self.assertNotIn("offbook", json.dumps(h, ensure_ascii=False))

    def test_54_canary_human_only_and_admin_endpoint(self):
        """3c：/api/canary 人专属（智能体 403 HUMAN_ONLY）且管理员通道返回金丝雀结果。"""
        tok = make_agent("unittest-agt-canary", {TEST_PROJECT: ["read"]})["token"]
        for method, path, body in [
            ("POST", "/api/canary", {"project": TEST_PROJECT}),
            ("GET", f"/api/canary?project={TEST_PROJECT}", None),
        ]:
            s, j = req(BASE, method, path, body=body, headers=bearer(tok))[:2]
            self.assertEqual((s, j["error"]["code"]), (403, "HUMAN_ONLY"),
                             f"{method} {path} 应为人专属硬拦")
        s, j = post("/api/canary", {"project": TEST_PROJECT})
        self.assertEqual(s, 200, j)
        self.assertTrue(j["ok"], j)
        self.assertEqual(set(j["known_gaps"]), set())
        self.assertEqual(j["summary"]["detectable"], 5)
        self.assertEqual(j["catch_rate"], 1.0)
        self.assertEqual(j["raw_coverage"], 1.0)
        self.assertTrue(j["gate"]["passed"])
        result = DATA_ROOT / TEST_PROJECT / "bench" / "CANARY-RESULT.json"
        self.assertTrue(result.exists(), "金丝雀结果应写 <项目>/bench/CANARY-RESULT.json")
        # 智能体不可见 sf_canary（HUMAN_ONLY 剔除）
        s, who = get("/api/whoami", headers=bearer(tok))
        self.assertNotIn("sf_canary", who["allowed_tools"])

    def test_55_bench_freeze_human_only_and_admin_endpoint(self):
        """4a：/api/bench-freeze 人专属（智能体 403 HUMAN_ONLY），管理员可冻结标尺卷。"""
        tok = make_agent("unittest-agt-bench", {TEST_PROJECT: ["read"]})["token"]
        s, j = post("/api/bench-freeze", {"project": TEST_PROJECT,
                                          "bench_id": "BENCH-070"}, headers=bearer(tok))
        self.assertEqual((s, j["error"]["code"]), (403, "HUMAN_ONLY"))
        s, j = post("/api/bench-freeze", {
            "project": TEST_PROJECT, "bench_id": "BENCH-071",
            "members": ["SC-701"], "rubric_ref": "rubric-v1",
            "pass_line": 4.0, "note": "HTTP 冻结", "frozen_by": "unittest-human"})
        self.assertEqual(s, 200, j)
        self.assertTrue(j["ok"])
        self.assertEqual(j["bench_id"], "BENCH-071")
        self.assertEqual(j["members"], ["SC-701"])
        self.assertTrue(j["members_hash"].startswith("sha256:"))
        manifest = DATA_ROOT / TEST_PROJECT / "bench" / "BENCH-071.json"
        snapshot = DATA_ROOT / "_benches" / f"BENCH-071-{TEST_PROJECT}"
        self.assertTrue(manifest.exists())
        self.assertTrue((snapshot / "grid.json").is_file())
        self.assertTrue((snapshot / "rubrics" / "rubric-v1.json").is_file())
        # 重复冻结同一卷号 → CONFLICT
        s, j2 = post("/api/bench-freeze", {
            "project": TEST_PROJECT, "bench_id": "BENCH-071",
            "members": ["SC-701"]})
        self.assertEqual((s, j2["error"]["code"]), (409, "CONFLICT"))
        # 智能体不可见 sf_bench_freeze
        s, who = get("/api/whoami", headers=bearer(tok))
        self.assertNotIn("sf_bench_freeze", who["allowed_tools"])

    def test_56_bench_run_score_human_only_and_admin_endpoint(self):
        """4b：/api/bench-run 与 /api/bench-score 人专属 403，管理员可用且不改活库台账。"""
        tok = make_agent("unittest-agt-benchrun", {TEST_PROJECT: ["read"]})["token"]
        for path, body in (
            ("/api/bench-run", {"project": TEST_PROJECT, "bench": "BENCH-071",
                                "run_id": "unit-run"}),
            ("/api/bench-score", {"project": TEST_PROJECT, "bench": "BENCH-071",
                                  "suite": "SUITE-x"}),
        ):
            s, j = post(path, body, headers=bearer(tok))
            self.assertEqual((s, j["error"]["code"]), (403, "HUMAN_ONLY"), path)
        s, before = get(f"/api/ledger?project={TEST_PROJECT}&limit=1")
        s, j = post("/api/bench-run", {
            "project": TEST_PROJECT, "bench": "BENCH-071",
            "run_id": "unit-run", "repeat": 1})
        self.assertEqual(s, 200, j)
        self.assertTrue(j["ok"])
        self.assertEqual(j["bench_ref"], "BENCH-071")
        self.assertEqual(j["snapshot_project"],
                         f"_benches/BENCH-071-{TEST_PROJECT}")
        self.assertTrue(j["suite_id"].startswith("SUITE-"))
        self.assertTrue((DATA_ROOT / TEST_PROJECT / "suites" /
                         f"{j['suite_id']}.json").is_file())
        s, after = get(f"/api/ledger?project={TEST_PROJECT}&limit=1")
        self.assertEqual(after["total"], before["total"], "bench-run 不写活库台账")
        s, bad = post("/api/bench-score", {
            "project": TEST_PROJECT, "bench": "BENCH-071",
            "suite": j["suite_id"], "repeat": 1})
        self.assertEqual(s, 404)
        self.assertEqual(bad["error"]["code"], "NOT_FOUND")
        s, who = get("/api/whoami", headers=bearer(tok))
        self.assertNotIn("sf_bench_run", who["allowed_tools"])
        self.assertNotIn("sf_bench_score", who["allowed_tools"])

    # ------------------------------------------------ ⑧ MCP 映射快照与代理
    def test_60_mcp_mapping_snapshot(self):
        mcp = load_mcp({"SF_SERVER_URL": BASE, "SF_AGENT_TOKEN": "unused",
                        "SF_LEGACY_CLI": "1"}, "mcp_snap")
        names = [t["name"] for t in mcp.TOOLS]
        self.assertEqual(len(names), 49, "工具总数 46+3")
        for t in C.AGENT_META_TOOLS:
            self.assertIn(t, names)
        # 43 个业务工具全部有 HTTP 映射
        business = {c[3] for c in C.CAPABILITIES}
        self.assertEqual(set(mcp.TOOL_HTTP), business, "TOOL_HTTP 应恰好覆盖全部业务工具")
        self.assertIn("sf_canary", names)
        self.assertEqual(mcp.tool_for("sf_canary")["annotate"], "human")
        self.assertEqual(mcp.TOOL_HTTP["sf_canary"][:2], ("POST", "/api/canary"))
        self.assertIn("sf_canary", C.HUMAN_ONLY_TOOLS)
        self.assertIn("sf_canary", C.TOOL_GROUPS["admin"])
        self.assertIn("sf_bench_freeze", names)
        self.assertEqual(mcp.tool_for("sf_bench_freeze")["annotate"], "human")
        self.assertEqual(mcp.TOOL_HTTP["sf_bench_freeze"][:2],
                         ("POST", "/api/bench-freeze"))
        self.assertIn("sf_bench_freeze", C.HUMAN_ONLY_TOOLS)
        self.assertIn("sf_bench_freeze", C.TOOL_GROUPS["admin"])
        for name, path in (("sf_bench_run", "/api/bench-run"),
                           ("sf_bench_score", "/api/bench-score")):
            self.assertIn(name, names)
            self.assertEqual(mcp.tool_for(name)["annotate"], "human")
            self.assertEqual(mcp.TOOL_HTTP[name][:2], ("POST", path))
            self.assertIn(name, C.HUMAN_ONLY_TOOLS)
            self.assertIn(name, C.TOOL_GROUPS["admin"])
        # 受审计判据集初始化：admin 组 + HUMAN_ONLY + annotate=human
        self.assertIn("sf_init_rubric", names)
        init_tool = mcp.tool_for("sf_init_rubric")
        self.assertEqual(init_tool["annotate"], "human")
        self.assertIn("version", init_tool["inputSchema"]["properties"])
        self.assertIn("version", init_tool["inputSchema"].get("required", []))
        self.assertEqual(mcp.TOOL_HTTP["sf_init_rubric"][:2],
                         ("POST", "/api/init-rubric"))
        self.assertIn("sf_init_rubric", C.HUMAN_ONLY_TOOLS)
        self.assertIn("sf_init_rubric", C.TOOL_GROUPS["admin"])
        self.assertNotIn("sf_init_rubric", C.TOOL_GROUPS["scenario_edit"])
        # 方法与路径和契约一致
        endpoint_of = {e["path"]: e["method"] for e in C.ENDPOINTS}
        for tool, (method, path, _b) in mcp.TOOL_HTTP.items():
            self.assertIn(path, endpoint_of, f"{tool} 映射的路径未在契约中")
            self.assertEqual(method.upper(), endpoint_of[path], f"{tool} 方法与契约不一致")
        # 参数名映射快照（MCP 名 → HTTP query/body 名的关键差异）
        _, _, bsf = mcp.TOOL_HTTP["sf_scenario_detail"]
        q, _ = bsf({"scenario_id": "SC-701"})
        self.assertEqual(q["scenario"], "SC-701")
        _, _, bsuite = mcp.TOOL_HTTP["sf_suite_detail"]
        q, _ = bsuite({"suite_id": "SUITE-x"})
        self.assertEqual(q["suite"], "SUITE-x")
        _, _, bprop = mcp.TOOL_HTTP["sf_propose"]
        _, body = bprop({"project": TEST_PROJECT,
                         "payload": {"op": "deprecate", "scenario_id": "SC-701"},
                         "client_ref": "c1"})
        self.assertEqual(body["op"], "deprecate")
        self.assertEqual(body["project"], TEST_PROJECT)
        self.assertEqual(body["client_ref"], "c1")

    def test_61_mcp_http_proxy_403_passthrough(self):
        tok = make_agent("unittest-agt-07", {TEST_PROJECT: ["read"]})["token"]
        mcp = load_mcp({"SF_SERVER_URL": BASE, "SF_AGENT_TOKEN": tok,
                        "SF_PROJECT": TEST_PROJECT, "SF_RUN_ID": "run-unit-agt-1"},
                       "mcp_live")
        resp = mcp.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"name": "sf_approve",
                                              "arguments": {"pr_id": "PR-0001"}}})
        sc = resp["result"]["structuredContent"]
        self.assertTrue(resp["result"]["isError"], "403 应转 isError=true")
        self.assertIn(sc["error"]["code"], ("HUMAN_ONLY", "FORBIDDEN_SCOPE"))
        resp2 = mcp.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                    "params": {"name": "sf_whoami", "arguments": {}}})
        sc2 = resp2["result"]["structuredContent"]
        self.assertTrue(sc2["ok"])
        self.assertEqual(sc2["result"]["kind"], "agent")
        # 心跳：run 登记可用 run_id
        resp3 = mcp.handle_request({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                    "params": {"name": "sf_heartbeat",
                                               "arguments": {"status": "completed", "note": "单测"}}})
        self.assertTrue(resp3["result"]["structuredContent"]["ok"])
        self.assertEqual(resp3["result"]["structuredContent"]["result"]["run_id"], "run-unit-agt-1")

    def test_62_mcp_legacy_cli_mode(self):
        mcp = load_mcp({"SF_LEGACY_CLI": "1"}, "mcp_legacy")
        self.assertFalse(mcp.USE_HTTP)
        resp = mcp.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"name": "sf_projects", "arguments": {}}})
        sc = resp["result"]["structuredContent"]
        self.assertTrue(sc["ok"], f"legacy 模式应走本机 CLI：{sc}")
        # prompts/list 与 prompts/get
        pl = mcp.handle_request({"jsonrpc": "2.0", "id": 2, "method": "prompts/list"})
        self.assertEqual(len(pl["result"]["prompts"]), 4)  # 角色合并后 4 套提示词
        pg = mcp.handle_request({"jsonrpc": "2.0", "id": 3, "method": "prompts/get",
                                 "params": {"name": "role:eval"}})
        text = pg["result"]["messages"][0]["content"]["text"]
        self.assertIn("评估智能体", text)


class TestTokenMode(unittest.TestCase):
    """--token 服务：配对会话全链路（§9.2 第 5 组）。"""

    @classmethod
    def setUpClass(cls):
        cls.proc = subprocess.Popen(
            [sys.executable, str(SCRIPTS / "server.py"), "--port", str(TOKEN_PORT),
             "--no-open", "--token", ADMIN_TOKEN],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(40):
            try:
                req(TOKEN_BASE, "GET", "/health")
                break
            except Exception:
                time.sleep(0.2)

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            # 某些环境会吞掉 SIGTERM（如受限沙箱），兜底强杀，避免占端口污染下一轮
            cls.proc.kill()
            cls.proc.wait(timeout=5)

    def test_00_friction_requires_admin_credential(self):
        """/api/friction 在 --token 模式下：无凭据 401，管理员 200，智能体 403。"""
        s, j, _ = req(TOKEN_BASE, "GET", "/api/friction?project=default")
        self.assertEqual((s, j["error"]["code"]), (401, "UNAUTHORIZED"))
        s, j, _ = req(TOKEN_BASE, "GET", "/api/friction?project=default",
                      headers={"X-SF-Token": ADMIN_TOKEN})
        self.assertEqual(s, 200, j)
        self.assertIn("metrics", j)
        cr = req(TOKEN_BASE, "POST", "/api/agents/create", {
            "name": "unittest-agt-tk-friction", "role": "custom",
            "scopes": {"default": ["read"]}},
            headers={"X-SF-Token": ADMIN_TOKEN})
        self.assertEqual(cr[0], 200, cr[1])
        aid, tok = cr[1]["agent"]["agent_id"], cr[1]["token"]
        try:
            s, j, _ = req(TOKEN_BASE, "GET", "/api/friction?project=default",
                          headers=bearer(tok))
            self.assertEqual((s, j["error"]["code"]), (403, "FORBIDDEN_SCOPE"))
        finally:
            req(TOKEN_BASE, "POST", "/api/agents/delete", {"agent_id": aid},
                headers={"X-SF-Token": ADMIN_TOKEN})

    def test_00b_canary_requires_human_credential(self):
        """金丝雀巡检在 --token 模式下：无凭据 401，管理员 200，智能体 403 HUMAN_ONLY。"""
        s, j, _ = req(TOKEN_BASE, "POST", "/api/canary", {"project": "default"})
        self.assertEqual((s, j["error"]["code"]), (401, "UNAUTHORIZED"))
        s, j, _ = req(TOKEN_BASE, "POST", "/api/canary", {"project": "default"},
                      headers={"X-SF-Token": ADMIN_TOKEN})
        self.assertEqual(s, 200, j)
        self.assertIn("known_gaps", j)
        cr = req(TOKEN_BASE, "POST", "/api/agents/create", {
            "name": "unittest-agt-tk-canary", "role": "custom",
            "scopes": {"default": ["read"]}},
            headers={"X-SF-Token": ADMIN_TOKEN})
        self.assertEqual(cr[0], 200, cr[1])
        aid, tok = cr[1]["agent"]["agent_id"], cr[1]["token"]
        try:
            s, j, _ = req(TOKEN_BASE, "POST", "/api/canary", {"project": "default"},
                          headers=bearer(tok))
            self.assertEqual((s, j["error"]["code"]), (403, "HUMAN_ONLY"))
        finally:
            req(TOKEN_BASE, "POST", "/api/agents/delete", {"agent_id": aid},
                headers={"X-SF-Token": ADMIN_TOKEN})

    def test_00c_bench_freeze_requires_human_credential(self):
        """标尺卷冻结在 --token 模式下：无凭据 401，智能体 403 HUMAN_ONLY。"""
        s, j, _ = req(TOKEN_BASE, "POST", "/api/bench-freeze",
                      {"project": "default", "bench_id": "BENCH-080"})
        self.assertEqual((s, j["error"]["code"]), (401, "UNAUTHORIZED"))
        cr = req(TOKEN_BASE, "POST", "/api/agents/create", {
            "name": "unittest-agt-tk-bench", "role": "custom",
            "scopes": {"default": ["read"]}},
            headers={"X-SF-Token": ADMIN_TOKEN})
        self.assertEqual(cr[0], 200, cr[1])
        aid, tok = cr[1]["agent"]["agent_id"], cr[1]["token"]
        try:
            s, j, _ = req(TOKEN_BASE, "POST", "/api/bench-freeze",
                          {"project": "default", "bench_id": "BENCH-080"},
                          headers=bearer(tok))
            self.assertEqual((s, j["error"]["code"]), (403, "HUMAN_ONLY"))
        finally:
            req(TOKEN_BASE, "POST", "/api/agents/delete", {"agent_id": aid},
                headers={"X-SF-Token": ADMIN_TOKEN})

    def test_00d_bench_run_score_requires_human_credential(self):
        """4b：bench-run / bench-score 在 --token 模式下无凭据 401、智能体 403 HUMAN_ONLY。"""
        for path, body in (
            ("/api/bench-run", {"project": "default", "bench": "BENCH-080",
                                "run_id": "x"}),
            ("/api/bench-score", {"project": "default", "bench": "BENCH-080",
                                  "suite": "SUITE-x"}),
        ):
            s, j, _ = req(TOKEN_BASE, "POST", path, body)
            self.assertEqual((s, j["error"]["code"]), (401, "UNAUTHORIZED"), path)
        cr = req(TOKEN_BASE, "POST", "/api/agents/create", {
            "name": "unittest-agt-tk-benchrun", "role": "custom",
            "scopes": {"default": ["read"]}},
            headers={"X-SF-Token": ADMIN_TOKEN})
        self.assertEqual(cr[0], 200, cr[1])
        aid, tok = cr[1]["agent"]["agent_id"], cr[1]["token"]
        try:
            for path, body in (
                ("/api/bench-run", {"project": "default", "bench": "BENCH-080",
                                    "run_id": "x"}),
                ("/api/bench-score", {"project": "default", "bench": "BENCH-080",
                                      "suite": "SUITE-x"}),
            ):
                s, j, _ = req(TOKEN_BASE, "POST", path, body, headers=bearer(tok))
                self.assertEqual((s, j["error"]["code"]), (403, "HUMAN_ONLY"), path)
        finally:
            req(TOKEN_BASE, "POST", "/api/agents/delete", {"agent_id": aid},
                headers={"X-SF-Token": ADMIN_TOKEN})

    def test_00e_init_rubric_requires_human_credential(self):
        """受审计 init-rubric：无凭据 401、智能体 403 HUMAN_ONLY（即使手改注入 admin 组）。"""
        s, j, _ = req(TOKEN_BASE, "POST", "/api/init-rubric",
                      {"project": "default", "version": "rubric-v2",
                       "from": "rubric-v1"})
        self.assertEqual((s, j["error"]["code"]), (401, "UNAUTHORIZED"))
        cr = req(TOKEN_BASE, "POST", "/api/agents/create", {
            "name": "unittest-agt-tk-rubric", "role": "custom",
            "scopes": {"default": ["read", "scenario_edit"]}},
            headers={"X-SF-Token": ADMIN_TOKEN})
        self.assertEqual(cr[0], 200, cr[1])
        aid, tok = cr[1]["agent"]["agent_id"], cr[1]["token"]
        try:
            s, j, _ = req(TOKEN_BASE, "POST", "/api/init-rubric",
                          {"project": "default", "version": "rubric-v2",
                           "from": "rubric-v1"}, headers=bearer(tok))
            self.assertEqual((s, j["error"]["code"]), (403, "HUMAN_ONLY"))
            s, j, _ = req(TOKEN_BASE, "GET", "/api/whoami", headers=bearer(tok))
            self.assertNotIn("sf_init_rubric", j["allowed_tools"])
        finally:
            req(TOKEN_BASE, "POST", "/api/agents/delete", {"agent_id": aid},
                headers={"X-SF-Token": ADMIN_TOKEN})

    def test_token_mode_flow(self):
        # 无凭据 → 401；免鉴权路径可用
        s, j, _ = req(TOKEN_BASE, "GET", "/api/stats")
        self.assertEqual((s, j["error"]["code"]), (401, "UNAUTHORIZED"))
        s, _, h = req(TOKEN_BASE, "GET", "/openapi.json")
        self.assertEqual(s, 200)
        # 错误令牌配对 → 401
        s, j, _ = req(TOKEN_BASE, "POST", "/api/session/pair", {"token": "wrong"})
        self.assertEqual(s, 401)
        # 正确配对 → Cookie 下发，后续全部 /api 可用
        cj = http.cookiejar.CookieJar()
        s, j, h = req(TOKEN_BASE, "POST", "/api/session/pair",
                      {"token": ADMIN_TOKEN}, cookiejar=cj)
        self.assertEqual(s, 200)
        self.assertTrue(any(c.name == "sf_session" for c in cj))
        setcookie = h.get("Set-Cookie", "")
        self.assertIn("HttpOnly", setcookie)
        self.assertIn("SameSite=Strict", setcookie)
        s, j, _ = req(TOKEN_BASE, "GET", "/api/stats", cookiejar=cj)
        self.assertEqual(s, 200)
        s, j, _ = req(TOKEN_BASE, "GET", "/api/whoami", cookiejar=cj)
        self.assertEqual(j["kind"], "admin")
        # X-SF-Token 管理员头等效
        s, j, _ = req(TOKEN_BASE, "GET", "/api/stats",
                      headers={"X-SF-Token": ADMIN_TOKEN})
        self.assertEqual(s, 200)
        # 智能体令牌在 --token 模式下仍按 scope 工作
        cr = req(TOKEN_BASE, "POST", "/api/agents/create",
                 {"name": "unittest-agt-tk", "role": "custom",
                  "scopes": {TEST_PROJECT: ["read"]}},
                 headers={"X-SF-Token": ADMIN_TOKEN})
        self.assertEqual(cr[0], 200)
        tok = cr[1]["token"]
        s, j, _ = req(TOKEN_BASE, "GET", "/api/whoami", headers=bearer(tok))
        self.assertEqual(j.get("kind"), "agent")
        s, j, _ = req(TOKEN_BASE, "GET", "/api/scenarios?project=default", headers=bearer(tok))
        self.assertEqual((s, j["error"]["code"]), (403, "FORBIDDEN_SCOPE"))
        # 登出后 Cookie 失效
        s, j, _ = req(TOKEN_BASE, "POST", "/api/session/logout", cookiejar=cj)
        self.assertEqual(s, 200)
        s, j, _ = req(TOKEN_BASE, "GET", "/api/stats", cookiejar=cj)
        self.assertEqual(s, 401)
        # 清理：测试智能体
        aid = [a for a in req(TOKEN_BASE, "GET", "/api/agents",
                              headers={"X-SF-Token": ADMIN_TOKEN})[1]["agents"]
               if a["name"] == "unittest-agt-tk"][0]["agent_id"]
        req(TOKEN_BASE, "POST", "/api/agents/delete", {"agent_id": aid},
            headers={"X-SF-Token": ADMIN_TOKEN})


if __name__ == "__main__":
    unittest.main(verbosity=2)
