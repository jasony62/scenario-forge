// 需求卡面板：卡片列表（每张卡独立对象、自带状态）+ 服务端分页
import { $, esc } from '../core/dom.js';
import { api } from '../core/api.js';
import { PAGE_SIZE, paginate, fetchPage } from '../core/pagination.js';
import { STATUS_CN } from '../core/labels.js';
import { getPassLine } from '../core/meta.js';

export async function loadDemands() {
  const [pageInfo, passLine] = await Promise.all([
    fetchPage('demands', PAGE_SIZE, j => j.total, (pg, offset) =>
      api(`/api/demands?limit=${PAGE_SIZE}&offset=${offset}`)),
    getPassLine(),
  ]);
  const j = pageInfo.res;
  const wrap = $('#demand-list');
  const badgeCls = s => ({ derived: 'derived', claimed: 'pending', delivered: 'consumed', evaluated: 'evaluated' }[s] || '');
  const cardOf = d => {
    // 报告摘要由 /api/demands 每条内嵌返回，不再全量拉 /api/reports
    const r = d.report;
    const reportHtml = r
      ? `<a href="javascript:void(0)" style="color:var(--accent)" data-action="report:detail" data-demand="${esc(d.demand_id)}">均 ${esc(r.avg_total == null ? '—' : r.avg_total)} / 及格线 ${esc(passLine == null ? '4.0' : passLine)}${(r.failed_scenarios || []).length ? ` · ${(r.failed_scenarios || []).length} 场景失败` : ''} · 看报告</a>`
      : (d.status === 'delivered'
        ? `<a href="javascript:void(0)" style="color:var(--accent)" data-action="report:form" data-demand="${esc(d.demand_id)}">去评审（${esc(d.scenarios)} 场景）</a>`
        : '<span style="color:var(--sub)">未评估</span>');
    return `<div style="border:1px solid var(--line);border-radius:8px;padding:11px 13px;display:flex;flex-direction:column;gap:6px">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
        <a href="javascript:void(0)" style="color:var(--accent);font-weight:600" data-action="demand:detail" data-demand="${esc(d.demand_id)}">${esc(d.demand_id)}</a>
        <span class="badge ${badgeCls(d.status)}">${esc(STATUS_CN[d.status] || d.status)}</span>
      </div>
      <div style="font-size:12px;color:var(--sub)">${esc(d.scenarios)} 个场景 · 画像由场景集冻结</div>
      <div style="font-size:13px">${esc(d.sample_task || '—')}${esc(d.scenarios > 1 ? ' 等' : '')}</div>
      <div style="display:flex;justify-content:space-between;align-items:center;border-top:1px dashed var(--line);padding-top:6px">
        <span style="font-size:12px;color:var(--sub)">${esc(d.suite_id || '')}</span>
        <span style="font-size:13px;display:flex;gap:10px;align-items:center">${reportHtml}
          ${d.status === 'derived'
            ? `<a href="javascript:void(0)" style="color:var(--warn)" data-action="demand:delete" data-demand="${esc(d.demand_id)}">删除</a>`
            : ''}</span>
      </div>
    </div>`;
  };
  const renderCards = list => `<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(330px,1fr));gap:10px">${list.map(cardOf).join('')}</div>`;
  // 后端已按 demand_id 倒序定序，前端不再 reverse
  paginate({ mode: 'server', items: j.demands || [], pageKey: 'demands', limit: PAGE_SIZE,
    total: pageInfo.total, render: renderCards, wrap,
    emptyHtml: `<div class="empty-note">尚无需求卡。在场景集页点「从场景集派生需求卡」生成（一卷一卡，整包交给开发）；流转由智能体经命令行或 MCP 驱动，界面看状态即可。</div>`,
    onPageChange: () => loadDemands() });
}
