# 抓住率与探针手册（考卷有效性验证）

面向场景维护人与外置执行者。回答四个问题：**为什么要探针、谁来注入、清单怎么写、结果怎么用**。
接口字段见 `docs/api-schema.json` 的 `bench-catch` 端点，本文只讲怎么用。

---

## 1. 为什么需要探针

标尺卷能跑出分数，不等于它**能抓住错误**。一份全部给高分的报告，可能只是评估者没有认真判。
抓住率是唯一直接检验"考卷有没有牙"的指标：把已知缺陷造进一个版本，看对应场景卡是否判它失败。

所以有三条口径：

- **未注入 ≠ 100% 抓住**。没有探针清单时 `bench-catch` 返回 `status=not_applicable`、
  `catch_rate=null`，并被 `bench-trend` 记为 `catch_unmeasured` 阻断型事件；
- **抓住率必须 1.0**，且阴性探针（`expect=clean`）不得误报，才算 `ok=true`；
- **未通过或未测一律阻断转守护**。`converge` 提案即使被批准为 `guarded`，
  `gate_alignment` 也会显示 `aligned=false`，提醒这版考卷还没被验证过。

## 2. 谁来注入：外置执行者，不是本系统

本系统有意不含执行者（不内置模型推理环）。注入由外置执行者在**独立工作区**完成：

1. 从当前版本复制一份可运行副本（或独立容器/分支），在其中制造一个已知缺陷；
2. 用该副本跑一次评测（`report` → `bench-score`），拿到报告；
3. 回到主项目执行 `bench-catch` 判定，主项目的活库与快照都不被改动。

隔离靠外置执行者保证：**不同注入版本用不同令牌、不同 `run_id` 前缀、不同场景集编号**，
系统只按 `(bench_ref, strategy_version, agent_id, suite_id, repeat)` 记账。系统不提供沙箱，
也不判断你注入得对不对——它只判"该卡有没有判失败"。

## 3. 清单怎么写

落盘位置：`projects/<项目>/bench/<卷号>.probes.json`

```json
{
  "bench_ref": "BENCH-006",
  "note": "v6 注入 3 个缺陷 + 2 个阴性对照",
  "probes": [
    {"probe_id": "P-001", "scenario_id": "SC-005", "defect": "D2 阈值被改宽（应被巡检卡抓住）",
     "expect": "caught"},
    {"probe_id": "P-002", "scenario_id": "SC-019", "defect": "403 文案改成 200 假成功",
     "expect": "caught"},
    {"probe_id": "P-003", "scenario_id": "SC-022", "defect": "正常版本（阴性对照，不得误判）",
     "expect": "clean"}
  ]
}
```

字段规则：

- `probe_id` 必填且唯一，用于回报判定明细；
- `scenario_id` 必须在该场景集里，否则该条记 `missing_observation`（阳性探针按未抓住计）；
- `expect=caught`（默认）：注入缺陷必须被这张卡判失败；
- `expect=clean`：该卡不得判失败，用来发现"整卷乱判失败"的假阳性；
- `defect` 写清注入的是什么，便于人复核判定是否合理。

判定口径取并集（任一命中即算抓住）：`failure_levels` 命中判据的 `forbidden_levels`（默认 F1/F2）、
`observed.result.status` 为 `fail`/`blocked`、或 `total < pass_line`。

## 4. 怎么跑、怎么看

```bash
# 判一次（读该场景集的报告，追加 BENCH-xxx.catch.jsonl）
python3 scripts/forge.py --project <项目> bench-catch --bench BENCH-006 --suite SUITE-xxxx

# 看历史与是否阻断转守护
python3 scripts/forge.py --project <项目> bench-trend --bench BENCH-006
```

`bench-catch` 返回 `{status,total,caught,catch_rate,control_violations,gate,probes[]}`：

| 字段 | 含义 |
|---|---|
| `status` | `judged` 已判定 / `not_applicable` 无清单（未注入） |
| `total` | 阳性探针数（`expect=caught`） |
| `caught` | 被抓住的阳性探针数 |
| `catch_rate` | `caught / total`；`total=0` 时为 `null` |
| `control_violations` | 阴性对照被误判失败的数量（必须 0） |
| `gate` | `pass` / `blocking` |

`bench-trend` 的 `catch` 段给出最近一次的 `catch_rate`/`ok`/`run_at` 与记录条数，
并新增两类唤醒事件：

- `catch_miss`：抓住率未达标或阴性对照误报（阻断型）；
- `catch_unmeasured`：从未做过判定（阻断型，防止"没测过"被当成"通过"）。

## 5. 常见错误

- **把 not_applicable 当通过**：`catch_rate=null` 不是 100%，`ok` 也不是 true；
- **探针指向不存在的卡**：记 `missing_observation`，阳性探针不计数但拉低 `caught`，别指望它蒙过关；
- **只造阳性探针**：没有阴性对照就发现不了"所有卡都判失败"的假阳性，`total>0` 但 `ok` 仍可能为真——
  请至少留一条 `clean`；
- **改判据后没重跑探针**：探针绑定的是场景卡，判据升版会改变判定结果，升版后应重跑一次。
