// 待审变更面板：审核全量内容展示（不盲批）、批准/驳回（服务端分页）；自动生效子标签只读可检索
import { $, esc } from '../core/dom.js';
import { api, apiPost } from '../core/api.js';
import { modal } from '../core/modal.js';
import { toast } from '../core/toast.js';
import { PAGES, PAGE_SIZE, paginate, fetchPage } from '../core/pagination.js';
import { registerAction } from '../core/actions.js';
import { navigateTo } from '../core/router.js';
import {
  FIELD_CN, OP_PROPS_CN, PROPS_BY_CN, STATUS_CN, valTxt, relTime,
} from '../core/labels.js';

let pendingMap = {};
let activeTab = 'pending';
let autoFilters = { kw: '', op: '' };

const fmtTs = ts => {
  const s = String(ts || '');
  const m = s.match(/^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})/);
  return m ? `${m[1]} ${m[2]}` : (s || '—');
};
const truncTxt = (s, n) => {
  const t = String(s || '');
  return t.length > n ? t.slice(0, n) + '…' : t;
};

// 子标签：待审 / 自动生效 / 已通过 / 已驳回（历史可查，四类都在 pending/ 里）
const TAB_KEYS = ['pending', 'auto', 'approved', 'rejected'];
const STATUS_BY_TAB = { pending: 'pending', auto: 'auto_approved', approved: 'approved', rejected: 'rejected' };
// 四个子标签各自维护独立页码，避免互相串页
const PAGE_KEY_BY_TAB = { pending: 'pending', auto: 'pending-auto', approved: 'pending-approved', rejected: 'pending-rejected' };
const TABS = [
  { key: 'pending', id: 'pending-tab-pending', text: n => `待审 (${n})`, pick: (c, j) => c.pending ?? j.pending_total ?? j.count ?? 0 },
  { key: 'auto', id: 'pending-tab-auto', text: n => `自动生效 (${n})`, pick: (c, j) => c.auto_approved ?? j.auto_total ?? j.auto_count ?? 0 },
  { key: 'approved', id: 'pending-tab-approved', text: n => `已通过 (${n})`, pick: c => c.approved ?? 0 },
  { key: 'rejected', id: 'pending-tab-rejected', text: n => `已驳回 (${n})`, pick: c => c.rejected ?? 0 },
];

function renderPendingTabs(j) {
  const counts = j.counts || {};
  TABS.forEach(t => {
    const el = $('#' + t.id);
    if (!el) return;
    el.textContent = t.text(t.pick(counts, j));
    el.classList.toggle('on', activeTab === t.key);
  });
}

function renderAutoList(j, wrap, pageInfo) {
  const list = Array.isArray(j.auto) ? j.auto : []; // 服务端已按时间倒序返回当前页
  const pageKey = PAGE_KEY_BY_TAB.auto;
  const total = Number(pageInfo.total) || 0;
  const fullTotal = Number((j.counts || {}).auto_approved ?? total) || 0;
  const ops = Array.isArray(j.auto_ops) ? j.auto_ops.slice() : [];
  if (autoFilters.op && !ops.includes(autoFilters.op)) ops.push(autoFilters.op);
  const kw = autoFilters.kw;
  const headHtml = `
    <div class="hint" style="margin-top:0">低影响提案（如追加失败模式）按规则自动生效，无需审批；完整审计见台账。</div>
    <div class="toolbar">
      <select id="pending-auto-op" title="按操作类型过滤">
        <option value="">全部操作类型</option>
        ${ops.map(o => `<option value="${esc(o)}"${o === autoFilters.op ? ' selected' : ''}>${esc(OP_PROPS_CN[o] || o)}（${esc(o)}）</option>`).join('')}
      </select>
      <input type="text" id="pending-auto-search" placeholder="检索：场景 id / 提案号 / op 类型" value="${esc(kw)}"
        style="padding:4px 8px;border:1px solid var(--line);border-radius:4px;background:var(--card);font-size:13px;width:240px">
      <span class="hint" style="margin:0">当前筛选 ${total} / ${fullTotal} 条 · 本页 ${list.length} 条 · 点行展开完整提案内容</span>
    </div>`;
  const renderRows = rows => `<table><tr><th>提案号</th><th>时间</th><th>操作类型</th><th>目标对象</th><th>理由</th><th>幂等键</th><th>台账事件</th></tr>` +
    rows.map(a => {
      const target = a.scenario_id || '';
      const rowId = `pending-auto-detail-${esc(a.pr_id || '')}`;
      const payload = a.payload || a;
      const reason = a.reason || '';
      const clientRef = a.client_ref || '';
      const ledgerEv = a.ledger_event || '';
      const targetCell = target
        ? `<a href="javascript:void(0)" style="color:var(--accent)" data-action="scenario:detail" data-scenario="${esc(target)}">${esc(target)}</a>`
        : '—';
      return `<tr class="auto-row" data-action="pending:auto-expand" data-row="${esc(rowId)}">
        <td style="white-space:nowrap"><b>${esc(a.pr_id || '')}</b></td>
        <td style="white-space:nowrap" title="${esc(a.created_at || a.proposed_at || '')}">${esc(fmtTs(a.created_at || a.proposed_at))}</td>
        <td style="white-space:nowrap"><span class="badge auto_approved" title="${esc(a.op || '')}">${esc(OP_PROPS_CN[a.op] || a.op || '')}</span><div style="font-size:11px;color:var(--sub)">${esc(a.op || '')}</div>${a.approval
          ? `<div style="font-size:11px;color:var(--sub)">${esc(a.approval === 'auto:rule' ? '规则自动' : '策略自动 · ' + String(a.approval).replace('auto:policy-', ''))}</div>`
          : ''}</td>
        <td style="white-space:nowrap">${targetCell}</td>
        <td title="${esc(reason)}">${esc(truncTxt(reason, 70))}</td>
        <td title="${esc(clientRef)}" style="font-size:12px;color:var(--sub);white-space:nowrap">${clientRef ? esc(truncTxt(clientRef, 18)) : '—'}</td>
        <td style="white-space:nowrap">${ledgerEv
          ? `<a href="javascript:void(0)" style="color:var(--accent)" data-action="pending:open-ledger" data-event="${esc(ledgerEv)}">${esc(ledgerEv)}</a>`
          : '<span style="color:var(--sub)">—</span>'}</td>
      </tr>
      <tr class="auto-detail" id="${esc(rowId)}" style="display:none">
        <td colspan="7">
          <div class="hint" style="margin:0 0 4px">完整提案内容（payload 原文）</div>
          <pre class="mono auto-payload">${esc(JSON.stringify(payload, null, 2))}</pre>
        </td>
      </tr>`;
    }).join('') + '</table>';
  const emptyMsg = fullTotal
    ? '无匹配的自动生效提案（换筛选项或清空检索框）。'
    : '暂无自动生效的提案。';
  paginate({ mode: 'server', items: list, pageKey, limit: PAGE_SIZE,
    render: renderRows, wrap, total, headHtml,
    emptyHtml: `<div class="empty-note">${emptyMsg}</div>`,
    onPageChange: () => loadPending() });
  const opSel = $('#pending-auto-op');
  if (opSel) {
    opSel.onchange = () => {
      autoFilters.op = opSel.value;
      PAGES[pageKey] = 1;
      loadPending();
    };
  }
  const search = $('#pending-auto-search');
  if (search) {
    search.oninput = () => { autoFilters.kw = search.value.trim(); };
    search.onkeydown = e => {
      if (e.key === 'Enter') {
        autoFilters.kw = search.value.trim();
        PAGES[pageKey] = 1;
        loadPending();
      }
    };
  }
}

export async function loadPending(params) {
  if (params) {
    const tab = params.tab || params.sub;
    if (TAB_KEYS.includes(tab)) activeTab = tab;
  }
  const status = STATUS_BY_TAB[activeTab] || 'pending';
  const pageKey = PAGE_KEY_BY_TAB[activeTab] || 'pending';
  const totalOf = j => {
    if (activeTab === 'auto') return Number(j.auto_total ?? j.auto_count ?? 0);
    if (activeTab === 'pending') return Number(j.pending_total ?? j.count ?? 0);
    return Number(j.history_total ?? j.history_count ?? 0);
  };
  const info = await fetchPage(pageKey, PAGE_SIZE, totalOf, (page, offset) => {
    const q = new URLSearchParams();
    q.set('status', status);
    q.set('limit', String(PAGE_SIZE));
    q.set('offset', String(offset));
    if (activeTab === 'auto') {
      if (autoFilters.op) q.set('op', autoFilters.op);
      if (autoFilters.kw) q.set('q', autoFilters.kw);
    }
    return api('/api/pending?' + q.toString());
  });
  const j = info.res;
  const total = info.total;
  pendingMap = Object.fromEntries((j.pending || []).map(x => [x.pr_id, x]));
  renderPendingTabs(j);
  const wrap = $('#pending-list');
  if (activeTab === 'auto') {
    renderAutoList(j, wrap, info);
    return;
  }
  const isHistory = activeTab === 'approved' || activeTab === 'rejected';
  // 卡片渲染：待审与历史共用（历史模式不渲染审批按钮，改显审批结论）
  // 目标是否存在与修改前旧值由后端随条目返回，不再全量拉 /api/scenarios 拼映射。
  const cardOf = (p, history) => {
    const target = p.scenario_id || (p.scenario && p.scenario.id) || '';
    const missing = p.target_exists === false;
    const targetHtml = target
      ? `<div class="row"><b>目标场景</b><a href="javascript:void(0)" style="color:var(--accent)" data-action="scenario:detail" data-scenario="${esc(target)}">${esc(target)}</a>${missing ? ' <span style="color:var(--sub)">(待新建)</span>' : ''}</div>` : '';
    let body = '';
    if (p.scenario) {
      const s = p.scenario;
      body = `${targetHtml}
      <div class="row"><b>画像 / 轴</b>${esc(s.persona || '—')} · ${esc(s.task_axis || '—')}</div>
      <div class="row"><b>任务</b>${esc(s.task)}</div>
      <div class="row"><b>预期结果</b>${esc(s.expected_outcome)}</div>
      <div class="row"><b>预判失败</b>${(s.failure_modes || []).map(esc).join('；')}</div>
      <div class="row"><b>判据</b>${esc(s.acceptance_ref)}</div>`;
    } else if (p.changes) {
      const old = p.prior || {};
      body = `${targetHtml}
        <div class="row"><b>修改内容（旧值 → 新值）</b></div>` +
        Object.entries(p.changes).map(([k, v]) => {
          const fcn = FIELD_CN[k] || k;
          const ov = valTxt(old[k] ?? '（无）');
          const nv = Array.isArray(v) ? v.join('；') : valTxt(v);
          return `<div class="row"><b>${esc(fcn)}</b>${esc(ov)} → <b>${esc(nv)}</b></div>`;
        }).join('');
    } else if (p.failure_mode) {
      body = `${targetHtml}
        <div class="row"><b>追加失败模式</b>${esc(p.failure_mode)}</div>
        ${p.evidence_ref ? `<div class="row"><b>证据</b>${esc(valTxt(p.evidence_ref))}</div>` : ''}`;
    } else if (p.new_status) {
      body = `${targetHtml}
        <div class="row"><b>新状态</b>${esc(STATUS_CN[p.new_status] || p.new_status)}</div>`;
    } else if (p.op === 'deprecate') {
      body = `${targetHtml}
        <div class="row"><b>操作</b>软淘汰（状态置为已淘汰 deprecated，保留可查、不可组卷）</div>`;
    } else if (p.target_scenario_id) {
      body = `${targetHtml}
        <div class="row"><b>合并目标</b>${esc(p.target_scenario_id)}（源 ${esc(p.scenario_id)} 标记已淘汰）</div>`;
    }
    return `
    <div class="detail">
      <h3>${esc(p.pr_id)} <span class="badge pending" title="${esc(p.op)}">${esc(OP_PROPS_CN[p.op] || p.op)}</span>${history
        ? ` <span class="badge ${esc(p.status)}">${p.status === 'approved' ? '已通过' : '已驳回'}</span>` : ''}</h3>
      ${body}
      ${!history && p.deferred_reason
        ? `<div class="row"><b>未自动生效</b><span class="badge pending" title="项目已开启审批策略，但本条未满足硬条件或配额">${esc(p.deferred_reason)}</span> <span style="color:var(--sub)">按提示改写后再提交，不必重复重试</span></div>`
        : ''}
      ${history
        ? `<div class="row"><b>审批结果</b><span class="badge ${esc(p.status)}">${p.status === 'approved' ? '已通过（已入活库）' : '已驳回（未入活库）'}</span> · ${esc(fmtTs(p.decided_at))}（${esc(relTime(p.decided_at))}） · 审批人 ${esc(p.decided_by === 'human' ? '人' : (p.decided_by || '人'))}</div>
      ${p.reject_reason ? `<div class="row"><b>驳回理由</b>${esc(p.reject_reason)}</div>` : ''}` : ''}
      ${p.actor_name
        ? `<div class="row"><b>执行者</b>${esc(p.actor_name)}${p.actor_id && p.actor_id !== 'admin' ? ' · ' + esc(p.actor_id) : ''} · ${esc(relTime(p.proposed_at))} · <a href="javascript:void(0)" style="color:var(--accent)" data-action="agents:view-records" data-agent="${esc(p.actor_id || '')}">查看记录</a>${p.via === 'mcp' ? ' · 经 MCP' : ''}</div>`
        : `<div class="row"><b>执行者</b><span style="color:var(--sub)">${esc(PROPS_BY_CN[p.proposed_by] || p.proposed_by || 'agent')}（旧记录）</span></div>`}
      <div class="row"><b>提案时间</b>${esc(p.proposed_at)}（${esc(relTime(p.proposed_at))}）</div>
      ${p.reason ? `<div class="row"><b>理由</b>${esc(p.reason)}</div>` : ''}
      ${history ? '' : `<div class="row" style="margin-top:8px">
        <button class="btn ok" data-action="pending:approve" data-pr="${esc(p.pr_id)}">批准</button>
        <button class="btn no" data-action="pending:reject" data-pr="${esc(p.pr_id)}" style="margin-left:8px">驳回</button>
      </div>`}
    </div>`;
  };
  const items = isHistory ? (j.history || []) : (j.pending || []);
  const headHtml = isHistory
    ? `<div class="hint" style="margin-top:0">历史记录：${activeTab === 'approved'
        ? '已通过（已入活库，可点目标场景回看）' : '已驳回（未入活库，驳回理由可据此复议）'}，共 ${total} 条${total > items.length ? `（本页 ${items.length} 条）` : ''}，按审批时间倒序；完整内容与提案理由同样可查。</div>`
    : '';
  const emptyMsg = isHistory
    ? `暂无${activeTab === 'approved' ? '已通过' : '已驳回'}的提案记录。`
    : '没有待审的变更申请。';
  paginate({ mode: 'server', items, pageKey, limit: PAGE_SIZE,
    render: list => list.map(x => cardOf(x, isHistory)).join(''), wrap, total,
    headHtml, emptyHtml: `<div class="empty-note">${emptyMsg}</div>`,
    onPageChange: () => loadPending() });
}

async function actApprove(pr) {
  // 确认框内联回显提案摘要（op 类型/目标/关键字段），不盖住被审内容；
  // 删除/合并/状态变更类追加红色警示，批准是不可逆入活库动作
  const p = pendingMap[pr];
  let summary = '';
  if (p) {
    const target = p.scenario_id || (p.scenario && p.scenario.id) || '';
    const rows = [`<div class="row"><b>操作类型</b>${esc(OP_PROPS_CN[p.op] || p.op)}</div>`,
      target ? `<div class="row"><b>目标场景</b>${esc(target)}${p.target_exists === false ? ' <span style="color:var(--sub)">（待新建）</span>' : ''}</div>` : ''];
    if (p.scenario) {
      rows.push(`<div class="row"><b>任务</b>${esc(p.scenario.task)}</div>`);
      rows.push(`<div class="row"><b>画像 / 轴</b>${esc(p.scenario.persona || '—')} · ${esc(p.scenario.task_axis || '—')}</div>`);
      rows.push(`<div class="row"><b>判据</b>${esc(p.scenario.acceptance_ref || '')}</div>`);
    } else if (p.changes) {
      rows.push(`<div class="row"><b>修改字段</b>${esc(Object.keys(p.changes).map(k => FIELD_CN[k] || k).join('、'))}</div>`);
    } else if (p.failure_mode) {
      rows.push(`<div class="row"><b>追加失败模式</b>${esc(p.failure_mode)}</div>`);
    } else if (p.new_status) {
      rows.push(`<div class="row"><b>新状态</b>${esc(STATUS_CN[p.new_status] || p.new_status)}</div>`);
    } else if (p.op === 'deprecate') {
      rows.push(`<div class="row"><b>新状态</b>${esc(STATUS_CN.deprecated)}（deprecated）</div>`);
    } else if (p.target_scenario_id) {
      rows.push(`<div class="row"><b>合并</b>${esc(p.scenario_id)} → ${esc(p.target_scenario_id)}（源场景标记已淘汰）</div>`);
    }
    if (p.reason) rows.push(`<div class="row"><b>提案理由</b>${esc(p.reason)}</div>`);
    const riskyOps = ['delete_scenario', 'merge', 'merge_scenarios', 'status_change', 'deprecate'];
    const risky = riskyOps.includes(p.op);
    const riskyCn = p.op === 'delete_scenario' ? '物理删除'
      : (p.op === 'merge' || p.op === 'merge_scenarios') ? '合并'
      : p.op === 'deprecate' ? '软淘汰' : '状态变更';
    summary = `<div style="border:1px solid var(--line);border-radius:6px;padding:8px 12px;margin-bottom:10px;background:#fff">${rows.filter(Boolean).join('')}</div>` +
      (risky ? `<div style="color:var(--warn);font-size:12.5px;margin-bottom:10px">⚠️ 这是${riskyCn}提案：批准后立即生效且不可撤销（台账留痕）。</div>` : '');
  } else {
    summary = `<div style="color:var(--sub);font-size:12.5px;margin-bottom:10px">（提案摘要未加载，请回列表确认内容后再批准）</div>`;
  }
  const ok = await modal(`批准提案 ${pr}`,
    `${summary}<div>批准提案 <b>${esc(pr)}</b>？批准后将提交入活库并记台账。</div>`,
    { okText: '批准', wide: true });
  if (!ok) return;
  try {
    await apiPost('/api/approve', { pr_id: pr });
    toast(`已批准 ${pr}`);
    await loadPending();
  } catch (e) { toast('批准失败：' + e.message); }
}

async function actReject(pr) {
  const reason = await modal('驳回提案 ' + pr,
    `<div>驳回提案 <b>${esc(pr)}</b>，请填写理由（必填；提案方可据此修改重提）：</div>
     <input type="text" id="reject-reason" placeholder="驳回理由" maxlength="200">`,
    { okText: '驳回', okClass: 'no',
      validate: f => f['reject-reason'].trim() ? '' : '驳回必须填写理由',
      valueGetter: f => f['reject-reason'].trim() });
  if (!reason) return;
  try {
    await apiPost('/api/reject', { pr_id: pr, reason });
    toast(`已驳回 ${pr}`);
    await loadPending();
  } catch (e) { toast('驳回失败：' + e.message); }
}

registerAction('pending:tab', d => {
  activeTab = TAB_KEYS.includes(d.tab) ? d.tab : 'pending';
  return loadPending();
});
registerAction('pending:auto-expand', (d, el) => {
  const detail = document.getElementById(d.row);
  if (!detail) return;
  const open = detail.style.display === 'none';
  detail.style.display = open ? '' : 'none';
  el.classList.toggle('expanded', open);
});
registerAction('pending:open-ledger', d => navigateTo('ledger', { params: { event: d.event || '' } }));
registerAction('pending:approve', d => actApprove(d.pr));
registerAction('pending:reject', d => actReject(d.pr));
