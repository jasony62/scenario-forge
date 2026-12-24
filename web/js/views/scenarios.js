// 场景库面板：筛选/检索/分页列表（增删改走 features/scenario-form.js 的提案弹窗）
import { $, esc } from '../core/dom.js';
import { api } from '../core/api.js';
import { PAGES, paginate } from '../core/pagination.js';
import { registerAction } from '../core/actions.js';
import { STATUS_CN } from '../core/labels.js';
import { dimShort, loadPersonaMeta, loadRubricMeta } from '../core/meta.js';

export async function loadScenarios(params) {
  if (params && params.status != null) {
    const f = $('#sc-filter');
    if (f) f.value = params.status;
  }
  const st = $('#sc-filter').value;
  const pk = $('#sc-persona-filter') ? $('#sc-persona-filter').value : '';
  const kw = $('#sc-search') ? $('#sc-search').value.trim() : '';
  const [j, pm] = await Promise.all([
    api('/api/scenarios' + (st ? '?status=' + encodeURIComponent(st) : '')),
    loadPersonaMeta(true),
  ]);
  await loadRubricMeta();
  const pname = id => (pm.names[id] ? `${id} ${pm.names[id]}` : id);
  const pdef = id => pm.defs[id] || pname(id);
  // 关键字过滤：id / 任务 / 预期结果 / 画像名 / 判据；另支持画像下拉筛选
  const filtered = j.scenarios.filter(s =>
    (!pk || s.persona_anchor === pk) &&
    (!kw || s.id.includes(kw) || (s.task || '').includes(kw) || (s.expected_outcome || '').includes(kw)
      || pname(s.persona_anchor).includes(kw)
      || (s.acceptance_ref || '').includes(kw)
      || (s.failure_modes || []).some(f => f.includes(kw))));
  const cnt = $('#sc-count');
  if (cnt) cnt.textContent = `当前筛选 ${filtered.length}/${j.count} 条`;

  // 画像筛选下拉（保持当前选择，选项随画像库实时刷新）
  const pf = $('#sc-persona-filter');
  if (pf) {
    pf.innerHTML = `<option value="">全部画像</option>` +
      pm.list.map(p => `<option value="${esc(p.id)}"${p.id === pk ? ' selected' : ''}>${esc(p.id)} ${esc(p.name || '')}</option>`).join('');
  }

  const scTable = $('#sc-table');
  const renderRows = list => list.map(s => `
    <tr><td style="white-space:nowrap"><a href="javascript:void(0)" style="color:var(--accent)" data-action="scenario:detail" data-scenario="${esc(s.id)}">${esc(s.id)}</a></td>
    <td style="white-space:nowrap"><span class="badge ${esc(s.status)}">${esc(STATUS_CN[s.status] || s.status)}</span></td>
    <td title="${esc(pdef(s.persona_anchor))}" style="cursor:help">${esc(pname(s.persona_anchor))}</td>
    <td>${esc(s.task)}</td>
    <td title="${esc(s.acceptance_ref)} · 维度全文见网格页「判据集」区块" style="white-space:nowrap">${esc(dimShort(s.acceptance_ref))}</td>
    <td style="white-space:nowrap"><button class="btn" style="padding:3px 10px" data-action="scenario:edit" data-scenario="${esc(s.id)}">改</button>
        <button class="btn" style="padding:3px 10px;margin-left:4px" title="软淘汰：置为已淘汰，保留可查、不可组卷" data-action="scenario:deprecate" data-scenario="${esc(s.id)}">淘</button>
        ${s.status === 'deprecated' ? '' : `<button class="btn no" style="padding:3px 10px;margin-left:4px" data-action="scenario:delete" data-scenario="${esc(s.id)}">删</button>`}</td></tr>`).join('');
  paginate({ items: filtered, pageKey: 'scenarios',
    render: slice => slice.length
      ? `<table><tr><th>id</th><th>状态</th><th>画像锚点</th><th>任务</th><th>判据</th><th>操作</th></tr>${renderRows(slice)}</table>`
      : '',
    emptyHtml: `<div class="empty-note">${kw || pk || st ? '无匹配场景（换筛选项/关键字或清空检索框）' : '暂无场景。点右上「＋ 提新场景」或由智能体经 propose 提案，人批准后入库。'}</div>`,
    wrap: scTable, total: j.count,
    onPageChange: () => loadScenarios() });
}

registerAction('scenarios:reload', () => loadScenarios());

const scFilter = $('#sc-filter');
if (scFilter) scFilter.addEventListener('change', () => { PAGES.scenarios = 1; loadScenarios(); });
const scPersona = $('#sc-persona-filter');
if (scPersona) scPersona.addEventListener('change', () => { PAGES.scenarios = 1; loadScenarios(); });
const scSearch = $('#sc-search');
if (scSearch) scSearch.addEventListener('keydown', e => {
  if (e.key === 'Enter') { PAGES.scenarios = 1; loadScenarios(); }
});
