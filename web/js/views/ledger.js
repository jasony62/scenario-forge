// 台账面板：筛选、检索（含 PR 号）、服务端分页、事件详情展开/悬浮、复制本页 JSON、原因中文化
import { $, esc } from '../core/dom.js';
import { api } from '../core/api.js';
import { toast } from '../core/toast.js';
import { PAGES, PAGE_SIZE, paginate, fetchPage } from '../core/pagination.js';
import { registerAction } from '../core/actions.js';
import { OP_CN, cnReason, relTime } from '../core/labels.js';

let currentLedger = null;
let currentPageEntries = [];
let jumpEvent = '';

const EV_FIELDS = [
  ['event_id', '事件号'], ['pr_id', 'PR 号'], ['op', '操作'], ['scenario_id', '场景'],
  ['suite_id', '场景集'], ['demand_id', '需求卡'], ['report_ref', '报告'],
  ['failure_level', '失败等级'], ['evidence_ref', '证据'], ['reason', '原因'],
  ['ts', '时间'], ['actor_type', '执行者类型'], ['actor_id', '执行者 ID'],
  ['actor_name', '执行者'], ['run_id', 'run_id'], ['via', '通道'],
];

const valOf = v => (v == null || v === ''
  ? '—'
  : (typeof v === 'object' ? JSON.stringify(v) : String(v)));

const eventDetailHtml = e => {
  const known = new Set(EV_FIELDS.map(f => f[0]));
  const rows = EV_FIELDS.map(([k, label]) => [label, e[k]]);
  Object.keys(e).filter(k => !known.has(k)).forEach(k => rows.push([k, e[k]]));
  return rows.map(([label, v]) => {
    const txt = label === '原因' ? cnReason(valOf(v)) : valOf(v);
    return `<span style="display:inline-block;margin:2px 12px 2px 0"><b>${esc(label)}</b>：${esc(txt)}</span>`;
  }).join('');
};

registerAction('ledger:copy', async () => {
  if (!currentLedger) return;
  try {
    await navigator.clipboard.writeText(JSON.stringify(currentPageEntries, null, 2));
    toast(`已复制本页 ${currentPageEntries.length} 条事件 JSON（筛选后共 ${currentLedger.total} 条）`);
  } catch (e2) {
    toast('复制失败：浏览器未授权剪贴板');
  }
});

registerAction('ledger:ev-expand', (d, el) => {
  const detail = document.getElementById(d.row);
  if (!detail) return;
  const open = detail.style.display === 'none';
  detail.style.display = open ? '' : 'none';
  const row = el.closest('tr');
  if (row) row.classList.toggle('expanded', open);
});

export async function loadLedger(params) {
  if (params && params.event) jumpEvent = params.event;
  const focusEvent = jumpEvent;
  if (jumpEvent) jumpEvent = '';
  let cur = $('#ledger-filter') ? $('#ledger-filter').value : '';
  let domKw = $('#ledger-search') ? $('#ledger-search').value.trim() : '';
  if (focusEvent) {
    // 事件定位优先于筛选：清空旧筛选条件避免显示与结果不一致
    cur = '';
    domKw = '';
    const f = $('#ledger-filter');
    if (f) f.value = '';
    const s = $('#ledger-search');
    if (s) s.value = '';
  }
  let data = null;
  let limit = PAGE_SIZE;
  let total = 0;
  let locate = focusEvent;
  if (focusEvent) {
    // 后端按事件号自动换算所在页并忽略 op/q/offset
    try {
      data = await api(`/api/ledger?limit=${PAGE_SIZE}&offset=0&event=${encodeURIComponent(focusEvent)}`);
      limit = Number(data.limit) || PAGE_SIZE;
      const off = Number(data.offset) || 0;
      PAGES.ledger = Math.floor(off / limit) + 1;
      total = Number(data.total) || 0;
    } catch (e) {
      locate = '';
      toast('事件定位失败：' + e.message);
    }
  }
  if (!data) {
    const page = await fetchPage('ledger', PAGE_SIZE, j => j.total, (pg, offset) => {
      const q = new URLSearchParams();
      q.set('limit', String(PAGE_SIZE));
      q.set('offset', String(offset));
      if (cur) q.set('op', cur);
      if (domKw) q.set('q', domKw);
      return api('/api/ledger?' + q.toString());
    });
    data = page.res;
    limit = page.limit;
    total = page.total;
  }
  currentLedger = data;
  const entries = (data.entries || []).slice().reverse(); // 本页内最新在前
  currentPageEntries = entries;
  const ops = Array.isArray(data.ops) ? data.ops : [];
  if (cur && !ops.includes(cur)) ops.push(cur);
  const wrap = $('#ledger-table');
  const headHtml = `<div class="toolbar"><label>操作类型</label>
    <select id="ledger-filter"><option value="">全部</option>` +
    ops.map(o => `<option value="${esc(o)}"${o === cur ? ' selected' : ''}>${esc(OP_CN[o] || o)}</option>`).join('') +
    `</select>
    <input type="text" id="ledger-search" placeholder="检索：场景 id / 事件号 / PR 号 / 关键字" value="${esc(domKw)}"
      style="padding:4px 8px;border:1px solid var(--line);border-radius:4px;background:var(--card);font-size:13px;width:230px">
    <span class="hint" style="margin:0">${locate
      ? `已定位事件 ${esc(locate)} · 第 ${PAGES.ledger} 页 · 筛选后共 ${total} 条`
      : `筛选后共 ${total} 条（本页 ${entries.length} 条，按页加载）`}</span>
    <button class="btn" id="ledger-copy" title="复制本页 ${entries.length} 条事件 JSON" data-action="ledger:copy">复制本页</button></div>`;
  const reasonTxt = r0 => {
    const t = cnReason(r0);
    return t.length > 80 ? t.slice(0, 80) + '…' : t;
  };
  const renderRows = list => `<table><tr><th>时间</th><th>操作</th><th>执行者</th><th>场景</th><th>事件</th><th>原因</th></tr>` +
    list.map((e, i) => {
      const rowId = `ledger-detail-${esc(e.event_id || i)}`;
      return `<tr class="ledger-ev-row"><td title="${esc(e.ts)}" style="white-space:nowrap">${esc(relTime(e.ts))}</td><td style="white-space:nowrap">${esc(OP_CN[e.op] || e.op)}</td>
    <td style="white-space:nowrap;font-size:12.5px" title="${esc(e.actor_id || '')}${e.run_id ? ' · ' + esc(e.run_id) : ''}${e.via ? ' · ' + esc(e.via) : ''}">${esc(e.actor_name || (e.actor_id || '').replace(/^(agt-|admin$|local-anon$)/, m => m === 'admin' ? '控制台' : m === 'local-anon' ? '本机' : m) || '—')}</td>
    <td><a href="javascript:void(0)" style="color:var(--accent)"${e.scenario_id ? ` data-action="scenario:detail" data-scenario="${esc(e.scenario_id)}"` : ''}>${esc(e.scenario_id || '')}</a></td>
    <td style="white-space:nowrap;font-size:12px"><a href="javascript:void(0)" style="color:var(--accent)" data-action="ledger:ev-expand" data-row="${esc(rowId)}" title="${esc(JSON.stringify(e, null, 2))}">${esc((e.event_id || '').replace(/^LE-0*/, 'LE-'))}</a></td>
    <td title="${esc(cnReason(e.reason || ''))}">${esc(reasonTxt(e.reason || ''))}</td></tr>
    <tr class="ledger-detail ev-detail" id="${esc(rowId)}" style="display:none">
      <td colspan="6" class="hint" style="font-size:11.5px;padding:4px 8px 8px 22px">${eventDetailHtml(e)}</td>
    </tr>`;
    }).join('') + '</table>';
  paginate({ mode: 'server', items: entries, pageKey: 'ledger', limit,
    render: renderRows, wrap, total, headHtml,
    emptyHtml: `<div class="empty-note">${cur || domKw || locate
      ? '无匹配事件（换筛选项或清空检索框）。' : '台账为空。'}</div>`,
    onPageChange: () => loadLedger() });
  if (locate) {
    const det = document.getElementById(`ledger-detail-${locate}`);
    if (det) {
      det.style.display = '';
      const row = det.previousElementSibling;
      if (row) row.classList.add('expanded');
      det.scrollIntoView({ block: 'center' });
    }
  }
  const sel = $('#ledger-filter');
  if (sel) sel.onchange = () => { PAGES.ledger = 1; loadLedger(); };
  const search = $('#ledger-search');
  if (search) search.onkeydown = e => { if (e.key === 'Enter') { PAGES.ledger = 1; loadLedger(); } };
}
