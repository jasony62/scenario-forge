// 智能体面板：四个子页（权限与令牌 / 接入配置 / 提示词 / 运行监控）
import { $, esc, $$ } from '../core/dom.js';
import { api, apiPost, rawGet } from '../core/api.js';
import { toast } from '../core/toast.js';
import { modal } from '../core/modal.js';
import { registerAction } from '../core/actions.js';
import { relTime } from '../core/labels.js';
import { getProject } from '../core/project.js';
import { navigateTo } from '../core/router.js';

let ROLE_PRESETS = {};      // 契约角色预设（能力组模板）
let GROUPS = [];            // 能力组顺序
const state = { sub: 'access', promptRole: '', kit: null };

const ROLE_CN = {
  scene_manage: '场景管理', demand_flow: '需求发生', dev: '开发', eval: '评估', custom: '自定义',
};
const GROUP_CN = {
  read: '只读查询', scenario_edit: '场景提案', suite: '组卷关卷',
  demand: '需求卡流转', eval: '评估回写', admin: '（管理）',
};
const STATUS_CN2 = { active: '启用', inactive: '停用', running: '运行中', completed: '已完成', failed: '已失败', stalled: '疑似中断' };
const EVENT_CN = { ok: '成功', fail: '失败', denied: '被拒' };

async function ensureContract() {
  if (ROLE_PRESETS.scene_manage) return;
  const j = await rawGet('/openapi.json');
  ROLE_PRESETS = (j['x-sf-role-presets'] || {});
  GROUPS = Object.keys((j['x-sf-tool-groups'] || {}));
}

// ---------------------------------------------------------------- 令牌「只显示一次」弹窗
async function showTokenOnce(title, token, agentName) {
  const act = await modal(title,
    `<div class="token-warn">⚠️ 令牌明文仅此一次显示，请立即复制保存（服务端只存哈希，离开本窗即无法找回）。遗失只能轮换重发。</div>
     <pre class="mono" id="m-token-box" style="user-select:all">${esc(token)}</pre>
     <div style="margin-top:8px;font-size:12.5px;color:var(--sub)">用途：智能体 ${esc(agentName)} 的 MCP/HTTP 凭据（Bearer 头或 X-SF-Agent-Token）。</div>`,
    { okText: '我已保存', noCancel: true, wide: true });
  if (act !== null) toast('请妥善保管令牌');
}

// ---------------------------------------------------------------- 子页：权限与令牌
async function renderAccess() {
  await ensureContract();
  const [aj, project] = [await api('/api/agents'), getProject()];
  const agents = aj.agents || [];
  const rows = agents.map(a => {
    const st = a.status === 'active';
    const scopes = Object.entries(a.scopes || {}).map(([p, gs]) =>
      `<div style="font-size:12px">${esc(p)}：${gs.length ? gs.map(g => esc(GROUP_CN[g] || g)).join('、') : '<i style="color:var(--sub)">（无能力组）</i>'}</div>`).join('') || '<i style="color:var(--sub)">未授权任何项目</i>';
    const stat = a.stats_24h || { calls: 0, failed: 0, denied: 0 };
    return `<tr>
      <td><b>${esc(a.display_name || a.name)}</b><div style="font-size:11.5px;color:var(--sub)">${esc(a.agent_id)} · ${esc(ROLE_CN[a.role] || a.role)}</div></td>
      <td>${st ? '✅ 启用' : '⛔ 停用'}${a.expires_at ? `<div style="font-size:11.5px">到期 ${esc(a.expires_at.slice(0, 10))}</div>` : ''}</td>
      <td>${scopes}</td>
      <td style="white-space:nowrap">${stat.calls} 次<div style="font-size:11.5px;color:var(--sub)">失败 ${stat.failed} · 被拒 ${stat.denied}</div></td>
      <td style="white-space:nowrap">${a.last_seen_at ? esc(relTime(a.last_seen_at)) : '<span style="color:var(--sub)">从未调用</span>'}<div style="font-size:11.5px;color:var(--sub)">${esc(a.token_prefix || '')}</div></td>
      <td style="white-space:nowrap;display:flex;flex-wrap:wrap;gap:4px">
        <button class="btn" style="padding:1px 8px;font-size:12px" data-action="agents:rotate" data-agent="${esc(a.agent_id)}" data-name="${esc(a.name)}" title="旧令牌立即失效">轮换令牌</button>
        <button class="btn" style="padding:1px 8px;font-size:12px" data-action="agents:test" data-agent="${esc(a.agent_id)}">测试连接</button>
        <button class="btn" style="padding:1px 8px;font-size:12px" data-action="agents:edit" data-agent="${esc(a.agent_id)}">改权限</button>
        <button class="btn ${st ? 'no' : ''}" style="padding:1px 8px;font-size:12px" data-action="agents:toggle" data-agent="${esc(a.agent_id)}" data-status="${esc(a.status)}">${st ? '停用' : '启用'}</button>
        <button class="btn no" style="padding:1px 8px;font-size:12px" data-action="agents:delete" data-agent="${esc(a.agent_id)}" data-name="${esc(a.name)}">删除</button>
      </td></tr>`;
  }).join('');
  return `
    <div class="toolbar">
      <button class="btn ok" data-action="agents:create">＋ 新建智能体并签发令牌</button>
      <span class="hint" style="margin:0">当前项目 <b>${esc(project)}</b>：新建默认授权本项目；多项目授权在创建后用「改权限」追加。</span>
    </div>
    ${agents.length ? `<table><tr><th>智能体</th><th>状态</th><th>授权范围（项目 × 能力组）</th><th>近 24h 调用</th><th>最近活跃 / 令牌前缀</th><th>操作</th></tr>${rows}</table>`
      : `<div class="empty-note">还没有接入的智能体。点「新建智能体并签发令牌」开始：选角色预设 → 授权本项目能力组 → 复制一次性令牌发给智能体。</div>`}
    <details class="hint" style="padding:8px 12px;border:1px dashed var(--line);border-radius:6px;margin-top:10px">
      <summary style="cursor:pointer">权限边界说明（务必阅读）</summary>
      <div style="padding-top:6px">
        · 能力组到工具的映射由契约单点定义：只读查询 / 场景提案 / 组卷关卷 / 需求卡流转 / 评估回写。<br>
        · 审批（approve/reject）、删除项目/画像/需求卡为<b>人专属</b>：智能体即使被误授权也会被服务端 403 拒绝。<br>
        · 令牌只存哈希（sha256），明文仅创建/轮换时返回一次；轮换后旧令牌即时失效。<br>
        · 本系统定位是<b>协作约束而非多租户强隔离</b>：对不可信方部署时须开 --token、MCP 只走 HTTP 网关、数据目录收权。
      </div>
    </details>`;
}

function scopeEditorHtml(presetRole, current = {}) {
  const preset = new Set((ROLE_PRESETS[presetRole] || {}).groups || []);
  const projGroups = current[getProject()] || [...preset];
  const boxes = GROUPS.filter(g => g !== 'admin').map(g =>
    `<label style="display:flex;gap:5px;align-items:center;font-size:13px;padding:2px 0">
       <input type="checkbox" name="ag-group" value="${esc(g)}"${projGroups.includes(g) ? ' checked' : ''}> ${esc(GROUP_CN[g] || g)} <span style="color:var(--sub);font-size:11px">${esc(g)}</span>
     </label>`).join('');
  const others = Object.entries(current).filter(([p]) => p !== getProject())
    .map(([p, gs]) => `${p}:${gs.join(',')}`).join('; ');
  return `
    <div style="margin-top:6px">授权本项目 <b>${esc(getProject())}</b> 的能力组：</div>
    <div style="display:flex;flex-wrap:wrap;gap:2px 16px;margin:4px 0 8px">${boxes}</div>
    <div>其余项目（可留空；格式 <code>项目名:能力组,能力组;项目名:能力组</code>）：</div>
    <input type="text" id="m-ag-others" placeholder="例：ontology_agent:read,scenario_edit" value="${esc(others)}" style="width:100%">`;
}

function collectScopes(fields) {
  const groups = $$('#modal-body input[name="ag-group"]:checked').map(x => x.value);
  const scopes = { [getProject()]: groups };
  const others = (fields['m-ag-others'] || '').trim();
  if (others) {
    for (const part of others.split(';')) {
      const [p, gs] = part.split(':');
      if (!p || !gs) throw new Error('其他项目格式不正确：应为 项目名:能力组,能力组（分号分隔多项）');
      scopes[p.trim()] = gs.split(',').map(x => x.trim()).filter(Boolean);
    }
  }
  if (!Object.values(scopes).some(gs => gs && gs.length)) throw new Error('至少勾选一个能力组（纯只读也需要勾「只读查询」）');
  return scopes;
}

registerAction('agents:create', async () => {
  await ensureContract();
  const roles = Object.keys(ROLE_PRESETS);
  const act = await modal('新建智能体并签发令牌',
    `<div style="display:grid;grid-template-columns:110px 1fr;gap:8px;align-items:center;margin-bottom:4px">
       <label>名称</label><input type="text" id="m-ag-name" placeholder="如 scenario-agent-01">
       <label>角色预设</label><select id="m-ag-role">${roles.map(r => `<option value="${esc(r)}" data-role="${esc(r)}">${esc(ROLE_CN[r] || r)} — ${esc((ROLE_PRESETS[r] || {}).desc || '')}</option>`).join('')}</select>
       <label>有效期</label><input type="text" id="m-ag-exp" placeholder="天数（留空=永不过期）">
       <label>备注</label><input type="text" id="m-ag-notes" placeholder="用途说明（可选）">
     </div>
     <div id="m-ag-scope">${scopeEditorHtml(roles[0])}</div>`,
    { okText: '创建并签发令牌', wide: true,
      afterOpen: () => {
        const sel = $('#m-ag-role');
        const reScope = () => { $('#m-ag-scope').innerHTML = scopeEditorHtml(sel.value); };
        sel.addEventListener('change', reScope);
        return null;
      },
      onSubmit: async fields => {
        const scopes = collectScopes(fields);
        const days = parseInt(fields['m-ag-exp'] || '', 10);
        const j = await apiPost('/api/agents/create', {
          name: fields['m-ag-name'].trim(), role: fields['m-ag-role'],
          scopes, expires_days: Number.isFinite(days) && days > 0 ? days : null,
          notes: fields['m-ag-notes'].trim(),
        });
        await showTokenOnce('令牌已签发（仅此一次）', j.token, j.agent.name);
        await render();
        return true;
      } });
  if (act) ; // 渲染已在 onSubmit 内完成
});

registerAction('agents:rotate', async d => {
  const j = await apiPost('/api/agents/rotate-token', { agent_id: d.agent });
  await showTokenOnce('令牌已轮换（仅此一次）', j.token, d.name);
  toast('旧令牌已即时失效，请通知智能体更新配置');
  await render();
});

registerAction('agents:test', async d => {
  const j = await apiPost('/api/agent-kit/test', { agent_id: d.agent });
  const errs = (j.errors || []).map(e => `<li><b>${esc(e.code)}</b>：${esc(e.hint)}</li>`).join('') || '<li>无异常</li>';
  await modal(`测试连接 — ${d.agent}`,
    `<div style="font-size:13.5px;line-height:1.9">
       结果：<b style="color:${j.ok ? 'var(--ok,var(--ink))' : 'var(--warn)'}">${j.ok ? '✅ 可正常调用' : '⚠️ 存在问题'}</b><br>
       智能体：<b>${esc((j.agent || {}).display_name || '')}</b>（${esc(d.agent)}）· 服务版本 ${esc(j.server_version)} · 延迟 ${esc(j.latency_ms)}ms<br>
       可用工具 ${((j.allowed_tools || []).length)} 个；提示词 ${j.prompt_ok ? '✓' : '✗'}<br>
       问题清单：<ul style="margin:4px 0 0 18px">${errs}</ul>
     </div>`, { okText: '关闭', noCancel: true, wide: true });
});

registerAction('agents:edit', async d => {
  await ensureContract();
  const aj = await api('/api/agents');
  const a = (aj.agents || []).find(x => x.agent_id === d.agent);
  if (!a) { toast('智能体不存在（可能已被删除）'); return; }
  const act = await modal(`修改授权 — ${a.name}`,
    `<div style="margin-bottom:6px">角色与状态：</div>
     <div style="display:grid;grid-template-columns:110px 1fr;gap:8px;align-items:center">
       <label>角色预设</label><select id="m-ag-role">${Object.keys(ROLE_PRESETS).map(r => `<option value="${esc(r)}"${r === a.role ? ' selected' : ''}>${esc(ROLE_CN[r] || r)}</option>`).join('')}</select>
       <label>状态</label><select id="m-ag-status"><option value="active"${a.status === 'active' ? ' selected' : ''}>启用</option><option value="inactive"${a.status === 'inactive' ? ' selected' : ''}>停用</option></select>
     </div>
     <div id="m-ag-scope">${scopeEditorHtml(a.role, a.scopes || {})}</div>`,
    { okText: '保存修改', wide: true,
      onSubmit: async fields => {
        const scopes = collectScopes(fields);
        await apiPost('/api/agents/update', {
          agent_id: a.agent_id,
          patch: { role: fields['m-ag-role'], status: fields['m-ag-status'], scopes },
        });
        toast('已更新授权');
        await render();
        return true;
      } });
  if (act) ;
});

registerAction('agents:toggle', async d => {
  const to = d.status === 'active' ? 'inactive' : 'active';
  await apiPost('/api/agents/update', { agent_id: d.agent, patch: { status: to } });
  toast(to === 'active' ? '已启用' : '已停用（其令牌调用将全部 401）');
  await render();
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
  await render();
});

// ---------------------------------------------------------------- 子页：接入配置
async function renderConnect() {
  await ensureContract();
  const aj = await api('/api/agents');
  const agents = aj.agents || [];
  const roles = Object.keys(ROLE_PRESETS);
  const roleSel = roles.map(r => `<label style="display:inline-flex;gap:4px;align-items:center;padding:2px 10px;font-size:13px">
      <input type="radio" name="kit-role" value="${esc(r)}"${r === 'scene_manage' ? ' checked' : ''}>${esc(ROLE_CN[r] || r)}</label>`).join('');
  return `
    <div class="detail" style="border-style:dashed">
      <h3>🤖 接入外部智能体</h3>
      <div class="row"><b>是什么</b>为外部智能体（如 TeleAgent/Claude 等 MCP 客户端）发放一次性令牌，按项目授权能力组；调用统一经服务端鉴权并记录日志与运行轨迹。</div>
      <div class="row"><b>三步接入</b>① 「权限与令牌」页新建智能体拿到令牌 → ② 本页选角色生成接入包（MCP 配置+提示词）→ ③ 把配置与令牌交给智能体，用 sf_whoami 自检。</div>
      <div class="row"><b>先去做</b><button class="btn" style="padding:1px 10px" data-action="nav:go-agents-access">去创建智能体 →</button></div>
    </div>
    <div class="toolbar" style="margin-top:10px">
      <span style="font-size:13px">选择角色生成接入包：</span>${roleSel}
      <button class="btn ok" data-action="agents:kit-gen">生成接入包</button>
    </div>
    <div id="agent-kit-box">${state.kit ? kitHtml(state.kit) : '<div class="empty-note">选择角色后点「生成接入包」：得到 MCP 配置 JSON 与渲染后的提示词。</div>'}</div>
    ${agents.length ? '' : ''}`;
}

function kitHtml(kit) {
  return `<details open style="margin-top:8px;border:1px dashed var(--line);border-radius:8px;padding:8px 12px">
    <summary style="cursor:pointer;font-size:13px"><b>MCP 配置</b>（mcpServers；把 <code>SF_AGENT_TOKEN</code> 换成实际令牌）</summary>
    <div class="toolbar" style="margin:6px 0"><button class="btn" style="padding:1px 8px;font-size:12px" data-action="agents:copy" data-target="kit-mcp">复制</button></div>
    <pre class="mono" id="kit-mcp">${esc(kit.mcp_json)}</pre>
  </details>
  <details open style="margin-top:8px;border:1px dashed var(--line);border-radius:8px;padding:8px 12px">
    <summary style="cursor:pointer;font-size:13px"><b>渲染后的提示词</b>（角色 ${esc(ROLE_CN[kit.role] || kit.role)} · 项目 ${esc(getProject())} · ${esc((kit.tool_list || []).length)} 个工具；变量已填充）</summary>
    <div class="toolbar" style="margin:6px 0"><button class="btn" style="padding:1px 8px;font-size:12px" data-action="agents:copy" data-target="kit-prompt">复制</button></div>
    <pre class="mono" id="kit-prompt" style="white-space:pre-wrap">${esc(kit.rendered_prompt)}</pre>
    ${kit.warnings && kit.warnings.length ? `<div class="hint">⚠️ ${kit.warnings.map(esc).join('；')}</div>` : ''}
  </details>
  <div class="hint">授权范围摘要：${esc(kit.scope_summary)}</div>`;
}

registerAction('agents:kit-gen', async () => {
  const role = ($$('input[name="kit-role"]').find(x => x.checked) || {}).value || 'scene_manage';
  state.kit = await rawGet('/api/agent-kit', { role, project: getProject() }) ;
  await render('connect');
  toast(`已生成 ${ROLE_CN[role] || role} 接入包`);
});

registerAction('agents:copy', async d => {
  const el = document.getElementById(d.target);
  if (!el) return;
  try {
    await navigator.clipboard.writeText(el.textContent);
    toast('已复制到剪贴板');
  } catch (_) { toast('复制失败：浏览器未授权剪贴板'); }
});

// ---------------------------------------------------------------- 子页：提示词
async function renderPrompts() {
  await ensureContract();
  const role = state.promptRole || 'dev';
  const p = await rawGet('/api/prompts', { role, project: getProject() });
  state.promptRole = role;
  const tabs = Object.keys(ROLE_PRESETS).map(r =>
    `<button class="btn${r === role ? ' on' : ''}" style="padding:2px 12px" data-action="agents:prompt-role" data-role="${esc(r)}">${esc(ROLE_CN[r] || r)}</button>`).join('');
  const hist = (p.history || []).slice().reverse().slice(0, 5).map(h =>
    `<li style="color:var(--sub);font-size:12px">v${esc(h.version)} · ${esc(relTime(h.at))} · ${esc(h.by || '')} · ${esc(h.project)}</li>`).join('') || '<li style="color:var(--sub);font-size:12px">暂无历史</li>';
  return `
    <div class="toolbar">${tabs}
      <span class="hint" style="margin:0">来源：${p.source === 'override' ? `项目覆盖（v${esc(p.version)}，${esc(p.saved_at || '')} 由 ${esc(p.saved_by || '')} 保存）` : '内置默认（未做项目覆盖）'}</span>
    </div>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-top:8px">
      <div>
        <div style="font-size:13px;margin-bottom:4px"><b>编辑模板</b>（可用变量：${['project','agent_name','role_name','server_url','repo_path','allowed_tools','allowed_tool_count','scope_summary'].map(v => `<code>{{${v}}}</code>`).join(' ')}；未知变量原样保留）</div>
        <textarea id="prompt-md" rows="22" spellcheck="false" style="width:100%;font-family:ui-monospace,Menlo,monospace;font-size:12px;line-height:1.7;border:1px solid var(--line);border-radius:6px;background:var(--card);padding:8px">${esc(p.md)}</textarea>
        <div class="toolbar" style="margin-top:6px">
          <button class="btn ok" data-action="agents:prompt-save" data-role="${esc(role)}">保存为新版本</button>
          ${p.source === 'override' ? `<button class="btn" data-action="agents:prompt-reset" data-role="${esc(role)}">恢复内置默认</button>` : ''}
        </div>
      </div>
      <div>
        <div style="font-size:13px;margin-bottom:4px"><b>渲染预览</b>（按管理员/角色预设视角填充变量；智能体拉取时按其自身授权渲染）</div>
        <pre class="mono" id="prompt-preview" style="white-space:pre-wrap;max-height:480px;overflow:auto">加载中…</pre>
        <details style="margin-top:6px"><summary style="cursor:pointer;font-size:12.5px">最近版本（${esc(getProject())}）</summary><ul style="margin:4px 0 0 18px">${hist}</ul></details>
      </div>
    </div>`;
}

registerAction('agents:prompt-role', async d => { state.promptRole = d.role; await render('prompts'); });

async function refreshPromptPreview() {
  const kit = await rawGet('/api/agent-kit', { role: state.promptRole || 'dev', project: getProject() });
  const el = $('#prompt-preview');
  if (el) el.textContent = kit.rendered_prompt || '';
}

registerAction('agents:prompt-save', async d => {
  const md = $('#prompt-md').value;
  if (!md.trim()) { toast('提示词正文不能为空'); return; }
  const j = await apiPost('/api/prompts/save', { role: d.role, project: getProject(), md });
  toast(`已保存为 v${j.version}（${getProject()} 项目覆盖）`);
  await render('prompts');
});

registerAction('agents:prompt-reset', async d => {
  await apiPost('/api/prompts/reset', { role: d.role, project: getProject() });
  toast('已恢复内置默认模板');
  await render('prompts');
});

// ---------------------------------------------------------------- 子页：运行监控
async function renderRuns() {
  const project = getProject();
  const [runsJ, ev24, agentsJ] = await Promise.all([
    api('/api/runs'),
    api('/api/agent-activity?limit=500'),
    api('/api/agents'),
  ]);
  const agents = agentsJ.agents || [];
  const events = ev24.items || [];
  const dayAgo = Date.now() - 24 * 3600 * 1000;
  const recent = events.filter(e => new Date(e.ts) >= dayAgo);
  const calls = recent.length;
  const failed = recent.filter(e => e.status === 'fail').length;
  const denied = recent.filter(e => e.status === 'denied').length;
  const activeAgents = new Set(recent.filter(e => e.agent_id && e.agent_id !== 'admin' && e.agent_id !== 'local-anon').map(e => e.agent_id)).size;
  const runs = (runsJ.items || []).filter(r => !project || r.project === project);
  const agentName = id => {
    if (id === 'admin') return '控制台/管理员';
    if (id === 'local-anon') return '本机（未开鉴权）';
    return (agents.find(a => a.agent_id === id) || {}).name || id;
  };
  const runRows = runs.slice(0, 30).map(r => `<tr>
      <td style="font-family:ui-monospace,monospace;font-size:12px">${esc(r.run_id)}${r.run_id ? ` <button class="btn" style="padding:0 6px;font-size:11px" data-action="agents:run-detail" data-run="${esc(r.run_id)}">轨迹</button>` : ''}</td>
      <td>${esc(agentName(r.agent_id))}</td>
      <td>${esc(STATUS_CN2[r.status] || r.status || '')}</td>
      <td style="white-space:nowrap" title="${esc(r.started_at || '')}">${esc(relTime(r.started_at))} 前</td>
      <td style="white-space:nowrap" title="${esc(r.last_heartbeat || '')}">${esc(r.last_heartbeat ? relTime(r.last_heartbeat) + ' 前' : '')}</td>
      <td style="max-width:260px;overflow:hidden;text-overflow:ellipsis">${esc(r.note || '')}</td></tr>`).join('');
  const evRows = events.slice(0, 50).map(e => `<tr${e.status === 'denied' ? ' style="opacity:.75"' : ''}>
      <td style="white-space:nowrap" title="${esc(e.ts)}">${esc(relTime(e.ts))}</td>
      <td>${esc(agentName(e.agent_id))}</td>
      <td style="font-family:ui-monospace,monospace;font-size:12px">${esc(e.tool)}</td>
      <td>${e.group ? esc(GROUP_CN[e.group] || e.group) : '<span style="color:var(--sub)">—</span>'}</td>
      <td>${esc(e.target || '')}</td>
      <td>${EVENT_CN[e.status] || esc(e.status)}${e.error_code ? `<div style="font-size:11px;color:var(--sub)">${esc(e.error_code)}</div>` : ''}</td>
      <td style="white-space:nowrap">${esc(e.duration_ms == null ? '' : e.duration_ms + ' ms')}</td>
      <td style="white-space:nowrap;color:var(--sub);font-size:11.5px">${esc(e.via)}<div>${esc((e.client || '').slice(0, 24))}</div></td></tr>`).join('');
  return `
    <div class="cards">
      <div class="kpi"><div class="num">${calls}</div><div class="lab">近 24h 调用</div></div>
      <div class="kpi"><div class="num">${failed}</div><div class="lab">失败</div></div>
      <div class="kpi"><div class="num">${denied}</div><div class="lab">被拒（越权/人专属）</div></div>
      <div class="kpi"><div class="num">${activeAgents}</div><div class="lab">活跃智能体</div></div>
    </div>
    <div class="toolbar" style="margin-top:10px"><b>运行（run）</b><span class="hint" style="margin:0">run_id 由智能体自报（SF_RUN_ID / sf_heartbeat）；30 分钟无心跳视为“疑似中断”（读时计算）。</span></div>
    ${runs.length ? `<table><tr><th>run_id</th><th>智能体</th><th>状态</th><th>开始</th><th>最近心跳</th><th>备注</th></tr>${runRows}</table>`
      : '<div class="empty-note">暂无运行记录：智能体未传 run_id 时调用只进调用日志，不强行归并。</div>'}
    <div class="toolbar" style="margin-top:12px"><b>调用日志</b><span class="hint" style="margin:0">全部 /api 请求（含越权被拒；不记请求与响应正文），最近 50 条。</span></div>
    ${events.length ? `<table><tr><th>时间</th><th>调用者</th><th>工具/端点</th><th>能力组</th><th>目标</th><th>结果</th><th>耗时</th><th>通道</th></tr>${evRows}</table>`
      : '<div class="empty-note">暂无调用记录。</div>'}`;
}

registerAction('agents:run-detail', async d => {
  const j = await rawGet('/api/run-detail', { run_id: d.run });
  const r = j.run || {};
  const rows = (j.events || []).map(e => `<tr>
      <td style="white-space:nowrap">${esc(relTime(e.ts))} 前</td>
      <td style="font-family:ui-monospace,monospace;font-size:12px">${esc(e.tool)}</td>
      <td>${esc(e.target || '')}</td>
      <td>${EVENT_CN[e.status] || esc(e.status)}</td>
      <td>${esc(e.duration_ms == null ? '' : e.duration_ms + ' ms')}</td></tr>`).join('');
  await modal(`运行轨迹 — ${d.run}`,
    `<div style="font-size:13px;line-height:1.9;margin-bottom:6px">
       状态 <b>${esc(STATUS_CN2[r.status] || r.status || '')}</b> · 项目 ${esc(r.project || '')} · 开始 ${esc(r.started_at || '')} · 最近心跳 ${esc(r.last_heartbeat || '')}<br>
       备注：${esc(r.note || '—')}
     </div>
     ${rows ? `<table><tr><th>时间</th><th>工具</th><th>目标</th><th>结果</th><th>耗时</th></tr>${rows}</table>` : '<i style="color:var(--sub)">无关联事件</i>'}`,
    { okText: '关闭', noCancel: true, wide: true });
});

// ---------------------------------------------------------------- 渲染入口
async function render(sub) {
  if (sub) state.sub = sub;
  const body = $('#agent-body');
  body.innerHTML = '<div class="empty-note">加载中…</div>';
  try {
    if (state.sub === 'connect') body.innerHTML = await renderConnect();
    else if (state.sub === 'prompts') { body.innerHTML = await renderPrompts(); refreshPromptPreview(); }
    else if (state.sub === 'runs') body.innerHTML = await renderRuns();
    else body.innerHTML = await renderAccess();
  } catch (e) {
    body.innerHTML = `<div class="empty-note">加载失败：${esc(e.message)}</div>`;
  }
  $$('#agent-subtabs button').forEach(b =>
    b.classList.toggle('on', b.dataset.sub === (state.sub || 'access')));
}

export async function loadAgents(params) {
  const sub = (params && params.sub) || state.sub || 'access';
  state.sub = sub;
  await render();
  if (sub === 'prompts') refreshPromptPreview();
}
