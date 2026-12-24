// 人的场景增删改：统一走提案线（批准后生效，与智能体同规矩）
import { $, esc } from '../core/dom.js';
import { api, apiPost } from '../core/api.js';
import { modal, collectModalFields, closeModal } from '../core/modal.js';
import { toast, toastHtml } from '../core/toast.js';
import { registerAction } from '../core/actions.js';
import { clearDraft, draftKey, loadDraft, saveDraft } from '../core/draft.js';
import { navigateTo } from '../core/router.js';
import { STATUS_CN } from '../core/labels.js';
import { fetchAllPaged } from '../core/pagination.js';
import { loadScenarios } from '../views/scenarios.js';

function notifyProposal(text) {
  const link = `<a href="javascript:void(0)" data-action="scenario:goto-pending">去「待审变更 → 待审」→</a>`;
  toastHtml(`${esc(text)}${link}`, 8000);
}

export async function openScenarioNew() {
  // 先拉数据源（画像/任务轴/判据）再开表单
  const [grid, personas, rubrics, allScenarios] = await Promise.all([
    api('/api/grid'), api('/api/personas'), api('/api/rubrics'),
    fetchAllPaged((limit, offset) => api(`/api/scenarios?limit=${limit}&offset=${offset}`),
      j => j.scenarios || [], 500),
  ]);
  const sj = { scenarios: allScenarios };
  const personaOpts = (personas.personas || []).map(p =>
    `<option value="${esc(p.id)}">${esc(p.id)} ${esc(p.name || '')}</option>`).join('')
    || `<option value="">（无画像——先去网格页添加）</option>`;
  const axisOpts = grid.task_axis.map(t =>
    `<option value="${esc(t.id)}">${esc(t.id)} ${esc(t.name)}</option>`).join('');
  // 判据下拉：从 API 实时读维度，不再手输 编本#维度
  const rubricOpts = rubrics.rubrics.flatMap(r =>
    Object.entries(r.dimensions || {}).map(([dim, d]) =>
      `<option value="${esc(r.version)}#${esc(dim)}">${esc(dim)} ${esc(d.name || '')}——${esc(d.method || '')}</option>`)).join('')
    || `<option value="">（未初始化判据集——先去网格页点「③ 初始化判据集」）</option>`;
  // 维度详情表（随下拉选择联动显示，内嵌在表单内，不开新弹窗）
  const dimGuide = rubrics.rubrics.flatMap(r =>
    Object.entries(r.dimensions || {}).map(([dim, d]) =>
      `<tr data-ref="${esc(r.version)}#${esc(dim)}"><td><b>${esc(dim)}</b> ${esc(d.name || '')}</td><td>${esc(d.question || '')}</td><td style="color:var(--sub)">${esc(d.method || '')}</td></tr>`)).join('');
  // 编号预填：取全量 id 里最大的 SC-NNN + 1（id 永不复用，系统发号免撞号；可手动改）
  const nums = (sj.scenarios || []).map(s => (s.id || '').match(/^SC-(\d{3})$/)).filter(Boolean).map(m => +m[1]);
  const nextId = nums.length ? 'SC-' + String(Math.max(...nums) + 1).padStart(3, '0') : 'SC-001';
  const draft = loadDraft(draftKey('new-scenario', nextId));
  const out = await modal('提新场景（提案）',
    `<div>七字段场景卡，提交后进入待审区，批准后入库：</div>
     <div style="margin-top:8px">场景 id（SC-NNN，已预填下一个可用号，撞号时请换号）：</div><input type="text" id="m-s-id" value="${esc(draft ? (draft['m-s-id'] || nextId) : nextId)}">
     <div style="margin-top:8px">画像锚点：</div>
     <select id="m-s-persona" style="width:100%;padding:7px;font-size:13px;border:1px solid var(--line);border-radius:4px;background:#fff">${personaOpts}</select>
     <div style="margin-top:8px">任务轴：</div>
     <select id="m-s-taskaxis" style="width:100%;padding:7px;font-size:13px;border:1px solid var(--line);border-radius:4px;background:#fff">${axisOpts}</select>
     <div style="margin-top:8px">任务（只写目标与约束，不出现功能名）：</div><input type="text" id="m-s-task" ${draft ? `value="${esc(draft['m-s-task'] || '')}"` : ''}>
     <div style="margin-top:8px">预期结果（可判定）：</div><input type="text" id="m-s-outcome" ${draft ? `value="${esc(draft['m-s-outcome'] || '')}"` : ''}>
     <div style="margin-top:8px">预判失败模式（逗号分隔）：</div><input type="text" id="m-s-fm" ${draft ? `value="${esc(draft['m-s-fm'] || '')}"` : ''}>
     <div style="margin-top:8px">判据引用（评估打分锚定哪一维）：</div>
     <select id="m-s-ref" style="width:100%;padding:7px;font-size:13px;border:1px solid var(--line);border-radius:4px;background:#fff">${rubricOpts}</select>
     <details id="m-s-rubric-guide" style="margin-top:6px;border:1px dashed var(--line);border-radius:6px">
       <summary style="padding:6px 10px;cursor:pointer;font-size:12.5px;color:var(--sub)">怎么打分？展开看判定问题与打分方法</summary>
       <table style="width:100%;border-collapse:collapse;font-size:12px" class="dim-guide-table">
         <tr><th style="text-align:left;padding:5px 8px;border-top:1px solid var(--line)">维度</th><th style="text-align:left;padding:5px 8px;border-top:1px solid var(--line)">判定问题</th><th style="text-align:left;padding:5px 8px;border-top:1px solid var(--line)">打分方法</th></tr>
         ${dimGuide.replace(/<tr>/g, '<tr style="border-top:1px solid var(--line)">').replace(/<td>/g, '<td style="padding:5px 8px;vertical-align:top">')}
       </table>
     </details>
     <div style="margin-top:8px">提案理由：</div><input type="text" id="m-s-reason" ${draft ? `value="${esc(draft['m-s-reason'] || '')}"` : ''}>`,
    { okText: '提交提案', wide: true,
      validate: f => {
        const g = k => (f[k] || '').trim();
        if (!/^SC-\d{3}$/.test(g('m-s-id'))) return 'id：须为 SC-NNN 三位编号（如 SC-101；id 永不复用）';
        if (!g('m-s-task')) return '任务：不能为空（只写目标与约束，不出现功能名）';
        if (!g('m-s-outcome')) return '预期结果：不能为空（用户视角可判定的成功样子）';
        if (!g('m-s-fm')) return '失败模式：不能为空（至少 1 条，逗号分隔预判卡点）';
        if (!g('m-s-ref') || !g('m-s-ref').includes('#')) return '判据引用：请从下拉框选择（未初始化则先去网格页初始化判据集）';
        if ((sj.scenarios || []).some(x => x.id === g('m-s-id'))) return 'id：该编号已存在，请换一个（id 永不复用）';
        return '';
      },
      afterOpen: () => {
        // 草稿恢复 select 值 + 每次输入存草稿（刷新/失败后不焚稿）
        if (draft) {
          const sp = $('#modal-body #m-s-persona'); if (sp && draft['m-s-persona']) sp.value = draft['m-s-persona'];
          const sa = $('#modal-body #m-s-taskaxis'); if (sa && draft['m-s-taskaxis']) sa.value = draft['m-s-taskaxis'];
          const sr = $('#modal-body #m-s-ref'); if (sr && draft['m-s-ref']) sr.value = draft['m-s-ref'];
        }
        const bodyEl = $('#modal-body');
        const onInput = () => {
          const dk = draftKey('new-scenario', $('#m-s-id') ? $('#m-s-id').value.trim() : nextId);
          saveDraft(dk, collectModalFields());
        };
        bodyEl.addEventListener('input', onInput);
        return () => bodyEl.removeEventListener('input', onInput);
      },
      onSubmit: async f => {
        const idVal = f['m-s-id'].trim();
        const payload = {
          op: 'new_scenario', proposed_by: 'human(console)', reason: f['m-s-reason'].trim(),
          scenario: {
            id: idVal,
            persona_anchor: f['m-s-persona'],
            task: f['m-s-task'].trim(),
            expected_outcome: f['m-s-outcome'].trim(),
            failure_modes: f['m-s-fm'].split(/[，,]/).map(x => x.trim()).filter(Boolean),
            acceptance_ref: f['m-s-ref'].trim(),
            status: 'candidate',
            task_axis: f['m-s-taskaxis'],
          },
        };
        try {
          const r = await apiPost('/api/propose', payload);
          return { r, idVal };
        } catch (e) {
          loadScenarios();
          throw new Error('提案失败：' + e.message + '（输入已保留，可直接重试）');
        }
      } });
  if (!out) return;
  clearDraft(draftKey('new-scenario', out.idVal));
  notifyProposal(`提案已提交：${out.r.pr_id}，批准前不会入库`);
  loadScenarios();
  navigateTo('pending');
}

export async function openScenarioEdit(sid) {
  // 取卡全量（list 不含预期结果/失败模式），用于回填原值
  let d;
  try {
    d = await api(`/api/scenario-detail?scenario=${encodeURIComponent(sid)}`);
  } catch (e) {
    toast(e.message || '加载场景失败');
    return;
  }
  const s = d.scenario || {};
  const draft = loadDraft(draftKey('edit-scenario', sid));
  const dv = k => (draft && draft[k] != null ? draft[k] : '');
  const curStatus = s.status || '';
  const isDeprecated = curStatus === 'deprecated';
  let wantDeprecate = false;
  const out = await modal(`改场景 ${sid}（提案）`,
    `<div>可改：任务、预期结果、追加失败模式（id 与状态不可改，状态走专门提案）；原值已回填，不动的字段留原样即视为不改：</div>
     <div style="margin-top:8px">任务：</div><input type="text" id="m-e-task" value="${esc(dv('m-e-task') || s.task || '')}">
     <div style="margin-top:8px">预期结果：</div><input type="text" id="m-e-outcome" value="${esc(dv('m-e-outcome') || s.expected_outcome || '')}">
     <div style="margin-top:8px">追加失败模式（逗号分隔，只增不覆盖）：</div><input type="text" id="m-e-fm" value="${esc(dv('m-e-fm'))}" placeholder="留空则不追加">
     <div style="margin-top:8px">提案理由：</div><input type="text" id="m-e-reason" value="${esc(dv('m-e-reason'))}">
     <div style="margin-top:12px;padding-top:8px;border-top:1px dashed var(--line);font-size:12.5px;color:var(--sub)">
       只读状态：<span class="badge ${esc(curStatus)}">${esc(STATUS_CN[curStatus] || curStatus || '—')}</span>${isDeprecated
          ? '（终态，契约不支持恢复）'
          : `<a href="javascript:void(0)" id="m-e-deprecate-link" style="color:var(--accent);margin-left:8px">申请淘汰 →</a>`}
     </div>`,
    { okText: '提交提案',
      validate: f => (f['m-e-task'].trim() || f['m-e-outcome'].trim() || f['m-e-fm'].trim())
        ? '' : '至少填写一项修改（任务 / 预期结果 / 追加失败模式）',
      afterOpen: () => {
        const bodyEl = $('#modal-body');
        const onInput = () => saveDraft(draftKey('edit-scenario', sid), collectModalFields());
        bodyEl.addEventListener('input', onInput);
        const depLink = $('#m-e-deprecate-link');
        const onDep = e => {
          e.preventDefault();
          wantDeprecate = true;
          closeModal();
        };
        if (depLink) depLink.addEventListener('click', onDep);
        return () => {
          bodyEl.removeEventListener('input', onInput);
          if (depLink) depLink.removeEventListener('click', onDep);
        };
      },
      onSubmit: async f => {
        const changes = {};
        if (f['m-e-task'].trim() && f['m-e-task'].trim() !== (s.task || '')) changes.task = f['m-e-task'].trim();
        if (f['m-e-outcome'].trim() && f['m-e-outcome'].trim() !== (s.expected_outcome || '')) changes.expected_outcome = f['m-e-outcome'].trim();
        const fmNew = f['m-e-fm'].split(/[，,]/).map(x => x.trim()).filter(Boolean);
        if (!Object.keys(changes).length && !fmNew.length) throw new Error('内容与原值一致，无需提交');
        const reason = f['m-e-reason'].trim();
        try {
          let r2 = null;
          if (fmNew.length) {
            for (const fm of fmNew) {
              await apiPost('/api/propose', {
                op: 'append_failure_mode', scenario_id: sid, failure_mode: fm,
                evidence_ref: 'console', reason: reason || '界面追加失败模式',
                proposed_by: 'human(console)',
              });
            }
          }
          if (Object.keys(changes).length) {
            r2 = await apiPost('/api/propose', {
              op: 'update_scenario', scenario_id: sid, changes,
              reason: reason || '界面改场景', proposed_by: 'human(console)',
            });
          }
          return { r2, fmNew };
        } catch (e) {
          throw new Error('提案失败：' + e.message + '（输入已保留，可直接重试）');
        }
      } });
  if (!out) {
    if (wantDeprecate) openScenarioDeprecate(sid);
    return;
  }
  clearDraft(draftKey('edit-scenario', sid));
  if (out.r2) {
    notifyProposal(`修改提案已提交：${out.r2.pr_id}${out.fmNew.length ? '（另含失败模式追加提案 ' + out.fmNew.length + ' 条）' : ''}`);
  } else {
    toast(`失败模式追加提案已提交 ${out.fmNew.length} 条，已切到「待审变更」页`);
  }
  loadScenarios();
  navigateTo('pending');
}

export async function openScenarioDelete(sid) {
  const ok = await modal(`删场景 ${sid}（提案）`,
    `<div>删除提案：批准后物理删除文件、网格除名、快照入台账、<b>id 永不复用</b>。<br>被未关闭场景集引用的场景会拒删（软淘汰请走「淘」按钮发起 deprecate 提案）。</div>
     <div style="margin-top:8px">删除理由：</div><input type="text" id="m-d-reason">`,
    { okText: '提交提案', okClass: 'no',
      validate: f => f['m-d-reason'].trim() ? '' : '删除必须填写理由',
      onSubmit: async f => {
        try {
          return await apiPost('/api/propose', {
            op: 'delete_scenario', scenario_id: sid,
            reason: f['m-d-reason'].trim(), proposed_by: 'human(console)',
          });
        } catch (e) {
          throw new Error('提案失败：' + e.message + '（理由已保留，可直接重试）');
        }
      } });
  if (!ok) return;
  notifyProposal(`删除提案已提交：${ok.pr_id}，批准后物理删除`);
  loadScenarios();
  navigateTo('pending');
}

export async function openScenarioDeprecate(sid) {
  const out = await modal(`淘场景 ${sid}（提案）`,
    `<div>软淘汰：状态置 deprecated，保留可查、不可组卷；所属网格格子将出现空格子（进入派生任务清单）。</div>
     <div style="margin-top:8px">淘汰理由（必填）：</div><input type="text" id="m-dep-reason" placeholder="淘汰理由：如判分口径问题长期未修复，暂淘汰，待新场景替代">`,
    { okText: '提交提案',
      validate: f => f['m-dep-reason'].trim() ? '' : '淘汰理由：必填（避免台账无理由记录）',
      onSubmit: async f => {
        try {
          return await apiPost('/api/propose', {
            op: 'deprecate', scenario_id: sid,
            reason: f['m-dep-reason'].trim(), proposed_by: 'human(console)',
          });
        } catch (e) {
          throw new Error('提案失败：' + e.message + '（理由已保留，可直接重试）');
        }
      } });
  if (!out) return;
  notifyProposal(`淘汰提案已提交：${out.pr_id}，等待人审批准`);
  loadScenarios();
  navigateTo('pending', { params: { sub: 'pending' } });
}

registerAction('scenario:new', openScenarioNew);
registerAction('scenario:edit', d => openScenarioEdit(d.scenario));
registerAction('scenario:deprecate', d => openScenarioDeprecate(d.scenario));
registerAction('scenario:delete', d => openScenarioDelete(d.scenario));
registerAction('scenario:goto-pending', () => navigateTo('pending', { params: { sub: 'pending' } }));
