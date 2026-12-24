// 场景详情弹窗（七字段全貌 + 画像定义 + 判据条目 + 台账历史 + 所属场景集）
import { esc } from '../core/dom.js';
import { api } from '../core/api.js';
import { modal } from '../core/modal.js';
import { toast } from '../core/toast.js';
import { registerAction } from '../core/actions.js';
import { OP_CN, STATUS_CN } from '../core/labels.js';
import {
  dimShort, getPersonaDef, getPersonaName, loadPersonaMeta, loadRubricMeta,
} from '../core/meta.js';

export async function openScenarioDetail(sid) {
  try {
    await Promise.all([loadRubricMeta(), loadPersonaMeta()]);
    const d = await api(`/api/scenario-detail?scenario=${encodeURIComponent(sid)}`);
    const sc = d.scenario || {};
    const pname = getPersonaName(sc.persona_anchor);
    const rub = d.rubric || {};
    const dim = rub.dimension || {};
    const hist = (d.history || []).map(e => {
      const tail = [e.pr_id, e.event_id].filter(Boolean).join(' · ');
      return `<li>${esc(e.ts)} · ${esc(OP_CN[e.op] || e.op)}${e.reason ? ' · ' + esc(String(e.reason).slice(0, 60)) : ''}${tail ? ` <span style="color:var(--sub);font-size:11px">${esc(tail)}</span>` : ''}</li>`;
    }).join('');
    const suites = (d.suites || []).map(x =>
      `<span class="badge ${esc(x.status)}">${esc(x.suite_id)}</span> ${esc(x.reason || '')}`).join('、') || '无';
    await modal(`场景 ${sid} 详情`,
      `<div class="row"><b>状态</b>${esc(sc.status)} ${esc(STATUS_CN[sc.status] || '')}</div>
       <div class="row"><b>画像锚点</b><span title="${esc(getPersonaDef(sc.persona_anchor))}" style="cursor:help;border-bottom:1px dotted var(--sub)">${esc(pname)}</span></div>
       <div class="row"><b>任务</b>${esc(sc.task)}</div>
       <div class="row"><b>预期结果</b>${esc(sc.expected_outcome)}</div>
       <div class="row"><b>预判失败模式</b>${(sc.failure_modes || []).map(esc).join('；')}</div>
       <div class="row"><b>判据</b>${esc(dimShort(sc.acceptance_ref)) || esc(sc.acceptance_ref)}${dim.name ? '（' + esc(dim.name) + '：' + esc(dim.question || '') + '，权重 ' + esc(dim.weight) + '）' : ''}</div>
       <div class="row"><b>所属场景集</b>${suites}</div>
       <div style="margin-top:10px"><b>台账历史</b></div>
       <ul style="font-size:12px;color:var(--sub);max-height:150px;overflow:auto;padding-left:16px">${hist || '<li>无</li>'}</ul>`,
      { okText: '关闭', noCancel: true, wide: true });
  } catch (e) {
    // 与原版一致：HTTP 业务错误直接提示服务端 message；网络/解析异常带加载前缀
    if (e && e.httpStatus) toast(e.message || '加载失败');
    else toast('加载场景详情失败：' + ((e && e.message) || e));
  }
}

registerAction('scenario:detail', d => openScenarioDetail(d.scenario));
