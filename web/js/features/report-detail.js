// 评估报告详情（卷级报告：逐场景成绩单，紧凑行防溢出）
import { esc } from '../core/dom.js';
import { api } from '../core/api.js';
import { modal } from '../core/modal.js';
import { toast } from '../core/toast.js';
import { registerAction } from '../core/actions.js';
import { F_CN, relTime } from '../core/labels.js';
import { getPassLine, getRubricDimName, loadRubricMeta } from '../core/meta.js';

async function openReportDetail(demandId) {
  try {
    await loadRubricMeta();
    const passLine = await getPassLine();
    const r = await api(`/api/reports?demand=${encodeURIComponent(demandId)}`);
    const rpt = r.report || {};
    // 逐场景紧凑行：场景+总分+分级一行，五维分与结论小字随行，不横向溢出
    const evRows = (rpt.scenario_evals || []).map(e => {
      const failedLv = (e.failure_levels || []);
      const lvName = failedLv.length ? failedLv.map(x => x + ' ' + (F_CN[x] || '')).join('、') : '';
      const conclusion = e.summary || (failedLv.length ? '失败打回' : '通过');
      const scoreText = Object.entries(e.scores || {}).map(([k, v]) => {
        const dimName = getRubricDimName(k);
        return `${dimName ? k + ' ' + esc(dimName) : k} ${esc(v)}`;
      }).join(' · ');
      return `<div style="padding:7px 0;border-bottom:1px solid var(--line)">
        <div style="display:flex;justify-content:space-between;align-items:baseline;gap:8px;flex-wrap:wrap">
          <a href="javascript:void(0)" style="color:var(--accent)" data-action="scenario:detail" data-scenario="${esc(e.scenario_id)}">${esc(e.scenario_id)}</a>
          <span><b style="color:${failedLv.length ? 'var(--warn)' : 'var(--accent)'}">${esc(e.total == null ? '—' : e.total)}</b>
          ${failedLv.length ? ` · <span style="color:var(--warn)">${esc(lvName)}</span>` : ' · <span style="color:var(--sub)">无失败</span>'}</span>
        </div>
        <div style="font-size:11.5px;color:var(--sub);margin-top:2px">${esc(e.total == null ? '—' : e.total)} / 及格线 ${esc(passLine == null ? '4.0' : passLine)} · ${esc(conclusion)}</div>
        <div style="font-size:11.5px;color:var(--sub);margin-top:1px">${scoreText}</div>
      </div>`;
    }).join('');
    const failed = (rpt.failed_scenarios || []);
    const legend = `<div style="margin-top:10px;font-size:11.5px;color:var(--sub);border-top:1px dashed var(--line);padding-top:6px">
      分级：F1 阻断 / F2 显著受损（打回级）· F3 体验瑕疵 / F4 潜在风险；五维：D1 可完成性 · D2 完成效率 · D3 容错与恢复 · D4 结果可信 · D5 心智负担；通过线：加权总分 ≥ ${esc(passLine == null ? '4.0' : passLine)} 且无 F1/F2</div>`;
    await modal(`评估报告 ${rpt.report_id || ''}`,
      `<table style="width:100%;font-size:13px">
        <tr><td style="width:88px;padding:4px 0;color:var(--muted)">需求卡</td><td>${esc(rpt.demand_id || '')}（场景集 ${esc(rpt.suite_id || '')}）</td></tr>
        <tr><td style="padding:4px 0;color:var(--muted)">评估结果</td><td><b style="color:${failed.length ? 'var(--warn)' : 'var(--accent)'}">均分 ${esc(rpt.avg_total == null ? '—' : rpt.avg_total)}</b> / 及格线 ${esc(passLine == null ? '4.0' : passLine)} · ${failed.length ? `<span style="color:var(--warn)">失败 ${esc(failed.length)} 个（${esc(failed.join('、'))}）</span>` : '全部通过'} · 共评估 ${esc((rpt.scenario_evals || []).length)} 个场景</td></tr>
        <tr><td style="padding:4px 0;color:var(--muted)">评估方</td><td>${esc(rpt.actor_name || rpt.actor || '—')}${rpt.actor_id ? ` · ${esc(rpt.actor_id)}` : ''} · ${rpt.evaluated_at ? `<span title="${esc(rpt.evaluated_at)}">${esc(relTime(rpt.evaluated_at))}</span>` : '—'}</td></tr>
        <tr><td style="padding:4px 0;vertical-align:top;color:var(--muted)">整卷结论</td><td>${esc(rpt.summary || '—')}</td></tr>
      </table>
      <div style="margin-top:10px"><b>逐场景成绩单</b></div>
      <div style="max-height:240px;overflow:auto">${evRows}</div>${legend}`,
      { okText: '关闭', noCancel: true, wide: true });
  } catch (e) {
    toast('读报告失败：' + e.message);
  }
}

registerAction('report:detail', d => openReportDetail(d.demand));
