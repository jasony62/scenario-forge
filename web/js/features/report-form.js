// 界面评审：已交付的卡（评估表单 → 归档报告并自动结单，一屏一场景步进）
import { $, $$, esc } from '../core/dom.js';
import { api, apiPost } from '../core/api.js';
import { modal } from '../core/modal.js';
import { toast } from '../core/toast.js';
import { registerAction } from '../core/actions.js';
import { clearDraft, draftKey, loadDraft, saveDraft } from '../core/draft.js';
import { getPassLine, getRubricDims } from '../core/meta.js';
import { loadDemands } from '../views/demands.js';

async function openReportForm(demandId) {
  try {
    const dims = await getRubricDims();
    if (!dims.length) { toast('项目未初始化判据集，无法评审（先 init-rubric）', 5000); return; }
    // 取卡内场景清单（一卷一卡：逐场景评分）
    const detail = await api(`/api/demand-detail?demand=${encodeURIComponent(demandId)}`);
    const scenarios = (detail.demand && detail.demand.scenarios) || [];
    if (!scenarios.length) { toast('卡内无场景清单', 4000); return; }
    const passLine = await getPassLine();
    const pass = passLine == null ? 4.0 : passLine;
    const draft = loadDraft(draftKey('report', demandId)) || { i: 0, touched: {}, values: {} };
    // 步进状态：当前场景下标 + 每场景触碰标记（未触碰的五维不计入提交）
    let idx = Math.min(draft.i || 0, scenarios.length - 1);
    const touched = draft.touched || {};
    const values = draft.values || {};

    const sceneBlock = (s, i) => {
      const v = values[s.scenario_id] || {};
      const dimRows = dims.map(d => {
        const cur = v[d.id] != null ? v[d.id] : 3;
        return `<label>${esc(d.id)} ${esc(d.name)}
          <select data-dim="${esc(d.id)}" data-sid="${esc(s.scenario_id)}" aria-label="${esc(d.id)} ${esc(d.name)}">
            ${[1, 1.5, 2, 2.5, 3, 3.5, 4, 4.5, 5].map(x => `<option value="${x}"${x === cur ? ' selected' : ''}>${x}</option>`).join('')}
          </select></label>`;
      }).join('');
      return `<div class="rv-scene">
        <div class="rv-head"><b>${esc(s.scenario_id)}</b><span style="font-size:12px;color:var(--sub)">第 ${i + 1} / ${scenarios.length} 个</span></div>
        <div class="rv-task">${esc(s.task || '—')}</div>
        <div class="rv-meta">判据 ${esc(s.acceptance_ref || '—')}${(s.constraints || []).length ? ' · 约束：' + esc((s.constraints || []).join('；')) : ''}</div>
        <div class="rv-dims">${dimRows}</div>
        <div class="rv-total" data-total="${esc(s.scenario_id)}"></div>
        <div style="display:flex;gap:10px;align-items:center;margin-top:6px;flex-wrap:wrap">
          <label style="font-size:12px;color:var(--sub)">失败分级
            <select data-lv="${esc(s.scenario_id)}" aria-label="失败分级">
              ${['', 'F1', 'F2', 'F3', 'F4'].map(x => `<option value="${x}"${(v.lv || '') === x ? ' selected' : ''}>${x || '无'}</option>`).join('')}
            </select></label>
          <input type="text" data-fm="${esc(s.scenario_id)}" value="${esc(v.fm || '')}" placeholder="F1/F2 时填新失败模式（回流场景卡）"
            style="flex:1;min-width:200px;padding:5px 8px;font-size:12.5px;border:1px solid var(--line);border-radius:4px">
        </div>
      </div>`;
    };

    const result = await modal(`评审 · ${demandId}（${scenarios.length} 个场景，一屏一个）`,
      `<div style="margin-bottom:8px;color:var(--sub);font-size:12.5px">逐场景评分：默认 3 分为中值，<b>未改动的维度不计入总分</b>；五维全部未改动时该场景视为未评。总分按判据权重实时计算，及格线 ≥ ${esc(pass)} 且无 F1/F2。</div>
       <div id="rv-panels">${scenarios.map((s, i) => `<div data-panel="${i}" style="display:${i === idx ? 'block' : 'none'}">${sceneBlock(s, i)}</div>`).join('')}</div>
       <div style="display:flex;justify-content:space-between;align-items:center;margin-top:10px;gap:8px;flex-wrap:wrap">
         <button class="btn" id="rv-prev" ${idx === 0 ? 'disabled' : ''}>‹ 上一个</button>
         <span id="rv-progress" style="font-size:12.5px;color:var(--sub)"></span>
         <button class="btn" id="rv-next" ${idx === scenarios.length - 1 ? 'disabled' : ''}>下一个 ›</button>
       </div>
       <div style="margin-top:12px">卷级评估结论（必填）：</div>
       <input type="text" id="rpt-summary" value="${esc(draft.summary || '')}" placeholder="整卷结论：通过/打回及理由">
       <div style="margin-top:8px">评估方 <input type="text" id="rpt-actor" value="${esc((draft.actor || '') || 'eval-agent')}" style="padding:7px 10px;width:220px"></div>
       <div style="margin-top:6px;font-size:12px;color:var(--sub)">界面评审由人代答，评估方默认记 eval-agent，可改。</div>`,
      { okText: '提交评审', wide: true,
        validate: f => {
          const scored = scenarios.filter(s => touched[s.scenario_id]);
          if (!scored.length) return '每个场景至少改动一个维度分才能提交（当前无一场景已评分）';
          if (!(f['rpt-summary'] || '').trim()) return '卷级结论：请填写整卷评估结论';
          return '';
        },
        afterOpen: () => {
          const root = $('#modal-body');
          const panels = $('#rv-panels', root);
          const saveCurrentDraft = () => saveDraft(draftKey('report', demandId), {
            i: idx, touched, values,
            summary: ($('#rpt-summary', root) || {}).value || '',
            actor: ($('#rpt-actor', root) || {}).value || '',
          });
          const updateTotal = sid => {
            let total = 0, wsum = 0;
            $$(`[data-sid="${sid}"]`, root).forEach(sel => {
              const d = dims.find(x => x.id === sel.dataset.dim);
              if (d) { total += parseFloat(sel.value) * d.weight; wsum += d.weight; }
            });
            const el = $(`[data-total="${sid}"]`, root);
            if (el) el.textContent = wsum ? `已评维度加权总分 ${Math.round(total * 10) / 10}（全维权重下约 ${Math.round(total / wsum * 10) / 10}）` : '';
          };
          const refresh = () => {
            scenarios.forEach(s => updateTotal(s.scenario_id));
            const n = scenarios.filter(s => touched[s.scenario_id]).length;
            const pg = $('#rv-progress', root);
            if (pg) pg.textContent = `已评 ${n} / ${scenarios.length} 个场景`;
          };
          const goto = i => {
            idx = Math.max(0, Math.min(scenarios.length - 1, i));
            $$('[data-panel]', root).forEach(el => { el.style.display = +el.dataset.panel === idx ? 'block' : 'none'; });
            const pv = $('#rv-prev', root), nx = $('#rv-next', root);
            if (pv) pv.disabled = idx === 0;
            if (nx) nx.disabled = idx === scenarios.length - 1;
            refresh();
          };
          const onChange = e => {
            const el = e.target;
            const sid = el.dataset.sid || el.dataset.lv || el.dataset.fm;
            if (!sid) return;
            if (el.dataset.dim || el.dataset.lv) touched[sid] = true;
            const v2 = values[sid] || (values[sid] = {});
            if (el.dataset.dim) v2[el.dataset.dim] = parseFloat(el.value);
            if (el.dataset.lv) v2.lv = el.value;
            saveCurrentDraft();
            refresh();
          };
          const onInput = e => {
            if (!e.target.dataset.fm) return;
            const v2 = values[e.target.dataset.fm] || (values[e.target.dataset.fm] = {});
            v2.fm = e.target.value;
            saveCurrentDraft();
          };
          panels.addEventListener('change', onChange);
          panels.addEventListener('input', onInput);
          const pv = $('#rv-prev', root), nx = $('#rv-next', root);
          if (pv) pv.onclick = () => goto(idx - 1);
          if (nx) nx.onclick = () => goto(idx + 1);
          goto(idx);
          return () => {
            panels.removeEventListener('change', onChange);
            panels.removeEventListener('input', onInput);
          };
        },
        onSubmit: async f => {
          const scenario_evals = scenarios.filter(s => touched[s.scenario_id]).map(s => {
            const v = values[s.scenario_id] || {};
            const scores = {}; let total = 0;
            dims.forEach(d => {
              const val = v[d.id] != null ? v[d.id] : 3;
              scores[d.id] = val; total += val * d.weight;
            });
            const ev = { scenario_id: s.scenario_id, scores,
              total: Math.round(total * 10) / 10,
              failure_levels: v.lv ? [v.lv] : [],
              summary: '' };
            if ((v.lv === 'F1' || v.lv === 'F2') && (v.fm || '').trim())
              ev.new_failure_mode = v.fm.trim();
            return ev;
          });
          const evidence = { scenario_evals, summary: f['rpt-summary'].trim() };
          const actor = (f['rpt-actor'] || '').trim() || 'eval-agent';
          try {
            return await apiPost('/api/report', { demand_id: demandId, actor, evidence });
          } catch (e) {
            throw new Error('评审失败：' + e.message + '（评分与草稿已保留，可直接重试）');
          }
        } });
    if (!result) return;
    clearDraft(draftKey('report', demandId));
    toast(`评审已归档：${result.evaluated} 场景 · 均分 ${result.avg_total}（${result.report_id}），需求卡已置为已评估`);
    loadDemands();
  } catch (e) { toast('评审失败：' + e.message); }
}

registerAction('report:form', d => openReportForm(d.demand));
