// 智能体子页共享：术语表、契约缓存、跨子页状态、接入包 Markdown 拼装
import { esc } from '../core/dom.js';
import { rawGet } from '../core/api.js';
import { getProject } from '../core/project.js';

export const ROLE_CN = {
  scene_manage: '场景管理智能体', demand_flow: '需求与开发智能体',
  eval: '评估智能体', custom: '自定义',
};
// 各角色「会写什么数据」的界面口径（角色卡与接入包共用）
export const ROLE_WRITES = {
  scene_manage: '提交场景提案（不直接改活库）、初始化画像/任务轴/判据、组卷与关轮',
  demand_flow: '派生需求卡 + 按卡实现并流转领取/交付（两段都做，不写场景库）',
  eval: '回写卷级评估报告（含逐场景评分与失败回流）',
  custom: '按勾选的能力组决定，最小授权原则',
};
export const GROUP_CN = {
  read: '只读查询', scenario_edit: '场景提案', suite: '组卷关卷',
  demand: '需求卡流转', eval: '评估回写', admin: '（管理）',
};
export const RUN_CN = { running: '运行中', completed: '已完成', failed: '已失败', stalled: '疑似中断' };
export const EVENT_CN = { ok: '成功', fail: '失败', denied: '被拒' };
export const AGENT_ONLINE_MS = 5 * 60 * 1000;      // 在线判定窗口

// 跨子页共享状态（render 各自刷新本子页）
export const state = {
  sub: 'connect',            // 当前子页（默认接入配置，见设计文档 §7.1）
  kitRole: 'scene_manage',   // 接入配置页当前角色
  kitAgent: '',              // 接入配置页「按具体智能体生成」（custom / 偏离预设必选）
  connectTab: 'generic',     // 客户端 Tab
  promptRole: 'demand_flow',         // 提示词页当前角色（作用项目一律取顶部全局项目）
  filterAgentId: '',         // 运行监控调用记录筛选：智能体（可由业务页「查看记录」带入）
  filterProject: '', filterStatus: '', filterRange: '24h',
};

let _contract = null;
export async function ensureContract() {
  if (_contract) return _contract;
  const j = await rawGet('/openapi.json');
  _contract = {
    rolePresets: j['x-sf-role-presets'] || {},
    toolGroups: j['x-sf-tool-groups'] || {},
    groups: Object.keys(j['x-sf-tool-groups'] || {}),
    humanOnly: j['x-sf-human-only-tools'] || [],
  };
  return _contract;
}

// toolsOf(groups)：能力组并集（剔除人专属）——权限预览与提示词渲染共用
export async function toolsPreview(groups) {
  const c = await ensureContract();
  const tools = new Set();
  (groups || []).forEach(g => (c.toolGroups[g] || []).forEach(t => tools.add(t)));
  c.humanOnly.forEach(t => tools.delete(t));
  return [...tools].sort();
}

export async function fetchKit(role, project, agentId) {
  const query = { role, project: project || getProject() };
  if (agentId) query.agent_id = agentId;
  return rawGet('/api/agent-kit', query);
}

// 生成完整接入包 Markdown（设计文档 §8.3）
export async function buildAgentKitMarkdown(role, agentId) {
  const c = await ensureContract();
  const preset = c.rolePresets[role] || {};
  const kit = await fetchKit(role, undefined, agentId);
  const health = await fetch('/health').then(r => r.json()).catch(() => ({}));
  const roleCn = ROLE_CN[role] || role;
  const who = kit.agent ? `${kit.agent.name}（${roleCn}）` : roleCn;
  const lines = [
    `# Scenario Forge 智能体接入包 · ${who}`,
    '',
    `> 生成时间：${new Date().toLocaleString('zh-CN')} · 服务版本：${health.version || ''} · 当前项目：${getProject()}`,
    '',
    '## 1. 角色与权限摘要',
    '',
    ...(kit.agent ? [`- 发放对象：${kit.agent.name}（状态 ${kit.agent.status}${kit.agent.role_drift ? '；名义角色与能力组不一致，按实际权限生成' : ''}）`] : []),
    `- 角色预设：${roleCn}${preset.desc ? ' —— ' + preset.desc : ''}`,
    `- 会写什么数据：${ROLE_WRITES[role] || '—'}`,
    `- 授权范围：${kit.scope_summary || ''}`,
    `- 可用工具（${(kit.tool_list || []).length} 个）：${(kit.tool_list || []).join('、')}`,
    '- 不可执行（人专属，调用会得 403 HUMAN_ONLY）：审批提案、驳回提案、删除项目、删除画像、删除需求卡、金丝雀巡检、标尺卷冻结',
    '',
    '## 2. MCP 配置',
    '',
    '令牌统一换成「权限与令牌」页创建智能体时拿到的一次性令牌；两种接法工具表、scope、错误码完全一致，按部署形态选一种。',
    '',
    '### 2.1 本机 stdio（客户端能访问本机 Python 与仓库）',
    '',
    '```json',
    kit.mcp_json,
    '```',
    '',
    '### 2.2 HTTP 远程（远程 / 容器 / 多机共享）',
    '',
    `客户端直接连 URL（MCP Streamable HTTP，POST ${kit.mcp_http_url || '/mcp'}），无需本机 Python 与仓库路径。`,
    '服务端须以 `--token <管理员令牌>` 启动；未开 `--token` 时 `/mcp` 仅本机可连。',
    '',
    '```json',
    kit.mcp_http_json,
    '```',
    '',
    '## 3. 提示词（渲染后，可直接粘贴给智能体系统提示词）',
    '',
    '```markdown',
    kit.rendered_prompt,
    '```',
    '',
    '## 4. 三步接入',
    '',
    '1. 在 MCP 客户端配置上面的 JSON（本机选 2.1，远程选 2.2；替换令牌）并重启客户端；',
    '2. 把第 3 节提示词设为该智能体的系统提示词；',
    '3. 让智能体调用 `sf_whoami` 自检身份与工具，再开始干活（首次先 `sf_contract` 读语义与目录；要具体端点用 `endpoint=<id>` 单取，别一次读全量）。',
    '',
    '## 5. 常见问题',
    '',
    '- `command not found`：command 字段用 Python 绝对路径（配置里已带 `sys.executable`）；',
    '- stdio 客户端没有输出：先手动 `python3 scripts/mcp-server.py` 看 stderr 的模式横幅；',
    '- `--token` 模式下控制台：浏览器打开会出现「管理员令牌」配对框，输入启动令牌即可（12 小时免再输）。',
    '- 远程（HTTP）接法报 401：令牌无效/停用/过期，或服务未以 `--token` 启动；报 404：`Mcp-Session-Id` 会话已过期（24h），重新 initialize 即可。',
    '',
    '## 6. 安全边界',
    '',
    '令牌按智能体发放，仅能访问勾选项目与能力组；越权调用会被服务端拒绝并记入调用记录。本系统是协作约束，不是多租户强隔离：对不可信方部署须开启 `--token`、MCP 只走 HTTP 网关、数据目录收权。',
  ];
  return lines.join('\n');
}

export const downloadText = (filename, text) => {
  const blob = new Blob([text], { type: 'text/markdown;charset=utf-8' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 3000);
};

// 复制到剪贴板（统一 toast 反馈）
export async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch (_) {
    return false;
  }
}
