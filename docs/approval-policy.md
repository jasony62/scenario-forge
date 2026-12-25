# 审批策略操作手册（项目级「受控自动生效」）

面向项目维护人。回答四个问题：**什么时候该开、开了会发生什么、怎么观察、怎么关**。
接口细节见 README「审批策略（项目级授权）」，本文只讲怎么用。

---

## 1. 它解决什么问题

所有提案默认都要人批。当场景提案的量超过人的审核速度时，待审队列会积压，智能体提交完就卡住。
审批策略允许人对**单个项目**授权：在硬条件与配额内，「新建场景」这类可撤回、影响面局部的提案
自动入活库，把人的注意力留给真正需要判断的东西。

三条不可逾越的边界（写策略时就会被拒收，不是运行时才拦）：

- `delete_scenario` / `merge` / `deprecate` / `status_change` **永不自动**——不可逆或会丢信息；
- v1 只放开 `new_scenario` 一个 op，其它 op 想自动会返回 `暂不支持自动生效的 op`；
- 自动生效**不等于免校验**：七字段、画像锚点、任务轴、判据、编号唯一性照旧全量校验，
  自动只是一个「谁来拍板」的判定。

## 2. 该不该开

适合开的信号（至少满足两条）：

- 待审积压持续存在，人每天花在「明显合格」提案上的时间超过判断「边界案例」的时间；
- 提案来源稳定（画像、任务轴、判据都已初始化并在库），新提案的锚点基本不会错；
- 团队能接受「先入库、后评估发现问题再淘汰」的节奏。

不适合开的情况：

- 库刚建、画像/任务轴/判据还在改——这时大量提案会被 `persona_unknown` / `rubric_unresolved`
  延期，开了也几乎不生效，只会增加困惑；
- 提案质量本身不稳定，需要人逐条看措辞——先把提示词和场景卡模板修好；
- 需要「自动删除/合并」——这不是本策略的能力，也永远不会是。

## 3. 开了会发生什么

一条 `new_scenario` 提案进来后：

1. 走与人工提交完全相同的七字段校验，不合格照旧 `VALIDATION`；
2. 校验通过后进入策略判定：模式、op 是否启用、锚点、任务轴、判据、编号、相似度、两项配额，
   逐条判定；
3. 全部满足 → 直接入活库，提案 `approval=auto:policy-vN`（N 是当时的策略版本），
   台账记 `created`，`approved_by` 标为自动来源；控制台待审页能看到「策略自动 · vN」徽标；
4. 任一不满足 → 保持 `pending` 等人，响应与提案上带 `deferred_reason`，说明卡在哪一条。

关闭（kill switch）立即生效，不用重启服务：后续提案立刻回到人审，**已经自动入库的场景不受影响**。

## 4. 怎么开

### 控制台（推荐）

总览页 →「🔐 审批策略（项目级授权）」→「开启受控自动（new_scenario）」→ 确认弹窗里复核三条硬条件
→「授权开启」。卡片会变成「受控自动 · 策略 vN」，并显示当日额度用量。

### CLI

```bash
# 读当前策略与用量
python3 scripts/forge.py --project default approval-policy

# 授权（只有 new_scenario；额度与阈值写死在策略里）
python3 scripts/forge.py --project default set-approval-policy --by 我 --json '{
  "mode": "assisted",
  "ops": {"new_scenario": {"enabled": true,
                           "max_per_day": 3,
                           "max_unreviewed": 6,
                           "similarity_threshold": 0.6}},
  "note": "观察期：只放开新建场景"
}'
```

### 字段与取值

| 字段 | 默认 | 允许范围 | 含义 |
|---|---|---|---|
| `mode` | `human` | `human` / `assisted` | 总开关；`human` 时所有提案等人 |
| `ops.new_scenario.enabled` | `true` | 布尔 | 单独关闭该 op 而保留 assisted 模式 |
| `max_per_day` | 3 | 0–20 | 每自然日自动生效上限 |
| `max_unreviewed` | 6 | 0–50 | 已自动入库但尚无评估报告的场景上限 |
| `similarity_threshold` | 0.6 | 0.3–0.95 | 与库内非淘汰场景的任务相似度达到该值即延期 |
| `note` | `""` | 字符串 | 授权说明，写进台账快照 |

建议起步值：`max_per_day=3`、`max_unreviewed=6`、`similarity_threshold=0.6`。跑一周后再调，
不要一次放开到上限。

## 5. 怎么观察

三个指标够用，都在 `/api/stats` 的 `approval_policy` 和控制台总览卡上：

| 指标 | 看什么 | 警戒线（建议） |
|---|---|---|
| `auto_share` | 自动入库占全部新建场景的比例 | 长期 > 50% 说明人已退出判断，考虑收紧配额 |
| `auto_failed_first_eval` | 自动入库场景在首轮评估被打 F1/F2 的张数 | ≥ 2 张/周，先降 `max_per_day` 或提高相似度阈值 |
| `auto_unreviewed` | 自动入库但还没评估的张数 | 接近 `max_unreviewed` 说明评估跟不上，暂停自动 |

日常检查节奏：每天看一次用量（是否触顶）、每周看一次首轮失败数。触顶延期（`quota_daily`）
不是故障，是策略在按预期限流。

## 6. 怎么关、怎么回滚

- **立即关**：控制台审批策略卡「关闭自动生效（回到人审）」，或
  `set-approval-policy --json '{"mode":"human"}'`。立即生效，无需重启。
- **只关某个 op**：`{"mode":"assisted","ops":{"new_scenario":{"enabled":false}}}`。
- **已入库的怎么办**：策略不负责回滚数据。对自动入库后评估表现差的场景，走正常流程——
  `deprecate` 提案 + 人批（这类 op 本来就只能人批）。
- **查是谁、什么时候改的**：台账 `policy_changed` 事件带 `before`/`after` 全量快照；
  策略文件本身也带 `version`、`updated_at`、`updated_by`。

## 7. 提案被延期的原因对照

`deferred_reason` 是可读字符串，直接告诉智能体该怎么改；不要原样重试。

| `deferred_reason` | 含义 | 处理 |
|---|---|---|
| `policy_mode:human` | 项目还在人审 | 正常等人批，或授权 assisted |
| `policy_op_not_enabled:<op>` | 该 op 未在策略里启用 | 需要就加进 `ops`，否则等人 |
| `policy_op_disabled:<op>` | 该 op 被单独关闭 | 同上 |
| `persona_unknown:<id>` | 画像锚点不在库 | 先建画像，或修正锚点 |
| `task_axis_unknown:<id>` | 任务轴不在网格 | 先设任务轴 |
| `rubric_unresolved:<ref>` | 判据引用解析不到 | 检查 `acceptance_ref` 与判据集版本 |
| `id_conflict:<id>` | 编号已存在 | 换新编号，别复用 |
| `id_retired:<id>` | 编号已在台账退役 | 换新编号 |
| `similar_to:<id>(<score>)` | 与库内某题高度相似 | 改写任务使其有区分度，或人工判断后批准 |
| `quota_daily:<used>/<max>` | 今日自动额度用尽 | 等人批，或次日再提；不要重试 |
| `quota_unreviewed:<used>/<max>` | 未评估自动卡触顶 | 先推进评估，再恢复自动 |

## 8. 审计与安全边界

- 读策略：智能体可读（`sf_approval_policy` / `GET /api/approval-policy`），便于自我判断要不要等；
- 写策略：**人专属**，`sf_set_approval_policy` 对任何令牌返回 `403 HUMAN_ONLY`；
- 每次变更升版本（`version` +1）并写台账，附带变更前后快照与授权人；
- 策略文件损坏或无法解析时按 `human` 处理并标 `broken`，不会静默放开自动；
- 本系统是协作约束，不是多租户强隔离。对不可信方部署须同时开 `--token`、MCP 只走 HTTP 网关、
  数据目录收权——审批策略不能替代这些。

## 9. 速查

```bash
# 读
python3 scripts/forge.py --project default approval-policy
# 开
python3 scripts/forge.py --project default set-approval-policy --by 我 \
  --json '{"mode":"assisted","ops":{"new_scenario":{"enabled":true}}}'
# 关
python3 scripts/forge.py --project default set-approval-policy --json '{"mode":"human"}'
```

HTTP：`GET /api/approval-policy`、`POST /api/set-approval-policy`（人专属）。
MCP：`sf_approval_policy`（读）、`sf_set_approval_policy`（人专属）。
