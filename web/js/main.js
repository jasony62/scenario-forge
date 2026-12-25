// 应用入口：装配面板路由、项目切换、项目/术语等全局动作
import { $, $$, esc } from './core/dom.js';
import { api, apiPost } from './core/api.js';
import { getProject, setProject } from './core/project.js';
import { toast } from './core/toast.js';
import { modal, closeModal } from './core/modal.js';
import { registerAction, installActions } from './core/actions.js';
import { resetMeta } from './core/meta.js';
import { resetPages, fetchAllPaged } from './core/pagination.js';
import { registerPanel, navigateTo, getCurrentPanel } from './core/router.js';

import { loadOverview } from './views/overview.js';
import { loadGrid } from './views/grid.js';
import { loadScenarios } from './views/scenarios.js';
import { loadPending } from './views/pending.js';
import { loadSuites } from './views/suites.js';
import { loadDemands } from './views/demands.js';
import { loadLedger } from './views/ledger.js';
import { loadAgents } from './views/agents.js';

// 以下模块在加载时注册各自 data-action（详情/提案表单）
import './features/scenario-detail.js';
import './features/scenario-form.js';
import './features/suite-detail.js';
import './features/demand-detail.js';
import './features/report-detail.js';
import './features/report-form.js';

registerPanel('overview', loadOverview);
registerPanel('grid', loadGrid);
registerPanel('scenarios', loadScenarios);
registerPanel('pending', loadPending);
registerPanel('suites', loadSuites);
registerPanel('demands', loadDemands);
registerPanel('ledger', loadLedger);
registerPanel('agents', loadAgents);

const PANEL_CONTAINERS = [
  '#kpis', '#overview-detail', '#setup-wizard', '#agent-wizard',
  '#grid-cells', '#axis-list', '#persona-list', '#rubric-body',
  '#sc-table', '#pending-list', '#suite-list', '#demand-list', '#ledger-table',
  '#agent-body',
];

function clearPanels(text) {
  PANEL_CONTAINERS.forEach(sel => {
    const el = $(sel);
    if (el) el.innerHTML = `<div class="empty-note" style="padding:8px">${esc(text)}</div>`;
  });
}

async function loadProjects() {
  try {
    const j = await api('/api/projects');
    const projects = j.projects || [];
    if (!projects.includes(getProject())) setProject(projects[0] || 'default');
    const sel = $('#proj-select');
    const cur = getProject();
    sel.innerHTML = projects.map(p =>
      `<option value="${esc(p)}"${p === cur ? ' selected' : ''}>${esc(p)}</option>`).join('');
    sel.value = cur;
  } catch (_) { /* 服务未起时静默 */ }
}

async function reloadCurrentPanel() {
  await navigateTo(getCurrentPanel(), { updateHash: false });
}

async function switchProject(name) {
  setProject(name);
  resetMeta();
  resetPages();
  clearPanels('切换项目加载中…');
  await loadProjects();
  $('#proj-select').value = getProject();
  await reloadCurrentPanel();
}

async function openGlossary() {
  await modal('术语与编号说明',
    `<table style="width:100%;font-size:12.5px;border-collapse:collapse">
     ${[['场景 SC-xxx', '从真实用户卡点提炼的考题（七字段：画像/任务/预期结果/失败模式/判据等）'],
        ['画像 / 锚点', '谁来用：如「新手用户」；锚点是身份描述，负面属性是其短板'],
        ['任务轴', '做哪类事：如 T1 核心任务；权重用于组卷配比'],
        ['判据 rubric', '评估打分的尺子：五维加权 + F1–F4 失败分级'],
        ['提案 / 待审变更', '所有库变更先落待审区，人批准后入库（低影响可自动）'],
        ['组卷 build-suite', '按规则从活库抽场景生成场景集：失败优先→画像保底每画像≥2→轴配比→封顶 12'],
        ['场景集 SUITE-xxx', '一次迭代的冻结输入，生成后收录不变（状态：已组卷/已消费/已关卷）'],
        ['派生 derive', '把场景集变成需求卡（一卷一卡）交给开发'],
        ['需求卡 DM-xxx', '开发任务包，状态单向流转：已派生→已领取→已交付→已评估'],
        ['评估报告 RPT-xxx', '按需求卡归档的逐场景成绩单（含卷均分）'],
        ['关轮 close-suite', '本轮结束：把评估结论回写场景集并解冻'],
        ['软淘汰 deprecate', '停用场景但不删除，历史可追溯'],
        ['台账 LE-xxxxx', '只增不改的审计事件流，一切变更都可回溯'],
        ['待审变更编号 PR-xxxx', '提案编号，批准/驳回均留痕']].map(([k, v]) =>
        `<tr><td style="padding:4px 8px 4px 0;white-space:nowrap;vertical-align:top"><b>${esc(k)}</b></td><td style="padding:4px 0">${esc(v)}</td></tr>`).join('')}
     </table>`, { okText: '关闭', noCancel: true });
}

// 项目设置弹窗尾部的「已授权智能体」行（§7.4：点击跳权限与令牌）
async function authorizedAgentsLine(PROJECT) {
  try {
    const agents = await fetchAllPaged(
      (limit, offset) => api(`/api/agents?limit=${limit}&offset=${offset}`),
      j => j.agents || [], 500);
    const list = agents.filter(a => (a.scopes || {})[PROJECT]);
    if (!list.length) return `<div style="margin-top:10px;color:var(--sub);font-size:12.5px">已授权智能体：0 个</div>`;
    return `<div style="margin-top:10px;font-size:12.5px;border-top:1px dashed var(--line);padding-top:8px">已授权智能体：${list.length} 个
      <a href="javascript:void(0)" style="color:var(--accent)" data-action="nav:go-agents-access">[查看/管理]</a>
      <span style="color:var(--sub)">（${esc(list.map(a => a.display_name || a.name).join('、'))}）</span></div>`;
  } catch (_) { return ''; }
}

// 项目包入口：导出当前项目 / 从 .sfproj.json 导入为新项目
function projectBundleFooter() {
  return `<div style="margin-top:12px;padding-top:10px;border-top:1px dashed var(--line);font-size:12.5px">
    <div style="color:var(--sub);margin-bottom:4px">项目包（.sfproj.json）：可用于备份、迁移或新建示例项目</div>
    <button class="btn" style="padding:1px 10px" data-action="project:export">导出当前项目</button>
    <button class="btn" style="padding:1px 10px" data-action="project:import">导入项目…</button>
  </div>`;
}

async function openProjectSettings() {
  const PROJECT = getProject();
  if (PROJECT === 'default') {
    await modal('项目设置',
      `<div>当前是 <b>default</b>（缺省项目，不可改名/删除）。</div>
       ${await authorizedAgentsLine(PROJECT)}${projectBundleFooter()}`,
      { okText: '知道了', noCancel: true });
    return;
  }
  // 改名弹窗：留空点「执行改名」＝确认不改名（不提交空值）；删除是下方独立入口
  const act = await modal(`管理项目 ${PROJECT}`,
    `<div>改名：输入新名后点「执行改名」；删除请使用下方独立入口。</div>
     <div style="margin-top:8px">新名字（可选）：</div><input type="text" id="m-pr-new" placeholder="留空则保持原名不变">${await authorizedAgentsLine(PROJECT)}${projectBundleFooter()}
     <div style="margin-top:12px;padding-top:10px;border-top:1px dashed var(--line);display:flex;justify-content:flex-end">
       <button class="btn no" style="border:none;background:none;text-decoration:underline;padding:0" data-action="project:delete-from-settings">删除此项目…</button>
     </div>`,
    { okText: '执行改名', valueGetter: f => f['m-pr-new'].trim() });
  if (act === null) return;          // 取消/遮罩：什么都不做
  if (!act) { toast('名字未改动'); return; }
  try {
    await apiPost('/api/rename-project', { old: PROJECT, new: act });
    toast(`已改名：${PROJECT} → ${act}，当前已切到新项目`);
    setProject(act);
    resetMeta();
    await loadProjects();
    $('#proj-select').value = getProject();
    await reloadCurrentPanel();
  } catch (e) { toast('改名失败：' + e.message); }
}

// 删除项目：显式入口 + 二次输入确认（打开前先关掉上一层改名弹窗）
async function openDeleteProject() {
  const PROJECT = getProject();
  closeModal();
  const del = await modal(`删除项目 ${PROJECT}`,
    `<div>永久删除项目 <b>${esc(PROJECT)}</b>（不可恢复；default 不可删；有未关闭场景集会拒删）。输入项目名确认：</div>
     <input type="text" id="m-pr-confirm" placeholder="重复输入项目名">`,
    { okText: '永久删除', okClass: 'no', validate: f =>
      f['m-pr-confirm'].trim() === PROJECT ? '' : '输入与项目名不一致' });
  if (!del) return;
  try {
    await apiPost('/api/delete-project', { name: PROJECT, confirm: PROJECT });
    toast(`项目 ${PROJECT} 已删除`);
    setProject('default');
    resetMeta();
    resetPages();
    await loadProjects();
    $('#proj-select').value = getProject();
    await reloadCurrentPanel();
  } catch (e) { toast('删除失败：' + e.message); }
}

async function openNewProject() {
  const name = await modal('新建项目',
    `<div>项目名（字母/数字/下划线/连字符/中文）：</div>
     <input type="text" id="newproj-name" placeholder="如 myrepo" maxlength="40">`,
    { okText: '创建', validate: f => {
        const v = f['newproj-name'].trim();
        if (!v) return '项目名不能为空';
        if (!/^[A-Za-z0-9_\-\u4e00-\u9fff]+$/.test(v))
          return '项目名只能含字母/数字/下划线/连字符/中文';
        return '';
      },
      valueGetter: f => f['newproj-name'].trim() });
  if (!name) return;
  try {
    await apiPost('/api/new-project', { name });
    toast(`项目 ${name} 已创建，请继续补充画像与任务轴`);
    setProject(name);
    resetMeta();
    resetPages();
    await loadProjects();
    $('#proj-select').value = getProject();
    await navigateTo('grid');
    const hint = $('#grid-hint');
    if (hint && name !== 'default') {
      hint.innerHTML = `新项目已建：在「坐标网格」页先「① 设任务轴」，再「② 加画像」，完成后即可提场景。`;
    }
  } catch (e) { toast('新建失败：' + e.message); }
}

// ---------------------------------------------------------------- 项目包导入导出
function downloadJson(name, obj) {
  const blob = new Blob([JSON.stringify(obj, null, 2)], { type: 'application/json;charset=utf-8' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `${name}.sfproj.json`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 3000);
}

let pendingBundle = null;   // 导入弹窗里选中的项目包对象

registerAction('project:export', async () => {
  const PROJECT = getProject();
  try {
    const bundle = await api('/api/projects/export?scope=content');
    downloadJson(PROJECT, bundle);
    toast(`已导出 ${PROJECT}（${bundle.counts?.files || 0} 个文件）`);
  } catch (e) { toast('导出失败：' + e.message); }
});

registerAction('project:import', async () => {
  closeModal();
  pendingBundle = null;
  const name = await modal('导入项目包',
    `<div>选择导出的 <code>.sfproj.json</code>，再给新项目起个名字（不会覆盖已有项目）。</div>
     <div style="margin-top:8px;display:flex;align-items:center;gap:8px">
       <button class="btn" style="padding:1px 10px" data-action="project:pick-bundle">选择文件…</button>
       <span id="bundle-file-name" class="hint" style="margin:0">未选择</span>
     </div>
     <div style="margin-top:8px">项目名（字母/数字/下划线/连字符/中文）：</div>
     <input type="text" id="import-name" placeholder="如 demo" maxlength="40">`,
    { okText: '导入', validate: f => {
        if (!pendingBundle) return '还没有选择项目包文件';
        const v = f['import-name'].trim();
        if (!v) return '项目名不能为空';
        if (!/^[A-Za-z0-9_\-\u4e00-\u9fff]+$/.test(v))
          return '项目名只能含字母/数字/下划线/连字符/中文';
        return '';
      },
      valueGetter: f => f['import-name'].trim() });
  if (!name || !pendingBundle) return;
  try {
    const r = await apiPost('/api/projects/import', { name, bundle: pendingBundle });
    toast(`已导入 ${name}（${r.imported?.scenarios || 0} 个场景）`);
    setProject(name);
    resetMeta();
    resetPages();
    await loadProjects();
    $('#proj-select').value = getProject();
    await reloadCurrentPanel();
  } catch (e) { toast('导入失败：' + e.message); }
});

registerAction('project:pick-bundle', () => {
  const input = document.createElement('input');
  input.type = 'file';
  input.accept = '.json,application/json';
  input.style.display = 'none';
  document.body.appendChild(input);
  input.onchange = async () => {
    const file = input.files && input.files[0];
    if (!file) { input.remove(); return; }
    try {
      pendingBundle = JSON.parse(await file.text());
      const label = document.getElementById('bundle-file-name');
      if (label) label.textContent = `${file.name}（${(file.size / 1024).toFixed(0)} KB）`;
    } catch (_) {
      pendingBundle = null;
      toast('文件不是合法 JSON');
    } finally {
      input.remove();
    }
  };
  input.click();
});

registerAction('glossary:open', openGlossary);
registerAction('project:new', openNewProject);
registerAction('project:manage', openProjectSettings);
registerAction('project:delete-from-settings', () => openDeleteProject());
registerAction('nav:go', d => navigateTo(d.panel, { params: d.status ? { status: d.status } : null }));
// 智能体页的子页跳转（overview 引导卡等入口用）
registerAction('nav:go-agents-access', () => navigateTo('agents', { params: { sub: 'access' } }));
registerAction('nav:go-agents-connect', () => navigateTo('agents', { params: { sub: 'connect' } }));
registerAction('nav:go-agents-runs', () => navigateTo('agents', { params: { sub: 'runs' } }));

async function boot() {
  installActions();
  $$('nav button').forEach(b => {
    b.addEventListener('click', () => navigateTo(b.dataset.p));
  });
  $('#agent-subtabs').addEventListener('click', e => {
    const b = e.target.closest('button[data-sub]');
    if (b) navigateTo('agents', { params: { sub: b.dataset.sub } });
  });
  $('#proj-select').addEventListener('change', e => switchProject(e.target.value));
  await loadProjects();
  $('#proj-select').value = getProject();
  // hash 解析：一级页面 + 可选二级子页（如 #agents/connect）
  const hash = location.hash.slice(1);
  const [panelPart, subPart] = hash.split('/');
  const initialPanel = panelPart && document.querySelector(`nav button[data-p="${panelPart}"]`) ? panelPart : 'overview';
  await navigateTo(initialPanel, { params: subPart ? { sub: subPart } : null, updateHash: false });
}

boot();
