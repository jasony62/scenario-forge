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
PROMPTS_FILE = DATA_ROOT / "_agent_prompts.json"
RUNS_FILE = DATA_ROOT / "_runs.json"

EVENT_FIELDS = {"ts", "request_id", "agent_id", "agent_name", "role", "project", "tool",
                "group", "target", "status", "error_code", "http_status",
                "duration_ms", "run_id", "via", "client"}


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
    if EVENTS_FILE.exists():
        lines = [l for l in EVENTS_FILE.read_text(encoding="utf-8").splitlines()
                 if l.strip() and json.loads(l).get("project") != TEST_PROJECT]
        EVENTS_FILE.write_text("".join(l + "\n" for l in lines), encoding="utf-8")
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
        forge("--project", TEST_PROJECT, "init-rubric")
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
        events = [json.loads(l) for l in
                  EVENTS_FILE.read_text(encoding="utf-8").splitlines() if l.strip()]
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
        # 不记请求正文
        raw = EVENTS_FILE.read_text(encoding="utf-8")
        self.assertNotIn("new_status", raw.split("unittest-agt")[-1][:2000] if "unittest-agt" in raw else "")

    def test_41_event_rotation_in_process(self):
        """轮转：超阈值转 .1（进程内直接调 _log_agent_event，注入临时文件）。"""
        spec = importlib.util.spec_from_file_location("srv_rot", SCRIPTS / "server.py")
        srv = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(srv)
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "ev.jsonl"
            srv.EVENTS_FILE = f
            srv.EVENTS_ROTATE_BYTES = 64
            for i in range(6):
                srv._log_agent_event({"ts": f"2026-12-24T00:00:0{i}", "agent_id": "x",
                                      "project": "p", "tool": "t", "status": "ok"})
            self.assertTrue(f.with_suffix(".jsonl.1").exists(), "超阈值应轮转")
            self.assertLess(f.stat().st_size, 320)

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

    # ------------------------------------------------ ⑧ MCP 映射快照与代理
    def test_60_mcp_mapping_snapshot(self):
        mcp = load_mcp({"SF_SERVER_URL": BASE, "SF_AGENT_TOKEN": "unused",
                        "SF_LEGACY_CLI": "1"}, "mcp_snap")
        names = [t["name"] for t in mcp.TOOLS]
        self.assertEqual(len(names), 40, "工具总数 37+3")
        for t in C.AGENT_META_TOOLS:
            self.assertIn(t, names)
        # 37 个业务工具全部有 HTTP 映射
        business = {c[3] for c in C.CAPABILITIES}
        self.assertEqual(set(mcp.TOOL_HTTP), business, "TOOL_HTTP 应恰好覆盖全部业务工具")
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
