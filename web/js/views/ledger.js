// 台账面板：筛选、检索、分页、复制事件 JSON、原因中文化
import { $, esc } from '../core/dom.js';
import { api } from '../core/api.js';
import { toast } from '../core/toast.js';
import { PAGES, paginate } from '../core/pagination.js';
import { registerAction } from '../core/actions.js';
import { OP_CN, cnReason, relTime } from '../core/labels.js';

let currentLedger = null;

registerAction('ledger:copy', async () => {
  if (!currentLedger) return;
  try {
    await navigator.clipboard.writeText(JSON.stringify(currentLedger.entries, null, 2));
    toast(`已复制 ${currentLedger.count} 条事件 JSON`);
  } catch (e2) {
    toast('复制失败：浏览器未授权剪贴板');
  }
});

export async function loadLedger() {
  const j = await api('/api/ledger');
  currentLedger = j;
  const wrap = $('#ledger-table');
  const cur = $('#ledger-filter') ? $('#ledger-filter').value : '';
  const kw = $('#ledger-search') ? $('#ledger-search').value.trim() : '';
  const filtered = j.entries.filter(e =>
    (!cur || e.op === cur) &&
    (!kw || (e.scenario_id || '').includes(kw) || (e.reason || '').includes(kw)
      || (OP_CN[e.op] || e.op).includes(kw)
      || (e.event_id || '').includes(kw)));
  if (!j.count) { wrap.innerHTML = `<div class="empty-note">台账为空。</div>`; return; }
  const ops = [...new Set(j.entries.map(e => e.op))];
  const truncNote = j.truncated ? `（接口窗口最近 ${j.count} 条 / 全库共 ${j.total} 条；更早记录可检索事件号，或经 CLI ledger --offset 翻看）` : `（共 ${j.total} 条）`;
  const headHtml = `<div class="toolbar"><label>操作类型</label>
    <select id="ledger-filter"><option value="">全部</option>` +
    ops.map(o => `<option value="${esc(o)}"${o === cur ? ' selected' : ''}>${esc(OP_CN[o] || o)}</option>`).join('') +
    `</select>
    <input type="text" id="ledger-search" placeholder="检索：场景 id / 事件号 / 关键字" value="${esc(kw)}"
      style="padding:4px 8px;border:1px solid var(--line);border-radius:4px;background:var(--card);font-size:13px;width:190px">
    <span class="hint" style="margin:0">当前筛选 ${filtered.length} 条${truncNote}</span>
    <button class="btn" id="ledger-copy" title="复制当前窗口全部事件 JSON" data-action="ledger:copy">复制</button></div>`;
  const reasonTxt = r0 => {
    const t = cnReason(r0);
    return t.length > 80 ? t.slice(0, 80) + '…' : t;
  };
  const renderRows = list => `<table><tr><th>时间</th><th>操作</th><th>执行者</th><th>场景</th><th>事件</th><th>原因</th></tr>` +
    list.map(e => `<tr><td title="${esc(e.ts)}" style="white-space:nowrap">${esc(relTime(e.ts))}</td><td style="white-space:nowrap">${esc(OP_CN[e.op] || e.op)}</td>
    <td style="white-space:nowrap;font-size:12.5px" title="${esc(e.actor_id || '')}${e.run_id ? ' · ' + esc(e.run_id) : ''}${e.via ? ' · ' + esc(e.via) : ''}">${esc(e.actor_name || (e.actor_id || '').replace(/^(agt-|admin$|local-anon$)/, m => m === 'admin' ? '控制台' : m === 'local-anon' ? '本机' : m) || '—')}</td>
    <td><a href="javascript:void(0)" style="color:var(--accent)"${e.scenario_id ? ` data-action="scenario:detail" data-scenario="${esc(e.scenario_id)}"` : ''}>${esc(e.scenario_id || '')}</a></td>
    <td title="${esc(e.event_id || '')}" style="white-space:nowrap;color:var(--sub);font-size:12px">${esc((e.event_id || '').replace(/^LE-0*/, 'LE-'))}</td>
    <td title="${esc(cnReason(e.reason || ''))}">${esc(reasonTxt(e.reason || ''))}</td></tr>`).join('') + '</table>';
  paginate({ items: filtered.slice().reverse(), pageKey: 'ledger',
    render: renderRows, wrap, total: j.count, headHtml,
    emptyHtml: `<div class="empty-note">无匹配事件（换筛选项或清空检索框）。</div>`,
    onPageChange: () => loadLedger() });
  const sel = $('#ledger-filter');
  if (sel) sel.onchange = () => { PAGES.ledger = 1; loadLedger(); };
  const search = $('#ledger-search');
  if (search) search.onkeydown = e => { if (e.key === 'Enter') { PAGES.ledger = 1; loadLedger(); } };
}
