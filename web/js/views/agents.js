// 智能体面板：子页框架 + 「权限与令牌」子页（接入配置/提示词/运行监控在 features/agent-*.js）
import { $, esc, $$ } from '../core/dom.js';
import { api, apiPost } from '../core/api.js';
import { toast } from '../core/toast.js';
import { modal } from '../core/modal.js';
import { registerAction } from '../core/actions.js';
import { getProject } from '../core/project.js';
import { PAGE_SIZE, paginate, fetchPage, fetchAllPaged } from '../core/pagination.js';
import { ROLE_CN, GROUP_CN, state, ensureContract, toolsPreview } from '../features/agent-common.js';
import { renderConnect, bindConnect } from '../features/agent-connect.js';
import { renderPrompts, bindPrompts } from '../features/agent-prompts.js';
import { renderRuns } from '../features/agent-runs.js';

const STATUS_CN2 = { active: '启用', inactive: '停用' };

// ---------------------------------------------------------------- 令牌「只显示一次」
async function showTokenOnce(title, token, agentName) {
  await modal(title,
    `<div class="token-warn">⚠️ 令牌明文仅此一次显示，请立即复制保存（服务端只存哈希，离开本窗即无法找回）。遗失只能轮换重发。</div>
     <pre class="mono" id="m-token-box" style="user-select:all">${esc(token)}</pre>
     <div style="margin-top:8px;font-size:12.5px;color:var(--sub)">用途：智能体 ${esc(agentName)} 的 MCP/HTTP 凭据（Bearer 头或 X-SF-Agent-Token）。</div>`,
    { okText: '我已保存', noCancel: true, wide: true });
  toast('请妥善保管令牌');
}

// ---------------------------------------------------------------- 项目 × 能力组编辑器
// 角色≠custom：能力组由角色固定，只勾「授权给哪些项目」（角色即权限契约）
let scopeRole = 'custom';
let roleGroupsCache = null;

async function roleGroupsOf(role) {
  const c = await ensureContract();
  const p = c.rolePresets[role] || {};
  const groups = p.groups || [];
  roleGroupsCache = groups;
  return { groups, desc: p.desc || '', name: p.name || role };
}

async function fixedScopeHtml(role, current = {}) {
  const { groups, desc } = await roleGroupsOf(role);
  const pj = await api('/api/projects');
  const projects = pj.projects || [getProject()];
  const cur = getProject();
  const ordered = [cur, ...projects.filter(p => p !== cur)];
  const label = groups.map(g => esc(GROUP_CN[g] || g)).join('、') || '（无）';
  return `<div class="hint" style="margin:0 0 6px">角色「${esc(roleLabel(role))}」的能力组固定为：<b>${label}</b>。${esc(desc)}<br>
      你只需选择授权给哪些项目；要自由组合能力组，请回上一步把角色改成「自定义」。</div>
    <div id="m-ag-fixed">${ordered.map(p =>
      `<label style="display:flex;gap:6px;align-items:center;font-size:13px;padding:3px 0">
         <input type="checkbox" class="ag-proj" data-project="${esc(p)}"${(current[p] || []).length ? ' checked' : ''}>
         项目 <b>${esc(p)}</b>${p === 'default' ? '（缺省项目）' : ''}</label>`).join('')}</div>
    <div class="hint" id="m-ag-preview-line" style="margin-top:8px;padding:6px 10px;border:1px dashed var(--line);border-radius:6px"></div>`;
}

function collectFixedScopes() {
  const scopes = {};
  $$('#modal-body input.ag-proj:checked').forEach(x => {
    scopes[x.dataset.project] = [...(roleGroupsCache || [])];
  });
  return scopes;
}

function roleLabel(role) {
  return ROLE_CN[role] || role;
}

async function scopeBlockHtml(role, current = {}) {
  scopeRole = role;
  if (role === 'custom') return scopeEditorHtml(current);
  return fixedScopeHtml(role, current);
}

// 所有项目一组能力组复选框（admin 置灰）+ 实时预览「可执行 N 项」
async function scopeEditorHtml(current = {}) {
  const c = await ensureContract();
  const pj = await api('/api/projects');
  const projects = pj.projects || [getProject()];
  const cur = getProject();
  const boxesOf = p => {
    const checked = new Set(current[p] || []);
    return `<div style="display:flex;flex-wrap:wrap;gap:2px 16px;margin:4px 0">
      ${c.groups.filter(g => g !== 'admin').map(g =>
        `<label style="display:flex;gap:5px;align-items:center;font-size:13px;padding:2px 0">
           <input type="checkbox" class="ag-group" data-project="${esc(p)}" value="${esc(g)}"${checked.has(g) ? ' checked' : ''}> ${esc(GROUP_CN[g] || g)}</label>`).join('')}
      <label style="display:flex;gap:5px;align-items:center;font-size:13px;padding:2px 0;opacity:.5" title="仅人工在控制台操作">
        <input type="checkbox" disabled> （管理）admin——仅人工</label>
    </div>`;
  };
  const curBlock = `<div style="margin-top:6px">当前项目 <b>${esc(cur)}</b>${cur === 'default' ? '（缺省项目）' : ''}：</div>${boxesOf(cur)}`;
  const others = projects.filter(p => p !== cur);
  const otherBlock = others.length ? `
    <details style="margin-top:8px"${others.some(p => (current[p] || []).length) ? ' open' : ''}>
      <summary style="cursor:pointer;font-size:13px">其他项目（按需展开勾选）</summary>
      ${others.map(p => `<div style="margin-top:6px">项目 <b>${esc(p)}</b>：${boxesOf(p)}</div>`).join('')}
    </details>` : '';
  return `${curBlock}${otherBlock}
    <div class="hint" id="m-ag-preview-line" style="margin-top:8px;padding:6px 10px;border:1px dashed var(--line);border-radius:6px"></div>`;
}

function collectScopesFromDom() {
  const scopes = {};
  $$('#modal-body input.ag-group:checked').forEach(x => {
    (scopes[x.dataset.project] = scopes[x.dataset.project] || []).push(x.value);
  });
  return scopes;
}

// 实时预览：可执行 N 项 + 不可执行清单（可展开看具体工具）
async function updateScopePreview() {
  const line = $('#m-ag-preview-line');
  if (!line) return;
  const scopes = $('#m-ag-fixed') ? collectFixedScopes() : collectScopesFromDom();
  const total = Object.values(scopes).flat().length;
  const c = await ensureContract();
  const tools = await toolsPreview(Object.values(scopes).flat());
  const projects = Object.keys(scopes).filter(p => scopes[p].length);
  if (!total) {
    line.innerHTML = '尚未勾选任何能力组——该智能体将无法调用任何工具。';
    return;
  }
  line.innerHTML = `该智能体在 <b>${esc(projects.join('、'))}</b> 可执行 <b>${tools.length}</b> 项，不可执行（人专属）：审批、驳回、删除项目、删除画像、删除需求卡、金丝雀巡检、标尺卷冻结。
    <details style="margin-top:4px"><summary style="cursor:pointer;font-size:12px">看具体工具名</summary>
    <div style="font-size:11.5px;color:var(--sub);padding-top:2px">${esc(tools.join('、'))}</div></details>`;
}

// ---------------------------------------------------------------- 子页：权限与令牌
function accessRowHtml(a) {
  const st = a.status === 'active';
  const scopes = Object.entries(a.scopes || {}).map(([p, gs]) =>
    `<div style="font-size:12px">${esc(p)}：${gs.length ? gs.map(g => esc(GROUP_CN[g] || g)).join('、') : '<i style="color:var(--sub)">（无能力组）</i>'}</div>`).join('') || '<i style="color:var(--sub)">未授权任何项目</i>';
  const stat = a.stats_24h || { calls: 0, failed: 0, denied: 0 };
  return `<tr>
      <td><b>${esc(a.display_name || a.name)}</b><div style="font-size:11.5px;color:var(--sub)">${esc(a.agent_id)} · ${esc(ROLE_CN[a.role] || a.role)}${a.role_drift ? ' · <b style="color:var(--warn,#e0a800)">权限已偏离预设</b>' : ''}</div></td>
      <td>${st ? '✅ 启用' : '⛔ 停用'}${a.expires_at ? `<div style="font-size:11.5px">到期 ${esc(a.expires_at.slice(0, 10))}</div>` : ''}</td>
      <td>${scopes}</td>
      <td style="white-space:nowrap">${stat.calls} 次<div style="font-size:11.5px;color:var(--sub)">失败 ${stat.failed} · 被拒 ${stat.denied}</div></td>
      <td style="white-space:nowrap">${a.last_seen_at ? esc(relTimeLite(a.last_seen_at)) : '<span style="color:var(--sub)">从未调用</span>'}<div style="font-size:11.5px;color:var(--sub)">${esc(a.token_prefix || '')}</div></td>
      <td style="white-space:nowrap;display:flex;flex-wrap:wrap;gap:4px">
        <button class="btn" style="padding:1px 8px;font-size:12px" data-action="agents:rotate" data-agent="${esc(a.agent_id)}" data-name="${esc(a.name)}" title="旧令牌立即失效">轮换令牌</button>
        <button class="btn" style="padding:1px 8px;font-size:12px" data-action="agents:test" data-agent="${esc(a.agent_id)}">测试连接</button>
        <button class="btn" style="padding:1px 8px;font-size:12px" data-action="agents:edit" data-agent="${esc(a.agent_id)}">编辑权限</button>
        <button class="btn ${st ? 'no' : ''}" style="padding:1px 8px;font-size:12px" data-action="agents:toggle" data-agent="${esc(a.agent_id)}" data-status="${esc(a.status)}">${st ? '停用' : '启用'}</button>
        <button class="btn no" style="padding:1px 8px;font-size:12px" data-action="agents:delete" data-agent="${esc(a.agent_id)}" data-name="${esc(a.name)}">删除</button>
      </td></tr>`;
}

async function loadAccessTable() {
  const wrap = $('#access-wrap');
  if (!wrap) return;
  const info = await fetchPage('agents-access', PAGE_SIZE, j => j.total ?? (j.agents || []).length,
    (pg, offset) => api(`/api/agents?limit=${PAGE_SIZE}&offset=${offset}`));
  const renderRows = list => `<table><tr><th>智能体</th><th>状态</th><th>项目与权限</th><th>近 24h 调用</th><th>最近活跃 / 令牌前缀</th><th>操作</th></tr>${list.map(accessRowHtml).join('')}</table>`;
  paginate({ mode: 'server', items: info.res.agents || [], pageKey: 'agents-access',
    limit: PAGE_SIZE, total: info.total, render: renderRows, wrap,
    emptyHtml: `<div class="empty-note">还没有接入的智能体。点「新建智能体并签发令牌」开始，或到「接入配置」页按引导三步接入。</div>`,
    onPageChange: () => loadAccessTable() });
}

async function renderAccess() {
  return `
    <div class="toolbar">
      <button class="btn ok" data-action="agents:create">＋ 新建智能体并签发令牌</button>
      <span class="hint" style="margin:0">令牌按智能体发放，只能访问勾选项目；越权调用会被拒绝并记入调用记录；本机 CLI 不受此限。</span>
    </div>
    <div id="access-wrap"><div class="empty-note">加载中…</div></div>
    <details class="hint" style="padding:8px 12px;border:1px dashed var(--line);border-radius:6px;margin-top:10px">
      <summary style="cursor:pointer">权限边界说明（务必阅读）</summary>
      <div style="padding-top:6px">
        · 能力组到工具的映射由契约单点定义：只读查询 / 场景提案 / 组卷关卷 / 需求卡流转 / 评估回写。<br>
        · 审批（approve/reject）、删除项目/画像/需求卡为<b>人专属</b>：智能体即使被误授权也会被服务端 403 拒绝；admin 组永远不可勾选。<br>
        · 令牌只存哈希（sha256），明文仅创建/轮换时返回一次；轮换后旧令牌即时失效。<br>
        · 本系统定位是<b>协作约束而非多租户强隔离</b>：对不可信方部署时须开 --token、MCP 只走 HTTP 网关、数据目录收权。
      </div>
    </details>`;
}

// 相对时间（避免跨模块 import 循环，这里内联同口径实现）
function relTimeLite(ts) {
  const t = new Date(ts), diffH = (Date.now() - t) / 3600000;
  if (diffH < 1) return Math.max(1, Math.round(diffH * 60)) + ' 分钟前';
  if (diffH < 24) return Math.round(diffH) + ' 小时前';
  if (diffH < 48) return '昨天';
  return Math.round(diffH / 24) + ' 天前';
}

// ---------------------------------------------------------------- 新建（两步弹窗）
registerAction('agents:create', async () => {
  const c = await ensureContract();
  const roles = Object.keys(c.rolePresets);
  // 第 1 步：基本信息
  const basics = await modal('新建智能体 · 第 1 / 2 步 · 基本信息',
    `<div style="display:grid;grid-template-columns:110px 1fr;gap:8px;align-items:center">
       <label>名称</label><input type="text" id="m-ag-name" placeholder="如 scenario-agent-01">
       <label>角色预设</label><select id="m-ag-role">${roles.map(r => `<option value="${esc(r)}">${esc(ROLE_CN[r] || r)} — ${esc((c.rolePresets[r] || {}).desc || '')}</option>`).join('')}</select>
       <label>有效期</label><input type="text" id="m-ag-exp" placeholder="天数（留空=永不过期）">
       <label>备注</label><input type="text" id="m-ag-notes" placeholder="用途说明（可选）">
     </div>`,
    { okText: '下一步', valueGetter: f => ({
        name: f['m-ag-name'].trim(), role: f['m-ag-role'],
        exp: f['m-ag-exp'].trim(), notes: f['m-ag-notes'].trim(),
      }),
      validate: f => f['m-ag-name'].trim() ? '' : '名称不能为空' });
  if (!basics) return;
  // 第 2 步：授权项目（能力组由角色固定；custom 才自由组合）
  const presetGroups = { [getProject()]: (c.rolePresets[basics.role] || {}).groups || [] };
  const scopeHtml = await scopeBlockHtml(basics.role,
    basics.role === 'custom' ? {} : presetGroups);
  const ok = await modal(`新建智能体 · 第 2 / 2 步 · 项目与权限（${esc(basics.name)}）`,
    `<div class="hint" style="margin:0">按「项目 × 能力组」授权；勾选即实时预览可执行范围。</div>${scopeHtml}`,
    { okText: '创建并签发令牌', wide: true,
      afterOpen: () => {
        $('#modal-body').addEventListener('change', () => updateScopePreview());
        updateScopePreview();
        return null;
      },
      onSubmit: async () => {
        const scopes = $('#m-ag-fixed') ? collectFixedScopes() : collectScopesFromDom();
        if (!Object.values(scopes).some(gs => gs && gs.length)) {
          throw new Error(scopeRole === 'custom'
            ? '至少给一个项目勾选一个能力组（纯只读也勾「只读查询」）'
            : '至少勾选一个授权项目');
        }
        const days = parseInt(basics.exp, 10);
        const j = await apiPost('/api/agents/create', {
          name: basics.name, role: basics.role, scopes,
          expires_days: Number.isFinite(days) && days > 0 ? days : null,
          notes: basics.notes,
        });
        await showTokenOnce('令牌已签发（仅此一次）', j.token, j.agent.name);
        await render(state.sub);
        return true;
      } });
  if (ok === null) toast('已取消（可重新点「新建智能体」继续）');
});

// ---------------------------------------------------------------- 编辑（两步弹窗）
registerAction('agents:edit', async d => {
  const c = await ensureContract();
  const agents = await fetchAllPaged((limit, offset) =>
    api(`/api/agents?limit=${limit}&offset=${offset}`), j => j.agents || [], 500);
  const a = agents.find(x => x.agent_id === d.agent);
  if (!a) { toast('智能体不存在（可能已被删除）'); return; }
  // 第 1 步：基本信息与状态
  const basics = await modal(`编辑 ${a.name} · 第 1 / 2 步 · 基本信息`,
    `<div style="display:grid;grid-template-columns:110px 1fr;gap:8px;align-items:center">
       <label>角色预设</label><select id="m-ag-role">${Object.keys(c.rolePresets).map(r => `<option value="${esc(r)}"${r === (a.effective_role || a.role) ? ' selected' : ''}>${esc(ROLE_CN[r] || r)}</option>`).join('')}</select>
       <label>状态</label><select id="m-ag-status"><option value="active"${a.status === 'active' ? ' selected' : ''}>启用</option><option value="inactive"${a.status === 'inactive' ? ' selected' : ''}>停用</option></select>
     </div>${a.role_drift ? `<div class="hint" style="margin-top:6px;padding:6px 10px;border:1px solid var(--warn,#e0a800);border-radius:6px">⚠️ 该智能体的能力组与角色「${esc(ROLE_CN[a.role] || a.role)}」的预设不一致（历史数据）。已按「自定义」处理：保存即把角色落为自定义；想恢复角色约束，请选择对应角色并重新授权项目。</div>` : ''}`,
    { okText: '下一步', valueGetter: f => ({ role: f['m-ag-role'], status: f['m-ag-status'] }) });
  if (!basics) return;
  // 第 2 步：项目与权限（非 custom 角色按预设组锁定，custom 预填现状）
  const scopeHtml = await scopeBlockHtml(basics.role, a.scopes || {});
  await modal(`编辑 ${a.name} · 第 2 / 2 步 · 项目与权限`,
    `<div class="hint" style="margin:0">保存后立即生效；被移除权限的调用将被拒绝。</div>${scopeHtml}`,
    { okText: '保存修改', wide: true,
      afterOpen: () => {
        $('#modal-body').addEventListener('change', () => updateScopePreview());
        updateScopePreview();
        return null;
      },
      onSubmit: async () => {
        const scopes = $('#m-ag-fixed') ? collectFixedScopes() : collectScopesFromDom();
        if (!Object.values(scopes).some(gs => gs && gs.length)) {
          throw new Error(scopeRole === 'custom'
            ? '至少给一个项目勾选一个能力组'
            : '至少勾选一个授权项目');
        }
        await apiPost('/api/agents/update', {
          agent_id: a.agent_id, patch: { role: basics.role, status: basics.status, scopes },
        });
        toast('已更新授权');
        await render(state.sub);
        return true;
      } });
});

// ---------------------------------------------------------------- 其余操作
registerAction('agents:rotate', async d => {
  const j = await apiPost('/api/agents/rotate-token', { agent_id: d.agent });
  await showTokenOnce('令牌已轮换（仅此一次）', j.token, d.name);
  toast('旧令牌已即时失效，请通知智能体更新配置');
  await render(state.sub);
});

registerAction('agents:test', async d => {
  let j;
  try {
    j = await apiPost('/api/agent-kit/test', { agent_id: d.agent });
  } catch (e) {
    toast('测试失败：' + e.message);
    return;
  }
  const a = j.agent || {};
  const errs = (j.errors || []).map(e => `<li><b>${esc(e.code)}</b>：${esc(e.hint)}</li>`).join('') || '<li>无异常</li>';
  await modal(`测试连接 — ${a.display_name || a.name}`,
    `<div style="font-size:13.5px;line-height:1.9">
       ${j.ok ? `✅ <b>已连接</b>` : '⚠️ <b>测试未通过</b>'} · 身份 <b>${esc(a.display_name || a.name)}</b> · 角色 ${esc(ROLE_CN[a.role] || a.role)}<br>
       可访问项目 ${esc(Object.keys(a.scopes || {}).join('、') || '—')} · 可用工具 ${(j.allowed_tools || []).length}/46 · 延迟 ${esc(j.latency_ms)}ms · 提示词 ${j.prompt_ok ? '✓' : '✗'}<br>
       ${j.ok ? '' : `问题清单：<ul style="margin:4px 0 0 18px">${errs}</ul>`}
     </div>`, { okText: '关闭', noCancel: true, wide: true });
});

// 启停：按当前子页原地刷新（access 与 runs 两处按钮共用）
registerAction('agents:toggle', async d => {
  const to = d.status === 'active' ? 'inactive' : 'active';
  await apiPost('/api/agents/update', { agent_id: d.agent, patch: { status: to } });
  toast(to === 'active' ? '已启用' : '已停用（其令牌调用将全部 401）');
  await render(state.sub);
});

registerAction('agents:delete', async d => {
  const act = await modal(`删除智能体 ${d.name}`,
    `<div>删除后其令牌立即失效、注册记录移除（历史调用日志保留）。输入名称确认：</div>
     <input type="text" id="m-del-confirm" placeholder="重复输入智能体名称" style="width:100%">`,
    { okText: '永久删除', okClass: 'no', validate: f =>
        f['m-del-confirm'].trim() === d.name ? '' : '输入与名称不一致' });
  if (!act) return;
  await apiPost('/api/agents/delete', { agent_id: d.agent });
  toast('智能体已删除');
  await render(state.sub);
});

// ---------------------------------------------------------------- 渲染入口
export async function render(sub) {
  if (sub) state.sub = sub;
  const body = $('#agent-body');
  body.innerHTML = '<div class="empty-note">加载中…</div>';
  try {
    if (state.sub === 'access') { body.innerHTML = await renderAccess(); await loadAccessTable(); }
    else if (state.sub === 'prompts') { body.innerHTML = await renderPrompts(); bindPrompts(); }
    else if (state.sub === 'runs') { await renderRuns(); }   // 运行监控自渲染（分页容器多层）
    else { body.innerHTML = await renderConnect(); bindConnect(); }
  } catch (e) {
    body.innerHTML = `<div class="empty-note">加载失败：${esc(e.message)}</div>`;
  }
  $$('#agent-subtabs button').forEach(b =>
    b.classList.toggle('on', b.dataset.sub === (state.sub || 'connect')));
}

export async function loadAgents(params) {
  const sub = (params && params.sub) || state.sub || 'connect';
  state.sub = sub;
  await render();
}
