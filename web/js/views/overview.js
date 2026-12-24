// 总览面板：指标卡、健康度、初始化向导
import { $, esc } from '../core/dom.js';
import { api } from '../core/api.js';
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
