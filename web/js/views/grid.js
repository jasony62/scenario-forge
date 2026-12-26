// 坐标网格面板：任务轴/画像/判据集初始化与网格渲染
import { $, esc } from '../core/dom.js';
import { api, apiPost } from '../core/api.js';
import { toast } from '../core/toast.js';
import { modal } from '../core/modal.js';
import { registerAction } from '../core/actions.js';
import { F_CN } from '../core/labels.js';
import { loadPersonaMeta, resetPersonaMeta, resetRubricMeta } from '../core/meta.js';

export function renderRubricList(rubrics) {
  const el = $('#rubric-body');
  if (!el) return;
  if (!rubrics || !rubrics.length) {
    el.innerHTML = `<div style="margin:8px 12px 10px;font-size:13px;color:var(--sub)">未初始化——判据集是评估打分的尺子，没有它评估回写会被拒。点上方「③ 初始化判据集」写入标准版 rubric-v1（幂等，改版开新版本不覆盖）。</div>`;
    return;
  }
  el.innerHTML = rubrics.map(r => {
    const dims = Object.entries(r.dimensions || {}).map(([id, d]) => `
      <tr><td><b>${esc(id)}</b></td><td>${esc(d.name || '')}</td>
      <td>${esc(String(Math.round((d.weight || 0) * 100)))}%</td>
      <td>${esc(d.question || '')}</td><td>${esc(d.method || '')}</td></tr>`).join('');
    const fl = Object.entries(r.failure_levels || {}).map(([id, f]) =>
      `<span style="display:inline-block;margin:2px 8px 2px 0;font-size:12px"><b>${esc(id)} ${esc(f.name || '')}</b>：${esc(f.action || '')}</span>`).join('');
    const pass = r.pass_rule || {};
    return `<div style="margin:8px 12px">
      <div style="font-size:13px"><b>${esc(r.version || '')}</b>${r.description ? ' · ' + esc(r.description) : ''}</div>
      <table style="width:100%;border-collapse:collapse;font-size:12.5px;margin:4px 0 6px">
        <tr style="border-top:1px solid var(--line)"><th style="text-align:left;padding:5px 10px">维度</th><th style="text-align:left;padding:5px 10px">名称</th><th style="text-align:left;padding:5px 10px">权重</th><th style="text-align:left;padding:5px 10px">判定问题</th><th style="text-align:left;padding:5px 10px">打分方法</th></tr>
        ${dims.replace(/<tr><td>/g, '<tr style="border-top:1px solid var(--line)"><td style="padding:5px 10px;vertical-align:top">').replace(/<td><b>/g, '<td style="padding:5px 10px;vertical-align:top"><b>')}
      </table>
      <div style="color:var(--sub)">失败分级：${fl}</div>
      <div style="color:var(--sub);margin-top:2px">通过规则：加权总分 ≥ ${esc(String(pass.min_total ?? '-'))}${(pass.forbidden_levels || []).length ? '，且无 ' + pass.forbidden_levels.map(x => x + (F_CN[x] ? ' ' + F_CN[x] : '')).join(' / ') : ''}${r.demote_rule ? '；降权规则：' + esc(r.demote_rule) : ''}</div>
    </div>`;
  }).join('');
}

export async function loadGrid() {
  const [grid, pm, rubrics] = await Promise.all([
    api('/api/grid'), loadPersonaMeta(true), api('/api/rubrics'),
  ]);
  const personas = pm.list;
  renderRubricList(rubrics.rubrics);

  // 常驻清单：任务轴（含权重）与画像（含锚点/负面属性），设轴前后均可见
  const axisRows = (grid.task_axis || []).map(t => `
    <tr><td><b>${esc(t.id)}</b></td><td>${esc(t.name)}</td>
    <td>权重 ${esc(String(t.weight))}（组卷配比）</td></tr>`).join('');
  $('#axis-list').innerHTML = `
    <div style="margin:8px 12px 4px;font-size:13px"><b>任务轴${(grid.task_axis || []).length ? '（' + grid.task_axis.length + ' 档）' : '：<span style="color:var(--sub)">未设置——点上方「设任务轴」</span>'}</b></div>
    ${axisRows ? `<table style="width:100%;border-collapse:collapse;font-size:12.5px;margin:2px 0 8px">
      ${axisRows.replace(/<tr>/g, '<tr style="border-top:1px solid var(--line)">').replace(/<td>/g, '<td style="padding:6px 10px;vertical-align:top">')}</table>` : ''}`;

  const personaRows = personas.map(p => `
    <tr><td><b>${esc(p.id)}</b></td><td>${esc(p.name || '')}</td>
    <td>锚点：${esc(p.anchor || '')}</td>
    <td>负面属性：${esc(p.negative || '无')}</td>
    <td style="white-space:nowrap"><button class="btn" style="padding:1px 8px;font-size:12px" data-action="persona:edit" data-persona="${esc(p.id)}">改</button>
        <button class="btn no" style="padding:1px 8px;font-size:12px;margin-left:4px" data-action="persona:delete" data-persona="${esc(p.id)}">删</button></td></tr>`).join('');
  $('#persona-list').innerHTML = `
    <div style="margin:8px 12px 4px;font-size:13px"><b>画像清单${personas.length ? '（' + personas.length + ' 个）' : '：<span style="color:var(--sub)">尚未添加——任务轴就绪后点「② ＋ 加画像」</span>'}</b></div>
    ${personaRows ? `<table style="width:100%;border-collapse:collapse;font-size:12.5px;margin:2px 0 10px">
      <tr style="border-top:1px solid var(--line)"><th style="text-align:left;padding:6px 10px">编号</th><th style="text-align:left;padding:6px 10px">名称</th><th style="text-align:left;padding:6px 10px">定义</th><th style="text-align:left;padding:6px 10px">负面属性</th><th style="text-align:left;padding:6px 10px">操作</th></tr>
      ${personaRows.replace(/<tr>/g, '<tr style="border-top:1px solid var(--line)">').replace(/<td>/g, '<td style="padding:6px 10px;vertical-align:top">').replace(/<td style="white-space:nowrap">/g, '<td style="padding:6px 10px;vertical-align:top;white-space:nowrap">')}
      </table>` : ''}`;

  const wrap = $('#grid-cells');
  const axisReady = (grid.task_axis || []).length > 0;
  const personaReady = (grid.persona_axis || []).length > 0;
  // 交互体现先后顺序：任务轴先行——未设轴时禁用加画像
  const addBtn = $('#persona-add-btn');
  addBtn.disabled = !axisReady;
  addBtn.title = axisReady ? '' : '请先「设任务轴」：画像格子必须挂在任务轴上，轴未定义时无法生成格子';
  // 引导区（轴/画像未就绪时按步显示）
  const guide = [];
  if (!axisReady) {
    guide.push('第 1 步 · <b>设任务轴</b>：点上方「① 设任务轴」逐档填写（如 T1 核心 权重5）。任务轴是网格横轴，画像只有挂在任务上才会生成格子。');
    if (personaReady) {
      guide.push(`已添加的画像 <b>${grid.persona_axis.length}</b> 个（设轴后自动逐格挂上，不会丢）：<b>${grid.persona_axis.map(esc).join('、')}</b>`);
    }
  } else if (!personaReady) {
    guide.push('第 1 步 · 任务轴已就绪（' + grid.task_axis.map(t => t.id + ' ' + t.name).join(' / ') + '）。');
    guide.push('第 2 步 · <b>加画像</b>：每添加一个画像，会按任务轴自动生成对应格子。');
  }
  if (guide.length) {
    wrap.innerHTML = `<div class="empty-note">${guide.join('<br><br>')}</div>`;
    return;
  }
  const cells = [];
  for (const persona of grid.persona_axis) {
    for (const t of grid.task_axis) {
      const key = `${persona}|${t.id}`;
      const ids = (grid.cells[key]) || [];
      cells.push(`<div class="cell${ids.length ? '' : ' empty'}">
        <div class="t">${esc(persona)} × ${esc(t.name)}</div>
        ${ids.length ? ids.map(i => `<span class="sc">${esc(i)}</span>`).join('') : '<span>空格子 · 待派生</span>'}
      </div>`);
    }
  }
  wrap.innerHTML = cells.join('');
}

// ---- 加画像（初始化类，直接写入）
async function openAddPersona() {
  const v = await modal('加画像',
    `<div>画像显示名：</div><input type="text" id="m-p-name" placeholder="如 新手用户">
     <div style="margin-top:10px">画像锚点描述：</div><input type="text" id="m-p-anchor" placeholder="如 第一次接触系统">
     <div style="margin-top:10px">负面属性（逗号分隔）：</div><input type="text" id="m-p-neg" placeholder="如 不懂术语,耐心有限">`,
    { okText: '添加', valueGetter: f => f, validate: f => {
        if (!f['m-p-name'].trim()) return '画像名不能为空';
        if (!f['m-p-anchor'].trim()) return '锚点描述不能为空';
        return '';
      } });
  if (!v) return;
  try {
    const r = await apiPost('/api/add-persona', {
      name: v['m-p-name'].trim(),
      anchor: v['m-p-anchor'].trim(),
      negative: v['m-p-neg'].trim(),
    });
    resetPersonaMeta();
    const grid = await api('/api/grid');
    if (!grid.task_axis.length) {
      toast(`画像已添加：${r.persona_id} ${r.name}；但任务轴未设置，网格不会显示——请点「设任务轴」`, 6000);
    } else {
      toast(`画像已添加：${r.persona_id} ${r.name}`);
    }
    loadGrid();
  } catch (e) { toast('添加失败：' + e.message); }
}

// ---- 设任务轴（逐档编辑，可增删档、可改 id）
const axisRowHtml = t => `
  <div class="axis-row" style="display:flex;gap:6px;align-items:center;margin:6px 0">
    <input type="text" class="ax-id" placeholder="T1" value="${esc(t.id)}" style="width:64px;padding:6px;font-size:13px;border:1px solid var(--line);border-radius:4px">
    <input type="text" class="ax-name" placeholder="档位名称，如 核心" value="${esc(t.name)}" style="flex:1;min-width:0;padding:6px;font-size:13px;border:1px solid var(--line);border-radius:4px">
    <input type="text" class="ax-w" placeholder="权重" value="${esc(String(t.weight))}" style="width:56px;padding:6px;font-size:13px;border:1px solid var(--line);border-radius:4px">
    <button class="btn no" title="删除此档" style="padding:4px 8px">✕</button>
  </div>`;

async function openSetAxis() {
  const cur = (await api('/api/grid')).task_axis;
  const collect = () => [...document.querySelectorAll('#modal-body .axis-row')].map(r => {
    const g = c => r.querySelector('.' + c).value.trim();
    return { id: g('ax-id'), name: g('ax-name'), w: g('ax-w') };
  });
  const initial = cur.length ? cur : [{ id: 'T1', name: '核心', weight: 5 }, { id: 'T2', name: '周边', weight: 3 }];
  const v = await modal('设任务轴（逐档编辑）',
    `<div style="font-size:12.5px;color:var(--sub);margin-bottom:6px">每一档是一类任务的重要度分层（核心/周边/边缘…），权重只用于组卷抽题配比。改完保存即重建网格；<b>删除某档时若仍有未淘汰场景挂在该档，会被拒绝</b>并通过提案方式告知要先迁场景。</div>
     <div id="ax-rows">${initial.map(axisRowHtml).join('')}</div>
     <button class="btn" id="ax-add" style="padding:4px 12px;font-size:12.5px;margin-top:2px">＋ 加一档</button>`,
    { okText: '保存',
      validate: () => {
        const rows = collect();
        if (!rows.length) return '至少保留一档';
        const ids = rows.map(r => r.id);
        if (ids.some(i => !/^T\d+$/.test(i))) return '档位 id：须为 T+数字（如 T1、T2）';
        if (new Set(ids).size !== ids.length) return '档位 id 不能重复';
        if (rows.some(r => !r.name)) return '档位名称：不能为空';
        if (rows.some(r => !/^\d+$/.test(r.w) || +r.w < 1)) return '权重：须为 ≥1 的整数';
        return '';
      },
      valueGetter: () => collect(),
      afterOpen: () => {
        const rowsEl = $('#ax-rows');
        const add = $('#ax-add');
        if (add) {
          add.onclick = () => {
            const n = rowsEl.querySelectorAll('.axis-row').length + 1;
            const tmp = document.createElement('div');
            tmp.innerHTML = axisRowHtml({ id: `T${n}`, name: '', weight: 3 }).trim();
            const row = tmp.firstElementChild;
            rowsEl.appendChild(row);
            const nameInput = row.querySelector('.ax-name');
            if (nameInput) nameInput.focus();
          };
        }
        if (rowsEl) {
          rowsEl.onclick = e => {
            const btn = e.target.closest('.axis-row .btn.no');
            if (!btn) return;
            if (rowsEl.querySelectorAll('.axis-row').length <= 1) { toast('至少保留一档'); return; }
            btn.closest('.axis-row').remove();
          };
        }
      },
    });
  if (!v) return;
  const tasks = v.map(r => `${r.id}:${r.name}:${r.w}`).join(',');
  try {
    await apiPost('/api/set-grid', { tasks });
    toast('任务轴已更新');
    loadGrid();
  } catch (e) { toast('更新失败：' + e.message, 5000); }
}

// ---- 画像改 / 删（更新走 update-persona，删除有锚定防护）
async function openEditPersona(pid) {
  const ps = await api('/api/personas');
  const p = (ps.personas || []).find(x => x.id === pid);
  if (!p) { toast('画像不存在（可能已删除）'); loadGrid(); return; }
  const f = await modal(`改画像 ${pid}`,
    `<div style="font-size:12.5px;color:var(--sub);margin-bottom:6px">改名会自动同步网格行；场景卡不动（锚定的是编号 ${esc(pid)}）。</div>
     <div>显示名：</div><input type="text" id="m-pe-name" value="${esc(p.name || '')}">
     <div style="margin-top:10px">锚点描述：</div><input type="text" id="m-pe-anchor" value="${esc(p.anchor || '')}">
     <div style="margin-top:10px">负面属性（逗号分隔）：</div><input type="text" id="m-pe-neg" value="${esc(p.negative && p.negative !== '无' ? p.negative : '')}" placeholder="如 不懂术语,耐心有限">`,
    { okText: '保存', valueGetter: fields => fields });
  if (!f) return;
  const body = { persona_id: pid };
  if (f['m-pe-name'].trim() !== (p.name || '')) body.name = f['m-pe-name'].trim();
  if (f['m-pe-anchor'].trim() !== (p.anchor || '')) body.anchor = f['m-pe-anchor'].trim();
  const negVal = f['m-pe-neg'].trim();
  const oldNeg = (p.negative === '无' || !p.negative) ? '' : p.negative;
  if (negVal !== oldNeg) body.negative = negVal;
  if (!body.name && !body.anchor && !('negative' in body)) { toast('没有改动'); return; }
  try {
    const r = await apiPost('/api/update-persona', body);
    resetPersonaMeta();
    toast(`画像已更新（${r.changed.join('、')}）`);
    loadGrid();
  } catch (e) { toast('更新失败：' + e.message, 5000); }
}

async function openDeletePersona(pid) {
  const ok = await modal(`删画像 ${pid}`,
    `<div>删除后画像文件与网格行一并移除；<b>若仍有未淘汰场景锚定此画像会被拒绝</b>（先迁场景或软淘汰）。</div>
     <div style="margin-top:8px;font-size:12.5px;color:var(--sub)">编号按剩余画像顺延分配；因删除要求无场景锚定，不存在悬空引用。</div>`,
    { okText: '删除', okClass: 'no' });
  if (!ok) return;
  try {
    await apiPost('/api/delete-persona', { persona_id: pid });
    resetPersonaMeta();
    toast('画像已删除');
    loadGrid();
  } catch (e) { toast('删除被拒：' + e.message, 6000); }
}

async function initRubric() {
  try {
    const r = await apiPost('/api/init-rubric', { version: 'rubric-v1' });
    resetRubricMeta();
    toast(r.created ? 'rubric-v1 已初始化（五个评分维度 D1–D5 入库）' : 'rubric-v1 已存在（改版不覆盖，新开 vX）');
    loadGrid();
  } catch (e) { toast('初始化失败：' + e.message); }
}

registerAction('grid:set-axis', openSetAxis);
registerAction('grid:add-persona', openAddPersona);
registerAction('grid:init-rubric', initRubric);
registerAction('persona:edit', d => openEditPersona(d.persona));
registerAction('persona:delete', d => openDeletePersona(d.persona));
