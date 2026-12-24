// 智能体子页：运行监控（四指标卡 · 智能体状态列表 · 调用记录筛选/分页/行展开 · run 轨迹 · 告警条）
import { $, esc } from '../core/dom.js';
import { api, rawGet } from '../core/api.js';
import { modal } from '../core/modal.js';
import { registerAction } from '../core/actions.js';
import { getProject } from '../core/project.js';
import { PAGES, PAGE_SIZE, paginate, fetchPage, fetchAllPaged } from '../core/pagination.js';
import { relTime } from '../core/labels.js';
import { navigateTo } from '../core/router.js';
import { ROLE_CN, RUN_CN, EVENT_CN, state, AGENT_ONLINE_MS } from './agent-common.js';

const RANGES = [
  { key: '1h', label: '近 1 小时', ms: 3600e3 },
  { key: '24h', label: '近 24 小时', ms: 24 * 3600e3 },
  { key: '7d', label: '近 7 天', ms: 7 * 24 * 3600e3 },
  { key: 'all', label: '全部', ms: 0 },
];

function agentName(id, agents) {
  if (id === 'admin') return '控制台/管理员';
  if (id === 'local-anon') return '本机（未开鉴权）';
  if (id === 'invalid-token') return '无效令牌';
  return (agents.find(a => a.agent_id === id) || {}).name || id;
}

// 目标 id → 业务详情跳转（SC-/DM-/SUITE-/PR-）
function targetLink(t) {
  if (!t) return '<span style="color:var(--sub)">—</span>';
  if (/^SC-/.test(t)) return `<a href="javascript:void(0)" style="color:var(--accent)" data-action="scenario:detail" data-scenario="${esc(t)}">${esc(t)}</a>`;
  if (/^DM-/.test(t)) return `<a href="javascript:void(0)" style="color:var(--accent)" data-action="demand:detail" data-demand="${esc(t)}">${esc(t)}</a>`;
  if (/^SUITE-/.test(t)) return `<a href="javascript:void(0)" style="color:var(--accent)" data-action="suite:detail" data-suite="${esc(t)}">${esc(t)}</a>`;
  if (/^PR-/.test(t)) return `<a href="javascript:void(0)" style="color:var(--accent)" data-action="nav:go" data-panel="pending">${esc(t)}</a>`;
  return esc(t);
}

export async function renderRuns() {
  const cur = getProject();
  const [agentsAll, runsAll, statusPage, activityPage] = await Promise.all([
    fetchAllPaged((limit, offset) => api(`/api/agents?limit=${limit}&offset=${offset}`),
      j => j.agents || [], 500),
    fetchAllPaged((limit, offset) => api(`/api/runs?limit=${limit}&offset=${offset}`),
      j => j.items || [], 500),
    fetchPage('agent-status', PAGE_SIZE, j => j.total ?? (j.agents || []).length,
      (pg, offset) => api(`/api/agents?limit=${PAGE_SIZE}&offset=${offset}`)),
    fetchPage('agent-activity', PAGE_SIZE, j => j.total ?? (j.items || []).length,
      (pg, offset) => fetchActivity(offset)),
  ]);
  const statusAgents = statusPage.res.agents || [];
  const activity = activityPage.res;
  const events = activity.items || [];
  const totalEvents = activityPage.total;

  const now = Date.now();
  // 近 24h 口径来自后端全量聚合 stats_24h，不按当前页数组计算
  const stats = activity.stats_24h || {};
  const calls24 = Number(stats.calls) || 0;
  const failed24 = Number(stats.failed) || 0;
  const denied24 = Number(stats.denied) || 0;
  const onlineN = agentsAll.filter(a => a.status === 'active' && a.last_seen_at
    && now - new Date(a.last_seen_at) < AGENT_ONLINE_MS).length;
  const stalled = runsAll.filter(r => r.status === 'stalled');

  // 告警条（§7.5/P2：停滞运行与失败率）
  const alerts = [];
  if (stalled.length) alerts.push(`${stalled.length} 个运行疑似中断（30 分钟无心跳）：${stalled.slice(0, 3).map(r => esc(r.run_id)).join('、')}${stalled.length > 3 ? ' 等' : ''}`);
  if (calls24 >= 10 && failed24 / calls24 >= 0.2) alerts.push(`近 24h 失败率 ${Math.round(failed24 / calls24 * 100)}%（${failed24}/${calls24}），请检查智能体配置或数据冲突`);
  const alertBar = alerts.length
    ? `<div class="alert-bar">⚠️ ${alerts.join('；')}</div>` : '';

  // ① 四指标卡（可点击筛选）
  const failRate = calls24 ? Math.round(failed24 / calls24 * 100) : 0;
  const kpis = `
    <div class="cards">
      <button class="kpi" data-action="agents:kpi-scroll" data-target="ag-status-wrap"><div class="num">${onlineN}</div><div class="lab">在线智能体（5 分钟内活跃）↓</div></button>
      <button class="kpi" data-action="agents:kpi-filter" data-status=""><div class="num">${calls24}</div><div class="lab">近 24h 调用 · 失败率 ${failRate}% →</div></button>
      <button class="kpi" data-action="agents:kpi-filter" data-status="denied"><div class="num">${denied24}</div><div class="lab">越权拒绝 →</div></button>
      <div class="kpi"><div class="num">${stalled.length || '—'}</div><div class="lab">停滞运行${stalled.length ? '' : '（无 run_id 归并时显示 —）'}</div></div>
    </div>`;

  // ② 智能体状态列表（/api/agents 服务端分页；run 当前工作来自完整分页聚合）
  const renderStatusRows = list => `<table id="ag-status-list"><tr><th>智能体</th><th>状态</th><th>最近活跃</th><th>当前工作（run）</th><th>近 24h 调用</th><th>操作</th></tr>` +
    list.map(a => {
      const last = a.last_seen_at ? new Date(a.last_seen_at).getTime() : 0;
      const badge = a.status !== 'active' ? ['已停用', 'off']
        : last && now - last < AGENT_ONLINE_MS ? ['运行中', 'run']
        : last && now - last < 24 * 3600e3 ? ['空闲', 'idle']
        : ['久未活跃', 'old'];
      const stat = a.stats_24h || { calls: 0, failed: 0, denied: 0 };
      const run = runsAll.find(r => r.agent_id === a.agent_id && r.status === 'running')
               || runsAll.find(r => r.agent_id === a.agent_id);
      const work = run ? `<code style="font-size:11.5px">${esc(run.run_id)}</code><div class="hint" style="margin:0;font-size:11.5px">${esc((run.note || '').slice(0, 30))}</div>` : '<span style="color:var(--sub)">—</span>';
      return `<tr>
      <td><b>${esc(a.display_name || a.name)}</b><div class="hint" style="margin:0;font-size:11.5px">${esc(a.agent_id)} · ${esc(ROLE_CN[a.role] || a.role)}</div></td>
      <td><span class="st-badge ${badge[1]}">${badge[0]}</span></td>
      <td style="white-space:nowrap">${a.last_seen_at ? esc(relTime(a.last_seen_at)) : '<span style="color:var(--sub)">从未调用</span>'}</td>
      <td>${work}</td>
      <td style="white-space:nowrap">${stat.calls} 次<div class="hint" style="margin:0;font-size:11.5px">失败 ${stat.failed} · 被拒 ${stat.denied}</div></td>
      <td style="white-space:nowrap">
        <button class="btn" style="padding:1px 8px;font-size:12px" data-action="agents:view-records" data-agent="${esc(a.agent_id)}">查看记录</button>
        <button class="btn${a.status === 'active' ? ' no' : ''}" style="padding:1px 8px;font-size:12px" data-action="agents:toggle" data-agent="${esc(a.agent_id)}" data-status="${esc(a.status)}">${a.status === 'active' ? '停用' : '启用'}</button>
      </td></tr>`;
    }).join('') + '</table>';
  const statusBlock = `
    <div class="toolbar" style="margin-top:10px"><b>智能体状态</b><span class="hint" style="margin:0">判定：5 分钟内有事件=运行中；24 小时内=空闲；更久=久未活跃；注册表停用=已停用。当前工作取该智能体最近一次运行。</span></div>
    <div id="ag-status-wrap"></div>`;

  // ③ 调用记录（服务端筛选 + 服务端分页 + 行展开 + 目标跳详情）
  const headHtml = filterBarHtml(agentsAll, totalEvents);
  const resultBadge = e => e.status === 'ok'
    ? '<span class="st-badge ok">成功</span>'
    : e.status === 'denied'
      ? `<span class="st-badge denied">越权</span>`
      : `<span class="st-badge fail">失败</span>${e.error_code ? `<div class="hint" style="margin:0;font-size:11.5px">${esc(e.error_code)}</div>` : ''}`;

  const renderRows = list => `<table class="activity-table"><tr><th>时间</th><th>智能体</th><th>工具/动作</th><th>项目</th><th>目标</th><th>结果</th><th>耗时</th><th>通道</th></tr>` +
    list.map((e, i) => {
      const rowId = `ev-${i}-${esc(e.request_id || '')}`;
      return `<tr class="ev-row" data-action="agents:ev-expand" data-row="${esc(rowId)}">
        <td style="white-space:nowrap" title="${esc(e.ts)}">${esc(relTime(e.ts))}</td>
        <td>${esc(agentName(e.agent_id, agentsAll))}</td>
        <td style="font-family:ui-monospace,monospace;font-size:12px">${esc(e.tool)}</td>
        <td>${esc(e.project)}</td>
        <td>${targetLink(e.target)}</td>
        <td>${resultBadge(e)}</td>
        <td style="white-space:nowrap">${e.duration_ms == null ? '' : e.duration_ms + ' ms'}</td>
        <td style="white-space:nowrap;color:var(--sub);font-size:11.5px">${esc(e.via)}</td>
      </tr>
      <tr class="ev-detail" id="${esc(rowId)}" style="display:none">
        <td colspan="8" class="hint" style="font-size:11.5px;padding:4px 8px 8px 22px">
          request_id：<code>${esc(e.request_id || '—')}</code>
          · 错误码：<code>${esc(e.error_code || '—')}</code>
          · run_id：${e.run_id ? `<a href="javascript:void(0)" style="color:var(--accent)" data-action="agents:run-detail" data-run="${esc(e.run_id)}">${esc(e.run_id)}</a>` : '—'}
          · 通道：${esc(e.via)} · 客户端：${esc((e.client || '').slice(0, 40))}
        </td></tr>`;
    }).join('') + '</table>';

  const activityBlock = `
    <div class="toolbar" style="margin-top:12px"><b>调用记录</b><span class="hint" style="margin:0">含越权被拒；不记请求与响应正文。点行展开 request_id / run_id。</span></div>
    <div id="activity-wrap"></div>`;

  const wrap = $('#agent-body');
  wrap.innerHTML = `${alertBar}${kpis}${statusBlock}${activityBlock}`;
  paginate({ mode: 'server', items: statusAgents, pageKey: 'agent-status', limit: PAGE_SIZE,
    total: statusPage.total, render: renderStatusRows, wrap: $('#ag-status-wrap'),
    emptyHtml: `<div class="empty-note" id="ag-status-list">还没有接入的智能体。</div>`,
    onPageChange: () => renderRuns() });
  paginate({ mode: 'server', items: events, pageKey: 'agent-activity', limit: PAGE_SIZE,
    total: totalEvents, render: renderRows, wrap: $('#activity-wrap'), headHtml,
    emptyHtml: `<div class="empty-note">没有匹配的调用记录（换筛选项或时间范围）；接入智能体后每一次读写都会留痕。</div>`,
    onPageChange: () => renderRuns() });
  bindFilters();
}

// ---------------------------------------------------------------- 数据与筛选
async function fetchActivity(offset) {
  const range = RANGES.find(r => r.key === state.filterRange) || RANGES[1];
  const qs = new URLSearchParams();
  qs.set('limit', String(PAGE_SIZE));
  qs.set('offset', String(offset));
  if (state.filterProject) qs.set('project', state.filterProject);
  if (state.filterAgentId) qs.set('agent_id', state.filterAgentId);
  if (state.filterStatus) qs.set('status', state.filterStatus);
  if (range.ms) qs.set('since', new Date(Date.now() - range.ms).toISOString());
  return api('/api/agent-activity?' + qs.toString());
}

function filterBarHtml(agents, total) {
  const projectSet = new Set(agents.flatMap(a => Object.keys(a.scopes || {})));
  if (state.filterProject) projectSet.add(state.filterProject);
  const projects = [...projectSet].sort();
  const projSel = `<option value="">全部项目</option>` + projects.map(p =>
    `<option value="${esc(p)}"${state.filterProject === p ? ' selected' : ''}>${esc(p)}</option>`).join('');
  const agentSel = `<option value="">全部智能体</option>` + agents.map(a =>
    `<option value="${esc(a.agent_id)}"${state.filterAgentId === a.agent_id ? ' selected' : ''}>${esc(a.display_name || a.name)}</option>`).join('');
  const statusSel = [['', '全部状态'], ['ok', '成功'], ['fail', '失败'], ['denied', '越权/被拒']].map(([v, l]) =>
    `<option value="${esc(v)}"${state.filterStatus === v ? ' selected' : ''}>${esc(l)}</option>`).join('');
  const rangeSel = RANGES.map(r =>
    `<option value="${esc(r.key)}"${state.filterRange === r.key ? ' selected' : ''}>${esc(r.label)}</option>`).join('');
  return `<div class="toolbar activity-filter" id="activity-filter">
    <select id="f-project">${projSel}</select>
    <select id="f-agent">${agentSel}</select>
    <select id="f-status">${statusSel}</select>
    <select id="f-range">${rangeSel}</select>
    <span class="hint" style="margin:0">筛选后共 ${total} 条（服务端分页）</span>
  </div>`;
}

function bindFilters() {
  const map = { 'f-project': 'filterProject', 'f-agent': 'filterAgentId', 'f-status': 'filterStatus', 'f-range': 'filterRange' };
  Object.entries(map).forEach(([id, key]) => {
    const el = document.getElementById(id);
    if (el) el.onchange = () => { state[key] = el.value; PAGES['agent-activity'] = 1; renderRuns(); };
  });
}

// ---------------------------------------------------------------- 交互
registerAction('agents:kpi-scroll', d => {
  const el = document.getElementById(d.target);
  if (el) el.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
});

registerAction('agents:kpi-filter', d => {
  state.filterStatus = d.status || '';
  PAGES['agent-activity'] = 1;
  const el = $('#activity-wrap');
  if (el) el.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  return renderRuns();
});

// 行展开/收起
registerAction('agents:ev-expand', (d, el) => {
  const detail = document.getElementById(d.row);
  if (detail) {
    detail.style.display = detail.style.display === 'none' ? '' : 'none';
    el.classList.toggle('expanded', detail.style.display !== 'none');
  }
});

// 业务页「查看记录」入口（§7.5 联动）：跳运行监控并锁定该智能体筛选
registerAction('agents:view-records', async d => {
  state.filterAgentId = d.agent || '';
  PAGES['agent-activity'] = 1;
  await navigateTo('agents', { params: { sub: 'runs' } });
});

// run 轨迹弹窗（P2）：事件按 run_id 过滤后服务端分页，弹窗内可翻页
function runDetailBody(j, runId) {
  const r = j.run || {};
  const events = j.events || [];
  const total = Number(j.total) || 0;
  const limit = Number(j.limit) || PAGE_SIZE;
  const offset = Number(j.offset) || 0;
  const page = Math.floor(offset / limit) + 1;
  const totalPages = Math.max(1, Math.ceil(total / limit));
  const rows = events.map(e => `<tr>
      <td style="white-space:nowrap">${esc(relTime(e.ts))}</td>
      <td style="font-family:ui-monospace,monospace;font-size:12px">${esc(e.tool)}</td>
      <td>${targetLink(e.target)}</td>
      <td>${EVENT_CN[e.status] || esc(e.status)}</td>
      <td>${esc(e.duration_ms == null ? '' : e.duration_ms + ' ms')}</td></tr>`).join('');
  const nav = totalPages > 1 ? `
    <div class="toolbar" style="margin-top:8px;gap:6px">
      <button class="btn" data-action="agents:run-ev-page" data-run="${esc(runId)}" data-page="${page - 1}" ${page <= 1 ? 'disabled' : ''}>‹ 上一页</button>
      <span class="hint" style="margin:0">第 ${page} / ${totalPages} 页 · 本页 ${events.length} 条 / 共 ${total} 条</span>
      <button class="btn" data-action="agents:run-ev-page" data-run="${esc(runId)}" data-page="${page + 1}" ${page >= totalPages ? 'disabled' : ''}>下一页 ›</button>
    </div>` : (total ? `<div class="hint" style="margin-top:8px">共 ${total} 条事件</div>` : '');
  return `<div style="font-size:13px;line-height:1.9;margin-bottom:6px">
       状态 <b>${esc(RUN_CN[r.status] || r.status || '')}</b> · 项目 ${esc(r.project || '')} · 开始 ${esc(r.started_at || '')} · 最近心跳 ${esc(r.last_heartbeat || '')}<br>
       备注：${esc(r.note || '—')}
     </div>
     ${rows ? `<table><tr><th>时间</th><th>工具</th><th>目标</th><th>结果</th><th>耗时</th></tr>${rows}</table>` : '<i style="color:var(--sub)">无关联事件</i>'}${nav}`;
}

registerAction('agents:run-detail', async d => {
  const j = await rawGet('/api/run-detail', { run_id: d.run, limit: PAGE_SIZE, offset: 0 });
  await modal(`运行轨迹 — ${esc(d.run)}`,
    `<div id="run-detail-body">${runDetailBody(j, d.run)}</div>`,
    { okText: '关闭', noCancel: true, wide: true });
});

registerAction('agents:run-ev-page', async d => {
  const page = Math.max(1, parseInt(d.page, 10) || 1);
  const j = await rawGet('/api/run-detail', {
    run_id: d.run, limit: PAGE_SIZE, offset: (page - 1) * PAGE_SIZE,
  });
  const box = document.getElementById('run-detail-body');
  if (box) box.innerHTML = runDetailBody(j, d.run);
});

// （agents:toggle 注册在 views/agents.js，按当前子页原地刷新，两处按钮共用）
