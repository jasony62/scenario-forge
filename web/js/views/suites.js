// 场景集面板：列表（服务端分页）、规则组卷、自选组卷、关轮、派生需求卡
import { $, esc } from '../core/dom.js';
import { api, apiPost } from '../core/api.js';
import { modal } from '../core/modal.js';
import { toast, toastHtml } from '../core/toast.js';
import { registerAction } from '../core/actions.js';
import { STATUS_CN, SUITE_CN } from '../core/labels.js';
import { navigateTo } from '../core/router.js';
import { PAGE_SIZE, paginate, fetchPage, fetchAllPaged } from '../core/pagination.js';
import { loadBench } from './bench.js';

export async function loadSuites() {
  loadBench();   // 标尺卷段与本段并行加载，互不阻塞
  const [s, page] = await Promise.all([
    api('/api/stats'),
    fetchPage('suites', PAGE_SIZE, j => j.total, (pg, offset) =>
      api(`/api/suites?limit=${PAGE_SIZE}&offset=${offset}`)),
  ]);
  const wrap = $('#suite-list');
  const btn = $('#suite-build');
  const activeCount = s.status_distribution.active ?? 0;
  btn.disabled = activeCount === 0;
  btn.title = activeCount === 0 ? '活库无活跃场景，无可组之卷（先提场景并批准）' : '';
  const j = page.res;
  const renderRows = list => `<table><tr><th>场景集</th><th>状态</th><th>场景数</th><th>操作</th></tr>` +
    list.map(x => `<tr><td>${esc(x.suite_id)}</td>
      <td style="white-space:nowrap"><span class="badge ${esc(x.status)}" title="${esc(x.status)}">${esc(SUITE_CN[x.status] || x.status)}</span></td>
      <td style="white-space:nowrap">${esc(x.members)}${x.members === 0 ? '（空卷）' : ''}</td>
      <td style="white-space:nowrap">${x.members === 0 ? '<span style="color:var(--sub);font-size:12px">无场景</span>' : `<button class="btn" style="padding:3px 10px" data-action="suite:detail" data-suite="${esc(x.suite_id)}">看场景</button>`}
        ${x.status !== 'closed' && x.members > 0 ? `<button class="btn" style="padding:3px 10px;margin-left:4px" data-action="suite:close" data-suite="${esc(x.suite_id)}">关闭本轮</button>` : ''}</td></tr>`).join('') + '</table>';
  paginate({ mode: 'server', items: j.suites || [], pageKey: 'suites', limit: PAGE_SIZE,
    total: page.total, render: renderRows, wrap,
    emptyHtml: `<div class="empty-note">尚无场景集。有活跃场景后点上方按钮按组卷规则生成。</div>`,
    onPageChange: () => loadSuites() });
}

async function openBuildSuite() {
  // 组卷预览：活跃场景分布 + 各画像保底（每画像≥2）预检，确认后才生成（生成即冻结）
  try {
    const [acts, pj] = await Promise.all([
      fetchAllPaged((limit, offset) =>
        api(`/api/scenarios?status=active&limit=${limit}&offset=${offset}`),
        j => j.scenarios || [], 500),
      api('/api/personas')]);
    if (!acts.length) { toast('没有活跃场景可组（先提场景并批准）', 5000); return; }
    const byPersona = {};
    acts.forEach(s => { byPersona[s.persona_anchor] = (byPersona[s.persona_anchor] || 0) + 1; });
    const personaRows = (pj.personas || []).map(p => {
      const n = byPersona[p.id] || 0;
      const short = n < 2;
      return `<div style="display:flex;gap:8px;align-items:baseline">
        <span style="min-width:10em">${esc(p.id)} ${esc(p.name || '')}</span>
        <span style="color:${short ? 'var(--warn)' : 'var(--sub)'}">${n} 条活跃场景${short ? '——保底需 2 条，本轮该画像覆盖将不足' : ''}</span></div>`;
    }).join('');
    const ok = await modal('组卷预览与确认',
      `<div>本次将从 <b>${acts.length}</b> 条活跃场景中，按规则抽取生成新的场景集：<br>
       <span style="color:var(--sub);font-size:12.5px">失败优先（近轮 F1/F2 必入）→ 画像保底（每画像 ≥2 条）→ 任务轴权重配比 → 封顶 12 条</span></div>
       <div style="margin-top:10px"><b>画像分布预检</b></div>
       <div style="margin:6px 0 2px;font-size:13px">${personaRows}</div>
       <div style="margin-top:10px;color:var(--sub);font-size:12.5px">⚠️ 生成后场景集冻结（收录不变），状态变为「已组卷」；派生需求卡后变「已消费」。</div>`,
      { okText: '确认组卷' });
    if (!ok) return;
    const r = await apiPost('/api/build-suite', {});
    if (r.members === 0) {
      toast('没有活跃场景可组，未生成场景集（提场景并批准后重试）', 6000);
    } else if (r.persona_unmet && r.persona_unmet.length) {
      toast(`组卷完成：${r.suite_id}（${r.members} 条）——画像 ${r.persona_unmet.join('、')} 活跃场景不足 2 条未满足保底，可在坐标网格对应空格补提场景`, 7000);
    } else {
      toast(`组卷完成：${r.suite_id}（${r.members} 条，画像保底全部满足）`);
    }
    loadSuites();
  } catch (e) {
    const ex = e.details && e.details.existing_suite_id;
    if (e.httpStatus === 409 && ex) {
      toastHtml(`未生成新卷：存在未关闭的等价场景集 <b>${esc(ex)}</b>（状态 ${esc((e.details && e.details.existing_status) || '')}）。` +
        `<a href="javascript:void(0)" data-action="suite:detail" data-suite="${esc(ex)}">查看既有场景集 →</a>`, 8000);
      loadSuites();
    } else {
      toast('组卷失败：' + e.message);
    }
  }
}

async function openCustomSuite() {
  // 自选组卷（人工特卷）：勾选场景清单 → 确认成卷（不经规则；与规则卷同构）
  try {
    const [all, pj] = await Promise.all([
      fetchAllPaged((limit, offset) =>
        api(`/api/scenarios?limit=${limit}&offset=${offset}`),
        j => j.scenarios || [], 500),
      api('/api/personas')]);
    const usable = all.filter(s => s.status !== 'deprecated');
    if (!usable.length) { toast('没有可选场景（先提场景并批准入库）', 5000); return; }
    const pname = id => { const p = (pj.personas || []).find(x => x.id === id); return p ? p.name || p.id : id; };
    const rows = usable.map(s => `
      <label style="display:flex;align-items:flex-start;gap:6px;padding:3px 0;cursor:pointer;font-weight:normal">
        <input type="checkbox" class="cs-pick" value="${esc(s.id)}" style="margin-top:3px">
        <span style="font-size:12.5px"><b>${esc(s.id)}</b>
          <span class="badge ${esc(s.status)}" title="${esc(s.status)}" style="font-size:10px">${esc(STATUS_CN[s.status] || s.status)}</span>
          <span style="color:var(--sub)">${esc(pname(s.persona_anchor))} · ${esc(String(s.task || '').slice(0, 30))}</span></span>
      </label>`).join('');
    const out = await modal('自选组卷（人工特卷）',
      `<div>勾选要考查的场景（默认不选；淘汰场景不可选；非活跃场景入选会标注）：</div>
       <div style="max-height:260px;overflow:auto;border:1px dashed var(--line);border-radius:6px;padding:6px 10px;margin-top:8px">${rows}</div>
       <div style="margin-top:8px">特卷说明（可选）：</div><input type="text" id="cs-note" placeholder="如：专项复测 SC-002 的恢复路径">`,
      { okText: '生成特卷', wide: true,
        onSubmit: (() => {
          let confirmedPick = '';
          return async () => {
            const picked = [...document.querySelectorAll('.cs-pick:checked')].map(c => c.value);
            if (!picked.length) throw new Error('未勾选任何场景（勾选要考查的场景后再生成）');
            const note = ($('#cs-note') && $('#cs-note').value.trim()) || '';
            const pickKey = picked.slice().sort().join(',');
            try {
              return await apiPost('/api/custom-suite', {
                scenario_ids: picked, note, confirm: confirmedPick === pickKey });
            } catch (e) {
              const d = e.details || {};
              if (e.httpStatus === 409 && d.confirm_required) {
                confirmedPick = pickKey;
                throw new Error(`30 分钟内已组过相同成员的特卷 ${d.existing_suite_id || ''}，如确需再组一卷，请再次点击「生成特卷」确认继续（勾选已保留）`);
              }
              throw new Error('自选组卷失败：' + e.message + '（勾选已保留，可直接重试）');
            }
          };
        })() });
    if (!out) return;
    toast(`特卷已生成：${out.suite_id}（${out.members} 条${(out.non_active || []).length ? '；含非活跃 ' + out.non_active.join('、') : ''}）`);
    loadSuites();
  } catch (e) { toast('自选组卷失败：' + e.message); }
}

async function openCloseSuite(sid) {
  // 关轮（界面入口：确认后 POST close-suite；关轮后卷解冻、结论回写成员）
  const f = await modal(`关闭本轮 ${sid}`,
    `<div>把场景集 <b>${esc(sid)}</b> 置为已关轮：各成员回写最近评估结论，本轮结束。<br>关轮后场景可删除/迁移，场景集不可再派生。</div>
     <div style="margin-top:8px">关轮说明（可选）：</div><input type="text" id="suite-note" placeholder="如：第一轮迭代完成">`,
    { okText: '确认关轮', valueGetter: fields => fields });
  if (!f) return;
  try {
    const r = await apiPost('/api/close-suite', {
      suite_id: sid,
      note: (f['suite-note'] && f['suite-note'].trim()) || '控制台关轮',
    });
    toast(`已关轮：${sid}（通过 ${r.passed}/${r.members}）`);
    loadSuites();
  } catch (e) { toast('关轮失败：' + e.message); }
}

async function openDerive() {
  // 派生（需求发生卡消费入口；可选任意未关闭场景集；后端已按 suite_id 倒序）
  const fetchStatus = st => fetchAllPaged((limit, offset) =>
    api(`/api/suites?status=${st}&limit=${limit}&offset=${offset}`),
    j => j.suites || [], 500);
  const [built, consumed] = await Promise.all([fetchStatus('built'), fetchStatus('consumed')]);
  const candidates = [...built, ...consumed]
    .sort((a, b) => String(b.suite_id || '').localeCompare(String(a.suite_id || '')));
  if (!candidates.length) { toast('没有可派生的场景集（先组卷；已关闭的场景集不可再派生）', 5000); return; }
  const picked = await modal('派生需求卡',
    `<div style="margin-bottom:8px">选择要消费的场景集（派生后场景集状态变为已消费，收录场景冻结；需求卡建成后归属不可改）：</div>
     <select id="suite-pick" style="width:100%;padding:7px 10px;font-size:13px">
     ${candidates.map(x => `<option value="${esc(x.suite_id)}"${x === candidates[0] ? ' selected' : ''}>${esc(x.suite_id)}（${esc(SUITE_CN[x.status] || x.status)}，${x.members} 条）</option>`).join('')}
     </select>`,
    { okText: '派生', valueGetter: f => f['suite-pick'] });
  if (!picked) return;
  try {
    const r = await apiPost('/api/derive', { suite_id: picked });
    toast(`已派生需求卡 ${r.demands[0]}（${r.scenarios} 个场景）`);
    navigateTo('demands');
  } catch (e) { toast('派生失败：' + e.message); }
}

registerAction('suite:build', openBuildSuite);
registerAction('suite:custom', openCustomSuite);
registerAction('suite:close', d => openCloseSuite(d.suite));
registerAction('suite:derive', openDerive);
