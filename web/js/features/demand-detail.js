// 需求卡详情与删除（未流转直接删；已流转/有报告需知情确认，连带删除归档报告）
import { esc } from '../core/dom.js';
import { api, apiPost } from '../core/api.js';
import { modal, closeModal } from '../core/modal.js';
import { toast } from '../core/toast.js';
import { registerAction } from '../core/actions.js';
import { STATUS_CN, SUITE_CN } from '../core/labels.js';
import { loadDemands } from '../views/demands.js';

export async function openDemandDetail(dm) {
  try {
    const d = await api(`/api/demand-detail?demand=${encodeURIComponent(dm)}`);
    const c = d.demand || {};
    const rpt = d.report;
    const hist = (c.history || []).map(h =>
      `<li>${esc(h.ts)} · ${esc(STATUS_CN[h.from] || h.from)} → ${esc(STATUS_CN[h.to] || h.to)}（${esc(h.actor_name || h.actor)}${h.actor_id && h.actor_id !== 'admin' ? ' · ' + esc(h.actor_id) : ''}${h.via ? '，由' + esc(h.via === 'report' ? '评审报告' : '流转') + '触发' : ''}${h.run_id ? ' · run ' + esc(h.run_id) : ''}）</li>`).join('') || '<li>尚未流转（待开发领取）</li>';
    const evMap = {};
    (rpt && rpt.scenario_evals || []).forEach(e => { evMap[e.scenario_id] = e; });
    const rptHtml = rpt
      ? `<div class="row"><b>最新报告</b>均分 <b>${esc(rpt.avg_total == null ? '—' : rpt.avg_total)}</b> · 失败 ${esc((rpt.failed_scenarios || []).length)} 个 · 执行者 ${esc(rpt.actor_name || rpt.actor || '—')} · ${esc(rpt.evaluated_at || '')}${rpt.summary ? `<br><span style="color:var(--sub)">结论：${esc(rpt.summary)}</span>` : ''}</div>`
      : `<div class="row"><b>最新报告</b>尚未归档${c.status === 'delivered' ? '（已交付，可评审）' : ''}</div>`;
    const scenRows = (c.scenarios || []).map(s => {
      const e = evMap[s.scenario_id];
      const evHtml = e
        ? `<b style="color:${(e.failure_levels || []).length ? 'var(--warn)' : 'var(--accent)'}">${esc(e.total == null ? '—' : e.total)}</b> · ${esc((e.failure_levels || []).join('、') || '无失败')}`
        : '<span style="color:var(--sub)">未评估</span>';
      return `<tr>
        <td style="padding:5px 8px 5px 0"><a href="javascript:void(0)" style="color:var(--accent)" data-action="scenario:detail" data-scenario="${esc(s.scenario_id)}">${esc(s.scenario_id)}</a></td>
        <td style="padding:5px 8px 5px 0;font-size:12px">${esc(s.task || '—')}</td>
        <td style="padding:5px 8px 5px 0;font-size:12px;color:var(--sub)">${esc((s.constraints || []).join('；') || '—').slice(0, 40)}</td>
        <td style="padding:5px 8px 5px 0;font-size:12px;color:var(--sub)">${esc(s.acceptance_ref || '—')}</td>
        <td style="padding:5px 0">${evHtml}</td></tr>`;
    }).join('');
    await modal(`需求卡 ${dm} 详情`,
      `<div class="row"><b>状态</b>${esc(c.status)} ${esc(STATUS_CN[c.status] || '')}${d.suite_status ? ' · 场景集 ' + esc(SUITE_CN[d.suite_status] || d.suite_status) : ''}</div>
       <div class="row"><b>归属</b>场景集 ${esc(c.suite_id || '—')}（一卷一卡：本卡即整个场景集的迭代任务包，${esc((c.scenarios || []).length)} 个场景）</div>
       <div class="row"><b>派生时间</b>${esc(c.derived_at || '—')}</div>
       ${rptHtml}
       <div style="margin-top:10px"><b>场景清单与评估结果</b></div>
       <table style="width:100%;font-size:13px;border-collapse:collapse">
        <tr style="color:var(--muted)"><th style="text-align:left;padding:4px 8px 4px 0;border-bottom:1px solid var(--line)">场景</th><th style="text-align:left;padding:4px 8px;border-bottom:1px solid var(--line)">任务</th><th style="text-align:left;padding:4px 8px;border-bottom:1px solid var(--line)">验收约束</th><th style="text-align:left;padding:4px 8px;border-bottom:1px solid var(--line)">判据</th><th style="text-align:left;padding:4px 0;border-bottom:1px solid var(--line)">评估</th></tr>
        ${scenRows}
       </table>
       <div style="margin-top:10px"><b>状态流转历史</b></div>
       <ul style="font-size:12px;color:var(--sub);max-height:150px;overflow:auto;padding-left:16px">${hist}</ul>
       <div style="margin-top:12px;display:flex;justify-content:space-between;align-items:center;gap:10px">
         <div style="display:flex;gap:6px;flex-wrap:wrap">${nextSteps(c.status, dm)}</div>
         <a href="javascript:void(0)" style="color:var(--warn);font-size:13px" data-action="demand:delete-from-detail" data-demand="${esc(dm)}">删除此卡…</a>
       </div>`,
      { okText: '关闭', noCancel: true, wide: true });
  } catch (e) {
    toast('加载失败：' + e.message);
  }
}

export async function openDeleteDemand(dm) {
  try {
    const d = await api(`/api/demand-detail?demand=${encodeURIComponent(dm)}`);
    const c = d.demand || {};
    const status = c.status || 'derived';
    const hasRpt = !!d.report;
    const risky = status !== 'derived' || hasRpt;
    const warning = risky
      ? `<div style="margin-top:8px;color:var(--warn)">该卡已流转到「${esc(STATUS_CN[status] || status)}」${hasRpt ? '且已归档报告' : ''}，是结算链凭证；删除将连带删除归档报告且不可恢复。确需删除请在下面输入卡编号确认。</div>`
      : `<div style="margin-top:8px;color:var(--sub)">未流转（无人认领、无报告），删除不破坏结算链。</div>`;
    const out = await modal(`删除需求卡 ${dm}`,
      `<div>永久删除 <b>${esc(dm)}</b>（${esc((c.scenarios || []).length)} 个场景的迭代任务包${(c.scenarios || []).length ? '，如「' + esc(String((c.scenarios[0] || {}).task || '').slice(0, 24)) + '…」' : ''}）。${warning}</div>
       ${risky ? '<div style="margin-top:8px"><input type="text" id="del-confirm" placeholder="输入需求卡编号确认" style="width:100%"></div>' : ''}`,
      { okText: '永久删除', okClass: 'no',
        validate: f => !risky || f['del-confirm'] === dm ? '' : 'del-confirm：编号不一致',
        valueGetter: () => true });
    if (!out) return;
    const r = await apiPost('/api/delete-demand', { demand_id: dm, force: risky });
    toast(`已删除 ${dm}${r.report_deleted ? '（连带删除归档报告）' : ''}`);
    loadDemands();
  } catch (e) {
    toast('删除失败：' + e.message);
  }
}

registerAction('demand:detail', d => openDemandDetail(d.demand));
registerAction('demand:delete', d => openDeleteDemand(d.demand));
registerAction('demand:delete-from-detail', d => {
  closeModal();
  return openDeleteDemand(d.demand);
});

// 状态流转（人可在控制台代执行）：一次只前进一站，actor 必填
const NEXT = {
  derived: { to: 'claimed', label: '标记开发已领取' },
  claimed: { to: 'delivered', label: '标记已交付（可评审）' },
  delivered: { to: 'evaluated', label: '标记评估完成' },
};
function nextSteps(status, dm) {
  const n = NEXT[status];
  if (!n) return '<span style="color:var(--sub);font-size:12px">已到终态（评估完成），无可流转</span>';
  return `<button class="btn" data-action="demand:status" data-demand="${esc(dm)}" data-to="${esc(n.to)}" data-label="${esc(n.label)}">${esc(n.label)} →</button>
    <span style="color:var(--sub);font-size:12px;align-self:center">状态单向：已派生 → 已领取 → 已交付 → 已评估；不可回退</span>`;
}

registerAction('demand:status', async d => {
  const actor = await modal(`流转 ${d.demand} → ${STATUS_CN[d.to] || d.to}`,
    `<div>把需求卡 <b>${esc(d.demand)}</b> 推进到「${esc(STATUS_CN[d.to] || d.to)}」。状态单向不可回退，推进后记入卡内历史与台账。</div>
     <div style="margin-top:8px">执行者 actor（记入台账，缺省 human(console)）：</div>
     <input type="text" id="ds-actor" value="human(console)">`,
    { okText: '确认流转',
      onSubmit: async fields => apiPost('/api/demand-status', {
        demand_id: d.demand, to: d.to, actor: (fields['ds-actor'] || '').trim() || 'human(console)' }) });
  if (!actor) return;
  closeModal();
  toast(`已流转：${d.demand} → ${STATUS_CN[d.to] || d.to}`);
  loadDemands();
  openDemandDetail(d.demand);
});
