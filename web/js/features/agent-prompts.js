// 智能体子页：提示词（两栏布局 · 左栏角色列表带徽标 · 变量点击插入 · 历史/复制/接入包）
import { $, esc, $$ } from '../core/dom.js';
import { api, apiPost, rawGet } from '../core/api.js';
import { toast } from '../core/toast.js';
import { modal } from '../core/modal.js';
import { registerAction } from '../core/actions.js';
import { getProject, setProject } from '../core/project.js';
import {
  ROLE_CN, state, ensureContract, fetchKit,
  buildAgentKitMarkdown, downloadText, copyText,
} from './agent-common.js';

const PROMPT_VARS = ['project', 'agent_name', 'role_name', 'server_url', 'repo_path',
                     'allowed_tools', 'allowed_tool_count', 'scope_summary'];

let meta = {};   // role -> {source, version}（左栏徽标用）

async function loadMeta(roles, project) {
  meta = {};
  await Promise.all(roles.map(async r => {
    try {
      const p = await rawGet('/api/prompts', { role: r, project });
      meta[r] = { source: p.source, version: p.version };
    } catch (_) { meta[r] = { source: 'default', version: 0 }; }
  }));
}

export async function renderPrompts() {
  const c = await ensureContract();
  if (!state.promptProject) state.promptProject = getProject();
  const roles = Object.keys(c.rolePresets);
  await loadMeta(roles, state.promptProject);
  const role = state.promptRole || roles[0];
  state.promptRole = role;
  const p = await rawGet('/api/prompts', { role, project: state.promptProject });

  // 项目下拉（作用项目 = 提示词覆盖挂在哪个项目上）
  const pj = await api('/api/projects');
  const projOptions = (pj.projects || []).map(x =>
    `<option value="${esc(x)}"${x === state.promptProject ? ' selected' : ''}>${esc(x)}</option>`).join('');

  // 左栏：角色列表（带徽标：内置模板 / 覆盖 vN）
  const roleList = roles.map(r => {
    const m = meta[r] || {};
    const badge = m.source === 'override'
      ? `<span class="badge override">自定义版本 v${esc(m.version)}</span>`
      : `<span class="badge builtin">内置模板</span>`;
    return `<div class="prompt-role${r === role ? ' on' : ''}" data-action="agents:prompt-role" data-role="${esc(r)}">
      <div>${esc(ROLE_CN[r] || r)}</div>${badge}</div>`;
  }).join('');

  const varPills = PROMPT_VARS.map(v =>
    `<code class="var-pill" data-action="agents:prompt-insert-var" data-var="${esc(v)}" title="点击插入到光标处">{{${v}}}</code>`).join(' ');

  return `
  <div class="prompt-layout">
    <div class="prompt-left">${roleList}</div>
    <div class="prompt-right">
      <div class="toolbar" style="flex-wrap:wrap">
        <b style="font-size:15px">${esc(ROLE_CN[role] || role)}</b>
        <label class="hint" style="margin:0">作用项目
          <select data-action="agents:prompt-project" id="prompt-project">${projOptions}</select>
        </label>
        <span class="hint" style="margin:0">${p.source === 'override'
          ? `项目覆盖 v${esc(p.version)} · ${esc(p.saved_at || '')} 由 ${esc(p.saved_by || '')} 保存`
          : '内置默认（未做项目覆盖）'}</span>
        <span style="margin-left:auto;display:flex;gap:4px;flex-wrap:wrap">
          <button class="btn" data-action="agents:prompt-history" data-role="${esc(role)}">查看历史</button>
          <button class="btn" data-action="agents:prompt-copy" data-role="${esc(role)}">复制提示词</button>
          <button class="btn" data-action="agents:prompt-kit" data-role="${esc(role)}">生成接入包</button>
        </span>
      </div>
      <div class="hint" style="margin:4px 0">可用变量（点击插入；未知变量原样保留并在接入包生成时提示）：${varPills}</div>
      <textarea id="prompt-md" rows="22" spellcheck="false"
        style="width:100%;font-family:ui-monospace,Menlo,monospace;font-size:12px;line-height:1.7;border:1px solid var(--line);border-radius:6px;background:var(--card);padding:8px">${esc(p.md)}</textarea>
      <div class="toolbar" style="margin-top:6px">
        <button class="btn ok" data-action="agents:prompt-save" data-role="${esc(role)}">保存为新版本</button>
        ${p.source === 'override' ? `<button class="btn" data-action="agents:prompt-reset" data-role="${esc(role)}">恢复内置默认</button>` : ''}
      </div>
      <div style="font-size:13px;margin:8px 0 4px"><b>渲染预览</b>（按管理员视角填充变量；智能体经 MCP 拉取时按其自身授权渲染）</div>
      <pre class="mono" id="prompt-preview" style="white-space:pre-wrap;max-height:340px;overflow:auto">加载中…</pre>
    </div>
  </div>`;
}

export async function refreshPromptPreview() {
  const kit = await fetchKit(state.promptRole || 'dev', state.promptProject || getProject());
  const el = $('#prompt-preview');
  if (el) el.textContent = kit.rendered_prompt || '';
}

// 渲染后绑定非 click 交互（select change）
export function bindPrompts() {
  const sel = $('#prompt-project');
  if (sel) sel.onchange = () => { state.promptProject = sel.value; rerender(); };
  refreshPromptPreview();
}

registerAction('agents:prompt-role', d => { state.promptRole = d.role; return rerender(); });
registerAction('agents:prompt-project', () => {
  const sel = $('#prompt-project');
  if (sel) state.promptProject = sel.value;
  return rerender();
});

async function rerender() {
  const m = await import('../views/agents.js');
  return m.loadAgents({ sub: 'prompts' });
}

// 变量点击插入（光标处）
registerAction('agents:prompt-insert-var', d => {
  const ta = $('#prompt-md');
  if (!ta) return;
  const text = `{{${d.var}}}`;
  const s = ta.selectionStart ?? ta.value.length, e2 = ta.selectionEnd ?? s;
  ta.value = ta.value.slice(0, s) + text + ta.value.slice(e2);
  ta.selectionStart = ta.selectionEnd = s + text.length;
  ta.focus();
});

registerAction('agents:prompt-save', async d => {
  const ta = $('#prompt-md');
  if (!ta || !ta.value.trim()) { toast('提示词正文不能为空'); return; }
  const j = await apiPost('/api/prompts/save', {
    role: d.role, project: state.promptProject || getProject(), md: ta.value,
  });
  toast(`已保存为 v${j.version}，通过 MCP 拉取的智能体下次调用生效`);
  await rerender();
});

registerAction('agents:prompt-reset', async d => {
  await apiPost('/api/prompts/reset', { role: d.role, project: state.promptProject || getProject() });
  toast('已恢复内置默认模板');
  await rerender();
});

registerAction('agents:prompt-copy', async () => {
  const ta = $('#prompt-md');
  if (!ta) return;
  toast((await copyText(ta.value)) ? '已复制提示词' : '复制失败：浏览器未授权剪贴板');
});

registerAction('agents:prompt-history', async d => {
  const p = await rawGet('/api/prompts', { role: d.role, project: state.promptProject || getProject() });
  const rows = (p.history || []).slice().reverse().map(h =>
    `<tr><td style="padding:3px 8px;white-space:nowrap">v${esc(h.version)}</td><td style="padding:3px 8px;white-space:nowrap">${esc(h.at || '')}</td>
     <td style="padding:3px 8px">${esc(h.by || '')}</td><td style="padding:3px 8px">${esc(h.project || '')}</td></tr>`).join('');
  await modal(`${ROLE_CN[d.role] || d.role} · 版本历史（最近 10 版）`,
    rows ? `<table style="width:100%;font-size:12.5px"><tr><th align="left">版本</th><th align="left">保存时间</th><th align="left">保存人</th><th align="left">项目</th></tr>${rows}</table>`
         : '<i style="color:var(--sub)">暂无历史版本</i>',
    { okText: '关闭', noCancel: true });
});

registerAction('agents:prompt-kit', async d => {
  toast('接入包生成中…');
  const saveRole = state.kitRole;
  state.kitRole = d.role;
  const md = await buildAgentKitMarkdown(d.role);
  state.kitRole = saveRole;
  await modal(`完整接入包 · ${ROLE_CN[d.role] || d.role}`,
    `<div class="toolbar" style="margin:0 0 6px;gap:6px">
       <button class="btn" style="padding:1px 10px" data-action="agents:copy-md">复制</button>
       <button class="btn ok" style="padding:1px 10px" data-action="agents:download-kit" data-role="${esc(d.role)}">下载 agent-kit-${esc(d.role)}.md</button>
     </div>
     <pre class="mono" id="agent-kit-md" style="white-space:pre-wrap">${esc(md)}</pre>`,
    { okText: '关闭', noCancel: true, wide: true });
});
