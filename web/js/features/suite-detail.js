// 场景集详情弹窗：成员场景与入选原因
import { esc } from '../core/dom.js';
import { api } from '../core/api.js';
import { modal } from '../core/modal.js';
import { toast } from '../core/toast.js';
import { registerAction } from '../core/actions.js';

export async function openSuiteDetail(sid) {
  try {
    const d = await api(`/api/suite-detail?suite=${encodeURIComponent(sid)}`);
    const REASON_CN = { failure_priority: '失败优先', axis_quota: '轴配比' };
    const rows = (d.members || []).map(m => {
      let reason = m.selection_reason || '';
      if (reason.startsWith('persona_coverage:')) reason = '画像覆盖 · ' + reason.split(':')[1];
      else if (REASON_CN[reason]) reason = REASON_CN[reason];
      return `<li><a href="javascript:void(0)" style="color:var(--accent)" data-action="scenario:detail" data-scenario="${esc(m.scenario_id)}">${esc(m.scenario_id)}</a> · ${esc(m.rubric_ref || '')} · ${esc(reason)}</li>`;
    }).join('');
    await modal(`场景集 ${sid} 的场景`,
      `<div>组卷时间 ${esc(d.built_at || '')} ｜ 规则版本 ${esc(d.rules_version || '')}</div>
       <ul style="font-size:13px;padding-left:18px;margin-top:8px;max-height:260px;overflow:auto">${rows || '<li>无场景</li>'}</ul>`,
      { okText: '关闭' });
  } catch (e) {
    toast(e.message || '加载失败');
  }
}

registerAction('suite:detail', d => openSuiteDetail(d.suite));
