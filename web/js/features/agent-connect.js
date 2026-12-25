// 智能体子页：接入配置（三步引导 · 角色卡 · 客户端 Tab · 测试连接 · 完整接入包）
import { $, esc, $$ } from '../core/dom.js';
import { api, apiPost, rawGet } from '../core/api.js';
import { toast } from '../core/toast.js';
import { modal } from '../core/modal.js';
import { registerAction } from '../core/actions.js';
import { getProject } from '../core/project.js';
import { fetchAllPaged } from '../core/pagination.js';
import {
  ROLE_CN, ROLE_WRITES, GROUP_CN, state, ensureContract,
  fetchKit, buildAgentKitMarkdown, downloadText, copyText,
} from './agent-common.js';

// 客户端 Tab：JSON 内容一致，仅外层放置说明不同（设计 §7.2）
// http：远程接入（MCP Streamable HTTP，POST /mcp），客户端直接连 URL
const CLIENT_TABS = [
  { key: 'generic', label: '通用 JSON', place: '任何支持 MCP stdio 的客户端：放入其 mcpServers 配置节点。' },
  { key: 'http', label: 'HTTP 远程', place: '远程 / 容器 / 多机共享：客户端直接连 URL（POST /mcp），无需本机 Python 与仓库路径；服务端须以 --token 启动，令牌走 Authorization 头。' },
  { key: 'claude', label: 'Claude Desktop', place: 'macOS：~/Library/Application Support/Claude/claude_desktop_config.json；Windows：%APPDATA%\\Claude\\claude_desktop_config.json。' },
  { key: 'cursor', label: 'Cursor', place: 'Cursor 设置 → MCP → Add Server（或全局 ~/.cursor/mcp.json 的 mcpServers 节点）。' },
  { key: 'cline', label: 'Cline', place: 'VS Code Cline 扩展：cline_mcp_settings.json 的 mcpServers 节点。' },
];

let latestAgents = [];   // 本子页缓存的智能体列表（测试连接下拉用）

export async function renderConnect() {
  const c = await ensureContract();
  const [agents, kit] = await Promise.all([
    fetchAllPaged((limit, offset) => api(`/api/agents?limit=${limit}&offset=${offset}`),
      j => j.agents || [], 500),
    fetchKit(state.kitRole, undefined, state.kitAgent),
  ]);
  // 指定智能体后，以服务端算出的生效角色为准回填（custom / 偏离预设时角色名不同）
  if (kit.agent) state.kitRole = kit.role;
  if (!kit.agent) state.kitAgent = '';
  latestAgents = agents;
  const roles = Object.keys(c.rolePresets);
  const hasAgents = latestAgents.length > 0;

  // ① 角色卡
  const cards = roles.map(r => {
    const on = state.kitRole === r;
    const preset = c.rolePresets[r] || {};
    return `<label class="role-card${on ? ' on' : ''}" data-action="agents:kit-role" data-role="${esc(r)}">
      <div class="rc-name">${esc(ROLE_CN[r] || r)}</div>
      <div class="rc-desc">${esc(preset.desc || '')}</div>
      <div class="rc-groups">默认权限组：${(preset.groups || []).map(g => esc(GROUP_CN[g] || g)).join('、') || '手工勾选'}</div>
      <div class="rc-writes">会写：${esc(ROLE_WRITES[r] || '按勾选的能力组')}</div>
      <span class="rc-prompt-link" data-action="agents:goto-prompt" data-role="${esc(r)}" title="编辑该角色提示词">编辑提示词 →</span>
    </label>`;
  }).join('');

  // ①b 按具体智能体生成：custom 角色没有预设能力组，必须选到令牌本人才有正确的工具清单
  const kitAgentOptions = latestAgents.map(a =>
    `<option value="${esc(a.agent_id)}"${state.kitAgent === a.agent_id ? ' selected' : ''}>${esc(a.display_name || a.name)}（${esc(ROLE_CN[a.effective_role || a.role] || a.role)}${a.role_drift ? ' · 实际 custom' : ''}${a.status !== 'active' ? ' · 已停用' : ''}）</option>`).join('');
  const agentPicker = hasAgents
    ? `<div class="toolbar" style="margin-top:8px;gap:6px">
         <span class="hint" style="margin:0">按具体智能体生成：</span>
         <select id="connect-kit-agent" style="max-width:300px">
           <option value=""${state.kitAgent ? '' : ' selected'}>按角色预设（不绑定令牌）</option>
           ${kitAgentOptions}
         </select>
         <span class="hint" style="margin:0">${state.kitRole === 'custom' && !state.kitAgent ? '<b>custom 没有预设能力组，不选具体智能体会得到 0 工具的接入包。</b>' : '选到具体智能体时，工具清单与权限摘要取自它的真实 scopes。'}</span>
       </div>`
    : '';

  // ② 客户端 Tab + 配置块
  const tabs = CLIENT_TABS.map(t =>
    `<button class="btn${state.connectTab === t.key ? ' on' : ''}" style="padding:2px 12px" data-action="agents:client-tab" data-tab="${esc(t.key)}">${esc(t.label)}</button>`).join('');
  const tabMeta = CLIENT_TABS.find(t => t.key === state.connectTab) || CLIENT_TABS[0];
  const tokenPlaceholder = !hasAgents;
  const isHttp = state.connectTab === 'http';
  const configJson = isHttp ? kit.mcp_http_json : kit.mcp_json;

  // ③ 测试连接
  const agentOptions = latestAgents.map(a =>
    `<option value="${esc(a.agent_id)}">${esc(a.display_name || a.name)}（${esc(ROLE_CN[a.role] || a.role)}${a.status !== 'active' ? ' · 已停用' : ''}）</option>`).join('');
  const testBlock = hasAgents
    ? `<div class="step">
         <div class="step-title">③ 测试连接</div>
         <div class="toolbar" style="margin-top:4px">
           <select id="connect-test-agent" style="max-width:280px">${agentOptions}</select>
           <button class="btn ok" data-action="agents:kit-test">测试连接</button>
         </div>
         <div id="connect-test-result" class="hint" style="margin-top:6px">选一个智能体，服务端会用它的令牌内部调用一次 whoami + contract。</div>
       </div>`
    : `<div class="step dim">
         <div class="step-title">③ 测试连接</div>
         <div class="hint">还没有智能体——先到「权限与令牌」创建并拿到令牌，再回来测试。
           <button class="btn" style="padding:1px 10px" data-action="nav:go-agents-access">去创建 →</button></div>
       </div>`;

  return `
  <div class="connect-steps">
    <div class="step">
      <div class="step-title">① 确定角色</div>
      <div class="role-cards">${cards}</div>
      ${agentPicker}
    </div>
    <div class="step">
      <div class="step-title">② 复制配置</div>
      <div class="toolbar" style="margin-top:4px">${tabs}</div>
      <div class="hint" style="margin:4px 0">${esc(tabMeta.place)}${tokenPlaceholder ? ' · <b>尚未创建令牌</b>：令牌暂为占位符，创建后替换。' : ''}</div>
      <div class="toolbar" style="margin:0 0 4px">
        <button class="btn" style="padding:1px 8px;font-size:12px" data-action="agents:copy" data-target="kit-mcp">复制 JSON</button>
        <span class="hint" style="margin:0">${isHttp ? `端点 ${esc(kit.mcp_http_url || '/mcp')}；协议版本 ${esc((kit.mcp_http_protocols || []).join(' / '))}；远端须以 <code>--token</code> 启动服务。` : '路径已取本机 Python 与仓库绝对路径；多项目授权时建议建多个条目或切换 SF_PROJECT。'}</span>
      </div>
      <pre class="mono${tokenPlaceholder ? ' dimmed' : ''}" id="kit-mcp">${esc(configJson)}</pre>
    </div>
    ${testBlock}
  </div>
  <details class="hint" style="padding:8px 12px;border:1px dashed var(--line);border-radius:6px;margin-top:10px">
    <summary style="cursor:pointer">常见问题</summary>
    <div style="padding-top:6px;font-size:13px;line-height:1.9">
      · <b>command not found</b>：command 字段用 Python 绝对路径（上面 JSON 已带）；<br>
      · <b>stdio 客户端没有输出</b>：先手动 <code>python3 scripts/mcp-server.py</code> 看_stderr 的模式横幅（正常会打印「HTTP 网关模式」或「本机 CLI 直连」）；<br>
      · <b>远程 / 多机怎么接</b>：选「HTTP 远程」Tab，客户端填 url + Authorization 头即可（POST /mcp，Streamable HTTP）；服务端须以 <code>--token</code> 启动，未开 token 时 /mcp 仅本机可连；<br>
      · <b>--token 模式下如何登录控制台</b>：浏览器打开会出现「管理员令牌」配对框，输入启动令牌即可（12 小时免再输），智能体令牌不受影响。
    </div>
  </details>
  <div class="toolbar" style="margin-top:10px">
    <button class="btn ok" data-action="agents:kit-full">生成完整接入包（Markdown）</button>
    <span class="hint" style="margin:0">MCP 配置 + 渲染后提示词 + 权限摘要 + 三步操作 + 常见问题，可复制或下载 agent-kit-${esc(state.kitRole)}.md</span>
  </div>`;
}

// 角色卡「编辑提示词」链接：跳提示词子页并选中该角色（closest 命中最内层 data-action，不触发卡片选择）
registerAction('agents:goto-prompt', d => {
  state.promptRole = d.role;
  return import('../views/agents.js').then(m => m.loadAgents({ sub: 'prompts' }));
});

// 切换角色卡 / 客户端 Tab
registerAction('agents:kit-role', d => { state.kitRole = d.role; state.kitAgent = ''; return rerender(); });
// 具体智能体下拉：select 用 change 事件（click 委托读不到新值）
export function bindConnect() {
  const sel = document.getElementById('connect-kit-agent');
  if (!sel) return;
  sel.addEventListener('change', () => {
    state.kitAgent = sel.value;
    rerender().catch(err => console.error('[agents] kit agent', err));
  });
}
registerAction('agents:client-tab', d => { state.connectTab = d.tab; return rerender(); });

async function rerender() {
  const m = await import('../views/agents.js');
  return m.loadAgents({ sub: 'connect' });
}

// 复制配置 JSON
registerAction('agents:copy', async d => {
  const el = document.getElementById(d.target);
  if (!el) return;
  toast((await copyText(el.textContent)) ? '已复制到剪贴板' : '复制失败：浏览器未授权剪贴板');
});

// 测试连接（§7.2：成功行 / 失败提示表）
registerAction('agents:kit-test', async () => {
  const sel = $('#connect-test-agent');
  const aid = sel ? sel.value : '';
  if (!aid) return;
  const box = $('#connect-test-result');
  if (box) box.innerHTML = '测试中…';
  let j;
  try {
    j = await apiPost('/api/agent-kit/test', { agent_id: aid });
  } catch (e) {
    // 404=智能体/令牌不存在；网络层失败按连接类提示
    const code = e.httpStatus ? 'VALIDATION' : 'CONN_REFUSED';
    if (box) box.innerHTML = failHtml(code, e.message);
    return;
  }
  const agent = j.agent || {};
  const toolCount = (j.allowed_tools || []).length;
  if (j.ok) {
    if (box) box.innerHTML = `<span class="ok-line">✅ 已连接</span> · 身份 <b>${esc(agent.display_name || agent.name)}</b> · 角色 ${esc(ROLE_CN[agent.role] || agent.role)} · 可访问项目 ${esc(Object.keys(agent.scopes || {}).join('、') || '—')} · 可用工具 ${toolCount}/38 · 延迟 ${esc(j.latency_ms)}ms`;
    return;
  }
  // 失败提示表（§7.2）
  const code = (j.errors || [])[0]?.code || 'VALIDATION';
  const hint = (j.errors || [])[0]?.hint || '';
  if (box) box.innerHTML = failHtml(code, hint);
});

function failHtml(code, hint) {
  const table = {
    UNAUTHORIZED: '令牌无效、已停用或已过期——到「<a href="javascript:void(0)" data-action="nav:go-agents-access" style="color:var(--accent)">权限与令牌</a>」轮换一个',
    FORBIDDEN_SCOPE: '该智能体没有当前项目的权限——在「权限与令牌」编辑权限，勾选项目后重试',
    TIMEOUT: '服务响应超时——检查本机端口占用或防火墙',
    CONN_REFUSED: `服务未启动或不可达——请在仓库目录运行 <code>python3 scripts/server.py --port 8765</code><br><span style="color:var(--sub)">${esc(hint || '')}</span>`,
  };
  const body = table[code] || (hint ? esc(hint) : '测试未通过，请检查配置后重试');
  return `<span class="warn-line">⚠️ 测试失败（${esc(code)}）</span>：${body}`;
}

// 生成完整接入包（§7.2 页尾 + §8.3）
registerAction('agents:kit-full', async () => {
  toast('接入包生成中…');
  const md = await buildAgentKitMarkdown(state.kitRole, state.kitAgent);
  const roleCn = ROLE_CN[state.kitRole] || state.kitRole;
  await modal(`完整接入包 · ${roleCn}`,
    `<div class="toolbar" style="margin:0 0 6px;gap:6px">
       <button class="btn" style="padding:1px 10px" data-action="agents:copy-md">复制</button>
       <button class="btn ok" style="padding:1px 10px" data-action="agents:download-kit" data-role="${esc(state.kitRole)}">下载 agent-kit-${esc(state.kitRole)}.md</button>
       <span class="hint" style="margin:0">把整份 Markdown 交给负责接入的智能体/同事即可独立完成接入。</span>
     </div>
     <pre class="mono" id="agent-kit-md" style="white-space:pre-wrap">${esc(md)}</pre>`,
    { okText: '关闭', noCancel: true, wide: true });
});

registerAction('agents:copy-md', async () => {
  const el = document.getElementById('agent-kit-md');
  if (!el) return;
  toast((await copyText(el.textContent)) ? '已复制接入包 Markdown' : '复制失败：浏览器未授权剪贴板');
});

registerAction('agents:download-kit', async d => {
  const md = document.getElementById('agent-kit-md');
  if (!md) return;
  downloadText(`agent-kit-${d.role}.md`, md.textContent);
  toast(`已下载 agent-kit-${d.role}.md`);
});
