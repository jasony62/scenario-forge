// 总览面板：指标卡、健康度、初始化向导
import { $, esc } from '../core/dom.js';
import { api, apiPost } from '../core/api.js';
import { toast } from '../core/toast.js';
import { modal } from '../core/modal.js';
import { registerAction } from '../core/actions.js';
import { fetchAllPaged } from '../core/pagination.js';
import { STATUS_CN, relTime } from '../core/labels.js';

export async function loadOverview() {
  // 先清空置灰再渲染，避免切项目时旧值残留
  $('#kpis').innerHTML = '<div class="kpi"><div class="num">…</div><div class="lab">加载中</div></div>'.repeat(4);
  $('#overview-detail').innerHTML = '';
  $('#setup-wizard').innerHTML = '';
  const s = await api('/api/stats');
  const noAxis = !s.coverage || s.coverage === '0/0';
  $('#kpis').innerHTML = `
    <button class="kpi" style="cursor:pointer" data-action="nav:go" data-panel="grid"><div class="num">${noAxis ? '—' : esc(s.coverage_pct) + '%'}</div><div class="lab">${noAxis ? '未设坐标轴 → 去网格页' : '覆盖率 ' + esc(s.coverage) + ' →'}</div></button>
    <button class="kpi" style="cursor:pointer" data-action="nav:go" data-panel="scenarios" data-status="active"><div class="num">${esc(s.status_distribution.active ?? 0)}</div><div class="lab">活跃场景 →</div></button>
    <button class="kpi" style="cursor:pointer" data-action="nav:go" data-panel="pending"><div class="num">${esc(s.pending)}</div><div class="lab">待审变更 →</div></button>
    <button class="kpi" style="cursor:pointer" data-action="nav:go" data-panel="suites"><div class="num">${esc(s.suites.length)}</div><div class="lab">场景集 →</div></button>`;
  const dist = Object.entries(s.status_distribution).map(([k, v]) => `${STATUS_CN[k] || k}=${v}`).join('，') || '（库为空）';
  const h = s.health || {};
  const judgeRow = h.judging_decidable_pct == null
    ? `<div class="row"><b>判据可判定率</b>— ${h.rubric_available ? '（库为空）' : '（未初始化——去网格页「③ 初始化判据集」）'}</div>`
    : `<div class="row"><b>判据可判定率</b>${esc(h.judging_decidable_pct)}% ｜ rubric 在库：${h.rubric_available ? '✓' : '✗'}</div>`;
  const healthRow = Object.keys(h).length ? `
    <div class="row"><b>驳回率</b>${esc(h.reject_rate ?? '-')} ${h.reject_rate_warn ? '⚠️ 超 30%' : '✓'}</div>
    <div class="row"><b>待审最久</b>${h.oldest_pending_hours != null ? esc(h.oldest_pending_hours) + ' 小时' : '无'} ${h.pending_stale_warn ? '⚠️ 超 72 小时' : '✓'}</div>
    ${judgeRow}` : '';
  const fr = s.last_report;
  const frRow = !fr
    ? '<div class="row"><b>最近一轮评估</b>暂无评估报告</div>'
    : `<div class="row"><b>最近一轮评估</b>${fr.failed_f12 ? `⚠ ${fr.failed_f12}/${fr.evaluated} 场景 F1/F2（${esc(fr.failed_scenarios.join('、'))}）` : `✓ ${fr.failed_f12}/${fr.evaluated} 场景 F1/F2，无打回`}</div>`;
  $('#overview-detail').innerHTML = `<div class="detail"><h3>库况（项目 ${esc(s.project)}）</h3>
    <div class="row"><b>状态分布</b>${esc(dist)}</div>
    <div class="row"><b>台账事件</b>${esc(s.ledger_events)} 条</div>
    ${frRow}${healthRow}</div>`;
  // 智能体接入状态卡（§7.1）：未接入时三按钮引导卡，已接入时状态卡（点击进运行监控）
  try {
    const [agents, ev] = await Promise.all([
      fetchAllPaged((limit, offset) => api(`/api/agents?limit=${limit}&offset=${offset}`),
        j => j.agents || [], 500),
      api('/api/agent-activity?limit=1'),
    ]);
    // 近 24h 指标用后端全量聚合 stats_24h（仅真实智能体调用），不按当前页数组计算
    const stats = ev.stats_24h || {};
    const agentCalls = Number(stats.agent_calls ?? stats.calls) || 0;
    const denied = Number(stats.agent_denied ?? stats.denied) || 0;
    const last = stats.last_agent;
    if (agents.length) {
      const card = document.createElement('div');
      card.className = 'detail';
      card.style.borderStyle = 'dashed';
      card.style.cursor = 'pointer';
      card.dataset.action = 'nav:go-agents-runs';
      card.innerHTML = `<h3>🤖 智能体接入状态</h3>
        <div class="row"><b>已接入</b>${agents.length} 个智能体（启用 ${agents.filter(a => a.status === 'active').length} 个）· 近 24h ${agentCalls} 次调用${denied ? ` · <span style="color:var(--warn)">${denied} 次被拒</span>` : ''}${last ? ` · 最近 ${esc(last.tool)}（${esc(relTime(last.ts))}）` : ''}</div>
        <div class="row"><b>去查看</b>点击本卡进入运行监控</div>`;
      $('#agent-wizard').innerHTML = '';
      $('#agent-wizard').appendChild(card);
    } else {
      $('#agent-wizard').innerHTML = `<div class="detail" style="border-style:dashed">
        <h3>🤖 接入外部智能体</h3>
        <div class="row">数据大多由智能体写入。完成 3 步后，智能体即可经 MCP 提交提案、领取需求卡并回写评估。</div>
        <div class="row" style="display:flex;gap:6px;flex-wrap:wrap">
          <button class="btn" style="padding:1px 12px" data-action="nav:go-agents-connect">生成接入配置</button>
          <button class="btn" style="padding:1px 12px" data-action="nav:go-agents-access">管理权限</button>
          <button class="btn" style="padding:1px 12px" data-action="nav:go-agents-runs">查看调用记录</button>
        </div>
      </div>`;
    }
  } catch (_) { /* 智能体接口不可用不影响总览 */ }

  // 审批策略卡（v0.12）：项目级授权「受控自动生效」，人可一键关闭
  try {
    const pol = await api('/api/approval-policy');
    const p = pol.policy || {};
    const eff = pol.effective || {};
    const use = pol.usage || {};
    const cfg = (p.ops || {}).new_scenario || {};
    const autoOn = eff.mode === 'assisted' && (eff.auto_ops || []).includes('new_scenario');
    const ap = s.approval_policy || {};
    const share = ap.auto_share != null ? Math.round(ap.auto_share * 100) : 0;
    const body = autoOn
      ? `<div class="row"><b>当前模式</b><span class="badge auto_approved">受控自动 · 策略 v${esc(p.version)}</span> 仅「新建场景」可在硬条件与配额内自动生效</div>
         <div class="row"><b>额度</b>今日 ${esc(use.auto_today ?? 0)} / ${esc(cfg.max_per_day ?? 0)} ｜ 未评估自动卡 ${esc(use.auto_unreviewed ?? 0)} / ${esc(cfg.max_unreviewed ?? 0)} ｜ 相似度阈值 ${esc(cfg.similarity_threshold ?? 0.6)}</div>
         <div class="row"><b>观察指标</b>自动入活库 ${esc(ap.auto_created_total ?? 0)} 张（占比 ${esc(share)}%）｜首轮 F1/F2 ${esc(ap.auto_failed_first_eval ?? 0)} 张</div>
         <div class="row" style="color:var(--sub)">删除 / 合并 / 淘汰 / 改状态永不自动；每次策略变更升版本并记台账（含前后快照）。</div>
         <div class="row"><button class="btn" data-action="policy:disable">关闭自动生效（回到人审）</button></div>`
      : `<div class="row"><b>当前模式</b><span class="badge pending">人审（默认）</span> 所有提案都等人批准</div>
         <div class="row" style="color:var(--sub)">开启后只会自动「新建场景」：画像/任务轴/判据齐全、不与库内题目重复、未超配额（每日 3 张、未评估 6 张）才入活库；删除/合并/淘汰/改状态永不自动。</div>
         <div class="row"><button class="btn" data-action="policy:enable">开启受控自动（new_scenario）</button></div>`;
    $('#policy-card').innerHTML = `<div class="detail"><h3>🔐 审批策略（项目级授权）</h3>${body}</div>`;
  } catch (_) {
    $('#policy-card').innerHTML = '';
  }

  // 考卷与运行诊断（v0.35）：check 的 problems/warnings + 摩擦指标 + 金丝雀入口
  $('#diagnostics-card').innerHTML = '';
  try {
    const [ck, fr] = await Promise.all([
      api('/api/check'),
      api('/api/friction').catch(() => null),
    ]);
    const probs = ck.problems || [];
    const warns = ck.warnings || [];
    const cov = ck.bench_coverage || {};
    const ids = Object.keys(cov);
    const filled = ids.filter(k => (cov[k] || 0) > 0);
    const roles = ck.bench_roles || {};
    const primaryIds = ids.filter(k => (roles[k] || 'primary') === 'primary');
    const empty = primaryIds.filter(k => !(cov[k] || 0));
    const archive = ids.filter(k => roles[k] === 'archive');
    const ov = ck.prompt_overrides || [];
    const noSig = ov.filter(x => !x.sig_recorded);
    const coverRow = ids.length
      ? `${ids.length} 卷 · 主卷 ${primaryIds.length}（空 <b style="color:${empty.length ? 'var(--warn)' : 'inherit'}">${empty.length}</b>${empty.length ? `：${empty.join('、')}` : ''}）· 存档 ${archive.length} · 有成绩 <b>${filled.length}</b>`
      : '尚无标尺卷（冻结后才有成绩覆盖可算）';
    const ckBadge = probs.length
      ? `<span class="badge deprecated">${probs.length} 个问题</span>`
      : (warns.length ? `<span class="badge pending">${warns.length} 条提醒</span>` : '<span class="badge active">巡检通过</span>');
    const f = fr && (fr.metrics || fr) || {};
    const cnt = (fr && fr.counts) || {};
    const frictionRow = fr ? `
      <div class="row"><b>摩擦指标</b>错误率 ${esc(pct1(f.error_rate))} ｜ 调用密度 ${esc(num1(f.call_density))} ｜ 返工率 ${esc(pct1(f.rework_rate))} ｜ 自省返工率 ${esc(pct1(f.self_rework_rate))} ｜ 绕行率 ${esc(pct1(f.offbook_rate))}
        <span style="color:var(--sub)">（近 ${esc(fr.days ?? fr.window_days ?? 30)} 天 ${esc(cnt.calls ?? 0)} 次调用，失败 ${esc(cnt.failed ?? 0)} / 被拒 ${esc(cnt.denied ?? 0)}）</span></div>`
      : '<div class="row"><b>摩擦指标</b><span style="color:var(--sub)">不可用</span></div>';
    $('#diagnostics-card').innerHTML = `<div class="detail">
      <h3>🧪 考卷与运行诊断</h3>
      <div class="row"><b>考卷健康</b>${ckBadge} ｜ ${coverRow}</div>
      <div class="row"><b>提示词覆盖</b>${ov.length ? `${ov.length} 项自定义版本${noSig.length ? ` · <span style="color:var(--warn)">${noSig.length} 项无正文指纹</span>` : ' · 全部带正文指纹'}` : '<span style="color:var(--sub)">全部使用内置模板</span>'}</div>
      ${frictionRow}
      ${warns.length ? `<div class="row" style="color:var(--sub);font-size:12.5px">${esc(warns[0])}${warns.length > 1 ? `　等 ${warns.length} 条` : ''}</div>` : ''}
      <div class="row" style="display:flex;gap:6px;flex-wrap:wrap">
        <button class="btn" style="padding:1px 12px" data-action="diag:detail">查看巡检详情</button>
        <button class="btn" style="padding:1px 12px" data-action="nav:go" data-panel="suites">去标尺卷</button>
        <button class="btn" style="padding:1px 12px" data-action="canary:result">金丝雀结果</button>
      </div></div>`;
  } catch (_) { $('#diagnostics-card').innerHTML = ''; }

  // 初始化向导（空库/未就绪时显示步骤清单与完成态）
  const grid = await api('/api/grid');
  const axisReady = (grid.task_axis || []).length > 0;
  const personaReady = (grid.persona_axis || []).length > 0;
  const rubricReady = h.rubric_available;
  const hasActive = (s.status_distribution.active ?? 0) > 0;
  const allDone = axisReady && personaReady && rubricReady && hasActive
    && s.suites.some(x => x.members > 0);
  if (!allDone) {
    const step = (n, done, label, target, noBtn) => `
      <li style="margin:4px 0;color:${done ? 'var(--sub)' : 'var(--ink)'}">
        ${done ? '✅' : '⬜'} <b>第 ${n} 步</b> · ${label}
        ${done ? '（已完成）' : (noBtn ? `<span style="color:var(--sub);font-size:12px">（先完成上一步）</span>` : ` <button class="btn" style="padding:1px 8px;margin-left:6px" data-action="nav:go" data-panel="${target}">去完成</button>`)}
      </li>`;
    $('#setup-wizard').innerHTML = `<div class="detail" style="border-style:dashed">
      <h3>🚀 新项目初始化向导（按序完成即可提交场景）</h3>
      <ol style="padding-left:18px">
        ${step(1, axisReady, '设任务轴（定任务类型，如 T1 核心 权重5）', 'grid')}
        ${step(2, personaReady, `加画像（定了“谁”在用；${personaReady ? '已有 ' + grid.persona_axis.length + ' 个' : '至少 1 个'}）`, 'grid')}
        ${step(3, rubricReady, '初始化判据集（评估打分的尺子）', 'grid')}
        ${step(4, hasActive, hasActive ? '提场景（已有 active 场景）' : '提新场景（在场景库页提交，待审批准后入库）', 'scenarios')}
        ${step(5, s.pending === 0, s.pending > 0 ? `审批（有待审变更 ${s.pending} 条待批准）` : '审批（当前无待审变更，可跳过）', 'pending')}
        ${step(6, s.suites.some(x => x.members > 0), '组卷（场景集，需有 active 场景；一次迭代冻结输入）', 'suites', !hasActive)}
      </ol></div>`;
  }
}

// ---------------------------------------------------------------- 审批策略授权（人专属）
registerAction('policy:enable', async () => {
  const ok = await modal('开启受控自动生效',
    `<div>授权本项目后，<b>仅「新建场景」</b>在以下硬条件全部满足时自动入活库，不再逐条等人批准：</div>
     <ul style="margin:6px 0 0 18px;line-height:1.7">
       <li>画像在库、任务轴在网格、acceptance_ref 判据可解析</li>
       <li>与库内题目不重复（相似度 &lt; 0.6）</li>
       <li>未超配额：每日 3 张、未评估自动卡 6 张</li>
     </ul>
     <div style="margin-top:8px;color:var(--sub)">删除 / 合并 / 淘汰 / 改状态永不自动；可随时关闭；每次变更记台账。</div>`,
    { okText: '授权开启' });
  if (!ok) return;
  await apiPost('/api/set-approval-policy',
    { mode: 'assisted', ops: { new_scenario: { enabled: true } }, note: '控制台授权' });
  toast('已授权：new_scenario 受控自动生效');
  await loadOverview();
});

registerAction('policy:disable', async () => {
  const ok = await modal('关闭自动生效',
    `<div>关闭后回到人审：所有提案（含正在自动生效的 new_scenario）立即恢复为待审。已入活库的场景不受影响。</div>`,
    { okText: '关闭', okClass: 'no' });
  if (!ok) return;
  await apiPost('/api/set-approval-policy', { mode: 'human', note: '控制台关闭' });
  toast('已回到人审模式');
  await loadOverview();
});

// ---------------------------------------------------------------- 诊断（v0.35）
const pct1 = v => (v == null ? '—' : (Number(v) * 100).toFixed(1) + '%');
const num1 = v => (v == null ? '—' : Number(v).toFixed(3));

registerAction('diag:detail', async () => {
  let ck;
  try { ck = await api('/api/check'); } catch (e) { toast('巡检读取失败：' + e.message); return; }
  const li = arr => (arr || []).map(x => `<li>${esc(x)}</li>`).join('');
  const cov = ck.bench_coverage || {};
  const covRows = Object.entries(cov).map(([k, v]) =>
    `<tr><td>${esc(k)}</td><td>${esc(v)} 行</td><td>${v > 0 ? '<span class="badge active">有成绩</span>' : '<span class="badge pending">空卷</span>'}</td></tr>`).join('');
  const po = (ck.prompt_overrides || []).map(x =>
    `<tr><td>${esc(x.role)}</td><td>v${esc(x.version)}</td>
      <td>${x.sig_recorded ? `<code>${esc(x.prompt_sig)}</code>` : '<span style="color:var(--warn)">无指纹</span>'}</td></tr>`).join('');
  await modal('巡检详情（check）',
    `<div style="margin-bottom:6px"><b>问题</b>（${(ck.problems || []).length}）</div>
     <ul style="margin:0 0 8px 18px;line-height:1.6">${li(ck.problems) || '<li style="color:var(--sub)">无</li>'}</ul>
     <div style="margin-bottom:6px"><b>提醒</b>（${(ck.warnings || []).length}）</div>
     <ul style="margin:0 0 8px 18px;line-height:1.6">${li(ck.warnings) || '<li style="color:var(--sub)">无</li>'}</ul>
     <div style="margin-bottom:4px"><b>成绩覆盖</b></div>
     <table style="margin-bottom:8px"><tr><th>标尺卷</th><th>成绩行</th><th>状态</th></tr>${covRows || '<tr><td colspan="3" style="color:var(--sub)">尚无标尺卷</td></tr>'}</table>
     <div style="margin-bottom:4px"><b>提示词覆盖（正文指纹）</b></div>
     <table><tr><th>角色</th><th>版本</th><th>prompt_sig</th></tr>${po || '<tr><td colspan="3" style="color:var(--sub)">无自定义覆盖</td></tr>'}</table>
     <div style="margin-top:8px;color:var(--sub);font-size:12px">命令行 <code>check --strict</code> 可把提醒升格为问题并以非零退出，便于接流水线。</div>`,
    { okText: '关闭', noCancel: true, wide: true });
});
