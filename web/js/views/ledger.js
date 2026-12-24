// 台账面板：筛选、检索（含 PR 号）、分页、事件详情展开/悬浮、复制事件 JSON、原因中文化
import { $, esc } from '../core/dom.js';
import { api } from '../core/api.js';
import { toast } from '../core/toast.js';
import { PAGES, paginate } from '../core/pagination.js';
import { registerAction } from '../core/actions.js';
import { OP_CN, cnReason, relTime } from '../core/labels.js';

let currentLedger = null;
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
    await navigator.clipboard.writeText(JSON.stringify(currentLedger.entries, null, 2));
    toast(`已复制 ${currentLedger.count} 条事件 JSON`);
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
  const j = await api('/api/ledger');
  currentLedger = j;
  const wrap = $('#ledger-table');
  const cur = $('#ledger-filter') ? $('#ledger-filter').value : '';
  const domKw = $('#ledger-search') ? $('#ledger-search').value.trim() : '';
  const focusEvent = jumpEvent;
  if (jumpEvent) jumpEvent = '';
  const kw = focusEvent || domKw;
  const kwLow = kw.toLowerCase();
  const filtered = j.entries.filter(e =>
    (!cur || e.op === cur) &&
    (!kwLow || (e.scenario_id || '').toLowerCase().includes(kwLow)
      || (e.reason || '').toLowerCase().includes(kwLow)
      || (OP_CN[e.op] || e.op).toLowerCase().includes(kwLow)
      || (e.event_id || '').toLowerCase().includes(kwLow)
      || (e.pr_id || '').toLowerCase().includes(kwLow)));
  if (!j.count) { wrap.innerHTML = `<div class="empty-note">台账为空。</div>`; return; }
  const ops = [...new Set(j.entries.map(e => e.op))];
  const truncNote = j.truncated ? `（接口窗口最近 ${j.count} 条 / 全库共 ${j.total} 条；更早记录可检索事件号，或经 CLI ledger --offset 翻看）` : `（共 ${j.total} 条）`;
  const headHtml = `<div class="toolbar"><label>操作类型</label>
    <select id="ledger-filter"><option value="">全部</option>` +
    ops.map(o => `<option value="${esc(o)}"${o === cur ? ' selected' : ''}>${esc(OP_CN[o] || o)}</option>`).join('') +
    `</select>
    <input type="text" id="ledger-search" placeholder="检索：场景 id / 事件号 / PR 号 / 关键字" value="${esc(kw)}"
      style="padding:4px 8px;border:1px solid var(--line);border-radius:4px;background:var(--card);font-size:13px;width:230px">
    <span class="hint" style="margin:0">当前筛选 ${filtered.length} 条${truncNote}</span>
    <button class="btn" id="ledger-copy" title="复制当前窗口全部事件 JSON" data-action="ledger:copy">复制</button></div>`;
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
  paginate({ items: filtered.slice().reverse(), pageKey: 'ledger',
    render: renderRows, wrap, total: j.count, headHtml,
    emptyHtml: `<div class="empty-note">无匹配事件（换筛选项或清空检索框）。</div>`,
    onPageChange: () => loadLedger() });
  if (focusEvent) {
    const det = document.getElementById(`ledger-detail-${focusEvent}`);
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
